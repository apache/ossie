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
import math
import os
import re
import threading
import time
from importlib import resources
from pathlib import Path

import pytest

import ossie_ost
from ossie_ost import Function, Kind, ScriptError, run
from ossie_ost.runner import (
    Session,
    Table,
    _execute_lower,
    format_real,
    parse_block,
    quote,
    raw_string,
    render_table,
    round_double,
)

SCRIPTS = sorted((Path(__file__).parent / "scripts").glob("*.ost"))


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_script(path):
    text = path.read_text(encoding="utf-8")
    result = run(text, str(path), script_dir=path.parent)
    assert result.output == text


def output(text: str) -> str:
    """Run a script, and return the regenerated script."""
    return run(text).output


def test_execute_lower_preserves_date_and_string_families():
    # The rendered cells are identical, so a script alone cannot tell the types apart.
    session = Session(30, None)
    try:
        session.connection.execute("CREATE TABLE events AS SELECT DATE '1995-01-02' AS event_date")
        session.catalog.add_model(
            "m",
            """
version: 0.3.0.dev0
name: m
datasets:
  - name: events
    source: events
    fields:
      - name: event_date
        datatype: Date
        expression: {sql: event_date}
      - name: label
        datatype: String
        expression: {sql: CAST(event_date AS VARCHAR)}
""",
        )
        _, table = _execute_lower(session, "m", '{"dimensions":["events.event_date","events.label"]}')
        assert isinstance(table, Table)
        assert table.rows == (("1995-01-02", "1995-01-02"),)
        assert table.families == ("date", "string")
    finally:
        session.close()


def test_ordered_rows_must_be_in_order():
    text = "select * from (values (1), (2)) as t(x) order by x;\n+---+\n| x |\n+---+\n| 2 |\n| 1 |\n+---+\n"
    assert not run(text).passed


def test_error_with_line_separator():
    # The error message contains U+2028, which ost writes unescaped;
    # the regenerated script must still parse, and pass.
    def fail(session, message):
        raise ValueError(message)

    functions = {"fail": Function((Kind.STRING,), fail)}
    text = 'fail("a\u2028b");\n'
    result = run(text, functions=functions)
    assert result.output.endswith("> error: a\u2028b\n")
    assert run(result.output, functions=functions).passed


def test_mismatch_keeps_expected_row_order():
    text = "select * from (values (1), (2), (3)) as t(x);\n+---+\n| x |\n+---+\n| 3 |\n| 9 |\n| 1 |\n+---+\n"
    assert output(text).splitlines()[4:7] == ["| 3 |", "| 1 |", "| 2 |"]


def test_mismatch_keeps_order_of_matching_command():
    # The first command's rows are correct but in a different order
    # than returned (ORDER BY guarantees the actual order); the second
    # command's output is wrong. Only the second command's output
    # should change.
    first = (
        "queryUnordered(select * from (values (1), (2), (3)) as t(x)"
        " order by x);\n"
        "+---+\n"
        "| x |\n"
        "+---+\n"
        "| 3 |\n"
        "| 1 |\n"
        "| 2 |\n"
        "+---+\n"
    )
    assert output(first + "plus(1, 2);\n> 4 : int\n") == (first + "plus(1, 2);\n> 3 : int\n")


def test_mismatch_large_table():
    # A table of 80,000 rows that does not match: the expected rows are
    # in reverse order, and one is wrong. When putting the rows in the
    # expected order took time quadratic in the number of rows, this
    # took over a minute.
    n = 80_000
    rows = "".join(f"| {i} |\n" for i in range(n - 1, 0, -1)) + "| -1 |\n"
    text = f"select x from range({n}) as t(x);\n+---+\n| x |\n+---+\n{rows}+---+\n"
    start = time.perf_counter()
    lines = output(text).splitlines()
    assert time.perf_counter() - start < 10
    expected = [str(i) for i in range(n - 1, -1, -1)]
    assert [line.strip("| ") for line in lines[4 : n + 4]] == expected


def test_row_count_is_not_output():
    # A table has no row count. The line "(1 row)", which earlier versions
    # of ost wrote after a table, starts a command, which never ends.
    text = "select 1 as x;\n+---+\n| x |\n+---+\n| 1 |\n+---+\n(1 row)\n"
    with pytest.raises(ScriptError, match="unterminated command"):
        run(text)


@pytest.mark.parametrize(
    ("setup", "dml", "value"),
    [
        ("insert into t values (1);\n", 'insert into t values (2) returning "Count";\n', 2),
        ("insert into t values (1);\n", 'update t set "Count" = 2 returning "Count";\n', 2),
        ("insert into t values (1);\n", 'delete from t returning "Count";\n', 1),
        (
            'insert into t values (1);\ncreate table s("Count" integer);\ninsert into s values (2);\n',
            'merge into t using s on t."Count" = s."Count" when not matched then insert values (s."Count") returning "Count";\n',
            2,
        ),
    ],
    ids=("insert", "update", "delete", "merge"),
)
def test_dml_returning_count_column_is_output(setup, dml, value):
    before_followup = 'create table t("Count" integer);\n' + setup + dml
    followup = 'update t set "Count" = 99;\n'
    expected = (
        "\n".join(
            [
                before_followup.rstrip("\n"),
                "+-------+",
                "| Count |",
                "+-------+",
                f"| {value:5} |",
                "+-------+",
                followup.rstrip("\n"),
            ]
        )
        + "\n"
    )
    assert run(before_followup + followup).output == expected


def test_value_type_must_match():
    assert not run("plus(1, 2);\n> 3 : double\n").passed


@pytest.mark.parametrize(
    "expression,other,family,other_family",
    [
        ("date '2024-02-29'", "'2024-02-29'", "date", "string"),
        ("null::date", "null::timestamp", "date", "timestamp"),
        ("null::timestamp", "null::timestamptz", "timestamp", "timestamptz"),
        ("1", "'1'", "integer", "string"),
    ],
)
@pytest.mark.parametrize("strict", [False, True])
def test_show_types_distinguishes_equal_cells(expression, other, family, other_family, strict):
    settings = 'set("matchStrict", true);\n' if strict else ""
    query = f"select {expression} as x;\n"
    changed = f"select {other} as x;\n"
    # Keep the same expected table while changing just the query.
    plain = output(settings + query)
    assert run(plain.replace(query, changed)).passed
    enabled = 'set("showTypes", true);\n'
    # A script switching on the check must acquire the type header.
    assert not run(enabled + plain).passed
    typed = output(enabled + settings + query)
    assert f"| {family} " in typed
    assert run(typed).passed
    result = run(typed.replace(query, changed))
    assert not result.passed
    assert f"| {other_family} " in result.output
    assert run(result.output).passed


def test_show_types_checks_empty_columns_by_position():
    text = 'set("showTypes", true);\nselect null::date as x, null::int as x where false;\n'
    table = "+--+--+\n|X|x|\n|date|integer|\n+--+--+\n+--+--+\n"
    assert run(text + table).passed
    for row in ("|integer|date|", "|date|", "|date||", "|date|integer|extra|", "|date|integer"):
        assert not run(text + table.replace("|date|integer|", row)).passed


def test_show_types_preserves_unordered_rows_and_multiplicity():
    text = 'set("showTypes", true);\nqueryUnordered(select * from (values (1), (1), (2)) as t(x));\n'
    table = "+--+\n|x|\n|integer|\n+--+\n|2|\n|1|\n|1|\n+--+\n"
    assert run(text + table).passed
    assert not run(text + table.replace("|1|", "|2|", 1)).passed
    assert not run(text.replace("queryUnordered", "queryOrdered") + table).passed
    assert not run(text.replace("true", "false") + table).passed
    assert not run(text + table.replace("|integer|\n", "")).passed


def test_show_types_uses_families_and_preserves_quoted_headers():
    text = 'set("showTypes", true);\nselect 1::integer as "a|b", null::decimal(9,2) as d;\n'
    script = output(text)
    assert '| "a|b"   | d       |' in script
    assert "| integer | decimal |" in script
    assert run(script.replace("1::integer", "1::bigint")).passed
    assert not run(script.replace("decimal(9,2)", "double")).passed


def test_show_types_does_not_leak_between_runs():
    query = "select null::date as d;\n"
    typed = output('set("showTypes", true);\n' + query)
    assert "| date |" in typed
    assert "| date |" not in output(query)
    assert 'property "showTypes" must be bool' in output('set("showTypes", 1);\n')


def test_show_types_in_expanded_query():
    text = 'set("showTypes", true);\nexecuteExpand(select null::date as d);\n'
    script = output(text)
    assert "| date |" in script
    assert run(script).passed
    assert not run(script.replace("| date |", "| time |")).passed


def test_two_blocks_do_not_match():
    text = "plus(1, 2);\n> 3 : int\n> 3 : int\n"
    assert output(text) == "plus(1, 2);\n> 3 : int\n"


def test_match_strict():
    text = 'set("matchStrict", true);\nplus(1, 2);\n>  3 : int\n'
    assert output(text).endswith("plus(1, 2);\n> 3 : int\n")


def test_match_strict_does_not_reorder_rows():
    # The database returns 1 then 2. Without matchStrict, the rows match
    # as a multiset; with it, the order of rows matters, so the script
    # fails, and the regenerated script has the database's order.
    query = "select * from (values (1), (2)) as t(x);\n"
    expected = "+---+\n| x |\n+---+\n| 2 |\n| 1 |\n+---+\n"
    actual = "+---+\n| x |\n+---+\n| 1 |\n| 2 |\n+---+\n"
    assert run(query + expected).passed
    strict = 'set("matchStrict", true);\n' + query
    result = run(strict + expected)
    assert not result.passed
    assert result.output == strict + actual
    assert run(result.output).passed


def test_raw_string():
    assert raw_string("a\nb") == "{|a\nb|}"
    assert raw_string("a\n b\n") == "{_|\na\n b\n|_}"
    assert raw_string("a|}\nb") == "{a|a|}\nb|a}"


def test_quote():
    assert quote("a\nb") == '"a\\nb"'
    assert quote("a\x7f\x85\u2028\u2029b") == '"a\\u007f\\u0085\\u2028\\u2029b"'
    assert quote("caf\u00e9") == '"caf\u00e9"'


@pytest.mark.parametrize(
    "columns",
    [
        ("a|b", "x"),
        ('"x"',),
        ("", "y"),
        (" a", "b "),
        ("a\nb",),
    ],
)
def test_table_header_round_trip(columns: tuple[str, ...]) -> None:
    families = tuple("string" for _ in columns)
    rows = (tuple(str(i) for i in range(len(columns))),)
    table = Table(columns, families, rows, False)
    rendered = render_table(table)
    parsed = parse_block(rendered)
    assert parsed is not None
    assert parsed.columns == columns
    assert parsed.rows == rows


def test_quoted_header_in_script():
    text = (
        'select 1 as "a|b", 2 as """x""";\n'
        "+-------+---------+\n"
        '| "a|b" | "\\"x\\"" |\n'
        "+-------+---------+\n"
        "|     1 |       2 |\n"
        "+-------+---------+\n"
    )
    result = run(text)
    assert result.passed
    assert result.output == text
    assert run(run('select 1 as "a|b";\n').output).passed


def test_format_real():
    assert format_real(0.1) == "0.1"
    # At the binary32 limit, the four-digit candidate 3.403e38 overflows
    # binary32; format_real must try higher precision, not raise.
    largest = 3.4028234663852886e38
    assert format_real(largest) == "3.4028235e+38"
    assert format_real(-largest) == "-3.4028235e+38"


def test_round_double_uses_positional_notation():
    assert round_double(0.0, 6) == "0.000000"
    assert round_double(0.0, 7) == "0.0000000"
    assert round_double(-1e-12, 7) == "0.0000000"
    assert round_double(-0.0, 7) == "0.0000000"
    assert round_double(1e-7, 7) == "0.0000001"
    assert round_double(-1e-7, 7) == "-0.0000001"
    assert round_double(0.25, 7) == "0.2500000"


def test_timeout():
    # A timeout fails the script, even if the expected output is the
    # error.
    sql = "select count(*) as c from range(100000000000) as a(x);\n"
    result = run(sql, timeout=0.1)
    assert result.output.endswith("> error: ost: timeout after 0.1 seconds\n")
    result = run(result.output, timeout=0.1)
    assert not result.passed
    assert result.fatal_errors == ((1, "timeout after 0.1 seconds"),)


def test_timeout_between_statements():
    # Each statement is fast, so the timeout almost always expires
    # between statements, when DuckDB ignores an interrupt.
    sql = "select 1 as x; " * 20000 + "select 2 as x;\n"
    result = run(sql, timeout=0.1)
    assert result.output.endswith("> error: ost: timeout after 0.1 seconds\n")
    assert result.fatal_errors == ((1, "timeout after 0.1 seconds"),)


@pytest.mark.parametrize(
    "timeout",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        -0.1,
        True,
        "nan",
        10**20,
        10**1000,
        math.nextafter(threading.TIMEOUT_MAX, math.inf),
    ],
)
def test_run_rejects_invalid_timeout(timeout):
    with pytest.raises(ValueError, match="within the supported timer range"):
        run("select 1;\n", timeout=timeout)


def test_run_accepts_the_largest_timeout():
    assert run("select 1;\n", timeout=threading.TIMEOUT_MAX).fatal_errors == ()


def test_run_accepts_zero_timeout_for_scripts_without_commands():
    assert run("", timeout=0).passed


def test_run_normalizes_negative_zero_timeout():
    result = run("select 1;\n", timeout=-0.0)

    assert result.fatal_errors == ((1, "timeout after 0 seconds"),)


def test_file_access(tmp_path, monkeypatch):
    # A script may read a file in the current directory or below, but
    # not one outside it, even in a directory whose name has the current
    # directory's as a prefix, or through a symbolic link.
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "in.txt").write_text("in\n")
    (tmp_path / "tree2").mkdir()
    (tmp_path / "tree2" / "out.txt").write_text("out\n")
    (root / "link.txt").symlink_to(tmp_path / "tree2" / "out.txt")
    monkeypatch.chdir(root)

    def read(path: str) -> str:
        return output(f"select content from read_text('{path}');\n")

    for path in ["sub/in.txt", str(root / "sub" / "in.txt")]:
        result = read(path)
        assert result.endswith('| "in\\n"  |\n+---------+\n'), path
    for path in [
        "../tree2/out.txt",
        str(tmp_path / "tree2" / "out.txt"),
        "link.txt",
        "/etc/passwd",
    ]:
        assert "> error: Permission Error: Cannot access file" in read(path), path


def test_file_access_root_and_script_dir(tmp_path, monkeypatch):
    # The root, not the current directory, limits access; a relative path
    # is also looked up in the script's directory; and a script directory
    # outside the root gives no access. (A relative path works only if the
    # current directory is under the root.)
    root = tmp_path / "root"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "beside.txt").write_text("beside\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("x\n")
    monkeypatch.chdir(root)

    def read(path: str, **kwargs) -> str:
        return run(f"select content from read_text('{path}');\n", **kwargs).output

    denied = "> error: Permission Error: Cannot access file"
    assert '"beside\\n"' in read("beside.txt", root=root, script_dir=scripts)
    assert denied in read(str(outside / "x.txt"), root=root)
    assert '"x\\n"' in read(str(outside / "x.txt"), root=tmp_path)
    assert denied in read("x.txt", root=root, script_dir=outside)

    # A script run by the ost function has the same root and directory.
    nested = "ost({|select content from read_text('beside.txt');\n|});\n"
    assert '"beside\\n"' in run(nested, root=root, script_dir=scripts).output
    x = outside / "x.txt"
    nested = f"ost({{|select content from read_text('{x}');\n|}});\n"
    assert "Permission Error" in run(nested, root=root, script_dir=scripts).output


def test_database_error_fails():
    # A database error fails the script, even if the expected output is
    # the error. An error that ost raises does not.
    message = "Catalog Error: Table with name nonexistent does not exist!"
    text = f"plus(1, 2);\n> 3 : int\nselect * from nonexistent;\n> error: {message}\n"
    result = run(text)
    assert result.output == text
    assert not result.passed
    [(line, whole)] = result.fatal_errors
    assert line == 3 and whole.splitlines()[0] == "database error: " + message
    assert "LINE 1: select * from nonexistent" in whole
    text = 'plus(1, "x");\n> error: ost: plus: expected an integer\n'
    assert run(text).passed


def test_database_error_in_nested_script_fails():
    text = "ost({|select * from nonexistent;\n|});\n"
    result = run(run(text).output)
    assert not result.passed
    [(line, whole)] = result.fatal_errors
    assert line == 1
    assert whole.startswith("database error: Catalog Error: Table with name")


@pytest.mark.parametrize(
    "command, message",
    [
        (
            "select * from read_text('/etc/passwd')",
            'Permission Error: Cannot access file "/etc/passwd"',
        ),
        (
            "select * from read_csv('/etc/passwd')",
            'Permission Error: Cannot access file "/etc/passwd"',
        ),
        (
            "select * from read_text('../../../../../../etc/passwd')",
            'Permission Error: Cannot access file "../../../../../../etc/passwd"',
        ),
        (
            "copy (select 1) to '/tmp/ost.csv'",
            'Permission Error: Cannot access file "/tmp/ost.csv"',
        ),
        # For ATTACH, DuckDB reports the path with symbolic links resolved;
        # on macOS, /tmp is a link to /private/tmp.
        (
            "attach '/tmp/ost.db'",
            f'Permission Error: Cannot access file "{os.path.realpath("/tmp/ost.db")}"',
        ),
        (
            "set enable_external_access = true",
            "Invalid Input Error: Cannot enable external access",
        ),
        (
            "set allowed_directories = ['/']",
            "Invalid Input Error: Cannot change allowed_directories",
        ),
    ],
)
def test_file_access_denied(command, message):
    # A script cannot read or write a file outside the root, nor enable
    # access to one. The database refuses, so the script fails.
    result = run(command + ";\n")
    assert not result.passed
    [(line, actual)] = result.fatal_errors
    assert line == 1 and actual.startswith("database error: " + message), actual


def test_execute_expand_database_error_fails():
    # If the expansion succeeds but executing it raises a database error,
    # the output is the expansion and the error, and the script fails.
    text = (
        'connect("scott");\n'
        'modelInline("m", {_|\n'
        "version: 0.3.0.dev0\n"
        "name: m\n"
        "datasets:\n"
        "  - name: staff\n"
        "    source: scott.emp\n"
        "    metrics:\n"
        "      - name: sum_sal\n"
        "        expression:\n"
        "          {sql: SUM(sal)}\n"
        "|_});\n"
        "executeExpand(select agg(sum_sal) from m.staff where nope = 1);\n"
    )
    result = run(text)
    assert "> {_|\nSELECT\n  SUM(sal)\n" in result.output
    assert "> error: Binder Error: Referenced column" in result.output
    [(line, message)] = result.fatal_errors
    assert line == 13 and message.startswith("database error: Binder Error")
    assert not run(result.output).passed


def test_query_expands_model_dataset_qualified_by_current_catalog():
    text = (
        'connect("scott");\n'
        'modelInline("scott_model", {_|\n'
        "version: 0.3.0.dev0\n"
        "name: scott_model\n"
        "datasets:\n"
        "  - name: emp\n"
        "    source: scott.emp\n"
        "|_});\n"
        "query(SELECT empno FROM memory.scott_model.emp ORDER BY empno LIMIT 1);\n"
        "+-------+\n"
        "| empno |\n"
        "+-------+\n"
        "|  7369 |\n"
        "+-------+\n"
    )

    result = run(text)

    assert result.passed
    assert result.output == text


def test_expand_initializes_catalog_when_no_connection_was_opened():
    text = (
        'modelInline("m", {_|\n'
        "version: 0.3.0.dev0\n"
        "name: m\n"
        "datasets:\n"
        "  - name: d\n"
        "    source: SELECT 42 AS answer\n"
        "|_});\n"
        "expand(SELECT answer FROM memory.m.d);\n"
    )

    result = run(text)

    assert "FROM (" in result.output
    assert "SELECT 42 AS answer" in result.output
    expanded = result.output.split("> {_|", maxsplit=1)[1]
    assert "FROM memory.m.d" not in expanded


def test_rollback_recovers_after_failed_query_in_transaction():
    text = """begin;
select * from nope;
rollback;
select 1 as x;
+---+
| x |
+---+
| 1 |
+---+
"""

    result = run(text)

    assert result.output.endswith(text[text.index("rollback;") :])
    assert "TransactionContext Error" not in result.output
    assert len(result.fatal_errors) == 1
    assert result.fatal_errors[0][1].startswith("database error: Catalog Error:")


def test_model_file(tmp_path, monkeypatch):
    # modelFile finds a model beside the script, even if the current
    # directory is outside the root, as when CI runs the compliance
    # scripts from the root of the repository with -d compliance. It
    # refuses a file outside the root, even through a symbolic link.
    root = tmp_path / "root"
    (root / "q").mkdir(parents=True)
    model = "version: 0.3.0.dev0\nname: m\ndatasets:\n  - name: d\n    source: t\n"
    (root / "q" / "m.yaml").write_text(model)
    (tmp_path / "out.yaml").write_text(model)
    (root / "q" / "link.yaml").symlink_to(tmp_path / "out.yaml")
    monkeypatch.chdir(tmp_path)

    def load(path: str) -> str:
        text = f'modelFile("m", "{path}");\n'
        return run(text, root=root, script_dir=root / "q").output

    assert load("m.yaml") == 'modelFile("m", "m.yaml");\n'
    assert "not under the -d directory" in load("link.yaml")
    assert "not under the -d directory" in load("out.yaml")


def test_model_file_parses_json_by_suffix(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    document = {
        "version": "0.3.0.dev0",
        "name": "m",
        "datasets": [{"name": "d", "source": "source_table"}],
    }
    (root / "model.JSON").write_text(json.dumps(document), encoding="utf-8")
    (root / "trailing-comma.json").write_text(json.dumps(document)[:-1] + ",}", encoding="utf-8")
    duplicate = json.dumps(document).replace('"name": "m"', '"name": "m", "name": "other"')
    (root / "duplicate.json").write_text(duplicate, encoding="utf-8")
    exponent = json.dumps({**document, "description": "1e3"}).replace('"1e3"', "1e3")
    (root / "numeric-description.json").write_text(exponent, encoding="utf-8")

    def run_file(path: str) -> str:
        return run(f'modelFile("m", "{path}");\n', root=root, script_dir=root).output

    assert run_file("model.JSON") == 'modelFile("m", "model.JSON");\n'
    assert "> error:" in run_file("trailing-comma.json")
    assert "duplicate key" in run_file("duplicate.json")
    assert "description" in run_file("numeric-description.json")

    after_failure = run(
        'modelFile("m", "model.JSON");\nmodelFile("m", "trailing-comma.json");\nexpand(select * from m.d);\n',
        root=root,
        script_dir=root,
    ).output
    assert "source_table AS d" in after_failure


def test_custom_function():
    functions = {"twice": Function((Kind.STRING,), lambda session, s: s + s)}
    result = run('twice("ab");\n', functions=functions)
    assert result.output == 'twice("ab");\n> "abab" : string\n'


def test_malformed():
    with pytest.raises(ScriptError) as e:
        ossie_ost.run("select 1; \n", "x.ost")
    assert str(e.value) == "x.ost:1:10: trailing space"


def test_byte_order_mark():
    with pytest.raises(ScriptError) as e:
        ossie_ost.run("\ufeffselect 1;\n", "x.ost")
    assert str(e.value) == "x.ost:1:1: byte-order mark"


@pytest.mark.parametrize("name", ["history", "retail", "stores"])
def test_fixture_matches_compliance(name):
    # The fixtures of connect("history"), connect("retail") and
    # connect("stores") have the statements of the wide table compliance
    # data, without its comments and its DROP SCHEMA.
    def statements(text: str) -> list[str]:
        lines = [line for line in text.splitlines() if line.strip() and not line.startswith("--")]
        return [line for line in lines if not line.startswith("DROP SCHEMA")]

    compliance = Path(__file__).parents[2] / "compliance" / "wide_table" / name / f"{name}.sql"
    fixture = resources.files("ossie_ost").joinpath(f"fixtures/{name}.sql")
    assert statements(fixture.read_text(encoding="utf-8")) == statements(compliance.read_text(encoding="utf-8"))


def test_compliance_skips_name_an_issue():
    """Each skip in a compliance script names the issue that tracks its gap."""
    root = Path(__file__).parents[2] / "compliance"
    skip = re.compile(r'^skip\("(.*)"\);$', re.MULTILINE)
    scripts = [p for p in sorted(root.rglob("*.ost")) if "target" not in p.relative_to(root).parts]
    reasons = [(p.name, r) for p in scripts for r in skip.findall(p.read_text())]
    bad = [(name, r) for name, r in reasons if not re.fullmatch(r"https://github\.com/apache/ossie/issues/\d+", r)]
    assert not bad


def test_count_skipped_commands():
    assert run('skip(" ");\nplus(1, 2);\n').skipped == 0
    assert run('skip("last");\n').skipped == 0
    assert run('skip("first");\nskip("second");\nplus(1, 2);\n').skipped == 1
    assert run('ost({|skip("nested");\nplus(1, 2);\n|});\n').skipped == 1
