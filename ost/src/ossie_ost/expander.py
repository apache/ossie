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

"""Expands a query over models and views that define measures into plain SQL.

A query that reads a relation of a model (see ``modelInline``) or a
view (see ``createView``) may use measures, which DuckDB cannot
execute. The view expander translates such a query into an
equivalent query over the underlying tables (apache/ossie#502).

This version expands a query whose SELECTs each read at most one
relation with measures, with no joins: it replaces a relation of a
model with the dataset's source (a table, or a query as a derived
table), and each ``AGG(m)`` (or its synonym ``MEASURE(m)``) with the
expression of ``m``'s metric. On one relation, no join repeats rows,
so that is the reference evaluation strategy of spec Section 9. A
subquery or CTE that does not evaluate a measure passes it through,
projecting the columns that the measure's expression needs. A view
is replaced with its query, as a subquery. A ``METRIC(e) AS m`` item
of an unaggregated SELECT over one relation defines the measure ``m``
(spec Section 5), and is passed through in the same way.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import map_date_part
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.helper import find_new_name
from sqlglot.optimizer.scope import Scope, build_scope, walk_in_scope

from ossie.models import OssieDataset, OssieDialect, OssieExpression, OssieField, OssieSemanticModel

# The dialects of nonportable_dialects entries the expander can read when an
# expression has no sql, in order of preference.
DIALECTS = (OssieDialect.ANSI_SQL,)


def _extract_sql(generator: DuckDB.Generator, expression: exp.Extract) -> str:
    """Write the ``DAYOFWEEK`` part of ``EXTRACT`` as ``ISODOW``.

    sqlglot writes DuckDB's ``DOW`` and ``DW`` parts as ``DAYOFWEEK``,
    which this dialect would read back as the ISO day number, so this
    writes them as ``DOW``.
    """
    if expression.name.upper() == "DAYOFWEEK":
        return f"EXTRACT(ISODOW FROM {generator.sql(expression, 'expression')})"
    if map_date_part(expression.this, generator.dialect).name.upper() == "DAYOFWEEK":
        return f"EXTRACT(DOW FROM {generator.sql(expression, 'expression')})"
    return generator.extract_sql(expression)


def _pivot_sql(generator: DuckDB.Generator, expression: exp.Pivot) -> str:
    """DuckDB requires unqualified pivot columns. An IN subquery has its own scope."""
    for column in _pivot_columns(expression):
        for key in ("catalog", "db", "table"):
            column.set(key, None)
    return generator.pivot_sql(expression)


def _anonymous_sql(generator: DuckDB.Generator, expression: exp.Anonymous) -> str:
    """Write the ``'dayofweek'`` part of ``DATE_PART`` as ``'isodow'``."""
    args: list[object] = expression.expressions
    if expression.name.upper() == "DATE_PART" and len(args) == 2:
        part = args[0]
        if isinstance(part, exp.Literal) and part.is_string and part.name.upper() == "DAYOFWEEK":
            return generator.func("DATE_PART", exp.Literal.string("isodow"), args[1])
    return generator.anonymous_sql(expression)


_DUCKDB_DATE_DIFF_SQL = DuckDB.Generator.TRANSFORMS[exp.DateDiff]


def _is_week_unit(unit: exp.Expression | None) -> bool:
    """Whether *unit* is ``WEEK`` or ``ISOWEEK``, the Monday week of DATE_TRUNC."""
    if not isinstance(unit, (exp.Var, exp.Literal)):
        return False
    return bool(unit.name) and unit.name.upper() in ("WEEK", "ISOWEEK")


def _is_week_trunc(node: exp.Expression | None) -> bool:
    """Whether *node* is already ``DATE_TRUNC('WEEK', ...)`` or ``TIMESTAMP_TRUNC(..., WEEK)``."""
    if not isinstance(node, (exp.DateTrunc, exp.TimestampTrunc)):
        return False
    return _is_week_unit(node.args.get("unit"))


def _datediff_sql(generator: DuckDB.Generator, expression: exp.DateDiff) -> str:
    """Count Monday week boundaries, as Date Difference in OSSIE_SQL_2026 requires.

    DuckDB's ``DATE_DIFF('WEEK', ...)`` counts whole 7-day spans. Spec weeks
    start on Monday, the same as ``DATE_TRUNC('week', ...)``. sqlglot's DuckDB
    generator already emits ``DATE_TRUNC`` around both arguments when
    ``date_part_boundary`` is set, which Snowflake and BigQuery ``WEEK`` do;
    OSSIE ``DATEDIFF(week, ...)`` does not set it. A second expansion of that
    SQL already has the truncations, so they are left as written.
    """
    if (
        _is_week_unit(expression.unit)
        and not expression.args.get("date_part_boundary")
        and not (_is_week_trunc(expression.this) and _is_week_trunc(expression.expression))
    ):
        expression = expression.copy()
        expression.set("date_part_boundary", True)
    return _DUCKDB_DATE_DIFF_SQL(generator, expression)


class _UnaryPlus(exp.Unary):
    """A unary plus that must remain distinct from a GROUP BY position."""


def _null_if_any_argument_is_null(generator: DuckDB.Generator, expression: exp.Greatest | exp.Least) -> str:
    """Write ``GREATEST`` or ``LEAST`` so that it is NULL if any argument is NULL.

    A call that is already the ``ELSE`` of such a ``CASE`` is written as
    it is, so that expanding the expander's own output (``executeLower``
    does) does not wrap it a second time.
    """
    args = [expression.this, *expression.expressions]
    tests = " OR ".join(
        f"{generator.sql(arg)} IS NULL"
        if isinstance(arg, (exp.Column, exp.Literal, exp.Null))
        else f"({generator.sql(arg)}) IS NULL"
        for arg in args
    )
    call = generator.func(expression.key.upper(), *args)
    case = expression.parent
    if (
        isinstance(case, exp.Case)
        and expression.arg_key == "default"
        and len(case.args.get("ifs") or []) == 1
        and isinstance(case.args["ifs"][0].args.get("true"), exp.Null)
        and generator.sql(case.args["ifs"][0].this) == tests
    ):
        return call
    return f"CASE WHEN {tests} THEN NULL ELSE {call} END"


class Sql(DuckDB):
    """DuckDB SQL, as the expander reads and writes it.

    sqlglot writes ``NULLS FIRST`` or ``NULLS LAST`` only if it differs
    from DuckDB's default. This dialect writes it if the query did, so
    that the expansion does not rely on the default of the database.
    It also writes ``x IS NOT NULL``, not ``NOT x IS NULL``.

    The ``DAYOFWEEK`` part of ``EXTRACT`` and ``DATE_PART`` is the ISO
    8601 day number of OSSIE_SQL_2026 (Monday is 1, Sunday is 7), so
    this dialect writes it as DuckDB's ``ISODOW``. DuckDB's own
    ``DAYOFWEEK`` numbers Sunday as 0. DuckDB's other spellings, such
    as the ``DOW`` and ``DW`` parts, ``DATEPART`` and the ``DAYOFWEEK``
    function, keep DuckDB's numbering. ``DATEDIFF(week, ...)`` counts
    Monday week boundaries, so this dialect truncates both arguments
    to ``DATE_TRUNC('WEEK', ...)`` before DuckDB's ``DATE_DIFF``.

    ``GREATEST`` and ``LEAST`` are the functions of SQL:2023 feature
    T054 in OSSIE_SQL_2026: they are NULL if any argument is NULL.
    DuckDB's skip NULL arguments, so this dialect writes each call
    inside a ``CASE`` that returns NULL if any argument is NULL.
    """

    class Parser(DuckDB.Parser):
        """Preserve unary plus on integers, explicit NULL ordering, and ``EXTRACT(DAYOFWEEK ...)``."""

        # Keep EXTRACT(DAYOFWEEK ...) as an Extract for the ISO rewrite below.
        # SQLGlot 30.36 added a DuckDB-specific parser for this date part.
        EXTRACT_FUNCTIONS = {
            part: build for part, build in getattr(DuckDB.Parser, "EXTRACT_FUNCTIONS", {}).items() if part != "DAYOFWEEK"
        }

        UNARY_PARSERS = {
            **DuckDB.Parser.UNARY_PARSERS,
            sqlglot.tokens.TokenType.PLUS: lambda self: self._parse_unary_plus(),
        }

        def _parse_unary_plus(self) -> exp.Expression | None:
            operand = self._parse_unary()
            if operand is None:
                return None
            value = operand.unnest()
            if isinstance(value, exp.Neg):
                value = value.this.unnest()
            if isinstance(value, exp.Literal) and value.is_int:
                return self.expression(_UnaryPlus(this=operand))
            return operand

        def _parse_ordered(self, parse_method=None):
            ordered = super()._parse_ordered(parse_method)
            prev = self._tokens[self._index - 2 : self._index]
            if (
                ordered is not None
                and len(prev) == 2
                and prev[0].text.upper() == "NULLS"
                and prev[1].text.upper() in ("FIRST", "LAST")
            ):
                ordered.meta["nulls"] = prev[1].text.upper()
            return ordered

    class Generator(DuckDB.Generator):
        """Writes explicit NULLS, ``ISODOW``, Monday week ``DATEDIFF``, and T054 ``GREATEST`` and ``LEAST``."""

        TRANSFORMS: dict[type[exp.Expr], Callable[..., str]] = {
            **DuckDB.Generator.TRANSFORMS,
            exp.Extract: _extract_sql,
            exp.Pivot: _pivot_sql,
            exp.Anonymous: _anonymous_sql,
            exp.DateDiff: _datediff_sql,
            _UnaryPlus: lambda generator, expression: "+" + generator.sql(expression, "this"),
            exp.Greatest: _null_if_any_argument_is_null,
            exp.Least: _null_if_any_argument_is_null,
        }

        def ordered_sql(self, expression: exp.Ordered) -> str:
            sql = super().ordered_sql(expression)
            nulls = expression.meta.get("nulls")
            if nulls and not sql.upper().endswith(" NULLS " + nulls):
                sql += " NULLS " + nulls
            return sql

        def not_sql(self, expression: exp.Not) -> str:
            operand = expression.this
            if isinstance(operand, exp.Is) and isinstance(operand.expression, exp.Null):
                return f"{self.sql(operand, 'this')} IS NOT NULL"
            return super().not_sql(expression)


@dataclass
class Catalog:
    """The models and views that a script has defined.

    ``models`` maps a model's name to the model. Each dataset of a
    model is a relation in a schema with the name of the model, such
    as ``scott_model.emp``. ``views`` maps a view's name to the text
    of its query.
    """

    models: dict[str, OssieSemanticModel] = field(default_factory=dict)
    views: dict[str, str] = field(default_factory=dict)
    current_catalog: str | None = None

    def __bool__(self) -> bool:
        """Return whether the catalog has a model or a view."""
        return bool(self.models or self.views)

    def _add_model(self, name: str, model: OssieSemanticModel) -> None:
        if model.name != name:
            raise ValueError(f"model is named {model.name!r}, not {name!r}")
        self.models[name.lower()] = model

    def add_model(self, name: str, yaml: str) -> None:
        self._add_model(name, OssieSemanticModel.from_ossie_yaml(yaml))

    def add_json_model(self, name: str, text: str) -> None:
        self._add_model(name, OssieSemanticModel.from_ossie_json(text))

    def add_view(self, name: str, sql: str) -> None:
        self.views[name.lower()] = sql

    def contains(self, table: exp.Table) -> bool:
        """Return whether a table reference is to a relation in this catalog."""
        return self.view(table) is not None or self.dataset(table) is not None

    def view(self, table: exp.Table) -> str | None:
        """Return the query of the view that a table reference is to, or None."""
        if table.db or table.catalog:
            return None
        return self.views.get(table.name.lower())

    def dataset(self, table: exp.Table) -> OssieDataset | None:
        """Return the dataset that a table reference is to, or None."""
        if not table.db or (table.catalog and table.catalog.lower() != (self.current_catalog or "").lower()):
            return None
        model = self.models.get(table.db.lower())
        if model is None:
            return None
        name = table.name.lower()
        return next((d for d in model.datasets if d.name.lower() == name), None)


def references(sql: str, catalog: Catalog) -> bool:
    """Return whether ``sql`` reads a relation in ``catalog``, and therefore needs to be expanded.

    Returns False if ``sql`` cannot be parsed; DuckDB will report the
    error when it executes ``sql``.
    """
    if not catalog:
        return False
    try:
        statements = sqlglot.parse(sql, read=Sql)
    except sqlglot.errors.ParseError:
        return False
    return any(
        catalog.contains(table) for statement in statements if statement is not None for table in statement.find_all(exp.Table)
    )


# The measures of a relation: each measure's name (in lower case) and
# its expression, over the relation's columns; or, if the measure has no
# expression that the expander can read, the error to raise if a query
# evaluates it.
Measures = dict[str, exp.Expression | ValueError]


@dataclass
class _QueryOutput:
    """Logical column names, and the measures passed through.

    The names are those of the SELECT list before expansion, except that
    expanding a SELECT replaces a plain star with the names it forwards
    (see _expand_shadowed_star). They never include the backing columns
    that measure projection introduces. A column name is None when the
    name that DuckDB gives it is not known.
    """

    columns: list[str | None]
    measures: Measures = field(default_factory=dict)
    # Lowercase names of columns added only to evaluate measures.
    hidden: set[str] = field(default_factory=set)
    renamed_by_position: bool = False
    # The SELECT that defines ``measures`` with METRIC, if one does. The
    # rows of that SELECT are the source rows of those measures.
    defines: exp.Select | None = None
    # The column of ``defines`` that identifies each of its rows, once a
    # join has needed it (see _row_id).
    row_id: str | None = None


def expand(sql: str, catalog: Catalog, *, generated: bool = False) -> str:
    """Return a query, without measures, equivalent to ``sql``.

    Raises ValueError if ``sql`` is invalid, or uses a feature that the
    expander does not support yet.

    ``generated`` marks SQL that the lowering wrote rather than a person:
    a model-scoped metric of a vendor dialect reaches it as written, so
    METRIC is not reserved in it. A view it reads is still a query that a
    person wrote, and its METRIC calls are marked as ``_replace_views``
    inlines it.
    """
    tree = _parse(sql)
    # The query, and each view it reads, are Layer 2 queries, in which an
    # unqualified METRIC call defines a measure. This runs before a
    # dataset's source is read, and before a metric expression is
    # substituted: a source query and a vendor dialect's expression are
    # read by the consumer (core-spec/spec.md, Source), which does not
    # reserve the name, so either may call a function of it, and the
    # expansion passes the call through to the database.
    if not generated:
        _mark_metric_definitions(tree)
    _replace_derived_datasets(tree, catalog)
    _replace_views(tree, catalog, [])
    # "$source.column" names a column that the expansion adds to carry a
    # source column to a metric (see _source_column). The relation's
    # columns are its fields and metrics (Relational Query Interface,
    # Section 3), so the query, and each view it reads, may not use one.
    for identifier in tree.find_all(exp.Identifier):
        if identifier.name.lower().startswith("$source."):
            raise ValueError(
                f"{identifier.sql(dialect=Sql)} is reserved for the expansion: a query reads fields, not source columns"
            )
    # Give each dataset reference its own hidden columns. A read of
    # source.loc must not keep an unrelated projection of source.loc
    # alive in _drop_unread_source_columns. Table aliases can repeat
    # in sibling queries. A copied reference keeps its number.
    datasets = [table for table in tree.find_all(exp.Table) if catalog.dataset(table) is not None]
    if len(datasets) > 1:
        for index, table in enumerate(datasets):
            table.meta["source_prefix"] = f"{index}."
    # Expand each SELECT after the SELECTs within it, so that the
    # measures of its subqueries and CTEs are known.
    # Keep the logical names separate from backing columns that measure
    # projection may introduce while expanding child queries.
    outputs = {id(query): _QueryOutput(_output_names(query)) for query in tree.find_all(exp.Query)}
    # A SELECT that is a CTE, or a derived table in FROM or JOIN, passes
    # its columns to another SELECT. Parentheses around a query, and a
    # subquery in an expression such as IN, do not.
    passed = {
        id(node.this)
        for node in tree.find_all(exp.Subquery, exp.CTE)
        if isinstance(node, exp.CTE) or isinstance(node.parent, (exp.From, exp.Join))
    }
    for query in _queries_inner_first(tree):
        ctes = _ctes_in_scope(query)
        if isinstance(query, exp.Pivot):
            # A pivot attached to the input runs first. Only it can evaluate the input measures.
            first = (query.this.args.get("pivots") or [query])[0]
            _expand_pivot(query.this, first, catalog, ctes, outputs)
        else:
            outputs[id(query)].measures = _expand_select(query, catalog, ctes, outputs, id(query) not in passed)
    for node in tree.walk():
        # A definition that no SELECT consumed, such as a table function.
        if node.meta.get(_DEFINITION):
            raise ValueError(_PLACEMENT + node.sql(dialect=Sql))
        if _measure_ref(node) is not None:
            raise ValueError(f"cannot evaluate {node.sql(dialect=Sql)}")
    _drop_unread_source_columns(tree)
    return tree.sql(dialect=Sql, pretty=True)


def _output_names(query: exp.Query) -> list[str | None]:
    """Return the name of each output column of ``query``, or None if it is not known.

    sqlglot's ``named_selects`` skips some expressions without an alias,
    such as ``(x)``, and names ``x::INT`` as ``x``, while DuckDB names
    them after their SQL text. Only a column, a star or an alias has a
    name that is known here.
    """
    return [_output_name(item) for item in query.selects]


def _output_name(item: exp.Expression) -> str | None:
    """Return the name of a SELECT item, ``*`` for a star, or None if it is not known."""
    return item.output_name if isinstance(item, (exp.Alias, exp.Column, exp.Star)) else None


def _queries_inner_first(node: exp.Expression) -> list[exp.Select | exp.Pivot]:
    """Visit each SELECT or standalone PIVOT/UNPIVOT after the queries it reads.

    Visit CTEs first, in definition order. A pivot attached to a table
    has no input of its own and is handled by the enclosing SELECT.
    """
    out: list[exp.Select | exp.Pivot] = []
    with_ = node.args.get("with_")
    if isinstance(with_, exp.With):
        for cte in with_.expressions:
            out += _queries_inner_first(cte)
    for child in node.iter_expressions():
        if child is not with_:
            out += _queries_inner_first(child)
    if isinstance(node, exp.Select) or (isinstance(node, exp.Pivot) and node.this is not None):
        out.append(node)
    return out


def _replace_table(table: exp.Table, replacement: exp.Expression) -> exp.Expression:
    """Preserve clauses on a table reference when expanding a dataset or view."""
    # Time travel is AT ("when") or FOR ... AS OF ("version"). DuckDB allows
    # AT only on a table, and only once. It rejects FOR ... AS OF, which is
    # kept so that the query fails instead of reading the current rows.
    for key in ("when", "version"):
        if not (clause := table.args.get(key)):
            continue
        if not isinstance(replacement, exp.Table):
            raise ValueError("view expander does not support time travel on a derived table: " + table.sql(dialect=Sql))
        if isinstance(replacement.this, exp.Func):
            raise ValueError("view expander does not support time travel on a table function: " + table.sql(dialect=Sql))
        if replacement.args.get("when") or replacement.args.get("version"):
            raise ValueError(f"dataset {table.name} already specifies a time travel clause")
        replacement.set(key, clause)
    for key in ("pivots", "sample"):
        replacement.set(key, table.args.get(key))
    return table.replace(replacement)


def _replace_views(tree: exp.Expression, catalog: Catalog, path: list[str]) -> None:
    """Replace each view that ``tree`` reads with its query, recursively.

    ``path`` lists the views being expanded, outermost first. Raises
    ValueError if a view reads itself, directly or through other views.
    Marks each METRIC call of a view's query as a metric definition: a
    view holds a query that a person wrote, whatever the query that reads
    the view was written by.
    """
    for table in list(tree.find_all(exp.Table)):
        view = catalog.view(table)
        if view is None or _is_cte(table):
            continue
        name = table.name.lower()
        if name in path:
            raise ValueError(f"view {name} reads itself")
        query = _parse(view)
        _mark_metric_definitions(query)
        _replace_derived_datasets(query, catalog)
        _replace_views(query, catalog, path + [name])
        alias = table.args.get("alias") or exp.TableAlias(this=table.this.copy())
        _replace_table(table, exp.Subquery(this=query, alias=alias))


def _replace_derived_datasets(tree: exp.Expression, catalog: Catalog) -> None:
    """Replace each dataset that reads a measure of its source with its defining query.

    A dataset-scoped metric may evaluate a measure of the dataset's
    ``source`` with ``AGG(source.measure)`` (core-spec/spec.md, Metric
    Scoping, rule 7). The expression of such a metric is not an aggregate
    over the columns of the source, so the expander cannot substitute it
    for ``AGG(m)``. Instead, this writes the dataset as its defining query
    (relational_semantics.md, Section 3.5): a subquery over the source
    with an item for each field and a ``METRIC(g) AS m`` item for each
    metric. The expander then expands that subquery as any query that
    defines measures, after the view that is its source.

    Other datasets are not replaced: ``_replace_dataset`` reads them
    from their source, which gives the same result.
    """
    for table in list(tree.find_all(exp.Table)):
        dataset = catalog.dataset(table)
        if dataset is None:
            continue
        metrics = {m.name: _metric(m.expression, m.name, None) for m in dataset.metrics or []}
        if not any(
            _measure_ref(part) is not None
            for metric in metrics.values()
            if not isinstance(metric, ValueError)
            for part in metric.walk()
        ):
            continue
        items: list[exp.Expression] = []
        for declared in dataset.fields or []:
            if expression_text(declared.expression).lower() != declared.name.lower():
                raise ValueError(
                    "view expander does not support a field expression in a dataset whose metric "
                    f"reads a measure of its source yet: {declared.name}"
                )
            items.append(exp.column(declared.name))
        for name, metric in metrics.items():
            # A query that does not evaluate a metric that cannot be read
            # is unaffected by it.
            if isinstance(metric, ValueError):
                continue
            definition = exp.Anonymous(this="METRIC", expressions=[metric])
            definition.meta[_DEFINITION] = True
            items.append(exp.alias_(definition, name))
        # The source keeps its own name in the defining query. The name of
        # the dataset is the alias of the subquery.
        source = _dataset_source(dataset, None)
        if isinstance(source, exp.Table):
            source.set("alias", None)
        query = exp.Select(expressions=items).from_(source)
        alias = table.args.get("alias") or exp.TableAlias(this=exp.to_identifier(dataset.name))
        _replace_table(table, exp.Subquery(this=query, alias=alias.copy()))


def _ctes_in_scope(node: exp.Expression) -> dict[str, exp.Expression]:
    """Return CTE definitions visible from ``node``, with inner scopes taking precedence."""
    scopes = []
    child = node
    while node is not None:
        if isinstance(node, exp.With):
            index = next((i for i, cte in enumerate(node.expressions) if cte is child), len(node.expressions))
            visible = node.expressions[: index + 1 if node.args.get("recursive") else index]
            scopes.append(visible)
        elif (with_ := node.args.get("with_")) is not None and with_ is not child:
            scopes.append(with_.expressions)
        child, node = node, node.parent

    visible_ctes = {}
    for scope in reversed(scopes):
        for cte in scope:
            visible_ctes[cte.alias_or_name.lower()] = cte.this
    return visible_ctes


def _is_cte(table: exp.Table) -> bool:
    """Return whether ``table`` refers to a CTE, which hides a view of the same name.

    A CTE is in scope in the query that its WITH belongs to, in the CTEs
    after it in that WITH, and, if the WITH is RECURSIVE, in itself.
    """
    return table.name.lower() in _ctes_in_scope(table)


def _parse(sql: str) -> exp.Expression:
    try:
        return sqlglot.parse_one(sql, read=Sql)
    except sqlglot.errors.ParseError as e:
        raise ValueError(str(e).splitlines()[0]) from None


def _expand_select(
    select: exp.Select,
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
    top: bool = False,
) -> Measures:
    """Expand a SELECT, and return the measures of its output.

    If the SELECT evaluates measures, it replaces each ``AGG(m)`` with
    the expression of ``m``, and its output has no measures. Otherwise,
    the measures of its input that it projects become measures of its
    output; the SELECT projects, instead of each measure, the columns
    that the measure's expression needs.
    """
    from_ = select.args.get("from_")
    joins = select.args.get("joins") or []
    relations = [from_.this] if from_ else []
    relations += [join.this for join in joins]
    definitions = _metric_definitions(select)
    if definitions:
        return _define_measures(select, relations, definitions, catalog, ctes, outputs, top)

    for i, relation in enumerate(relations):
        if not (pivots := relation.args.get("pivots")):
            continue
        relation = _expand_pivot(relation, pivots[0], catalog, ctes, outputs)
        if not joins:
            return {}
        # Only the pivot's result and alias are visible to the join.
        alias = pivots[-1].args.get("alias")
        query = exp.select("*")
        relations[i] = relation.replace(exp.Subquery(this=query, alias=alias.pop() if alias else None))
        query.set("from_", exp.From(this=relation))

    inputs = [(r, m) for r in relations if (m := _measures(r, catalog, ctes, outputs))]
    if joins:
        _expand_implicit_joins(select, relations, inputs, catalog, ctes, outputs)
    if not inputs or not _uses_measures(select, inputs, _known_columns(relations, catalog, ctes, outputs)):
        for relation in relations:
            _replace_dataset(relation, catalog)
        return {}
    if len(relations) > 1:
        if not any(True for _ in _measure_calls(select)):
            raise ValueError("view expander does not support measures through a join yet")
        _expand_join(select, relations, catalog, ctes, outputs)
        return {}
    relation, measures = inputs[0]
    alias = relation.alias_or_name.lower()
    _replace_dataset(relation, catalog)

    if calls := list(_measure_calls(select)):
        for node, ref in calls:
            _evaluate_measure(node, ref, alias, measures)
        _hide_source_columns(select, measures)
        return {}
    return _pass_measures_through(select, relation, alias, measures, {}, ctes, outputs, top)


def _pass_measures_through(
    select: exp.Select,
    relation: exp.Expression,
    alias: str,
    measures: Measures,
    defined: dict[int, exp.Expression],
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
    top: bool,
) -> Measures:
    """Project the measures of an unaggregated SELECT, and return them.

    ``measures`` are those of ``relation``, the one relation that the
    SELECT reads, and ``defined`` those that the SELECT defines with
    METRIC (see ``_define_measures``).
    """
    source, aliases = _query_output(relation, ctes, outputs)
    result = outputs[id(select)]
    if aliases:
        result.renamed_by_position = True
    elif source is not None:
        result.renamed_by_position = source.renamed_by_position
        _expand_shadowed_star(select, relation, source, result)

    output = _project_measures(select, alias, measures, defined, result)
    if top:
        _hide_source_columns(select, measures)
    if output and _passed_column_aliases(select):
        raise ValueError("use AS in the SELECT list instead of a column list when a subquery or CTE carries measures")
    if output and select.args.get("distinct"):
        raise ValueError("DISTINCT over unevaluated measure " + ", ".join(output))
    if output and (set_op := _enclosing_set_operator(select)) is not None:
        raise ValueError(f"{_set_operator_label(set_op)} over unevaluated measure " + ", ".join(output))
    return output


# Marks, in the meta of a METRIC call, that the call defines a measure.
_DEFINITION = "metric_definition"

_PLACEMENT = "METRIC must be a complete select item of an unaggregated SELECT: "


def _mark_metric_definitions(tree: exp.Expression) -> None:
    """Mark each unqualified METRIC call in a Layer 2 query as a metric definition."""
    for node in tree.walk():
        if is_metric_construct(node):
            node.meta[_DEFINITION] = True


def _in_definition(node: exp.Expression, select: exp.Select) -> bool:
    """Return whether ``node`` is in the operand of a metric definition of ``select``."""
    parent = node.parent
    while parent is not None and parent is not select:
        if parent.meta.get(_DEFINITION):
            return True
        parent = parent.parent
    return False


def _metric_definitions(select: exp.Select) -> dict[int, exp.Expression]:
    """Return the metric definitions of a SELECT: each ``METRIC(e) AS m`` item, and its call.

    The result maps the ``id`` of each such select item to its METRIC
    call. Raises ValueError for a definition that is not where
    relational_semantics.md, Section 5.1 allows it: it must be a
    complete select item of an unaggregated SELECT, with one operand
    that is an aggregate expression and does not contain METRIC.
    """
    definitions: dict[int, exp.Expression] = {}
    for node in select.walk():
        if not node.meta.get(_DEFINITION) or node.find_ancestor(exp.Select, exp.Pivot) is not select:
            continue
        text = node.sql(dialect=Sql)
        item = node.parent if isinstance(node.parent, exp.Alias) else node
        if not any(item is other for other in select.expressions):
            raise ValueError(_PLACEMENT + text)
        if item is node:
            raise ValueError("view expander does not support a METRIC select item without an alias yet: " + text)
        if len(node.expressions) != 1:
            raise ValueError("METRIC takes one aggregate expression: " + text)
        operand = node.expressions[0]
        if not any(isinstance(part, exp.AggFunc) or _measure_ref(part) is not None for part in operand.walk()):
            raise ValueError("the operand of METRIC must be an aggregate expression: " + text)
        definitions[id(item)] = node
    if not definitions:
        return definitions
    # METRIC keeps the aggregates in its operand unevaluated, so they do
    # not make the SELECT aggregated. Any other aggregate does.
    aggregated = select.args.get("group") is not None or select.args.get("having") is not None
    for node in select.walk():
        if aggregated:
            break
        aggregated = (
            (isinstance(node, exp.AggFunc) or _measure_ref(node) is not None)
            and node.find_ancestor(exp.Select, exp.Pivot) is select
            and not isinstance(node.parent, exp.Window)
            and not _in_definition(node, select)
        )
    if aggregated:
        raise ValueError(_PLACEMENT + next(iter(definitions.values())).sql(dialect=Sql))
    return definitions


def _define_measures(
    select: exp.Select,
    relations: list[exp.Expression],
    definitions: dict[int, exp.Expression],
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
    top: bool,
) -> Measures:
    """Expand an unaggregated SELECT that defines measures with METRIC.

    Each ``METRIC(e) AS m`` item defines the measure ``m``, whose
    expression is ``e`` over the columns of the relation that the SELECT
    reads (relational_semantics.md, Section 5.1). An ``AGG(n)`` in ``e``
    reads the measure ``n`` of that relation, which makes ``m`` a derived
    measure (Section 5.2): the expression of ``n`` takes its place, so
    ``n`` is evaluated when ``m`` is. The SELECT then passes ``m``
    through, as it passes through a measure of its relation.
    """
    if len(relations) != 1:
        raise ValueError("view expander does not support METRIC over a join, or without a FROM clause, yet")
    relation = relations[0]
    if relation.args.get("pivots"):
        raise ValueError("view expander does not support METRIC over PIVOT or UNPIVOT yet")
    measures = _measures(relation, catalog, ctes, outputs)
    alias = relation.alias_or_name.lower()
    _replace_dataset(relation, catalog)
    defined: dict[int, exp.Expression] = {}
    for item, node in definitions.items():
        # A copy that has only the operand, so that an AGG(n) that is the
        # whole operand has a parent to be replaced in.
        holder = exp.Paren(this=node.expressions[0].copy())
        for call in [part for part in holder.walk() if _measure_ref(part) is not None]:
            ref = _measure_ref(call)
            expression = None
            if isinstance(ref, exp.Column) and ref.table.lower() in ("", alias):
                expression = measures.get(ref.name.lower())
            if expression is None:
                raise ValueError(f"unknown measure {ref.sql(dialect=Sql)}")
            if isinstance(expression, ValueError):
                raise expression
            call.replace(_substitute(call, expression))
        # The measure is read through the output of this SELECT, where the
        # alias of the relation is not in scope.
        for column in holder.find_all(exp.Column):
            if column.table.lower() == alias:
                column.set("table", None)
        defined[item] = holder.this
    output = _pass_measures_through(select, relation, alias, measures, defined, ctes, outputs, top)
    # A measure of the relation that this SELECT passes through, or
    # derives a measure from, keeps its own source rows, which this SELECT
    # cannot identify.
    if not measures:
        outputs[id(select)].defines = select
    return output


def _row_id(
    relation: exp.Expression,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> str | None:
    """Return the column that identifies each source row of the measures of a subquery or CTE.

    The measures must be defined by the SELECT of ``relation`` itself,
    with METRIC over a relation without measures, so that their source
    rows are the rows of that SELECT (relational_semantics.md, Sections
    3.2 and 5.1). The SELECT declares no key, so this adds a column that
    numbers its rows, the synthesized id of Section 3.2. Returns None if
    another SELECT defines the measures.
    """
    output, _ = _query_output(relation, ctes, outputs)
    if output is None or output.defines is None:
        return None
    if output.row_id is None:
        select = output.defines
        # DuckDB reads a name without regard to case, and reads a name that
        # two columns have as the first of them. A star forwards columns
        # whose names are not known here, so the name starts with a
        # character that only a quoted name can start with.
        taken = {name.lower() for name in [item.alias_or_name for item in select.expressions] + output.columns if name}
        output.row_id = find_new_name(taken, "$row_id")
        select.append("expressions", exp.alias_(exp.Window(this=exp.RowNumber()), output.row_id))
    return output.row_id


def _passed_column_aliases(select: exp.Select) -> list[str]:
    """Return a column-list alias on the CTE or derived table of ``select``.

    ``AS t(a, b)`` and ``WITH t(a, b) AS (...)`` name outputs by position.
    Measure projection drops measures and appends their inputs, so that
    list would rename the wrong columns. ``_expand_pivot`` rejects the
    same form.
    """
    parent = select.parent
    if isinstance(parent, (exp.Subquery, exp.CTE)):
        return parent.alias_column_names
    return []


def _enclosing_set_operator(select: exp.Select) -> exp.Union | exp.Intersect | exp.Except | None:
    """Return the set operator of which ``select`` is a branch, if any.

    Parentheses around a branch are a Subquery wrapper in sqlglot; walk
    through those only, so a SELECT inside a derived table used by an
    outer query is not treated as a set-operator branch.
    """
    node = select.parent
    while isinstance(node, exp.Subquery):
        node = node.parent
    if isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
        return node
    return None


def _set_operator_label(node: exp.Union | exp.Intersect | exp.Except) -> str:
    """Return the SQL spelling of a set operator for error messages."""
    name = {exp.Union: "UNION", exp.Intersect: "INTERSECT", exp.Except: "EXCEPT"}[type(node)]
    return name if node.args.get("distinct") else f"{name} ALL"


def _uses_measures(
    select: exp.Select,
    inputs: list[tuple[exp.Expression, Measures]],
    known: set[str] | None,
) -> bool:
    """Return whether this SELECT evaluates or reads an input measure.

    A relation can declare measures that the query does not use. Such a
    query only needs its sources expanded, whether it reads one or several
    relations. Keep this classification separate from measure evaluation.

    ``known`` holds the column names of the SELECT's relations, or is None
    if some are unknown. A bare name that is none of them, but is the alias
    of an input, reads that input's whole row, measures included. So does
    ``*`` or ``COLUMNS(...)``.
    """
    if (
        any(True for _ in _measure_calls(select))
        or any(isinstance(item, exp.Star) for item in select.expressions)
        or any(node.find_ancestor(exp.Select, exp.Pivot) is select for node in select.find_all(exp.Columns))
    ):
        return True
    rows = {relation.alias_or_name.lower() for relation, _ in inputs}
    # Keep local subquery columns separate, but include correlated references
    # back to this SELECT. Output aliases are not input measure references.
    scope = build_scope(select)
    assert scope is not None
    columns = list(scope.find_all(exp.Column))
    scopes = {id(child.expression): child for child in scope.traverse()}
    for column in scope.columns:
        if column.find_ancestor(exp.Select) is select:
            continue
        child = scopes.get(id(column.find_ancestor(exp.Select)))
        while child is not None and child is not scope:
            if _binds_column(child, column):
                break
            child = child.parent
        else:
            columns.append(column)
    aliases = {item.alias.lower() for item in select.expressions if item.alias}
    for column in columns:
        if not column.table and column.name.lower() in aliases:
            clause = column.find_ancestor(exp.Order, exp.Having, exp.Qualify)
            if clause is not None and clause.parent is select:
                continue
        name = column.name.lower()
        if not column.table and name in rows and (known is None or name not in known):
            return True
        for relation, measures in inputs:
            if column.table and column.table.lower() != relation.alias_or_name.lower():
                continue
            if isinstance(column.this, exp.Star) or column.name.lower() in measures:
                return True
    return False


def _binds_column(scope: Scope, column: exp.Column) -> bool:
    """Return whether a child scope binds a potentially correlated column locally.

    Without schema qualification, sqlglot also lists unqualified local
    columns as external. A known source output, including a column-list
    alias, shadows the outer column with the same name.

    It reads ``references`` rather than ``selected_sources``, which raises
    when several derived tables have no alias.
    """
    for name, relation in scope.references:
        if column.table:
            # Only the result of the last PIVOT or UNPIVOT is visible.
            if pivots := relation.args.get("pivots"):
                name = pivots[-1].alias
            if column.table.lower() == name.lower():
                return True
        if isinstance(source := scope.sources.get(name), Scope):
            query = source.expression
            names = _output_names(query) if isinstance(query, exp.Query) else query.named_selects
            names = source.outer_columns + names[len(source.outer_columns) :]
            if column.table:
                # A struct named emp can bind emp.deptno, but COUNT(*) AS emp cannot.
                names = [
                    name
                    for name, item in zip(names, query.selects, strict=False)
                    if isinstance(item.unalias().unnest(), exp.Struct)
                ]
            if (column.table or column.name).lower() in {name.lower() for name in names if name is not None}:
                return True
    return False


def _expand_implicit_joins(
    select: exp.Select,
    relations: list[exp.Expression],
    inputs: list[tuple[exp.Expression, Measures]],
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> None:
    """Resolve implicit JOIN keys before replacing model relations with sources.

    USING and NATURAL keys are not Column nodes. They cannot be measures,
    even when the SELECT evaluates other measures. A resolved NATURAL JOIN
    becomes USING (or ON TRUE), so undeclared physical source columns do
    not become additional join keys after expansion. For the same reason,
    a USING key must be a known column of both sides.
    """
    measures = {id(relation): set(names) for relation, names in inputs}
    left_measures = measures.get(id(relations[0]), set())
    left_columns = _relation_columns(relations[0], catalog, ctes, outputs)
    for join in select.args.get("joins") or []:
        right_measures = measures.get(id(join.this), set())
        right_columns = _relation_columns(join.this, catalog, ctes, outputs)
        keys = {key.name.lower() for key in join.args.get("using") or []}
        natural = join.method == "NATURAL"
        resolved_natural = natural and left_columns is not None and right_columns is not None
        if resolved_natural:
            keys = left_columns & right_columns
        elif natural and (left_measures or right_measures):
            raise ValueError("view expander cannot resolve NATURAL JOIN keys with measures without known source columns")
        if keys & (left_measures | right_measures):
            raise ValueError("view expander does not support measures as join keys")
        for side, columns in (("left", left_columns), ("right", right_columns)):
            if columns is not None and (missing := sorted(keys - columns)):
                raise ValueError(f"USING column {missing[0]} is not a column of the {side} side of the JOIN")
        if resolved_natural:
            join.set("method", None)
            if keys:
                join.set("using", [exp.to_identifier(key) for key in sorted(keys)])
            else:
                join.set("on", exp.true())
        if join.kind not in ("SEMI", "ANTI"):
            left_measures = left_measures | right_measures
            left_columns = None if left_columns is None or right_columns is None else left_columns | right_columns


def _query_output(
    relation: exp.Expression,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> tuple[_QueryOutput | None, list[str]]:
    """Return a subquery or CTE's original output and any column-list aliases."""
    aliases = relation.alias_column_names
    query = relation.this if isinstance(relation, exp.Subquery) else None
    if isinstance(relation, exp.Table) and not relation.db:
        query = ctes.get(relation.name.lower())
        if query is not None and isinstance(query.parent, exp.CTE):
            aliases = aliases or query.parent.alias_column_names
    return outputs.get(id(query)), aliases


def _relation_columns(
    relation: exp.Expression,
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> set[str] | None:
    """Return known model/query output names, or None if the schema is unknown."""
    names: list[str | None]
    if isinstance(relation, exp.Table) and (dataset := catalog.dataset(relation)) is not None:
        aliases = relation.alias_column_names
        if dataset.fields is None:
            return None
        names = [field.name for field in dataset.fields] + [metric.name for metric in dataset.metrics or []]
    else:
        output, aliases = _query_output(relation, ctes, outputs)
        if output is None or "*" in output.columns:
            return None
        names = output.columns
    names = aliases + names[len(aliases) :]
    if None in names:
        return None
    return {name.lower() for name in names if name is not None}


def _known_columns(
    relations: list[exp.Expression],
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> set[str] | None:
    """Return the column names of all ``relations``, or None if some are unknown."""
    known: set[str] = set()
    for relation in relations:
        columns = _relation_columns(relation, catalog, ctes, outputs)
        if columns is None:
            return None
        known |= columns
    return known


def _measure_calls(select: exp.Select) -> Iterator[tuple[exp.Expression, exp.Expression]]:
    """Yield each ``AGG(m)`` in a SELECT, but not in its subqueries, and its argument ``m``."""
    for node in select.walk():
        ref = _measure_ref(node)
        if ref is not None and node.find_ancestor(exp.Select, exp.Pivot) is select:
            yield node, ref


def _evaluate_measure(node: exp.Expression, ref: exp.Expression, alias: str, measures: Measures) -> exp.Expression:
    """Replace AGG(m) with its expression on a single relation."""
    expression = None
    if isinstance(ref, exp.Column) and ref.table.lower() in ("", alias):
        expression = measures.get(ref.name.lower())
    if expression is None:
        raise ValueError(f"unknown measure {ref.sql(dialect=Sql)}")
    if isinstance(expression, ValueError):
        raise expression
    return node.replace(_substitute(node, expression))


def _pivot_columns(pivot: exp.Pivot) -> Iterator[exp.Column]:
    """Yield input column references, excluding the source query and INTO output names."""
    for part in pivot.iter_expressions():
        if part.arg_key not in ("this", "with_", "into"):
            # An IN subquery reads its own columns.
            for node in walk_in_scope(part):
                if isinstance(node, exp.Column):
                    yield node


def _expand_pivot(
    relation: exp.Expression,
    first: exp.Pivot,
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> exp.Expression:
    """Expand measures in the first PIVOT, before it transforms the input rows."""
    measures = _measures(relation, catalog, ctes, outputs)
    if not measures:
        return _replace_dataset(relation, catalog)

    output, aliases = _query_output(relation, ctes, outputs)
    if aliases or (output and output.renamed_by_position):
        # A column list can rename a measure's inputs or a query's hidden columns.
        if output is not None or any(_measure_ref(node) is not None for node in walk_in_scope(first)):
            raise ValueError("use AS in the SELECT list instead of a column list when pivoting a query with measures")

    unpivot = first.args.get("unpivot")
    hidden = output.hidden if output else set()
    # Check before substitution so AGG(sum_sal) can use sal while AVG(sal) cannot.
    if hidden or unpivot:
        field_aliases = {name.lower() for name in aliases}
        for column in _pivot_columns(first):
            name = column.name.lower()
            if unpivot and name in measures and name not in field_aliases:
                raise ValueError(f"UNPIVOT over unevaluated measure {column.sql(dialect=Sql)}")
            if name in hidden and _measure_ref(column.parent) is not column:
                raise ValueError(f"unknown column {column.sql(dialect=Sql)}")

    unused = hidden.copy()
    alias = relation.alias_or_name.lower()
    # In the standalone form, expressions holds the ON keys, not the aggregates.
    if first.this is not None:
        aggregates = first.args.get("using") or []
    else:
        aggregates = [] if unpivot else first.expressions
    for aggregate in aggregates:
        for node in walk_in_scope(aggregate):
            if (ref := _measure_ref(node)) is not None:
                expression = _evaluate_measure(node, ref, alias, measures)
                unused.difference_update(c.name.lower() for c in expression.find_all(exp.Column))

    # PIVOT groups by every unused column. UNPIVOT passes them through.
    # Neither should see inputs added for measures it doesn't evaluate.
    if not unused:
        return _replace_dataset(relation, catalog)

    excluded = [exp.column(name, quoted=True) for name in sorted(unused)]
    query = exp.select(exp.Star(except_=excluded))
    pivots = relation.args.get("pivots")
    relation.set("pivots", None)
    result = relation.replace(exp.Subquery(this=query, pivots=pivots))
    query.set("from_", exp.From(this=relation))
    return result


def _grouping_keys(group: exp.Group | exp.Tuple) -> Iterator[exp.Expression]:
    """Yield the keys in a grouping list. An empty list contributes no keys."""
    for key in group.expressions:
        value = key.unnest()
        if isinstance(value, exp.Tuple):
            yield from _grouping_keys(value)
        else:
            yield key


def _is_measure_aggregate(node: exp.AggFunc, keys: list[exp.Expression], key_names: set[str]) -> bool:
    """Check whether an aggregate uses measures at the join's grouping level."""
    function = node
    wrappers = (exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)
    while isinstance(function.parent, wrappers) and function.arg_key == "this":
        function = function.parent
    if not isinstance(function.parent, exp.Window) or function.arg_key != "this":
        return any(_measure_ref(operand) is not None for operand in node.iter_expressions())

    # The argument itself must use a measure, even if the FILTER uses one too.
    if not any(_measure_ref(operand) is not None for operand in walk_in_scope(node)):
        return False

    # A measure or a complete grouping expression already has a value per group.
    def grouped_value(operand: exp.Expression) -> bool:
        return _measure_ref(operand) is not None or operand in keys

    for operand in walk_in_scope(function, prune=grouped_value):
        if isinstance(operand, exp.Column) and operand not in keys:
            if operand.table or operand.name.lower() not in key_names:
                return False
    return True


def _primary_key_field(dataset: OssieDataset, key: str) -> str:
    """Resolve a model key before using it as a SQL column for join deduplication."""
    if not dataset.fields:
        return key  # A dataset without declared fields exposes its source columns.
    folded = key.casefold()
    matches = [field.name for field in dataset.fields if field.name.casefold() == folded]
    if len(matches) != 1:
        reason = "ambiguous" if matches else "unknown"
        raise ValueError(f"{reason} primary key {dataset.name}.{key}")
    return matches[0]


def _expand_join(
    select: exp.Select,
    relations: list[exp.Expression],
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> None:
    """Expand an aggregate SELECT that joins relations and evaluates measures.

    Uses the reference evaluation strategy of spec Section 9.

    A CTE ``joined`` is the FROM, JOIN and WHERE clauses of the query.
    It projects the grouping keys, and for each relation whose measures
    the query evaluates, the row-identity key (the dataset's primary
    key, or the row id of a SELECT that defines the measures with
    METRIC) and the columns that the measures need. A CTE ``spine`` has
    one row per group. Each ``AGG(m)`` becomes a correlated subquery
    that reduces the joined rows of its group to one row per key of
    ``m``'s relation, removing those where the key is NULL (rows that
    an outer join added), then applies ``m``'s aggregate.
    """
    # The relations, by alias, and the datasets of those that are
    # relations of a model.
    datasets: dict[str, OssieDataset | None] = {}
    by_alias: dict[str, exp.Expression] = {}
    measures: dict[str, Measures] = {}
    for relation in relations:
        alias = relation.alias_or_name.lower()
        if alias in datasets:
            raise ValueError(f"duplicate relation {alias}")
        datasets[alias] = catalog.dataset(relation) if isinstance(relation, exp.Table) else None
        by_alias[alias] = relation
        measures[alias] = _measures(relation, catalog, ctes, outputs)

    # Resolve each AGG(m) to its relation and expression.
    calls = []
    for node, ref in list(_measure_calls(select)):
        if not isinstance(ref, exp.Column):
            raise ValueError(f"unknown measure {ref.sql(dialect=Sql)}")
        name = ref.name.lower()
        if ref.table:
            aliases = [ref.table.lower()] if name in measures.get(ref.table.lower(), {}) else []
        else:
            aliases = [a for a, m in measures.items() if name in m]
        if not aliases:
            raise ValueError(f"unknown measure {ref.sql(dialect=Sql)}")
        if len(aliases) > 1:
            raise ValueError(f"ambiguous measure {ref.sql(dialect=Sql)}")
        alias = aliases[0]
        expression = measures[alias][name]
        if isinstance(expression, ValueError):
            raise expression
        dataset = datasets[alias]
        if dataset is None:
            # A subquery, a CTE or a view that defines the measure with
            # METRIC: its rows are the measure's source rows.
            row_id = _row_id(by_alias[alias], ctes, outputs)
            if row_id is None:
                raise ValueError("view expander does not support a join of a subquery with measures yet")
            key = [row_id]
        elif not dataset.primary_key:
            raise ValueError(f"dataset {dataset.name} has no primary key")
        else:
            key = [_primary_key_field(dataset, k) for k in dataset.primary_key]
        calls.append((node, alias, key, expression))

    # The grouping keys, and their names in "joined".
    group = select.args.get("group")
    keys: list[exp.Expression] = []
    if group is not None:
        if group.args.get("all") or any(isinstance(e, (exp.Rollup, exp.Cube, exp.GroupingSets)) for e in group.expressions):
            raise ValueError("view expander does not support GROUP BY ALL, ROLLUP, CUBE or GROUPING SETS in a join yet")
        items = {i.alias_or_name.lower(): i.unalias() for i in select.expressions}
        for key in _grouping_keys(group):
            position: int | None = None
            if isinstance(key, exp.Literal) and key.is_int:
                position = int(key.name)
            elif isinstance(key, exp.Neg) and isinstance(key.this, exp.Literal) and key.this.is_int:
                position = -int(key.this.name)
            if position is not None:
                if not 1 <= position <= len(select.expressions):
                    raise ValueError(f"GROUP BY position {position} is outside the SELECT list")
                key = select.expressions[position - 1].unalias()
            elif isinstance(key, exp.Column) and not key.table:
                key = items.get(key.name.lower(), key)
            keys.append(key)
    names: list[str] = []
    taken: set[str] = set()
    key_names: set[str] = set()
    for i, key in enumerate(keys):
        # A subquery can refer to a grouped column by its unqualified
        # input name even when the SELECT gives it an alias.
        if isinstance(key, exp.Column):
            item = key
        else:
            item = next((x for x in select.expressions if x.unalias() == key), None)
        name = item.alias_or_name if item is not None else ""
        if not name or name.lower() in taken:
            name = find_new_name(taken, f"g{i + 1}")
        else:
            key_names.add(name.lower())
        names.append(name)
        taken.add(name.lower())

    for node in select.find_all(exp.AggFunc):
        if isinstance(node, exp.Agg) or node.find_ancestor(exp.Select, exp.Pivot) is not select:
            continue
        if not _is_measure_aggregate(node, keys, key_names):
            raise ValueError("view expander does not support plain aggregates in a join yet: " + node.sql(dialect=Sql))

    # Generated CTEs are visible to scalar subqueries too. Reserve
    # unqualified physical-table references in addition to user CTE names.
    relation_names = set(ctes)
    relation_names.update(table.name.lower() for table in select.find_all(exp.Table) if not table.db)
    joined_name = find_new_name(relation_names, "joined")

    # A subquery may have its own g. Keep the original g visible for
    # whole-row references if it names one of the joined relations.
    reserved_names = {ident.name.lower() for ident in select.find_all(exp.Identifier)}
    correlation_alias = find_new_name(reserved_names, "g")
    spine_alias = "g" if "g" in datasets else correlation_alias

    # Project, in "joined", the key and the columns of each relation
    # whose measures the query evaluates.
    joined_items = [exp.alias_(k.copy(), n) for k, n in zip(keys, names, strict=True)]
    # The name in "joined" of each column, by relation alias and column.
    # A name that a grouping key or another column has taken gets a suffix.
    projected: dict[tuple[str, str], str] = {}

    def project(alias: str, column: str, name: str | None = None) -> str:
        key = (alias, column.lower())
        if key not in projected:
            base = name = name or f"{alias}_{column}"
            i = 1
            while name.lower() in taken:
                i += 1
                name = f"{base}{i}"
            taken.add(name.lower())
            projected[key] = name
            joined_items.append(exp.alias_(exp.column(column, alias), name))
        return projected[key]

    subqueries = []
    for node, alias, key, expression in calls:
        if len(key) == 1:
            k = [project(alias, key[0], f"{alias}_k")]
        else:
            k = [project(alias, c) for c in key]
        expression = expression.copy()
        columns = {}
        for column in expression.find_all(exp.Column):
            columns.setdefault(column.name.lower(), column.name)
        inner_items = [exp.alias_(exp.func("ANY_VALUE", exp.column(project(alias, c), "j")), c) for c in columns.values()] or [
            exp.column(n, "j") for n in k
        ]
        condition = exp.column(k[0], "j").is_(exp.null()).not_()
        for name in names:
            condition = exp.and_(
                condition,
                exp.NullSafeEQ(this=exp.column(name, "j"), expression=exp.column(name, spine_alias)),
            )
        inner = (
            exp.select(*inner_items)
            .from_(exp.alias_(exp.to_table(joined_name), "j", table=True))
            .where(condition)
            .group_by(*[exp.column(n, "j") for n in k])
        )
        for column in list(expression.find_all(exp.Column)):
            column.replace(exp.column(column.name, "x"))
        subqueries.append((node, exp.select(expression).from_(inner.subquery("x")).subquery()))

    # Replace each grouping key, outside AGG(), with the key's column in
    # "spine", and each AGG(m) with its subquery.
    scope = build_scope(select)
    assert scope is not None
    scopes = {id(child.expression): child for child in scope.traverse()}
    outer_keys: dict[int, str] = {}
    spine_refs: dict[int, str] = {}

    def may_bind_locally(column: exp.Column, *, at: exp.Expression | None = None) -> bool:
        child = scopes.get(id((at or column).parent_select))
        while child is not None and child is not scope:
            # A physical table or SELECT * may expose columns unknown to the expander.
            if (not column.table and child.references) or _binds_column(child, column):
                return True
            # A local column d may be a struct. Keep the outer d in scope so
            # DuckDB can resolve d.deptno without us inferring the column type.
            if column.table and _binds_column(child, exp.column(column.table)):
                if at is None and column in keys:
                    outer_keys[id(column)] = names[keys.index(column)]
                return True
            child = child.parent
        return False

    def comparison_key(expression: exp.Expression) -> exp.Expression:
        # Remove parentheses only on a copy. The tree keeps operator precedence,
        # but the SQL generator still needs the original parentheses.
        if expression.find(exp.Paren) is None:
            return expression
        return exp.replace_tree(expression.copy(), lambda part: part.unnest())

    comparison_keys = {id(key): comparison_key(key) for key in keys}

    # With both inputs grouped, a USING column refers to the preserved
    # side even if the other key got the column name in "spine".
    using_keys: dict[str, str] = {}
    join = select.args["joins"][0]
    if len(relations) == 2 and join.side in ("LEFT", "RIGHT"):
        left, right = (relation.alias_or_name.lower() for relation in relations)
        preserved = left if join.side == "LEFT" else right
        for field in join.args.get("using") or []:
            field_name = field.name.lower()
            by_table = {
                column.table.lower(): name
                for key, name in zip(keys, names, strict=True)
                if isinstance(column := key.unnest(), exp.Column) and column.name.lower() == field_name
            }
            if left in by_table and right in by_table:
                using_keys[field_name] = by_table[preserved]

    def is_using_column(node: exp.Expression) -> bool:
        return isinstance(node, exp.Column) and not node.table and node.name.lower() in using_keys

    def replace_keys(node: exp.Expression, clause: str) -> exp.Expression:
        if _measure_ref(node) is not None:
            return node
        # ORDER BY can refer to a SELECT alias.
        if clause != "order" and is_using_column(node):
            name = using_keys[node.name.lower()]
            if node.parent_select is not select:
                # A subquery can define a local alias even without a FROM clause.
                outer_keys[id(node)] = name
                return node
            return exp.column(name, spine_alias)
        for key, name in zip(keys, names, strict=True):
            if node == key and not any(may_bind_locally(column) for column in node.find_all(exp.Column)):
                ref = exp.column(name, spine_alias)
                if spine_alias != correlation_alias and may_bind_locally(ref, at=node):
                    ref = exp.column(name, correlation_alias)
                    outer_keys[id(ref)] = name
                else:
                    spine_refs[id(ref)] = name
                return ref
            normalized = comparison_keys[id(key)]
            if type(node) is type(normalized) and node.find_ancestor(exp.Select) is select and comparison_key(node) == normalized:
                return exp.column(name, spine_alias)
        return node

    for arg in ("expressions", "distinct", "having", "windows", "qualify", "order"):
        value = select.args.get(arg)
        for child in value if isinstance(value, list) else [value]:
            if child is None:
                continue
            column = child.unnest()
            original = column if is_using_column(column) else child
            new = child.transform(replace_keys, arg, copy=False)
            # A SELECT item that is a grouping key keeps its output name,
            # such as customer_id rather than g2.
            if arg == "expressions" and isinstance(original, exp.Column) and new.unnest().alias_or_name != original.alias_or_name:
                new = exp.alias_(new, original.this.copy())
            if new is not child:
                child.replace(new)

    # Bind each outer key under the name used in the subquery.
    for child in scope.subquery_scopes:
        query = child.expression
        rows: dict[str, dict[str, str]] = {}
        for column in query.find_all(exp.Column):
            if name := outer_keys.get(id(column)):
                rows.setdefault(column.table.lower(), {})[column.name] = name
        if spine_alias in rows:
            # The row named g would hide the spine from the other grouping keys.
            for column in query.find_all(exp.Column):
                if name := spine_refs.get(id(column)):
                    column.set("table", exp.to_identifier(correlation_alias))
                    rows.setdefault(correlation_alias, {})[name] = name
        # Wrap the spine alias first so the other rows still read the original spine.
        for alias in sorted(rows, key=lambda alias: alias != spine_alias):
            items = [exp.alias_(exp.column(name, spine_alias), field) for field, name in rows[alias].items()]
            row = exp.select(*items).subquery(alias)
            array = query.parent
            while isinstance(array, exp.Subquery):
                array = array.parent
            if isinstance(array, exp.Array) and len(array.expressions) == 1:
                # Keep ORDER BY on the query that builds the array.
                wrapper = exp.select(array.copy()).from_(row)
                array.replace(wrapper.subquery(copy=False))
            else:
                q = find_new_name({alias}, "q")
                nested = query.subquery(q)
                if query.args.get("with_"):
                    # DuckDB can lose a correlated key when WITH sits directly under the join.
                    nested = exp.select("*").from_(nested).subquery(q)
                wrapper = exp.select(f"{q}.*").from_(row).join(nested, join_type="CROSS")
                query.replace(wrapper)
            query = wrapper

    for node, subquery in subqueries:
        node.replace(subquery)

    # "joined" has the FROM, JOIN and WHERE clauses of the query.
    for relation in relations:
        _replace_dataset(relation, catalog)
    joined = exp.Select(expressions=joined_items)
    for arg in ("from_", "joins", "where"):
        joined.set(arg, select.args.get(arg))
        select.set(arg, None)
    # Keep the original WITH clause, including RECURSIVE, when adding the join CTEs.
    with_ = select.args.get("with_") or exp.With()
    with_.append("expressions", exp.CTE(this=joined, alias=exp.TableAlias(this=exp.to_identifier(joined_name))))
    if keys:
        spine_name = find_new_name(relation_names, "spine")
        spine = exp.select(*[exp.column(n) for n in names]).distinct().from_(joined_name)
        with_.append("expressions", exp.CTE(this=spine, alias=exp.TableAlias(this=exp.to_identifier(spine_name))))
        select.set("from_", exp.From(this=exp.alias_(exp.to_table(spine_name), spine_alias, table=True)))
    select.set("with_", with_)
    select.set("group", None)
    having = select.args.get("having")
    select.set("having", None)
    if having is not None:
        # WHERE resolves the table name before the SELECT alias.
        output = next((item.unalias() for item in select.expressions if item.alias.lower() == spine_alias), None)
        if output is not None and spine_alias not in key_names:
            for column in walk_in_scope(having):
                if isinstance(column, exp.Column) and not column.table and column.name.lower() == spine_alias:
                    column.replace(exp.Paren(this=output.copy()))
        select.set("where", exp.Where(this=having.this))
    # A branch of UNION, INTERSECT or EXCEPT cannot start with WITH, and
    # a WITH before the first branch would be in scope in the others.
    # Parentheses keep the join CTEs in this branch.
    if isinstance(select.parent, exp.SetOperation):
        branch = exp.Subquery()
        select.replace(branch)
        branch.set("this", select)


def _measures(
    relation: exp.Expression,
    catalog: Catalog,
    ctes: dict[str, exp.Expression],
    outputs: dict[int, _QueryOutput],
) -> Measures:
    """Return the measures of a relation in a FROM clause."""
    if isinstance(relation, exp.Subquery):
        return output.measures if (output := outputs.get(id(relation.this))) is not None else {}
    if not isinstance(relation, exp.Table):
        return {}
    dataset = catalog.dataset(relation)
    if dataset is not None:
        return {m.name.lower(): _metric(m.expression, m.name, relation) for m in dataset.metrics or []}
    if not relation.db and (cte := ctes.get(relation.name.lower())) is not None:
        return output.measures if (output := outputs.get(id(cte))) is not None else {}
    return {}


def _replace_dataset(relation: exp.Expression, catalog: Catalog) -> exp.Expression:
    """If ``relation`` is a relation of a model, replaces it with the dataset's source.

    A query source becomes a derived table, as the Dataset schema allows (core-spec/spec.md).
    """
    if not isinstance(relation, exp.Table):
        return relation
    dataset = catalog.dataset(relation)
    if dataset is None:
        return relation
    alias = relation.args.get("alias")
    if _computes_fields(dataset):
        replacement = _dataset_fields(dataset, relation)
    else:
        replacement = _dataset_source(dataset, alias)
    return _replace_table(relation, replacement)


def _computes_fields(dataset: OssieDataset) -> bool:
    """Return whether a field of ``dataset`` is not its source column, or a metric reads ``source.column``."""
    return any(not _is_source_column(f) for f in dataset.fields or []) or bool(_source_columns(dataset))


def _is_source_column(field: OssieField) -> bool:
    """Return whether ``field`` is the source column of the same name, so a query can read it by its name.

    DuckDB ignores case only for ASCII letters when it matches a name to a
    column, so ``KÄUFER`` and ``käufer`` are different columns. ``str.lower``
    folds ``Ä`` too: a field ``käufer`` with expression ``KÄUFER`` would
    count as its source column, and a query would read the column ``käufer``.
    """
    return expression_text(field.expression).encode().lower() == field.name.encode().lower()


def _dataset_fields(dataset: OssieDataset, relation: exp.Table) -> exp.Subquery:
    """Return a derived table over the source of ``dataset`` that computes its fields.

    Projects each field as ``expression AS name``, and each source column
    that a metric reads as ``source.column`` under a name that no field
    can have (see ``_source_column``), so that a query, a metric and a
    join read fields as columns.
    """
    items: list[exp.Expression] = []
    for f in dataset.fields or []:
        if _is_source_column(f):
            items.append(exp.column(f.name))
        else:
            items.append(exp.alias_(_field_expression(expression_text(f.expression), dataset.name), f.name))
    if not dataset.fields:
        items.append(exp.Star())
    for name in _source_columns(dataset):
        column = exp.column(exp.to_identifier(name), table=exp.to_identifier(dataset.name))
        items.append(exp.alias_(column, _source_column(relation, name)))
    select = exp.select(*items).from_(_dataset_source(dataset, None))
    alias = relation.args.get("alias")
    if alias is None:
        alias = exp.TableAlias(this=exp.to_identifier(dataset.name))
    return exp.Subquery(this=select, alias=alias.copy())


def _field_expression(text: str, source: str) -> exp.Expression:
    """Parse a field's expression, qualifying each of its columns with ``source``, the source's alias.

    A field's identifiers refer to columns of the source, not to other
    fields (core-spec/spec.md, Field). Unqualified, a column that the
    source does not have would read the alias of a field before it in
    the same SELECT, so the result would depend on the order of the
    fields. Qualified, it is an error in any order.
    """
    tree = _parse(text)
    for column in list(tree.find_all(exp.Column)):
        if column.table or column.find_ancestor(exp.Select, exp.Lambda) is not None:
            continue
        column.set("table", exp.to_identifier(source))
    return tree


def _source_columns(dataset: OssieDataset) -> list[str]:
    """Return the source columns that the metrics of ``dataset`` read as ``source.column``, each once."""
    names: list[str] = []
    for metric in dataset.metrics or []:
        try:
            tree = _parse(expression_text(metric.expression))
        except ValueError:
            continue
        for column in tree.find_all(exp.Column):
            if column.table.lower() == "source" and column.name.lower() not in names:
                names.append(column.name.lower())
    return names


def _hide_source_columns(select: exp.Select, measures: Measures) -> None:
    """Exclude from each ``*`` in ``select`` the ``"$source.column"`` columns that ``measures`` read.

    They carry source columns to the measures; the relation's columns
    are its fields and metrics (Relational Query Interface, Section 3).
    """
    names: list[str] = []
    for expression in measures.values():
        if isinstance(expression, ValueError):
            continue
        for column in expression.find_all(exp.Column):
            if column.name.startswith("$source.") and column.name not in names:
                names.append(column.name)
    if not names:
        return
    for item in select.expressions:
        star = item.unalias()
        if isinstance(star, exp.Column):
            star = star.this
        if isinstance(star, exp.Star):
            excluded = star.args.get("except_") or []
            star.set("except_", excluded + [exp.column(exp.to_identifier(n, quoted=True)) for n in names])


def _drop_unread_source_columns(tree: exp.Expression) -> None:
    """Remove each ``"$source.column"`` column that the expanded query does not read.

    A derived table projects a source column for each metric that reads
    it as ``source.column``, so that a measure can pass through ``*``.
    Once the query is expanded, a column that nothing reads (a CTE or a
    derived table that only projects it, or a ``*`` that only excludes
    it, does not read it) belongs to a metric that the query does not evaluate.
    Removing it keeps such a metric from failing the query when the
    source does not have the column.
    """

    def projects(item: exp.Expression) -> str | None:
        name = item.alias if isinstance(item, exp.Alias) else item.name if isinstance(item, exp.Column) else ""
        return name if name.startswith("$source.") else None

    read: set[str] = set()
    for column in tree.find_all(exp.Column):
        if not column.name.startswith("$source."):
            continue
        if isinstance(column.parent, exp.Select) and column in column.parent.expressions:
            # A SELECT that passes its columns to another SELECT only
            # projects the column; one whose result is the query's reads it.
            parent = column.parent.parent
            if isinstance(parent, exp.CTE) or (
                isinstance(parent, exp.Subquery) and isinstance(parent.parent, (exp.From, exp.Join))
            ):
                continue
        if isinstance(column.parent, exp.Star):
            continue
        read.add(column.name)
    for select in list(tree.find_all(exp.Select)):
        items = [item for item in select.expressions if (name := projects(item)) is None or name in read]
        if len(items) != len(select.expressions):
            select.set("expressions", items)
    for star in tree.find_all(exp.Star):
        excluded = star.args.get("except_")
        if excluded:
            kept = [c for c in excluded if not c.name.startswith("$source.") or c.name in read]
            star.set("except_", kept or None)


def _source_column(relation: exp.Table, name: str) -> exp.Identifier:
    """Return the hidden name carrying source column ``name`` for this reference."""
    prefix = relation.meta.get("source_prefix", "")
    return exp.to_identifier(f"$source.{prefix}{name.lower()}", quoted=True)


def source_table_names(dataset: OssieDataset) -> set[str]:
    """Unqualified table names that a generated CTE could shadow during expansion."""
    if not isinstance(dataset.source, str):
        parts = dataset.source.identifier
        return {parts[0].lower()} if len(parts) == 1 else set()
    source = _dataset_source(dataset, None)
    return {table.name.lower() for table in source.find_all(exp.Table) if not table.db}


def _dataset_source(dataset: OssieDataset, alias: exp.Expression | None) -> exp.Expression:
    """Return the table or derived table named by ``dataset.source``.

    ``source`` is a table, a view, or a query (core-spec/spec.md,
    Dataset schema). A query is wrapped as a derived table and always
    given an alias, so references still use the dataset's name.
    Parentheses with nothing after them are dropped first; any other
    query, such as ``(...) LIMIT 3``, is wrapped whole, so its LIMIT
    and ORDER BY stay inside the derived table.
    """
    tree = parse_error = None
    try:
        tree = sqlglot.parse_one(dataset.source, read=Sql)
    except sqlglot.errors.ParseError as e:
        parse_error = e
    if isinstance(tree, exp.Query):
        if alias is None:
            alias = exp.TableAlias(this=exp.to_identifier(dataset.name))
        else:
            alias = alias.copy()
        while isinstance(tree, exp.Subquery) and tree.is_wrapper:
            tree = tree.this
        return exp.Subquery(this=tree, alias=alias)
    try:
        source = exp.to_table(dataset.source)
    except (ValueError, sqlglot.errors.ParseError) as e:
        message = str(parse_error or e).splitlines()[0]
        raise ValueError(f"dataset {dataset.name}: {message}") from None
    if alias is None and source.name.lower() != dataset.name.lower():
        alias = exp.TableAlias(this=exp.to_identifier(dataset.name))
    if alias is not None:
        source.set("alias", alias.copy())
    return source


def _plain_star(item: exp.Expression, relation: exp.Expression) -> bool:
    """Return whether ``item`` is ``*`` or ``alias.*`` of ``relation``, without modifiers.

    A star with EXCLUDE, REPLACE or RENAME does not forward the
    relation's names unchanged.
    """
    star = item.this if isinstance(item, exp.Column) else item
    return (
        isinstance(star, exp.Star)
        and not any(star.args.values())
        and (not isinstance(item, exp.Column) or item.table.lower() == relation.alias_or_name.lower())
    )


def _expand_shadowed_star(
    select: exp.Select,
    relation: exp.Expression,
    source: _QueryOutput,
    result: _QueryOutput,
) -> None:
    """Record the names that a plain star forwards, and expand it if needed.

    A plain star forwards the logical names of ``relation``, not the
    backing columns that measure projection introduced into it. Records
    the SELECT's logical names, with each plain star replaced by those
    names, so that a star over this SELECT can be expanded in turn.

    Also expands each plain star into explicit columns if a SELECT alias
    would shadow a hidden measure input.
    """
    if "*" in source.columns or not any(item.is_star for item in select.expressions):
        return
    names = [name for name in source.columns if name is not None]
    visible = {name.lower() for name in names}
    if len(visible) != len(source.columns):
        return  # Unknown or duplicate names cannot be expanded unambiguously.

    # Other items keep their own names: SELECT 1 AS label, t.* forwards
    # label and the logical names of t.
    result.columns = [
        name for item in select.expressions for name in (names if _plain_star(item, relation) else [_output_name(item)])
    ]

    # For example, (SELECT sum_sal FROM emp) projects sal for SUM(sal).
    # In SELECT 0 AS sal, t.*, only sum_sal belongs to the logical star.
    aliases = {item.alias.lower() for item in select.expressions if item.alias}
    if not (aliases - visible) & source.hidden:
        result.hidden = source.hidden
        return

    # Let _project_measures allocate aliases as it would for an explicit list.
    items = []
    for item in select.expressions:
        if _plain_star(item, relation):
            items.extend(exp.column(name, quoted=True) for name in names)
        else:
            items.append(item)
    select.set("expressions", items)


def _project_measures(
    select: exp.Select,
    alias: str,
    measures: Measures,
    defined: dict[int, exp.Expression],
    result: _QueryOutput,
) -> Measures:
    """Return the measures that an unaggregated SELECT projects.

    Replaces each measure in the SELECT list with the columns that it
    needs, and renumbers ORDER BY positions to match. ``defined`` maps
    the ``id`` of each select item that defines a measure with METRIC to
    the measure's expression.

    ``*`` projects every measure, and every column, so the measures'
    expressions are unchanged.
    """
    output: Measures = {}
    items: list[exp.Expression] = []
    star = False
    for item in select.expressions:
        inner = item.unalias()
        if isinstance(inner, exp.Star) or (isinstance(inner, exp.Column) and isinstance(inner.this, exp.Star)):
            star = True
            output.update(measures)
            items.append(item)
        elif id(item) in defined:
            output[item.alias.lower()] = defined[id(item)]
        elif isinstance(inner, exp.Column) and inner.table.lower() in ("", alias) and inner.name.lower() in measures:
            output[item.alias_or_name.lower()] = measures[inner.name.lower()]
        else:
            items.append(item)
    _renumber_order_positions(select, items, star)
    if star:
        select.set("expressions", items)
        return output

    # Project each column that a measure needs, under its own name if
    # the SELECT does not use that name for something else.
    field_count = len(items)
    projected = {item.alias_or_name.lower(): item for item in items}
    aliases: dict[str, str] = {}
    for name, expression in output.items():
        if isinstance(expression, ValueError):
            continue
        expression = expression.copy()
        for column in list(expression.find_all(exp.Column)):
            key = column.name.lower()
            existing = projected.get(key)
            if isinstance(existing, exp.Column):
                continue
            if existing is None:
                item = exp.column(column.name)
                items.append(item)
                projected[key] = item
                column.replace(item.copy())
                continue
            if key not in aliases:
                base = new_name = f"{name}${column.name}"
                i = 1
                while new_name.lower() in projected:
                    i += 1
                    new_name = f"{base}{i}"
                item = exp.alias_(exp.column(column.name), new_name, quoted=True)
                items.append(item)
                projected[new_name.lower()] = item
                aliases[key] = new_name
            column.replace(exp.column(exp.to_identifier(aliases[key], quoted=True)))
        output[name] = expression
    result.hidden = {item.alias_or_name.lower() for item in items[field_count:]}
    select.set("expressions", items or [exp.Star()])
    return output


def _renumber_order_positions(select: exp.Select, items: list[exp.Expression], has_star: bool) -> None:
    """Point each ORDER BY position at the item it named in the SELECT list as written.

    ``items`` is the SELECT list with the measures removed, before their
    input columns are appended. A position past the list as written
    could otherwise name a measure's input column. A position that
    names a measure is left as it is.

    DuckDB reads an integer as a position, even if it is negated or in
    parentheses, but not ``+2``, which the parser keeps as a unary plus.
    """
    order = select.args.get("order")
    written = select.expressions
    if order is None or len(written) == len(items):
        return
    positions = {}
    for i, item in enumerate(items, 1):
        # Stop at the first item that can expand to several columns.
        if has_star:
            if any(
                isinstance(node, exp.Columns) or (isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count))
                for node in walk_in_scope(item)
            ):
                break
            # UNNEST can expand a struct. A plain list literal yields one column.
            value = item.unalias().unnest()
            func = value.expression if isinstance(value, exp.Dot) else value
            if isinstance(func, exp.Explode):
                args = [func.this, *func.expressions]
            elif isinstance(func, exp.Anonymous) and func.name.lower() in ("unnest", "unlist"):
                args = func.expressions
            else:
                args = None
            if args is not None and (len(args) != 1 or not isinstance(args[0].unnest(), exp.Array)):
                break
        positions[id(item)] = i
    for ordered in order.expressions:
        key = ordered.this.unnest()
        sign = 1
        if isinstance(key, exp.Neg):
            sign, key = -1, key.this.unnest()
        if not (isinstance(key, exp.Literal) and key.is_int):
            continue
        position = sign * int(key.name)
        if not 1 <= position <= len(written):
            if has_star:
                continue
            raise ValueError(f"ORDER BY position {position} is outside the SELECT list")
        new_position = positions.get(id(written[position - 1]))
        if new_position is not None and new_position != position:
            ordered.set("this", exp.Literal.number(new_position))


def _substitute(node: exp.Expression, expression: exp.Expression) -> exp.Expression:
    """Return a copy of a measure's expression to replace ``node``, an ``AGG(m)``.

    Wraps the copy in parentheses if both it and the parent of ``node``
    are operators, so that precedence does not regroup it: ``0 - AGG(m)``,
    where ``m`` is ``SUM(a) - SUM(b)``, becomes ``0 - (SUM(a) - SUM(b))``.
    """
    replacement = expression.copy()
    if _is_operator(replacement) and _is_operator(node.parent):
        replacement = exp.Paren(this=replacement)
    return replacement


def _is_operator(node: exp.Expression | None) -> bool:
    """Return whether ``node`` is a unary or binary operator, other than parentheses."""
    return isinstance(node, (exp.Binary, exp.Unary)) and not isinstance(node, exp.Paren)


def _metric(expression: OssieExpression, name: str, relation: exp.Table | None) -> exp.Expression | ValueError:
    """Parse the expression of a metric.

    Removes the qualifier of each column, so that the expression is
    valid whatever the relation's alias. A ``source.column`` reference
    becomes the hidden column of ``relation`` that carries the source
    column (see ``_source_column``), or, without a ``relation``, a
    column of the source itself. Returns, rather than raises,
    the error of an expression that cannot be used, so that a query
    that does not evaluate this metric is unaffected.
    """
    try:
        tree = _parse(expression_text(expression))
        portable = expression_dialect(expression) is None
    except ValueError as e:
        return e
    # expression_language.md, Metric Definition: an OSSIE_SQL_2026
    # expression MUST NOT call METRIC, since a metrics entry already marks
    # its expression as a measure. The name is reserved there only, so an
    # expression read from a vendor dialect may call a function of that
    # name, which the expansion passes through to the database.
    if portable:
        for node in tree.walk():
            if is_metric_call(node):
                return ValueError(
                    f"metric {name} calls METRIC, which is reserved for metric definition: a metrics entry "
                    "already marks its expression as a measure, so write the operand alone, as in "
                    "SUM(amount) rather than METRIC(SUM(amount))"
                )
    for column in list(tree.find_all(exp.Column)):
        if relation is not None and column.table.lower() == "source":
            column.replace(exp.column(_source_column(relation, column.name)))
        else:
            column.set("table", None)
    return tree


def is_metric_call(node: exp.Expression) -> bool:
    """Return whether ``node`` is a call to METRIC, qualified or not.

    METRIC defines a measure (relational_semantics.md 5.1). sqlglot
    reads an unknown function as
    Anonymous, whatever its arity, and keeps the name as written, which
    the reservation covers in every capitalization. Only the name of a
    call is reserved, so a field, metric or column may still be named
    metric (expression_language.md, Metric Definition).

    An OSSIE_SQL_2026 expression must not call the name however it is
    written, which is what the document validator reports too
    (validation/validate.py reads the name of every call). Use
    ``is_metric_construct`` for a Layer 2 query, which may call a
    function of the database with that name.
    """
    return isinstance(node, exp.Anonymous) and node.name.upper() == "METRIC"


def is_metric_construct(node: exp.Expression) -> bool:
    """Return whether ``node`` is the unqualified call that defines a measure.

    The construct is unqualified, so a qualified call, such as
    ``main.metric(x)`` or the table function ``main.metric(5)``, is a
    function of the database that happens to have the name. sqlglot keeps
    the qualifier of a call on a Dot, and that of a table function on the
    Table around it.
    """
    if not is_metric_call(node):
        return False
    parent = node.parent
    if isinstance(parent, exp.Dot):
        return parent.expression is not node
    if isinstance(parent, exp.Table):
        return not (parent.args.get("db") or parent.args.get("catalog"))
    return True


def _measure_ref(node: exp.Expression) -> exp.Expression | None:
    """If ``node`` is ``AGG(m)`` or ``MEASURE(m)``, returns ``m``."""
    if isinstance(node, exp.Agg):
        return node.this
    if isinstance(node, exp.Anonymous) and node.name.upper() == "MEASURE" and len(node.expressions) == 1:
        return node.expressions[0]
    return None


def expression_dialect(expression: OssieExpression) -> str | None:
    """Return the dialect ``expression_text`` reads, or None for ``sql``.

    None means OSSIE_SQL_2026, which reserves METRIC; a dialect means the
    text is opaque to the specification and reserves nothing. Raises the
    error of an expression that the expander cannot read at all, so that
    no caller reads such an expression as OSSIE_SQL_2026.
    """
    if expression.sql is not None:
        return None
    by_dialect = {d.dialect: d.expression for d in expression.nonportable_dialects or []}
    for dialect in DIALECTS:
        if dialect in by_dialect:
            return dialect
    raise ValueError("no sql and no expression in dialect " + " or ".join(d.value for d in DIALECTS))


def expression_text(expression: OssieExpression) -> str:
    """Return the text of an expression in a dialect that the expander can read.

    That is its ``sql``, which is in OSSIE_SQL_2026, or else its
    expression in one of ``DIALECTS``, as ``expression_dialect`` names.
    """
    if expression.sql is not None:
        return expression.sql
    dialect = expression_dialect(expression)
    # The last entry of a dialect wins, as it did before this was shared
    # with expression_dialect: a document with two entries of one dialect
    # keeps the expression it had.
    by_dialect = {d.dialect: d.expression for d in expression.nonportable_dialects or []}
    return by_dialect[dialect]
