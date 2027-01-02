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

from ossie.models import OssieSemanticModel
from ossie_ost.expander import Catalog, expand
from ossie_ost.json_binding import columns
from ossie_ost.lowering import Model, lower, parse_query


@pytest.mark.parametrize(
    "keyword", ["ALTER", "DROP", "INSERT", "REVOKE", "ROLLBACK", "VALUES", "BETWEEN", "XOR", "SELECT", "CURRENT_DATE", "PRICE"]
)
@pytest.mark.parametrize("role", ["dataset", "field"])
def test_lowered_names_survive_expansion(keyword, role):
    dataset, field = (keyword, "amount") if role == "dataset" else ("sales", keyword)
    metric = f'SUM("{dataset}".amount)' if role == "dataset" else f'SUM(sales."{field}")'
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": dataset,
                    "source": "raw_sales",
                    "fields": [{"name": field, "expression": {"sql": "price"}}],
                }
            ],
            "metrics": [{"name": "total", "expression": {"sql": metric}}],
        }
    )
    result = lower(model, json.dumps({"metrics": ["total"]}))
    added = result.model.datasets[0].metrics[-1]
    assert f"-- {dataset}.{added.name} is {added.expression.sql}\n" in result.sql
    sql = expand(result.sql, Catalog({"store": result.model}, {}), generated=True)
    with duckdb.connect() as db:
        db.execute("CREATE TABLE raw_sales AS SELECT * FROM (VALUES (17), (NULL), (5)) t(price)")
        assert db.execute(sql).fetchall() == [(22,)]


def test_lowered_dimension_and_measure_keep_their_bindings():
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": "Values",
                    "source": "raw_sales",
                    "fields": [
                        {"name": "Insert", "expression": {"sql": "region"}},
                        {"name": "price", "expression": {"sql": "amount"}},
                    ],
                    "metrics": [{"name": "Drop", "expression": {"sql": "SUM(price)"}}],
                }
            ],
        }
    )
    query = {"dimensions": ["values.insert"], "metrics": ["values.drop"]}
    result = lower(model, json.dumps(query))
    assert [col["name"] for col in columns(parse_query(json.dumps(query)), Model(model))] == ["Values.Insert", "Values.Drop"]
    sql = expand(result.sql, Catalog({"store": result.model}, {}), generated=True)
    with duckdb.connect() as db:
        db.execute("CREATE TABLE raw_sales AS SELECT * FROM (VALUES (1, 17), (2, NULL), (1, 5)) t(region, amount)")
        assert sorted(db.execute(sql).fetchall()) == [(1, 22), (2, None)]


@pytest.mark.parametrize("field", ["VALUES", "Drop", "Insert", "Revoke", "Rollback"])
@pytest.mark.parametrize("physical", ["price", None])
def test_expanded_field_alias_matches_the_quoted_operand(field, physical):
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "store",
            "datasets": [
                {
                    "name": "sales",
                    "source": "raw_sales",
                    "fields": [{"name": field, "expression": {"sql": physical or field.lower()}}],
                }
            ],
            "metrics": [{"name": "total", "expression": {"sql": f"SUM(sales.{field})"}}],
        }
    )
    result = lower(model, json.dumps({"metrics": ["total"]}))
    sql = expand(result.sql, Catalog({"store": result.model}, {}), generated=True)
    tree = sqlglot.parse_one(sql, read="postgres")
    operand = tree.find(exp.Sum).this.this
    projected = tree.find(exp.Subquery).this.expressions[0]
    assert operand.quoted and operand.name == field
    assert projected.args["alias"] == operand
    assert projected.this.name.lower() == (physical or field.lower())
    assert not projected.this.this.quoted

    with duckdb.connect() as db:
        db.execute(f'CREATE TABLE raw_sales ("{physical or field.lower()}" INTEGER)')
        db.execute("INSERT INTO raw_sales VALUES (17), (NULL), (5)")
        assert db.execute(sql).fetchall() == [(22,)]
