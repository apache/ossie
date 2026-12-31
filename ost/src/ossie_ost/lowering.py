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

"""Lowers a Wide Table (Layer 3) query to a Relational (Layer 2) query.

A Layer 3 query names dimensions, metrics and filters, in the JSON
binding of Section 3.7 of ``core-spec/wide_table_semantics.md``. The
lowering checks it against the errors of Section 8, in the order of
that table, and returns the Layer 2 query of Section 5: a branch for
each home dataset, combined on the keys of Section 5.5.

A model-scoped metric is split into components (Section 5.2). Each
component that is not already ``AGG(dataset.metric)`` becomes a measure
of its home dataset, with an internal name such as ``c1``, so that the
view expander evaluates it with ``AGG()``. The lowering returns the
Layer 2 query and the model with those measures.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.helper import find_new_name
from sqlglot.tokens import TokenType

from ossie.models import (
    OssieCardinality,
    OssieDataset,
    OssieDataType,
    OssieDialectExpression,
    OssieExpression,
    OssieMetric,
    OssieRelationship,
    OssieSemanticModel,
)
from ossie_ost.expander import Sql, expression_dialect, expression_text, is_metric_call, source_table_names

# An identifier in double quotes, in which "" is a quote.
QUOTED = re.compile(r'"(?:[^"]|"")+"')
# A reference is identifiers separated by dots. PART also matches an
# unquoted name that is not regular, which _split rejects.
PART = rf'(?:{QUOTED.pattern}|[^".]+)'
REFERENCE = re.compile(rf"{PART}(?:\.{PART})*")
# The general categories of OssieExpression.g4 IDENTIFIER: letters can
# start a regular identifier, and combining marks and decimal digits
# can follow.
LETTERS = frozenset({"Lu", "Ll", "Lt", "Lm", "Lo"})
FOLLOWING = LETTERS | {"Mn", "Mc", "Nd"}


def is_regular(name: str) -> bool:
    """Return whether a name is a regular identifier, valid without quotes.

    It is a letter or _, then letters, combining marks, decimal digits,
    _ or $, as in OssieExpression.g4: ``région`` and ``total_payé`` are
    regular, ``٣a`` and ``a b`` are not.
    """
    return (
        name != ""
        and (name[0] == "_" or unicodedata.category(name[0]) in LETTERS)
        and all(c in "_$" or unicodedata.category(c) in FOLLOWING for c in name[1:])
    )


def _is_identifier(text: str) -> bool:
    """Return whether text is one identifier: regular, or in double quotes."""
    return QUOTED.fullmatch(text) is not None or is_regular(text)


class LoweringError(ValueError):
    """An error of Section 8.

    Its message starts with the error's code, such as ``E_NO_PATH``,
    followed by what the query did.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class Lowering:
    """The result of lowering a query.

    ``sql`` is the Layer 2 query. ``model`` is the model with a measure
    for each component of a model-scoped metric that the query needs.
    """

    sql: str
    model: OssieSemanticModel


def normalize(identifier: str) -> str:
    """Return the normalized form of an identifier (expression language, "Namespacing and Identifier Resolution")."""
    if identifier.startswith('"'):
        return identifier[1:-1].replace('""', '"')
    return identifier.upper()


def _spelling(identifier: str) -> str:
    """Return an identifier as a name, without quotes."""
    if identifier.startswith('"'):
        return identifier[1:-1].replace('""', '"')
    return identifier


def _split(reference: str) -> tuple[str, ...] | None:
    """Return the identifiers of a reference as written, or None if it is not a reference."""
    if not REFERENCE.fullmatch(reference):
        return None
    parts = tuple(re.findall(PART, reference))
    return parts if all(_is_identifier(p) for p in parts) else None


# The query, as parsed from JSON.


@dataclass(frozen=True)
class Entry:
    """A dimension or a metric of the query.

    ``parts`` are the identifiers of its reference, as written; ``name``
    is its column name in the SQL result binding (Section 3.8.1), and
    ``key`` its normalized form. ``alias`` is the alias as written, if any.
    """

    text: str
    parts: tuple[str, ...]
    name: str
    key: str
    alias: str | None = None

    def identifier(self) -> exp.Identifier:
        """Return the output name as an identifier, quoted if the query quoted it."""
        quoted = self.key != self.name.upper() or None
        return exp.to_identifier(self.name, quoted=quoted)


@dataclass(frozen=True)
class Query:
    dimensions: tuple[Entry, ...]
    metrics: tuple[Entry, ...]
    filters: tuple[exp.Expression, ...]
    filter_texts: tuple[str, ...]

    @property
    def filter(self) -> exp.Expression | None:
        """Return the filter, the one entry of ``filters``, if any (Section 3.4).

        The lowering calls this only after it has rejected two or more
        filters (row 2).
        """
        return self.filters[0] if self.filters else None

    @property
    def filter_text(self) -> str | None:
        return self.filter_texts[0] if self.filter_texts else None


def _invalid(detail: str) -> LoweringError:
    return LoweringError("E_INVALID_QUERY", detail)


def parse_query(text: str) -> Query:
    """Parse a query in the JSON query representation of Section 3.7.

    Raises E_INVALID_QUERY if it is malformed.
    """

    def no_duplicates(pairs):
        keys = [k for k, _ in pairs]
        for k in keys:
            if keys.count(k) > 1:
                raise _invalid(f"duplicate key {json.dumps(k)}")
        return dict(pairs)

    try:
        query = json.loads(text, object_pairs_hook=no_duplicates)
    except json.JSONDecodeError as e:
        raise _invalid(f"not JSON: {e.msg}") from None
    if not isinstance(query, dict):
        raise _invalid("a query must be an object")
    for key in query:
        if key not in ("dimensions", "metrics", "filters"):
            raise _invalid(f"unsupported key {json.dumps(key)}")
    dimensions = _entries(query, "dimensions", "field")
    metrics = _entries(query, "metrics", "metric")
    filter_texts = query.get("filters", [])
    if not isinstance(filter_texts, list):
        raise _invalid("filters must be an array")
    filters = tuple(_filter(text) for text in filter_texts)
    return Query(dimensions, metrics, filters, tuple(filter_texts))


def _filter(text) -> exp.Expression:
    """Parse an entry of ``filters``; raises E_INVALID_QUERY if it is malformed."""
    if not isinstance(text, str):
        raise _invalid(f"a filter must be a string: {json.dumps(text)}")
    try:
        statements = [t for t in sqlglot.parse(text, read=Sql) if t is not None]
    except sqlglot.errors.SqlglotError:
        statements = []
    if len(statements) != 1 or not _is_condition(statements[0]) or statements[0].find(exp.Query):
        raise _invalid(f"filter is not a boolean expression: {text}")
    # A filter is a Layer 1 expression written by the caller (Section 3.4),
    # in OSSIE_SQL_2026, which reserves METRIC: the lowering writes the
    # filter into its WHERE, where the expander would read the call as the
    # lowering's own and pass it through.
    for node in statements[0].walk():
        if is_metric_call(node):
            raise _invalid(f"filter calls METRIC: {text}")
    return _portable_aggregates(statements[0])


_BOOLEAN_FUNCTIONS = frozenset({"ISNULL", "ISNOTNULL"})


def _is_condition(node: exp.Expression) -> bool:
    """Whether an expression can be a boolean condition, by its form.

    A window is a condition so that row 8 reports it. ``CASE``, ``COALESCE``,
    ``IF`` and ``NVL2`` are conditions only when each result is. ``NULLIF``
    is a condition when its first argument is; the compared value is not a
    result. A bare column is a condition by form; ``_check_filter`` rejects
    it when the field's datatype is not Boolean.
    """
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Cast):
        return node.to.is_type(exp.DataType.Type.BOOLEAN)
    if isinstance(node, exp.Window):
        return True
    if isinstance(node, (exp.Predicate, exp.Boolean, exp.Null, exp.Column, exp.StartsWith, exp.Contains, exp.EndsWith)):
        return True
    if isinstance(node, exp.Anonymous) and node.name.upper() in _BOOLEAN_FUNCTIONS:
        return True
    if isinstance(node, exp.Not):
        return node.this is not None and _is_condition(node.this)
    if isinstance(node, exp.Connector):
        return (
            node.this is not None and node.expression is not None and _is_condition(node.this) and _is_condition(node.expression)
        )
    if isinstance(node, exp.Case):
        searched = node.this is None
        for branch in node.args.get("ifs") or []:
            if searched and (branch.this is None or not _is_condition(branch.this)):
                return False
            true = branch.args.get("true")
            if true is None or not _is_condition(true):
                return False
        default = node.args.get("default")
        return default is None or _is_condition(default)
    if isinstance(node, exp.If):
        parts = [node.this, node.args.get("true"), node.args.get("false")]
        return all(part is not None and _is_condition(part) for part in parts)
    if isinstance(node, exp.Nvl2):
        true = node.args.get("true")
        false = node.args.get("false")
        return true is not None and false is not None and _is_condition(true) and _is_condition(false)
    if isinstance(node, exp.Coalesce):
        args = [node.this, *node.expressions]
        return all(part is not None and _is_condition(part) for part in args)
    if isinstance(node, exp.Nullif):
        return node.this is not None and _is_condition(node.this)
    return False


def _condition_columns(node: exp.Expression) -> list[exp.Column]:
    """Columns used as a condition, not as an argument of a comparison."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Column):
        return [node]
    if isinstance(node, exp.Not) and node.this is not None:
        return _condition_columns(node.this)
    if isinstance(node, exp.Connector) and node.this is not None and node.expression is not None:
        return _condition_columns(node.this) + _condition_columns(node.expression)
    if isinstance(node, exp.Case):
        columns: list[exp.Column] = []
        searched = node.this is None
        for branch in node.args.get("ifs") or []:
            if searched and branch.this is not None:
                columns.extend(_condition_columns(branch.this))
            true = branch.args.get("true")
            if true is not None:
                columns.extend(_condition_columns(true))
        default = node.args.get("default")
        if default is not None:
            columns.extend(_condition_columns(default))
        return columns
    if isinstance(node, exp.If):
        columns = []
        for part in (node.this, node.args.get("true"), node.args.get("false")):
            if part is not None:
                columns.extend(_condition_columns(part))
        return columns
    if isinstance(node, exp.Nvl2):
        columns = []
        for part in (node.args.get("true"), node.args.get("false")):
            if part is not None:
                columns.extend(_condition_columns(part))
        return columns
    if isinstance(node, exp.Coalesce):
        columns = []
        for part in [node.this, *node.expressions]:
            if part is not None:
                columns.extend(_condition_columns(part))
        return columns
    if isinstance(node, exp.Nullif) and node.this is not None:
        return _condition_columns(node.this)
    return []


def _entries(query: dict, part: str, key: str) -> tuple[Entry, ...]:
    if part not in query:
        return ()
    items = query[part]
    if not isinstance(items, list):
        raise _invalid(f"{part} must be an array")
    entries = []
    for item in items:
        alias = None
        if isinstance(item, dict):
            for k in item:
                if k not in (key, "alias"):
                    raise _invalid(f"unsupported key {json.dumps(k)} in {part}")
            if key not in item:
                raise _invalid(f"an object in {part} must have {json.dumps(key)}")
            alias = item.get("alias")
            if "alias" in item and not (isinstance(alias, str) and _is_identifier(alias)):
                raise _invalid(f"alias must be an identifier: {json.dumps(alias)}")
            item = item[key]
        parts = _split(item) if isinstance(item, str) else None
        if parts is None:
            raise _invalid(f"not a reference in {part}: {json.dumps(item)}")
        name = alias if alias is not None else parts[-1]
        entries.append(Entry(item, parts, _spelling(name), normalize(name), alias))
    return tuple(entries)


# The model.


@dataclass(frozen=True)
class Ref:
    """What a reference resolves to.

    ``kind`` is "field", "dataset_metric" or "model_metric", after the two
    scopes of a metric.
    ``dataset`` is None for a model-scoped metric.
    """

    kind: str
    dataset: OssieDataset | None
    name: str
    metric: OssieMetric | None = None

    def sql(self) -> exp.Column:
        """Return the reference as a column, in the spelling of the model."""
        if self.dataset is None:
            return exp.column(exp.to_identifier(self.name))
        return exp.column(exp.to_identifier(self.name), exp.to_identifier(self.dataset.name))

    def __str__(self) -> str:
        """Return the reference as ``dataset.name``, or ``name`` for a model-scoped metric."""
        return self.name if self.dataset is None else f"{self.dataset.name}.{self.name}"


@dataclass(frozen=True)
class Step:
    """A relationship, crossed from ``source`` to ``target`` (Section 4).

    ``source`` and ``target`` are normalized dataset names. The columns
    are the relationship's columns on each of them, and are empty if the
    relationship has an ``expression`` instead; ``relationship`` is then
    that relationship.
    """

    source: str
    target: str
    source_columns: tuple[str, ...]
    target_columns: tuple[str, ...]
    relationship: OssieRelationship | None = field(default=None, compare=False)


class Model:
    """Name resolution and paths over a model."""

    def __init__(self, document: OssieSemanticModel) -> None:
        self.document = document
        self.datasets = {normalize_name(d.name): d for d in document.datasets}
        self.metrics = {normalize_name(m.name): m for m in document.metrics or []}
        # The steps of a path, by the dataset where they start (Section 4).
        # A step crosses a relationship from `from` to `to` if its cardinality
        # is ManyToOne, the default, or OneToOne, and from `to` to `from` if
        # it is OneToMany or OneToOne.
        self.edges: dict[str, list[Step]] = {}
        for r in document.relationships or []:
            source, target = normalize_name(r.from_dataset), normalize_name(r.to)
            if source == target:
                continue
            cardinality = r.cardinality or OssieCardinality.MANY_TO_ONE
            from_columns, to_columns = tuple(r.from_columns or ()), tuple(r.to_columns or ())
            declared = r if r.expression is not None else None
            if cardinality in (OssieCardinality.MANY_TO_ONE, OssieCardinality.ONE_TO_ONE):
                self.edges.setdefault(source, []).append(Step(source, target, from_columns, to_columns, declared))
            if cardinality in (OssieCardinality.ONE_TO_MANY, OssieCardinality.ONE_TO_ONE):
                self.edges.setdefault(target, []).append(Step(target, source, to_columns, from_columns, declared))
        self._paths: dict[str, dict[str, list[list[Step]]]] = {}

    def resolve(self, parts: tuple[str, ...]) -> Ref | None:
        if len(parts) == 1:
            metric = self.metrics.get(normalize(parts[0]))
            return Ref("model_metric", None, metric.name, metric) if metric else None
        if len(parts) != 2:
            return None
        dataset = self.datasets.get(normalize(parts[0]))
        if dataset is None:
            return None
        name = normalize(parts[1])
        for f in dataset.fields or []:
            if normalize_name(f.name) == name:
                return Ref("field", dataset, f.name)
        for m in dataset.metrics or []:
            if normalize_name(m.name) == name:
                return Ref("dataset_metric", dataset, m.name, m)
        return None

    def resolve_column(self, column: exp.Column) -> Ref | None:
        parts = tuple(p.sql(dialect=Sql) for p in column.parts)
        return self.resolve(parts)

    def paths(self, start: OssieDataset) -> dict[str, list[list[Step]]]:
        """Return each path from ``start``, by the normalized name of the dataset where it ends.

        A path is a list of steps, and repeats no dataset.
        """
        key = normalize_name(start.name)
        if key not in self._paths:
            found: dict[str, list[list[Step]]] = {}

            def walk(node: str, path: list[Step], seen: set[str]) -> None:
                found.setdefault(node, []).append(path)
                for s in self.edges.get(node, []):
                    if s.target not in seen:
                        walk(s.target, [*path, s], seen | {s.target})

            walk(key, [], {key})
            self._paths[key] = found
        return self._paths[key]

    def reaches(self, source: OssieDataset, target: OssieDataset) -> bool:
        return normalize_name(target.name) in self.paths(source)


def _relationship_column(dataset: OssieDataset, key: str) -> exp.Column:
    """Use the declared spelling of a relationship key in the join."""
    # Match the validator's dataset_field_names for key lists. The spelling
    # in the list may name a different physical column in the source.
    folded = key.casefold()
    matches = [field.name for field in dataset.fields or [] if field.name.casefold() == folded]
    if len(matches) != 1:
        reason = "ambiguous" if matches else "unknown"
        raise ValueError(f"{reason} relationship key {dataset.name}.{key}")
    return exp.column(exp.to_identifier(matches[0]), exp.to_identifier(dataset.name))


def normalize_name(name: str) -> str:
    """Return the normalized form of a name in the model.

    A name in the model is an identifier without quotes; it is regular
    if it would be valid unquoted.
    """
    return name.upper() if is_regular(name) else name


# Components (Section 5.2).


@dataclass
class Component:
    """An aggregate over the fields of one home dataset.

    ``measure`` is the measure that ``AGG()`` evaluates; ``definition``
    is set if the lowering adds it to the home dataset. ``empty`` is its
    empty-input value, as an expression, or None if it is NULL.
    """

    home: OssieDataset
    measure: str
    column: str
    definition: exp.Expression | None = None
    empty: exp.Expression | None = None

    def agg(self) -> exp.Expression:
        return exp.Agg(this=exp.column(exp.to_identifier(self.measure), exp.to_identifier(self.home.name)))


@dataclass
class Metric:
    """A metric of the query, with its components.

    ``expression`` is the metric's value, in which each component is a
    placeholder column ``component.column`` that the lowering replaces.
    """

    entry: Entry
    ref: Ref
    components: list[Component]
    expression: exp.Expression

    @property
    def homes(self) -> list[OssieDataset]:
        homes: dict[str, OssieDataset] = {}
        for c in self.components:
            homes.setdefault(normalize_name(c.home.name), c.home)
        return list(homes.values())


def _portable_aggregates(tree: exp.Expression) -> exp.Expression:
    """Recognize the Layer 1 aggregate that the DuckDB reader leaves anonymous."""
    for call in tree.find_all(exp.Anonymous):
        # A qualified or quoted name can refer to a database function.
        if isinstance(call.parent, exp.Dot) or not isinstance(call.this, str):
            continue
        if call.name.upper() == "APPROX_PERCENTILE":
            aggregate = exp.AnonymousAggFunc(**call.args)
            if call is tree:
                tree = aggregate
            else:
                call.replace(aggregate)
    return tree


def _is_aggregate(node: exp.Expression) -> bool:
    """Whether a node is a complete aggregate, including WITHIN GROUP and FILTER."""
    if isinstance(node.parent, (exp.Filter, exp.WithinGroup)) and node.arg_key == "this":
        return False
    if isinstance(node, exp.Filter):
        node = node.this
    if isinstance(node, exp.WithinGroup):
        node = node.this
    return isinstance(node, exp.AggFunc)


def _aggregates(tree: exp.Expression) -> Iterator[exp.Expression]:
    """Yield each aggregate call in ``tree`` that is not within another."""
    for node in tree.walk():
        if _is_aggregate(node) and not any(_is_aggregate(a) for a in _ancestors(node)):
            yield node


def _ancestors(node: exp.Expression) -> Iterator[exp.Expression]:
    parent = node.parent
    while parent is not None:
        yield parent
        parent = parent.parent


def _within_aggregate(node: exp.Expression) -> bool:
    return any(_is_aggregate(a) for a in _ancestors(node))


def _reads_rows(value: exp.Expression) -> bool:
    """Whether an empty-input value still reads rows, outside its subqueries.

    ``_empty`` replaces each aggregate that it knows, so a column or star
    left over is the argument of one that it does not know, such as a
    function of a vendor dialect.
    """
    return any(isinstance(n, (exp.Column, exp.Star)) for n in value.walk(prune=lambda n: isinstance(n, exp.Query)))


def _is_windowed(call: exp.Expression) -> bool:
    """Whether ``call`` is the function of a window.

    A FILTER, WITHIN GROUP, IGNORE NULLS or RESPECT NULLS may come between
    the call and its window. A call in the window's PARTITION BY or ORDER
    BY, or in an argument of the windowed call, is not windowed.
    """
    wrappers = (exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)
    node = call
    while isinstance(node.parent, wrappers) and node.arg_key == "this":
        node = node.parent
    return isinstance(node.parent, exp.Window) and node.arg_key == "this"


def _check_aggregate_nesting(tree: exp.Expression, metric: str) -> None:
    """Check the metric's query level, leaving subqueries to the database."""
    for node in tree.walk(prune=lambda n: isinstance(n, exp.Query)):
        # An aggregate or a window cannot contain a window, even in its FILTER or window definition.
        if isinstance(node, exp.Window) and any(_is_aggregate(a) or isinstance(a, exp.Window) for a in _ancestors(node)):
            raise ValueError(f"metric {metric} has a nested window function: {node.sql(dialect=Sql)}")
        if not _is_aggregate(node) or _is_windowed(node):
            continue
        # A window may consume grouped results, but its FILTER still takes a row predicate.
        if any(
            (isinstance(a, exp.Where) and isinstance(a.parent, exp.Filter)) or (_is_aggregate(a) and not _is_windowed(a))
            for a in _ancestors(node)
        ):
            raise ValueError(f"metric {metric} has a nested aggregate: {node.sql(dialect=Sql)}")


def _check_window_names(tree: exp.Expression, metric: str) -> None:
    """Reject a reference to a named window that no expression can define.

    ``OVER w`` and ``OVER (w ...)`` refer to a window that the WINDOW clause
    of the same query specification defines (SQL standard). An expression has
    no WINDOW clause, so the name does not resolve, whatever the engine.
    Subqueries are left to the database, as in ``_check_aggregate_nesting``.
    """
    for node in tree.walk(prune=lambda n: isinstance(n, exp.Query)):
        if isinstance(node, exp.Window) and node.args.get("alias") is not None:
            name = node.args["alias"].sql(dialect=Sql)
            raise LoweringError(
                "E_NAME_NOT_FOUND",
                f"metric {metric} uses window {name}, which does not resolve: an expression has no WINDOW clause to define it",
            )


def _parse_expression(expression: OssieExpression) -> exp.Expression:
    try:
        tree = sqlglot.parse_one(expression_text(expression), read=Sql)
    except sqlglot.errors.SqlglotError as e:
        raise ValueError(str(e).splitlines()[0]) from None
    return _portable_aggregates(tree) if expression_dialect(expression) is None else tree


def _relationship_predicate(relationship: OssieRelationship, datasets: dict[str, OssieDataset]) -> exp.Expression:
    """Return the expression of a relationship, as a condition over its two datasets.

    In the expression, ``from`` and ``to`` qualify the fields of the datasets
    that the relationship declares, whatever the direction of the step (core
    specification, Relationship Expression). The lowering names each dataset
    in its query, so each qualifier becomes the name of its dataset. FROM is
    a keyword, which sqlglot does not read as a qualifier, so it is first
    written as the identifier "FROM". It is a qualifier only before
    ``.field``: sqlglot reads the number ``.5`` as a dot and a number, and
    the FROM of ``IS DISTINCT FROM .5`` stays the keyword.
    """
    text = relationship.expression.sql
    if text is None:
        raise ValueError(f"relationship {relationship.name} has no sql expression")
    pieces, end = [], 0
    try:
        tokens = Sql().tokenize(text)
        for token, dot, name in zip(tokens, tokens[1:], tokens[2:], strict=False):
            is_qualifier = dot.token_type is TokenType.DOT and name.token_type is not TokenType.NUMBER
            if token.token_type is TokenType.FROM and is_qualifier:
                pieces += [text[end : token.start], '"FROM"']
                end = token.end + 1
        tree = sqlglot.parse_one("".join(pieces) + text[end:], read=Sql)
    except sqlglot.errors.SqlglotError as e:
        raise ValueError(str(e).splitlines()[0]) from None
    ends = {"FROM": relationship.from_dataset, "TO": relationship.to}
    for column in tree.find_all(exp.Column):
        qualifier = column.args.get("table")
        # A regular identifier is compared in upper case, a quoted one as written.
        key = None if qualifier is None else qualifier.name if qualifier.quoted else qualifier.name.upper()
        end_name = ends.get(key)
        if end_name is None or column.args.get("db") is not None:
            raise ValueError(f"relationship {relationship.name}: {column.sql(dialect=Sql)} is not from.field or to.field")
        qualifier.replace(exp.to_identifier(datasets[normalize_name(end_name)].name))
    return tree


# Lowering.


@dataclass
class _Lowerer:
    model: Model
    query: Query
    # The number of the last component name, such as c1.
    counter: int = 0

    def lower(self) -> Lowering:
        q = self.query
        if len(q.filters) > 1:
            raise LoweringError(
                "E_DEFERRED_MULTIPLE_FILTERS", f"the query has {len(q.filters)} filters; this version allows at most one"
            )
        if not q.dimensions and not q.metrics:
            raise LoweringError("E_EMPTY_AGGREGATION_QUERY", "the query has neither dimensions nor metrics")
        dimensions, metrics, columns = self._resolve()
        filter_dataset = self._check_filter(columns)
        model_metrics = [(e, r) for e, r in metrics if r.kind == "model_metric"]
        trees = {id(e): _parse_expression(r.metric.expression) for e, r in model_metrics}
        self._check_model_metrics(model_metrics, trees)
        taken = {e.key.upper() for e in (*q.dimensions, *q.metrics)}
        query_metrics = [self._metric(e, r, trees.get(id(e)), taken) for e, r in metrics]
        homes, joins = self._check_paths(dimensions, query_metrics, filter_dataset)
        sql = self._sql(dimensions, query_metrics, homes, joins, taken)
        return Lowering(self._header(query_metrics) + sql, self._model_with_components(query_metrics))

    # Rows 4 to 6.

    def _resolve(self):
        q = self.query
        unresolved = []
        dimensions = []
        for e in q.dimensions:
            r = self.model.resolve(e.parts)
            if r is None:
                unresolved.append(e.text)
            dimensions.append((e, r))
        metrics = []
        for e in q.metrics:
            r = self.model.resolve(e.parts)
            if r is None:
                unresolved.append(e.text)
            metrics.append((e, r))
        columns = []
        if q.filter is not None:
            for c in q.filter.find_all(exp.Column):
                r = self.model.resolve_column(c)
                if r is None:
                    unresolved.append(c.sql(dialect=Sql))
                columns.append((c, r))
        if unresolved:
            raise LoweringError("E_NAME_NOT_FOUND", f"{unresolved[0]} does not resolve")
        for e, r in dimensions:
            if r.kind != "field":
                raise LoweringError("E_METRIC_IN_DIMENSIONS", f"dimension {e.text} is a metric")
        for e, r in metrics:
            if r.kind == "field":
                raise LoweringError("E_FIELD_IN_METRICS", f"metric {e.text} is a field")
        return dimensions, metrics, columns

    # Rows 7 to 9.

    def _check_filter(self, columns) -> OssieDataset | None:
        f = self.query.filter
        if f is None:
            return None
        text = self.query.filter_text
        for node in f.walk():
            if isinstance(node, exp.AggFunc) and not _is_windowed(node):
                raise LoweringError("E_AGGREGATE_IN_WHERE", f"filter has an aggregate: {text}")
        for _, r in columns:
            if r.kind != "field":
                raise LoweringError("E_AGGREGATE_IN_WHERE", f"filter references metric {r}: {text}")
        resolved = {id(c): r for c, r in columns}
        for column in _condition_columns(f):
            r = resolved.get(id(column))
            if r is None or r.kind != "field" or r.dataset is None:
                continue
            field = next((item for item in r.dataset.fields or [] if normalize_name(item.name) == normalize_name(r.name)), None)
            if field is None or field.datatype != OssieDataType.BOOLEAN:
                raise _invalid(f"filter is not a boolean expression: {text}")
        if f.find(exp.Window):
            raise LoweringError("E_WINDOW_IN_WHERE", f"filter has a window function: {text}")
        datasets: dict[str, OssieDataset] = {}
        for c, r in columns:
            datasets.setdefault(normalize_name(r.dataset.name), r.dataset)
            # Write each reference as the model spells it.
            c.replace(r.sql())
        if len(datasets) > 1:
            names = ", ".join(d.name for d in datasets.values())
            raise LoweringError("E_CROSS_DATASET_FILTER", f"filter reads datasets {names}: {text}")
        return next(iter(datasets.values()), None)

    # Rows 10 to 12.

    def _check_model_metrics(self, metrics, trees) -> None:
        for e, r in metrics:
            # expression_language.md, Metric Definition: a metrics entry
            # already marks its expression as a measure, so an
            # OSSIE_SQL_2026 expression MUST NOT call METRIC. An expression
            # of a vendor dialect is opaque and may call a function of that
            # name, which the lowering carries into the SQL it writes.
            if expression_dialect(r.metric.expression) is None:
                for node in trees[id(e)].walk():
                    if is_metric_call(node):
                        raise ValueError(
                            f"metric {r} calls METRIC, which is reserved for metric definition: a "
                            "metrics entry already marks its expression as a measure, so write the "
                            "operand alone, as in SUM(amount) rather than METRIC(SUM(amount))"
                        )
        for e, r in metrics:
            for c in trees[id(e)].find_all(exp.Column):
                # A column in a window's PARTITION BY or ORDER BY is the
                # window's (row 11), as in the example of Section 5.2.
                if not _within_aggregate(c) and not c.find_ancestor(exp.Window):
                    raise LoweringError(
                        "E_UNAGGREGATED_FINER_GRAIN_REFERENCE",
                        f"metric {r} has {c.sql(dialect=Sql)} outside every aggregate",
                    )
        for e, r in metrics:
            if trees[id(e)].find(exp.Window):
                raise LoweringError("E_DEFERRED_WINDOWED_METRIC", f"metric {r} has a window function")
        for e, r in metrics:
            for node in _aggregates(trees[id(e)]):
                self._home(r, node)
        for e, r in metrics:
            _check_aggregate_nesting(trees[id(e)], str(r))
            if next(_aggregates(trees[id(e)]), None) is None:
                raise ValueError(f"lowering does not support metric {r}, which has no aggregate")
            # Check after grain errors (row 12). Subqueries have their own scope.
            for column in trees[id(e)].walk(prune=lambda n: isinstance(n, exp.Query)):
                if not isinstance(column, exp.Column) or isinstance(column.parent, exp.Agg):
                    continue
                ref = self.model.resolve_column(column)
                if ref is not None and ref.kind == "dataset_metric":
                    raise ValueError(f"metric {r}: {ref} must be referenced through AGG")

    def _home(self, metric: Ref, node: exp.Expression) -> OssieDataset:
        """Return the home dataset of an aggregate of a model-scoped metric (row 12)."""
        call = node.this if isinstance(node, exp.Filter) else node
        where = node.expression if isinstance(node, exp.Filter) else None
        args = self._datasets(metric, list(call.find_all(exp.Column)))
        text = node.sql(dialect=Sql)
        if len(args) != 1:
            reads = "no dataset" if not args else "datasets " + ", ".join(d.name for d in args.values())
            raise LoweringError("E_AMBIGUOUS_MEASURE_GRAIN", f"in metric {metric}, the arguments of {text} read {reads}")
        home = next(iter(args.values()))
        if where is not None and set(self._datasets(metric, list(where.find_all(exp.Column)))) - set(args):
            raise LoweringError(
                "E_AMBIGUOUS_MEASURE_GRAIN",
                f"in metric {metric}, the FILTER of {text} reads a dataset other than {home.name}",
            )
        return home

    def _datasets(self, metric: Ref, columns: list[exp.Column]) -> dict[str, OssieDataset]:
        datasets: dict[str, OssieDataset] = {}
        for c in columns:
            r = self.model.resolve_column(c)
            if r is None or r.dataset is None:
                raise ValueError(f"metric {metric}: {c.sql(dialect=Sql)} does not resolve")
            datasets.setdefault(normalize_name(r.dataset.name), r.dataset)
        return datasets

    # Section 5.2.

    def _metric(self, entry: Entry, ref: Ref, tree: exp.Expression | None, taken: set[str]) -> Metric:
        if ref.kind == "dataset_metric":
            component = Component(ref.dataset, ref.name, entry.name)
            component.empty = self._empty_of_metric(ref.dataset, ref.metric)
            return Metric(entry, ref, [component], exp.column(exp.to_identifier(entry.name), "$c"))
        components = []

        def replace(node: exp.Expression) -> exp.Expression:
            if not _is_aggregate(node):
                return node
            home = self._home(ref, node)
            call = node.this if isinstance(node, exp.Filter) else node
            column = self._fresh(home, taken)
            if isinstance(call, exp.Agg):
                r = self.model.resolve_column(call.this)
                if r is None or r.kind != "dataset_metric":
                    raise ValueError(f"metric {ref}: {call.sql(dialect=Sql)} is not AGG of a metric")
                if isinstance(node, exp.Filter):
                    raise ValueError(f"metric {ref}: {node.sql(dialect=Sql)} has a FILTER on AGG")
                component = Component(home, r.name, column, None, self._empty_of_metric(home, r.metric))
            else:
                # A dataset-scoped metric refers to its dataset's fields
                # unqualified.
                definition = node.copy()
                for c in list(definition.find_all(exp.Column)):
                    c.replace(exp.column(exp.to_identifier(self.model.resolve_column(c).name)))
                component = Component(home, column, column, definition, self._empty(definition, home))
            components.append(component)
            return exp.column(exp.to_identifier(column), "$c")

        tree = tree.copy().transform(replace)
        return Metric(entry, ref, components, tree)

    def _fresh(self, home: OssieDataset, taken: set[str]) -> str:
        """Return a name for a component, unused by the query and by its home dataset."""
        members = {normalize_name(x.name) for x in [*(home.fields or []), *(home.metrics or [])]}
        while True:
            self.counter += 1
            name = f"c{self.counter}"
            if name.upper() not in taken and name.upper() not in members and name.upper() != "PRESENT":
                taken.add(name.upper())
                return name

    def _empty_of_metric(self, dataset: OssieDataset, metric: OssieMetric) -> exp.Expression | None:
        tree = _parse_expression(metric.expression)
        _check_aggregate_nesting(tree, f"{dataset.name}.{metric.name}")
        _check_window_names(tree, f"{dataset.name}.{metric.name}")
        return self._empty(tree, dataset)

    def _empty(self, tree: exp.Expression, dataset: OssieDataset) -> exp.Expression | None:
        """Return the empty-input value of an aggregate expression, or None if it is NULL.

        Replaces each aggregate with its value over no rows: 0 for COUNT,
        COUNT_IF and APPROX_COUNT_DISTINCT, NULL for the others. ``AGG(m)`` takes the value of measure m.
        """

        def replace(node: exp.Expression) -> exp.Expression:
            if not _is_aggregate(node):
                return node
            call = node.this if isinstance(node, exp.Filter) else node
            if isinstance(call, exp.Agg):
                r = self.model.resolve_column(call.this)
                if r is None and isinstance(call.this, exp.Column) and not call.this.table:
                    r = self.model.resolve((dataset.name, call.this.name))
                if r is None or r.kind != "dataset_metric":
                    raise ValueError(f"lowering does not support {call.sql(dialect=Sql)} yet")
                value = self._empty_of_metric(r.dataset, r.metric)
                return value.copy() if value is not None else exp.null()
            if isinstance(call, (exp.Count, exp.CountIf, exp.ApproxDistinct)):
                return exp.Literal.number(0)
            return exp.null()

        def fold(node: exp.Expression) -> exp.Expression:
            # COALESCE(NULL, x) is x.
            if isinstance(node, exp.Coalesce):
                args = [a for a in [node.this, *node.expressions] if not isinstance(a, exp.Null)]
                if not args:
                    return exp.null()
                # Keep the call around compound expressions: in 2 * COALESCE(NULL, 0 + 1)
                # substituting the addition directly would produce 2 * 0 + 1.
                if len(args) == 1 and isinstance(args[0], exp.Literal):
                    return args[0]
            return node

        value = tree.copy().transform(replace).transform(fold)
        return None if isinstance(value, exp.Null) else value

    # Rows 13 to 17.

    def _check_paths(self, dimensions, metrics: list[Metric], filter_dataset):
        """Check rows 13 to 17, and return the home dataset of each branch, and its join tree."""
        m = self.model

        def reaches(metric: Metric, target: OssieDataset) -> bool:
            return all(m.reaches(h, target) for h in metric.homes)

        anchor = None
        if metrics:
            for e, d in dimensions:
                if not any(reaches(x, d.dataset) for x in metrics):
                    raise LoweringError(
                        "E_NO_PATH",
                        f"metric {metrics[0].entry.text} does not reach {d.dataset.name}, "
                        f"the dataset of dimension {e.text}, and nor does any other metric",
                    )
            for e, d in dimensions:
                for x in metrics:
                    if not reaches(x, d.dataset):
                        raise LoweringError(
                            "E_PARTIAL_DIMENSION_REACHABILITY",
                            f"metric {x.entry.text} does not reach {d.dataset.name}, the dataset of dimension {e.text}",
                        )
        else:
            datasets: dict[str, OssieDataset] = {}
            for _, d in dimensions:
                datasets.setdefault(normalize_name(d.dataset.name), d.dataset)
            candidates = [a for a in datasets.values() if all(m.reaches(a, d) for d in datasets.values())]
            if not candidates:
                names = ", ".join(d.name for d in datasets.values())
                raise LoweringError("E_NO_ANCHOR", f"none of the datasets {names} reaches the others")
            if len(candidates) == 1:
                anchor = candidates[0]
            if filter_dataset is not None and anchor is not None and not m.reaches(anchor, filter_dataset):
                raise LoweringError(
                    "E_UNSUPPORTED_FILTER_PATH",
                    f"the anchor {anchor.name} does not reach {filter_dataset.name}, the dataset of the filter",
                )
            if anchor is None:
                names = ", ".join(c.name for c in candidates)
                raise LoweringError("E_AMBIGUOUS_PATH", f"datasets {names} qualify as the anchor")
        if filter_dataset is not None:
            for x in metrics:
                if not reaches(x, filter_dataset):
                    raise LoweringError(
                        "E_UNSUPPORTED_FILTER_PATH",
                        f"metric {x.entry.text} does not reach {filter_dataset.name}, the dataset of the filter",
                    )
        targets = [d.dataset for _, d in dimensions] + ([filter_dataset] if filter_dataset else [])
        homes: dict[str, OssieDataset] = {}
        for h in [anchor] if anchor is not None else [h for x in metrics for h in x.homes]:
            homes.setdefault(normalize_name(h.name), h)
        joins = {key: self._join_tree(h, targets) for key, h in homes.items()}
        return list(homes.values()), joins

    def _join_tree(self, home: OssieDataset, targets) -> list[Step]:
        """Return the steps of a branch's join tree (Section 5.4), in the order to join them.

        Raises E_AMBIGUOUS_PATH if two or more paths lead from the home
        dataset to a dataset that the branch joins.
        """
        paths = self.model.paths(home)
        steps: list[Step] = []
        joined = {normalize_name(home.name)}
        for target in targets:
            for step in paths[normalize_name(target.name)][0]:
                key = step.target
                if len(paths[key]) > 1:
                    raise LoweringError(
                        "E_AMBIGUOUS_PATH",
                        f"{len(paths[key])} paths lead from {home.name} to {self.model.datasets[key].name}",
                    )
                if key not in joined:
                    joined.add(key)
                    steps.append(step)
        return steps

    # The Layer 2 query.

    def _relation(self, dataset: OssieDataset) -> exp.Table:
        return exp.table_(exp.to_identifier(dataset.name), db=exp.to_identifier(self.model.document.name))

    def _branch(
        self,
        home: OssieDataset,
        steps: list[Step],
        dimensions,
        names: list[exp.Identifier],
        items: list[exp.Expression],
    ) -> exp.Select:
        """Return the SELECT of a branch: its dimensions, with the given names, then the given items."""
        m = self.model
        dims = [self._output(d.sql(), name) for (_, d), name in zip(dimensions, names, strict=True)]
        select = exp.select(*dims, *items).from_(self._relation(home))
        # A step from a dataset that has no row has no match (Section 5.4).
        # Equalities give that result, because the fields of a missing row
        # are NULL. An expression can be TRUE for NULL fields, so the
        # dataset where such a step starts gets a column that is TRUE in
        # each of its rows, and the step also tests that column. The
        # column is next to the declared fields only, not next to `*`: the
        # source can have a column of the same name that is not a field.
        present: dict[str, exp.Identifier] = {}
        for step in steps:
            if step.relationship is not None and step.source != normalize_name(home.name):
                fields = {f.name.lower() for f in m.datasets[step.source].fields or []}
                present[step.source] = exp.to_identifier(find_new_name(fields, "present"))
        for step in steps:
            source, target = m.datasets[step.source], m.datasets[step.target]
            condition = None
            if step.relationship is not None:
                condition = _relationship_predicate(step.relationship, m.datasets)
                if step.source in present:
                    row = exp.column(present[step.source], exp.to_identifier(source.name))
                    condition = exp.and_(row, condition)
            for a, b in zip(step.source_columns, step.target_columns, strict=True):
                eq = exp.EQ(this=_relationship_column(source, a), expression=_relationship_column(target, b))
                condition = eq if condition is None else exp.and_(condition, eq)
            relation: exp.Expression = self._relation(target)
            if step.target in present:
                columns = [exp.column(exp.to_identifier(f.name)) for f in target.fields or []]
                marked = exp.select(*columns, exp.alias_(exp.true(), present[step.target])).from_(relation)
                relation = marked.subquery(exp.to_identifier(target.name))
            select = select.join(relation, on=condition, join_type="LEFT")
        if self.query.filter is not None:
            select = select.where(self.query.filter.copy())
        if dimensions:
            select = select.group_by(*[d.sql() for _, d in dimensions])
        return select

    def _sql(self, dimensions, metrics: list[Metric], homes, joins, taken: set[str]) -> str:
        outputs = [e.identifier() for e, _ in dimensions]
        if len(homes) == 1:
            # One branch, which evaluates each metric.
            home = homes[0]
            items = [self._output(self._substitute(x, lambda c: c.agg()), x.entry.identifier()) for x in metrics]
            return self._pretty(self._branch(home, joins[normalize_name(home.name)], dimensions, outputs, items))

        # Several branches (Section 5.5). Within the CTEs, a column has the
        # output name, unless the name is already used without regard to
        # case, as DuckDB compares names.
        used: set[str] = set()

        def column(name: exp.Identifier, prefix: str) -> exp.Identifier:
            if name.name.lower() in used:
                n = 1
                while f"{prefix}{n}" in used or f"{prefix}{n}".upper() in taken:
                    n += 1
                name = exp.to_identifier(f"{prefix}{n}")
            used.add(name.name.lower())
            return name

        keys = [column(name, "k") for name in outputs]
        present = column(exp.to_identifier("present"), "present")
        columns = {id(c): column(exp.to_identifier(c.column), "c") for x in metrics for c in x.components}
        # Expansion replaces model relations with their physical sources.
        # A branch CTE is visible to the sources of all subsequent branches.
        inputs = set(joins)
        inputs.update(step.target for steps in joins.values() for step in steps)
        reserved = {name for key in inputs for name in source_table_names(self.model.datasets[key])}
        ctes = []
        branches = {}
        for h in homes:
            key = normalize_name(h.name)
            name = "b_" + h.name
            if name.lower() in reserved:
                name = find_new_name(reserved, name.lower())
            reserved.add(name.lower())
            branch = exp.to_identifier(name)
            branches[key] = branch
            components = [c for x in metrics for c in x.components if normalize_name(c.home.name) == key]
            items = []
            if dimensions and any(c.empty is not None for c in components):
                items.append(exp.alias_(exp.Literal.number(1), present))
            items.extend(self._output(c.agg(), columns[id(c)]) for c in components)
            ctes.append((branch, self._branch(h, joins[key], dimensions, keys, items)))

        def value(c: Component) -> exp.Expression:
            branch = branches[normalize_name(c.home.name)]
            result = exp.column(columns[id(c)].copy(), branch.copy())
            if not dimensions or c.empty is None:
                return result
            if _reads_rows(c.empty):
                raise ValueError(
                    f"lowering does not support {c.home.name}.{c.measure} in a query with dimensions and "
                    f"several branches yet: it cannot tell the empty-input value of {c.empty.sql(dialect=Sql)}"
                )
            missing = exp.column(present.copy(), branch.copy()).is_(exp.null())
            return exp.Case(ifs=[exp.If(this=missing, true=c.empty.copy())], default=result)

        table = exp.to_identifier("keys")
        items = [self._output(exp.column(k.copy(), table.copy()), name) for k, name in zip(keys, outputs, strict=True)]
        items.extend(self._output(self._substitute(x, value), x.entry.identifier()) for x in metrics)
        select = exp.select(*items)
        if dimensions:
            union = None
            for branch, _ in ctes:
                part = exp.select(*[exp.column(k.copy()) for k in keys]).from_(exp.Table(this=branch.copy()))
                union = part if union is None else exp.union(union, part, distinct=True)
            select = select.from_(exp.Table(this=table.copy()))
            for branch, _ in ctes:
                condition = None
                for k in keys:
                    eq = exp.NullSafeEQ(
                        this=exp.column(k.copy(), branch.copy()),
                        expression=exp.column(k.copy(), table.copy()),
                    )
                    condition = eq if condition is None else exp.and_(condition, eq)
                select = select.join(exp.Table(this=branch.copy()), on=condition, join_type="LEFT")
            ctes.append((table, union))
        else:
            # Without dimensions, each branch has one row.
            select = select.from_(exp.Table(this=ctes[0][0].copy()))
            for branch, _ in ctes[1:]:
                select = select.join(exp.Table(this=branch.copy()), join_type="CROSS")
        for name, cte in ctes:
            select = select.with_(name, as_=cte)
        return self._pretty(select)

    def _header(self, metrics: list[Metric]) -> str:
        """Return a comment that defines each measure that the lowering adds."""
        lines = [
            f"-- {c.home.name}.{c.measure} is {c.definition.sql(dialect=Sql)}"
            for x in metrics
            for c in x.components
            if c.definition is not None
        ]
        if not lines:
            return ""
        return "-- Measures that the lowering adds (Section 5.2):\n" + "\n".join(lines) + "\n"

    @staticmethod
    def _substitute(metric: Metric, value) -> exp.Expression:
        by_column = {c.column: c for c in metric.components}

        def replace(node: exp.Expression) -> exp.Expression:
            if isinstance(node, exp.Column) and node.table == "$c":
                return value(by_column[node.name])
            return node

        return metric.expression.copy().transform(replace)

    @staticmethod
    def _output(value: exp.Expression, name: exp.Identifier) -> exp.Expression:
        """Return ``value`` named ``name``, without AS if it already has the name."""
        if isinstance(value, exp.Column) and (value.name, value.this.quoted) == (name.name, name.quoted):
            return value
        return exp.alias_(value, name.copy())

    @staticmethod
    def _pretty(select: exp.Expression) -> str:
        return select.sql(dialect=Sql, pretty=True)

    def _model_with_components(self, metrics: list[Metric]) -> OssieSemanticModel:
        added: dict[str, list[OssieMetric]] = {}
        for x in metrics:
            # A measure taken from a metric of a vendor dialect keeps that
            # dialect: the expression is opaque to the specification, so it
            # may call a function the dialect has, and storing it as sql
            # would claim it is portable OSSIE_SQL_2026.
            dialect = expression_dialect(x.ref.metric.expression) if x.ref.metric is not None else None
            for c in x.components:
                if c.definition is not None:
                    text = c.definition.sql(dialect=Sql)
                    expression = (
                        OssieExpression(sql=text)
                        if dialect is None
                        else OssieExpression(nonportable_dialects=[OssieDialectExpression(dialect=dialect, expression=text)])
                    )
                    added.setdefault(normalize_name(c.home.name), []).append(OssieMetric(name=c.measure, expression=expression))
        if not added:
            return self.model.document
        datasets = []
        for d in self.model.document.datasets:
            extra = added.get(normalize_name(d.name))
            datasets.append(d.model_copy(update={"metrics": [*(d.metrics or []), *extra]}) if extra else d)
        return self.model.document.model_copy(update={"datasets": datasets})


def lower(model: OssieSemanticModel, query: str) -> Lowering:
    """Lower a Layer 3 query over ``model``, in the JSON query representation of Section 3.7.

    Raises :class:`LoweringError` for an error of Section 8, and
    ValueError if the model is invalid or the query needs a feature
    that the lowering does not support yet.
    """
    return _Lowerer(Model(model), parse_query(query)).lower()
