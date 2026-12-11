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


@pytest.mark.parametrize(
    ("sql", "name"),
    [
        ("select sum_sal from m.staff union all select sum_sal from m.staff", "sum_sal"),
        ("select sum_sal from m.staff union select sum_sal from m.staff", "sum_sal"),
        ("select sum_sal from m.staff intersect select sum_sal from m.staff", "sum_sal"),
        ("select sum_sal from m.staff except select sum_sal from m.staff", "sum_sal"),
        ("(select sum_sal from m.staff) union (select sum_sal from m.staff)", "sum_sal"),
        ("with t as (select sum_sal from m.staff) select * from t union all select * from t", "sum_sal"),
        # The measure is named by the output name it passes through under.
        ("select sum_sal as total from m.staff union all select sum_sal as total from m.staff", "total"),
    ],
)
def test_set_operation_rejects_measure_pass_through(sql, name):
    # Spec 7.8: a set operator appends or compares whole rows, which an
    # unevaluated measure has no value for. UNION over the measure's input
    # column answers instead of failing: it deduplicates raw salaries.
    with pytest.raises(ValueError, match="set operation over unevaluated measure " + name):
        expand(sql, staff_catalog())


@pytest.mark.parametrize(
    "sql",
    [
        # 7.8: the same operators are valid over fields alone,
        "select deptno from m.staff union all select deptno from m.staff",
        # and over a measure that AGG has evaluated.
        "select agg(sum_sal) as total from m.staff union all select agg(sum_sal) as total from m.staff",
        "select agg(sum_sal) from m.staff except select agg(sum_sal) from m.staff",
    ],
)
def test_set_operation_allows_fields_and_evaluated_measures(sql):
    assert "UNION" in (result := expand(sql, staff_catalog())) or "EXCEPT" in result


def test_distinct_allows_fields_and_evaluated_measures():
    assert "DISTINCT" in expand("select distinct deptno from m.staff", staff_catalog())
    assert "SUM(sal)" in expand("select distinct agg(sum_sal) from m.staff", staff_catalog())


@pytest.mark.parametrize(
    "sql, message",
    [
        # R1: a measure as the operand of a scalar operator or function.
        ("select upper(sum_sal) from m.staff", "measure sum_sal as the operand of a scalar"),
        ("select sum_sal + 1 from m.staff", "measure sum_sal as the operand of a scalar"),
        ("select -sum_sal from m.staff", "measure sum_sal as the operand of a scalar"),
        ("select cast(sum_sal as varchar) from m.staff", "measure sum_sal as the operand of a scalar"),
        ("select case when sum_sal > 0 then 1 end from m.staff", "measure sum_sal as the operand of a scalar"),
        ("select sum(sum_sal) over () from m.staff", "measure sum_sal as the operand of a scalar"),
        ("select staff.sum_sal + 1 from m.staff", "measure staff.sum_sal as the operand of a scalar"),
        # R2: only AGG converts a measure, so a standard aggregate over one
        # is named, since writing SUM for AGG is the likely mistake.
        ("select sum(sum_sal) from m.staff", "measure sum_sal as the argument of SUM; use AGG"),
        ("select avg(sum_sal) from m.staff", "measure sum_sal as the argument of AVG; use AGG"),
        ("select count(distinct sum_sal) from m.staff", "measure sum_sal as the argument of COUNT; use AGG"),
        # sqlglot keeps no record of the spelling a known aggregate was
        # written with, so the canonical name is reported.
        ("select string_agg(sum_sal) from m.staff", "measure sum_sal as the argument of GROUP_CONCAT; use AGG"),
        # A function that sqlglot does not know as an aggregate is read as
        # the scalar function it may well be.
        ("select my_custom_agg(sum_sal) from m.staff", "measure sum_sal as the operand of a scalar"),
        # A correlated reference is caught however deep it is nested, and
        # from every clause of the subquery that holds it.
        (
            "select deptno from m.staff as e where exists "
            "(select 1 from scott.dept d where exists (select 1 from scott.t z where z.k = e.sum_sal))",
            "measure e.sum_sal in a subquery",
        ),
        (
            "select deptno from m.staff as e where exists (select 1 from scott.dept d group by e.sum_sal)",
            "measure e.sum_sal in a subquery",
        ),
        # R1: a measure as a predicate or a grouping key.
        ("select deptno from m.staff where sum_sal > 0", "unevaluated measure sum_sal in WHERE"),
        ("select deptno from m.staff group by deptno having sum_sal > 0", "unevaluated measure sum_sal in HAVING"),
        ("select count(*) from m.staff group by sum_sal", "unevaluated measure sum_sal in GROUP BY"),
        ("select deptno, sum_sal from m.staff order by sum_sal", "unevaluated measure sum_sal in ORDER BY"),
        # An alias on the measure itself does not shadow it: both spellings of
        # the same select item read the same measure in ORDER BY.
        ("select deptno, sum_sal as sum_sal from m.staff order by sum_sal", "measure sum_sal in ORDER BY"),
        # A sort position references a select item, so it reads the measure
        # passing through there, which ordering by its input column would not.
        ("select sum_sal from m.staff order by 1", "measure sum_sal in ORDER BY 1"),
        ("select deptno, sum_sal from m.staff order by 2, 1", "measure sum_sal in ORDER BY 2"),
        ("select sum_sal as total from m.staff order by 1", "measure sum_sal in ORDER BY 1"),
        # A subquery that reads a measure of the enclosing relation reads it
        # as the enclosing query would.
        (
            "select deptno from m.staff as e where exists (select 1 from scott.dept d where d.deptno = e.sum_sal)",
            "measure e.sum_sal in a subquery",
        ),
        ("select deptno, (select max(x) from scott.t where x = e.sum_sal) from m.staff as e", "measure e.sum_sal in a subquery"),
        # An alias is another name for the measure passing through under it.
        ("select sum_sal as total from m.staff order by total", r"measure total \(sum_sal\) in ORDER BY"),
        ("select deptno, sum_sal as total from m.staff where total > 0", r"measure total \(sum_sal\) in WHERE"),
        ("select sum_sal as total, total + 1 from m.staff", r"measure total \(sum_sal\) as the operand of a scalar"),
        # A star projects the measures of the relation too.
        ("select *, agg(sum_sal) as s from m.staff group by deptno", "aggregated query: sum_sal"),
        ("select staff.*, agg(sum_sal) as s from m.staff as staff group by deptno", "aggregated query: sum_sal"),
        # 7.2 and 7.4: a measure passing through a query that aggregates.
        ("select deptno, sum_sal from m.staff group by deptno", "aggregated query: sum_sal"),
        ("select deptno, sum_sal from m.staff group by all", "aggregated query: sum_sal"),
        ("select sum_sal, count(*) from m.staff", "aggregated query: sum_sal"),
        ("select agg(sum_sal) as s, sum_sal from m.staff", "aggregated query: sum_sal"),
        ("select * from m.staff group by all", "aggregated query: sum_sal"),
        # A measure that reaches the same uses through a view.
        ("with v as (select deptno, sum_sal from m.staff) select sum_sal + 1 from v", "operand of a scalar"),
        ("with v as (select deptno, sum_sal from m.staff) select deptno, sum_sal from v group by deptno", "aggregated query"),
    ],
)
def test_rejects_a_measure_read_as_a_value(sql, message):
    # Spec 4.1 R1, 7.1, 7.2 and 7.4: SQL's operators and clauses are not
    # defined on a measure, and a query that aggregates has nothing to group
    # an unevaluated one by, so each of these is rejected at analysis time
    # rather than expanded into SQL whose measure is a missing column.
    with pytest.raises(ValueError, match=message):
        expand(sql, staff_catalog())


@pytest.mark.parametrize(
    "sql, expected",
    [
        # 7.1: a measure passes through an unaggregated select list.
        ("select deptno, sum_sal from m.staff", "sal"),
        ("select sum_sal as total from m.staff", "sal"),
        # 7.2: AGG evaluates it, and its value is an ordinary column after that.
        ("select agg(sum_sal) + 1 from m.staff", "SUM(sal) + 1"),
        ("select upper(cast(agg(sum_sal) as varchar)) from m.staff", "SUM(sal)"),
        ("select deptno, agg(sum_sal) from m.staff group by deptno", "SUM(sal)"),
        # 7.5: AGG may stand in HAVING and ORDER BY.
        ("select deptno from m.staff group by deptno having agg(sum_sal) > 0", "SUM(sal) > 0"),
        ("select deptno from m.staff group by deptno order by agg(sum_sal)", "SUM(sal)"),
        # An output alias shadows the measure in the clauses that read it.
        ("select sal as sum_sal from m.staff order by sum_sal", "sal AS sum_sal"),
        # A star passes the measures through, which an unaggregated query may.
        ("select * from m.staff", "*"),
        # A sort position that reads a column, or an evaluated measure.
        ("select deptno, sum_sal from m.staff order by 1", "ORDER BY\n  1"),
        ("select deptno, agg(sum_sal) as s from m.staff group by deptno order by 2", "ORDER BY\n  2"),
        # A sort position out of range is SQL's own error, not a measure's.
        ("select sum_sal from m.staff order by 0", "ORDER BY\n  0"),
        ("select sum_sal from m.staff order by 99", "ORDER BY\n  99"),
        # An expression is not a sort position, whatever it evaluates to.
        ("select sum_sal from m.staff order by 1 + 0", "1 + 0"),
        # A subquery that reads a field of the enclosing relation, not a measure.
        (
            "select deptno from m.staff as e where exists (select 1 from scott.dept d where d.deptno = e.deptno)",
            "d.deptno = e.deptno",
        ),
        # An output alias that shadows a measure name, over an expression that
        # is not that measure.
        ("select agg(sum_sal) as sum_sal from m.staff order by sum_sal", "SUM(sal) AS sum_sal"),
        # A column of another relation that is only named like a measure.
        ("select sum_sal from (select sal as sum_sal from scott.emp) t where sum_sal > 0", "sum_sal > 0"),
    ],
)
def test_allows_a_measure_that_passes_through_or_is_evaluated(sql, expected):
    assert expected in expand(sql, staff_catalog())


@pytest.mark.parametrize(
    "sql, message",
    [
        ("select deptno from m.staff where agg(sum_sal) > 0 group by deptno", r"AGG\(sum_sal\) in WHERE"),
        ("select deptno from m.staff group by agg(sum_sal)", r"AGG\(sum_sal\) in GROUP BY"),
    ],
)
def test_rejects_agg_where_a_standard_aggregate_may_not_stand(sql, message):
    # Spec 6 and 7.3: AGG is an aggregate function, so WHERE and GROUP BY
    # cannot hold one, and the diagnostic points at HAVING as the spec does.
    with pytest.raises(ValueError, match=message):
        expand(sql, staff_catalog())


def test_allows_a_measure_whose_expression_names_a_column_of_that_name():
    # Replacing AGG(comm) with SUM(comm), and projecting a measure that
    # passes through, put the columns the measure needs into the query, and
    # one of them is named after the measure itself. A column the expander
    # wrote is not the query reading a measure as a value, so the check runs
    # on the query as written.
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
      - name: comm
        expression:
          sql: SUM(comm)
""",
    )

    assert "SUM(comm)" in expand("select agg(comm) from m.staff", catalog)
    assert "comm" in expand("select comm from m.staff", catalog)


def test_allows_agg_in_a_scalar_subquery_of_where():
    # Spec 7.3: the aggregate belongs to the subquery, not to the WHERE.
    sql = "select deptno from m.dept where (select agg(sum_sal) from m.staff) > 0"
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: dept
    source: scott.dept
  - name: staff
    source: scott.emp
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
""",
    )

    assert "SUM(sal)" in expand(sql, catalog)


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
