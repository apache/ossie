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

from collections import Counter
from pathlib import Path

import duckdb
import pytest

from ossie_ost.expander import Catalog, expand
from ossie_ost.runner import Session

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def catalog():
    catalog = Catalog()
    catalog.add_model(
        "scott_model",
        (ROOT / "compliance/query/scott/scott_model.ossie.yaml").read_text(),
    )
    return catalog


@pytest.fixture
def connection():
    with duckdb.connect() as connection:
        connection.execute((ROOT / "ost/src/ossie_ost/fixtures/scott.sql").read_text())
        yield connection


def test_join_without_measures_executes(catalog, connection):
    sql = expand(
        """
        SELECT emp.ename, dept.dname
        FROM scott_model.emp
        LEFT JOIN scott_model.dept ON emp.deptno = dept.deptno
        WHERE emp.sal > 2900
        GROUP BY emp.ename, dept.dname
        """,
        catalog,
    )

    assert sorted(connection.execute(sql).fetchall()) == [
        ("FORD", "RESEARCH"),
        ("JONES", "RESEARCH"),
        ("KING", "ACCOUNTING"),
        ("SCOTT", "RESEARCH"),
    ]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT e.ename, d.dname FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno WHERE e.sal > 2900 ORDER BY e.ename",
        "SELECT dname, COUNT(*) FROM scott_model.emp JOIN scott_model.dept USING (deptno) GROUP BY dname",
        "SELECT e.ename, e.sal + 10 FROM scott_model.emp e LEFT JOIN scott_model.dept d ON e.deptno = d.deptno",
        "WITH staff AS (SELECT e.ename FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno) SELECT COUNT(*) FROM staff",
        "SELECT t.ename FROM (SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno) t",
        "SELECT e.sal AS emp_count FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno ORDER BY emp_count",
        "SELECT e.sal AS emp_count FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno ORDER BY EMP_COUNT",
        "SELECT e.deptno, COUNT(*) AS emp_count FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY e.deptno HAVING emp_count > 3",
        "SELECT d.* FROM scott_model.emp e JOIN scott.dept d ON e.deptno = d.deptno",
        'SELECT p.empno, p."10", d.dname FROM scott_model.emp PIVOT (SUM(sal) FOR deptno IN (10, 20)) AS p '
        "JOIN scott_model.dept d ON d.deptno = 10",
        "SELECT DISTINCT e.deptno, d.dname FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "WHERE EXISTS (SELECT 1 FROM scott_model.bonus b WHERE b.ename = e.ename)",
        "SELECT 'sum_sal', e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        # dname is the alias of emp, but a column of dept takes precedence.
        "SELECT dname FROM scott_model.emp dname JOIN scott_model.dept d ON dname.deptno = d.deptno",
    ],
)
def test_field_only_joins_match_plain_sql(query, catalog, connection):
    reference = query.replace("scott_model.", "scott.")
    actual = connection.execute(expand(query, catalog)).fetchall()
    expected = connection.execute(reference).fetchall()
    if "ORDER BY" in query:
        assert actual == expected
    else:
        assert Counter(actual) == Counter(expected)


def test_pivot_evaluates_its_measure_before_the_join(catalog, connection):
    query = (
        'SELECT p."10" FROM scott_model.emp e PIVOT (AGG(e.sum_sal) FOR deptno IN (10, 20)) AS p '
        "JOIN scott.dept d ON d.deptno = 10 WHERE p.ename = 'KING'"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(5000,)]


@pytest.mark.parametrize("aggregate", ["SUM(sal)", "AGG(sum_sal)"])
def test_pivot_and_join_evaluate_separate_aggregates(aggregate, catalog, connection):
    query = (
        f'SELECT p."10", AGG(d.dept_count) FROM scott_model.emp PIVOT ({aggregate} FOR deptno IN (10, 20)) AS p '
        "JOIN scott_model.dept d ON TRUE WHERE p.ename = 'KING' GROUP BY 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(5000, 4)]


def test_join_uses_the_alias_after_unpivot(catalog, connection):
    query = (
        "SELECT u.kind, AGG(emp.emp_count) FROM scott_model.emp UNPIVOT (val FOR kind IN (sal, comm)) AS u "
        "JOIN scott_model.emp ON u.empno = emp.empno GROUP BY u.kind ORDER BY u.kind"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [("comm", 4), ("sal", 14)]


def test_measure_evaluation_in_scalar_subquery_is_independent(catalog, connection):
    query = (
        "SELECT e.ename, (SELECT AGG(dept_count) FROM scott_model.dept) AS n "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno"
    )
    reference = "SELECT e.ename, (SELECT COUNT(*) FROM scott.dept) AS n FROM scott.emp e JOIN scott.dept d ON e.deptno = d.deptno"
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


@pytest.mark.parametrize(
    "subquery",
    [
        "SELECT sum_sal FROM (SELECT 1 AS sum_sal) t",
        "SELECT t.sum_sal FROM (SELECT 1 AS sum_sal) t",
        "SELECT sum_sal FROM (SELECT 1 AS n) t(sum_sal)",
        "SELECT sum_sal FROM (SELECT 0 AS n, 1 AS sum_sal) t(other)",
        "WITH t AS (SELECT 1 AS sum_sal) SELECT sum_sal FROM t",
        "SELECT (SELECT sum_sal) FROM (SELECT 1 AS sum_sal) t",
    ],
)
def test_subquery_local_field_does_not_use_outer_measure(subquery, catalog, connection):
    query = (
        f"SELECT e.ename, ({subquery}) AS n FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno ORDER BY e.ename LIMIT 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [("ADAMS", 1)]


@pytest.mark.parametrize(
    "subquery",
    [
        "SELECT sum_sal",
        "SELECT sum_sal FROM (SELECT 1 AS other) t",
        "SELECT (SELECT sum_sal) FROM (SELECT 1 AS other) t",
    ],
)
def test_correlated_measure_in_subquery_stays_unsupported(subquery, catalog):
    query = f"SELECT e.ename, ({subquery}) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno"
    with pytest.raises(ValueError, match="does not support measures through a join"):
        expand(query, catalog)


@pytest.mark.parametrize(
    ("subquery", "expected"),
    [
        (
            "EXISTS (SELECT 1 FROM scott.dept e WHERE e.deptno = 40)",
            [(10, 8750), (20, 10875), (30, 9400)],
        ),
        (
            "EXISTS (SELECT 1 FROM scott.dept e WHERE EXISTS (SELECT 1 WHERE e.deptno = 40))",
            [(10, 8750), (20, 10875), (30, 9400)],
        ),
        (
            "EXISTS (SELECT 1 FROM scott.dept ds WHERE ds.deptno = e.deptno AND ds.deptno = 10)",
            [(10, 8750)],
        ),
        (
            "EXISTS (SELECT 1 FROM (SELECT e::INT FROM range(1) t(e)) s WHERE e.deptno = 10)",
            [(10, 8750)],
        ),
        (
            "EXISTS (WITH t AS (SELECT COUNT(*) AS e FROM scott.emp) SELECT 1 FROM t WHERE e.deptno = 10)",
            [(10, 8750)],
        ),
        (
            "EXISTS (SELECT 1 FROM scott.emp e UNPIVOT (v FOR kind IN (sal)) AS p WHERE p.deptno = e.deptno AND p.deptno = 10)",
            [(10, 8750)],
        ),
    ],
)
def test_measure_join_group_key_rewrite_respects_subquery_scope(subquery, expected, catalog, connection):
    query = (
        "SELECT e.deptno, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY e.deptno HAVING {subquery} ORDER BY 1"
    )

    assert connection.execute(expand(query, catalog)).fetchall() == expected


def test_measure_join_correlates_group_key_when_only_subquery_uses_g(catalog, connection):
    query = """
        SELECT d.deptno, AGG(e.emp_count) AS emp_count,
               (SELECT COUNT(*) FROM scott.emp g
                WHERE g.deptno = d.deptno) AS subquery_count
        FROM scott_model.dept d
        JOIN scott_model.emp e ON e.deptno = d.deptno
        GROUP BY d.deptno
        ORDER BY d.deptno
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(10, 3, 3), (20, 5, 5), (30, 6, 6)]


@pytest.mark.parametrize(
    "source",
    [
        "scott_model.emp g",
        "(SELECT deptno FROM scott.emp) G",
        "scott.emp PIVOT (SUM(sal) FOR job IN ('CLERK')) AS g",
    ],
)
def test_measure_join_avoids_subquery_aliases(source, catalog, connection):
    query = (
        "SELECT d.deptno, AGG(g.emp_count), "
        f"(SELECT COUNT(*) FROM {source} WHERE g.deptno = d.deptno) "
        "FROM scott_model.dept d JOIN scott_model.emp g ON g.deptno = d.deptno "
        "GROUP BY d.deptno ORDER BY 1"
    )

    assert connection.execute(expand(query, catalog)).fetchall() == [(10, 3, 3), (20, 5, 5), (30, 6, 6)]


def test_measure_join_correlates_both_group_keys_in_subquery_with_cte(catalog, connection):
    query = """
        SELECT dept.dname, emp.job, AGG(emp.emp_count)
        FROM scott_model.dept JOIN scott_model.emp ON emp.deptno = dept.deptno
        GROUP BY dept.dname, emp.job
        HAVING EXISTS (
            WITH t AS (
                SELECT dname, job, COUNT(*) AS emp
                FROM scott.emp JOIN scott.dept USING (deptno)
                GROUP BY dname, job
            )
            SELECT 1 FROM t WHERE t.emp >= 2 AND t.dname = dept.dname AND t.job = emp.job
        )
        ORDER BY 1, 2
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [
        ("RESEARCH", "ANALYST", 2),
        ("RESEARCH", "CLERK", 2),
        ("SALES", "SALESMAN", 4),
    ]


@pytest.mark.parametrize(("alias", "parenthesized"), [("t", False), ("g", False), ("g", True)])
def test_measure_join_preserves_array_order(alias, parenthesized, catalog, connection):
    # Small arrays can stay sorted even when a join follows the ORDER BY.
    subquery = f"SELECT deptno FROM range(130000) {alias}(deptno) WHERE deptno % 3 = e.deptno % 3 ORDER BY deptno"
    if parenthesized:
        subquery = f"({subquery})"
    query = f"""
        SELECT e.deptno, AGG(e.emp_count), ARRAY({subquery})
        FROM scott_model.dept g JOIN scott_model.emp e ON e.deptno = g.deptno
        GROUP BY e.deptno ORDER BY 1
    """
    reference = query.replace("scott_model.", "scott.").replace("AGG(e.emp_count)", "COUNT(*)")
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


def test_measure_join_array_with_measure_and_scalar_subquery(catalog, connection):
    query = """
        SELECT e.deptno,
               [AGG(e.emp_count), (SELECT COUNT(*) FROM (SELECT 1 AS e) t WHERE e.deptno = 10)]
        FROM scott_model.emp e JOIN scott_model.dept d USING (deptno)
        GROUP BY e.deptno ORDER BY 1
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(10, [3, 1]), (20, [5, 0]), (30, [6, 0])]


@pytest.mark.parametrize("predicate", ["g.dname = 'SALES'", "(SELECT g.deptno) = 30", "struct_extract(g, 'deptno') = 30"])
def test_measure_join_having_uses_local_group_key(predicate, catalog, connection):
    query = f"""
        SELECT g.deptno FROM scott.dept g
        WHERE EXISTS (
            SELECT 1 FROM scott_model.dept g JOIN scott_model.emp e USING (deptno)
            GROUP BY deptno, dname, loc
            HAVING {predicate} AND AGG(e.emp_count) > (SELECT COUNT(*) FROM scott.emp g WHERE g.deptno = 20)
        )
        ORDER BY 1
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(10,), (20,), (30,), (40,)]


def test_measure_join_keeps_group_row_visible_to_subqueries(catalog, connection):
    query = """
        SELECT g.*, AGG(e.emp_count),
               (SELECT COUNT(*) FROM scott.emp t WHERE t.deptno = (g)['deptno']),
               (SELECT g.deptno FROM (SELECT {'deptno': 20} AS g) t)
        FROM scott_model.dept g JOIN scott_model.emp e ON e.deptno = g.deptno
        GROUP BY g.deptno, g.dname, g.loc ORDER BY 1
    """
    reference = query.replace("scott_model.", "scott.").replace("AGG(e.emp_count)", "COUNT(*)")

    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


@pytest.mark.parametrize("projection", ["COLUMNS(*)", "COLUMNS('.*')"])
def test_measure_join_keeps_group_row_out_of_columns(projection, catalog, connection):
    query = f"""
        SELECT {projection}, AGG(g.dept_count) AS n
        FROM scott_model.dept g SEMI JOIN scott.emp e USING (deptno)
        GROUP BY g.deptno, g.dname, g.loc
        HAVING g['deptno'] > 10 ORDER BY 1
    """
    result = connection.execute(expand(query, catalog))
    assert [column[0] for column in result.description] == ["deptno", "dname", "loc", "n"]
    assert result.fetchall() == [(20, "RESEARCH", "DALLAS", 1), (30, "SALES", "CHICAGO", 1)]


def test_measure_join_distinguishes_group_row_from_having_alias(catalog, connection):
    query = """
        SELECT g['deptno'], AGG(e.emp_count) AS g
        FROM scott_model.dept g JOIN scott_model.emp e ON e.deptno = g.deptno
        GROUP BY g.deptno, g.dname, g.loc HAVING g > 4 ORDER BY 1
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(20, 5), (30, 6)]


def test_measure_join_correlates_group_key_in_window_order(catalog, connection):
    query = """
        SELECT DISTINCT ON (g.dname) g.dname AS name, AGG(e.emp_count)
        FROM scott_model.dept g JOIN scott_model.emp e ON e.deptno = g.deptno
        GROUP BY dname, e.deptno
        WINDOW w AS (ORDER BY (SELECT COUNT(*) FROM scott.emp g WHERE g.deptno = e.deptno))
        QUALIFY ROW_NUMBER() OVER w <= 2 AND g.dname <> 'ACCOUNTING'
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [("RESEARCH", 5)]


@pytest.mark.parametrize(
    "source",
    [
        "(SELECT {'deptno': 20} AS d) t",
        "(SELECT ({'deptno': 20}) AS d) t",
        "(VALUES ({'deptno': 20})) t(d)",
        "(WITH t AS (SELECT {'deptno': 20} AS x) SELECT x AS d FROM t) s",
    ],
)
def test_measure_join_keeps_local_struct_in_qualify_subquery(source, catalog, connection):
    query = f"""
        SELECT d.deptno, AGG(e.emp_count), ROW_NUMBER() OVER (ORDER BY d.deptno) AS rn
        FROM scott_model.dept d JOIN scott_model.emp e USING (deptno)
        GROUP BY d.deptno
        QUALIFY (SELECT d.deptno FROM {source}) = 20
        ORDER BY 1
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(10, 3, 1), (20, 5, 2), (30, 6, 3)]


@pytest.mark.parametrize(
    "subquery",
    [
        "SELECT 1 FROM (SELECT 1 AS g) t WHERE e.deptno = 10 AND g.deptno = 20",
        "SELECT 1 WHERE e.deptno = 10 AND EXISTS (SELECT 1 FROM (SELECT 1 AS g) t WHERE g.deptno = 20)",
    ],
)
def test_measure_join_distinguishes_same_named_keys_in_subquery(subquery, catalog, connection):
    query = f"""
        SELECT e.deptno, g.deptno, AGG(e.emp_count)
        FROM scott_model.dept g JOIN scott_model.emp e ON TRUE
        GROUP BY e.deptno, g.deptno
        HAVING EXISTS ({subquery})
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(10, 20, 3)]


@pytest.mark.parametrize(
    ("outer_alias", "key"),
    [
        ("g", "g.deptno"),
        ("g_2", "g_2['deptno']"),
        ("g_2", "(WITH t AS (SELECT g_2.deptno AS n) SELECT n FROM t)"),
    ],
)
def test_measure_join_preserves_outer_reference_when_renaming_spine(outer_alias, key, catalog, connection):
    query = f"""
        SELECT {outer_alias}.deptno FROM scott.dept {outer_alias}
        WHERE EXISTS (
            SELECT 1 FROM scott_model.emp e JOIN scott_model.dept d USING (deptno)
            GROUP BY d.deptno
            HAVING d.deptno = {key} AND AGG(e.emp_count) >= (SELECT COUNT(*) FROM scott.emp g WHERE g.deptno = 20)
        )
        ORDER BY 1
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(20,), (30,)]


@pytest.mark.parametrize(
    ("source", "value", "expected"),
    [
        ("scott.dept", 40, [10, 20, 30]),
        ("(SELECT * FROM scott.dept) t", 10, [10, 20, 30]),
        ("(SELECT deptno FROM scott.dept) t", 10, [10, 20, 30]),
        ("scott.salgrade", 10, [10]),
    ],
)
def test_measure_join_leaves_unqualified_group_key_binding_to_database(source, value, expected, catalog, connection):
    query = (
        "SELECT deptno AS department, AGG(e.sum_sal) "
        "FROM scott_model.emp e JOIN scott_model.dept d USING (deptno) "
        f"GROUP BY deptno HAVING EXISTS (SELECT 1 FROM {source} WHERE deptno = {value}) ORDER BY 1"
    )

    assert [row[0] for row in connection.execute(expand(query, catalog)).fetchall()] == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("scott.salgrade", [("SALES", 9400)]),
        ("scott.dept", [("ACCOUNTING", 8750), ("RESEARCH", 10875), ("SALES", 9400)]),
    ],
)
def test_qualified_group_key_is_visible_under_its_input_name_in_subqueries(source, expected, catalog, connection):
    query = (
        "SELECT d.dname AS name, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY d.dname HAVING EXISTS (SELECT 1 FROM {source} WHERE dname = 'SALES') ORDER BY name"
    )
    result = connection.execute(expand(query, catalog))
    assert [column[0] for column in result.description] == ["name", "total"]
    assert result.fetchall() == expected


@pytest.mark.parametrize("keys", ["e.deptno, d.deptno", "d.deptno, e.deptno"])
@pytest.mark.parametrize(
    "join",
    ["scott_model.dept d LEFT JOIN scott_model.emp e", "scott_model.emp e RIGHT JOIN scott_model.dept d"],
)
def test_measure_join_using_column_follows_the_preserved_side(join, keys, catalog, connection):
    query = f"""
        SELECT deptno, d.deptno, e.deptno, AGG(e.emp_count)
        FROM {join} USING (deptno)
        GROUP BY {keys}
        HAVING deptno = 40
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(40, 40, None, 0)]


def test_measure_join_using_column_and_order_by_alias(catalog, connection):
    query = """
        SELECT e.deptno AS deptno, (d.deptno), AGG(e.emp_count)
        FROM scott_model.dept d LEFT JOIN scott_model.emp e USING (deptno)
        GROUP BY e.deptno, d.deptno
        HAVING deptno > 20
        ORDER BY deptno NULLS FIRST
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(None, 40, 0), (30, 30, 6)]


@pytest.mark.parametrize("subquery", ["SELECT MIN(deptno) FROM scott.dept", "SELECT 10 AS deptno WHERE deptno = 10"])
def test_measure_join_using_column_in_subqueries(subquery, catalog, connection):
    query = f"""
        SELECT deptno, ({subquery}), AGG(e.emp_count)
        FROM scott_model.dept d LEFT JOIN scott_model.emp e USING (deptno)
        GROUP BY e.deptno, d.deptno
        HAVING EXISTS (SELECT 1 FROM scott.salgrade WHERE deptno = 40)
    """
    assert connection.execute(expand(query, catalog)).fetchall() == [(40, 10, 0)]


def test_measure_join_compound_group_key_rewrite_respects_subquery_scope(catalog, connection):
    query = (
        "SELECT e.deptno + 1 AS group_key, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY e.deptno + 1 "
        "HAVING EXISTS (SELECT 1 FROM scott.dept e WHERE e.deptno + 1 = 41) ORDER BY 1"
    )

    assert connection.execute(expand(query, catalog)).fetchall() == [(11, 8750), (21, 10875), (31, 9400)]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT e.sum_sal FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT sum_sal FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT e.sum_sal AS total FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT e.sum_sal + 1 FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT * FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT e.* FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT AGG(sum_sal) FROM (SELECT e.sum_sal FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno) t",
        "SELECT AGG(sum_sal) FROM (SELECT * FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno) t",
        "WITH staff AS (SELECT e.sum_sal FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno) SELECT AGG(sum_sal) FROM staff",
        "SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno WHERE e.sum_sal > 0",
        "SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.sum_sal = d.deptno",
        "SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno ORDER BY e.sum_sal",
        "SELECT e.ename, (SELECT e.sum_sal) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT e.deptno FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY e.deptno HAVING sum_sal > 0",
        "SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno QUALIFY sum_sal > 0",
        "SELECT COLUMNS(*) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT COLUMNS('sal') FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT e.ename FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno WHERE COLUMNS(*) IS NOT NULL",
        "SELECT e FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
        "SELECT emp FROM scott_model.emp JOIN scott_model.dept ON emp.deptno = dept.deptno",
        "SELECT e.ename, (SELECT e) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno",
    ],
)
def test_join_using_unevaluated_measures_stays_unsupported(query, catalog):
    with pytest.raises(ValueError, match="does not support measures through a join"):
        expand(query, catalog)


@pytest.mark.parametrize(
    ("alias", "having", "expected"),
    [
        ("g2", "", [(10, 1300), (10, 2450), (10, 5000)]),
        ("G2", " HAVING AGG(e.sum_sal) < 6000", [(10, 1300), (10, 2450), (10, 5000)]),
        ("g2", " HAVING AGG(e.sum_sal) > 6000", []),
    ],
)
def test_measure_join_keeps_distinct_grouping_keys(alias, having, expected, catalog, connection):
    query = (
        f"SELECT e.deptno AS {alias}, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"WHERE e.deptno = 10 GROUP BY e.deptno, e.job{having} ORDER BY total"
    )

    assert connection.execute(expand(query, catalog)).fetchall() == expected


@pytest.mark.parametrize(
    ("projection", "key", "suffix"),
    [
        ("'all' AS job", "job", "ORDER BY total"),
        ("'all' AS job", "(job, e.deptno)", "ORDER BY total"),
        ("'all' AS job", "job", "HAVING AGG(e.sum_sal) > 10000"),
        ("'all' AS label", "label", "ORDER BY total"),
        ("e.job AS job", "job", "ORDER BY job"),
        ("e.job AS sum_sal", "sum_sal", "ORDER BY total"),
        ("e.job AS SUM_SAL", "sum_sal", "ORDER BY total"),
        ("e.job AS emp_count", "emp_count", "ORDER BY total"),
        ("-e.empno AS empno", "empno", "ORDER BY empno"),
        ("-empno AS empno", "empno", "ORDER BY empno"),
        ("(SELECT e.empno) AS empno", "empno", "ORDER BY empno"),
        ("(SELECT MAX(e.empno) FROM scott.emp e) AS empno", "empno", "ORDER BY empno, total"),
    ],
)
def test_measure_join_resolves_group_by_input_before_select_alias(projection, key, suffix, catalog, connection):
    query = (
        f"SELECT {projection}, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY {key} {suffix}"
    )
    reference = query.replace("scott_model.", "scott.").replace("AGG(e.sum_sal)", "SUM(e.sal)")
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


@pytest.mark.parametrize("key", ["1", "'all'"])
def test_measure_join_groups_by_position_or_expression_with_unknown_input(key, catalog, connection):
    query = (
        "SELECT 'all' AS label, AGG(e.sum_sal) FROM scott_model.emp e "
        "JOIN (SELECT * FROM scott.dept) d ON e.deptno = d.deptno "
        f"GROUP BY {key}"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [("all", 29025)]


def test_measure_join_rejects_ambiguous_group_by_input_despite_select_alias(catalog, connection):
    query = (
        "SELECT 'all' AS deptno, AGG(e.sum_sal) FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY deptno"
    )
    with pytest.raises(duckdb.BinderException, match="Ambiguous"):
        connection.execute(expand(query, catalog))


@pytest.mark.parametrize(
    ("join", "projection"),
    [
        ("JOIN", "e.deptno"),
        ("LEFT JOIN", "e.deptno"),
        ("RIGHT JOIN", "d.deptno"),
        ("FULL JOIN", "deptno"),
    ],
)
def test_measure_join_group_by_using_column(join, projection, catalog, connection):
    query = (
        f"SELECT {projection} AS deptno, AGG(e.sum_sal) AS total FROM scott_model.emp e "
        f"{join} scott_model.dept d USING (deptno) GROUP BY deptno ORDER BY 1"
    )
    reference = query.replace("scott_model.", "scott.").replace("AGG(e.sum_sal)", "SUM(e.sal)")
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


@pytest.mark.parametrize("alias", ["loc", "label"])
@pytest.mark.parametrize("prefix", ["", "memory."])
def test_session_binds_group_by_name_with_physical_join_input(alias, prefix):
    session = Session(timeout=10, extra=None)
    try:
        session.connect("scott")
        session.catalog.add_model("scott_model", (ROOT / "compliance/query/scott/scott_model.ossie.yaml").read_text())
        query = (
            f"SELECT 'all' AS {alias}, AGG(e.sum_sal) AS total FROM {prefix}scott_model.emp e "
            f"JOIN scott.dept d ON e.deptno = d.deptno GROUP BY {alias} ORDER BY total"
        )
        reference = query.replace("scott_model.emp", "scott.emp").replace("AGG(e.sum_sal)", "SUM(e.sal)")
        assert session.query(query) == session.query(reference)
    finally:
        session.close()


def test_join_that_evaluates_measures_keeps_its_results(catalog, connection):
    query = (
        "SELECT d.dname, AGG(e.sum_sal) FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY d.dname ORDER BY d.dname"
    )
    reference = (
        "SELECT d.dname, SUM(e.sal) FROM scott.emp e JOIN scott.dept d ON e.deptno = d.deptno GROUP BY d.dname ORDER BY d.dname"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


@pytest.mark.parametrize(
    ("window", "total"),
    [
        ("SUM(AGG(e.sum_sal)) OVER ()", 29025),
        ("SUM(COALESCE(AGG(e.sum_sal), 0) + e.deptno) OVER ()", 29085),
        ("SUM((AGG(e.sum_sal))) OVER ()", 29025),
        ("SUM(CAST(AGG(e.sum_sal) AS DOUBLE)) OVER ()", 29025),
        # Departments 10 and 20 have no commissions. The window adds 100 for each.
        ("SUM(COALESCE(AGG(e.sum_comm), 100)) OVER ()", 2400),
        ("SUM(COALESCE(MEASURE(e.sum_comm), 100)) OVER ()", 2400),
        ("SUM((AGG(e.sum_sal))) FILTER (WHERE e.deptno <> 30) OVER ()", 19625),
    ],
)
def test_window_over_evaluated_measure_in_join(window, total, catalog, connection):
    query = (
        f"SELECT e.deptno, {window} AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY e.deptno ORDER BY e.deptno"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(10, total), (20, total), (30, total)]


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        ("LAG((AGG(e.sum_sal))) RESPECT NULLS OVER (ORDER BY e.deptno)", [None, 8750, 10875]),
        # Department 30 has all the commissions. Visit it first so the two modifiers differ.
        ("LAST_VALUE((AGG(e.sum_comm))) IGNORE NULLS OVER (ORDER BY e.deptno DESC)", [2200, 2200, 2200]),
        ("LAST_VALUE((AGG(e.sum_comm))) RESPECT NULLS OVER (ORDER BY e.deptno DESC)", [None, None, 2200]),
    ],
)
def test_window_null_treatment_over_measure_in_join(window, expected, catalog, connection):
    query = (
        f"SELECT e.deptno, {window} AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY e.deptno ORDER BY e.deptno"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == list(zip([10, 20, 30], expected, strict=True))


@pytest.mark.parametrize("group", ["1", "department"])
@pytest.mark.parametrize("operand", ["DEPARTMENT", "(e.deptno + 1)"])
def test_window_accepts_a_resolved_grouping_expression(group, operand, catalog, connection):
    query = (
        f"SELECT e.deptno + 1 AS department, SUM(AGG(e.sum_sal) + {operand}) OVER () "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY {group} ORDER BY 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(11, 29088), (21, 29088), (31, 29088)]


def test_window_rejects_a_column_inside_a_grouping_expression(catalog):
    query = (
        "SELECT e.deptno + 1, SUM(AGG(e.sum_sal) + e.deptno) OVER () "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY 1"
    )
    with pytest.raises(ValueError, match="does not support plain aggregates in a join"):
        expand(query, catalog)


@pytest.mark.parametrize(
    "expression",
    [
        "SUM(e.sal)",
        "SUM((AGG(e.sum_sal)))",
        "SUM(e.sal + AGG(e.sum_sal)) OVER ()",
        "LAG(AGG(e.sum_sal) + e.sal) RESPECT NULLS OVER (ORDER BY e.deptno)",
        "LAST_VALUE(e.comm) IGNORE NULLS OVER (ORDER BY e.deptno)",
        "SUM(d.deptno + AGG(e.sum_sal)) OVER ()",
        "SUM(1) FILTER (WHERE AGG(e.sum_sal) > 0) OVER ()",
        "SUM(e.sal * 0 + COALESCE(AGG(e.sum_sal), 0)) OVER ()",
        "SUM(AGG(e.sum_sal)) FILTER (WHERE e.sal > 0) OVER ()",
        "SUM((SELECT AGG(sum_sal) FROM scott_model.emp)) OVER ()",
        "SUM(AGG(e.sum_sal)) OVER (ORDER BY MAX(e.sal))",
    ],
)
def test_measure_join_still_rejects_plain_aggregates(expression, catalog):
    query = (
        f"SELECT e.deptno, AGG(e.sum_sal), {expression} "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY e.deptno"
    )
    with pytest.raises(ValueError, match="does not support plain aggregates in a join"):
        expand(query, catalog)


def test_grouping_keys_with_the_same_name_keep_their_names(catalog, connection):
    # Two SELECT items named deptno. The expansion keeps both names, in
    # SELECT list order, as SQL does.
    query = (
        "SELECT e.deptno, d.deptno, AGG(e.sum_sal) AS sum_sal FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY e.deptno, d.deptno"
    )
    reference = (
        "SELECT e.deptno, d.deptno, SUM(e.sal) AS sum_sal FROM scott.emp e "
        "JOIN scott.dept d ON e.deptno = d.deptno GROUP BY e.deptno, d.deptno"
    )
    result = connection.execute(expand(query, catalog))
    assert [c[0] for c in result.description] == ["deptno", "deptno", "sum_sal"]
    assert sorted(result.fetchall()) == sorted(connection.execute(reference).fetchall())


@pytest.mark.parametrize(
    ("cte", "group_by"),
    [
        ("joined", ""),
        ("JOINED", ""),
        ("joined", " GROUP BY e.deptno"),
        ("spine", " GROUP BY e.deptno"),
        ("SPINE", " GROUP BY e.deptno"),
    ],
)
def test_measure_join_avoids_user_cte_names(cte, group_by, catalog, connection):
    query = (
        f"WITH {cte} AS (SELECT 10 AS deptno) SELECT AGG(e.sum_sal) "
        f"FROM scott_model.emp e JOIN {cte} d ON e.deptno = d.deptno{group_by}"
    )

    assert connection.execute(expand(query, catalog)).fetchall() == [(8750,)]


@pytest.mark.parametrize(
    ("table", "group_by"),
    [("joined", ""), ("JOINED", " GROUP BY e.deptno"), ("spine", " GROUP BY e.deptno")],
)
def test_measure_join_avoids_physical_table_names(table, group_by, catalog, connection):
    connection.execute(f"CREATE TABLE {table} AS SELECT 10 AS deptno")
    order_by = " ORDER BY e.deptno" if group_by else ""
    query = (
        f"SELECT AGG(e.sum_sal), (SELECT COUNT(*) FROM {table}) FROM scott_model.emp e "
        f"JOIN scott_model.dept d ON e.deptno = d.deptno{group_by}{order_by}"
    )

    expected = [(29025, 1)] if not group_by else [(8750, 1), (10875, 1), (9400, 1)]
    assert connection.execute(expand(query, catalog)).fetchall() == expected


@pytest.mark.parametrize(
    ("same_name_table", "group_by", "expected"),
    [
        (False, "", [(29025,)]),
        (True, "", [(29025,)]),
        (True, " GROUP BY e.deptno ORDER BY e.deptno", [(8750,), (10875,), (9400,)]),
    ],
)
def test_measure_join_preserves_recursive_cte(same_name_table, group_by, expected, catalog, connection):
    if same_name_table:
        # Without RECURSIVE the second arm reads this table and stops at department 20.
        connection.execute("CREATE TABLE ids AS SELECT 10 AS n")
    query = (
        "WITH RECURSIVE ids(n) AS (SELECT 10 UNION ALL SELECT n + 10 FROM ids WHERE n < 30) "
        "SELECT AGG(e.sum_sal) FROM scott_model.emp e JOIN ids ON e.deptno = ids.n" + group_by
    )

    assert connection.execute(expand(query, catalog)).fetchall() == expected


def test_measure_join_keeps_nonrecursive_cte(catalog, connection):
    connection.execute("CREATE TABLE ids AS SELECT 10 AS n")
    query = "WITH ids(n) AS (SELECT n + 10 FROM ids) SELECT AGG(e.sum_sal) FROM scott_model.emp e JOIN ids ON e.deptno = ids.n"

    assert connection.execute(expand(query, catalog)).fetchall() == [(10875,)]


MEASURE_JOIN = "SELECT AGG(e.sum_sal) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "WITH RECURSIVE ids(n) AS (SELECT 10 UNION ALL SELECT n + 10 FROM ids WHERE n < 30) "
            "SELECT AGG(e.sum_sal) FROM scott_model.emp e JOIN ids ON e.deptno = ids.n UNION ALL SELECT 0",
            [(0,), (29025,)],
        ),
        ("SELECT 0 UNION ALL " + MEASURE_JOIN, [(0,), (29025,)]),
        ("SELECT 0 UNION ALL SELECT 1 UNION ALL " + MEASURE_JOIN, [(0,), (1,), (29025,)]),
        (MEASURE_JOIN + " UNION ALL " + MEASURE_JOIN, [(29025,), (29025,)]),
        ("SELECT 29025 EXCEPT " + MEASURE_JOIN, []),
        ("SELECT * FROM (SELECT 0 AS s UNION ALL " + MEASURE_JOIN + ") t", [(0,), (29025,)]),
    ],
)
def test_measure_join_in_set_operation(query, expected, catalog, connection):
    assert sorted(connection.execute(expand(query, catalog)).fetchall()) == expected


def test_measure_join_ctes_stay_in_their_set_operation_branch(catalog, connection):
    # The first branch's "joined" CTE must not hide this table from the second branch.
    connection.execute("CREATE TABLE joined AS SELECT 1 AS n")
    query = MEASURE_JOIN + " UNION ALL SELECT n FROM joined"

    assert sorted(connection.execute(expand(query, catalog)).fetchall()) == [(1,), (29025,)]


@pytest.mark.parametrize(
    ("query", "reference"),
    [
        (
            "SELECT e.ename FROM scott_model.emp e WHERE sal > 2900 ORDER BY e.ename",
            "SELECT e.ename FROM scott.emp e WHERE sal > 2900 ORDER BY e.ename",
        ),
        (
            "SELECT COUNT(*) FROM scott_model.emp",
            "SELECT COUNT(*) FROM scott.emp",
        ),
        (
            "SELECT e.sal AS sum_sal FROM scott_model.emp e ORDER BY SUM_SAL",
            "SELECT e.sal AS sum_sal FROM scott.emp e ORDER BY SUM_SAL",
        ),
        (
            "SELECT AGG(total) FROM (SELECT sum_sal AS total FROM scott_model.emp) t",
            "SELECT SUM(sal) FROM scott.emp",
        ),
        (
            "SELECT (SELECT e.sal FROM (SELECT 1), (SELECT 2)) AS v FROM scott_model.emp e ORDER BY v",
            "SELECT (SELECT e.sal FROM (SELECT 1), (SELECT 2)) AS v FROM scott.emp e ORDER BY v",
        ),
    ],
)
def test_single_relation_queries_keep_their_results(query, reference, catalog, connection):
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


def test_field_only_join_keeps_query_source_inside_derived_table(catalog, connection):
    model = catalog.models["scott_model"]
    datasets = [
        dataset.model_copy(update={"source": "SELECT * FROM scott.emp WHERE sal > 2900"}) if dataset.name == "emp" else dataset
        for dataset in model.datasets
    ]
    catalog.models["scott_model"] = model.model_copy(update={"datasets": datasets})
    query = "SELECT e.ename, d.dname FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno ORDER BY e.ename"
    reference = (
        "SELECT e.ename, d.dname FROM (SELECT * FROM scott.emp WHERE sal > 2900) e "
        "JOIN scott.dept d ON e.deptno = d.deptno ORDER BY e.ename"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


@pytest.fixture
def implicit_join_catalog():
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
        version: 0.3.0.dev0
        name: m
        datasets:
          - name: a
            source: SELECT 1 AS k, 10 AS m
            primary_key: [k]
            fields: [{name: k, expression: {sql: k}}]
            metrics: [{name: m, expression: {sql: SUM(k)}}]
          - name: b
            source: SELECT 1 AS k, 20 AS m
            primary_key: [k]
            fields: [{name: k, expression: {sql: k}}]
            metrics: [{name: m, expression: {sql: SUM(k)}}]
          - name: c
            source: SELECT 1 AS k, 20 AS m
            primary_key: [k]
            fields: [{name: k, expression: {sql: k}}]
            metrics: [{name: n, expression: {sql: SUM(k)}}]
        """,
    )
    return catalog


@pytest.mark.parametrize(
    "query",
    [
        "SELECT a.k FROM m.a a JOIN m.b b USING (m)",
        "SELECT a.k FROM m.a a JOIN m.b b USING (M)",
        "SELECT a.k FROM m.a a NATURAL JOIN m.b b",
        "SELECT a.k FROM m.a a NATURAL LEFT JOIN m.b b",
        "SELECT AGG(a.m) FROM m.a a JOIN m.b b USING (m)",
        "SELECT AGG(a.m) FROM m.a a NATURAL JOIN m.b b",
        "SELECT a.k FROM m.a a JOIN (SELECT 10 AS m) b USING (m)",
        "SELECT a.k FROM (SELECT 10 AS m) b JOIN m.a a USING (m)",
        "SELECT a.k FROM m.a a NATURAL JOIN (SELECT 10 AS m) b",
    ],
)
def test_implicit_measure_join_keys_are_rejected(query, implicit_join_catalog):
    with pytest.raises(ValueError, match="measure.*join key"):
        expand(query, implicit_join_catalog)


@pytest.mark.parametrize(
    "join",
    [
        "JOIN m.c c USING (k)",
        "NATURAL JOIN m.c c",
        "NATURAL LEFT JOIN m.c c",
    ],
)
def test_implicit_field_join_keys_use_model_columns(join, implicit_join_catalog, connection):
    # Both physical sources also have an undeclared column m. A NATURAL
    # JOIN of the model relations must compare only the shared field k.
    query = f"SELECT a.k, c.k FROM m.a a {join}"
    assert connection.execute(expand(query, implicit_join_catalog)).fetchall() == [(1, 1)]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT a.k FROM m.a a NATURAL JOIN (SELECT 1 AS k) b",
        "SELECT a.k FROM m.a a NATURAL JOIN (SELECT 1 AS other) b(k)",
        "WITH b AS (SELECT 1 AS k) SELECT a.k FROM m.a a NATURAL JOIN b",
        "WITH b(k) AS (SELECT 1 AS other) SELECT a.k FROM m.a a NATURAL JOIN b",
        "SELECT a.k FROM m.a a NATURAL JOIN (SELECT 1 AS other) b",
        "SELECT a.k FROM (SELECT 1 AS k, 10 AS m) a JOIN (SELECT 1 AS k, 10 AS m) b USING (m) JOIN m.a c ON a.k = c.k",
        "SELECT AGG(a.m) FROM m.a a NATURAL JOIN m.c c",
    ],
)
def test_implicit_join_keys_respect_each_join_scope(query, implicit_join_catalog, connection):
    assert connection.execute(expand(query, implicit_join_catalog)).fetchall() == [(1,)]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        # k backs the measure m, but t does not output it.
        ("SELECT b.k FROM (SELECT m FROM m.a) t JOIN (SELECT 1 AS k) b USING (k)", "k is not a column of the left side"),
        ("SELECT b.k FROM (SELECT 1 AS k) b JOIN (SELECT m FROM m.a) t USING (k)", "k is not a column of the right side"),
        (
            "WITH t AS (SELECT m FROM m.a) SELECT b.k FROM t JOIN (SELECT 1 AS k) b USING (k)",
            "k is not a column of the left side",
        ),
        # A forwarding star does not output k either.
        (
            "SELECT b.k FROM (SELECT * FROM (SELECT m FROM m.a) x) t JOIN (SELECT 1 AS k) b USING (k)",
            "k is not a column of the left side",
        ),
        (
            "SELECT b.k FROM (SELECT 1 AS label, x.* FROM (SELECT m FROM m.a) x) t JOIN (SELECT 1 AS k) b USING (k)",
            "k is not a column of the left side",
        ),
        # The source of c has a column m, which c does not declare.
        ("SELECT c.k FROM m.c c JOIN (SELECT 20 AS m) x USING (m)", "m is not a column of the left side"),
    ],
)
def test_using_key_must_be_a_logical_column_of_both_sides(query, message, implicit_join_catalog):
    with pytest.raises(ValueError, match=f"USING column {message}"):
        expand(query, implicit_join_catalog)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT t.deptno FROM (SELECT (deptno) FROM scott_model.emp) t NATURAL JOIN (SELECT 10 AS deptno) u",
        "SELECT * FROM (SELECT deptno::INT, dname FROM scott_model.dept) t "
        "NATURAL JOIN (SELECT 'SALES' AS dname, 10 AS deptno) u",
        "SELECT * FROM (SELECT COALESCE(deptno, 0), dname FROM scott_model.dept) t(d) NATURAL JOIN (SELECT 'SALES' AS dname) u",
    ],
)
def test_natural_join_of_unnamed_subquery_columns_matches_plain_sql(query, catalog, connection):
    # DuckDB names an expression without an alias after its SQL text.
    reference = query.replace("scott_model.", "scott.")
    actual = connection.execute(expand(query, catalog)).fetchall()
    assert Counter(actual) == Counter(connection.execute(reference).fetchall())


def test_natural_join_with_unknown_source_columns_is_rejected(implicit_join_catalog):
    with pytest.raises(ValueError, match="cannot resolve NATURAL JOIN keys"):
        expand("SELECT a.k FROM m.a a NATURAL JOIN other_table b", implicit_join_catalog)


@pytest.mark.parametrize("join", ["NATURAL JOIN", "NATURAL LEFT JOIN", "NATURAL FULL JOIN"])
@pytest.mark.parametrize("measure_input", [False, True])
def test_natural_join_of_measure_free_inputs_uses_model_fields(join, measure_input, implicit_join_catalog, connection):
    model = implicit_join_catalog.models["m"]
    datasets = [
        dataset.model_copy(update={"metrics": []}) if dataset.name in ("a", "b") else dataset for dataset in model.datasets
    ]
    implicit_join_catalog.models["m"] = model.model_copy(update={"datasets": datasets})
    query = f"SELECT a.k, b.k FROM m.a a {join} m.b b"
    if measure_input:
        query += " JOIN m.c c ON a.k = c.k"

    assert connection.execute(expand(query, implicit_join_catalog)).fetchall() == [(1, 1)]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT b.k FROM (SELECT m FROM m.a) t NATURAL JOIN (SELECT 2 AS k) b",
        "WITH t AS (SELECT m FROM m.a) SELECT b.k FROM t NATURAL JOIN (SELECT 2 AS k) b",
        "SELECT b.k FROM (SELECT m AS total FROM m.a) t NATURAL JOIN (SELECT 2 AS k) b",
        "WITH t AS (SELECT m AS total FROM m.a) SELECT b.k FROM t NATURAL JOIN (SELECT 2 AS k) b",
        "SELECT b.k FROM (SELECT m FROM (SELECT m FROM m.a) x) t NATURAL JOIN (SELECT 2 AS k) b",
        "SELECT b.k FROM (SELECT * FROM (SELECT m FROM m.a) x) t NATURAL JOIN (SELECT 2 AS k) b",
        "SELECT b.k FROM (SELECT 1 AS label, x.* FROM (SELECT m FROM m.a) x) t NATURAL JOIN (SELECT 2 AS k) b",
    ],
)
def test_natural_join_does_not_use_measure_backing_columns(query, implicit_join_catalog, connection):
    assert connection.execute(expand(query, implicit_join_catalog)).fetchall() == [(2,)]


def test_natural_join_does_not_use_measure_backing_columns_multi_row(connection):
    catalog = Catalog()
    catalog.add_model(
        "m",
        """
        version: 0.3.0.dev0
        name: m
        datasets:
          - name: a
            source: SELECT 1 AS k UNION ALL SELECT 3 AS k
            primary_key: [k]
            fields: [{name: k, expression: {sql: k}}]
            metrics: [{name: m, expression: {sql: SUM(k)}}]
        """,
    )
    query = "SELECT b.k FROM (SELECT m FROM m.a) t NATURAL JOIN (SELECT 2 AS k) b ORDER BY b.k"
    assert connection.execute(expand(query, catalog)).fetchall() == [(2,), (2,)]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT b.k FROM (SELECT m FROM m.a) t NATURAL JOIN (SELECT 2 AS m, 2 AS k) b",
        "WITH t AS (SELECT m AS total FROM m.a) SELECT b.k FROM t NATURAL JOIN (SELECT 2 AS total, 2 AS k) b",
    ],
)
def test_natural_join_still_rejects_logical_measure_keys(query, implicit_join_catalog):
    with pytest.raises(ValueError, match="measure.*join key"):
        expand(query, implicit_join_catalog)


@pytest.mark.parametrize(
    "relation",
    [
        "(SELECT k, m FROM m.a) t",
        "(SELECT * FROM (SELECT k, m FROM m.a) x) t",
        "(SELECT 1 AS label, x.* FROM (SELECT k, m FROM m.a) x) t",
    ],
)
@pytest.mark.parametrize(("key", "expected"), [(1, [(1,)]), (2, [])])
def test_natural_join_keeps_explicit_logical_field_keys(relation, key, expected, implicit_join_catalog, connection):
    query = f"SELECT b.k FROM {relation} NATURAL JOIN (SELECT {key} AS k) b"
    assert connection.execute(expand(query, implicit_join_catalog)).fetchall() == expected


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        ("WHERE FALSE GROUP BY ()", [(None, 0)]),
        ("WHERE FALSE GROUP BY (())", [(None, 0)]),
        ("WHERE FALSE GROUP BY (), ()", [(None, 0)]),
        ("WHERE FALSE GROUP BY () HAVING AGG(e.emp_count) = 0", [(None, 0)]),
        ("WHERE FALSE GROUP BY () HAVING AGG(e.emp_count) > 0", []),
        ("WHERE FALSE GROUP BY e.deptno", []),
        ("WHERE FALSE GROUP BY (), e.deptno", []),
        ("WHERE FALSE", [(None, 0)]),
        ("GROUP BY ()", [(29025, 14)]),
    ],
)
def test_measure_join_empty_grouping_list(clause, expected, catalog, connection):
    query = (
        "SELECT AGG(e.sum_sal), AGG(e.emp_count) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno " + clause
    )

    assert connection.execute(expand(query, catalog)).fetchall() == expected


@pytest.mark.parametrize("keys", ["(e.deptno, e.job)", "(1, 2)", "(e.deptno, (e.job, ()))", "e.deptno, e.job"])
def test_measure_join_grouping_list(keys, catalog, connection):
    query = (
        "SELECT e.deptno, e.job, AGG(e.sum_sal) FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"WHERE e.deptno = 10 GROUP BY {keys} ORDER BY e.job"
    )
    reference = query.replace("scott_model.", "scott.").replace("AGG(e.sum_sal)", "SUM(e.sal)")

    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


def test_measure_join_checks_positions_inside_grouping_list(catalog):
    query = (
        "SELECT e.deptno, AGG(e.sum_sal) FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY (1, 3)"
    )

    with pytest.raises(ValueError, match="GROUP BY position 3 is outside the SELECT list"):
        expand(query, catalog)


@pytest.mark.parametrize("position", [-1, 0, 3])
def test_measure_join_rejects_out_of_range_group_by_positions(position, catalog):
    query = (
        "SELECT AGG(e.sum_sal) AS total, e.deptno "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY {position}"
    )

    with pytest.raises(ValueError, match="GROUP BY position"):
        expand(query, catalog)


def test_measure_join_matches_integer_unary_plus_in_both_grouping_expressions(catalog, connection):
    query = (
        "SELECT e.deptno + +1 AS k, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY e.deptno + +1 ORDER BY 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(11, 8750), (21, 10875), (31, 9400)]


@pytest.mark.parametrize(("item", "key"), [("1", "+1"), ("+1", "1")])
def test_measure_join_keeps_integer_unary_plus_distinct_in_grouping_expressions(item, key, catalog, connection):
    query = (
        f"SELECT e.deptno + {item}, AGG(e.sum_sal) "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY e.deptno + {key}"
    )
    sql = expand(query, catalog)
    with pytest.raises(duckdb.BinderException):
        connection.execute(sql)


@pytest.mark.parametrize("key", ["+1", "+(1)", "+-1", "+(-1)"])
def test_measure_join_treats_unary_plus_as_a_grouping_expression(key, catalog, connection):
    query = f"SELECT AGG(e.sum_sal) AS total FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno GROUP BY {key}"

    assert connection.execute(expand(query, catalog)).fetchall() == [(29025,)]


@pytest.mark.parametrize("key", ["+1", "+(1)"])
def test_measure_join_rejects_ungrouped_columns_with_unary_plus(key, catalog, connection):
    query = (
        "SELECT e.deptno, AGG(e.sum_sal) AS total FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY {key}"
    )

    sql = expand(query, catalog)
    with pytest.raises(duckdb.BinderException):
        connection.execute(sql)


@pytest.mark.parametrize(
    ("item", "key"),
    [
        ("e.deptno + 1", "(e.deptno) + 1"),
        ("e.deptno + 1", "e.deptno + (1)"),
        ("((e.deptno)) + (1)", "e.deptno + 1"),
    ],
)
def test_measure_join_matches_parenthesized_operands(item, key, catalog, connection):
    query = (
        f"SELECT {item} AS k, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY {key} HAVING e.deptno + (1) > 11 ORDER BY (e.deptno) + 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(21, 10875), (31, 9400)]


def test_measure_join_preserves_group_key_precedence(catalog, connection):
    query = (
        "SELECT (e.deptno + 1) * 2 AS a, e.deptno + 1 * 2 AS b, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY (e.deptno + (1)) * 2, (e.deptno) + 1 * 2 ORDER BY 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(22, 12, 8750), (42, 22, 10875), (62, 32, 9400)]


@pytest.mark.parametrize(
    ("item", "key"),
    [("(e.deptno)", "e.deptno"), ("((e.deptno))", "e.deptno"), ("((e.deptno) + 0)", "e.deptno + 0")],
)
def test_measure_join_matches_parenthesized_select_item_by_position(item, key, catalog, connection):
    query = (
        f"SELECT {item} AS d, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY 1 ORDER BY {key}"
    )
    reference = query.replace("scott_model.", "scott.").replace("AGG(e.sum_sal)", "SUM(e.sal)")
    assert connection.execute(expand(query, catalog)).fetchall() == connection.execute(reference).fetchall()


def test_measure_join_keeps_parenthesized_operands_in_local_subquery(catalog, connection):
    query = (
        "SELECT e.deptno + 1 AS k, AGG(e.sum_sal) AS total "
        "FROM scott_model.emp e JOIN scott_model.dept d ON e.deptno = d.deptno "
        "GROUP BY e.deptno + 1 HAVING EXISTS (SELECT 1 FROM scott.dept e WHERE (e.deptno) + 1 = 41) ORDER BY 1"
    )
    assert connection.execute(expand(query, catalog)).fetchall() == [(11, 8750), (21, 10875), (31, 9400)]


@pytest.mark.parametrize(
    ("select", "position", "expected"),
    [
        ("e.deptno, AGG(e.sum_sal) AS total", 1, [(10, 8750), (20, 10875), (30, 9400)]),
        ("AGG(e.sum_sal) AS total, e.deptno", 2, [(8750, 10), (10875, 20), (9400, 30)]),
    ],
)
def test_measure_join_keeps_valid_group_by_positions(select, position, expected, catalog, connection):
    query = (
        f"SELECT {select} FROM scott_model.emp e "
        "JOIN scott_model.dept d ON e.deptno = d.deptno "
        f"GROUP BY {position} ORDER BY {position}"
    )

    assert connection.execute(expand(query, catalog)).fetchall() == expected
