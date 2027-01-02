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

from ossie.models import OssieDialectExpression, OssieExpression
from ossie_ost.expander import Catalog, expand, expression_dialect, expression_text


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


def test_dataset_with_current_catalog_is_expanded():
    catalog = Catalog(current_catalog="memory")
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
""",
    )

    result = expand("SELECT empno FROM MEMORY.m.staff", catalog)

    assert "FROM scott.emp" in result
    assert "MEMORY.m.staff" not in result


def test_dataset_with_other_catalog_is_not_expanded():
    catalog = Catalog(current_catalog="memory")
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
""",
    )

    result = expand("SELECT empno FROM other.m.staff", catalog)

    assert "FROM other.m.staff" in result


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


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT dept, COUNT(*) FROM (SELECT sum_sal, deptno FROM m.staff) AS t(total, dept) GROUP BY dept",
        "WITH t(total, dept) AS (SELECT sum_sal, deptno FROM m.staff) SELECT dept, COUNT(*) FROM t GROUP BY dept",
    ],
)
def test_column_list_on_a_query_that_carries_measures_is_rejected(sql):
    with pytest.raises(ValueError, match="column list"):
        expand(sql, staff_catalog())


def test_select_list_aliases_keep_grouping_off_a_measure_input(staff_connection):
    sql = "SELECT dept, COUNT(*) FROM (SELECT sum_sal AS total, deptno AS dept FROM m.staff) t GROUP BY dept ORDER BY dept"
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [(10, 2), (20, 1)]


def test_column_list_without_measures_still_renames(staff_connection):
    sql = "SELECT dept, COUNT(*) FROM (SELECT deptno FROM m.staff) AS t(dept) GROUP BY dept ORDER BY dept"
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [(10, 2), (20, 1)]


@pytest.mark.parametrize("composite", [False, True])
@pytest.mark.parametrize(
    "declared, reference, expression",
    [
        ("käufer", "KÄUFER", "käufer"),
        ("käufer", "KÄUFER", "id"),
        ("straße", "STRASSE", "id + 1"),
    ],
)
def test_join_counts_each_declared_primary_key_once(composite, declared, reference, expression):
    # The physical column spelled like the reference is constant. Using it
    # for row identity would collapse two orders into one.
    catalog = Catalog()
    catalog.add_model(
        "m",
        f"""
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: orders
    primary_key: [{reference}{", zone" if composite else ""}]
    fields:
      - name: {declared}
        expression: {{sql: {expression}}}
      - name: zone
        expression: {{sql: zone}}
    metrics:
      - name: n
        expression: {{sql: COUNT(*)}}
  - name: regions
    source: regions
""",
    )
    sql = expand("SELECT r.region, AGG(o.n) FROM m.orders o JOIN m.regions r ON o.zone = r.zone GROUP BY r.region", catalog)
    with duckdb.connect() as db:
        db.execute(
            'CREATE TABLE orders AS SELECT id, id AS "käufer", 42 AS "KÄUFER", 42 AS STRASSE, 1 AS zone FROM range(2) t(id)'
        )
        db.execute("CREATE TABLE regions AS SELECT 1 AS zone, 'WEST' AS region FROM range(2)")
        assert db.execute(sql).fetchall() == [("WEST", 2)]


@pytest.mark.parametrize("fields, reason", [("id", "unknown"), ("straße, STRASSE", "ambiguous")])
def test_join_rejects_unresolved_primary_key(fields, reason):
    catalog = Catalog()
    declarations = "".join(f"      - name: {name}\n        expression: {{sql: id}}\n" for name in fields.split(", "))
    catalog.add_model(
        "m",
        f"""
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: orders
    primary_key: [STRASSE]
    fields:
{declarations}    metrics:
      - name: n
        expression: {{sql: COUNT(*)}}
  - name: regions
    source: regions
""",
    )
    with pytest.raises(ValueError, match=rf"{reason} primary key orders\.STRASSE"):
        expand("SELECT AGG(o.n) FROM m.orders o CROSS JOIN m.regions r", catalog)


@pytest.mark.parametrize(
    "declared, expression, columns",
    [
        ("käufer", "KÄUFER", 'id AS "KÄUFER"'),
        ("käufer", "KÄUFER", 'id AS "KÄUFER", 42 AS "käufer"'),
        ("KÄUFER", "käufer", 'id AS "käufer"'),
    ],
)
def test_field_reads_column_that_differs_in_non_ascii_case(declared, expression, columns):
    # DuckDB ignores case only for ASCII letters, so "käufer" and "KÄUFER"
    # are different columns. The field, and the primary key that names it,
    # must read the column of the expression, not one spelled like the field.
    catalog = Catalog()
    catalog.add_model(
        "m",
        f"""
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: orders
    primary_key: [{expression}]
    fields:
      - name: {declared}
        expression: {{sql: {expression}}}
      - name: zone
        expression: {{sql: zone}}
    metrics:
      - name: n
        expression: {{sql: COUNT(*)}}
  - name: regions
    source: regions
""",
    )
    field = expand(f"SELECT o.{declared} FROM m.orders o ORDER BY 1", catalog)
    join = expand("SELECT r.region, AGG(o.n) FROM m.orders o JOIN m.regions r ON o.zone = r.zone GROUP BY r.region", catalog)
    with duckdb.connect() as db:
        db.execute(f"CREATE TABLE orders AS SELECT {columns}, 1 AS zone FROM range(2) t(id)")
        db.execute("CREATE TABLE regions AS SELECT 1 AS zone, 'WEST' AS region")
        assert db.execute(field).fetchall() == [(0,), (1,)]
        assert db.execute(join).fetchall() == [("WEST", 2)]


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
        # An unexpanded star does not affect the positions before it.
        ("sum_sal AS pay, -deptno AS d, *", "m.staff", "2"),
        ("staff_count AS n, sum_sal AS pay, -deptno AS d, t.*", "m.staff t", "(3)"),
        ("COUNT(*) OVER () AS n, sum_sal AS pay, -deptno AS d, *", "m.staff", "3"),
        ("UNNEST(([deptno])) AS n, sum_sal AS pay, -deptno AS d, *", "m.staff", "3"),
        ("main.unnest([deptno]) AS n, sum_sal AS pay, -deptno AS d, *", "m.staff", "3"),
        ("UNLIST([deptno]) AS n, sum_sal AS pay, -deptno AS d, *", "m.staff", "3"),
        ("(SELECT * FROM (VALUES (0)) v) AS n, sum_sal AS pay, -deptno AS d, *", "m.staff", "3"),
        # The first item expands to three columns, all before the measure.
        ("(t.*), sum_sal AS pay, deptno AS d, *", "(SELECT deptno, sal, -deptno AS neg, sum_sal FROM m.staff) t", "3"),
        ("* LIKE '%', sum_sal AS pay, deptno AS d, *", "(SELECT deptno, sal, -deptno AS neg, sum_sal FROM m.staff) t", "3"),
        ("* GLOB '*', sum_sal AS pay, deptno AS d, *", "(SELECT deptno, sal, -deptno AS neg, sum_sal FROM m.staff) t", "3"),
        ("UNNEST({'x': deptno, 'y': sal, 'z': -deptno}), sum_sal AS pay, deptno AS d, *", "m.staff", "3"),
        ("main.unnest({'x': deptno, 'y': sal, 'z': -deptno}), sum_sal AS pay, deptno AS d, *", "m.staff", "3"),
        ("UNLIST({'x': deptno, 'y': sal, 'z': -deptno}), sum_sal AS pay, deptno AS d, *", "m.staff", "3"),
    ],
)
def test_order_by_position_names_the_item_as_written(items, relation, order, staff_connection):
    # Only the row of department 20 sorts first by -deptno.
    query = f"SELECT AGG(sum_sal) FROM (SELECT {items} FROM {relation} ORDER BY {order} LIMIT 1) u"

    assert staff_connection.execute(expand(query, _positions_catalog())).fetchall() == [(40,)]


def test_order_by_position_keeps_its_direction_and_null_order():
    query = "SELECT deptno, sum_sal, -deptno AS d FROM m.staff ORDER BY 3 DESC NULLS FIRST, 1"

    assert "ORDER BY 2 DESC NULLS FIRST, 1" in " ".join(expand(query, _positions_catalog()).split())


@pytest.mark.parametrize("tail", ["t.*, deptno AS d", "COLUMNS('deptno|sal'), deptno AS d, t.*"])
def test_order_by_positions_from_the_first_unexpanded_star_are_left_alone(tail):
    query = f"SELECT sum_sal AS pay, sal AS salary, {tail} FROM m.staff t ORDER BY 2 DESC, 3, 4"

    assert "ORDER BY 1 DESC, 3, 4" in " ".join(expand(query, _positions_catalog()).split())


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
        # Parentheses do not make a position a value: SQL reads a parenthesized
        # integer as the same select item, and reports the same out-of-range
        # error for one, so it reads the measure passing through there.
        ("select sum_sal from m.staff order by (1)", "measure sum_sal in ORDER BY 1"),
        ("select deptno, sum_sal from m.staff order by ((2))", "measure sum_sal in ORDER BY 2"),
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
        # An expression is not a sort position, whatever it evaluates to, and
        # parentheses around one leave it an expression.
        ("select sum_sal from m.staff order by 1 + 0", "1 + 0"),
        ("select sum_sal from m.staff order by (1 + 0)", "1 + 0"),
        ("select deptno, agg(sum_sal) as s from m.staff group by deptno order by (2)", "SUM(sal) AS s"),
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
        # A join is conditioned over fields, so a join condition may not
        # hold one either.
        (
            "select d.deptno from m.staff e join scott.dept d on agg(e.sum_sal) > 0",
            r"AGG\(e.sum_sal\) in a join condition",
        ),
        (
            "select e.deptno from m.staff e left join scott.dept d "
            "on e.deptno = d.deptno and agg(e.sum_sal) > 0 group by e.deptno",
            r"AGG\(e.sum_sal\) in a join condition",
        ),
    ],
)
def test_rejects_agg_where_a_standard_aggregate_may_not_stand(sql, message):
    # Spec 6, 7.3 and 7.6: AGG is an aggregate function, so WHERE, GROUP BY
    # and a join condition cannot hold one, and the diagnostic points at
    # HAVING, as the spec does, or at the fields a join is conditioned over.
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


def fields_catalog():
    """Return a model whose datasets declare their fields, one named as a metric is."""
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
    fields:
      - name: deptno
        expression:
          sql: deptno
      - name: sal
        expression:
          sql: sal
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
      - name: sal_total
        expression:
          sql: SUM(sal)
      - name: comm
        expression:
          sql: SUM(comm)
  - name: bonus
    source: scott.bonus
    fields:
      - name: sal
        expression:
          sql: sal
    metrics:
      - name: sum_bonus
        expression:
          sql: SUM(sal)
""",
    )
    return catalog


@pytest.mark.parametrize(
    "sql, expected",
    [
        # The subquery is expanded first, so its own AGG is already the
        # metric's aggregate over the column the metric reads, which is the
        # name of a measure of the enclosing relation too: the metric comm
        # reads the source column comm, so the expanded SUM(comm) holds a
        # column named as a measure of the relation this subquery sits in.
        ("select deptno from m.staff where sal > (select agg(comm) from m.staff)", "SUM(comm)"),
        ("select deptno from m.staff where sal > (select agg(sal_total) from m.staff)", "SUM(sal)"),
        # The same for a subquery over another relation, whose field has the
        # name of a measure here.
        ("select deptno from m.staff where sal > (select max(sal) from m.bonus)", "MAX(sal)"),
        ("select deptno from m.staff where sal > (select agg(sum_bonus) from m.bonus)", "SUM(sal)"),
        # A source that selects a star has whatever columns its own sources
        # have, which may include one of the measure's name.
        ("select deptno from m.staff where sal > (select max(sum_sal) from (select * from scott.other) t)", "MAX(sum_sal)"),
        ("select deptno from m.staff where sal > (select max(sum_sal) from scott.other)", "MAX(sum_sal)"),
    ],
)
def test_a_subquery_reads_a_name_its_own_relation_binds(sql, expected):
    # A name a subquery's own relation binds belongs to that relation, and
    # is no reference back to this query. Its columns are not known here:
    # the inner query replaced its relation with a table before this query
    # was read, so a source that could bind the name is taken to bind it.
    assert expected in expand(sql, fields_catalog())


@pytest.mark.parametrize(
    "sql",
    [
        "select deptno from m.staff as e where exists (select 1 from scott.dept d where d.deptno = e.sum_sal)",
        "select deptno, (select max(x) from scott.t where x = e.sum_sal) from m.staff as e",
        "select deptno from m.staff as e where exists (select 1 from (select * from scott.other) t where t.k = e.sum_sal)",
    ],
)
def test_a_qualified_measure_of_this_relation_is_still_caught_in_a_subquery(sql):
    # The relation is named, so the reference is to this query's measure.
    with pytest.raises(ValueError, match="measure e.sum_sal in a subquery"):
        expand(sql, fields_catalog())


@pytest.mark.parametrize(
    "sql, expected",
    [
        # Measured on DuckDB: with a column of the relation and an output
        # name of the same name, WHERE, QUALIFY and a select item read the
        # column, which here is a field and no measure at all. So does
        # GROUP BY, but a query that groups is aggregated, and no measure
        # passes through one, with or without a name of its own.
        ("select sum_sal as sal from m.staff where sal > 2900", "WHERE\n  sal > 2900"),
        ("select deptno, sum_sal as sal from m.staff where sal > 2900", "WHERE\n  sal > 2900"),
        ("select sum_sal as sal, sal + 1 from m.staff", "sal + 1"),
        ("select sum_sal as sal from m.staff qualify row_number() over (order by sal) = 1", "ROW_NUMBER()"),
    ],
)
def test_a_field_wins_over_an_output_name_of_the_same_name(sql, expected):
    assert expected in expand(sql, fields_catalog())


def test_a_measure_under_a_field_name_cannot_pass_through_a_grouped_query():
    with pytest.raises(ValueError, match="aggregated query: sum_sal"):
        expand("select sum_sal as sal from m.staff group by sal", fields_catalog())


@pytest.mark.parametrize(
    "sql",
    [
        # ORDER BY reads output names, where the measure passing through under
        # the alias wins over the field of that name, so this one does read it.
        "select sum_sal as sal from m.staff order by sal",
        # Parentheses around the whole key do not change what it reads.
        "select sum_sal as sal from m.staff order by (sal)",
        "select sum_sal as sal from m.staff order by ((sal)) desc",
    ],
)
def test_an_output_name_wins_in_a_whole_sort_key(sql):
    with pytest.raises(ValueError, match=r"measure sal \(sum_sal\) in ORDER BY"):
        expand(sql, fields_catalog())


@pytest.mark.parametrize(
    "sql",
    [
        # Inside a sort expression ORDER BY reads the field, as WHERE does, so
        # these sort by the field sal and are valid. DuckDB answers
        # `SELECT -a AS a FROM t ORDER BY a + 0` by the column a.
        "select sum_sal as sal from m.staff order by sal + 0",
        "select sum_sal as sal from m.staff order by -sal",
        "select sum_sal as sal from m.staff order by abs(sal) desc",
        "select sum_sal as sal from m.staff order by sal + 0, deptno",
    ],
)
def test_a_sort_expression_reads_the_field(sql):
    assert "sal" in expand(sql, fields_catalog())


def test_a_field_an_alias_shadows_answers_as_the_field(staff_connection):
    # scott.emp here is (10, 10), (10, 20), (20, 40).
    query = "select deptno, sum_sal as sal from m.staff where sal > 15"
    assert staff_connection.execute(expand(query, fields_catalog())).fetchall() == [(10, 20), (20, 40)]
    # The measure under that name is still a measure everywhere a column of
    # the relation is not read in its place.
    with pytest.raises(ValueError, match="unevaluated measure sum_sal in WHERE"):
        expand("select deptno from m.staff where sum_sal > 15", fields_catalog())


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


@pytest.mark.parametrize(
    "expression, expected",
    [
        (
            "DATEDIFF(week, hiredate, DATE '1981-02-23')",
            "DATE_DIFF('WEEK', DATE_TRUNC('WEEK', hiredate), DATE_TRUNC('WEEK', CAST('1981-02-23' AS DATE)))",
        ),
        (
            "DATEDIFF(WEEK, hiredate, DATE '1981-02-23')",
            "DATE_DIFF('WEEK', DATE_TRUNC('WEEK', hiredate), DATE_TRUNC('WEEK', CAST('1981-02-23' AS DATE)))",
        ),
    ],
)
def test_datediff_week_counts_monday_boundaries(expression: str, expected: str) -> None:
    # OSSIE_SQL_2026: DATEDIFF(week, ...) counts Monday week boundaries.
    # DuckDB's DATE_DIFF('WEEK', ...) counts whole 7-day spans.
    result = expand(f"SELECT {expression} AS x FROM m.staff", staff_catalog())
    assert f"  {expected} AS x\n" in result
    assert expand(result, staff_catalog()) == result


@pytest.mark.parametrize(
    "expression, expected",
    [
        (
            "DATEDIFF(month, DATE '2015-12-31', DATE '2016-01-01')",
            "DATE_DIFF('MONTH', CAST('2015-12-31' AS DATE), CAST('2016-01-01' AS DATE))",
        ),
        (
            "DATEDIFF(year, DATE '2015-12-31', DATE '2016-01-01')",
            "DATE_DIFF('YEAR', CAST('2015-12-31' AS DATE), CAST('2016-01-01' AS DATE))",
        ),
        (
            "DATEDIFF(quarter, DATE '2015-12-31', DATE '2016-01-01')",
            "DATE_DIFF('QUARTER', CAST('2015-12-31' AS DATE), CAST('2016-01-01' AS DATE))",
        ),
    ],
)
def test_datediff_other_parts_are_unchanged(expression: str, expected: str) -> None:
    result = expand(f"SELECT {expression} AS x FROM m.staff", staff_catalog())
    assert f"  {expected} AS x\n" in result
    assert "DATE_TRUNC" not in result


def test_datediff_week_in_a_metric_counts_monday_boundaries() -> None:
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
      - name: weeks_to_monday
        expression:
          sql: SUM(DATEDIFF(week, hiredate, DATE '1981-02-23'))
""",
    )
    result = expand("SELECT AGG(weeks_to_monday) AS weeks_to_monday FROM m.staff", catalog)
    assert "DATE_TRUNC('WEEK', hiredate)" in result
    assert "DATE_TRUNC('WEEK', CAST('1981-02-23' AS DATE))" in result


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


def metric_catalog():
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
      - name: wrapped_sal
        expression:
          sql: METRIC(SUM(sal))
      - name: vendor_sal
        expression:
          nonportable_dialects:
            - dialect: ANSI_SQL
              expression: SUM(metric(sal))
""",
    )
    return catalog


@pytest.mark.parametrize(
    "sql",
    [
        "select deptno, METRIC(SUM(sal)) as m from scott.emp",
        # Function names are case insensitive, and the reservation covers
        # every capitalization.
        "select deptno, metric(sum(sal)) as m from scott.emp",
        "select agg(METRIC(SUM(sal))) from scott.emp",
        "select deptno, METRIC(SUM(sal)) as m from m.staff",
        "with t as (select METRIC(SUM(sal)) as m from scott.emp) select agg(m) from t",
        # Anywhere in the query, not only in its own select list.
        "select 1 from (select METRIC(SUM(sal)) as m from scott.emp) t",
        "select 1 from scott.emp union all select METRIC(SUM(sal)) from scott.emp",
        "select deptno from scott.emp where METRIC(SUM(sal)) > 0",
    ],
)
def test_metric_in_a_query_is_rejected(sql):
    # METRIC defines a measure (relational_semantics.md 5.1), which the
    # expander does not support yet. It used to reach the expansion as
    # written, and the database answered that it has no such function.
    with pytest.raises(ValueError, match="does not support METRIC yet: METRIC"):
        expand(sql, staff_catalog())


@pytest.mark.parametrize("relation", ["v", "nested", "(select deptno from v) t", "v as renamed"])
def test_metric_in_a_view_is_rejected_when_the_view_is_read(relation):
    catalog = staff_catalog()
    catalog.add_view("v", "select deptno, METRIC(SUM(sal)) as m from scott.emp")
    catalog.add_view("nested", "select deptno from v")
    # The measure is unusable: AGG(m) reported that it could not be
    # evaluated. Worse, a query that never names it expanded with METRIC
    # inside the view's subquery, so one METRIC broke every query over it,
    # and a view that reads that view carried it on.
    with pytest.raises(ValueError, match="does not support METRIC yet: METRIC"):
        expand(f"select deptno from {relation}", catalog)


def test_a_quoted_call_is_a_call_to_the_reserved_name():
    # Quoting the name does not make it another function, and the
    # diagnostic names the call as the query wrote it.
    with pytest.raises(ValueError, match=r'does not support METRIC yet: "METRIC"\(SUM\(sal\)\)'):
        expand('select "METRIC"(SUM(sal)) as m from scott.emp', staff_catalog())


@pytest.mark.parametrize(
    "sql, expected",
    [
        # The construct is an unqualified call, so a qualified one is a
        # function of the database with that name, and reaches it.
        ("select main.metric(sal) from scott.emp", "main.metric(sal)"),
        ('select "main"."METRIC"(sal) from scott.emp', '"main"."METRIC"(sal)'),
        ("select s.metric(sum(sal)) from scott.emp", "s.metric(SUM(sal))"),
        # sqlglot keeps the qualifier of a table function on the Table.
        ("select x from main.metric(5)", "FROM main.METRIC(5)"),
        ("select x from db.main.metric(5)", "FROM db.main.METRIC(5)"),
    ],
)
def test_a_qualified_call_is_the_databases_function(sql, expected):
    assert expected in expand(sql, staff_catalog())


def test_an_unqualified_table_function_of_that_name_is_still_rejected():
    # The name is reserved wherever a query writes it unqualified.
    with pytest.raises(ValueError, match="does not support METRIC yet: METRIC"):
        expand("select x from metric(5)", staff_catalog())


@pytest.mark.parametrize("expression", ["SUM(main.metric(sal))", 'SUM("main"."metric"(sal))'])
def test_a_portable_metric_may_not_call_the_name_qualified_either(expression):
    # validation/validate.py reads the name of every call, qualified or
    # not, and reports the same reservation, so a document it rejects is
    # not one the expander accepts.
    catalog = Catalog()
    catalog.add_model(
        "m",
        f"""
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
    metrics:
      - name: qualified
        expression:
          sql: {expression}
""",
    )
    with pytest.raises(ValueError, match="metric qualified calls METRIC"):
        expand("select agg(qualified) from m.staff", catalog)


def test_a_vendor_metric_may_call_the_name_qualified():
    # A vendor dialect is opaque, so the reservation does not reach it.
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
      - name: vendor
        expression:
          nonportable_dialects:
            - dialect: ANSI_SQL
              expression: SUM(main.metric(sal))
""",
    )
    assert "SUM(main.metric(sal))" in expand("select agg(vendor) from m.staff", catalog)


def test_the_last_entry_of_a_dialect_wins():
    # A document with two entries of one dialect keeps the expression it
    # had before expression_dialect shared this lookup.
    expression = OssieExpression(
        nonportable_dialects=[
            OssieDialectExpression(dialect="ANSI_SQL", expression="SUM(sal)"),
            OssieDialectExpression(dialect="ANSI_SQL", expression="SUM(sal) * 2"),
        ]
    )
    assert expression_text(expression) == "SUM(sal) * 2"
    assert expression_dialect(expression) == "ANSI_SQL"


@pytest.mark.parametrize("relation", ["v", "nested"])
def test_a_view_is_checked_even_in_generated_sql(relation):
    # The lowering may read a view, through a subquery of a model-scoped
    # metric. A view holds a query that a person wrote, so METRIC is
    # reserved in it whatever wrote the query that reads it.
    catalog = staff_catalog()
    catalog.add_view("v", "select METRIC(SUM(sal)) as m from scott.emp")
    catalog.add_view("nested", "select m from v")
    with pytest.raises(ValueError, match="does not support METRIC yet: METRIC"):
        expand(f"select 1 from {relation}", catalog, generated=True)


@pytest.mark.parametrize(
    "sql, expected",
    [
        # The generated SQL's own call is the model's, as written.
        ("select METRIC(SUM(sal)) from scott.emp", "METRIC(SUM(sal))"),
        ("select main.metric(sal) from scott.emp", "main.metric(sal)"),
        # A view that calls nothing reserved is inlined as ever.
        ("select deptno from clean", "FROM scott.emp"),
    ],
)
def test_generated_sql_keeps_its_own_calls(sql, expected):
    catalog = staff_catalog()
    catalog.add_view("clean", "select deptno from scott.emp")
    assert expected in expand(sql, catalog, generated=True)


def test_a_view_that_calls_metric_is_defined_without_error():
    # As for a view that reads itself, the definition is kept and the error
    # belongs to the query that reads it.
    catalog = staff_catalog()
    catalog.add_view("v", "select deptno, METRIC(SUM(sal)) as m from scott.emp")
    assert "SELECT\n  deptno\n" in expand("select deptno from m.staff", catalog)


def test_a_metric_expression_that_calls_metric_is_rejected():
    # expression_language.md, Metric Definition: a metrics entry already
    # marks its expression as a measure, so the expression is METRIC's
    # operand, not a call to it, and METRIC(SUM(amount)) is invalid.
    with pytest.raises(ValueError, match="metric wrapped_sal calls METRIC"):
        expand("select agg(wrapped_sal) from m.staff", metric_catalog())


@pytest.mark.parametrize(
    "sql, expected",
    [
        # A query that does not evaluate the metric is unaffected by it.
        ("select deptno from m.staff", "FROM scott.emp AS staff"),
        ("select deptno, agg(sum_sal) from m.staff group by deptno", "SUM(sal)"),
    ],
)
def test_a_metric_that_calls_metric_leaves_other_queries_alone(sql, expected):
    assert expected in expand(sql, metric_catalog())


def test_a_vendor_dialect_may_call_a_function_named_metric(staff_connection):
    # The name is reserved in OSSIE_SQL_2026 only, so an expression read
    # from a vendor dialect may call a function of that name, and the
    # expansion passes the call through to the database, which has one here.
    staff_connection.execute("CREATE MACRO metric(x) AS x * 2")
    expanded = expand("select agg(vendor_sal) from m.staff", metric_catalog())
    assert "SUM(METRIC(sal))" in expanded
    # scott.emp here is (10, 10), (10, 20), (20, 40).
    assert staff_connection.execute(expanded).fetchall() == [(140,)]


def test_the_reservation_covers_a_call_and_not_a_name():
    # expression_language.md, Metric Definition: "The reservation covers
    # only the function name: a field, metric, or column can still be named
    # metric."
    # A field name and a dataset-scoped metric name share one namespace
    # (core-spec/spec.md, Datasets), so the two datasets below declare one
    # name each, over a column of that name.
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: fielded
    source: SELECT sal AS metric FROM scott.emp
    fields:
      - name: metric
        expression:
          sql: metric
  - name: metered
    source: scott.emp
    fields:
      - name: sal
        expression:
          sql: sal
    metrics:
      - name: metric
        expression:
          sql: SUM(sal)
""",
    )
    assert "SELECT\n  metric\n" in expand("select metric from m.fielded", catalog)
    assert "SUM(sal)" in expand("select agg(metric) from m.metered", catalog)
    assert "AS metric" in expand("select sal as metric from scott.emp", staff_catalog())
    assert "FROM metric" in expand("with metric as (select 1 as x) select x from metric", staff_catalog())
    views = staff_catalog()
    views.add_view("metric", "select deptno from scott.emp")
    assert "AS metric" in expand("select deptno from metric", views)


def source_catalog(source):
    catalog = Catalog()
    catalog.add_model(
        "m",
        f"""
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: {source}
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
""",
    )
    return catalog


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("select agg(sum_sal) from m.staff", [(140,)]),
        ("select deptno, agg(sum_sal) from m.staff group by deptno", [(10, 60), (20, 80)]),
        ("select deptno from m.staff", [(10,), (10,), (20,)]),
    ],
)
def test_metric_in_a_dataset_source_passes_through(sql, expected, staff_connection):
    # core-spec/spec.md, Source: a source query's interpretation is
    # consumer-specific, so it is not a Layer 2 query and does not reserve
    # METRIC. The database reads the source as the document wrote it, and
    # has a function of that name here.
    staff_connection.execute("CREATE MACRO metric(x) AS x * 2")
    catalog = source_catalog("SELECT deptno, metric(sal) AS sal FROM scott.emp")
    expanded = expand(sql, catalog)
    assert "METRIC(sal) AS sal" in expanded
    # scott.emp here is (10, 10), (10, 20), (20, 40), doubled by the macro.
    assert sorted(staff_connection.execute(expanded).fetchall()) == expected


@pytest.mark.parametrize("source", ["scott.emp", "SELECT deptno, sal FROM scott.emp"])
def test_tablesample_on_dataset(source, staff_connection):
    sql = "SELECT COUNT(*) FROM m.staff TABLESAMPLE RESERVOIR (2 ROWS)"
    assert staff_connection.execute(expand(sql, source_catalog(source))).fetchall() == [(2,)]


def test_tablesample_on_view_before_join(staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT sal FROM m.staff")
    # Each of the three employees joins to the two sampled rows of v.
    sql = "SELECT COUNT(s.sal) FROM scott.emp CROSS JOIN v AS s TABLESAMPLE RESERVOIR (2 ROWS)"
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(6,)]


@pytest.mark.parametrize("clause", ["AT (VERSION => 2)", "AT (TIMESTAMP => '2026-01-01 00:00:00')"])
def test_time_travel_on_table_source(clause):
    result = expand(f"SELECT AGG(s.sum_sal) FROM m.staff AS s {clause}", staff_catalog())
    assert f"FROM scott.emp AS s {clause}" in result


@pytest.mark.parametrize(
    "clause", ["FOR VERSION AS OF 2", "FOR SYSTEM_TIME AS OF TIMESTAMP '2026-01-01'", "FOR VERSION AS OF 2 AS s"]
)
def test_for_as_of_on_table_source_is_kept(clause, staff_connection):
    # DuckDB rejects FOR ... AS OF. Dropping it would read the current rows.
    sql = expand(f"SELECT AGG(sum_sal) FROM m.staff {clause}", staff_catalog())
    with pytest.raises(duckdb.ParserException, match='syntax error at or near "FOR"'):
        staff_connection.execute(sql)


@pytest.mark.parametrize("clause", ["AT (VERSION => 3)", "FOR VERSION AS OF 3"])
def test_time_travel_in_source_is_not_overridden(clause):
    catalog = source_catalog("scott.emp AT (VERSION => 2)")
    assert "FROM scott.emp AS staff AT (VERSION => 2)" in expand("SELECT COUNT(*) FROM m.staff", catalog)
    with pytest.raises(ValueError, match="already specifies a time travel clause"):
        expand(f"SELECT COUNT(*) FROM m.staff {clause}", catalog)


@pytest.mark.parametrize("clause", ["AT (VERSION => 2)", "FOR VERSION AS OF 2"])
@pytest.mark.parametrize("relation", ["m.staff", "v"])
def test_time_travel_on_derived_table_is_rejected(relation, clause):
    catalog = source_catalog("SELECT deptno, sal FROM scott.emp")
    catalog.add_view("v", "SELECT sal FROM m.staff")
    with pytest.raises(ValueError, match="time travel on a derived table"):
        expand(f"SELECT COUNT(*) FROM {relation} {clause}", catalog)


@pytest.mark.parametrize("clause", ["AT (VERSION => 2)", "FOR VERSION AS OF 2"])
@pytest.mark.parametrize("source", ["range(10)", "read_parquet('staff.parquet')"])
def test_time_travel_on_table_function_is_rejected(source, clause):
    with pytest.raises(ValueError, match="time travel on a table function"):
        expand(f"SELECT COUNT(*) FROM m.staff {clause}", source_catalog(source))


@pytest.mark.parametrize(
    "source",
    [
        "m.staff PIVOT (SUM(sal) FOR deptno IN (10, 20))",
        "m.staff AS t(sal, wages) PIVOT (SUM(wages) FOR sal IN (10, 20))",
        "m.staff AS s PIVOT (AGG(s.sum_sal) FOR deptno IN (10, 20))",
        "v PIVOT (AGG(s) FOR d IN (10, 20))",
        "(SELECT deptno, sal FROM m.staff) t(d, s) PIVOT (SUM(s) FOR d IN (10, 20))",
    ],
)
def test_pivot(source, staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT deptno AS d, sum_sal AS s FROM m.staff")
    assert staff_connection.execute(expand(f"SELECT * FROM {source}", catalog)).fetchall() == [(30, 40)]


def test_simplified_pivot_on_dataset(staff_connection):
    staff_connection.execute("ALTER TABLE scott.emp ADD COLUMN job VARCHAR DEFAULT 'CLERK'")
    catalog = staff_catalog()
    pivot = "PIVOT {} ON deptno IN (10, 20) USING SUM(sal) GROUP BY job"
    standard = "SELECT * FROM m.staff PIVOT (SUM(sal) FOR deptno IN (10, 20))"
    expected = staff_connection.execute(pivot.format("scott.emp")).fetchall()
    assert expected == [("CLERK", 30, 40)]
    assert staff_connection.execute(expand(standard, catalog)).fetchall() == expected
    assert staff_connection.execute(expand(pivot.format("m.staff"), catalog)).fetchall() == expected


@pytest.mark.parametrize(
    "sql",
    [
        "PIVOT m.staff AS s ON deptno USING AGG(s.sum_sal) AS total",
        "SELECT * FROM (PIVOT m.staff ON deptno IN (10, 20) USING SUM(sal))",
        "WITH p AS (PIVOT m.staff ON deptno USING AGG(sum_sal)) SELECT * FROM p",
        "WITH t AS (SELECT deptno, sum_sal FROM m.staff) PIVOT t ON deptno USING AGG(sum_sal)",
    ],
)
def test_simplified_pivot_on_query_source(sql, staff_connection):
    catalog = source_catalog("SELECT deptno, sal FROM scott.emp WHERE sal > 10")
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(20, 40)]


@pytest.mark.parametrize(
    "source, totals, salaries",
    [
        (
            "SELECT e.deptno, e.sal FROM scott.emp e "
            "WHERE e.sal = (SELECT MAX(x.sal) FROM scott.emp x WHERE x.deptno = e.deptno)",
            (20, 40),
            [(10, "sal", 20), (20, "sal", 40)],
        ),
        (
            "SELECT e.deptno, e.sal FROM scott.emp e JOIN scott.dept d ON e.deptno = d.deptno",
            (30, 40),
            [(10, "sal", 10), (10, "sal", 20), (20, "sal", 40)],
        ),
    ],
)
@pytest.mark.parametrize("unpivot", [False, True])
def test_simplified_pivot_keeps_qualifiers_in_the_source(source, totals, salaries, unpivot, staff_connection):
    staff_connection.execute("CREATE TABLE scott.dept AS SELECT * FROM (VALUES (10), (20)) t(deptno)")
    if unpivot:
        sql = "UNPIVOT m.staff ON sal INTO NAME kind VALUE val"
        expected = salaries
    else:
        sql = "PIVOT m.staff ON deptno IN (10, 20) USING AGG(sum_sal)"
        expected = [totals]
    assert sorted(staff_connection.execute(expand(sql, source_catalog(source))).fetchall()) == expected


def test_simplified_pivot_after_unpivot_counts_rows_but_cannot_evaluate_a_measure(staff_connection):
    catalog = source_catalog("SELECT deptno, sal, sal AS wage, sal AS bonus FROM scott.emp")
    sql = "PIVOT m.staff UNPIVOT (val FOR kind IN (wage, bonus)) ON deptno IN (10, 20) USING {} GROUP BY kind"
    # Each input row now contributes two rows. Only the new rows can be counted.
    rows = staff_connection.execute(expand(sql.format("COUNT(*)"), catalog)).fetchall()
    assert sorted(rows) == [("bonus", 2, 1), ("wage", 2, 1)]
    with pytest.raises(ValueError, match="cannot evaluate AGG"):
        expand(sql.format("AGG(sum_sal)"), catalog)


def test_simplified_pivot_in_a_cte_cannot_evaluate_a_measure_after_an_attached_pivot():
    catalog = source_catalog("SELECT deptno, sal, sal AS wage, sal AS bonus FROM scott.emp")
    pivot = "PIVOT m.staff UNPIVOT (val FOR kind IN (wage, bonus)) ON deptno IN (10, 20) USING AGG(sum_sal) GROUP BY kind"
    sql = f'WITH p AS ({pivot}) SELECT (SELECT SUM("10") FROM p), AGG(sum_sal) FROM m.staff'
    with pytest.raises(ValueError, match=r"cannot evaluate AGG\(sum_sal\)"):
        expand(sql, catalog)


def test_simplified_pivot_key_cannot_use_the_outer_measure():
    pivot = "PIVOT m.staff ON AGG(sum_sal) USING COUNT(*)"
    sql = f"WITH p AS ({pivot}) SELECT (SELECT COUNT(*) FROM p), AGG(sum_sal) FROM m.staff"
    with pytest.raises(ValueError, match=r"cannot evaluate AGG\(sum_sal\)"):
        expand(sql, staff_catalog())


def test_simplified_pivot_in_a_cte_counts_rows_independently_of_the_outer_measure(staff_connection):
    catalog = source_catalog("SELECT deptno, sal, sal AS wage, sal AS bonus FROM scott.emp")
    pivot = "PIVOT m.staff UNPIVOT (val FOR kind IN (wage, bonus)) ON deptno IN (10, 20) USING COUNT(*) GROUP BY kind"
    sql = f'WITH p AS ({pivot}) SELECT (SELECT SUM("10") FROM p), AGG(sum_sal) FROM m.staff'
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(4, 70)]


@pytest.mark.parametrize("cte", [False, True])
def test_simplified_pivot_joined_to_its_dataset(cte, staff_connection):
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: staff
    source: scott.emp
    primary_key: [sal]
    metrics:
      - name: sum_sal
        expression:
          sql: SUM(sal)
""",
    )
    pivot = "PIVOT m.staff ON deptno IN (10, 20) USING AGG(sum_sal)"
    prefix, relation = (f"WITH p AS ({pivot}) ", "p") if cte else ("", f"({pivot}) p")
    sql = f'{prefix}SELECT s.deptno, AGG(s.sum_sal) FROM m.staff s JOIN {relation} ON p."10" < 100 GROUP BY s.deptno'
    assert sorted(staff_connection.execute(expand(sql, catalog)).fetchall()) == [(10, 30), (20, 40)]


def test_simplified_unpivot_on_columns_beside_a_join(staff_connection):
    pivot = "UNPIVOT m.staff ON COLUMNS('sal') INTO NAME kind VALUE val"
    sql = f"WITH p AS ({pivot}) SELECT s.sal, (SELECT COUNT(*) FROM p) FROM m.staff s JOIN scott.emp e ON s.sal = e.sal"
    assert sorted(staff_connection.execute(expand(sql, staff_catalog())).fetchall()) == [(10, 3), (20, 3), (40, 3)]


def test_simplified_unpivot_output_can_shadow_an_outer_measure(staff_connection):
    pivot = "UNPIVOT m.staff ON COLUMNS('sal') INTO NAME kind VALUE sum_sal"
    sql = f"""
        WITH p AS ({pivot}), totals AS (SELECT MAX(sum_sal) AS highest FROM p)
        SELECT (SELECT highest FROM totals), AGG(sum_sal) FROM m.staff
    """
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [(40, 70)]


def test_simplified_pivot_can_read_a_measure_evaluated_by_an_attached_pivot(staff_connection):
    sql = 'PIVOT m.staff PIVOT (AGG(sum_sal) FOR deptno IN (10, 20)) ON "10" IN (30) USING SUM("20")'
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [(40,)]


def test_simplified_unpivot_after_pivot(staff_connection):
    sql = 'UNPIVOT m.staff PIVOT (AGG(sum_sal) FOR deptno IN (10, 20)) ON "10", "20" INTO NAME dept VALUE total'
    assert sorted(staff_connection.execute(expand(sql, staff_catalog())).fetchall()) == [("10", 30), ("20", 40)]


def test_simplified_pivot_in_subquery_has_its_own_columns(staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT deptno, sum_sal FROM m.staff")
    # sal is hidden in v but visible in the subquery.
    sql = "PIVOT v ON deptno IN (SELECT e.sal FROM scott.emp e WHERE e.sal < 40 ORDER BY e.sal) USING AGG(sum_sal)"
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(30, 40)]


@pytest.mark.parametrize(
    "keys",
    [
        "SELECT DISTINCT d.deptno FROM scott.emp d "
        "WHERE EXISTS (SELECT 1 FROM scott.emp e WHERE e.deptno = d.deptno AND e.sal > 30)",
        "SELECT DISTINCT d.deptno FROM scott.emp d JOIN scott.emp e ON e.deptno = d.deptno WHERE e.sal > 30",
    ],
)
def test_simplified_pivot_keeps_qualifiers_inside_in(keys, staff_connection):
    # Only department 20 has a salary above 30. Losing the correlation would also include department 10.
    sql = f"PIVOT m.staff AS s ON s.deptno IN ({keys}) USING AGG(s.sum_sal)"
    cursor = staff_connection.execute(expand(sql, staff_catalog()))
    assert [column[0] for column in cursor.description] == ["20"]
    assert cursor.fetchall() == [(40,)]


def test_simplified_pivot_unqualifies_its_own_columns(staff_connection):
    sql = "PIVOT m.staff AS s ON s.deptno IN (10, 20) USING SUM(s.sal)"
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [(30, 40)]


def test_simplified_pivot_does_not_group_by_an_unused_measure_input(staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT deptno, sum_sal FROM m.staff")
    assert staff_connection.execute(expand("PIVOT v ON deptno", catalog)).fetchall() == [(2, 1)]


def test_simplified_unpivot_on_dataset(staff_connection):
    sql = "UNPIVOT m.staff ON deptno, sal INTO NAME kind VALUE val"
    rows = staff_connection.execute(expand(sql, staff_catalog())).fetchall()
    assert sorted(rows) == [("deptno", 10), ("deptno", 10), ("deptno", 20), ("sal", 10), ("sal", 20), ("sal", 40)]


def test_simplified_unpivot_hides_measure_inputs_but_allows_their_names_in_into(staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT deptno, sum_sal FROM m.staff")
    sql = "UNPIVOT v ON deptno INTO NAME sal VALUE sum_sal"
    cursor = staff_connection.execute(expand(sql, catalog))
    assert [column[0] for column in cursor.description] == ["sal", "sum_sal"]
    assert sorted(cursor.fetchall()) == [("deptno", 10), ("deptno", 10), ("deptno", 20)]


def test_pivot_on_query_source(staff_connection):
    catalog = source_catalog("SELECT deptno, sal FROM scott.emp WHERE sal > 10")
    sql = "SELECT * FROM m.staff PIVOT (AGG(sum_sal) FOR deptno IN (10, 20))"
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(20, 40)]


def test_pivot_binds_column_names_to_its_output(staff_connection):
    catalog = staff_catalog()
    sql = "SELECT sum_sal FROM m.staff PIVOT (COUNT(*) FOR deptno IN (10, 20))"
    with pytest.raises(duckdb.BinderException, match="sum_sal"):
        staff_connection.execute(expand(sql, catalog))

    sql = "SELECT sum_sal FROM m.staff PIVOT (SUM(sal) FOR deptno IN (10 AS sum_sal, 20))"
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(30,)]


@pytest.mark.parametrize("measure", ["sum_sal", "sum_sal AS sal"])
def test_pivot_does_not_group_by_an_unused_measure_input(measure, staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", f"SELECT deptno, {measure} FROM m.staff")
    # Grouping by sal, which backs sum_sal, would split department 10.
    sql = 'SELECT "10", "20" FROM v PIVOT (COUNT(*) FOR deptno IN (10, 20))'
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [(2, 1)]


@pytest.mark.parametrize(
    "sql, error",
    [
        ("SELECT * FROM m.staff AS t(sal, wages) PIVOT (AGG(sum_sal) FOR sal IN (10, 20))", "column list"),
        ("SELECT * FROM (SELECT v.*, 1 AS label FROM v) t(d, s, label) PIVOT (AGG(s) FOR d IN (10, 20))", "column list"),
        (
            "WITH t(d, s) AS (SELECT deptno * 2, sum_sal FROM m.staff) SELECT * FROM t PIVOT (AGG(s) FOR d IN (20, 40))",
            "column list",
        ),
        (
            "WITH t(d, s) AS (SELECT deptno, sum_sal FROM m.staff) "
            "SELECT * FROM (SELECT * FROM t) p PIVOT (COUNT(*) FOR d IN (10, 20))",
            "column list",
        ),
        ("SELECT * FROM v PIVOT (AGG(sum_sal), AVG(sal) FOR deptno IN (10, 20))", "unknown column sal"),
        ("SELECT * FROM v UNPIVOT (val FOR kind IN (sal))", "unknown column sal"),
        ("SELECT * FROM v UNPIVOT (val FOR kind IN (deptno, sum_sal))", "UNPIVOT over unevaluated measure sum_sal"),
        ("PIVOT v ON deptno USING AGG(sum_sal), AVG(sal)", "unknown column sal"),
        ("PIVOT v ON deptno USING AGG(sum_sal) GROUP BY sal", "unknown column sal"),
        ("PIVOT v ON AGG(sum_sal) USING COUNT(*)", "cannot evaluate AGG"),
        ("UNPIVOT v ON sum_sal INTO NAME kind VALUE val", "UNPIVOT over unevaluated measure sum_sal"),
    ],
)
def test_pivot_rejects_invalid_inputs(sql, error):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT deptno, sum_sal FROM m.staff")
    with pytest.raises(ValueError, match=error):
        expand(sql, catalog)


@pytest.mark.parametrize("source", ["m.staff", "v"])
def test_unpivot(source, staff_connection):
    catalog = staff_catalog()
    catalog.add_view("v", "SELECT deptno, sal FROM m.staff")
    sql = f"SELECT kind, SUM(val) FROM {source} UNPIVOT (val FOR kind IN (deptno, sal)) GROUP BY kind ORDER BY kind"
    assert staff_connection.execute(expand(sql, catalog)).fetchall() == [("deptno", 40), ("sal", 70)]


def test_unpivot_field_alias_can_shadow_a_measure(staff_connection):
    sql = "SELECT SUM(val) FROM m.staff AS t(d, sum_sal) UNPIVOT (val FOR kind IN (sum_sal))"
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [(70,)]


def test_pivot_followed_by_unpivot(staff_connection):
    sql = 'SELECT * FROM m.staff PIVOT (AGG(sum_sal) FOR deptno IN (10, 20)) UNPIVOT (val FOR d IN ("10", "20")) ORDER BY d'
    assert staff_connection.execute(expand(sql, staff_catalog())).fetchall() == [("10", 30), ("20", 40)]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT AGG(sum_sal) FROM m.staff PIVOT (SUM(sal) FOR deptno IN (10, 20))",
        "SELECT AGG(sum_sal) FROM (SELECT * FROM m.staff UNPIVOT (val FOR kind IN (deptno, sal)))",
        "SELECT * FROM m.staff PIVOT (SUM(sal) FOR AGG(sum_sal) IN (10, 20))",
        "SELECT * FROM m.staff UNPIVOT (val FOR kind IN (deptno, sal)) PIVOT (AGG(sum_sal) FOR kind IN ('sal'))",
    ],
)
def test_only_the_first_pivot_can_evaluate_input_measures(sql):
    with pytest.raises(ValueError, match="cannot evaluate"):
        expand(sql, staff_catalog())


@pytest.fixture
def scott_connection():
    with duckdb.connect() as db:
        db.execute((Path(__file__).resolve().parents[1] / "src/ossie_ost/fixtures/scott.sql").read_text())
        yield db


def _field_order_catalog(source: str, deptno3_first: bool) -> Catalog:
    deptno2 = "      - name: deptno2\n        expression: {sql: deptno * 2}\n"
    deptno3 = "      - name: deptno3\n        expression: {sql: deptno2 + 1}\n"
    catalog = Catalog()
    catalog.add_model(
        "f",
        f"""
version: 0.3.0.dev0
name: f
datasets:
  - name: dept
    source: {source}
    primary_key: [deptno]
    fields:
      - name: deptno
        expression: {{sql: deptno}}
{deptno3 + deptno2 if deptno3_first else deptno2 + deptno3}""",
    )
    return catalog


@pytest.mark.parametrize("deptno3_first", [False, True])
def test_a_field_does_not_read_another_field(deptno3_first, scott_connection):
    """A field's identifiers refer to source columns, not to other fields (core-spec/spec.md, Fields).

    The expander cannot tell from the model whether the source has a
    column ``deptno2``, so the database decides, whatever the order of
    the fields.
    """
    catalog = _field_order_catalog("scott.dept", deptno3_first)
    sql = expand("select deptno3 from f.dept where deptno = 10", catalog)
    with pytest.raises(duckdb.BinderException, match="deptno2"):
        scott_connection.execute(sql)


@pytest.mark.parametrize("deptno3_first", [False, True])
def test_a_field_reads_the_source_column_of_another_field_s_name(deptno3_first, scott_connection):
    catalog = _field_order_catalog("SELECT deptno, 100 AS deptno2 FROM scott.dept", deptno3_first)
    sql = expand("select deptno2, deptno3 from f.dept where deptno = 10", catalog)
    assert scott_connection.execute(sql).fetchall() == [(20, 101)]


def _source_loc_catalog(source: str, metric: str) -> Catalog:
    catalog = Catalog()
    catalog.add_model(
        "g",
        f"""
version: 0.3.0.dev0
name: g
datasets:
  - name: dept
    source: {source}
    primary_key: [deptno]
    fields:
      - name: deptno
        expression: {{sql: deptno}}
      - name: loc
        expression: {{sql: LOWER(dname)}}
    metrics:
      - name: max_loc
        expression: {{sql: MAX(loc)}}
      - name: max_source_loc
        expression: {{sql: {metric}}}
""",
    )
    return catalog


@pytest.mark.parametrize(
    "source, expected",
    [
        ("SELECT deptno, dname, loc FROM scott.dept", [("accounting", "NEW YORK")]),
        ("SELECT deptno, dname, NULL AS loc FROM scott.dept", [("accounting", None)]),
    ],
)
def test_source_column_reads_the_source_not_a_field(source, expected, scott_connection):
    """``source.loc`` is the source's column, never the field ``loc`` (core-spec/spec.md, Metric Scoping)."""
    catalog = _source_loc_catalog(source, "MAX(source.loc)")
    sql = expand("select agg(max_loc), agg(max_source_loc) from g.dept where deptno = 10", catalog)
    assert scott_connection.execute(sql).fetchall() == expected


def test_a_missing_source_column_fails_only_the_metric_that_reads_it(scott_connection):
    catalog = _source_loc_catalog("SELECT deptno, dname FROM scott.dept", "MAX(source.loc)")
    sql = expand("select agg(max_loc), agg(max_source_loc) from g.dept where deptno = 10", catalog)
    with pytest.raises(duckdb.BinderException, match="loc"):
        scott_connection.execute(sql)
    for query, expected in [
        ("select agg(max_loc) from g.dept where deptno = 10", [("accounting",)]),
        ("select deptno from g.dept where deptno = 10", [(10,)]),
        ("select * from g.dept where deptno = 10", [(10, "accounting")]),
        ("select deptno from (select * from g.dept) where deptno = 10", [(10,)]),
    ]:
        assert scott_connection.execute(expand(query, catalog)).fetchall() == expected, query


@pytest.mark.parametrize(
    "query",
    [
        "select agg(a.max_loc) from g.a a join g.b b on a.deptno = b.deptno",
        "select agg(max_loc) from g.a where exists (select 1 from g.b)",
        "select (select agg(max_loc) from g.a d) where exists (select 1 from g.b d)",
        "with b as (select * from g.b) select agg(max_loc) from g.a where deptno in (select deptno from b)",
        "select agg(max_loc) from (select max_loc from g.a) where exists (select 1 from g.b)",
    ],
)
def test_source_column_read_is_local_to_the_dataset_reference(query, scott_connection):
    catalog = Catalog()
    catalog.add_model(
        "g",
        """
version: 0.3.0.dev0
name: g
datasets:
  - name: a
    source: scott.dept
    primary_key: [deptno]
    fields:
      - {name: deptno, expression: {sql: deptno}}
    metrics:
      - {name: max_loc, expression: {sql: MAX(source.loc)}}
  - name: b
    source: SELECT deptno FROM scott.dept
    primary_key: [deptno]
    fields:
      - {name: deptno, expression: {sql: deptno}}
    metrics:
      - {name: other_loc, expression: {sql: MAX(source.loc)}}
""",
    )
    expected = scott_connection.execute("select max(loc) from scott.dept").fetchone()
    assert scott_connection.execute(expand(query, catalog)).fetchall() == [expected]
    with pytest.raises(duckdb.BinderException, match="loc"):
        scott_connection.execute(expand("select agg(other_loc) from g.b", catalog))


def test_a_source_column_read_in_one_alias_stays_out_of_another_row(scott_connection):
    # The two visible rows are identical. Only their private source values differ.
    catalog = Catalog()
    catalog.add_model(
        "g",
        """
version: 0.3.0.dev0
name: g
datasets:
  - name: t
    source: SELECT 1 AS id, 10 AS amount UNION ALL SELECT 1, 15
    fields:
      - {name: id, expression: {sql: id}}
    metrics:
      - {name: total, expression: {sql: SUM(source.amount)}}
""",
    )
    sql = expand("select count(distinct r), (select agg(total) from g.t r) from g.t r", catalog)
    assert scott_connection.execute(sql).fetchall() == [(1, 25)]
