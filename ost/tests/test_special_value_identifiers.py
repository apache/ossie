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


@pytest.mark.parametrize("name", ["CURRENT_SCHEMA", "SYSTEM_USER", "Current_Schema", "system_user"])
@pytest.mark.parametrize("role", ["dataset", "field", "local"])
def test_special_value_names_in_generated_sql(name, role):
    dataset = name if role == "dataset" else "sales"
    field = "amount" if role == "dataset" else name
    data = {"name": dataset, "source": "raw_sales", "fields": [{"name": field, "expression": {"sql": "price"}}]}
    document = {"version": "0.3.0.dev0", "name": "store", "datasets": [data]}
    if role == "local":
        data["metrics"] = [{"name": "total", "expression": {"sql": f'SUM("{name}")'}}]
    else:
        reference = f'"{dataset.upper()}"."{field.upper()}"'
        document["metrics"] = [{"name": "total", "expression": {"sql": f"SUM({reference})"}}]
    model = OssieSemanticModel.model_validate(document)
    result = lower(model, json.dumps({"metrics": ["sales.total" if role == "local" else "total"]}))
    sql = expand(result.sql, Catalog({"store": result.model}, {}), generated=True)
    tree = sqlglot.parse_one(sql, read="postgres")
    names = [i for i in tree.find_all(exp.Identifier) if i.name == name]
    assert len(names) == (3 if role == "dataset" else 2)
    assert all(i.quoted for i in names)
    with duckdb.connect() as db:
        db.execute("CREATE TABLE raw_sales AS SELECT * FROM (VALUES (17), (NULL), (5)) t(price)")
        assert db.execute(sql).fetchall() == [(22,)]


def test_do_not_change_handwritten_sql_or_function_calls():
    sql = "SELECT current_schema, system_user, CURRENT_SCHEMA(), 'SYSTEM_USER' FROM t"
    original = expand(sql, Catalog({}, {}))
    assert '"current_schema"' not in original and '"system_user"' not in original
    generated = expand(sql, Catalog({}, {}), generated=True)
    assert "CURRENT_SCHEMA()" in generated
    assert "'SYSTEM_USER'" in generated


def test_source_query_keeps_its_sql_value():
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": "sales",
                    "source": "SELECT CURRENT_SCHEMA AS region",
                    "fields": [{"name": "region", "expression": {"sql": "region"}}],
                }
            ],
        }
    )
    sql = expand("SELECT region FROM store.sales", Catalog({"store": model}, {}), generated=True)
    assert "CURRENT_SCHEMA AS region" in sql


def test_do_not_quote_a_value_in_a_vendor_metric():
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": "sales",
                    "source": "raw_sales",
                    "metrics": [
                        {
                            "name": "m",
                            "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "MAX(SYSTEM_USER)"}]},
                        }
                    ],
                }
            ],
        }
    )
    sql = expand("SELECT AGG(m) FROM store.sales", Catalog({"store": model}, {}), generated=True)
    assert "MAX(SYSTEM_USER)" in sql


def test_view_keeps_its_sql_value():
    sql = expand("SELECT region FROM v", Catalog({}, {"v": "SELECT CURRENT_SCHEMA AS region"}), generated=True)
    assert "CURRENT_SCHEMA AS region" in sql
