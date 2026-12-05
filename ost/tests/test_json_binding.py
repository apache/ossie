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

"""Tests for the JSON result binding (wide table semantics, Section 3.8.2)."""

import json
from pathlib import Path

import pytest

from ossie_ost import run
from ossie_ost.json_binding import columns, render
from ossie_ost.lowering import LoweringError, parse_query

COMPLIANCE = Path(__file__).parents[2] / "compliance"


def names(query: dict) -> list[str]:
    return [c["name"] for c in columns(parse_query(json.dumps(query)))]


def test_default_name_is_the_reference_as_written():
    query = {"dimensions": ["customers.region"], "metrics": ["Orders.total_amount", "returns.total_amount", "row_count"]}
    assert names(query) == ["customers.region", "Orders.total_amount", "returns.total_amount", "row_count"]


def test_alias_names_its_column():
    query = {
        "dimensions": [{"field": "customers.region", "alias": "area"}],
        "metrics": [{"metric": "orders.total_amount", "alias": '"Order Amount"'}],
    }
    assert columns(parse_query(json.dumps(query))) == [
        {"name": "area", "reference": "customers.region", "sql_name": "area"},
        {"name": "Order Amount", "reference": "orders.total_amount", "sql_name": "Order Amount"},
    ]


def test_sql_name_is_the_final_identifier():
    query = {"metrics": ["orders.total_amount", "returns.total_amount"]}
    assert [c["sql_name"] for c in columns(parse_query(json.dumps(query)))] == ["total_amount", "total_amount"]


def test_alias_equal_to_a_final_identifier_does_not_collide():
    query = {"metrics": ["orders.total_amount", {"metric": "returns.total_amount", "alias": "total_amount"}]}
    assert names(query) == ["orders.total_amount", "total_amount"]


@pytest.mark.parametrize(
    "query",
    [
        # The same entry twice.
        {"metrics": ["orders.total_amount", "orders.total_amount"]},
        # References that are equal after normalization.
        {"metrics": ["orders.total_amount", "ORDERS.Total_Amount"]},
        # Aliases that are equal after normalization.
        {
            "dimensions": [{"field": "customers.region", "alias": "r"}],
            "metrics": [{"metric": "orders.total_amount", "alias": "R"}],
        },
        # An alias equal to the reference of a model-scoped metric.
        {"metrics": ["row_count", {"metric": "orders.total_amount", "alias": "row_count"}]},
        # A quoted alias equal to a reference as a string.
        {"metrics": ["orders.total_amount", {"metric": "returns.total_amount", "alias": '"orders.total_amount"'}]},
    ],
)
def test_equal_names_collide(query):
    with pytest.raises(LoweringError) as e:
        columns(parse_query(json.dumps(query)))
    assert e.value.code == "E_NAME_COLLISION"


def test_render_values_and_row_order():
    cols = [{"name": n, "reference": n, "sql_name": n} for n in ("s", "i", "d", "b", "x", "t")]
    families = ("string", "integer", "double", "boolean", "double", "date")
    rows = [
        ("b", "2", "1.50", "true", "inf", "2026-01-01"),
        ('a"', None, "-1e+20", "false", "nan", None),
    ]
    text = render(cols, families, rows)
    assert json.loads(text)["rows"] == [
        {"s": 'a"', "i": None, "d": -1e20, "b": False, "x": "nan", "t": None},
        {"s": "b", "i": 2, "d": 1.5, "b": True, "x": "inf", "t": "2026-01-01"},
    ]
    assert '"d": 1.50' in text


def test_render_no_rows():
    cols = [{"name": "a", "reference": "a", "sql_name": "a"}]
    assert render(cols, ("integer",), []) == (
        '{\n  "columns": [\n    {"name": "a", "reference": "a", "sql_name": "a"}\n  ],\n  "rows": []\n}\n'
    )


def test_execute_json_raises_section_8_errors_first():
    script = (
        'connect("retail");\n'
        'modelFile("retail_model", "wide_table/retail/retail_model.ossie.yaml");\n'
        'executeJson("retail_model", {"metrics": ["orders.nope", {"metric": "orders.nope", "alias": "nope"},'
        ' {"metric": "orders.total_amount", "alias": "nope"}]});\n'
    )
    output = run(script, root=COMPLIANCE, script_dir=COMPLIANCE).output
    assert "> error: E_NAME_NOT_FOUND" in output
    assert "E_NAME_COLLISION" not in output
