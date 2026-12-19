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
import re
from pathlib import Path

import pytest

from ossie_ost import run
from ossie_ost.expander import Catalog
from ossie_ost.json_binding import RESERVED, columns, render
from ossie_ost.lowering import LoweringError, Model, parse_query

COMPLIANCE = Path(__file__).parents[2] / "compliance"

ODD_MODEL = """
version: 0.3.0.dev0
name: odd_model
datasets:
  - name: Order Lines
    source: t.order_lines
    fields:
      - name: Line "Kind"
        datatype: String
        expression:
          sql: kind
    metrics:
      - name: Total
        datatype: Integer
        expression:
          sql: COUNT(*)
metrics:
  - name: order
    expression:
      sql: '1'
"""


def model(name: str = "retail_model") -> Model:
    catalog = Catalog()
    if name == "retail_model":
        catalog.add_model(name, (COMPLIANCE / "wide_table" / "retail" / "retail_model.ossie.yaml").read_text())
    else:
        catalog.add_model(name, ODD_MODEL)
    return Model(catalog.models[name])


def cols(query: dict, name: str = "retail_model") -> list[dict[str, str]]:
    return columns(parse_query(json.dumps(query)), model(name))


def names(query: dict) -> list[str]:
    return [c["name"] for c in cols(query)]


def test_default_name_and_sql_name_use_the_model_spelling():
    query = {"dimensions": ["CUSTOMERS.Region"], "metrics": ["Orders.TOTAL_AMOUNT", "returns.total_amount", "ROW_COUNT"]}
    assert cols(query) == [
        {"name": "customers.region", "expression": "customers.region", "sql_name": "region"},
        {"name": "orders.total_amount", "expression": "orders.total_amount", "sql_name": "total_amount"},
        {"name": "returns.total_amount", "expression": "returns.total_amount", "sql_name": "total_amount"},
        {"name": "row_count", "expression": "row_count", "sql_name": "row_count"},
    ]


def test_name_that_is_not_regular_is_quoted():
    query = {"dimensions": ['"Order Lines"."Line ""Kind"""'], "metrics": ['"Order Lines".total']}
    assert cols(query, "odd_model") == [
        {"name": '"Order Lines"."Line ""Kind"""', "expression": '"Order Lines"."Line ""Kind"""', "sql_name": 'Line "Kind"'},
        {"name": '"Order Lines".Total', "expression": '"Order Lines".Total', "sql_name": "Total"},
    ]


def test_reserved_word_is_quoted_in_expression():
    assert cols({"metrics": ["order"]}, "odd_model") == [{"name": '"order"', "expression": '"order"', "sql_name": "order"}]


@pytest.mark.parametrize(
    ("name", "expression"),
    [
        ("Between", '"Between"'),
        ("extract", '"extract"'),
        ("group", "group"),
        ("date", "date"),
        ("user", "user"),
        ("limit", "limit"),
    ],
)
def test_only_words_reserved_in_layer_1_are_quoted(name, expression):
    catalog = Catalog()
    catalog.add_model(
        "m",
        f"""
version: 0.3.0.dev0
name: m
datasets:
  - name: t
    source: t
    fields:
      - name: x
        expression:
          sql: x
metrics:
  - name: {name}
    expression:
      sql: '1'
""",
    )
    assert columns(parse_query(json.dumps({"metrics": [name]})), Model(catalog.models["m"])) == [
        {"name": expression, "expression": expression, "sql_name": name}
    ]


def test_reserved_words_are_those_of_the_layer_1_grammar():
    grammar = (Path(__file__).parents[2] / "core-spec" / "grammar" / "OssieExpression.g4").read_text()
    keywords = set(re.findall(r"(?m)^([A-Z_]+)\s*:\s*'[A-Z_]+'\s*;", grammar))
    non_reserved = set(re.findall(r"[A-Z_]+", re.search(r"(?ms)^nonReservedWord\s*:(.*?);", grammar).group(1)))
    assert "ORDER" in keywords and "GROUP" in non_reserved
    assert RESERVED == keywords - non_reserved


def test_alias_names_its_column():
    query = {
        "dimensions": [{"field": "customers.region", "alias": "area"}],
        "metrics": [{"metric": "Orders.total_amount", "alias": '"Order Amount"'}],
    }
    assert cols(query) == [
        {"name": "area", "expression": "customers.region", "sql_name": "area"},
        {"name": "Order Amount", "expression": "orders.total_amount", "sql_name": "Order Amount"},
    ]


def test_alias_equal_to_a_final_identifier_does_not_collide():
    query = {"metrics": ["orders.total_amount", {"metric": "returns.total_amount", "alias": "total_amount"}]}
    assert names(query) == ["orders.total_amount", "total_amount"]


@pytest.mark.parametrize(
    "query",
    [
        # The same entry twice.
        {"metrics": ["orders.total_amount", "orders.total_amount"]},
        # The same entry in two spellings.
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
        cols(query)
    assert e.value.code == "E_NAME_COLLISION"


def test_unresolved_reference_raises():
    with pytest.raises(LoweringError) as e:
        cols({"metrics": ["orders.nope"]})
    assert e.value.code == "E_NAME_NOT_FOUND"


def test_render_values_and_row_order():
    cols = [{"name": n, "expression": n, "sql_name": n} for n in ("s", "i", "d", "b", "x", "t")]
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
    cols = [{"name": "a", "expression": "a", "sql_name": "a"}]
    assert render(cols, ("integer",), []) == (
        '{\n  "columns": [\n    {"name": "a", "expression": "a", "sql_name": "a"}\n  ],\n  "rows": []\n}\n'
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


def test_execute_json_quotes_reserved_metric_name():
    script = """modelInline("m", {_|
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: SELECT 1 AS amount UNION ALL SELECT 2 AS amount
    fields:
      - name: amount
        expression: {sql: amount}
metrics:
  - name: order
    expression: {sql: SUM(orders.amount)}
|_});
executeJson("m", {"metrics": ["order"]});
"""
    output = run(script).output

    assert '"expression": "\\"order\\""' in output
    assert '"sql_name": "order"' in output
    assert '{"\\"order\\"": 3}' in output
