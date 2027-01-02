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

from ossie.models import OssieSemanticModel
from ossie_ost.expander import Sql
from ossie_ost.lowering import lower


def _model(metric_sql: str, *, model_scoped: bool = False) -> OssieSemanticModel:
    dataset_metrics = [] if model_scoped else [{"name": "m", "expression": {"sql": metric_sql}}]
    model_metrics = [{"name": "m", "expression": {"sql": metric_sql}}] if model_scoped else []
    return OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "m",
            "datasets": [
                {
                    "name": "orders",
                    "source": "shop.orders",
                    "primary_key": ["order_id"],
                    "fields": [
                        {"name": "order_id", "expression": {"sql": "order_id"}},
                        {"name": "amount", "expression": {"sql": "amount"}},
                    ],
                    "metrics": dataset_metrics,
                }
            ],
            "metrics": model_metrics,
        }
    )


def test_every_duckdb_builtin_aggregate_is_rejected_when_nested():
    with duckdb.connect() as connection:
        names = [
            name
            for (name,) in connection.execute(
                "SELECT DISTINCT upper(function_name) FROM duckdb_functions() "
                "WHERE function_type = 'aggregate' AND database_name = 'system' AND schema_name = 'main' "
                "ORDER BY 1"
            ).fetchall()
        ]
    assert names
    missed = []
    for name in names:
        expr = None
        for args in ("amount", "amount, amount", "amount, 0.5", ""):
            candidate = f"SUM({name}({args}))"
            try:
                sqlglot.parse_one(candidate, read=Sql)
                expr = candidate
                break
            except sqlglot.errors.SqlglotError:
                continue
        assert expr is not None, f"could not construct valid call for {name}"
        try:
            lower(_model(expr), json.dumps({"metrics": ["orders.m"]}))
            missed.append(name)
        except ValueError as err:
            if "has a nested aggregate" not in str(err):
                missed.append(f"{name} ({err})")
    assert missed == []


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("SUM(PRODUCT(amount) WITHIN GROUP (ORDER BY amount))", "has a nested aggregate"),
        ("SUM(PRODUCT(amount) WITHIN GROUP (ORDER BY amount) FILTER (WHERE amount > 0))", "has a nested aggregate"),
        ("SUM(FIRST(amount) IGNORE NULLS)", "has a nested aggregate"),
        ("PRODUCT(FIRST(amount) IGNORE NULLS OVER ())", "has a nested window function"),
        ("SUM(HISTOGRAM(amount).foo)", "has a nested aggregate"),
    ],
)
def test_duckdb_aggregate_wrapper_edge_cases(expr, expected):
    with pytest.raises(ValueError, match=expected):
        lower(_model(expr), json.dumps({"metrics": ["orders.m"]}))


def test_portable_aggregate_field_access_is_not_treated_as_qualified():
    result = lower(_model("APPROX_PERCENTILE(orders.amount, 0.5).foo", model_scoped=True), json.dumps({"metrics": ["m"]}))
    assert "APPROX_PERCENTILE(amount, 0.5)" in result.sql
