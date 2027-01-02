# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import json

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from ossie import OssieSemanticModel
from ossie_ost.expander import Catalog, expand
from ossie_ost.lowering import lower


def _query(field, operand, *, source="price", generated=True, vendor=False, extra=None):
    expression = {"sql": f"SUM({operand})"}
    if vendor:
        expression = {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": expression["sql"]}]}
    fields = [{"name": field, "expression": {"sql": source}}]
    if extra:
        fields.append({"name": extra, "expression": {"sql": "decoy"}})
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": "sales",
                    "source": "raw_sales",
                    "fields": fields,
                    "metrics": [{"name": "total", "expression": expression}],
                }
            ],
        }
    )
    if generated:
        result = lower(model, json.dumps({"metrics": ["sales.total"]}))
        return expand(result.sql, Catalog({"store": result.model}, {}), generated=True)
    return expand("SELECT AGG(total) FROM store.sales", Catalog({"store": model}, {}))


@pytest.mark.parametrize("field", ["ABS", "PRICE", "GrossWeight", "Käufer", "x$1"])
@pytest.mark.parametrize("generated", [True, False])
def test_local_operand_reads_the_declared_field(field, generated):
    sql = _query(field, f'"{field.upper()}" + 1', generated=generated)
    tree = sqlglot.parse_one(sql, read="postgres")
    operand = tree.find(exp.Sum).find(exp.Column).this
    projection = tree.find(exp.Subquery)
    if projection:
        assert operand == projection.this.expressions[0].args["alias"]
    else:
        assert not operand.quoted and operand.name.lower() == "price"
    with duckdb.connect() as db:
        db.execute("CREATE TABLE raw_sales AS SELECT * FROM (VALUES (17), (NULL), (5)) t(price)")
        assert db.execute(sql).fetchall() == [(24,)]


@pytest.mark.parametrize("generated", [True, False])
def test_quoted_operand_does_not_select_a_different_source_column(generated):
    sql = _query("straße", '"STRASSE"', source="straße", generated=generated)
    with duckdb.connect() as db:
        db.execute('CREATE TABLE raw_sales AS SELECT 17 AS "straße", 91 AS "STRASSE"')
        assert db.execute(sql).fetchall() == [(17,)]


def test_match_only_in_the_local_scope():
    sql = _query("x$1", '"X$1" + (SELECT "X$1" FROM aux)')
    operand = sqlglot.parse_one(sql, read="postgres").find(exp.Sum).this
    assert operand.this.name == "x$1"
    assert operand.expression.find(exp.Column).name == "X$1"


@pytest.mark.parametrize(
    ("field", "operand", "options"),
    [
        ("GrossWeight", '"GROSSWEIGHT"', {"vendor": True}),
        ("GrossWeight", '"GROSSWEIGHT"', {"extra": "grossweight"}),
        ("GrossWeight", '"grossweight"', {}),
        ("net price", '"NET PRICE"', {}),
        ("INSERT", '"INSERT"', {}),
    ],
)
@pytest.mark.parametrize("generated", [True, False])
def test_preserve_other_quoted_operands(field, operand, options, generated):
    sql = _query(field, operand, generated=generated, **options)
    assert f"SUM({operand})" in sql


@pytest.mark.parametrize("operand", ['sales."GROSSWEIGHT"', "grossweight", "GROSSWEIGHT"])
def test_preserve_qualified_and_bare_references(operand):
    sql = _query("GrossWeight", operand)
    assert f"SUM({operand.removeprefix('sales.')})" in sql


def test_a_source_reference_is_not_a_local_field():
    sql = _query("GrossWeight", 'source."GROSSWEIGHT" + "GROSSWEIGHT"')
    assert '"$source.grossweight"' in sql
    assert " + GrossWeight" in sql


@pytest.mark.parametrize("generated", [True, False])
def test_nested_operand_keeps_its_own_binding(generated):
    sql = _query("straße", 'COALESCE("STRASSE", 0) + (SELECT MAX("STRASSE") FROM aux)', source="straße", generated=generated)
    with duckdb.connect() as db:
        db.execute('CREATE TABLE raw_sales AS SELECT 17 AS "straße", 91 AS "STRASSE"')
        db.execute('CREATE TABLE aux AS SELECT 30 AS "straße", 5 AS "STRASSE"')
        assert db.execute(sql).fetchall() == [(22,)]


def test_handwritten_query_binds_each_occurrence_independently():
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": name,
                    "source": "raw_sales",
                    "fields": [{"name": "straße", "expression": {"sql": source}}],
                    "metrics": [{"name": "total", "expression": {"sql": 'SUM("STRASSE")'}}],
                }
                for name, source in [("sales", "straße"), ("other", "price")]
            ],
        }
    )
    catalog = Catalog({"store": model}, {})
    query = "WITH a AS (SELECT AGG(total) AS v FROM store.sales) SELECT v FROM a UNION ALL SELECT AGG(total) FROM store.other"
    with duckdb.connect() as db:
        db.execute('CREATE TABLE raw_sales AS SELECT 17 AS "straße", 91 AS "STRASSE", 5 AS price')
        with pytest.raises(ValueError, match="unknown measure"):
            expand("SELECT AGG(missing) FROM store.sales", catalog)
        for _ in range(2):
            assert sorted(db.execute(expand(query, catalog)).fetchall()) == [(5,), (17,)]


def test_lambda_and_string_literal_are_not_outer_field_references():
    sql = _query(
        "straße",
        """LIST_SUM(LIST_TRANSFORM([1, 2], x -> x + "STRASSE")) + CASE WHEN 'STRASSE' = 'STRASSE' THEN "STRASSE" ELSE 0 END""",
        source="straße",
        generated=False,
    )
    assert sql.count("'STRASSE'") == 2
    with duckdb.connect() as db:
        db.execute('CREATE TABLE raw_sales AS SELECT 17 AS "straße", 91 AS "STRASSE"')
        assert db.execute(sql).fetchall() == [(202,)]


def test_embedded_quote_in_a_field_name():
    sql = _query('a"b', '"a""b"', generated=False)
    with duckdb.connect() as db:
        db.execute("CREATE TABLE raw_sales AS SELECT 17 AS price")
        assert db.execute(sql).fetchall() == [(17,)]
