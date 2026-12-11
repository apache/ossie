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

from pathlib import Path

import duckdb
import pytest

from ossie_ost.expander import Catalog, expand, references

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def connection():
    with duckdb.connect() as connection:
        connection.execute((ROOT / "ost/src/ossie_ost/fixtures/scott.sql").read_text())
        yield connection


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


@pytest.mark.parametrize(
    "limit",
    ["LIMIT 20%", "LIMIT +20%", "LIMIT (20)%", "LIMIT +(20)%", "LIMIT 20 PERCENT", "LIMIT +2 OFFSET +1"],
)
def test_limit_matches_physical_sql(limit, connection):
    # DuckDB accepts PERCENT only after a number, and % after any expression.
    query = f"SELECT ename FROM m.staff ORDER BY ename {limit}"
    expected = connection.execute(query.replace("m.staff", "scott.emp")).fetchall()

    assert connection.execute(expand(query, staff_catalog())).fetchall() == expected


@pytest.mark.parametrize("limit", ["LIMIT +20 PERCENT", "LIMIT (20) PERCENT"])
def test_limit_percent_after_an_expression_is_rejected(limit, connection):
    sql = expand(f"SELECT ename FROM m.staff ORDER BY ename {limit}", staff_catalog())

    with pytest.raises(duckdb.ParserException):
        connection.execute(sql)


def test_pivot_with_several_aggregations_and_unary_plus_matches_physical_sql(connection):
    query = (
        "SELECT * FROM (SELECT deptno, job, sal FROM m.staff) PIVOT (SUM(sal + +1), COUNT(*) FOR deptno IN (10, 20)) ORDER BY job"
    )
    expected = connection.execute(query.replace("m.staff", "scott.emp")).fetchall()

    assert connection.execute(expand(query, staff_catalog())).fetchall() == expected


def test_pivot_with_several_aggregations_and_unary_plus_without_a_model_is_left_to_duckdb():
    query = "SELECT * FROM (SELECT 1 AS y, 1 AS z) t PIVOT (SUM(y + +1), COUNT(*) FOR z IN (1, 2))"

    assert not references(query, staff_catalog())
