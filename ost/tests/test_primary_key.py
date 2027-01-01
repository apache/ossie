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

import pytest

from ossie_ost import run


def model(keys, *, source="items", fields=None, name="items"):
    dataset = {"name": name, "source": source}
    if keys:
        dataset["primary_key"] = keys
    if fields:
        dataset["fields"] = [{"name": f, "expression": {"sql": sql}} for f, sql in fields]
    return {"version": "0.3.0.dev0", "name": "sales", "datasets": [dataset]}


def inline(document):
    return f'modelInline("sales", {{_|\n{json.dumps(document)}\n|_}});\n'


CHECK = 'checkPrimaryKey("sales", "items");\n'


def test_check_before_join_and_after_repair():
    document = model(["order_id"], fields=[("order_id", "oid"), ("line_no", "line"), ("price", "price")])
    document["datasets"][0]["metrics"] = [{"name": "revenue", "expression": {"sql": "SUM(price)"}}]
    setup = (
        "create table items as select * from (values (1,1,10),(1,2,20)) t(oid,line,price);\n"
        "create table orders as select 1 as oid;\n" + inline(document)
    )
    # The check is opt-in, even if the data violates the declaration.
    assert run(setup).passed
    assert not run(setup + CHECK).passed
    document["datasets"][0]["primary_key"].append("line_no")
    script = (
        setup
        + CHECK
        + '> error: ost: primary key "sales"."items" ["order_id"]: duplicate rows = 1, null rows = 0\n'
        + inline(document)
        + CHECK
        + "insert into orders values (1);\n"
        + "select agg(i.revenue) as rev from sales.items i join orders o on i.order_id = o.oid;\n"
        + "+-----+\n| rev |\n+-----+\n|  30 |\n+-----+\n"
        + CHECK
    )
    assert run(script).passed


@pytest.mark.parametrize("keys", [["a", "b"], ["b", "a"]])
def test_counts_extra_rows_and_separates_nulls(keys):
    # One triplet and one pair. The repeated null key contributes to the null count only.
    setup = (
        "create table items(a integer, b integer);\n"
        + inline(model(keys))
        + CHECK
        + "insert into items values (1,1),(1,2),(2,1);\n"
        + CHECK
        + "insert into items values (1,1),(1,1),(2,1),(NULL,1),(NULL,1),(1,NULL),(NULL,NULL);\n"
    )
    result = run(setup + CHECK)
    assert not result.passed
    message = f'> error: ost: primary key "sales"."items" {json.dumps(keys)}: duplicate rows = 3, null rows = 4\n'
    assert result.output == setup + CHECK + message
    assert run(result.output).passed


@pytest.mark.parametrize("null_row", ["(NULL, 1)", "(1, NULL)"])
def test_null_alone_fails(null_row):
    text = f"create table items as select * from (values {null_row}) t(a,b);\n" + inline(model(["a", "b"])) + CHECK
    assert run(text).output == text + '> error: ost: primary key "sales"."items" ["a", "b"]: duplicate rows = 0, null rows = 1\n'


def test_check_uses_projected_fields_and_query_source(tmp_path):
    # The raw columns named k0 and n are unique. Only the declared expression repeats.
    document = model(["K0", "n"], source="SELECT * FROM raw WHERE kept", fields=[("k0", "abs(x)"), ("n", "y")])
    (tmp_path / "m.json").write_text(json.dumps(document), encoding="utf-8")
    script = (
        "create table raw as select * from (values (1,11,5,9,true),(2,12,-5,9,true),(3,13,5,9,false)) t(k0,n,x,y,kept);\n"
        'modelFile("sales", "m.json");\n'
        'checkPrimaryKey("SALES", "ITEMS");\n'
        '> error: ost: primary key "sales"."items" ["K0", "n"]: duplicate rows = 1, null rows = 0\n'
        "delete from raw where x < 0;\n" + CHECK
    )
    assert run(script, root=tmp_path, script_dir=tmp_path).passed


@pytest.mark.parametrize(
    ("keys", "fields", "error"),
    [
        ([], None, 'ost: dataset "items" has no primary key'),
        (["ID", "id"], [("id", "id")], 'ost: primary key of "items" repeats a field'),
        (["missing"], [("a", "a")], "unknown primary key items.missing"),
        (["id"], [("ID", "a"), ("id", "b")], "ambiguous primary key items.id"),
    ],
)
def test_invalid_declaration_does_not_scan(keys, fields, error):
    script = inline(model(keys, fields=fields)) + CHECK + f"> error: {error}\n"
    assert run(script).passed


def test_unknown_model_and_dataset():
    script = CHECK + '> error: ost: unknown model "sales"\n' + inline(model(["id"], name="other")) + CHECK
    assert run(script + '> error: ost: unknown dataset "items" in model "sales"\n').passed


def test_ambiguous_dataset_does_not_select_the_first():
    document = model(["id"])
    document["datasets"].append({"name": "ITEMS", "source": "other"})
    assert run(inline(document) + CHECK + '> error: ost: ambiguous dataset "items" in model "sales"\n').passed


def test_quoted_names_and_non_ascii_field_resolution():
    # DuckDB distinguishes the two physical columns. Only the mapped one repeats.
    document = model(["KÄUFER"], fields=[("käufer", '"KÄUFER"')], name='order."lines')
    setup = (
        'create table items as select * from (values (1,11),(1,12)) t("KÄUFER","käufer");\n'
        + inline(document)
        + 'checkPrimaryKey("sales", "order.""lines");\n'
    )
    expected = r'> error: ost: primary key "sales"."order.\"lines" ["KÄUFER"]: duplicate rows = 1, null rows = 0'
    assert run(setup + expected + "\n").passed


def test_database_error_is_fatal_and_a_retry_reads_the_new_data():
    script = inline(model(["id"])) + CHECK + "create table items as select 1 as id;\n" + CHECK
    result = run(script)
    assert len(result.fatal_errors) == 1
    assert result.output.endswith("create table items as select 1 as id;\n" + CHECK)
    assert not run(result.output).passed
