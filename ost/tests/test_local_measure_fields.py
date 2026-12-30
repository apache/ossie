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
    result = lower(model, json.dumps({"metrics": ["sales.total"]}))
    return expand(result.sql, Catalog({"store": result.model}, {}), generated=generated)


@pytest.mark.parametrize("field", ["ABS", "PRICE", "GrossWeight", "Käufer", "x$1"])
def test_local_operand_reads_the_declared_field(field):
    sql = _query(field, f'"{field.upper()}" + 1')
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


def test_quoted_operand_does_not_select_a_different_source_column():
    sql = _query("straße", '"STRASSE"', source="straße")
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
        ("GrossWeight", '"GROSSWEIGHT"', {"generated": False}),
        ("GrossWeight", '"GROSSWEIGHT"', {"vendor": True}),
        ("GrossWeight", '"GROSSWEIGHT"', {"extra": "grossweight"}),
        ("GrossWeight", '"grossweight"', {}),
        ("net price", '"NET PRICE"', {}),
        ("INSERT", '"INSERT"', {}),
    ],
)
def test_preserve_other_quoted_operands(field, operand, options):
    sql = _query(field, operand, **options)
    assert f"SUM({operand})" in sql


@pytest.mark.parametrize("operand", ['sales."GROSSWEIGHT"', "grossweight", "GROSSWEIGHT"])
def test_preserve_qualified_and_bare_references(operand):
    sql = _query("GrossWeight", operand)
    assert f"SUM({operand.removeprefix('sales.')})" in sql


def test_a_source_reference_is_not_a_local_field():
    sql = _query("GrossWeight", 'source."GROSSWEIGHT" + "GROSSWEIGHT"')
    assert '"$source.grossweight"' in sql
    assert " + GrossWeight" in sql
