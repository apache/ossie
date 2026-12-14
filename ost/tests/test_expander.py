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

import duckdb
import pytest

from ossie_ost.expander import Catalog, expand


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "select count(*) from m.dept",
            ["FROM scott.dept"],
        ),
        (
            """
            select agg(sum_sal)
            from m.staff
            where deptno in (
                select deptno from m.dept where loc = 'DALLAS'
            )
            """,
            ["FROM scott.dept", "FROM scott.emp AS staff", "SUM(sal)"],
        ),
        (
            """
            select dname, count(*) as c
            from m.emp join m.dept using (deptno)
            group by dname
            """,
            ["FROM scott.emp", "JOIN scott.dept"],
        ),
    ],
)
def test_dataset_without_metrics(sql, expected):
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: dept
    source: scott.dept
  - name: emp
    source: scott.emp
  - name: staff
    source: scott.emp
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
""",
    )

    result = expand(sql, catalog)

    for fragment in expected:
        assert fragment in result

    assert "FROM m.dept" not in result
    assert "FROM m.emp" not in result
    assert "JOIN m.dept" not in result


def staff_catalog():
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
""",
    )
    return catalog


@pytest.fixture
def staff_connection():
    with duckdb.connect() as db:
        db.execute("CREATE SCHEMA scott")
        db.execute("CREATE TABLE scott.emp AS SELECT * FROM (VALUES (10, 10), (10, 20), (20, 40)) t(deptno, sal)")
        yield db


@pytest.mark.parametrize("items", ["0 AS sal, t.*", "t.*, 0 AS sal", "0 AS sal, *", "*, 0 AS sal", "0 AS sal, sum_sal"])
@pytest.mark.parametrize("cte", [False, True])
def test_star_keeps_a_hidden_measure_input_separate(items, cte, staff_connection):
    source = "SELECT sum_sal FROM m.staff"
    prefix = f"WITH t AS ({source}) " if cte else ""
    relation = "t" if cte else f"({source}) t"
    query = f"{prefix}SELECT SUM(sal), AGG(sum_sal) FROM (SELECT {items} FROM {relation}) u"

    assert staff_connection.execute(expand(query, staff_catalog())).fetchall() == [(0, 70)]


@pytest.mark.parametrize("items", ["0 AS sal, t.*", "t.*, 0 AS sal", "0 AS sal, *", "0 AS sal, deptno, s"])
@pytest.mark.parametrize(
    ("prefix", "relation"),
    [
        ("", "(SELECT * FROM (SELECT deptno, sum_sal AS s FROM m.staff) v) t"),
        ("WITH v AS (SELECT deptno, sum_sal AS s FROM m.staff), t AS (SELECT v.* FROM v) ", "t"),
        ("WITH v AS (SELECT deptno, sum_sal AS s FROM m.staff), w AS (SELECT * FROM v) ", "(SELECT w.* FROM w) t"),
    ],
)
def test_plain_star_forwards_logical_names_through_subqueries(prefix, relation, items, staff_connection):
    query = f"{prefix}SELECT deptno, SUM(sal), AGG(s) FROM (SELECT {items} FROM {relation}) u GROUP BY deptno ORDER BY deptno"
    assert staff_connection.execute(expand(query, staff_catalog())).fetchall() == [(10, 0, 30), (20, 0, 40)]


@pytest.mark.parametrize("items", ["0 AS sal, t.*", "t.*, 0 AS sal"])
@pytest.mark.parametrize("forward", ["1 AS label, v.*", "v.*, 1 AS label", "*, 1 AS label", "deptno AS d2, *"])
@pytest.mark.parametrize("cte", [False, True])
def test_star_with_other_items_forwards_logical_names(cte, forward, items, staff_connection):
    # The forwarding SELECT outputs its own items and the logical names of
    # v, but not sal, which backs the measure s.
    source = "SELECT deptno, sum_sal AS s FROM m.staff"
    prefix = f"WITH v AS ({source}), t AS (SELECT {forward} FROM v) " if cte else ""
    relation = "t" if cte else f"(SELECT {forward} FROM ({source}) v) t"
    query = f"{prefix}SELECT deptno, SUM(sal), AGG(s) FROM (SELECT {items} FROM {relation}) u GROUP BY deptno ORDER BY deptno"
    assert staff_connection.execute(expand(query, staff_catalog())).fetchall() == [(10, 0, 30), (20, 0, 40)]


def test_expanded_star_forwards_logical_names(staff_connection):
    # The inner SELECT expands t.* and projects s through "s$sal". The outer
    # star must not see that backing column either.
    inner = "SELECT 0 AS sal, t.* FROM (SELECT deptno, sum_sal AS s FROM m.staff) t"
    query = f'SELECT deptno, SUM("s$sal"), AGG(s) FROM (SELECT 1 AS "s$sal", u.* FROM ({inner}) u) w GROUP BY 1 ORDER BY 1'
    assert staff_connection.execute(expand(query, staff_catalog())).fetchall() == [(10, 2, 30), (20, 1, 40)]


@pytest.mark.parametrize(
    ("items", "outer", "expected"),
    [
        ('0 AS "SAL", t.*', "deptno, SUM(sal), AGG(s)", [(10, 0, 30), (20, 0, 40)]),
        ('0 AS sal, 1 AS "S$SAL", t.*', 'deptno, SUM("S$SAL"), AGG(s)', [(10, 2, 30), (20, 1, 40)]),
        ("1 AS label, t.*", "deptno, SUM(label), AGG(s)", [(10, 2, 30), (20, 1, 40)]),
        ("t.*", "deptno, AGG(s)", [(10, 30), (20, 40)]),
        ("0 AS sal, deptno, s", "deptno, SUM(sal), AGG(s)", [(10, 0, 30), (20, 0, 40)]),
    ],
)
def test_star_retains_fields_and_renamed_measures(items, outer, expected, staff_connection):
    query = f"SELECT {outer} FROM (SELECT {items} FROM (SELECT deptno, sum_sal AS s FROM m.staff) t) u GROUP BY deptno ORDER BY 1"

    assert staff_connection.execute(expand(query, staff_catalog())).fetchall() == expected


def _positions_catalog():
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
      - name: staff_count
        expression:
          sql: COUNT(*)
      - name: sum_both
        expression:
          sql: SUM(sal + deptno)
""",
    )
    return catalog


@pytest.mark.parametrize(
    ("items", "relation", "order"),
    [
        # The measure's input column moves to the end of the list.
        ("deptno, sum_sal, -deptno AS d", "m.staff", "3"),
        ("sum_sal, -deptno AS d", "m.staff", "2"),
        ("deptno, sum_sal, -deptno AS d", "m.staff", "(3)"),
        ("deptno, sum_sal, -deptno AS d", "m.staff", "3, 1"),
        # A measure with no input column, one whose input column the list
        # already has, and one with two input columns.
        ("staff_count, sum_sal, -deptno AS d", "m.staff", "3"),
        ("sum_sal, sal, -deptno AS d", "m.staff", "3"),
        ("sum_both, sum_sal, -deptno AS d", "m.staff", "3"),
        # A star that an alias of a hidden measure input expands.
        ("t.*, -deptno AS sal", "(SELECT deptno, sum_sal FROM m.staff) t", "3"),
    ],
)
def test_order_by_position_names_the_item_as_written(items, relation, order, staff_connection):
    # Only the row of department 20 sorts first by -deptno.
    query = f"SELECT AGG(sum_sal) FROM (SELECT {items} FROM {relation} ORDER BY {order} LIMIT 1) u"

    assert staff_connection.execute(expand(query, _positions_catalog())).fetchall() == [(40,)]


def test_order_by_position_keeps_its_direction_and_null_order():
    query = "SELECT deptno, sum_sal, -deptno AS d FROM m.staff ORDER BY 3 DESC NULLS FIRST, 1"

    assert "ORDER BY 2 DESC NULLS FIRST, 1" in " ".join(expand(query, _positions_catalog()).split())


def test_order_by_unary_plus_is_not_a_position():
    query = "SELECT deptno, sum_sal, -deptno AS d FROM m.staff ORDER BY +3"

    assert "ORDER BY +3" in " ".join(expand(query, _positions_catalog()).split())


@pytest.mark.parametrize("order", ["2", "0", "-1", "(-1)"])
def test_order_by_position_outside_the_select_list_is_rejected(order):
    # After projection, the list is sal, deptno, so position 2 would sort by deptno.
    query = f"SELECT sum_both FROM m.staff ORDER BY {order}"

    with pytest.raises(ValueError, match=rf"ORDER BY position {order.strip('()')} is outside the SELECT list"):
        expand(query, _positions_catalog())


@pytest.mark.parametrize(
    "sql",
    [
        "select agg(sum_sal) from (select distinct deptno, sum_sal from m.staff) t",
        "select agg(sum_sal) from (select distinct * from m.staff) t",
    ],
)
def test_distinct_rejects_measure_pass_through(sql):
    # Spec 7.8: DISTINCT over an unevaluated measure is rejected.
    with pytest.raises(ValueError, match="DISTINCT over unevaluated measure sum_sal"):
        expand(sql, staff_catalog())


def test_distinct_allows_fields_and_evaluated_measures():
    assert "DISTINCT" in expand("select distinct deptno from m.staff", staff_catalog())
    assert "SUM(sal)" in expand("select distinct agg(sum_sal) from m.staff", staff_catalog())


@pytest.mark.parametrize(
    "sql, message",
    [
        (
            "(SELECT sum_sal FROM m.staff) UNION ALL (SELECT sum_sal FROM m.staff)",
            "UNION ALL over unevaluated measure sum_sal",
        ),
        (
            "SELECT sum_sal FROM m.staff UNION SELECT sum_sal FROM m.staff",
            "UNION over unevaluated measure sum_sal",
        ),
        (
            "(SELECT sum_sal FROM m.staff) INTERSECT (SELECT sum_sal FROM m.staff)",
            "INTERSECT over unevaluated measure sum_sal",
        ),
        (
            "SELECT sum_sal FROM m.staff EXCEPT SELECT sum_sal FROM m.staff",
            "EXCEPT over unevaluated measure sum_sal",
        ),
        (
            "SELECT * FROM m.staff UNION ALL SELECT * FROM m.staff",
            "UNION ALL over unevaluated measure sum_sal",
        ),
        (
            "WITH t AS (SELECT sum_sal FROM m.staff) SELECT * FROM t UNION ALL SELECT * FROM t",
            "UNION ALL over unevaluated measure sum_sal",
        ),
    ],
)
def test_set_operator_rejects_measure_pass_through(sql, message):
    with pytest.raises(ValueError, match=message):
        expand(sql, staff_catalog())


def test_set_operator_allows_fields_and_evaluated_measures():
    catalog = staff_catalog()
    assert "UNION ALL" in expand(
        "(SELECT deptno FROM m.staff) UNION ALL (SELECT deptno FROM m.staff)",
        catalog,
    )
    result = expand(
        "(SELECT AGG(sum_sal) AS s FROM m.staff) UNION ALL (SELECT AGG(sum_sal) AS s FROM m.staff)",
        catalog,
    )
    assert "UNION ALL" in result
    assert "SUM(sal)" in result


def _query_source_catalog(source: str) -> Catalog:
    catalog = Catalog()
    catalog.add_model(
        "q",
        f"""
version: 0.3.0.dev0
name: q
datasets:
  - name: clerks
    source: {source}
    primary_key: [empno]
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
""",
    )
    return catalog


@pytest.mark.parametrize(
    "source, expected",
    [
        # Issue 811, first symptom: one dot in the query was quoted as a
        # schema and a table. The Dataset schema (core-spec/spec.md)
        # allows source to be a query; the expansion must be a derived
        # table, as the issue's expected result states.
        (
            "SELECT empno, sal FROM scott.emp WHERE job = 'CLERK'",
            [
                "FROM (",
                "FROM scott.emp",
                "job = 'CLERK'",
                ") AS clerks",
            ],
        ),
        # Issue 811, second symptom: more than two dots raised
        # "too many values to unpack (expected 3, got 5)".
        (
            "SELECT e.empno, e.sal FROM scott.emp AS e WHERE e.job = 'CLERK'",
            [
                "FROM (",
                "FROM scott.emp AS e",
                "e.job = 'CLERK'",
                ") AS clerks",
            ],
        ),
        # A WITH query is still a query, so it is also a derived table.
        (
            "WITH c AS (SELECT empno, sal FROM scott.emp WHERE job = 'CLERK') SELECT * FROM c",
            [
                "FROM (",
                "WITH c AS (",
                "FROM scott.emp",
                ") AS clerks",
            ],
        ),
        # A UNION ALL source is a query (sqlglot: Union, not Select).
        # Checking only Select would send this back through to_table.
        (
            "SELECT empno, sal FROM scott.emp WHERE job = 'CLERK' "
            "UNION ALL SELECT empno, sal FROM scott.emp WHERE job = 'MANAGER'",
            [
                "FROM (",
                "FROM scott.emp",
                "UNION ALL",
                "job = 'CLERK'",
                "job = 'MANAGER'",
                ") AS clerks",
            ],
        ),
    ],
)
def test_query_source_becomes_a_derived_table(source, expected):
    result = expand("SELECT AGG(sum_sal) AS sum_sal FROM q.clerks", _query_source_catalog(source))
    for fragment in expected:
        assert fragment in result
    assert "FROM q.clerks" not in result
    # Read as a table name, a one-dot query is quoted as a schema and a
    # table (issue 811, first symptom).
    assert 'FROM "SELECT' not in result


def test_query_source_keeps_a_table_alias():
    # The query in issue 811, read under an explicit alias.
    result = expand(
        "SELECT AGG(sum_sal) AS sum_sal FROM q.clerks AS c",
        _query_source_catalog("SELECT empno, sal FROM scott.emp WHERE job = 'CLERK'"),
    )
    assert ") AS c" in result
    assert "AS clerks" not in result


def test_table_source_is_unchanged():
    # A table name must still be inlined as a table, as in every
    # existing expand script around scott.emp.
    result = expand(
        "SELECT AGG(sum_sal) AS sum_sal FROM q.clerks",
        _query_source_catalog("scott.emp"),
    )
    assert "FROM scott.emp AS clerks" in result
    assert "FROM (" not in result


@pytest.mark.parametrize(
    "source",
    [
        "(SELECT empno, sal FROM scott.emp WHERE job = 'CLERK')",
        "((SELECT empno, sal FROM scott.emp WHERE job = 'CLERK'))",
    ],
)
def test_parenthesized_query_source_has_one_pair_of_parentheses(source):
    # A source that is already a parenthesized subquery is a query
    # (sqlglot: Subquery, not Select). Parentheses with nothing after
    # them add nothing, so every such pair is dropped and the derived
    # table has a single pair.
    result = expand("SELECT AGG(sum_sal) AS sum_sal FROM q.clerks", _query_source_catalog(source))
    expected = "FROM (\n  SELECT\n    empno,\n    sal\n  FROM scott.emp\n  WHERE\n    job = 'CLERK'\n) AS clerks"
    assert expected in result
    assert "FROM (\n  (" not in result
    assert 'FROM "(' not in result


def test_unparseable_table_name_is_still_a_table():
    # scott.select does not parse as SQL (select is a keyword), but it
    # is a table name, scott."select", so it must expand as a table
    # (Dataset schema, core-spec/spec.md).
    result = expand(
        "SELECT AGG(sum_sal) AS sum_sal FROM q.clerks",
        _query_source_catalog("scott.select"),
    )
    assert 'FROM scott."select" AS clerks' in result
    assert "FROM (" not in result


@pytest.mark.parametrize(
    "source",
    [
        "(SELECT empno, sal FROM scott.emp ORDER BY sal DESC) LIMIT 3",
        "(SELECT empno, sal FROM scott.emp) ORDER BY sal DESC LIMIT 3",
    ],
)
def test_query_source_keeps_limit_inside_the_derived_table(source):
    # The source is a query, and its LIMIT is part of it. The LIMIT
    # must stay inside the derived table, so AGG sums the top three
    # salaries (11000.00, see tests/scripts/functions.ost), not all 14
    # (29025.00).
    result = expand("SELECT AGG(sum_sal) AS sum_sal FROM q.clerks", _query_source_catalog(source))
    assert "  LIMIT 3\n) AS clerks" in result
    assert result.rstrip().endswith(") AS clerks")


def test_unparseable_query_source_names_the_dataset():
    # The second query of issue 811 with a typo (WHER) is neither a
    # query nor a table name. The error must name the dataset and give
    # the first line of the parse error, not "too many values to
    # unpack" (issue 811, second symptom).
    with pytest.raises(ValueError, match=r"^dataset clerks: [^\n]*Unexpected token[^\n]*\Z"):
        expand(
            "SELECT AGG(sum_sal) AS sum_sal FROM q.clerks",
            _query_source_catalog("SELECT e.empno, e.sal FROM scott.emp AS e WHER e.job = 'CLERK'"),
        )


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("EXTRACT(DAYOFWEEK FROM hiredate)", "EXTRACT(ISODOW FROM hiredate)"),
        ("extract(dayofweek from hiredate)", "EXTRACT(ISODOW FROM hiredate)"),
        ("DATE_PART('dayofweek', hiredate)", "DATE_PART('isodow', hiredate)"),
        ("DATE_PART('DAYOFWEEK', hiredate)", "DATE_PART('isodow', hiredate)"),
        ("EXTRACT(DAYOFWEEK FROM hiredate) IN (6, 7)", "EXTRACT(ISODOW FROM hiredate) IN (6, 7)"),
    ],
)
def test_dayofweek_is_written_as_the_iso_day_number(expression: str, expected: str) -> None:
    # OSSIE_SQL_2026: DAYOFWEEK is Monday 1 to Sunday 7. DuckDB's
    # DAYOFWEEK is Sunday 0 to Saturday 6; its ISODOW is the ISO number.
    result = expand(f"SELECT {expression} AS x FROM m.staff", staff_catalog())
    assert f"  {expected} AS x\n" in result
    assert "DAYOFWEEK" not in result.upper()


@pytest.mark.parametrize(
    "expression",
    [
        "EXTRACT(YEAR FROM hiredate)",
        "EXTRACT(DAYOFYEAR FROM hiredate)",
        "EXTRACT(ISODOW FROM hiredate)",
        "DATE_PART('year', hiredate)",
        "DATE_PART('isodow', hiredate)",
    ],
)
def test_other_date_parts_are_unchanged(expression: str) -> None:
    result = expand(f"SELECT {expression} AS x FROM m.staff", staff_catalog())
    assert f"  {expression} AS x\n" in result


def test_dayofweek_in_a_metric_is_the_iso_day_number() -> None:
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
    metrics:
      - name: weekend_sal
        expression:
          sql: SUM(CASE WHEN EXTRACT(DAYOFWEEK FROM hiredate) IN (6, 7) THEN sal END)
""",
    )
    result = expand("SELECT AGG(weekend_sal) AS weekend_sal FROM m.staff", catalog)
    assert "EXTRACT(ISODOW FROM hiredate) IN (6, 7)" in result
    with duckdb.connect() as db:
        db.execute("CREATE SCHEMA scott")
        db.execute("CREATE TABLE scott.emp(hiredate DATE, sal INTEGER)")
        db.execute("INSERT INTO scott.emp VALUES ('2026-12-05', 40), ('2026-12-06', 100), ('2026-12-07', 1)")
        assert db.execute(result).fetchone() == (140,)


def test_extract_dayofweek_preserves_other_duckdb_weekday_spellings() -> None:
    day = "DATE '2026-12-06'"
    result = expand(
        f"SELECT EXTRACT(DAYOFWEEK FROM {day}), DATE_PART('dayofweek', {day}), EXTRACT(DOW FROM {day}), DAYOFWEEK({day})",
        Catalog(),
    )
    with duckdb.connect() as db:
        assert db.execute(result).fetchone() == (7, 7, 0, 0)


@pytest.mark.parametrize(
    "expression, sunday",
    [
        ("EXTRACT(DAYOFWEEK FROM {})", 7),
        ("DATE_PART('dayofweek', {})", 7),
        ("EXTRACT(DOW FROM {})", 0),
        ("EXTRACT(DW FROM {})", 0),
        ("EXTRACT(WEEKDAY FROM {})", 0),
        ("DATEPART('dayofweek', {})", 0),
        ("DAYOFWEEK({})", 0),
    ],
)
def test_weekday_numbers_survive_a_second_expansion(expression: str, sunday: int) -> None:
    # executeLower expands the SQL that the lowering wrote in the same
    # dialect, so the expander must read back what it writes.
    once = expand("SELECT " + expression.format("DATE '2026-12-06'"), Catalog())
    twice = expand(once, Catalog())
    with duckdb.connect() as db:
        assert db.execute(once).fetchone() == (sunday,)
        assert db.execute(twice).fetchone() == (sunday,)


@pytest.mark.parametrize(
    "expression, expected",
    [
        (
            "GREATEST(sal, comm)",
            "CASE WHEN sal IS NULL OR comm IS NULL THEN NULL ELSE GREATEST(sal, comm) END",
        ),
        (
            "least(sal, comm, 1000)",
            "CASE WHEN sal IS NULL OR comm IS NULL OR 1000 IS NULL THEN NULL ELSE LEAST(sal, comm, 1000) END",
        ),
        (
            "GREATEST(sal + comm, sal)",
            "CASE WHEN (sal + comm) IS NULL OR sal IS NULL THEN NULL ELSE GREATEST(sal + comm, sal) END",
        ),
    ],
)
def test_greatest_and_least_are_null_if_any_argument_is_null(expression: str, expected: str) -> None:
    # OSSIE_SQL_2026: GREATEST and LEAST are the functions of SQL:2023
    # feature T054, NULL if any argument is NULL. DuckDB's skip NULLs.
    result = expand(f"SELECT {expression} AS x FROM m.staff", staff_catalog())
    assert f"  {expected} AS x\n" in result


def test_greatest_and_least_are_wrapped_once_on_a_second_expansion() -> None:
    # executeLower expands the SQL that the lowering wrote in the same
    # dialect, so a call the expander already wrapped stays as it is.
    once = expand("SELECT GREATEST(sal, comm) AS g, LEAST(comm, sal, 1000) AS l FROM m.staff", staff_catalog())
    twice = expand(once, staff_catalog())
    # The second expansion may lay the CASE out on several lines.
    for sql in (once, twice):
        assert sql.count("CASE") == 2
        assert "ELSE CASE" not in " ".join(sql.split())
