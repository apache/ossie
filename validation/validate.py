#!/usr/bin/env python3
#
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "jsonschema>=4.26.0",
#     "pyyaml>=6.0.3",
#     "sqlglot>=30.29.0",
# ]
# ///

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

"""
Ossie Semantic Model Validator.

Validates Ossie YAML or JSON documents containing one semantic model against:
1. JSON Schema (structure, types, enums), then a check that every value under
   nonportable_extensions data is a JSON value (dates, timestamps, and
   non-finite floats are rejected; the schema types data as object and does
   not look inside, and portable checks do not read the payload), and that
   ai_context holds no non-finite floats (the SDK rejects them; dates and
   other YAML types under free-form extras remain allowed)
2. Unique names (datasets, fields, metrics, relationships) and key declarations
3. Valid relationship references
4. Relationship column arity (from_columns and to_columns lengths match)
5. SQL syntax (using sqlglot)
6. Metric dialect agreement and expression purity (warnings; GitHub issue #279)
7. Portable expressions are expressions: an OSSIE_SQL_2026 field or metric
   expression that is a query (a subquery, a set operation, a VALUES list, a
   projection list, or a FROM, WHERE or other clause) is an error
   (expression_language.md, Not Supported in Expressions)
8. A dataset `source` written as a query parses as SQL (a warning when it does not,
   since a source declares no dialect)

Ontology documents (--schema ontology/ontology.json) are checked for unique
concept and relationship names, valid namespace-prefix IRIs, and for extends,
identify_by, roles and QName prefixes that resolve to something declared, and
for EntityType / ValueType extends and identify_by rules and the arity each
relationship multiplicity needs (ontology.md). The derived_by and requires
expressions are not parsed: one that holds nothing is an error, and a document
that has any others gets a warning that counts them. Each ontology_mappings
semantic model gets the same core checks as a standalone model, and its
concept_mappings the cross-checks of a mapping document against the ontology
and that model, with the mapping path on every diagnostic.

Mapping documents (--schema ontology/mapping.json) are cross-checked against the
ontology and semantic model each iri points at: the reference names the document
it resolves to, every concept the mapping names is declared there or built in,
every relationship a referent or link mapping names is declared on its concept
or inherited through extends, a referent mapping maps an entity type through a
binary relationship, whose other role its nested referent mappings resolve on,
a link mapping names one at the level its arity calls for, and every
dataset.field an expression names is a declared field of the model, identifiers
compared as expression_language.md compares them. An expression alone can map a
value type or an entity with a simple identifier. A referenced document is
checked against its own schema first. For a single mapping document,
--ontology-file and --semantic-model-file supply local paths for references
without an iri. These paths are relative to the working directory.

Deployment documents (--schema deployment/deployment.json) are cross-checked
against the semantic model their semantic_model_ref points at: the reference
names the document it resolves to, every binding names a base dataset of that
model, no dataset is bound twice, every base dataset has a binding, no binding
names a derived dataset, and each binding's own source names a table or view.
Where the portable required source interface of a dataset can be derived, a
columns or measures entry that matches none of its members is a warning
(deployment/deployment.md).

nonportable_extensions payloads are not interpreted unless a vendor is named.
With --vendor NAME the entries of a semantic model or a mapping document carrying
that vendor_name go to the vendor's own validator, and so do the entries of each
ontology_mappings semantic_model, with that mapping path on every diagnostic.
The script hands a copy of each data object, and a copy of the object it sits on
without any entries, to the callable the vendor's package registers under the
entry point group ossie.vendor_validators with the vendor token as its name. A
finding the validator marks as a warning is printed and does not fail the file.
Only the entries of the file being validated are handed over, not those of a
document it references. Entries of other vendors are not handed to anyone, and
naming a vendor whose validator is not installed is an error.

With --report a semantic model that passes the schema gets a portability report
after its result: how many fields and metrics have a top-level sql, which
are written in nonportable_dialects entries alone, and how many
nonportable_extensions entries the model holds, where, from which vendors, and
their share of the document, measured in the length of its keys and values.
The report only checks that a portable form is present and does not compare it
with the dialect entries beside it. The result and the exit status are
unchanged.

Usage:
    python validation/validate.py [--schema <schema_file>] [--vendor <name>]... [--report] [--] <file> [<file> ...]
    python validation/validate.py --schema ontology/mapping.json [--ontology-file PATH] [--semantic-model-file PATH] <mapping>
    python validation/validate.py --help
    python validation/validate.py --version
    python validation/validate.py <file> --schema ontology/ontology.json
    python validation/validate.py examples/tpcds_semantic_model.yaml
    uv run --with <package> validation/validate.py --vendor THOUGHTSPOT <file>
    python validation/validate.py --report examples/tpcds_semantic_model.yaml

Every file is validated and reported, including one whose checks fail
unexpectedly; the exit status is non-zero if any of them failed. Put -- before
a file name that starts with a dash. The schema defaults to core-spec/ossie-schema.json in this
repository's layout. When the script is vendored elsewhere, install the Python
SDK (pip install /path/to/ossie/python) for its shared YAML loader and point
OSSIE_SCHEMA or --schema at a copy of the schema. A vendor validator has to be
installed in the environment the script runs in; for a uv run that is
uv run --with <package>.
"""

import contextlib
import copy
import dataclasses
import difflib
import importlib.util
import json
import logging
import math
import os
import re
import stat
import sys
import threading
import traceback
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal, InvalidOperation
from functools import cache
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import unquote, urlsplit

try:
    import yaml
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from referencing import Registry
    from referencing.exceptions import NoSuchResource, Unresolvable
    from referencing.retrieval import to_cached_resource
except ImportError:
    print("Missing dependencies. Install with:")
    print("  pip install pyyaml jsonschema")
    sys.exit(1)

# Use the checkout's loader without importing the SDK's model dependencies.
# A vendored copy of this script uses the installed SDK instead.
_LOADER_PATH = Path(__file__).resolve().parents[1] / "python/src/ossie/_loading.py"
if _LOADER_PATH.is_file():
    _loader_spec = importlib.util.spec_from_file_location("ossie_loading", _LOADER_PATH)
    _loader_module = importlib.util.module_from_spec(_loader_spec)
    _loader_spec.loader.exec_module(_loader_module)
    UniqueKeyLoader = _loader_module.UniqueKeyLoader
    unique_json_object = _loader_module.unique_json_object
else:
    from ossie._loading import UniqueKeyLoader, unique_json_object

try:
    import sqlglot
    from sqlglot import exp
    from sqlglot.dialects.dialect import Dialect
    from sqlglot.errors import ErrorLevel, ParseError, TokenError, UnsupportedError
    from sqlglot.tokens import TokenType

    SQLGLOT_AVAILABLE = True
except ImportError:
    SQLGLOT_AVAILABLE = False

# The minimum the script header declares: the oldest sqlglot the test suite
# passes on. AGG() parses to exp.Agg, which sqlglot ships only from 30.19.0.
# An older sqlglot would raise AttributeError in the checks below, so treat it
# as unavailable and skip them instead.
SQLGLOT_MIN_VERSION = "30.29.0"
SQLGLOT_TOO_OLD = SQLGLOT_AVAILABLE and not hasattr(exp, "Agg")
if SQLGLOT_TOO_OLD:
    SQLGLOT_AVAILABLE = False

# The language the portable `sql` form is written in; the only one this
# specification defines. It is not a dialect token: a nonportable_dialects
# entry that uses it is opaque like any other (see Expression.opaque).
PORTABLE_DIALECT = "OSSIE_SQL_2026"

# Ossie dialects sqlglot can parse, each mapped to the sqlglot dialect to parse it
# as. None is sqlglot's default (ANSI) dialect. PORTABLE_DIALECT stands for the
# top-level `sql`; the other keys are tokens of extensions/nonportable_dialects.md.
SQLGLOT_DIALECTS = {
    "ANSI_SQL": None,
    PORTABLE_DIALECT: None,
    "SNOWFLAKE": "snowflake",
    "DATABRICKS": "databricks",
    "BIGQUERY": "bigquery",
    "TRINO": "trino",
    "CLICKHOUSE": "clickhouse",
    "POSTGRES": "postgres",
    "REDSHIFT": "redshift",
    "DUCKDB": "duckdb",
}

# Known non-SQL dialects: sqlglot cannot parse them, so their expressions are
# carried but not validated.
NON_SQL_DIALECTS = {
    "MDX",
    "TABLEAU",
    "MAQL",
    "SIGMA",
    "THOUGHTSPOT",
    "DAX",
    "HOLISTICS_AQL",
    "SPARQL",
    "PYICEBERG",
    "OMNI",
    "QLIK_EXPRESSION",
}

# Every dialect token this validator knows, for close-match suggestions on a typo.
KNOWN_DIALECTS = (*(d for d in SQLGLOT_DIALECTS if d != PORTABLE_DIALECT), *NON_SQL_DIALECTS)


# Counts how deeply the calling thread is inside a sqlglot probe; read by the
# filter below. Thread-local rather than a logger level, because a level is
# shared by the whole process: two threads probing at once restore each other's
# level, leaving sqlglot quiet for good, and a host application's own sqlglot
# calls fall silent for as long as any probe is running.
_sqlglot_probe = threading.local()


class _SqlglotProbeFilter(logging.Filter):
    """Holds back sqlglot's warnings for whichever thread is probing a string.

    Reading one expression means trying several parses and keeping whichever
    succeeds: bare, wrapped as `SELECT {expr}`, and with a keyword-named first
    token quoted. sqlglot logs a warning every time a parse falls back to
    `Command`, so the attempts that are discarded announce that `drop * 2`
    "contains unsupported syntax" -- an expression this validator goes on to
    accept as a column named `drop`. A document that passes printed eight such
    lines on stderr before this.

    Only the probing thread is held back, and only while it probes: anything
    else sqlglot logs, here or in another thread, is left alone. A failure it
    logs at ERROR is kept either way, since that is a real one to report. The
    findings are never affected, as every one of them reaches the caller as a
    returned error rather than through logging.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.ERROR:
            return True
        return not getattr(_sqlglot_probe, "depth", 0)


if SQLGLOT_AVAILABLE:
    # Attached once, and inert outside a probe, so importing this module does
    # not change what sqlglot logs for whoever imported it.
    logging.getLogger("sqlglot").addFilter(_SqlglotProbeFilter())


@contextlib.contextmanager
def _quiet_sqlglot():
    """Mark this thread as probing, so the filter above holds its warnings back.

    Counted rather than set, so a probe that calls another leaves the thread
    probing until the outermost one ends. The object doubles as a decorator,
    and recreates itself per call.
    """
    depth = getattr(_sqlglot_probe, "depth", 0)
    _sqlglot_probe.depth = depth + 1
    try:
        yield
    finally:
        _sqlglot_probe.depth = depth


# Named sqlglot statement classes, not module paths: Drop is not a subclass of
# DDL, Grant/Revoke/Analyze live under expressions.query, and CI installs
# sqlglot unpinned. getattr skips names a given sqlglot version does not ship.
# Select / Union / Subquery are not listed: wrapping a failed parse as
# SELECT {expr} depends on parse_one accepting a SELECT. A query is rejected in
# OSSIE_SQL_2026 by query_shape_error instead (core-spec/expression_language.md,
# Not Supported in Expressions). Command is sqlglot's fallback for SHOW /
# EXPLAIN / CALL.
_SQL_STATEMENT_CLASS_NAMES = (
    "Drop",
    "Delete",
    "Insert",
    "Update",
    "Create",
    "Alter",
    "Set",
    "Use",
    "Transaction",
    "Commit",
    "Rollback",
    "Merge",
    "Grant",
    "Revoke",
    "Analyze",
    "TruncateTable",
    "Command",
    "Describe",
    "Comment",
    "Pragma",
    "Copy",
    "Show",
    "Undrop",
    "Refresh",
    "Cache",
    "Uncache",
    "Kill",
    "LoadData",
    "Declare",
    "Export",
    "Put",
    "Get",
    "ListStage",
    "Detach",
    "Attach",
    "Install",
    "Summarize",
)
_SQL_STATEMENT_TYPES: tuple[type, ...] = (
    tuple(cls for name in _SQL_STATEMENT_CLASS_NAMES if (cls := getattr(exp, name, None)) is not None)
    if SQLGLOT_AVAILABLE
    else ()
)


def _human_sql_kind(node: object) -> str:
    """Turn TruncateTable into TRUNCATE TABLE for the diagnostic."""
    name = type(node).__name__
    pieces: list[str] = []
    for i, char in enumerate(name):
        if i and char.isupper():
            pieces.append(" ")
        pieces.append(char)
    return "".join(pieces).upper()


def sql_statement_kind(node: object) -> str | None:
    """Label a sqlglot root that is a SQL statement, not an expression.

    Field and metric values are SQL expressions (spec.md Fields / Metrics).
    parse_one accepts DROP TABLE t as one statement, so a statement-count
    check is not enough. Returns None for value expressions and for Query
    roots (SELECT / subquery); query_shape_error reports those in
    OSSIE_SQL_2026.
    """
    if not _SQL_STATEMENT_TYPES:
        return None
    if isinstance(node, _SQL_STATEMENT_TYPES):
        return _human_sql_kind(node)
    return None


def _single_identifier_text(sql: str, dialect: object) -> str | None:
    """Name of a one-token identifier, else None.

    parse_one("commit") is a Commit statement, so the kind check would reject
    a field whose expression is that column. COMMIT WORK is two tokens and
    stays a statement. A token with whitespace (BigQuery BEGIN TRANSACTION)
    is not an unquoted identifier. Trailing semicolons match amount; comments
    are already stripped by tokenize.
    """
    if not SQLGLOT_AVAILABLE:
        return None
    try:
        tokens = sqlglot.tokenize(sql, dialect=dialect)
    except (TokenError, RecursionError):
        return None
    names = [tok for tok in tokens if tok.token_type is not TokenType.SEMICOLON]
    if len(names) != 1:
        return None
    text = names[0].text
    if not text or any(ch.isspace() for ch in text) or not (text[0].isalpha() or text[0] == "_"):
        return None
    return text


def _is_bare_projection(tree: object) -> bool:
    """`SELECT {expr}` parsed to one unaliased projection and nothing else."""
    if not SQLGLOT_AVAILABLE or not isinstance(tree, exp.Select):
        return False
    if len(tree.expressions) != 1 or isinstance(tree.expressions[0], exp.Alias):
        return False
    if any(value for key, value in tree.args.items() if key != "expressions"):
        return False
    # BigQuery tokenizes BEGIN TRANSACTION as one identifier; wrap would
    # otherwise keep it as a column named "BEGIN TRANSACTION".
    return not any(
        not ident.args.get("quoted") and any(ch.isspace() for ch in ident.name) for ident in tree.find_all(exp.Identifier)
    )


def _expression_with_first_token_quoted(sql: str, dialect: object) -> object | None:
    """Reparse with the first token quoted so `drop * 2` is a column expression.

    sqlglot falls back to Command for a keyword-named column in a larger
    expression, and `SELECT drop * 2` is a syntax error. Quote only a
    single-word token so a dialect that tokenizes BEGIN TRANSACTION as one
    token does not turn the statement into an identifier. Accept the tree
    only when it is one statement whose root is not a statement type, an
    Alias, or a Query.
    """
    if not SQLGLOT_AVAILABLE:
        return None
    try:
        tokens = sqlglot.tokenize(sql, dialect=dialect)
    except (TokenError, RecursionError):
        return None
    names = [tok for tok in tokens if tok.token_type is not TokenType.SEMICOLON]
    if not names:
        return None
    first = names[0]
    text = first.text
    if not text or any(ch.isspace() for ch in text) or not (text[0].isalpha() or text[0] == "_"):
        return None
    quoted = exp.to_identifier(text, quoted=True).sql(dialect=dialect)
    rewritten = sql[: first.start] + quoted + sql[first.end + 1 :]
    return _reparsed_expression(rewritten, dialect)


def _reparsed_expression(sql: str, dialect: object) -> object | None:
    """Parse an expression rewritten with quoted identifiers, or return None.

    Accept the tree only when it is one statement whose root is not a
    statement type, an Alias, or a Query.
    """
    try:
        statements = _statements(sqlglot.parse(sql, dialect=dialect))
    except (ParseError, TokenError, RecursionError):
        return None
    if len(statements) != 1:
        return None
    tree = statements[0]
    if sql_statement_kind(tree) is not None:
        return None
    if isinstance(tree, (exp.Alias, exp.Query)):
        return None
    return tree


# Words a dialect reads as column names where sqlglot's reader for it only
# reads a keyword. In DuckDB, install and force are unreserved keywords and map
# a column_name keyword (duckdb_keywords()), but sqlglot reads INSTALL and FORCE
# as the start of a statement and MAP as a map literal or type, so SUM(install)
# does not parse. Reserved DuckDB keywords such as summarize and lambda are not
# column names there either, so they are not listed.
_KEYWORD_COLUMNS = {"DUCKDB": frozenset({"install", "force", "map"})}


def _expression_with_keyword_columns_quoted(sql: str, dialect: str, sqlglot_dialect: object) -> object | None:
    """Reparse a failed expression with the dialect's keyword-named columns quoted.

    Only a word written unquoted is quoted, and not when `(` or `{` follows it,
    since map(...) and MAP {...} are a call and a literal. The rewritten text
    is held to the same shape as _expression_with_first_token_quoted.
    """
    words = _KEYWORD_COLUMNS.get(dialect)
    if not words or not SQLGLOT_AVAILABLE:
        return None
    try:
        tokens = sqlglot.tokenize(sql, dialect=sqlglot_dialect)
    except (TokenError, RecursionError):
        return None
    pieces: list[str] = []
    end = 0
    for token, following in zip(tokens, [*tokens[1:], None], strict=True):
        written = sql[token.start : token.end + 1]
        if written != token.text or written.lower() not in words:
            continue
        if following is not None and following.token_type in (TokenType.L_PAREN, TokenType.L_BRACE):
            continue
        pieces += [sql[end : token.start], exp.to_identifier(written, quoted=True).sql(dialect=sqlglot_dialect)]
        end = token.end + 1
    if not pieces:
        return None
    return _reparsed_expression("".join(pieces) + sql[end:], sqlglot_dialect)


# Concepts every ontology includes implicitly (ontology.md, "Built-in concepts")
BUILT_IN_CONCEPT_KINDS = {
    "Any": "EntityType",
    "Boolean": "ValueType",
    "Date": "ValueType",
    "DateTime": "ValueType",
    "Decimal": "ValueType",
    "Float": "ValueType",
    "Integer": "ValueType",
    "String": "ValueType",
}
BUILT_IN_CONCEPTS = set(BUILT_IN_CONCEPT_KINDS)
BUILT_IN_VALUE_TYPES = frozenset(name for name, kind in BUILT_IN_CONCEPT_KINDS.items() if kind == "ValueType")


class ValidationWarning(str):
    """An explicitly nonfatal diagnostic, compatible with existing string callers."""


class _ValidatingLoader(UniqueKeyLoader):
    """Report a scalar SafeLoader cannot build as a YAML error at its position.

    SafeLoader raises ValueError, AttributeError or LookupError, not YAMLError,
    for 2024-02-30 or !!int abc, !!timestamp abc, !!bool abc, !!int ''. The node
    is still in scope here, so the error can name the value, its tag and its line.
    """

    def construct_object(self, node, deep=False):
        try:
            return super().construct_object(node, deep)
        except (ValueError, AttributeError, LookupError) as e:
            tag = node.tag.rsplit(":", 1)[-1]
            raise yaml.constructor.ConstructorError(None, None, f"cannot build {node.value!r} as {tag}", node.start_mark) from e


def load_yaml_named(text: str, name: str):
    """Parse text with _ValidatingLoader, naming the source in any parser mark.

    yaml.load() names a str source "<unicode string>", which drops the path from
    malformed-YAML and duplicate-key diagnostics. Naming the loader restores it
    and keeps the offending line, which PyYAML only records for a str source:
    Reader.get_mark() passes its buffer to the Mark only when the input was not
    a stream, so a named StringIO would name the file but lose the snippet.
    """
    try:
        loader = _ValidatingLoader(text)
    except yaml.reader.ReaderError as e:
        # Reader.__init__ rejects an unprintable character (a NUL decodes as
        # valid UTF-8 and gets this far) before the name below can be set.
        e.name = name
        raise
    loader.name = name
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _reject_json_constant(value: str):
    raise ValueError(f"{value} is not a JSON number")


def _load_document(text: str, path: Path):
    """Read .json files as JSON so exponent numbers reach schema and vendor checks as numbers.

    A leading byte order mark is skipped, as the YAML loader does and RFC 8259 allows.
    """
    if path.suffix.lower() == ".json":
        return json.loads(text.removeprefix("\ufeff"), object_pairs_hook=unique_json_object, parse_constant=_reject_json_constant)
    return load_yaml_named(text, str(path))


# Ossie schemas reference one another by raw GitHub URL or canonical $id.
# Resolve those URLs onto files in this checkout only when a reference needs
# them. The decorator parses and caches each retrieved schema across calls.
_REPO_ROOT = Path(__file__).parent.parent.resolve()
_SCHEMA_BASES = (
    "https://raw.githubusercontent.com/apache/ossie/main/",
    "https://github.com/apache/ossie/",
)


@to_cached_resource()
def _retrieve_local_schema(uri: str) -> str:
    """Read a referenced Ossie schema from this checkout."""
    for base in _SCHEMA_BASES:
        if uri.startswith(base):
            path = (_REPO_ROOT / uri[len(base) :]).resolve()
            if path.is_relative_to(_REPO_ROOT):
                return path.read_text(encoding="utf-8")
            break
    raise NoSuchResource(ref=uri)


_SCHEMA_REGISTRY = Registry(retrieve=_retrieve_local_schema)


def validate_schema(data: object, schema: dict) -> list[str]:
    """Validate against JSON Schema, resolving Ossie schema references locally."""
    validator = Draft202012Validator(schema, registry=_SCHEMA_REGISTRY)
    errors = []
    try:
        for error in validator.iter_errors(data):
            path = " -> ".join(str(p) for p in error.absolute_path) if error.absolute_path else "(root)"
            errors.append(f"[Schema] {path}: {error.message}")
    except Unresolvable as error:
        errors.append(f"[Schema] Cannot resolve schema reference: {error.ref}")
    return errors


# Lists the core schema uses to nest objects that carry nonportable_extensions.
# data itself is not walked for more extensions: a vendor payload may use any
# key, including a core name, and portable checks do not interpret it.
_EXTENSION_CONTAINERS = ("datasets", "fields", "metrics", "relationships")


def validate_extension_data(data: object) -> list[str]:
    """Reject values under nonportable_extensions data that JSON cannot represent.

    ``data`` is typed only as object. JSON Schema accepts that object when a
    value inside it is a date, a timestamp, or a non-finite float, because the
    loader has already built those and the schema does not describe keys under
    data. Those values are schema errors, at the same level as a ``data`` value
    that is not an object.

    The check is vendor-agnostic. It does not read the payload for portable
    meaning. It does not catch a scalar YAML retyped into a JSON boolean or
    integer (``yes``, ``NO``, ``true``, ``false``, ``010``, ``1e3``).
    """
    errors: list[str] = []
    walked: set[int] = set()
    _collect_extension_data(data, "", errors, walked)
    if isinstance(data, dict):
        mappings = data.get("ontology_mappings")
        if isinstance(mappings, list):
            for index, mapping in enumerate(mappings):
                if not isinstance(mapping, dict):
                    continue
                _collect_extension_data(
                    mapping.get("semantic_model"),
                    f"ontology_mappings -> {index} -> semantic_model",
                    errors,
                    walked,
                )
    return errors


def validate_ai_context_data(data: object) -> list[str]:
    """Reject non-finite floats under ``ai_context``.

    Free-form extras make JSON Schema accept ``.inf`` / ``.nan`` that PyYAML
    loaded. The SDK rejects them; dates and other YAML types under extras stay
    allowed.
    """
    errors: list[str] = []
    walked: set[int] = set()
    _collect_ai_context_data(data, "", errors, walked)
    if isinstance(data, dict):
        mappings = data.get("ontology_mappings")
        if isinstance(mappings, list):
            for index, mapping in enumerate(mappings):
                if not isinstance(mapping, dict):
                    continue
                _collect_ai_context_data(
                    mapping.get("semantic_model"),
                    f"ontology_mappings -> {index} -> semantic_model",
                    errors,
                    walked,
                )
    return errors


def _collect_extension_data(node: object, path: str, errors: list[str], walked: set[int]) -> None:
    """Walk the containers that can carry nonportable_extensions under node.

    walked is the objects this walk has already read, and an object in it is
    skipped. A YAML alias can make a container hold itself, which the schema
    rejects as an extra property but this walk would follow until Python stops
    it. Aliases can also reuse one object at many paths: a chain of anchors
    that each list the previous one twice would be read 2^n times. Skipping
    reports an aliased object once, at the first path that reaches it.
    """
    if not isinstance(node, dict) or id(node) in walked:
        return
    walked.add(id(node))
    prefix = f"{path} -> " if path else ""
    extensions = node.get("nonportable_extensions")
    if isinstance(extensions, list):
        for index, extension in enumerate(extensions):
            if not isinstance(extension, dict):
                continue
            payload = extension.get("data")
            if not isinstance(payload, dict):
                continue
            errors.extend(
                _non_json_value_errors(
                    payload,
                    f"{prefix}nonportable_extensions -> {index} -> data",
                    (),
                    set(),
                )
            )
    for key in _EXTENSION_CONTAINERS:
        children = node.get(key)
        if not isinstance(children, list):
            continue
        for index, child in enumerate(children):
            _collect_extension_data(child, f"{prefix}{key} -> {index}", errors, walked)


def _collect_ai_context_data(node: object, path: str, errors: list[str], walked: set[int]) -> None:
    """Walk the containers that can carry ``ai_context`` under node.

    Same nesting as nonportable_extensions, and walked skips an object already
    read in the same way: it stops a YAML alias cycle and a chain of reused
    anchors.
    """
    if not isinstance(node, dict) or id(node) in walked:
        return
    walked.add(id(node))
    prefix = f"{path} -> " if path else ""
    context = node.get("ai_context")
    if isinstance(context, dict):
        errors.extend(_non_finite_float_errors(context, f"{prefix}ai_context", (), set()))
    for key in _EXTENSION_CONTAINERS:
        children = node.get(key)
        if not isinstance(children, list):
            continue
        for index, child in enumerate(children):
            _collect_ai_context_data(child, f"{prefix}{key} -> {index}", errors, walked)


def _non_finite_float_errors(
    value: object,
    path: str,
    active: tuple[int, ...],
    walked: set[int],
) -> list[str]:
    """Return schema errors for non-finite floats under one ``ai_context`` value."""
    if isinstance(value, float) and not math.isfinite(value):
        return [f"[Schema] {path}: non-finite float is not a JSON value"]
    if not isinstance(value, (dict, list)):
        return []
    identity = id(value)
    if identity in active:
        return [f"[Schema] {path}: cyclic structure is not a JSON value"]
    if identity in walked:
        return []
    walked.add(identity)
    inner = (*active, identity)
    errors: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_path = f"{path} -> {key}" if isinstance(key, str) else f"{path} -> {key!r}"
            errors.extend(_non_finite_float_errors(item, key_path, inner, walked))
    else:
        for index, item in enumerate(value):
            errors.extend(_non_finite_float_errors(item, f"{path} -> {index}", inner, walked))
    return errors


def _non_json_value_errors(
    value: object,
    path: str,
    active: tuple[int, ...],
    walked: set[int],
) -> list[str]:
    """Return schema errors for one value under data, including nested values.

    ``active`` is the containers on this branch, so a cycle is reported once.
    ``walked`` skips a container already reported, so an anchor reused on a
    sibling is not reported twice.
    """
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return []
    if isinstance(value, int):
        return []
    if isinstance(value, float):
        if math.isfinite(value):
            return []
        return [f"[Schema] {path}: non-finite float is not a JSON value"]
    if isinstance(value, datetime):
        return [f"[Schema] {path}: timestamp is not a JSON value"]
    if isinstance(value, date):
        return [f"[Schema] {path}: date is not a JSON value"]
    if isinstance(value, time):
        return [f"[Schema] {path}: time is not a JSON value"]
    if isinstance(value, list):
        return _non_json_container_errors(value, path, active, walked, False)
    if isinstance(value, dict):
        return _non_json_container_errors(value, path, active, walked, True)
    return [f"[Schema] {path}: {type(value).__name__} is not a JSON value"]


def _non_json_container_errors(
    value: dict | list,
    path: str,
    active: tuple[int, ...],
    walked: set[int],
    mapping: bool,
) -> list[str]:
    identity = id(value)
    if identity in active:
        return [f"[Schema] {path}: cyclic structure is not a JSON value"]
    if identity in walked:
        return []
    walked.add(identity)
    inner = (*active, identity)
    errors: list[str] = []
    if mapping:
        assert isinstance(value, dict)
        for key, item in value.items():
            key_path = f"{path} -> {key}" if isinstance(key, str) else f"{path} -> {key!r}"
            if not isinstance(key, str):
                errors.append(f"[Schema] {key_path}: key is not a string")
            errors.extend(_non_json_value_errors(item, key_path, inner, walked))
    else:
        assert isinstance(value, list)
        for index, item in enumerate(value):
            errors.extend(_non_json_value_errors(item, f"{path} -> {index}", inner, walked))
    return errors


def find_duplicates(items: list[str]) -> list[str]:
    """Return the items that appear more than once, each reported once.

    A name repeated three times is one problem, not two: appending per extra
    occurrence would emit the same message twice and inflate the error count.
    Order follows first appearance, so a document's diagnostics are stable.
    """
    return [item for item, count in Counter(items).items() if count > 1]


def dataset_field_names(dataset: dict) -> frozenset[str]:
    """Case-folded field names declared on a dataset.

    Name Resolution (spec.md) treats primary_key, unique_keys, and relationship
    from_columns/to_columns as field names of that dataset. Comparison is
    case-insensitive. SQL identifiers in expressions use declared_name instead
    (expression_language.md).
    """
    names: list[str] = []
    for field in dataset.get("fields") or []:
        if not isinstance(field, dict):
            continue
        name = field.get("name")
        if isinstance(name, str) and name:
            names.append(name.casefold())
    return frozenset(names)


def undeclared_field_names(used: object, declared: frozenset[str]) -> list[str]:
    """Names in used that are not declared fields, original spelling, first seen."""
    if not isinstance(used, list):
        return []
    seen: set[str] = set()
    missing: list[str] = []
    for name in used:
        # "" is not a declared field. Schema items for these arrays have no
        # minLength, so skipping empty would print Validation PASSED.
        if not isinstance(name, str):
            continue
        folded = name.casefold()
        if folded not in declared and folded not in seen:
            seen.add(folded)
            missing.append(name)
    return missing


def _undeclared_fields_error(prefix: str, where: str, names: list[str], dataset_label: str) -> str:
    listed = ", ".join(repr(n) for n in sorted(names))
    noun = "field" if len(names) == 1 else "fields"
    return f"[Reference] {prefix}: {where} references undeclared {noun} {listed}. {where} must be field names of {dataset_label}."


def validate_unique_names(data: dict) -> list[str]:
    """Validate unique names for datasets, fields, metrics, relationships."""
    if not isinstance(data, dict) or "datasets" not in data:
        return []

    model = data
    errors = []

    model_name = model.get("name", "<unnamed>")

    # Check unique dataset names
    dataset_names = [d.get("name") for d in model.get("datasets", []) if d.get("name")]
    for dup in find_duplicates(dataset_names):
        errors.append(f"[Unique] Duplicate dataset name '{dup}' in model '{model_name}'")

    # Check unique field names within each dataset, and that dataset-scoped
    # metric names do not duplicate one another or collide with a field name of
    # the same dataset: a dataset's fields and dataset-scoped metrics share one
    # namespace.
    for dataset in model.get("datasets", []):
        dataset_name = dataset.get("name", "<unnamed>")
        field_names = [f.get("name") for f in dataset.get("fields", []) if f.get("name")]
        for dup in find_duplicates(field_names):
            errors.append(f"[Unique] Duplicate field name '{dup}' in dataset '{dataset_name}'")

        ds_metric_names = [m.get("name") for m in dataset.get("metrics", []) if m.get("name")]
        for dup in find_duplicates(ds_metric_names):
            errors.append(f"[Unique] Duplicate metric name '{dup}' in dataset '{dataset_name}'")
        for name in sorted(set(field_names) & set(ds_metric_names)):
            errors.append(
                f"[Unique] Name '{name}' in dataset '{dataset_name}' is used by both a field "
                f"and a dataset-scoped metric; a dataset's fields and metrics share one namespace"
            )

    # Check unique metric names
    metric_names = [m.get("name") for m in model.get("metrics", []) if m.get("name")]
    for dup in find_duplicates(metric_names):
        errors.append(f"[Unique] Duplicate metric name '{dup}' in model '{model_name}'")

    # Check unique relationship names
    rel_names = [r.get("name") for r in model.get("relationships", []) if r.get("name")]
    for dup in find_duplicates(rel_names):
        errors.append(f"[Unique] Duplicate relationship name '{dup}' in model '{model_name}'")

    return errors


def _field_by_fold(dataset: dict) -> dict[str, str]:
    """Return the name each of a dataset's fields is known by, keyed by case-folded form.

    Regular identifiers are case insensitive (expression_language.md), so two
    field names differing only in case name one field, and
    validate_field_shadowing compares other expressions against the first
    declared of them. That first spelling is what a key entry names.
    """
    by_fold: dict[str, str] = {}
    for field in as_list(dataset.get("fields")):
        if not isinstance(field, dict):
            continue
        name = field.get("name")
        if isinstance(name, str) and name:
            by_fold.setdefault(name.casefold(), name)
    return by_fold


def _key_identities(key: object, fields: dict[str, str]) -> list[str | None] | None:
    """Return the field each entry of a key declaration names, or None if it names none.

    None for the whole key when an entry is not a string, which already failed
    schema validation. The empty string passes schema validation, since key items
    carry no minLength; it is dropped so the entries around it are still
    compared, and validate_references reports it as naming no declared field.

    Every other entry names the field its case-folded form does, since
    identifiers are case insensitive, or None when the dataset declares no such
    field. An undeclared entry names nothing to compare and validate_references
    reports it, so claiming it repeats another entry would name a field the
    dataset does not have.
    """
    if not isinstance(key, list) or not key:
        return None
    if any(not isinstance(name, str) for name in key):
        return None

    return [fields.get(name.casefold()) for name in key if name]


def validate_key_declarations(data: dict) -> list[str]:
    """Validate that a key names distinct fields and that none is declared twice.

    A key is a set of fields, and an entry names one case-insensitively, so the
    schema's `uniqueItems` on a key reaches only an entry repeated verbatim. A
    key that names one field twice claims a column it does not have, which is an
    error here as it is there.

    Two unique_keys definitions holding the same set of fields are one key
    written twice. That is redundant rather than wrong, so it is a warning, and
    the list of definitions carries no `uniqueItems`: a schema error would stop
    the semantic checks, and the author would lose every reference and SQL
    diagnostic over a document that states nothing untrue. Reordered, recased
    and verbatim repeats are all reported here, by the fields they name.

    A unique key that restates the primary key is left alone. It carries nothing
    new, but DDL commonly declares both and examples/tpcds_semantic_model.yaml
    mirrors that in five of its datasets.

    A dataset that declares two field names differing only in case declares one
    field twice, since identifiers are case insensitive, and a key naming both
    spellings names that field twice. validate_unique_names compares field names
    as written and so does not report the declaration itself; that gap is not
    this check's to close, and it does not make the key's two entries two fields.
    """
    if not isinstance(data, dict) or "datasets" not in data:
        return []

    model = data
    errors = []

    model_name = model.get("name", "<unnamed>")

    for dataset in as_list(model.get("datasets")):
        if not isinstance(dataset, dict):
            continue
        prefix = f"Dataset '{dataset.get('name', '<unnamed>')}' in model '{model_name}'"
        fields = _field_by_fold(dataset)
        unique_keys = as_list(dataset.get("unique_keys"))

        for name, key in [("primary_key", dataset.get("primary_key"))] + [("unique_keys", k) for k in unique_keys]:
            identities = _key_identities(key, fields)
            if identities is None:
                continue
            label = name if name == "primary_key" else f"unique_keys {key}"
            for field in find_duplicates([i for i in identities if i is not None]):
                errors.append(f"[Unique] {prefix}: {label} names field '{field}' more than once")

        first_seen: dict[frozenset[str], int] = {}
        for position, key in enumerate(unique_keys):
            identities = _key_identities(key, fields)
            # Compare only a key whose every entry names a declared field. An
            # empty or undeclared entry is reported by validate_references, and a
            # key already holding one field twice is reported above; letting
            # either stand in would compare a key the document does not declare.
            if identities is None or len(identities) != len(key):
                continue
            if None in identities or find_duplicates(identities):
                continue
            # Compared by position rather than by identity, since a YAML alias
            # makes one list object the value of two definitions, and those two
            # are still a key written twice.
            earlier = first_seen.setdefault(frozenset(identities), position)
            if earlier != position:  # another definition held this set first
                errors.append(
                    ValidationWarning(
                        f"[Unique] Warning: {prefix}: unique_keys {key} declares the "
                        f"same key as unique_keys {unique_keys[earlier]}"
                    )
                )

    return errors


# The sides of a relationship whose fields should cover a declared key, by cardinality.
_ONE_SIDES = {"ManyToOne": ("to",), "OneToMany": ("from",), "OneToOne": ("from", "to")}


def _key_coverage_warning(
    prefix: str, side: str, dataset_name: str, dataset: dict | None, columns: object, missing: list[str]
) -> ValidationWarning | None:
    """Return a warning if a one side's fields cover no declared key of its dataset.

    Coverage (superset of a key) still guarantees that this side matches at
    most one row. primary_key and unique_keys are optional, so skip datasets
    that declare no usable keys. Keys whose names are not fields are not
    usable; columns that already failed the field check are not
    coverage-checked. Shape guards keep semantic checks from crashing on
    documents that already fail schema validation.
    """
    if dataset is None or not isinstance(columns, list) or not columns or missing:
        return None
    declared = dataset_field_names(dataset)
    candidate_keys = [dataset.get("primary_key")] + list(dataset.get("unique_keys") or [])
    declared_keys = []
    for key in candidate_keys:
        if not isinstance(key, list) or not key:
            continue
        folded = [name.casefold() for name in key if isinstance(name, str) and name]
        if len(folded) == len(key) and all(name in declared for name in folded):
            declared_keys.append(set(folded))
    column_set = {name.casefold() for name in columns if isinstance(name, str) and name}
    if declared_keys and not any(key <= column_set for key in declared_keys):
        return ValidationWarning(
            f"[Reference] Warning: {prefix}: {side}_columns {columns} does not cover "
            f"the primary key or a unique key of dataset '{dataset_name}'"
        )
    return None


def validate_references(data: dict) -> list[str]:
    """Validate relationship and key names against declared fields.

    Unknown from/to datasets are errors. from_columns, to_columns, primary_key
    and unique_keys must name fields of those datasets (spec.md Name
    Resolution); missing names are errors. JSON Schema cannot express that.
    Fields on a one side of the cardinality (to for ManyToOne, the default;
    from for OneToMany; both for OneToOne) that do not cover a declared key of
    their dataset are a warning. Coverage uses only keys whose names are
    themselves declared fields, compared case-insensitively.
    """
    if not isinstance(data, dict) or "datasets" not in data:
        return []

    model = data
    errors = []

    model_name = model.get("name", "<unnamed>")
    datasets = {d.get("name"): d for d in model.get("datasets", []) if d.get("name")}

    for dataset in model.get("datasets", []):
        dataset_name = dataset.get("name", "<unnamed>")
        declared = dataset_field_names(dataset)
        prefix = f"Dataset '{dataset_name}' in model '{model_name}'"
        missing_pk = undeclared_field_names(dataset.get("primary_key"), declared)
        if missing_pk:
            errors.append(_undeclared_fields_error(prefix, "primary_key", missing_pk, f"dataset '{dataset_name}'"))
        unique_keys = dataset.get("unique_keys")
        used_uk: list[str] = []
        if isinstance(unique_keys, list):
            for key in unique_keys:
                if isinstance(key, list):
                    used_uk.extend(name for name in key if isinstance(name, str))
        missing_uk = undeclared_field_names(used_uk, declared)
        if missing_uk:
            errors.append(_undeclared_fields_error(prefix, "unique_keys", missing_uk, f"dataset '{dataset_name}'"))

    for rel in model.get("relationships", []):
        rel_name = rel.get("name", "<unnamed>")
        from_ds = rel.get("from")
        to_ds = rel.get("to")
        prefix = f"Relationship '{rel_name}' in model '{model_name}'"

        if from_ds and from_ds not in datasets:
            errors.append(f"[Reference] {prefix} references unknown dataset '{from_ds}'")
        if to_ds and to_ds not in datasets:
            errors.append(f"[Reference] {prefix} references unknown dataset '{to_ds}'")

        from_dataset = datasets.get(from_ds)
        from_columns = rel.get("from_columns")
        missing_from: list[str] = []
        if from_dataset is not None and isinstance(from_columns, list):
            missing_from = undeclared_field_names(from_columns, dataset_field_names(from_dataset))
            if missing_from:
                errors.append(
                    _undeclared_fields_error(
                        prefix,
                        "from_columns",
                        missing_from,
                        f"the from dataset '{from_ds}'",
                    )
                )

        to_dataset = datasets.get(to_ds)
        to_columns = rel.get("to_columns")
        missing_to: list[str] = []
        if to_dataset is not None and isinstance(to_columns, list):
            missing_to = undeclared_field_names(to_columns, dataset_field_names(to_dataset))
            if missing_to:
                errors.append(
                    _undeclared_fields_error(
                        prefix,
                        "to_columns",
                        missing_to,
                        f"the to dataset '{to_ds}'",
                    )
                )

        # An unknown or non-string cardinality already failed schema validation,
        # so it is skipped.
        cardinality = rel.get("cardinality", "ManyToOne")
        one_sides = _ONE_SIDES.get(cardinality, ()) if isinstance(cardinality, str) else ()
        sides = {
            "from": (from_ds, from_dataset, from_columns, missing_from),
            "to": (to_ds, to_dataset, to_columns, missing_to),
        }
        for side in one_sides:
            warning = _key_coverage_warning(prefix, side, *sides[side])
            if warning is not None:
                errors.append(warning)

    return errors


def validate_relationship_column_arity(data: dict) -> list[str]:
    """Validate that from_columns and to_columns have the same length.

    The spec requires the two arrays to correspond positionally, so their
    lengths must match. JSON Schema cannot express this, so it is checked here.
    """
    if not isinstance(data, dict) or "datasets" not in data:
        return []

    model = data
    errors = []

    model_name = model.get("name", "<unnamed>")

    for rel in model.get("relationships", []):
        rel_name = rel.get("name", "<unnamed>")
        from_columns = rel.get("from_columns")
        to_columns = rel.get("to_columns")

        # Skip anything that already failed schema validation.
        if not isinstance(from_columns, list) or not isinstance(to_columns, list):
            continue

        if len(from_columns) != len(to_columns):
            errors.append(
                f"[Arity] Relationship '{rel_name}' in model '{model_name}': "
                f"from_columns ({len(from_columns)}) and "
                f"to_columns ({len(to_columns)}) must have the same number of columns"
            )

    return errors


def _uses_ossie_quoting(dialect: str) -> bool:
    """Return whether a dialect uses the OSSIE_SQL_2026 quoting table.

    The quoting table in expression_language.md is for OSSIE_SQL_2026;
    quoted versus unquoted comparison is DB specific in other dialects.
    """
    return dialect == PORTABLE_DIALECT


def _sql_ident(part, dialect: str = PORTABLE_DIALECT) -> str:
    """Return the comparison key of one parsed identifier.

    OSSIE_SQL_2026 follows expression_language.md: a quoted identifier as
    written, a regular one upper-cased. Other dialects compare case-insensitively.
    """
    name = getattr(part, "name", None)
    if not isinstance(name, str):
        return ""
    if _uses_ossie_quoting(dialect):
        if SQLGLOT_AVAILABLE and isinstance(part, exp.Identifier):
            return normalized_identifier(part)
        return name.upper()
    return name.casefold()


def _declared_key(name: str, dialect: str = PORTABLE_DIALECT) -> str:
    """Return a YAML name as SQL identifiers in this dialect compare it."""
    return declared_name(name) if _uses_ossie_quoting(dialect) else name.casefold()


def _column_idents(column) -> list:
    """Return the Identifier parts of a column reference."""
    if not SQLGLOT_AVAILABLE:
        return []
    return [part for part in column.parts if isinstance(part, exp.Identifier)]


def _ident_written(part, dialect: str | None = None) -> str:
    """Return one identifier as written, quotes included.

    dialect is the Ossie dialect the identifier was parsed in, so a quoted
    identifier keeps that dialect's quotes (BigQuery's backticks, for one).
    Without it the identifier is rendered in sqlglot's default dialect.
    """
    if not hasattr(part, "sql"):
        return getattr(part, "name", "") or ""
    return part.sql(dialect=SQLGLOT_DIALECTS.get(dialect)) if dialect else part.sql()


def _column_written(column) -> str:
    """Return the column as written, quotes included."""
    idents = _column_idents(column)
    return ".".join(_ident_written(part) for part in idents) if idents else str(column)


def _declared_member_names(members: object, dialect: str = PORTABLE_DIALECT) -> set[str]:
    """Return YAML names of fields or metrics, as this dialect compares them."""
    names: set[str] = set()
    for member in as_list(members):
        if not isinstance(member, dict):
            continue
        name = member.get("name")
        if isinstance(name, str) and name:
            names.add(_declared_key(name, dialect))
    return names


def _expression_field_names(dataset: dict, dialect: str = PORTABLE_DIALECT) -> frozenset[str]:
    """Return the enclosing dataset's field names as SQL identifiers compare them.

    YAML key and relationship lists still use dataset_field_names (casefold).
    """
    if SQLGLOT_AVAILABLE:
        return frozenset(_declared_member_names(dataset.get("fields"), dialect))
    return dataset_field_names(dataset)


def declared_fields(model: dict, dialect: str = PORTABLE_DIALECT) -> dict[str, set[str]]:
    """Return the declared names of the fields each dataset declares.

    Names are keyed by dataset name as this dialect compares them
    (expression_language.md). A dataset without a fields list declares none:
    model-level constructs do not reach through a dataset to its source
    (spec.md, Name Resolution). YAML key and relationship lists still use
    dataset_field_names (casefold).
    """
    fields: dict[str, set[str]] = {}
    for d in as_list(model.get("datasets")):
        if not isinstance(d, dict) or not isinstance(d.get("name"), str):
            continue
        # Datasets whose names differ only by case pool their fields rather
        # than hide each other's: regular identifiers upper-case to one key.
        fields.setdefault(_declared_key(d["name"], dialect), set()).update(_declared_member_names(d.get("fields"), dialect))
    return fields


# Date functions some parser leaves untyped; their first argument is the unit.
# DATE_ADD, DATEDIFF, DATE_DIFF and TIMESTAMPDIFF always parse to typed nodes.
# PGDATE_PART is Redshift's name for DATE_PART.
DATE_PART_FUNCTIONS = {"DATEADD", "DATE_PART", "DATEPART", "PGDATE_PART", "TIMESTAMPADD"}

# Typed date functions whose unit the default parser does not know: it keeps
# the written unit in `this` and puts the last argument in `unit`.
UNIT_SLOT_FUNCTIONS = (exp.DateAdd, exp.DateDiff, exp.TimestampDiff) if SQLGLOT_AVAILABLE else ()


def is_date_part_name(name: str) -> bool:
    """Whether a name is a date part or one of its aliases (day, dd, days, ...)."""
    parts = Dialect.DATE_PART_MAPPING
    return name.upper() in parts or name.upper() in parts.values()


if SQLGLOT_AVAILABLE:

    def _datediff(args):
        # The default reader expects (end, start, unit). Once it builds a
        # DateDiff it has already folded a bare end column into an uppercase
        # unit, losing quotes and making q look like a date part.
        if len(args) == 3:
            part, start, end = args
            if isinstance(part, exp.Column) and not part.table and is_date_part_name(part.name):
                return exp.DateDiff(this=end, expression=start, unit=part)
        call = exp.DateDiff.from_arg_list(args)
        # SQLGlot accepts additional slots and also builds DateDiff for
        # DATE_DIFF. Mark only DATEDIFF here, before that distinction is lost.
        if len(args) != 3:
            call.meta["invalid_datediff_arity"] = True
        return call

    class _ExpressionParser(Dialect.parser_class):
        FUNCTIONS = {**Dialect.parser_class.FUNCTIONS, "DATEDIFF": _datediff}

    # Keep sqlglot's shared parser and the vendor readers unchanged.
    _EXPRESSION_DIALECT = Dialect()
    _EXPRESSION_DIALECT.parser_class = _ExpressionParser


def uses_default_parser(dialect: str) -> bool:
    """Return whether sqlglot reads this dialect with its default parser.

    The default parser does not know the unit of DATE_DIFF, DATE_ADD or
    TIMESTAMPDIFF. `dialect` is one of SQLGLOT_DIALECTS: the checks parse no
    other.
    """
    return SQLGLOT_DIALECTS[dialect] is None


def is_date_part(column, dialect: str) -> bool:
    """Whether a bare name is the unit argument of a date function.

    Only the unit position counts, since the alias table also holds short
    names such as q, w and ms that are ordinary column names elsewhere. A
    parser that knows the function reads the unit into ``unit`` and the date
    arguments into ``this`` and ``expression``; the default parser does not
    know the unit of DATE_DIFF or DATE_ADD, so it leaves the written unit as the
    column in ``this`` and reads the last argument as ``unit`` instead. The two
    are told apart by whether ``unit`` names a date part; when the last
    argument is itself named like one, the two readings cannot be told apart
    and the column in ``this`` is reported. Functions the parser leaves
    anonymous carry the unit as their first argument. DATE_TRUNC and its kin
    never parse the unit as a column. Under a dialect sqlglot parses with its
    own parser, a column in ``this`` is a column.
    """
    parent = column.parent
    if column.table or not is_date_part_name(column.name):
        return False
    if isinstance(parent, UNIT_SLOT_FUNCTIONS) and uses_default_parser(dialect):
        unit = parent.args.get("unit")
        unit_consumed = isinstance(unit, exp.Var) and is_date_part_name(unit.name)
        return column.arg_key == "this" and unit is not None and not unit_consumed
    if isinstance(parent, exp.Anonymous) and parent.name.upper() in DATE_PART_FUNCTIONS:
        return bool(parent.expressions) and parent.expressions[0] is column
    # Redshift's PGDATE_PART parses to a typed exp.Extract (its date_part arg is
    # set), not an Anonymous, under sqlglot's own Redshift parser. The unit is the
    # node's `this` argument; the date expression is `expression`.
    if dialect == "REDSHIFT" and isinstance(parent, exp.Extract) and parent.args.get("date_part"):
        return column.arg_key == "this"
    return False


def _is_comprehension_variable(column) -> bool:
    """Return whether a column names a variable of an enclosing list comprehension.

    sqlglot reads DuckDB's `[t FOR t IN tags IF t <> '']` with `t` as a column
    in the body and the condition, while the variable itself (and an index
    variable, `FOR t, i IN tags`) is an identifier. Only the iterator, `tags`,
    is read in the scope around the comprehension, so a column inside it is
    matched against the comprehensions further out.
    """
    if column.table:
        return False
    name = column.name.casefold()
    child, parent = column, column.parent
    while parent is not None:
        if isinstance(parent, exp.Comprehension) and child is not parent.args.get("iterator"):
            for variable in (parent.args.get("expression"), parent.args.get("position")):
                if isinstance(variable, exp.Identifier) and variable.name.casefold() == name:
                    return True
        child, parent = parent, parent.parent
    return False


def iter_columns(tree, dialect: str) -> Iterator["exp.Column"]:
    """Yield the column references of a parsed expression.

    The reference checks and the scoping check read them the same way: `*`
    references no column, and neither does the unit of a date function.
    The expression parser keeps both dates of a part-first DATEDIFF as
    expressions. For other functions the default parser can put a column
    into the unit slot. Recover its name when unambiguous (see is_date_part).
    The loop variable of a list comprehension is not a column
    either (see _is_comprehension_variable).
    """
    for column in tree.find_all(exp.Column):
        if isinstance(column.this, exp.Star) or is_date_part(column, dialect) or _is_comprehension_variable(column):
            continue
        yield column
    if not uses_default_parser(dialect):
        return
    for node in tree.find_all(*UNIT_SLOT_FUNCTIONS):
        first, unit = node.this, node.args.get("unit")
        if (
            isinstance(first, exp.Column)
            and not first.table
            and is_date_part_name(first.name)
            and isinstance(unit, exp.Var)
            and not is_date_part_name(unit.name)
            and unit.name.isidentifier()
        ):
            yield exp.column(unit.name)


def declared_dataset_metrics(model: dict, dialect: str = PORTABLE_DIALECT) -> dict[str, set[str]]:
    """Return the declared names of the dataset-scoped metrics each dataset declares.

    Names are keyed by dataset name as this dialect compares them.
    """
    metrics: dict[str, set[str]] = {}
    for d in as_list(model.get("datasets")):
        if not isinstance(d, dict) or not isinstance(d.get("name"), str):
            continue
        metrics.setdefault(_declared_key(d["name"], dialect), set()).update(_declared_member_names(d.get("metrics"), dialect))
    return metrics


def validate_metric_references(data: dict) -> list[str]:
    """Report when a metric expression refers to an undeclared reference.

    A valid reference is a declared field written as dataset.field, or a
    dataset-scoped metric evaluated as AGG(dataset.metric) (spec.md, Name
    Resolution and Metric Scoping).

    An unqualified name, another metric outside AGG, a dataset the model does
    not declare or a field the dataset does not is a warning for now. A misused
    AGG call (an argument that is not a single dataset.metric reference, or a
    postfix modifier such as a FILTER or OVER clause) is an error: no model
    written before AGG was allowed can contain one. Dialects sqlglot cannot
    parse are skipped and an expression that does not parse is left to the SQL
    check.
    """
    if not SQLGLOT_AVAILABLE or not isinstance(data, dict) or "datasets" not in data:
        return []
    model_name = data.get("name", "<unnamed>")
    metrics = [m for m in as_list(data.get("metrics")) if isinstance(m, dict)]
    maps: dict[str, tuple] = {}

    def maps_for(dialect: str):
        if dialect not in maps:
            fields = declared_fields(data, dialect)
            dataset_metrics = declared_dataset_metrics(data, dialect)
            field_names = set().union(*fields.values()) if fields else set()
            declared_metrics = {_declared_key(m["name"], dialect): m["name"] for m in metrics if isinstance(m.get("name"), str)}
            maps[dialect] = (fields, dataset_metrics, field_names, declared_metrics)
        return maps[dialect]

    findings = []

    for metric in metrics:
        metric_name = metric.get("name", "<unnamed>")
        for expression in read_expressions(metric, "model_metric"):
            context = expression.context(model_name)
            tree = parse_tree(expression.text, expression.dialect, context)
            if tree is None:
                continue
            dialect = expression.dialect
            fields, dataset_metrics, field_names, declared_metrics = maps_for(dialect)
            own_name = _declared_key(metric_name, dialect) if isinstance(metric.get("name"), str) else None
            # A bare name that is another metric, and not also a field or this
            # metric itself, was most likely meant as that metric.
            other_metrics = {key: name for key, name in declared_metrics.items() if key not in field_names and key != own_name}
            # AGG is defined only for OSSIE_SQL_2026; other dialects are read as
            # before. In OSSIE_SQL_2026, the argument of each AGG call is checked
            # here, so the column loop below skips every column inside it.
            portable = _uses_ossie_quoting(dialect)
            agg_arguments = set()
            for call in tree.find_all(exp.Agg) if portable else ():
                arg = call.this
                if arg is not None:
                    agg_arguments.update(id(c) for c in arg.find_all(exp.Column))
                message = agg_argument_problem(arg, fields, dataset_metrics, declared_metrics)
                if message is None and (modifier := agg_call_modifier(call)):
                    message = f"AGG({arg.sql()}) has {modifier}; AGG does not take one"
                if message:
                    findings.append(f"[Reference] {context}: {message}")
            seen = set()
            for column in iter_columns(tree, dialect):
                if id(column) in agg_arguments:
                    continue
                idents = _column_idents(column)
                key = tuple(_sql_ident(part, dialect) for part in idents)
                if key in seen:
                    continue
                seen.add(key)
                written = _column_written(column)
                name = key[-1] if key else ""
                table = key[-2] if len(key) >= 2 else ""
                dataset_label = _ident_written(idents[0]) if idents else column.table
                if column.db or len(key) > 2:
                    message = f"'{written}' has more than two parts; metric expressions refer to fields as dataset.field"
                elif not table and name in other_metrics:
                    message = (
                        f"'{written}' names the metric '{other_metrics[name]}'; metric expressions cannot refer to other metrics"
                    )
                elif not table:
                    message = f"'{written}' is not qualified; metric expressions refer to fields as dataset.field"
                elif table not in fields:
                    message = f"'{written}' references unknown dataset '{dataset_label}'"
                elif portable and name not in fields[table] and name in dataset_metrics.get(table, set()):
                    message = f"'{written}' names a dataset-scoped metric; write AGG({written}) to evaluate it"
                elif name not in fields[table]:
                    message = f"'{written}' is not a declared field of dataset '{dataset_label}'"
                else:
                    continue
                findings.append(ValidationWarning(f"[Reference] Warning: {context}: {message}"))
    return findings


def agg_argument_problem(
    arg,
    fields: dict[str, set[str]],
    dataset_metrics: dict[str, set[str]],
    model_metrics: dict[str, str],
) -> str | None:
    """Report why an AGG argument is not a single dataset.metric reference.

    The reference must name a dataset-scoped metric; return None when it does.
    """
    expected = "AGG takes a single dataset.metric reference to a dataset-scoped metric"
    if not isinstance(arg, exp.Column) or isinstance(arg.this, exp.Star) or arg.db:
        return f"AGG({arg.sql() if arg else ''}): {expected}"
    idents = _column_idents(arg)
    key = tuple(_sql_ident(part) for part in idents)
    name = key[-1] if key else ""
    table = key[-2] if len(key) >= 2 else ""
    written = _column_written(arg)
    metric_label = _ident_written(idents[-1]) if idents else arg.name
    dataset_label = _ident_written(idents[0]) if idents else arg.table
    if not table:
        if name in model_metrics:
            return f"AGG({written}) names the model-scoped metric '{model_metrics[name]}'; {expected}"
        return f"AGG({written}) is not qualified; {expected}"
    if table not in fields:
        return f"AGG({written}) references unknown dataset '{dataset_label}'"
    if name in dataset_metrics.get(table, set()):
        return None
    if name in fields[table]:
        return f"AGG({written}) names a field, and fields are never measures; {expected}"
    return f"AGG({written}): '{metric_label}' is not a dataset-scoped metric of dataset '{dataset_label}'"


# sqlglot node classes for the postfix modifiers of a function call, each with
# how the construct reads in an error message. sqlglot parses a modifier as a
# node that wraps the call, and AGG takes none of them (see
# agg_call_modifier). Named as strings, like _NON_PORTABLE_NODES, so the module
# still imports when sqlglot does not. _is_windowed lists these too, Window
# aside, but it asks a different question: whether one of them stands between a
# call and a Window. The two lists are deliberately not kept in step, because a
# modifier that AGG may not take is not necessarily one that sqlglot can place
# under a Window.
_AGG_CALL_MODIFIERS = (
    ("Filter", "a FILTER (WHERE ...) clause"),
    ("Window", "an OVER clause"),
    ("IgnoreNulls", "an IGNORE NULLS clause"),
    ("RespectNulls", "a RESPECT NULLS clause"),
    ("WithinGroup", "a WITHIN GROUP (ORDER BY ...) clause"),
)


def agg_call_modifier(call) -> str | None:
    """Name the postfix modifier applied to an AGG call, or None when it has none.

    This version defines two uses of AGG and both are bare calls,
    `AGG(dataset.metric)` and `AGG(source.measure)`; a metric "may call `AGG`
    only in the forms that Measure Evaluation: `AGG` lists"
    (expression_language.md, Reserved Constructs). A modifier makes the call a
    form that section does not list, so each is an error, and this reads the
    rest of a call as agg_argument_problem and source_agg_problem read its
    argument: by the single form the specification gives, not by enumerating
    the ways to depart from it.

    Metric Scoping states the prohibition once per use, and not in the same
    words. Rule 7 says a dataset-scoped metric "MUST NOT call `AGG` in any
    other way", which reaches a modifier directly; rule 6 says a model-scoped
    metric "MUST NOT refer to a metric in any other way", which is about the
    reference rather than the call. Both rules name the `FILTER (WHERE ...)`
    clause outright, so for the model-scoped use the other modifiers rest on
    Reserved Constructs and Measure Evaluation above.

    The specification spells out only `FILTER (WHERE ...)`, because that is the
    clause the aggregation section grants to every other aggregate
    (expression_language.md, Filtered Aggregation), so it is the one a reader
    would expect to carry over. The others each modify an aggregation that AGG
    does not itself perform: `AGG(m)` evaluates the measure `m` over m's own
    input set, wherever the consuming query puts the call
    (relational_semantics.md, Sections 6 and 8.1). `OVER` would redefine that
    input set, and windowing a measure is an engine extension the base
    semantics leave out (Section 5.3); a null treatment or `WITHIN GROUP`
    clause belongs to the aggregate inside the measure's own definition, which
    is written where that measure is defined.

    `WITHIN GROUP`, `FILTER` and `OVER` are the postfix clauses the portable
    grammar gives a function call (grammar/OssieExpression.g4, functionCall),
    so a parser of the language accepts them on AGG as readily as on any other
    call and this rule is the only thing that rejects them there. A null
    treatment clause is in that grammar nowhere, not even as a token, so a
    parser of the language rejects it on any call. sqlglot parses one, and
    attaches a null treatment written among a function's arguments to that
    function's call. `AGG(m IGNORE NULLS)` therefore parses as
    `AGG(m) IGNORE NULLS` does, and both are reported here as an AGG call with
    the clause. In `LAG(AGG(m) IGNORE NULLS) OVER (...)`, the clause is among
    LAG's arguments, so sqlglot attaches it to LAG, and the AGG call is read
    as bare.

    Modifiers stack, as in `AGG(m) IGNORE NULLS OVER ()`, and the innermost one
    is named: the call is wrong until every one of them is gone, so naming one
    keeps a call to a single finding.

    Only the call a modifier applies to is read as modified, which is the one
    in the wrapper's `this`, through any parentheses around it: a modifier on
    `(AGG(m))` modifies that call. A window holds its PARTITION BY list
    directly, so the AGG in `SUM(x) OVER (PARTITION BY AGG(m))` is a child of
    the Window without being the windowed call, and a filter holds its
    predicate the same way, so the AGG in `COUNT(x) FILTER (WHERE AGG(m) > 0)`
    is not the filtered call either. Neither is read as modified. Whether an
    AGG call may stand in such a place is a question of where AGG may appear,
    not of the form of the call, and this function does not answer it.
    """
    node = call
    while isinstance(node.parent, exp.Paren) and node.arg_key == "this":
        node = node.parent
    if node.arg_key != "this":
        return None
    for name, description in _AGG_CALL_MODIFIERS:
        node_cls = getattr(exp, name, None)
        if node_cls is not None and isinstance(node.parent, node_cls):
            return description
    return None


def validate_field_shadowing(data: dict) -> list[str]:
    """Warn when a field expression names another field of the same dataset.

    A bare name in a field expression is a column of the dataset's source
    (spec.md, Name Resolution), so when another field carries that name the
    author may have meant the field. Nothing is reported when that field is
    the same-named column passed through, since both readings then agree, when
    it has no SQL definition the validator can read, or when a field names its
    own column.
    """
    if not SQLGLOT_AVAILABLE or not isinstance(data, dict) or "datasets" not in data:
        return []
    model_name = data.get("name", "<unnamed>")
    warnings = []

    def passes_through(tree, ident: str, dialect: str) -> bool:
        while isinstance(tree, (exp.Paren, exp.Alias)):
            tree = tree.this
        if not isinstance(tree, exp.Column) or tree.table:
            return False
        idents = _column_idents(tree)
        return len(idents) == 1 and _sql_ident(idents[0], dialect) == ident

    for dataset in as_list(data.get("datasets")):
        if not isinstance(dataset, dict):
            continue
        dataset_name = dataset.get("name", "<unnamed>")
        declared = [f for f in as_list(dataset.get("fields")) if isinstance(f, dict) and isinstance(f.get("name"), str)]
        # Of two fields whose names differ only by case, the first declared is
        # the one other expressions are compared against. The key is dialect
        # specific: OSSIE_SQL_2026 uses declared_name, other dialects casefold.
        by_name_for: dict[str, dict[str, dict]] = {}

        def by_name(
            dialect: str,
            cache: dict[str, dict[str, dict]] = by_name_for,
            fields: list[dict] = declared,
        ) -> dict[str, dict]:
            if dialect not in cache:
                keyed: dict[str, dict] = {}
                for f in fields:
                    keyed.setdefault(_declared_key(f["name"], dialect), f)
                cache[dialect] = keyed
            return cache[dialect]

        for field in declared:
            for expression in read_expressions(field, "field", dataset_name):
                context = expression.context(model_name)
                tree = parse_tree(expression.text, expression.dialect, context)
                if tree is None:
                    continue
                dialect = expression.dialect
                keyed = by_name(dialect)
                field_key = _declared_key(field["name"], dialect)
                seen = set()
                for column in iter_columns(tree, dialect):
                    if column.table:
                        continue
                    idents = _column_idents(column)
                    if not idents:
                        continue
                    key = _sql_ident(idents[0], dialect)
                    if key in seen:
                        continue
                    seen.add(key)
                    other = keyed.get(key)
                    if other is None or _declared_key(other["name"], dialect) == field_key:
                        continue
                    definitions = read_expressions(other, "field", dataset_name, expression.dialect) or read_expressions(
                        other, "field", dataset_name
                    )
                    # A definition that does not parse gives nothing to compare.
                    parsed = [
                        (d.text, tree)
                        for d in definitions
                        if (tree := parse_tree(d.text, d.dialect, d.context(model_name))) is not None
                    ]
                    if not parsed or any(passes_through(t, key, dialect) for _, t in parsed):
                        continue
                    written = _column_written(column)
                    warnings.append(
                        ValidationWarning(
                            f"[Reference] Warning: {context}: '{written}' is the source column, not the "
                            f"field '{other['name']}' defined as '{parsed[0][0]}'"
                        )
                    )
    return warnings


def _statements(parsed: list) -> list:
    """Return the statements in a `sqlglot.parse` result.

    `sqlglot.parse` returns one entry per statement, None for an empty one (a
    stray semicolon) and a `Semicolon` node for a comment that follows the last
    semicolon. Neither is a statement, so `amount;`, `amount;;` and
    `amount; -- note` each hold one, and `; -- note` holds none. A semicolon
    inside a string literal or a comment does not split. This is the one copy of
    the rule: the expression check and the dataset source check both count with
    it.
    """
    return [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]


def _sole_statement(tree: object) -> object:
    """Return the statement a `parse_one` result holds when a comment follows it.

    `parse_one` returns `DROP TABLE t; -- note` as a `Block` of the `Drop` and
    the comment's `Semicolon`. That is one statement to `_statements`, so the
    count check passes it, and the checks after it have to read the `Drop`, not
    the `Block` around it. Any other tree is returned as it is.
    """
    if isinstance(tree, exp.Block):
        statements = _statements(tree.expressions)
        if len(statements) == 1:
            return statements[0]
    return tree


@_quiet_sqlglot()
def _parse_sql_expression(expr: str, dialect: str, context: str) -> tuple[object | None, str | None]:
    """Parse a SQL expression once and return its tree and any error.

    The expression is tried bare first (so a field expression like `column_name`
    parses), then wrapped in `SELECT {expr}` for bare column references. The parsed
    sqlglot tree is returned together with a validation error message; each may be
    None. A valid expression yields `(tree, None)`; a syntax, empty,
    multi-statement, Alias-root, or non-expression statement error yields
    `(None, error)`.

    Callers that only surface errors read the error (see `validate_sql_expression`);
    callers that inspect the parsed columns read the tree (see
    `validate_metric_scoping`). Both go through this single parse, so the statement
    handling below and any later parser fix reach both without a second copy.

    sqlglot parses juxtaposition (`price quantity`) and a trailing `AS` as an
    Alias. The wrap and first-token-quoted fallbacks already refuse that shape,
    so a successful bare parse whose root is an Alias is rejected here too, in
    every dialect. `CAST(x AS t)` is Cast, not Alias. Name checks that read
    `parse_tree` then see None and leave the error to the SQL check, so an
    alias identifier such as `no_such_field` is not treated as a column.

    Returns `(None, None)` when there is nothing to parse: sqlglot is unavailable or
    the dialect is one sqlglot cannot parse.
    """
    if not SQLGLOT_AVAILABLE or dialect not in SQLGLOT_DIALECTS:
        return None, None

    sqlglot_dialect = SQLGLOT_DIALECTS[dialect]
    if sqlglot_dialect is None:
        sqlglot_dialect = _EXPRESSION_DIALECT

    def statement_count_error(sql: str) -> str | None:
        """Reject a parseable string that holds more than one statement.

        `parse_one` accepts a statement list and returns one `Block` spanning it,
        so `amount; DROP TABLE t` parses and would otherwise validate as an
        expression. `_statements` says what counts as a statement. Parse failures
        return None; the checks below report those.
        """
        try:
            count = len(_statements(sqlglot.parse(sql, dialect=sqlglot_dialect)))
        except (ParseError, TokenError, RecursionError):
            return None
        if count > 1:
            return f"[SQL] {context}: expected a single expression but found {count} statements"
        return None

    def holds_no_statement(sql: str) -> bool:
        """Check whether there is nothing to validate in a SQL string.

        An empty string, whitespace, a lone comment or only semicolons has
        nothing to validate. Those parse to a list with no statement in it.
        `parse_one` raises on them, and the `SELECT {expr}` retry below would
        then parse a bare `SELECT` and report the expression as valid, so they
        are caught before the retry. Parse failures return False; the retry
        reports those.
        """
        try:
            return not _statements(sqlglot.parse(sql, dialect=sqlglot_dialect))
        except (ParseError, TokenError, RecursionError):
            return False

    def statement_kind_error(node: object) -> str | None:
        """Reject a single parseable unit that is a statement, not an expression.

        The count check above only rejects a list. DROP/DELETE/GRANT parse as
        one statement and would otherwise pass. Kind is isinstance of the
        named statement classes, not sqlglot's file layout. A statement that
        is still a single identifier (commit, begin) is a keyword-named
        column. Command fallbacks such as comment IS NOT NULL may wrap as
        SELECT {expr} and are kept only as a bare one-projection SELECT. If
        the wrap cannot parse (drop * 2), the first token is quoted as an
        identifier and retried.
        """
        kind = sql_statement_kind(node)
        if kind is None:
            return None
        return f"[SQL] {context}: expected an expression, found a {kind} statement"

    def wrapped_select() -> tuple[object | None, str | None]:
        try:
            wrapped = sqlglot.parse_one(f"SELECT {expr}", dialect=sqlglot_dialect)
        except (ParseError, TokenError) as e:
            # Newer sqlglot (seen on 30.39.0) catches its own RecursionError and
            # raises a ParseError from it, so both forms get the one message.
            if isinstance(e.__cause__, RecursionError):
                return None, f"[SQL] {context}: expression is too deeply nested to parse"
            return None, f"[SQL] {context}: {str(e).split(chr(10))[0]}"
        except RecursionError:
            return None, (f"[SQL] {context}: expression is too deeply nested to parse")
        count_error = statement_count_error(f"SELECT {expr}")
        if count_error:
            return None, count_error
        return _sole_statement(wrapped), None

    def accept(node: object) -> tuple[object | None, str | None]:
        if dialect == PORTABLE_DIALECT:
            # A query is named before the constructs inside it, so a subquery
            # holding a `*` or an alias is reported as a subquery, and the
            # checks that read the tree see None rather than its columns.
            shape_error = query_shape_error(node, context)
            if shape_error:
                return None, shape_error
            portable_error = _portable_sql_construct_error(node, context, expr)
            if portable_error:
                return None, portable_error
        else:
            # The other dialects are opaque, but a ')' that sqlglot supplied
            # is missing in each of them. Their own tokenizer reads the
            # quoting, such as a BigQuery `identifier(` or a Snowflake $$(...$$.
            try:
                tokens = sqlglot.tokenize(expr, dialect=sqlglot_dialect)
            except (TokenError, RecursionError):
                tokens = []
            paren_error = _parentheses_error(tokens, context)
            if paren_error:
                return None, paren_error
        return node, None

    try:
        # Try parsing as expression first (for field expressions like "column_name")
        tree = sqlglot.parse_one(expr, dialect=sqlglot_dialect)
    except (ParseError, TokenError, RecursionError):
        # A bare column reference fails to parse alone; retry it wrapped in
        # SELECT below. RecursionError (deeply nested input) is included so the
        # retry reports it instead of crashing, while genuine errors such as a
        # non-string expr raising TypeError still surface.
        if holds_no_statement(expr):
            return None, f"[SQL] {context}: expression is empty"
    else:
        count_error = statement_count_error(expr)
        if count_error:
            return None, count_error
        # One statement followed by a comment is a Block; check the statement.
        tree = _sole_statement(tree)
        kind_error = statement_kind_error(tree)
        if kind_error:
            ident = _single_identifier_text(expr, sqlglot_dialect)
            if ident is not None:
                # fetch wraps as FETCH FIRST ROWS ONLY, so the one-token
                # column still has to bypass wrap.
                return accept(exp.column(ident))
            wrapped, _wrap_error = wrapped_select()
            if wrapped is not None and _is_bare_projection(wrapped):
                return accept(wrapped)
            quoted = _expression_with_first_token_quoted(expr, sqlglot_dialect)
            if quoted is not None:
                return accept(quoted)
            return None, kind_error
        if isinstance(tree, exp.Alias):
            return None, f"[SQL] {context}: expected an expression, found an alias"
        if dialect == PORTABLE_DIALECT and isinstance(tree, exp.Select):
            # The text parsed alone, so the author wrote this SELECT: the
            # wrapper below was not used. Name a clause if it has one; a
            # SELECT with a single projection and no clause is still a
            # SELECT (expression_language.md, Not Supported in Expressions).
            return None, query_shape_error(tree, context) or (
                f"[SQL] {context}: is written as a SELECT; an expression is an "
                f"aggregate or scalar expression over fields, not a query "
                f"(expression_language.md, Not Supported in Expressions)"
            )
        return accept(tree)

    wrapped, wrap_error = wrapped_select()
    if wrap_error:
        rescued = _expression_with_keyword_columns_quoted(expr, dialect, sqlglot_dialect)
        if rescued is not None:
            return accept(rescued)
        return None, wrap_error
    if wrapped is not None and _is_bare_projection(wrapped):
        return accept(wrapped)
    if wrapped is not None and dialect == PORTABLE_DIALECT:
        # The portable dialect has a defined expression language, so say what
        # made the text a query (`SUM(x) FROM t` contains a FROM clause).
        shape_error = query_shape_error(wrapped, context)
        if shape_error:
            return None, shape_error
    return None, f"[SQL] {context}: expected an expression, found a statement"


# Ranking and offset functions of the expression language (expression_language.md,
# Window Functions). The language defines each one only with an OVER clause,
# as in RANK() OVER (...).
WINDOW_FUNCTIONS = frozenset(
    {
        "ROW_NUMBER",
        "RANK",
        "DENSE_RANK",
        "NTILE",
        "PERCENT_RANK",
        "CUME_DIST",
        "LAG",
        "LEAD",
        "FIRST_VALUE",
        "LAST_VALUE",
        "NTH_VALUE",
    }
)


def _function_name(call: object, text: str | None = None) -> str:
    """Return the name of a function call, as `text` spells it when that can be told.

    sqlglot names a call after its class, so VAR_SAMP(x) reads as VARIANCE and
    APPROX_COUNT_DISTINCT(x) as APPROX_DISTINCT. The call's meta holds the
    position of its name token in the string sqlglot parsed, which
    _parse_sql_expression builds from the text as written, as `SELECT {text}`,
    or with the first token quoted: 0, 7 or 2 characters before the name in
    `text`. A slice is used only when it is a name sqlglot reads as the call's
    class, so a position that does not fit falls back to the class's name.
    """
    if isinstance(call, exp.Anonymous):
        return call.name.upper()
    name = call.sql_name()
    start, end = call.meta.get("start"), call.meta.get("end")
    if not isinstance(text, str) or not isinstance(start, int) or not isinstance(end, int):
        return name
    spellings = {spelling.upper() for spelling in type(call).sql_names()}
    for shift in (0, len("SELECT "), len('""')):
        if start >= shift:
            written = text[start - shift : end + 1 - shift].upper()
            if written in spellings:
                return written
    return name


def _is_windowed(call: object) -> bool:
    """Return True when a call is the function of a window.

    sqlglot can put FILTER (WHERE ...), WITHIN GROUP or IGNORE/RESPECT NULLS
    between the call and its Window node. A call in the window's PARTITION BY
    or ORDER BY, or in the argument of the windowed call, is not windowed.
    """
    wrappers = (exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)
    node = call
    while isinstance(node.parent, wrappers) and node.arg_key == "this":
        node = node.parent
    return isinstance(node.parent, exp.Window) and node.arg_key == "this"


# sqlglot node classes for vendor syntax that the OSSIE_SQL_2026 grammar
# (core-spec/grammar/OssieExpression.g4) has no token or rule for, with the
# construct each error names.
_NON_PORTABLE_NODES = (
    ("Limit", "LIMIT inside a function call"),
    ("Placeholder", "a '?' or ':name' parameter"),
    ("Parameter", "an '@name' parameter"),
    ("Escape", "LIKE ... ESCAPE"),
)


def _parentheses_error(tokens: list, context: str) -> str | None:
    """Report an expression whose parentheses do not pair up, in any SQL dialect.

    sqlglot can supply a missing ')' at the end of CAST and other calls, so
    ``CAST(x AS INT`` parses as a complete cast in every dialect it reads,
    although no engine accepts it. *tokens* are the expression's source tokens,
    so a parenthesis in a string, a quoted identifier or a comment is not
    counted.
    """
    depth = 0
    for token in tokens:
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif token.token_type == TokenType.R_PAREN:
            depth -= 1
            if depth < 0:
                break
    if depth:
        return f"[SQL] {context}: parentheses are unbalanced, close each '(' with ')'"
    return None


def _portable_sql_construct_error(tree: object, context: str, text: str | None = None) -> str | None:
    """Reject OSSIE_SQL_2026 constructs sqlglot parses that the language does not.

    compliance/expressions/invalid.txt is the must-reject list for a parser of
    OSSIE_SQL_2026. sqlglot still accepts INTERVAL (Postgres / BigQuery date
    arithmetic; portable date add is DATEADD), an empty IN list, juxtaposition
    parsed as an alias (`a b`, `a IS`), and DISTINCT with no argument. A query
    (a subquery, a set operation, a clause on the root SELECT) is reported by
    `query_shape_error`, which runs first. Vendor dialects are not checked
    here, so a Postgres INTERVAL or BigQuery DATE_ADD(..., INTERVAL ...)
    dialect entry still passes. getattr skips names a given sqlglot version
    does not ship.

    A ranking or offset function without an OVER clause is rejected too, and so
    is a call to METRIC, which expression_language.md reserves for metric
    definition. The grammar reads either as an ordinary function call, since it
    does not know function names, so neither rule is in the parser fixture.

    Vendor syntax the grammar has no token or rule for is rejected as well:
    `x::type` casts, `?` / `:name` / `@name` parameters, `ARRAY[...]`, `[...]`
    and `x[i]` subscripts, `{...}` literals, `LIKE ... ESCAPE`, and a `*` or
    `t.*` outside a function call, so `COUNT(*)` stays valid while a bare `*` or
    `t.*` expression does not. sqlglot parses `x::type` to the same Cast as
    `CAST(x AS type)`, `ARRAY[1]` to the same Array as `ARRAY(1)` and `{...}` to
    the same Struct as `STRUCT(...)`, and the grammar accepts the function-call
    forms as `name(args)`, so `::`, `[` and `{` are found in *text*'s tokens.

    A quoted identifier cannot be empty (expression_language.md, ANSI SQL
    naming). sqlglot parses ``""`` as an identifier whose name is the empty
    string; OssieExpression.g4 QUOTED_IDENTIFIER requires at least one
    character (or an escaped quote).

    Comparisons do not chain (core-spec/grammar/README.md): ``a = b = c`` needs
    parentheses. sqlglot parses that as a comparison of a comparison, and it
    inserts parentheses around ``NULL IS NULL`` in ``FALSE = NULL IS NULL``,
    which DuckDB reads the other way. The check walks the source tokens so
    ``(a != b) = TRUE`` stays valid when sqlglot renders ``<>``, and so
    ``FALSE = NULL IS NULL AND (NULL IS NULL)`` is still chained: later
    parentheses do not cover the first comparison. ``ANY`` / ``EXISTS`` stay
    with the query checks: they are predicates in sqlglot, not chained
    comparisons. An IN list holds value expressions too, so a comparison or an
    AND / OR in it needs its own parentheses, as in ``x IN ((a = b), c)``.

    ``NOT`` binds looser than comparison and arithmetic
    (expression_language.md, Operator Precedence), so it makes a boolean
    expression, which no value slot takes: ``x = NOT a`` is written
    ``x = (NOT a)``. The predicate forms spell their own negation, and sqlglot
    reads ``x IS NOT NULL`` and ``x NOT IN (1, 2)`` as a Not above the
    predicate, not in one of its operands. A slot written as a function call
    takes whole expressions, so it is not a value slot. Two value slots are
    read from the tokens, because sqlglot does not keep them as they were
    written.
    """
    if not SQLGLOT_AVAILABLE or not hasattr(tree, "find_all"):
        return None

    tokens: list = []
    if text is not None:
        try:
            tokens = sqlglot.tokenize(text)
        except (TokenError, RecursionError):
            tokens = []
        token_types = {token.token_type for token in tokens}
        if TokenType.DCOLON in token_types:
            return f"[SQL] {context}: '::' casts are not part of OSSIE_SQL_2026; write CAST(x AS type)"
        if TokenType.L_BRACKET in token_types:
            return f"[SQL] {context}: '[...]' arrays and subscripts are not part of OSSIE_SQL_2026"
        if TokenType.L_BRACE in token_types:
            return f"[SQL] {context}: '{{...}}' literals are not part of OSSIE_SQL_2026"
        paren_error = _parentheses_error(tokens, context)
        if paren_error:
            return paren_error
        ident_tt = getattr(TokenType, "IDENTIFIER", None)
        if ident_tt is not None and any(token.token_type == ident_tt and token.text == "" for token in tokens):
            return f"[SQL] {context}: quoted identifier cannot be empty"

    ident_cls = getattr(exp, "Identifier", None)
    if ident_cls is not None:
        for ident in tree.find_all(ident_cls):
            if ident.args.get("quoted") and ident.this == "":
                return f"[SQL] {context}: quoted identifier cannot be empty"

    # SQLGlot can discard the second number in DECIMAL(10 2, 1), or merge it
    # into the first in DECIMAL(10 .2). Inspect the original arguments of
    # AS type(...) before normalization. SQLGlot splits the grammar's NUMBER
    # .5 into DOT and NUMBER. That form has no second dot, so .5.3 is two numbers.
    for i, token in enumerate(tokens):
        if token.token_type != TokenType.ALIAS or i + 2 >= len(tokens) or tokens[i + 2].token_type != TokenType.L_PAREN:
            continue
        for j in range(i + 3, len(tokens)):
            kind = tokens[j].token_type
            previous = tokens[j - 1].token_type
            if kind == TokenType.COMMA:
                continue
            if kind == TokenType.DOT and j + 1 < len(tokens) and tokens[j + 1].token_type == TokenType.NUMBER:
                adjacent = previous == TokenType.NUMBER
            elif kind == TokenType.NUMBER and previous == TokenType.DOT:
                adjacent = "." in tokens[j].text
            elif kind == TokenType.NUMBER:
                adjacent = previous == TokenType.NUMBER
            else:
                break
            if adjacent:
                return f"[SQL] {context}: missing comma between numeric type parameters"

    for name, construct in _NON_PORTABLE_NODES:
        node_cls = getattr(exp, name, None)
        if node_cls is not None and next(tree.find_all(node_cls), None) is not None:
            return f"[SQL] {context}: {construct} is not part of OSSIE_SQL_2026"

    # The grammar's dataType allows at most precision and scale. SQLGlot
    # parses TRY_CAST, SAFE_CAST and CONVERT(x, type) into a Cast too, with
    # the type in the "to" slot, so the message does not name the syntax.
    for cast in tree.find_all(exp.Cast):
        target = cast.args.get("to")
        if isinstance(target, exp.DataType) and len(target.expressions) > 2:
            return f"[SQL] {context}: a cast target type takes at most two parameters"

    star_cls = getattr(exp, "Star", None)
    if star_cls is not None:
        for star in tree.find_all(star_cls):
            # `t.*` is a Column holding the Star; judge the Column's place.
            node = star.parent if isinstance(star.parent, exp.Column) else star
            if not isinstance(node.parent, exp.Func):
                return f"[SQL] {context}: '*' is only valid as the argument of a function call, as in COUNT(*)"

    # sqlglot can build a complete CASE from "WHEN x > 2 x". Check
    # each branch in the source, keeping nested CASE expressions separate.
    pending_then: list[bool] = []
    for token in tokens:
        kind = token.token_type
        if kind == TokenType.CASE:
            pending_then.append(False)
        elif pending_then:
            if pending_then[-1] and kind in (TokenType.WHEN, TokenType.ELSE, TokenType.END):
                return f"[SQL] {context}: each WHEN needs THEN, as in CASE WHEN a THEN b END"
            if kind == TokenType.WHEN:
                pending_then[-1] = True
            elif kind == TokenType.THEN:
                pending_then[-1] = False
            elif kind == TokenType.END:
                pending_then.pop()

    interval_cls = getattr(exp, "Interval", None)
    if interval_cls is not None and next(tree.find_all(interval_cls), None) is not None:
        return f"[SQL] {context}: INTERVAL is not part of OSSIE_SQL_2026"

    in_cls = getattr(exp, "In", None)
    if in_cls is not None:
        for node in tree.find_all(in_cls):
            # A subquery IN stores the query and has no value list; empty IN ()
            # is the list with no expressions. query_shape_error reports the
            # subquery before this check runs.
            if node.args.get("query") is not None:
                continue
            if not node.args.get("expressions"):
                return f"[SQL] {context}: IN list must contain at least one value"

    # SQLGlot supplies WHERE even for FILTER (predicate). A postfix FILTER
    # follows a closing parenthesis, unlike a function named FILTER.
    for i in range(1, len(tokens) - 2):
        if (
            tokens[i].token_type == TokenType.FILTER
            and tokens[i - 1].token_type == TokenType.R_PAREN
            and tokens[i + 1].token_type == TokenType.L_PAREN
            and tokens[i + 2].token_type != TokenType.WHERE
        ):
            return f"[SQL] {context}: FILTER needs WHERE before the predicate, as in SUM(x) FILTER (WHERE x > 0)"

    # SQLGlot drops missing entries from lists, so inspect the original
    # tokens. Only look before commas: a trailing comma is a separate case.
    for i, token in enumerate(tokens):
        if token.token_type != TokenType.COMMA or i == 0:
            continue
        previous = tokens[i - 1].token_type
        after_distinct = previous == TokenType.DISTINCT and i >= 2 and tokens[i - 2].token_type == TokenType.L_PAREN
        if after_distinct or previous in (TokenType.L_PAREN, TokenType.COMMA, TokenType.PARTITION_BY, TokenType.ORDER_BY):
            return f"[SQL] {context}: missing expression before a comma"

    alias_cls = getattr(exp, "Alias", None)
    if alias_cls is not None and next(tree.find_all(alias_cls), None) is not None:
        return f"[SQL] {context}: expected an expression, found an alias"

    distinct_cls = getattr(exp, "Distinct", None)
    if distinct_cls is not None:
        select_cls = getattr(exp, "Select", None)
        for node in tree.find_all(distinct_cls):
            # SELECT DISTINCT stores an empty Distinct on Select.args["distinct"];
            # query_shape_error reports that as a DISTINCT clause first.
            if select_cls is not None and isinstance(node.parent, select_cls):
                continue
            if node.args.get("this") is None and not node.args.get("expressions"):
                return f"[SQL] {context}: DISTINCT requires an argument"

    # sqlglot drops an empty PARTITION BY, leaving the same window as
    # OVER () or OVER (ORDER BY ...). An omitted clause is valid.
    for keyword, following in zip(tokens, tokens[1:], strict=False):
        if keyword.token_type == TokenType.PARTITION_BY and following.token_type in (TokenType.R_PAREN, TokenType.ORDER_BY):
            return f"[SQL] {context}: PARTITION BY requires at least one expression"

    # The portable frameClause ends at the last bound, even for EXCLUDE NO OTHERS.
    for frame in tree.find_all(exp.WindowSpec):
        if frame.args.get("exclude") is not None:
            return f"[SQL] {context}: EXCLUDE in a window frame is not part of OSSIE_SQL_2026"

    # A window is written inline. An OSSIE_SQL_2026 expression has no WINDOW clause
    # to define a name, so OVER w and OVER (w ...) name nothing (OssieExpression.g4,
    # overClause). sqlglot keeps that name as the Window's alias. AGG takes no OVER
    # clause at all, so an AGG call gets that error: writing the window inline
    # would not fix it.
    agg_wrappers = (exp.Paren, exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)
    for window in tree.find_all(exp.Window):
        if window.args.get("alias") is not None:
            call = window.this
            while isinstance(call, agg_wrappers):
                call = call.this
            if isinstance(call, exp.Agg) and (modifier := agg_call_modifier(call)):
                return f"[SQL] {context}: AGG({call.this.sql()}) has {modifier}; AGG does not take one"
            return (
                f"[SQL] {context}: a named window is not part of OSSIE_SQL_2026; "
                f"write the window inline, as in OVER (PARTITION BY ...)"
            )

    for call in tree.find_all(exp.Func, bfs=False):
        name = _function_name(call)
        # expression_language.md, Metric Definition: METRIC marks an aggregate
        # expression as a measure, which a metrics entry already does, so an
        # expression has nothing to say with it and must not call it. The name
        # is reserved in every capitalization; _function_name upper-cases it.
        # This parse does not know whether the expression is a field or a
        # metric, so the advice covers both. A metric drops the wrapper. A
        # field cannot hold an aggregate, so dropping the wrapper would only
        # trade this error for the field-aggregate one; it moves the
        # aggregation to a metric instead.
        if name == "METRIC":
            return (
                f"[SQL] {context}: METRIC is reserved for metric definition and cannot be called. "
                f"A metrics entry already marks its expression as a measure: in a metric, remove "
                f"the METRIC wrapper, as in SUM(amount) rather than METRIC(SUM(amount)); in a "
                f"field, define the aggregation as a metric instead"
            )
        if name in WINDOW_FUNCTIONS and not _is_windowed(call):
            return f"[SQL] {context}: {name} is a window function and needs an OVER clause"

    # sqlglot can parse an offset without its direction, and CURRENT ROW with
    # one. In frameBound (OssieExpression.g4), CURRENT ROW stands on its own and
    # every other bound needs a direction.
    for frame in tree.find_all(exp.WindowSpec):
        if frame.text("kind").upper() not in ("ROWS", "RANGE"):
            return f"[SQL] {context}: a window frame must use ROWS or RANGE"
        # frameClause (OssieExpression.g4) is ROWS or RANGE with one frameBound,
        # or BETWEEN two. sqlglot also parses a frame with no bound, it reads
        # ROWS BETWEEN 1 PRECEDING and ROWS 1 PRECEDING AND as ROWS 1 PRECEDING,
        # and it reads ROWS 1 PRECEDING AND CURRENT ROW as the BETWEEN frame, so
        # the text decides those.
        if frame.args.get("start") is None or (frame.args.get("end") is None and _frame_between_lacks_a_bound(text)):
            return (
                f"[SQL] {context}: a window frame needs its bounds; write one after ROWS or RANGE, "
                f"as in ROWS UNBOUNDED PRECEDING, or two after BETWEEN, as in ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"
            )
        if frame.args.get("end") is not None and _frame_bounds_lack_between(text):
            return f"[SQL] {context}: two window frame bounds need BETWEEN, as in ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"
        for key in ("start", "end"):
            bound = frame.args.get(key)
            side = frame.args.get(f"{key}_side")
            if bound == "CURRENT ROW":
                if side:
                    return f"[SQL] {context}: CURRENT ROW in a window frame does not take PRECEDING or FOLLOWING"
            elif bound is not None and not side:
                return f"[SQL] {context}: a window frame bound must be CURRENT ROW or end in PRECEDING or FOLLOWING"

    # In the default reader DATEDIFF('day', opened, missing) can hide
    # 'missing' in the unit slot. iter_columns reads it back only when the
    # first argument is a bare date part, so require one word that names a
    # part, then a comma. sqlglot reads a quoted "DATEDIFF" as the same call.
    for i, token in enumerate(tokens):
        if token.token_type not in (TokenType.VAR, TokenType.IDENTIFIER) or token.text.upper() != "DATEDIFF":
            continue
        if i and tokens[i - 1].token_type == TokenType.DOT:
            continue
        if i + 1 >= len(tokens) or tokens[i + 1].token_type != TokenType.L_PAREN:
            continue
        part = tokens[i + 2] if i + 2 < len(tokens) else None
        after = tokens[i + 3] if i + 3 < len(tokens) else None
        if (
            part is None
            or part.token_type != TokenType.VAR
            or not is_date_part_name(part.text)
            or after is None
            or after.token_type != TokenType.COMMA
        ):
            return f"[SQL] {context}: DATEDIFF requires an unquoted date part"

    # sqlglot supplies the separator in "x BETWEEN 1 5". Each predicate,
    # boolean AND and two-bound frame needs its own AND in the source.
    # Counting all three keeps a later conjunction from masking the omission.
    if tokens and tree.find(exp.Between) is not None:
        required = sum(1 for _ in tree.find_all(exp.And, exp.Between))
        required += sum(frame.args.get("end") is not None for frame in tree.find_all(exp.WindowSpec))
        # sqlglot builds exp.And for an unqualified "AND"(a, b) call, which
        # consumes no AND token. Qualified calls stay anonymous functions.
        required -= sum(
            token.token_type == TokenType.IDENTIFIER
            and token.text.upper() == "AND"
            and tokens[i + 1].token_type == TokenType.L_PAREN
            and (i == 0 or tokens[i - 1].token_type != TokenType.DOT)
            for i, token in enumerate(tokens[:-1])
        )
        if sum(token.token_type == TokenType.AND for token in tokens) < required:
            return f"[SQL] {context}: BETWEEN needs AND between its bounds, as in x BETWEEN 1 AND 5"

    if any(call.meta.get("invalid_datediff_arity") for call in tree.find_all(exp.DateDiff)):
        return f"[SQL] {context}: DATEDIFF requires exactly three arguments"

    if _chained_comparison(text):
        return f"[SQL] {context}: comparisons do not chain; parenthesize each comparison, as in (a = b) = c"
    if _boolean_in_in_list(tree):
        return (
            f"[SQL] {context}: an IN list holds values, not boolean expressions; "
            f"parenthesize each one in the list, as in x IN ((a = b), c)"
        )
    if _not_as_value(tree, tokens):
        return f"[SQL] {context}: NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)"

    # SQLGlot supplies IS in "x NOT NULL" and accepts repeated NOT after IS.
    # At the start of an expression, NOT NULL is ordinary prefix negation.
    for i, token in enumerate(tokens):
        if token.token_type != TokenType.NULL or not i or tokens[i - 1].token_type != TokenType.NOT:
            continue
        start = i - 1
        while start and tokens[start - 1].token_type == TokenType.NOT:
            start -= 1
        if not start:
            continue
        previous = tokens[start - 1].token_type
        if previous == TokenType.IS and i == start + 1:
            continue
        if previous not in (
            TokenType.L_PAREN,
            TokenType.COMMA,
            TokenType.AND,
            TokenType.OR,
            TokenType.CASE,
            TokenType.WHEN,
            TokenType.THEN,
            TokenType.ELSE,
            TokenType.DISTINCT,
            TokenType.WHERE,
            TokenType.ORDER_BY,
            TokenType.PARTITION_BY,
            TokenType.FROM,
            TokenType.IN,
        ):
            return f"[SQL] {context}: write IS NULL or IS NOT NULL for a NULL predicate"

    return None


# Grammar predicates whose operands are value expressions, so nesting one
# inside another, or using one as an IN list value, needs parentheses
# (core-spec/grammar/README.md). sqlglot's Predicate also covers ANY / ALL /
# EXISTS, which are query-shaped.
_CHAINABLE_PREDICATE_NAMES = (
    "EQ",
    "NEQ",
    "LT",
    "LTE",
    "GT",
    "GTE",
    "NullSafeEQ",
    "NullSafeNEQ",
    "Between",
    "In",
    "Like",
    "ILike",
    "Is",
)
_PREDICATE_TOKEN_NAMES = (
    "EQ",
    "NEQ",
    "LT",
    "LTE",
    "GT",
    "GTE",
    "LIKE",
    "ILIKE",
    "IN",
    "BETWEEN",
    "IS",
)


def _node_types(names: tuple[str, ...]) -> tuple[type, ...]:
    return tuple(cls for name in names if (cls := getattr(exp, name, None)) is not None)


def _token_types(names: tuple[str, ...]) -> frozenset:
    return frozenset(tt for name in names if (tt := getattr(TokenType, name, None)) is not None)


def _unwrap_not(node: object) -> object:
    not_cls = getattr(exp, "Not", None)
    while not_cls is not None and isinstance(node, not_cls):
        node = node.this
    return node


def _matching_group(tokens: list, start: int, end: int, open_type: object, close_type: object) -> int | None:
    """Index of the closer that matches tokens[start], or None if the group is unclosed."""
    depth = 0
    for index in range(start, end):
        token_type = tokens[index].token_type
        if token_type == open_type:
            depth += 1
        elif token_type == close_type:
            depth -= 1
            if depth == 0:
                return index
    return None


def _top_level_predicate_ops(tokens: list, start: int, end: int) -> int:
    """Predicate operators in *tokens[start:end]* that are not inside () or CASE."""
    predicate_types = _token_types(_PREDICATE_TOKEN_NAMES)
    lparen, rparen = getattr(TokenType, "L_PAREN", None), getattr(TokenType, "R_PAREN", None)
    case_tt, end_tt = getattr(TokenType, "CASE", None), getattr(TokenType, "END", None)
    count = 0
    index = start
    while index < end:
        token_type = tokens[index].token_type
        if token_type == lparen and rparen is not None:
            close = _matching_group(tokens, index, end, lparen, rparen)
            index = close + 1 if close is not None else end
            continue
        if token_type == case_tt and end_tt is not None:
            close = _matching_group(tokens, index, end, case_tt, end_tt)
            index = close + 1 if close is not None else end
            continue
        if token_type in predicate_types:
            count += 1
        index += 1
    return count


def _is_frame_bound(tokens: list, start: int, end: int) -> bool:
    """Check for CURRENT ROW or a bound ending in PRECEDING or FOLLOWING."""
    if end - start < 2:
        return False
    # A direction needs a complete offset. After an operator it names an operand.
    if tokens[end - 2].token_type in _token_types(
        ("DOT", "PLUS", "DASH", "STAR", "SLASH", "MOD", "DPIPE", "TILDE", "AMP", "PIPE", "CARET")
    ):
        return False
    last = tokens[end - 1].text.upper()
    return last in ("PRECEDING", "FOLLOWING") or (end - start == 2 and tokens[start].text.upper() == "CURRENT" and last == "ROW")


def _over_clauses(text: str | None) -> list[tuple[list, str]]:
    """Each OVER (...) in *text*: its top-level tokens, and the text between its parentheses.

    A parenthesized group or a CASE ... END stands as its first token, so an
    AND or BETWEEN inside an offset expression is not read as the frame's,
    and a nested window is listed on its own.
    """
    if text is None:
        return []
    try:
        tokens = sqlglot.tokenize(text)
    except (TokenError, RecursionError):
        return []
    lparen, rparen = getattr(TokenType, "L_PAREN", None), getattr(TokenType, "R_PAREN", None)
    case_tt, end_tt = getattr(TokenType, "CASE", None), getattr(TokenType, "END", None)
    windows = []
    for over in range(len(tokens) - 1):
        if tokens[over].token_type != TokenType.OVER or tokens[over + 1].token_type != lparen:
            continue
        close = _matching_group(tokens, over + 1, len(tokens), lparen, rparen)
        if close is None:
            continue
        atoms = []
        index = over + 2
        while index < close:
            token_type = tokens[index].token_type
            atoms.append(tokens[index])
            if token_type in (lparen, case_tt):
                group_end = _matching_group(tokens, index, close, token_type, rparen if token_type == lparen else end_tt)
                index = group_end + 1 if group_end is not None else close
                continue
            index += 1
        windows.append((atoms, text[tokens[over + 1].end + 1 : tokens[close].start]))
    return windows


def _between_ands(atoms: list) -> tuple[bool, list[bool]]:
    """Whether a BETWEEN in *atoms* still waits for its AND, and for each AND whether it closes one."""
    and_tt, between_tt = getattr(TokenType, "AND", None), getattr(TokenType, "BETWEEN", None)
    pending_between = False
    closes = []
    for token in atoms:
        if token.token_type == between_tt:
            pending_between = True
        elif token.token_type == and_tt:
            closes.append(pending_between)
            pending_between = False
    return pending_between, closes


def _frame_between_lacks_a_bound(text: str | None) -> bool:
    """Whether a window in *text* has a BETWEEN with no AND after it, or ends in AND.

    A BETWEEN predicate in PARTITION BY or ORDER BY has its AND, so only a
    frame can leave one out.
    """
    and_tt = getattr(TokenType, "AND", None)
    for atoms, _inner in _over_clauses(text):
        if _between_ands(atoms)[0] or (atoms and atoms[-1].token_type == and_tt):
            return True
    return False


def _frame_bounds_lack_between(text: str | None) -> bool:
    """Whether a window in *text* has two frame bounds joined by an AND with no BETWEEN.

    sqlglot reads ROWS 1 PRECEDING AND CURRENT ROW as the BETWEEN frame. The
    frame ends the window, so its AND is the window's last one, and a BETWEEN
    predicate in PARTITION BY or ORDER BY closes on its own AND. Each window
    is parsed on its own, so an AND in a window without a frame is not read
    as the frame of another.
    """
    for atoms, inner in _over_clauses(text):
        closes = _between_ands(atoms)[1]
        if not closes or closes[-1]:
            continue
        try:
            window = sqlglot.parse_one(f"SELECT SUM(1) OVER ({inner})").selects[0]
        except (ParseError, TokenError, RecursionError):
            continue
        frame = window.args.get("spec") if isinstance(window, exp.Window) else None
        if frame is not None and frame.text("kind").upper() in ("ROWS", "RANGE") and frame.args.get("end") is not None:
            return True
    return False


def _tokens_chain_predicates(tokens: list, start: int, end: int) -> bool:
    """Whether *tokens[start:end]* has two predicates in one clause without parentheses.

    Commas separate function arguments and window items. ORDER BY also
    starts a new expression after the last PARTITION BY item. The BETWEEN
    of a window frame belongs to neither the partition nor the sort key.
    """
    lparen, rparen = getattr(TokenType, "L_PAREN", None), getattr(TokenType, "R_PAREN", None)
    case_tt, end_tt = getattr(TokenType, "CASE", None), getattr(TokenType, "END", None)
    and_tt, or_tt = getattr(TokenType, "AND", None), getattr(TokenType, "OR", None)
    between_tt = getattr(TokenType, "BETWEEN", None)
    clause_breaks = _token_types(("WHEN", "THEN", "ELSE", "COMMA", "ORDER_BY"))
    in_window = start >= 2 and tokens[start - 2].token_type == TokenType.OVER and tokens[start - 1].token_type == lparen
    frame_units = _token_types(("ROWS", "RANGE")) if in_window else frozenset()
    index = start
    segment_start = start
    pending_between: int | None = None
    segments: list[tuple[int, int]] = []
    while index < end:
        token_type = tokens[index].token_type
        if token_type == lparen and rparen is not None:
            close = _matching_group(tokens, index, end, lparen, rparen)
            if close is None:
                return False
            if _tokens_chain_predicates(tokens, index + 1, close):
                return True
            index = close + 1
            continue
        if token_type == case_tt and end_tt is not None:
            close = _matching_group(tokens, index, end, case_tt, end_tt)
            if close is None:
                return False
            if _tokens_chain_predicates(tokens, index + 1, close):
                return True
            index = close + 1
            continue
        if token_type == between_tt:
            pending_between = index
        elif token_type in ({and_tt, or_tt} - {None}):
            if token_type == and_tt and pending_between is not None:
                # ROWS and RANGE can also be identifiers in a BETWEEN predicate.
                # Wait for the separating AND so we can check the frame bounds.
                unit = pending_between - 1
                if (
                    unit >= segment_start
                    and tokens[unit].token_type in frame_units
                    and _is_frame_bound(tokens, pending_between + 1, index)
                    and _is_frame_bound(tokens, index + 1, end)
                ):
                    segments.append((segment_start, unit))
                    segment_start = pending_between + 1
            else:
                segments.append((segment_start, index))
                segment_start = index + 1
            pending_between = None
        elif token_type in clause_breaks:
            segments.append((segment_start, index))
            segment_start = index + 1
            pending_between = None
        index += 1
    segments.append((segment_start, end))
    return any(_top_level_predicate_ops(tokens, seg_start, seg_end) >= 2 for seg_start, seg_end in segments)


def _chained_comparison(text: str | None) -> bool:
    """Whether a comparison or IS/LIKE/IN/BETWEEN has a predicate operand that is not parenthesised in *text*."""
    if text is None:
        return False
    try:
        tokens = sqlglot.tokenize(text)
    except (TokenError, RecursionError):
        return False
    return _tokens_chain_predicates(tokens, 0, len(tokens))


# Grammar nodes that make a boolean expression rather than a value: the
# predicates above and the boolean operators (OssieExpression.g4, expr).
_NON_VALUE_NAMES = _CHAINABLE_PREDICATE_NAMES + ("And", "Or")
# Operator nodes sqlglot also builds from a function call: it reads "AND"(a, b),
# "OR"(a, b), "LIKE"(a, b) and MOD(a, b) to the same And, Or, Like and Mod as
# the operators, while the grammar takes them as function calls, whose arguments
# are whole expressions (OssieExpression.g4, functionCall).
_CALL_SPELLED_OPERATORS = ("And", "Or", "Like", "Mod")


def _spelled_as_call(node: object) -> bool:
    """Whether an operator node was written as a function call.

    The node class cannot tell ``"AND"(a, b)`` from ``a AND b``, so this reads
    the parser's own record: a node built from a call keeps the source span of
    the function name in its meta, and an operator node carries none. Nesting
    does not blur it, as the span marks the call itself: the And in
    ``COALESCE(a AND b, x)`` has no span, and in
    ``x IN ("AND"(a, b), POSITION(x IN (c AND d)))`` only the quoted call does.
    """
    if type(node).__name__ not in _CALL_SPELLED_OPERATORS:
        return False
    meta = getattr(node, "meta", None) or {}
    return meta.get("start") is not None and meta.get("end") is not None


def _boolean_in_in_list(tree: object) -> bool:
    """Whether an IN list holds a boolean expression without its own parentheses.

    The grammar's IN list holds value expressions, so ``x IN (a = b)`` is
    written ``x IN ((a = b))`` and ``x IN (a AND b)`` is written
    ``x IN ((a AND b))``. The token scan cannot tell the list's parentheses from
    a value's, so this reads the tree: sqlglot keeps a value's own parentheses
    as a Paren, and ``POSITION(a IN b)`` is not an In. NOT is looked through, as
    ``NOT a = b`` is not a value either.

    An IN list is the only value slot AND and OR reach: every other one binds
    tighter, so ``x = a AND b`` is AND over a comparison and ``1 + a OR b`` is
    OR over a sum. The list's own parentheses are what let a boolean expression
    sit in a value slot unparenthesised.

    AND, OR and LIKE are also spelled as quoted calls, whose arguments are whole
    expressions, so ``x IN ("AND"(a, b))`` stays valid while
    ``x IN ("AND"(a, b), c AND d)`` does not.
    """
    in_cls = getattr(exp, "In", None)
    non_value = _node_types(_NON_VALUE_NAMES)
    if in_cls is None or not non_value:
        return False
    for node in tree.find_all(in_cls):
        for value in node.expressions:
            value = _unwrap_not(value)
            if not isinstance(value, non_value):
                continue
            if not _spelled_as_call(value):
                return True
    return False


# Grammar nodes whose operands are value expressions (OssieExpression.g4,
# valueExpr): the predicates above, arithmetic, concatenation and unary minus.
_VALUE_SLOT_NAMES = _CHAINABLE_PREDICATE_NAMES + ("Add", "Sub", "Mul", "Div", "Mod", "DPipe", "Neg")


def _not_as_value(tree: object, tokens: list) -> bool:
    """Whether a NOT expression stands in a value slot without its own parentheses.

    ``NOT`` binds looser than comparison and arithmetic (expression_language.md,
    Operator Precedence), so it takes a whole boolean expression: it can only
    head an expression, follow AND or OR, or sit inside parentheses. A comparison
    operand, an IN list value, a BETWEEN bound and an arithmetic operand are
    value expressions, so ``x = NOT a`` is written ``x = (NOT a)``: sqlglot
    keeps those parentheses as a Paren between the two nodes. A function
    argument, a CASE branch and a window item take a whole expression, where a
    bare NOT is valid, and ``x NOT IN (1, 2)`` or ``x IS NOT NULL`` put the Not
    above the predicate rather than in one of its operands.

    A slot written as a function call is not a value slot, as a call's arguments
    are whole expressions, so ``MOD(NOT flag, 2)`` and ``"LIKE"(a, NOT b)`` stay
    valid while ``2 % NOT flag`` and ``a LIKE NOT b`` do not.

    Two slots are read from *tokens*, because the tree does not hold them as
    they were written: sqlglot drops a unary plus, so ``+ NOT a`` reaches it as
    a plain NOT, and it parenthesises the right operand of ``IS [NOT] DISTINCT
    FROM``, so ``x IS DISTINCT FROM NOT a`` arrives as the parenthesised form.
    ``EXTRACT``'s FROM takes a whole expression, as in
    ``EXTRACT(DAY FROM NOT a)``, so only the FROM of DISTINCT FROM counts.
    """
    not_cls = getattr(exp, "Not", None)
    slots = _node_types(_VALUE_SLOT_NAMES)
    if not_cls is not None and slots and hasattr(tree, "find_all"):
        for node in tree.find_all(not_cls):
            if isinstance(node.parent, slots) and not _spelled_as_call(node.parent):
                return True
    not_tt = getattr(TokenType, "NOT", None)
    if not tokens or not_tt is None:
        return False
    from_tt, distinct_tt = getattr(TokenType, "FROM", None), getattr(TokenType, "DISTINCT", None)
    operators = _token_types(("PLUS",))
    for index in range(1, len(tokens)):
        if tokens[index].token_type != not_tt:
            continue
        previous = tokens[index - 1].token_type
        if previous in operators:
            return True
        if previous == from_tt and index >= 2 and tokens[index - 2].token_type == distinct_tt:
            return True
    return False


def validate_sql_expression(expr: str, dialect: str, context: str) -> str | None:
    """Validate a single SQL expression. Returns error message or None if valid.

    A field or metric holds one expression (spec.md Fields / Metrics), not a
    statement. Multi-statement strings, DDL/DML/session statements, an
    Alias root (juxtaposition or a trailing `AS`) and unbalanced parentheses
    (`CAST(x AS INT`, which sqlglot completes) are rejected in every SQL
    dialect. A query (a subquery, a set operation, VALUES, a clause on the
    root SELECT or a projection list) is rejected in OSSIE_SQL_2026 only, with
    or without its SELECT, and the error names what made it one. So is an
    expression written behind its own SELECT (`SELECT SUM(x)`). The other
    dialects are opaque to the specification, where only a query written
    without its SELECT is reported, as a statement. OSSIE_SQL_2026 is also
    checked against the portable language (see `_portable_sql_construct_error`):
    INTERVAL, a frame outside ROWS or RANGE, a missing or extra bound direction,
    an empty IN list, a nested alias, DISTINCT with no argument, a window
    function without an OVER clause, a named window (OVER w), a window frame
    without its bounds (ROWS on its own) or with two bounds and no BETWEEN,
    a call to the reserved METRIC function, an unparenthesised chained
    comparison, boolean expression in an IN list or NOT in a value slot, an
    empty quoted identifier, and vendor syntax the grammar has no rule for are
    errors.
    """
    _tree, error = _parse_sql_expression(expr, dialect, context)
    return error


# How a clause is named in the error, where the name of the sqlglot argument
# that holds it does not read as the clause. sqlglot renamed `from` to `from_`
# and `with` to `with_` from version 28 on; both spellings are listed. Any other
# argument is named from the argument itself (`into` is INTO, `having` is HAVING).
_CLAUSE_NAMES = {
    "with": "WITH",
    "with_": "WITH",
    "from": "FROM",
    "from_": "FROM",
    "joins": "JOIN",
    "group": "GROUP BY",
    "order": "ORDER BY",
    "distinct": "DISTINCT",
    "windows": "WINDOW",
    "laterals": "LATERAL VIEW",
    "cluster": "CLUSTER BY",
    "sort": "SORT BY",
    "distribute": "DISTRIBUTE BY",
    "hint": "hint",
    "locks": "locking",
}


def _clause_name(arg: str) -> str:
    return _CLAUSE_NAMES.get(arg, arg.rstrip("_").replace("_", " ").upper())


def query_shape_error(tree, context: str) -> str | None:
    """Return why a parsed portable expression is a query, or None if it is not.

    expression_language.md lists subqueries and the standalone WHERE clause under
    Not Supported in Expressions: a field or metric expression is one aggregate or
    scalar expression over fields, and the consuming query supplies the FROM,
    WHERE and GROUP BY. A root SELECT reaches this check two ways. One is the
    wrapper _parse_sql_expression puts around an expression that does not parse
    alone: a wrapped result that is one bare projection is an expression, and any
    other (`SUM(x) FROM t`, `SUM(x), SUM(y)`) is passed here by the statement
    check so the error names what made it a query. The other is a query the text
    spells out, `SELECT SUM(x) FROM t` or `WITH t AS (...) SELECT 1`, which parses
    alone and is not a statement to that check. Either way an argument on the root
    SELECT other than the projections (`expressions`) is a clause of a query, and
    more than one projection is a projection list. Naming every argument rather
    than listing clauses keeps the check independent of sqlglot's argument names.
    A root that is a set operation (`SUM(x) UNION SELECT 1`) or a VALUES list is a
    query too, and any query below the root is a subquery: a SELECT, or a VALUES
    list, which sqlglot parses with no SELECT under it (`x = ANY (VALUES 1)`).
    `FILTER (WHERE ...)` on an aggregate is a modifier the language requires
    (exp.Filter), not a WHERE clause, and a window frame (exp.Window) is likewise
    part of the expression; neither sets an argument on the root.

    A bare `SELECT SUM(x)` parses to the same tree as the wrapper around an
    expression that needed one, so it is not told apart here. The parse knows
    which of the two it was: _parse_sql_expression reports a SELECT the text
    spells out and hands this check a wrapped tree only.
    """
    set_operation = getattr(exp, "SetOperation", exp.Union)
    if isinstance(tree, set_operation):
        return (
            f"[SQL] {context}: is a set operation ({tree.key.upper()}); an expression is an "
            f"aggregate or scalar expression over fields, not a query "
            f"(expression_language.md, Not Supported in Expressions)"
        )
    if isinstance(tree, exp.Values):
        return (
            f"[SQL] {context}: is a VALUES list; an expression is an aggregate or scalar "
            f"expression over fields, not a query (expression_language.md, Not Supported "
            f"in Expressions)"
        )
    if isinstance(tree, exp.Select):
        for arg, value in tree.args.items():
            if value and arg != "expressions":
                clause = _clause_name(arg)
                article = "an" if clause[0] in "AEIOU" else "a"
                return (
                    f"[SQL] {context}: contains {article} {clause} clause; an expression is an "
                    f"aggregate or scalar expression over fields, not a query "
                    f"(expression_language.md, Not Supported in Expressions)"
                )
        if len(tree.expressions) != 1:
            return (
                f"[SQL] {context}: holds {len(tree.expressions)} expressions; an expression is "
                f"one aggregate or scalar expression over fields, not a projection list "
                f"(expression_language.md, Not Supported in Expressions)"
            )
        inner = list(tree.expressions)
    else:
        inner = [tree]
    for node in inner:
        if node is not None and node.find(exp.Query, exp.Values) is not None:
            return (
                f"[SQL] {context}: contains a subquery; the expression language does "
                f"not support subqueries (expression_language.md, Not Supported in "
                f"Expressions)"
            )
    return None


# A source that is a query rather than a table reference: after any leading
# comments it starts with SELECT or WITH, possibly in parentheses.
_LEADING_COMMENTS = re.compile(r"^(?:\s*(?:--[^\n]*(?:\n|$)|/\*.*?\*/))*", re.DOTALL)
_QUERY_SOURCE = re.compile(r"^\s*(?:\(\s*)*(SELECT|WITH)\b", re.IGNORECASE)


def _is_query_source(source: str) -> bool:
    return _QUERY_SOURCE.match(_LEADING_COMMENTS.sub("", source, count=1)) is not None


def validate_dataset_sources(data: dict) -> list[str]:
    """Warn when a dataset `source` written as a query does not parse as SQL.

    `Dataset.source` is a table reference (database.schema.table) or a query
    (ossie-schema.json). A source is read as a query when, after any leading
    comments and parentheses, it starts with SELECT or WITH; anything else,
    a table reference and a `VALUES (...)` or `TABLE t` source alike, is not
    parsed. A query is read with sqlglot's default reader because a source
    declares no dialect, so a query in a vendor dialect the default reader cannot
    read is reported as a warning rather than an error.
    """
    if not SQLGLOT_AVAILABLE or not isinstance(data, dict) or "datasets" not in data:
        return []
    model_name = data.get("name", "<unnamed>")
    warnings = []
    for dataset in as_list(data.get("datasets")):
        if not isinstance(dataset, dict):
            continue
        source = dataset.get("source")
        if not isinstance(source, str) or not _is_query_source(source):
            continue
        context = f"Dataset '{dataset.get('name', '<unnamed>')}' in model '{model_name}'"
        try:
            statements = sqlglot.parse(source)
        except (ParseError, TokenError, RecursionError) as e:
            warnings.append(
                ValidationWarning(
                    f"[SQL] Warning: {context}: source query does not parse with the default reader: {str(e).split(chr(10))[0]}"
                )
            )
            continue
        if len(_statements(statements)) != 1:
            warnings.append(ValidationWarning(f"[SQL] Warning: {context}: source query holds more than one statement"))
    return warnings


def parse_tree(expr: str, dialect: str, context: str):
    """Return the parsed tree of one expression, or None when it does not parse.

    The checks that read the columns use it and leave the error to the SQL
    check.
    """
    tree, _error = _parse_sql_expression(expr, dialect, context)
    return tree


ExpressionKind = Literal["field", "dataset_metric", "model_metric"]


@dataclass(frozen=True)
class Expression:
    """An expression and its context within a document.

    `kind` identifies the declaring element, and `name` identifies the field
    or metric. `dialect` is OSSIE_SQL_2026 for portable `sql` expressions,
    or the dialect's label otherwise. `field_names` contains the enclosing
    dataset's field names as this expression's dialect compares them
    (expression_language.md), or is empty for model-scoped metrics.
    `opaque` is True for a nonportable_dialects entry labelled OSSIE_SQL_2026.
    The label is the one this validator gives the top-level `sql`, but the
    entry is not that form: Ossie gives it no meaning, whatever its dialect
    (spec.md, Dialects), so it is carried and not read.
    """

    kind: ExpressionKind
    dataset_name: str
    name: str
    dialect: str
    text: str
    field_names: frozenset[str]
    opaque: bool = False

    def label(self) -> str:
        if self.kind == "field":
            return f"Field '{self.dataset_name}.{self.name}'"
        if self.kind == "dataset_metric":
            return f"Metric '{self.dataset_name}.{self.name}'"
        return f"Metric '{self.name}'"

    def context(self, model_name: str) -> str:
        return f"{self.label()} in model '{model_name}' ({self.dialect})"


def _expressions_in(
    member: dict,
    kind: ExpressionKind,
    dataset_name: str,
    dataset: dict | None = None,
) -> Iterator[Expression]:

    # Shapes the schema rejects are skipped, not read, so a check called directly
    # on an unvetted document reports nothing rather than failing.
    expression = member.get("expression")
    if not isinstance(expression, dict):
        return
    name = member.get("name", "<unnamed>")
    names_cache: dict[str, frozenset[str]] = {}

    def names_for(dialect: str) -> frozenset[str]:
        if dataset is None:
            return frozenset()
        if dialect not in names_cache:
            names_cache[dialect] = _expression_field_names(dataset, dialect)
        return names_cache[dialect]

    sql = expression.get("sql")
    if sql is not None:
        yield Expression(
            kind=kind,
            dataset_name=dataset_name,
            name=name,
            dialect=PORTABLE_DIALECT,
            text=sql,
            field_names=names_for(PORTABLE_DIALECT),
        )
    for dialect_expr in as_list(expression.get("nonportable_dialects")):
        if not isinstance(dialect_expr, dict):
            continue
        text = dialect_expr.get("expression")
        dialect = dialect_expr.get("dialect")
        if text is None or not isinstance(dialect, str):
            continue
        yield Expression(
            kind=kind,
            dataset_name=dataset_name,
            name=name,
            dialect=dialect,
            text=text,
            field_names=names_for(dialect),
            opaque=dialect == PORTABLE_DIALECT,
        )


def iter_expressions(data: dict) -> Iterator[Expression]:
    """Yield every expression in a core semantic model document.

    A missing expression is skipped; an empty one is yielded, so a caller
    decides whether to report it.
    """
    for dataset in data.get("datasets", []):
        dataset_name = dataset.get("name", "<unnamed>")
        for field in dataset.get("fields", []):
            yield from _expressions_in(field, "field", dataset_name, dataset)
        for metric in dataset.get("metrics", []):
            yield from _expressions_in(metric, "dataset_metric", dataset_name, dataset)
    for metric in data.get("metrics", []):
        yield from _expressions_in(metric, "model_metric", "")


def read_expressions(
    member: dict, kind: ExpressionKind, dataset_name: str = "", dialect: str | None = None, include_opaque: bool = False
) -> list[Expression]:
    """Return the expressions of one field or metric the reference checks read.

    These are the top-level `sql`, as OSSIE_SQL_2026, and the dialect entries,
    less an opaque one unless include_opaque. Given a dialect, only the
    expressions in it. Whether one parses is parse_tree's call.
    """
    return [
        expression
        for expression in _expressions_in(member, kind, dataset_name)
        if isinstance(expression.text, str)
        and expression.text
        and (include_opaque or not expression.opaque)
        and (dialect is None or expression.dialect == dialect)
    ]


def validate_sql(data: dict) -> list[str]:
    """Validate SQL expressions in fields and metrics."""
    # Only core semantic model documents contain a root datasets property.
    if not isinstance(data, dict) or "datasets" not in data:
        return []

    if not SQLGLOT_AVAILABLE:
        # Too old, not missing: validate_document already warned about that.
        if SQLGLOT_TOO_OLD:
            return []
        return [
            ValidationWarning("[SQL] Warning: sqlglot not installed, skipping SQL validation. Install with: pip install sqlglot")
        ]

    model_name = data.get("name", "<unnamed>")
    errors = []
    # A dialect outside both sets is one this validator does not know. The two
    # sets are pinned to extensions/nonportable_dialects.md, so this is a token the registry
    # does not have either; it is still legitimate (dialect is free-form), so
    # warn once that its expressions went unchecked rather than treat it as an
    # error.
    unsupported_dialects = Counter()

    for expression in iter_expressions(data):
        dialect = expression.dialect
        if dialect in NON_SQL_DIALECTS:
            continue
        # An opaque OSSIE_SQL_2026 entry is not in the registry either, so it
        # gets the same warning as any other unlisted name.
        if expression.opaque or dialect not in SQLGLOT_DIALECTS:
            unsupported_dialects[dialect] += 1
            continue
        error = validate_sql_expression(expression.text, dialect, expression.context(model_name))
        if error:
            errors.append(error)

    for dialect in sorted(unsupported_dialects):
        count = unsupported_dialects[dialect]
        plural = "s" if count != 1 else ""
        message = (
            f"[SQL] Warning: dialect '{dialect}' is not supported by this validator; "
            f"{count} expression{plural} not syntax-checked"
        )
        # Only a close match is suggested, so a legitimate new dialect gets no
        # spurious "did you mean".
        suggestion = difflib.get_close_matches(dialect, KNOWN_DIALECTS, n=1, cutoff=0.8)
        if suggestion:
            message += f". Did you mean '{suggestion[0]}'?"
        errors.append(ValidationWarning(message))

    return errors


def _number_text(text: str) -> str:
    """Normalise a numeric literal so 100 and 100.0 agree and 1.08 and 1.18 do not.

    ``Decimal`` preserves precision for large numbers and large exponents without
    overflowing float64 or rounding 20+ digit integers.
    """
    try:
        value = Decimal(str(text))
    except (InvalidOperation, TypeError, ValueError):
        return str(text)
    if value.is_nan():
        return "nan"
    if value.is_infinite():
        return "-infinity" if value < 0 else "infinity"
    try:
        if value % 1 == 0:
            return str(int(value))
    except (InvalidOperation, OverflowError):
        pass
    # Under the default context normalize() rounds past 28 digits and raises
    # Overflow past Emax, so give it room for every digit and any exponent.
    exact = Context(prec=len(value.as_tuple().digits), Emax=MAX_EMAX, Emin=MIN_EMIN)
    return str(exact.normalize(value))


def _arithmetic_constant(node, negative: bool = False) -> str | None:
    """Return a numeric arithmetic operand, with parentheses removed and the sign kept.

    ``(1.08)`` and ``1.08`` are the same factor. ``-1.08`` and ``-(1.08)`` are
    the same factor, and neither matches ``1.08``.
    """
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Neg):
        return _arithmetic_constant(node.this, not negative)
    if not isinstance(node, exp.Literal) or not node.is_number:
        return None
    text = _number_text(node.name)
    if not negative:
        return text
    return text[1:] if text.startswith("-") else f"-{text}"


def _is_literal_operand(node) -> bool:
    while isinstance(node, exp.Paren):
        node = node.this
    return _arithmetic_constant(node) is not None or isinstance(node, (exp.Boolean, exp.Null, exp.Literal))


def _literal_value(node):
    """Return the literal *node* stands for, reading through parentheses and ``CAST``.

    ``DATE '2024-01-01'`` and ``'2024-01-01'::DATE`` parse as a ``CAST`` of a
    string literal, and ``CAST(NULL AS VARCHAR)`` is NULL. A ``TRY_CAST`` is not
    read through, since it may give NULL for a value that is not. Anything that
    is not a literal gives ``None``.
    """
    while isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and not isinstance(node, exp.TryCast)):
        node = node.this
    return node if _is_literal_operand(node) else None


def _column_key(column) -> str:
    """Return a column reference with its qualifier.

    In a metric, ``orders.amount`` and ``returns.amount`` are different fields,
    as are ``source.amount`` and ``amount`` (spec.md, Name Resolution).
    """
    return ".".join(part.name.casefold() for part in column.parts)


def _comparison_operand(node) -> str:
    """One side of a comparison, ignoring dialect spelling of the same value.

    Anything but a column or a literal is keyed by its SQL, rendered in lower
    case with its identifiers unquoted, as ``_column_key`` reads a bare column.
    ``STARTSWITH("STATUS", 'A')`` and ``STARTSWITH(status, 'A')`` then share a
    key, and so do ``STARTSWITH(status, 'A')`` and ``STARTSWITH(status, 'a')``.
    A call has two keys when two dialects parse it differently. The SQL is
    written in sqlglot's default dialect, or spelled out where that dialect
    cannot write it whole (``_operand_sql``).
    """
    if node is None:
        return ""
    while isinstance(node, exp.Paren):
        node = node.this
    constant = _arithmetic_constant(node)
    if constant is not None:
        return constant
    if isinstance(node, exp.Column):
        return _column_key(node)
    # TRUE and 1 are the same filter; engines spell booleans differently.
    if isinstance(node, exp.Boolean):
        return "1" if node.this else "0"
    if isinstance(node, exp.Null):
        return "null"
    if isinstance(node, exp.Literal):
        return f"'{node.name}'"
    node = node.copy()
    for identifier in node.find_all(exp.Identifier):
        identifier.set("quoted", False)
    return " ".join(_operand_sql(node).lower().split())


def _operand_sql(node) -> str:
    """Write *node* in sqlglot's default dialect, keeping every argument.

    The default dialect writes some constructs only in part: it drops the
    format of ``TO_CHAR(d, 'YYYY')`` and writes ``CAST(d AS TEXT)``, so
    ``TO_CHAR(d, 'MM')`` would write the same. Written strictly it raises
    instead, and the node is then spelled out as its class and arguments,
    each written the same way: ``TOCHAR(d, format='YYYY')``. Two dialects that
    parse a construct to the same tree still write it the same.

    Before sqlglot 30.32.0 the default dialect drops the lambda of
    ``EXISTS(tags, t -> ...)`` without raising, so there two such operands
    that differ only in the lambda still write the same.
    """
    try:
        return node.sql(unsupported_level=ErrorLevel.RAISE)
    except UnsupportedError:
        pass
    arguments = []
    for name, value in node.args.items():
        if value is None or value is False or (isinstance(value, list) and not value):
            continue
        if isinstance(value, list):
            written = f"[{', '.join(_operand_argument(item) for item in value)}]"
        else:
            written = _operand_argument(value)
        arguments.append(written if name == "this" else f"{name}={written}")
    return f"{node.key.upper()}({', '.join(arguments)})"


def _operand_argument(value) -> str:
    return _operand_sql(value) if isinstance(value, exp.Expression) else str(value)


# ``100 < amt`` and ``amt > 100`` are the same comparison written the other way.
_FLIPPED_COMPARISON = {
    "GT": "LT",
    "LT": "GT",
    "GTE": "LTE",
    "LTE": "GTE",
    "EQ": "EQ",
    "NEQ": "NEQ",
    "NULLSAFEEQ": "NULLSAFEEQ",
    "NULLSAFENEQ": "NULLSAFENEQ",
}

# The comparison nodes ``_predicate_token`` reads.
_COMPARISONS = (
    (
        exp.EQ,
        exp.NEQ,
        exp.GT,
        exp.GTE,
        exp.LT,
        exp.LTE,
        exp.NullSafeEQ,
        exp.NullSafeNEQ,
        exp.EqualNull,
        exp.In,
        exp.Is,
        exp.Between,
        exp.Like,
        exp.ILike,
    )
    if SQLGLOT_AVAILABLE
    else ()
)

# Calls that make a metric non-reproducible or side-effecting. Read from the
# parsed tree only; the expression is never executed (GitHub issue #279).
_IMPURE_CALLS = {
    "now": "NOW",
    "current_timestamp": "NOW",
    "current_date": "NOW",
    "current_time": "NOW",
    "get_current_timestamp": "NOW",
    "transaction_timestamp": "NOW",
    "random": "RANDOM",
    "rand": "RANDOM",
    "uuid": "UUID",
    "gen_random_uuid": "UUID",
    "uuidv4": "UUID",
    "uuidv7": "UUID",
    "pg_read_file": "pg_read_file",
    "read_text": "read_text",
    "read_blob": "read_blob",
}

# Aggregates a dialect spells under its own name, which sqlglot parses as an
# unknown function. The drift check reads each as the aggregate it computes,
# so DuckDB's count_star() and COUNT(*) agree.
_AGGREGATE_ALIASES = {
    "DUCKDB": {
        "COUNT_STAR": "COUNT",
        "FSUM": "SUM",
        "SUMKAHAN": "SUM",
        "KAHAN_SUM": "SUM",
        "FAVG": "AVG",
    },
}


def _predicate_token(node, is_condition: bool = False) -> str:
    """Normalise one comparison so operand order and IN-list order do not matter.

    *is_condition* marks a comparison that is the condition of a filter but
    has no place in the tree to show it, as one built from a ``DECODE`` search
    value is (``_decode_comparisons``).
    """
    negated = _is_negated(node, bool(node.args.get("negate") or node.args.get("is_not")))
    plain = _null_safe_as_plain(node, negated, is_condition)
    if plain is not None:
        node, negated = plain
    token = _comparison_token(node)
    return f"NOT({token})" if negated else token


def _null_safe_as_plain(node, negated: bool, is_condition: bool = False):
    """Return the plain comparison a null-safe one filters as, with its negation.

    ``x IS NOT DISTINCT FROM NULL`` is ``x IS NULL``, and ``x IS DISTINCT FROM
    NULL`` is ``x IS NOT NULL``. Against any other literal, ``x IS NOT DISTINCT
    FROM 'EU'`` keeps the rows ``x = 'EU'`` keeps, as ``DECODE(x, 'EU', ...)``
    does (``_decode_comparisons``), but only as the condition of a filter
    (*is_condition*, or ``_is_filter_condition``): where ``x`` is NULL the first
    is FALSE and the second NULL, and a filter drops the row either way. Under
    a ``NOT`` the two differ, since only the null-safe one keeps that row, and
    so do they as a value, as in ``COUNT(x IS NOT DISTINCT FROM 'EU')``. There
    the comparison is left as it is, and so is ``x IS DISTINCT FROM 'EU'``.
    Return ``None`` for any other comparison.
    """
    if not isinstance(node, (exp.NullSafeEQ, exp.NullSafeNEQ, exp.EqualNull)):
        return None
    equal = not isinstance(node, exp.NullSafeNEQ)
    operands = (node.this, node.args.get("expression"))
    for operand, other in (operands, operands[::-1]):
        if operand is None or other is None:
            return None
        literal = _literal_value(operand)
        if literal is None:
            continue
        if isinstance(literal, exp.Null):
            return exp.Is(this=other.copy(), expression=exp.Null()), negated != (not equal)
        if equal and not negated and (is_condition or _is_filter_condition(node)):
            return exp.EQ(this=other.copy(), expression=operand.copy()), False
        return None
    return None


def _is_filter_condition(node) -> bool:
    """Whether *node* is a condition of a filter, under ``AND`` and ``OR`` at most.

    A filter is a ``WHERE``, the condition of a searched ``CASE WHEN`` or
    ``IF``, or a search value of ``DECODE(TRUE, ...)``: the slots
    ``_boolean_tests`` reads. The walk up stops at anything but parentheses,
    ``AND`` and ``OR``, so a comparison under a ``NOT``, inside any other
    call, or at the top of the expression, where it is the value the
    expression returns, is not one.
    """
    child, parent = node, node.parent
    while isinstance(parent, (exp.Paren, exp.And, exp.Or)):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.Where):
        return True
    if isinstance(parent, exp.DecodeCase):
        return _is_searched_decode(parent) and any(child is search for search in _decode_search_values(parent))
    return isinstance(parent, exp.If) and child.arg_key == "this" and not _is_simple_case_branch(parent)


def _comparison_token(node) -> str:
    """Write one comparison, ignoring operand order, IN-list order and any ``NOT``."""
    # Snowflake's EQUAL_NULL(a, b) is a IS NOT DISTINCT FROM b.
    kind = "NULLSAFEEQ" if isinstance(node, exp.EqualNull) else type(node).__name__.upper()
    left = _comparison_operand(node.this)
    if isinstance(node, exp.In):
        items = sorted(_comparison_operand(item) for item in (node.expressions or []))
        token = f"IN({left},[{','.join(items)}])"
    elif isinstance(node, exp.Is):
        right = _comparison_operand(node.args.get("expression"))
        token = f"IS({left},{right})"
    elif isinstance(node, exp.Between):
        low = _comparison_operand(node.args.get("low"))
        high = _comparison_operand(node.args.get("high"))
        token = f"BETWEEN({left},{low},{high})"
    elif isinstance(node, exp.Like):
        right = _comparison_operand(node.args.get("expression"))
        token = f"LIKE({left},{right})"
    else:
        right = _comparison_operand(node.args.get("expression"))
        if kind in _FLIPPED_COMPARISON and left and right:
            left_is_lit = _is_literal_operand(node.this)
            right_is_lit = _is_literal_operand(node.args.get("expression"))
            if (left_is_lit != right_is_lit and left_is_lit) or (left_is_lit == right_is_lit and left > right):
                kind, left, right = _FLIPPED_COMPARISON[kind], right, left
        token = f"{kind}({left},{right})"
    return token


def _is_negated(node, is_neg: bool = False) -> bool:
    """Whether the ``NOT`` above *node* negates it, reading through parentheses.

    The walk stops at a connective, so a predicate under ``NOT (a AND b)`` is
    left alone: the connective tree is a blind spot of this signature either
    way (see ``_expression_signature``).
    """
    parent = node.parent
    while isinstance(parent, (exp.Paren, exp.Not)):
        if isinstance(parent, exp.Not):
            is_neg = not is_neg
        parent = parent.parent
    return is_neg


def _is_simple_case_branch(node) -> bool:
    """Whether *node* is a ``WHEN`` branch of a simple ``CASE x WHEN y``.

    sqlglot parses each branch as an ``If`` whose ``this`` is ``y``, the value
    ``x`` is compared to, not a condition.
    """
    return node.arg_key == "ifs" and isinstance(node.parent, exp.Case) and node.parent.this is not None


def _simple_case_comparisons(tree) -> Iterator["exp.EQ"]:
    """Yield the comparison each ``WHEN`` of a simple ``CASE x WHEN y`` makes.

    ``CASE region WHEN 'EU' THEN ...`` filters as ``CASE WHEN region = 'EU'
    THEN ...``, so both spellings share a token. The comparison is built from
    copies of ``x`` and ``y``, so the parsed tree is left as it is.
    """
    for case in tree.find_all(exp.Case):
        if case.this is None:
            continue
        for branch in case.args.get("ifs") or []:
            if branch.this is not None:
                yield exp.EQ(this=case.this.copy(), expression=branch.this.copy())


def _decode_search_values(decode) -> list:
    """Return the values a ``DECODE`` compares its first argument to.

    They alternate with the results. The last argument is a result or the
    default, never a search value.
    """
    return decode.expressions[1:-1:2]


def _is_searched_decode(decode) -> bool:
    """Whether *decode* is ``DECODE(TRUE, qty > 1, ...)``.

    That is a searched ``CASE`` in another spelling: each search value is a
    condition, not a value ``TRUE`` is compared to.
    """
    operand = decode.expressions[0].unnest()
    return isinstance(operand, exp.Boolean) and operand.this is True


def _decode_comparisons(tree) -> Iterator["exp.NullSafeEQ"]:
    """Yield the comparison each search value of a ``DECODE`` makes.

    ``DECODE(region, 'EU', amount)`` filters as ``CASE region WHEN 'EU' THEN
    amount END``, except that ``DECODE`` matches NULL to NULL, so each search
    value is ``x IS NOT DISTINCT FROM y``. ``_predicate_token`` reads one
    against a literal as the plain comparison it filters as
    (``_null_safe_as_plain``): ``x = 'EU'``, or ``x IS NULL`` for NULL.
    """
    for decode in tree.find_all(exp.DecodeCase):
        if _is_searched_decode(decode):
            continue
        operand = decode.expressions[0]
        for search in _decode_search_values(decode):
            yield exp.NullSafeEQ(this=operand.copy(), expression=search.copy())


# What a boolean condition may nest a test under.
_CONNECTIVES = (exp.Paren, exp.Not, exp.And, exp.Or) if SQLGLOT_AVAILABLE else ()

# Where the signature reads a condition of its own. A boolean test that holds
# one is read through it.
_CONDITIONS = (*_COMPARISONS, exp.If, exp.DecodeCase) if SQLGLOT_AVAILABLE else ()


def _boolean_tests(tree) -> Iterator["exp.Expression"]:
    """Yield what a filter tests as a boolean with no comparison to read.

    Such a test is written ``is_active`` or ``STARTSWITH(status, 'A')``, not
    ``is_active = TRUE``. Only a slot where SQL requires a boolean is read: the
    ``WHERE`` of a ``FILTER``, the condition of a searched ``CASE WHEN`` or
    ``IF``, and a search value of ``DECODE(TRUE, ...)``. A test there is a
    predicate on its own, which ``_predicate_token`` never sees because there
    is no comparison node to visit. The ``WHEN`` of a simple ``CASE x WHEN y``
    is not such a slot: ``y`` is compared to ``x``
    (``_simple_case_comparisons``).

    A literal in such a slot, as in ``WHEN TRUE``, does not depend on the row
    and is not read. Neither is a test that holds a condition of its own,
    which is read in its place: ``COALESCE(region = 'EU', FALSE)`` stays
    ``region = 'EU'``, and a ``NOT`` above it goes unseen.

    A test anywhere else is not read, such as the argument of ``COUNT_IF``.
    A test is read whole, so ``CAST(is_active AS BOOLEAN)`` on one side and a
    bare ``is_active`` on the other report drift, as a comparison under
    ``CAST`` already does (``qty > 100`` against ``CAST(qty AS INT) > 100``).
    """
    conditions = [
        node.this for node in tree.find_all(exp.Where, exp.If) if node.this is not None and not _is_simple_case_branch(node)
    ]
    for decode in tree.find_all(exp.DecodeCase):
        if _is_searched_decode(decode):
            conditions.extend(_decode_search_values(decode))
    while conditions:
        node = conditions.pop()
        if isinstance(node, _CONNECTIVES):
            conditions.extend(operand for operand in (node.this, node.args.get("expression")) if operand is not None)
        elif not _is_literal_operand(node) and node.find(*_CONDITIONS) is None:
            yield node


def _boolean_test_token(test) -> str:
    """Write a boolean test as the comparison it stands for.

    ``WHERE is_active`` and ``WHERE is_active = TRUE`` then share one token.
    Since ``TRUE`` and ``1`` already share one (``_comparison_operand``), the
    token is also the one ``is_active = 1`` has. For a numeric column, in an
    engine that reads any nonzero number as true, ``WHERE qty`` and
    ``WHERE qty = 1`` are different filters that agree here.
    """
    token = f"EQ({_comparison_operand(test)},1)"
    if _is_negated(test):
        token = f"NOT({token})"
    return token


@_quiet_sqlglot()
def _expression_signature(tree, dialect: str) -> tuple:
    """Aggregate class, columns, arithmetic constants, and filter predicates.

    Rendered SQL is not compared: ``NVL`` and ``COALESCE``, ``FILTER`` and
    ``CASE``, ``CASE x WHEN y`` and ``CASE WHEN x = y``, ``DECODE(x, 1, ...)``
    and ``CASE WHEN x = 1``, and swapped comparison operands share a
    signature. Constants that only exist to spell a filter (``ELSE 0``,
    ``col = 1``) are not arithmetic, so they stay out of the constant set.

    Columns keep their qualifier, since it names the dataset or ``source`` the
    column comes from. They are read with ``iter_columns``, so the unit of a
    date function such as ``DATEDIFF(day, ...)`` is not a column.

    A filter that tests a column as a boolean is a predicate too, so
    ``FILTER (WHERE is_active)`` and ``FILTER (WHERE NOT is_active)`` are told
    apart, and the first agrees with ``FILTER (WHERE is_active = TRUE)``. So
    is any other test with no comparison in it, such as
    ``FILTER (WHERE STARTSWITH(status, 'A'))``.

    This is a heuristic for GitHub issue #279, not a proof that two expressions
    are equivalent: logical combinations like ``AND`` versus ``OR`` over the same
    comparisons are a known blind spot that is invisible here.

    An operand that is not a column or a literal is written in sqlglot's
    default dialect, whatever dialect it was parsed in. What the default cannot
    write whole, such as the format of ``TO_CHAR(d, 'YYYY')``, is spelled out
    instead (``_operand_sql``), so two operands that differ only there do not
    compare equal. Any warning sqlglot logs while writing is held back, as the
    parsers' are: it is sqlglot's, not a finding.
    """
    aggregates = []
    aliases = _AGGREGATE_ALIASES.get(dialect, {})
    for aggregate in tree.find_all(exp.AggFunc, exp.Anonymous):
        if isinstance(aggregate, exp.Anonymous):
            name = aliases.get(aggregate.name.upper())
            if name is None:
                continue
            first = aggregate.expressions[0] if aggregate.expressions else None
        else:
            name = type(aggregate).__name__.upper()
            first = aggregate.this
        # DISTINCT on this aggregate only. A nested COUNT(DISTINCT ...) must
        # not mark the outer SUM as distinct.
        if isinstance(first, exp.Distinct):
            name += "|DISTINCT"
        aggregates.append(name)
    columns = frozenset(_column_key(column) for column in iter_columns(tree, dialect))
    constants = set()
    for node in tree.find_all(exp.Mul, exp.Div, exp.IntDiv, exp.Mod, exp.Add, exp.Sub):
        for side in (node.this, node.args.get("expression")):
            constant = _arithmetic_constant(side)
            if constant is not None:
                constants.add(constant)
    predicates = frozenset(
        [_predicate_token(node) for node in tree.find_all(*_COMPARISONS)]
        + [_predicate_token(comparison) for comparison in _simple_case_comparisons(tree)]
        + [_predicate_token(comparison, is_condition=True) for comparison in _decode_comparisons(tree)]
        + [_boolean_test_token(test) for test in _boolean_tests(tree)]
    )
    return tuple(sorted(aggregates)), columns, frozenset(constants), predicates


def _impure_calls(tree) -> list[str]:
    """Names of non-reproducible or side-effecting calls in a parsed expression."""
    found = set()
    for node in tree.find_all(exp.Func):
        if isinstance(node, exp.Anonymous):
            name = (node.name or "").lower()
        else:
            name = node.sql_name().lower()
        if name in _IMPURE_CALLS:
            found.add(_IMPURE_CALLS[name])
    return sorted(found)


def _axis_detail(parsed: list[tuple[str, tuple]], index: int) -> str:
    parts = []
    for dialect, signature in parsed:
        value = signature[index]
        shown = list(value) if isinstance(value, tuple) else sorted(value)
        parts.append(f"{dialect}={shown}")
    return ", ".join(parts)


def validate_metric_agreement(data: dict) -> list[str]:
    """Warn when one metric's dialects disagree or its SQL is impure.

    Parsing (see ``validate_sql``) accepts ``SUM(amount)`` and ``AVG(amount)``
    equally. This check compares the structural signature of each dialect
    sqlglot can parse and warns when the aggregate class, columns, arithmetic
    constants, or filter predicates differ. It also warns on ``NOW()``,
    ``RANDOM()``, and ``pg_read_file``, which parse but are not a
    reproducible read. Nothing is executed: there is no connection, no
    function call into a warehouse, and no subprocess. Dialects sqlglot
    cannot parse are skipped. Findings are warnings, so a document whose
    only defect is drift still passes.
    """
    if not isinstance(data, dict) or "datasets" not in data or not SQLGLOT_AVAILABLE:
        return []

    model_name = data.get("name") or "<unnamed>"
    warnings = []

    # Each metric's own dialects are compared, so two metrics that share a name
    # (already a [Unique] error) are not read as dialects of one.
    metrics = [
        (metric, "dataset_metric", dataset.get("name", "<unnamed>"))
        for dataset in as_list(data.get("datasets"))
        if isinstance(dataset, dict)
        for metric in as_list(dataset.get("metrics"))
        if isinstance(metric, dict)
    ]
    metrics.extend((metric, "model_metric", "") for metric in as_list(data.get("metrics")) if isinstance(metric, dict))

    for metric, kind, dataset_name in metrics:
        name = metric.get("name", "<unnamed>")
        label = f"{dataset_name}.{name}" if dataset_name else name
        trees = []
        for expr in read_expressions(metric, kind, dataset_name):
            # A syntax error is already reported by validate_sql. An unparsed
            # dialect is skipped rather than failed.
            tree = parse_tree(expr.text, expr.dialect, expr.context(model_name))
            if tree is None:
                continue
            trees.append((expr.dialect, tree))
            for call in _impure_calls(tree):
                warnings.append(
                    ValidationWarning(
                        f"[Purity] Warning: {expr.context(model_name)}: expression calls {call}, which is not a reproducible read"
                    )
                )
        if len(trees) < 2:
            continue
        parsed = [(dialect, _expression_signature(tree, dialect)) for dialect, tree in trees]
        axes = (
            (0, "aggregate functions"),
            (1, "referenced columns"),
            (2, "arithmetic constants"),
            (3, "filter predicates"),
        )
        for index, axis in axes:
            values = [signature[index] for _, signature in parsed]
            if len(set(values)) > 1:
                warnings.append(
                    ValidationWarning(
                        f"[Drift] Warning: Metric '{label}' in model '{model_name}': "
                        f"{axis} differ across dialects ({_axis_detail(parsed, index)})"
                    )
                )
    return warnings


# The qualifier for a dataset's source columns in its dataset-scoped metrics.
# Regular identifier `source` / `SOURCE` / `"SOURCE"`; quoted `"source"` is not.
SOURCE_QUALIFIER = "SOURCE"


def _scope_columns(tree, dialect: str) -> Iterator["exp.Column"]:
    """Include qualified stars and value-qualified names in the two dataset scope checks."""
    yield from iter_columns(tree, dialect)
    # iter_columns skips stars, but customers.* still names a dataset.
    for col in tree.find_all(exp.Column):
        if isinstance(col.this, exp.Star) and col.table:
            yield col
    if dialect != PORTABLE_DIALECT:
        return
    # sqlglot reads NULL.x as Dot(Null, Identifier), without a Column.
    # OSSIE_SQL_2026 has no struct access. Check the qualifier just as
    # for "NULL".x, leaving bare values and AGG arguments to their own rules.
    for dot in tree.find_all(exp.Dot):
        if not isinstance(dot.expression, exp.Identifier) or dot.find_ancestor(exp.Agg):
            continue
        value = dot.this.unnest()
        if isinstance(value, (exp.Null, exp.Boolean)):
            name = value.sql(comments=False)
        elif isinstance(value, (exp.CurrentDate, exp.CurrentTime, exp.CurrentTimestamp)):
            name = value.sql_name()
        else:
            continue
        yield exp.Column(this=dot.expression.copy(), table=exp.to_identifier(name))


def validate_metric_scoping(data: dict) -> list[str]:
    """Validate the references in each dataset-scoped metric expression.

    A dataset-scoped metric references the declaring dataset's declared fields by
    single-part (unqualified) name, and its source columns as `source.column`.
    These rules are enforced:

    * No other qualified reference (`dataset.field`) in OSSIE_SQL_2026, whose
      expression language this specification defines and which has no struct
      or nested access: that reference is model-scoped and belongs in the
      model-root metrics. Every other dialect is a language "Ossie treats as
      opaque and implementations MAY ignore" (spec.md, Dialects), where the
      same parse is also how a struct, row or nested column reads. A
      dataset-scoped metric reaches such a column only through a declared
      field or as `source.column`, so there a qualifier that is a declared
      field of the dataset, or a longer path that starts with `source`, is
      left to the dialect, and a collation's schema is no reference at all.
      Any other qualifier is reported, as a warning: one that names a dataset
      this model declares is a reference to that dataset, and one that names
      nothing the model declares is a misspelling or a source column written
      without `source`. Neither fails the document, since the dialect is
      opaque and its syntax may read the same parse another way.
    * Every unqualified name must be a declared field of the dataset. In
      OSSIE_SQL_2026 a bare name is compared as a normalized identifier
      (expression_language.md); other dialects compare case-insensitively.
      `COUNT(*)`, literals and the unit of a date function reference no field
      and are fine.
    * `source.column` is not allowed when the dataset declares a field named
      `source`, since the field takes precedence over the qualifier.

    Checking the expression needs sqlglot; dialects it cannot parse are skipped
    rather than reported.
    """
    if not isinstance(data, dict) or "datasets" not in data:
        return []

    model_name = data.get("name", "<unnamed>")
    errors = []
    declared_for: dict[str, frozenset[str]] = {}

    def declared_datasets(dialect: str) -> frozenset[str]:
        """Return the datasets this model declares, named as this dialect compares them.

        declared_fields keys a dataset by that name, and resolving a qualifier
        through it is how validate_metric_references already tells a declared
        dataset from an unknown one.
        """
        if dialect not in declared_for:
            declared_for[dialect] = frozenset(declared_fields(data, dialect))
        return declared_for[dialect]

    def named_once(found: dict[str, str]) -> str:
        """Name each reference of a finding once, in the spelling met first.

        A reference is collected under the identifier key its dialect compares,
        so `customers.id + CUSTOMERS.region` is one qualifier in a dialect that
        folds case, and `"CUSTOMERS".id + customers.region` is one in
        OSSIE_SQL_2026, where a regular identifier upper-cases to the same key.
        One spelling has to stand for the reference, and it is the one the walk
        over the expression meets first.
        """
        return ", ".join(repr(name) for name in sorted(found.values()))

    def scope_errors(expression: Expression) -> list[str]:
        tree, _ = _parse_sql_expression(expression.text, expression.dialect, expression.context(model_name))
        if tree is None:
            return []

        # validate_agg_placement checks each OSSIE_SQL_2026 AGG call here: it accepts
        # AGG(source.measure) and reports any other form. So the names inside an
        # AGG call are not checked again.
        inside_agg = set()
        if expression.dialect == PORTABLE_DIALECT:
            for call in tree.find_all(exp.Agg):
                inside_agg.update(id(c) for c in call.find_all(exp.Column))
        # A collation's name is not a column, but a vendor parser reads a
        # schema-qualified one, `name COLLATE public.case_insensitive`, as a
        # qualified column.
        collation_names = set()
        if expression.dialect != PORTABLE_DIALECT:
            for collate in tree.find_all(exp.Collate):
                operand = collate.args.get("expression")
                if isinstance(operand, exp.Expression):
                    collation_names.update(id(c) for c in operand.find_all(exp.Column))
        # Keyed by the identifier as the dialect compares it, valued by the
        # spelling met first, so one reference is named once (see named_once).
        # A reference with no identifier to compare keys on its spelling, so
        # two of them do not pool under an empty key.
        qualifiers: dict[str, str] = {}
        dataset_qualifiers: dict[str, str] = {}
        unknown_qualifiers: dict[str, str] = {}
        undeclared: dict[str, str] = {}
        uses_source = False
        source_key = SOURCE_QUALIFIER if _uses_ossie_quoting(expression.dialect) else SOURCE_QUALIFIER.casefold()
        for col in _scope_columns(tree, expression.dialect):
            if id(col) in inside_agg or id(col) in collation_names:
                continue
            idents = _column_idents(col)
            first = _sql_ident(idents[0], expression.dialect) if idents else ""
            written_first = _ident_written(idents[0]) if idents else (col.table or col.name or "")
            if col.table:
                if first == source_key and not col.db:
                    uses_source = True
                elif not written_first:
                    pass
                elif expression.dialect == PORTABLE_DIALECT:
                    qualifiers.setdefault(first or written_first, written_first)
                # In an opaque dialect the qualifier read is the reference's
                # first part. A declared field there is a struct, row or nested
                # column of the dataset, and `source` starts a longer path into
                # a source column, `source.address.city`: both are readings a
                # dataset-scoped metric may use.
                elif first in expression.field_names or first == source_key:
                    pass
                elif first in declared_datasets(expression.dialect):
                    dataset_qualifiers.setdefault(first or written_first, written_first)
                else:
                    unknown_qualifiers.setdefault(first or written_first, written_first)
            elif first and first not in expression.field_names:
                undeclared.setdefault(first or written_first, written_first)

        subject = (
            f"Dataset-scoped metric '{expression.dataset_name}.{expression.name}' in model '{model_name}' ({expression.dialect})"
        )
        prefix = f"[Scope] {subject}"
        out = []
        if qualifiers:
            names = named_once(qualifiers)
            out.append(
                f"{prefix} uses qualified reference(s) {names}. A dataset-scoped metric "
                f"expression must reference the dataset's fields by single-part "
                f"(unqualified) name and its source columns as source.column; a metric "
                f"that must reference another dataset belongs in the model-root metrics."
            )
        # The rule both opaque-dialect warnings state, and why neither fails
        # the document.
        opaque_rule = (
            "A dataset-scoped metric expression must reference the dataset's fields by "
            "single-part (unqualified) name and its source columns as source.column, so "
            "it reads a struct, row or nested column through a declared field or as "
            "source.column. This dialect is opaque to the specification, so it does not "
            "fail the document."
        )
        if dataset_qualifiers:
            names = named_once(dataset_qualifiers)
            out.append(
                ValidationWarning(
                    f"[Scope] Warning: {subject} uses qualified reference(s) {names}, which "
                    f"name a dataset this model declares; a metric that must reference "
                    f"another dataset belongs in the model-root metrics. {opaque_rule}"
                )
            )
        if unknown_qualifiers:
            names = named_once(unknown_qualifiers)
            out.append(
                ValidationWarning(
                    f"[Scope] Warning: {subject} uses qualified reference(s) {names}, which "
                    f"name neither a declared field of dataset '{expression.dataset_name}' "
                    f"nor a dataset this model declares. {opaque_rule}"
                )
            )
        if undeclared:
            names = named_once(undeclared)
            out.append(
                f"{prefix} references undeclared field(s) {names}. A dataset-scoped "
                f"metric may reference only the dataset's declared fields, and its "
                f"source columns as source.column."
            )
        if uses_source and source_key in expression.field_names:
            out.append(
                f"{prefix} uses source.column, but dataset '{expression.dataset_name}' "
                f"declares a field named 'source', which takes precedence over the source "
                f"qualifier. This dataset's metrics cannot refer to source columns."
            )
        return out

    for expression in iter_expressions(data):
        if expression.kind != "dataset_metric" or not expression.text or expression.opaque:
            continue
        errors.extend(scope_errors(expression))

    return errors


FIELD_SCOPE_RULE = (
    "A field expression refers only to columns of its own dataset's source, by unqualified name, "
    "and this version does not support one that refers to a field (spec.md, Name Resolution)."
)


def validate_field_scoping(data: dict) -> list[str]:
    """Report a qualified reference in a field expression.

    A field expression refers to a column of its own dataset's `source`
    (spec.md, Name Resolution), and this version does not support "a field
    expression that refers to another field, in the same or another dataset"
    (spec.md, Unsupported). A dataset name does not qualify a source column
    either: a consumer compiles a field expression over the source, whose
    table need not carry the dataset's name (#459).

    In OSSIE_SQL_2026, whose expression language this specification defines
    and which has no struct or nested access, a qualified reference is an
    error whatever its qualifier names, `source` aside (below). The message
    names each qualifier once, as written.

    Every other dialect is a language "Ossie treats as opaque and
    implementations MAY ignore" (spec.md, Dialects), where the same parse is
    also how a struct, row or nested column, a collation's schema and a
    subquery alias read. Only a qualifier that names a declared dataset is
    reported there, and as a warning: a struct column can share a dataset's
    name, and the parse cannot tell the two apart. The qualifier read is the
    reference's first part, so a longer vendor path stays with the dialect.

    `source.column` is not reported, in any dialect. The Name Resolution
    table grants it to a dataset-scoped metric and says nothing about a field,
    so whether a field may use it is for the specification to say, not this
    check.

    This is the field half of validate_metric_scoping, which reports the same
    shape on the metric side and leaves the qualified half of a field
    expression to this check, as validate_field_shadowing leaves it the
    unqualified half. A reference is read exactly as that check reads one.

    Checking the expression needs sqlglot; dialects it cannot parse are skipped
    rather than reported.
    """
    if not SQLGLOT_AVAILABLE or not isinstance(data, dict) or "datasets" not in data:
        return []

    model_name = data.get("name", "<unnamed>")
    dataset_names = [
        dataset["name"]
        for dataset in as_list(data.get("datasets"))
        if isinstance(dataset, dict) and isinstance(dataset.get("name"), str)
    ]
    declared_for: dict[str, frozenset[str]] = {}

    def declared_datasets(dialect: str) -> frozenset[str]:
        """Return the dataset names as SQL identifiers in this dialect compare them."""
        if dialect not in declared_for:
            declared_for[dialect] = frozenset(_declared_key(name, dialect) for name in dataset_names)
        return declared_for[dialect]

    errors = []
    for expression in iter_expressions(data):
        # An OSSIE_SQL_2026 dialect entry is opaque and not read (Expression.opaque).
        if expression.kind != "field" or not expression.text or expression.opaque:
            continue
        context = expression.context(model_name)
        tree, _ = _parse_sql_expression(expression.text, expression.dialect, context)
        if tree is None:
            continue

        # validate_agg_placement reports an OSSIE_SQL_2026 field expression that
        # calls AGG at all, so the names inside the call are not reported again.
        # It leaves the other dialects alone, where those names are read here.
        inside_agg = set()
        if expression.dialect == PORTABLE_DIALECT:
            for call in tree.find_all(exp.Agg):
                inside_agg.update(id(c) for c in call.find_all(exp.Column))
        portable = expression.dialect == PORTABLE_DIALECT
        source_key = SOURCE_QUALIFIER if _uses_ossie_quoting(expression.dialect) else SOURCE_QUALIFIER.casefold()
        # Keyed by the qualifier as the dialect compares it, so `A.x + a.y`
        # names it once, in the spelling met first.
        qualifiers: dict[str, str] = {}
        for col in _scope_columns(tree, expression.dialect):
            if id(col) in inside_agg or not col.table:
                continue
            idents = _column_idents(col)
            first = _sql_ident(idents[0], expression.dialect) if idents else ""
            written_first = _ident_written(idents[0], expression.dialect) if idents else (col.table or "")
            if first == source_key and not col.db:
                continue
            # An opaque dialect parses a struct, row or nested column and a
            # collation's schema the same way, so only a qualifier that names a
            # declared dataset is read as a reference to one there.
            if not portable and first not in declared_datasets(expression.dialect):
                continue
            if written_first:
                qualifiers.setdefault(first or written_first, written_first)
        if not qualifiers:
            continue
        names = ", ".join(repr(q) for q in sorted(qualifiers.values()))
        if portable:
            errors.append(f"[Scope] {context} uses qualified reference(s) {names}. {FIELD_SCOPE_RULE}")
        else:
            errors.append(
                ValidationWarning(
                    f"[Scope] Warning: {context}: qualified reference(s) {names} name a declared dataset. "
                    f"{FIELD_SCOPE_RULE} If the qualifier is a struct, row or nested column of the "
                    f"source, ignore this warning."
                )
            )

    return errors


def source_agg_problem(call, field_names: frozenset[str]) -> str | None:
    """Return why a dataset-scoped metric's AGG call is not AGG(source.measure).

    None means the call is a bare single source.measure reference (spec.md,
    Metric Scoping, rule 7); every other case, including a postfix modifier
    such as a FILTER or OVER clause (see agg_call_modifier), returns an error
    message. The document does not declare which source columns are measures,
    so only the form of the call is checked (rule 9).
    """
    expected = "AGG in a dataset-scoped metric takes a single source.measure reference"
    arg = call.this
    idents = _column_idents(arg) if isinstance(arg, exp.Column) else []
    table = _sql_ident(idents[0]) if len(idents) >= 2 else ""
    name = _sql_ident(idents[-1]) if idents else ""
    if not isinstance(arg, exp.Column) or isinstance(arg.this, exp.Star) or arg.db or table != SOURCE_QUALIFIER or not name:
        return f"AGG({arg.sql() if arg else ''}): {expected}"
    if SOURCE_QUALIFIER in field_names:
        return (
            f"AGG({arg.sql()}): the dataset declares a field named 'source', which takes "
            f"precedence over the source qualifier, so this dataset's metrics cannot "
            f"refer to source measures"
        )
    if modifier := agg_call_modifier(call):
        return f"AGG({arg.sql()}) has {modifier}; AGG does not take one"
    return None


def validate_agg_placement(data: dict) -> list[str]:
    """Report misplaced AGG calls.

    Report AGG in a field expression, and an AGG call in a dataset-scoped
    metric that is not a bare AGG(source.measure).

    This version allows AGG only in metrics (expression_language.md, Measure
    Evaluation: AGG): as AGG(dataset.metric) in a model-scoped metric, which
    validate_metric_references checks, and as AGG(source.measure) in a
    dataset-scoped metric (spec.md, Metric Scoping, rule 7), which is checked
    here. The document does not declare which source columns are measures, so
    only the form of each call is checked (rule 9). The rule is for
    OSSIE_SQL_2026, so other dialects are skipped.
    """
    if not SQLGLOT_AVAILABLE or not isinstance(data, dict) or "datasets" not in data:
        return []

    model_name = data.get("name", "<unnamed>")
    errors = []
    for expression in iter_expressions(data):
        if (
            expression.kind == "model_metric"
            or expression.dialect != PORTABLE_DIALECT
            or not expression.text
            or expression.opaque
        ):
            continue
        context = expression.context(model_name)
        tree, _ = _parse_sql_expression(expression.text, expression.dialect, context)
        if tree is None or tree.find(exp.Agg) is None:
            continue
        if expression.kind == "field":
            errors.append(
                f"[Scope] {context} calls AGG in a field expression. This version allows "
                f"AGG only in metrics, as AGG(dataset.metric) in a model-scoped metric and "
                f"AGG(source.measure) in a dataset-scoped metric."
            )
            continue
        for call in tree.find_all(exp.Agg):
            message = source_agg_problem(call, expression.field_names)
            if message:
                errors.append(f"[Scope] {context}: {message}")
    return errors


# Aggregates of the expression language (expression_language.md, Aggregation
# Functions) that sqlglot's default dialect parses as an unknown function, so
# they are recognized by name.
AGGREGATES_UNKNOWN_TO_SQLGLOT = frozenset({"APPROX_PERCENTILE"})


def unwindowed_aggregates(tree: object, text: str | None = None) -> list[str]:
    """Names of the aggregate functions an expression calls without an OVER clause.

    Each is named once, in the order they appear, as `text` (the expression the
    tree was parsed from) spells it, so VAR_SAMP(x) is VAR_SAMP and not
    sqlglot's VARIANCE. A call is windowed when it is the function of a window
    (see _is_windowed): SUM(SUM(x)) OVER () still aggregates x. AGG is left to
    validate_agg_placement, and a ranking or offset function, which sqlglot
    classes as an aggregate too, to _portable_sql_construct_error. A call
    inside a query belongs to that query, and whether an expression may hold a
    query is not this check's question.
    """
    # `SELECT {expr}` is how _parse_sql_expression reads some expressions, so a
    # bare projection at the root is the expression itself.
    root_is_expression = _is_bare_projection(tree)
    names = []
    for call in tree.find_all(exp.AggFunc, exp.Anonymous, bfs=False):
        if isinstance(call, exp.Agg):
            continue
        name = _function_name(call, text)
        if isinstance(call, exp.Anonymous) and name not in AGGREGATES_UNKNOWN_TO_SQLGLOT:
            continue
        if name in WINDOW_FUNCTIONS:
            continue
        query = call.find_ancestor(exp.Select)
        if query is not None and not (query is tree and root_is_expression):
            continue
        if _is_windowed(call):
            continue
        if name not in names:
            names.append(name)
    return names


def validate_field_aggregates(data: dict) -> list[str]:
    """Report an aggregate function in a field expression.

    A field is a row-level attribute and its expression is scalar, with no
    aggregations (spec.md, Fields, Expression Object); an aggregation is a
    metric. A window function still yields one value for each row, so an
    aggregate with an OVER clause is accepted. Like the other checks of the
    portable language, this one is for OSSIE_SQL_2026, so other dialects are
    skipped. AGG in a field is validate_agg_placement's finding.
    """
    if not SQLGLOT_AVAILABLE or not isinstance(data, dict) or "datasets" not in data:
        return []

    model_name = data.get("name", "<unnamed>")
    errors = []
    for expression in iter_expressions(data):
        if (
            expression.kind != "field"
            or expression.dialect != PORTABLE_DIALECT
            or not isinstance(expression.text, str)
            or not expression.text
            or expression.opaque
        ):
            continue
        context = expression.context(model_name)
        tree, _ = _parse_sql_expression(expression.text, expression.dialect, context)
        if tree is None:
            continue
        names = unwindowed_aggregates(tree, expression.text)
        if names:
            errors.append(
                f"[Scope] {context} calls {', '.join(names)} without an OVER clause in a "
                f"field expression. A field expression is scalar, with no aggregations: "
                f"add an OVER clause to make it a window function, or define the "
                f"aggregation as a metric."
            )
    return errors


def as_list(value: object) -> list:
    """Return the items of a list, or nothing for shapes that already failed the schema."""
    return value if isinstance(value, list) else []


# URI schemes whose IRIs have no "//" and may have a single colon (mailto:a@b.org,
# tel:+1555..., urn:x). Without this list they look like prefix:local QNames.
URI_SCHEMES = frozenset(
    {"http", "https", "urn", "mailto", "tel", "file", "ftp", "data", "did", "doi", "geo", "ldap", "news", "sms", "tag"}
)

IRI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def has_absolute_iri_syntax(value: object) -> bool:
    """Return whether a value starts with an IRI scheme and contains no whitespace."""
    return isinstance(value, str) and IRI_SCHEME.match(value) is not None and not any(character.isspace() for character in value)


def undeclared_qname_prefix(iri: object, prefixes: dict) -> str | None:
    """Return the prefix of a QName iri that prefixes does not declare."""
    if not isinstance(iri, str) or ":" not in iri:
        return None
    prefix, local = iri.split(":", 1)
    # ontology.md allows a full IRI or a prefix:local QName. A scheme followed
    # by "//" (http://...), a second colon (urn:isbn:...) or a known URI scheme
    # marks a full IRI; anything else is read as a QName.
    if local.startswith("//") or ":" in local or prefix.lower() in URI_SCHEMES:
        return None
    return None if prefix in prefixes else prefix


def find_extends_cycles(supertypes: dict[str, list[str]]) -> list[list[str]]:
    """Find cycles in the extends graph, each reported once as a path."""
    cycles = []
    state = {}  # concept -> "active" while on the current path, "done" after
    for concept in supertypes:
        if concept in state:
            continue
        state[concept] = "active"
        path = [concept]
        pending = [(concept, iter(supertypes.get(concept, [])))]
        while pending:
            current, supertypes_iter = pending[-1]
            try:
                supertype = next(supertypes_iter)
            except StopIteration:
                pending.pop()
                path.pop()
                state[current] = "done"
                continue

            if state.get(supertype) == "active":
                cycles.append(path[path.index(supertype) :] + [supertype])
            elif supertype not in state:
                state[supertype] = "active"
                path.append(supertype)
                pending.append((supertype, iter(supertypes.get(supertype, []))))
    return cycles


def _path_prefix_errors(errors: list[str], path: str) -> list[str]:
    """Prefix each diagnostic with *path*, keeping its tag and warning class."""
    prefixed: list[str] = []
    for error in errors:
        text = str(error)
        if text.startswith("[") and "] " in text:
            tag, rest = text.split("] ", 1)
            if rest.startswith("Warning: "):
                text = f"{tag}] Warning: {path}: {rest[len('Warning: ') :]}"
            else:
                text = f"{tag}] {path}: {rest}"
        else:
            text = f"{path}: {text}"
        prefixed.append(ValidationWarning(text) if isinstance(error, ValidationWarning) else text)
    return prefixed


def embedded_semantic_models(document: dict) -> Iterator[tuple[str, dict]]:
    """Yield (path, model) for each semantic model under the ontology_mappings of a document."""
    for index, mapping in enumerate(as_list(document.get("ontology_mappings"))):
        model = mapping.get("semantic_model") if isinstance(mapping, dict) else None
        if isinstance(model, dict):
            yield f"ontology_mappings -> {index} -> semantic_model", model


def validate_semantic_model(data: dict) -> list[str]:
    """Run the core checks that apply to one semantic model document."""
    if not isinstance(data, dict) or "datasets" not in data:
        return []
    errors = []
    errors.extend(validate_unique_names(data))
    errors.extend(validate_key_declarations(data))
    errors.extend(validate_references(data))
    errors.extend(validate_relationship_column_arity(data))
    errors.extend(validate_metric_references(data))
    errors.extend(validate_field_shadowing(data))
    errors.extend(validate_metric_scoping(data))
    errors.extend(validate_field_scoping(data))
    errors.extend(validate_agg_placement(data))
    errors.extend(validate_field_aggregates(data))
    errors.extend(validate_sql(data))
    errors.extend(validate_metric_agreement(data))
    errors.extend(validate_dataset_sources(data))
    return errors


_MAPPING_FIELDS_UNCHECKED = ValidationWarning(
    "[Reference] Warning: sqlglot is not installed, so the fields the mapping "
    "expressions name are not checked. Install with: pip install sqlglot"
)


def _rule_expression_findings(data: dict, components: list[dict]) -> list[str]:
    """Report the derived_by and requires expressions of an ontology that hold nothing, and count the rest.

    The schema holds each to a non-empty string that is listed once. Nothing
    parses the text: ontology.md shows these expressions by example and gives no
    grammar to parse them by. An expression that holds nothing, which
    expression_is_empty decides as it does for mapping expressions, is an error,
    since a minLength of 1 lets whitespace or a lone comment through. The others
    are counted on the ontology, on each concept and on each relationship, and
    one warning carries the count, so that a document does not pass as if their
    syntax had been checked. An entry that is not a string already failed the
    schema and is neither.
    """
    # The ontology itself has requires but no derived_by.
    declarations = [(f"Ontology '{data.get('name', '<unnamed>')}'", data, ("requires",))]
    for component in components:
        concept = component.get("name", "<unnamed>")
        declarations.append((f"Concept '{concept}'", component, ("derived_by", "requires")))
        for relationship in as_list(component.get("relationships")):
            if isinstance(relationship, dict):
                owner = f"Relationship '{concept}.{relationship.get('name', '<unnamed>')}'"
                declarations.append((owner, relationship, ("derived_by", "requires")))
    findings: list[str] = []
    count = 0
    for owner, declaration, keys in declarations:
        for key in keys:
            for index, expression in enumerate(as_list(declaration.get(key))):
                if not isinstance(expression, str):
                    continue
                if expression_is_empty(expression):
                    findings.append(f"[Reference] {owner} {key} -> {index}: expression is empty")
                else:
                    count += 1
    if count:
        plural = "s" if count != 1 else ""
        findings.append(
            ValidationWarning(
                f"[Reference] Warning: this validator has no parser for derived_by and requires; "
                f"{count} expression{plural} not syntax-checked"
            )
        )
    return findings


def validate_ontology(data: dict) -> list[str]:
    """Validate the concepts and relationships of an ontology document.

    The same kind of checks the core side gets from validate_unique_names and
    validate_references: concept names are unique within the ontology,
    relationship names are unique within their concept, and extends,
    identify_by, roles and QName prefixes resolve to something declared.
    Role names (defaulting to their concept) are unique within a relationship,
    including the implicit first role.
    Also enforces ontology.md extends rules: entity types extend only entity
    types, and every value type reaches a built-in value type. A value type that
    does not is reported at the top of its hierarchy rather than again for every
    value type below it. A built-in concept keeps its type when it is declared.
    Only entity types may declare identify_by, and each relationship it names
    must be binary (ontology.md, Identifying relationships).
    A multiplicity must fit its relationship's arity (ontology.md,
    Multiplicities): ManyToOne needs at least one entry in roles, and OneToOne
    exactly one.
    The derived_by and requires expressions are not parsed; an empty one is an
    error and the others are counted in a warning (_rule_expression_findings).
    Each ontology_mappings semantic_model gets those core checks too, with
    ontology_mappings -> i -> semantic_model on every diagnostic, and the
    concept_mappings beside it get validate_concept_mappings against this
    ontology and that model, under ontology_mappings -> i -> concept_mappings.
    Those embedded checks expect a document that passed its schema.
    """
    if not isinstance(data, dict) or not isinstance(data.get("concepts"), list):
        return []

    errors = []

    ontology_name = data.get("name", "<unnamed>")
    components = [c for c in data["concepts"] if isinstance(c, dict)]
    prefixes = data.get("prefixes") if isinstance(data.get("prefixes"), dict) else {}

    for prefix, iri in prefixes.items():
        if not has_absolute_iri_syntax(iri):
            errors.append(f"[Reference] Prefix '{prefix}' has an invalid IRI value")

    concept_names = [c.get("name") for c in components if c.get("name")]
    for dup in find_duplicates(concept_names):
        errors.append(f"[Unique] Duplicate concept '{dup}' in ontology '{ontology_name}'")

    declared = set(concept_names) | BUILT_IN_CONCEPTS
    # None marks a concept declared with more than one type
    kind_map: dict[str, str | None] = dict(BUILT_IN_CONCEPT_KINDS)
    supertypes = {}
    relationships = OntologyRelationships(components)
    for component in components:
        concept = component.get("name", "<unnamed>")
        concept_kind = component.get("type")
        if isinstance(concept, str) and concept_kind in ("EntityType", "ValueType"):
            known_kind = kind_map.setdefault(concept, concept_kind)
            if known_kind != concept_kind:
                if concept in BUILT_IN_CONCEPT_KINDS:
                    errors.append(f"[Reference] Built-in concept '{concept}' is {known_kind}, not {concept_kind}")
                else:
                    kind_map[concept] = None
        rel_names = [r.get("name") for r in as_list(component.get("relationships")) if isinstance(r, dict) and r.get("name")]
        for dup in find_duplicates(rel_names):
            errors.append(f"[Unique] Duplicate relationship '{dup}' in concept '{concept}'")
        # Merged across duplicate components, so a duplicate concept is reported
        # once rather than again as every reference to the first declaration
        # failing. Reference checks below read each component directly.
        supertypes.setdefault(concept, []).extend(s for s in as_list(component.get("extends")) if isinstance(s, str))

    subtypes: dict[str, list[str]] = {}
    for concept_name, parents in supertypes.items():
        for parent in parents:
            subtypes.setdefault(parent, []).append(concept_name)

    # A concept that is undeclared, or whose type is not known, is already reported
    # (here or by the schema), so what extends it is taken to reach a built-in.
    unknown_kind = {name for name in subtypes.keys() | supertypes.keys() if kind_map.get(name) is None}
    reaches_built_in_vt = {*BUILT_IN_VALUE_TYPES, *unknown_kind}
    pending = list(reaches_built_in_vt)
    while pending:
        current = pending.pop()
        for child in subtypes.get(current, ()):
            if child not in reaches_built_in_vt and kind_map.get(child) == "ValueType":
                reaches_built_in_vt.add(child)
                pending.append(child)

    cycles = find_extends_cycles(supertypes)
    in_cycle = {concept for cycle in cycles for concept in cycle}

    def is_rootless(concept: str) -> bool:
        return kind_map.get(concept) == "ValueType" and concept not in reaches_built_in_vt

    # The concepts to report: a rootless value type below another one is explained
    # by it. Every concept on a cycle is below another, so those are kept.
    rootless = {
        concept
        for concept, parents in supertypes.items()
        if is_rootless(concept) and (concept in in_cycle or not any(is_rootless(parent) for parent in parents))
    }

    for component in components:
        concept = component.get("name", "<unnamed>")
        concept_kind = component.get("type")

        for supertype in as_list(component.get("extends")):
            if not isinstance(supertype, str):
                continue
            if supertype not in declared:
                errors.append(f"[Reference] Concept '{concept}' extends unknown concept '{supertype}'")
                continue
            if concept_kind not in ("EntityType", "ValueType"):
                continue
            super_kind = kind_map.get(supertype)
            if super_kind is None or concept_kind == super_kind:
                continue
            if concept_kind == "EntityType":
                errors.append(f"[Reference] Entity type '{concept}' cannot extend value type '{supertype}'")
            else:
                errors.append(f"[Reference] Value type '{concept}' cannot extend entity type '{supertype}'")

        if concept in rootless:
            rootless.remove(concept)  # reported once, also when the concept is declared twice
            errors.append(f"[Reference] Value type '{concept}' does not extend a built-in value type")

        if concept_kind == "ValueType":
            if kind_map.get(concept) == "ValueType" and "identify_by" in component:
                errors.append(f"[Reference] Value type '{concept}' cannot declare identify_by")
        else:
            for identifier in as_list(component.get("identify_by")):
                if not isinstance(identifier, str):
                    continue
                relationship = relationships.find(concept, identifier)
                if relationship is None:
                    errors.append(f"[Reference] Concept '{concept}' identify_by references unknown relationship '{identifier}'")
                    continue
                roles = relationship.get("roles", [])
                if isinstance(roles, list) and len(roles) != 1:
                    errors.append(
                        f"[Arity] Concept '{concept}' identify_by references relationship '{identifier}' "
                        f"with arity {1 + len(roles)}; identifying relationships must be binary"
                    )

        prefix = undeclared_qname_prefix(component.get("iri"), prefixes)
        if prefix:
            errors.append(f"[Reference] Concept '{concept}' iri uses undeclared prefix '{prefix}'")

        for relationship in as_list(component.get("relationships")):
            if not isinstance(relationship, dict):
                continue
            rel_name = f"{concept}.{relationship.get('name', '<unnamed>')}"
            raw_roles = relationship.get("roles")
            if raw_roles is None or isinstance(raw_roles, list):
                arity = len(raw_roles or ()) + 1
                multiplicity = relationship.get("multiplicity")
                if multiplicity == "ManyToOne" and arity < 2:
                    errors.append(
                        f"[Arity] Relationship '{rel_name}' has arity {arity}; "
                        f"multiplicity 'ManyToOne' needs at least one entry in roles"
                    )
                elif multiplicity == "OneToOne" and arity != 2:
                    errors.append(
                        f"[Arity] Relationship '{rel_name}' has arity {arity}; "
                        f"multiplicity 'OneToOne' is only valid for binary relationships"
                    )
            # A rule can refer to the implicit first role by the declaring
            # concept's name. An explicit name replaces the player's name.
            role_names = [concept]
            for role in as_list(raw_roles):
                if not isinstance(role, dict):
                    continue
                role_concept = role.get("concept")
                role_name = role.get("name", role_concept)
                if isinstance(role_name, str):
                    role_names.append(role_name)
                if role_concept and role_concept not in declared:
                    errors.append(f"[Reference] Relationship '{rel_name}' has a role played by unknown concept '{role_concept}'")
            for duplicate in find_duplicates(role_names):
                errors.append(f"[Unique] Duplicate role name '{duplicate}' in relationship '{rel_name}'")
            prefix = undeclared_qname_prefix(relationship.get("iri"), prefixes)
            if prefix:
                errors.append(f"[Reference] Relationship '{rel_name}' iri uses undeclared prefix '{prefix}'")

    for cycle in cycles:
        errors.append(f"[Reference] Concept '{cycle[0]}' extends itself: {' -> '.join(cycle)}")

    errors.extend(_rule_expression_findings(data, components))

    for path, model in embedded_semantic_models(data):
        errors.extend(_path_prefix_errors(validate_semantic_model(model), path))

    # The deprecated embedded mappings get the cross-checks of a mapping
    # document, against this ontology and the semantic model they carry.
    mappings = [
        (index, mapping)
        for index, mapping in enumerate(as_list(data.get("ontology_mappings")))
        if isinstance(mapping, dict) and isinstance(mapping.get("semantic_model"), dict)
    ]
    # Too old, not missing: validate_document already warned about that.
    if mappings and not SQLGLOT_AVAILABLE and not SQLGLOT_TOO_OLD:
        errors.append(_MAPPING_FIELDS_UNCHECKED)
    for index, mapping in mappings:
        root = f"ontology_mappings -> {index} -> concept_mappings"
        errors.extend(validate_concept_mappings(mapping.get("concept_mappings"), data, mapping["semantic_model"], root))

    return errors


class FieldReference(NamedTuple):
    """A qualified field or a standalone bare field in a mapping expression.

    written holds the identifiers as the author wrote them, quotes
    included, and normalized holds them the way expression_language.md
    compares identifiers: a regular identifier upper-cased, a quoted one as
    written with its quotes stripped and its escapes undone.
    """

    written: tuple[str, ...]
    normalized: tuple[str, ...]

    @property
    def text(self) -> str:
        return ".".join(self.written)


def normalized_identifier(identifier) -> str:
    """Return the normalized form of a parsed identifier (expression_language.md)."""
    return identifier.name if identifier.quoted else identifier.name.upper()


@cache
@_quiet_sqlglot()
def declared_name(name: str) -> str:
    """Return the normalized form of a name declared in a document.

    A name the parser reads unquoted as the second part of a reference, such
    as order_id, été or from, is a regular identifier and is upper-cased. Any
    other name can only be written quoted and is kept as written. A keyword
    that cannot open a reference unquoted, such as alter, is still upper-cased,
    so a dataset of that name is referenced as "ALTER". Needs sqlglot.
    """
    try:
        column = sqlglot.parse_one(f"x.{name}", into=sqlglot.exp.Condition)
    except Exception:
        return name
    parts = column.parts if isinstance(column, sqlglot.exp.Column) else []
    regular = len(parts) == 2 and isinstance(parts[1], sqlglot.exp.Identifier) and not parts[1].quoted and parts[1].name == name
    return name.upper() if regular else name


@_quiet_sqlglot()
def expression_is_empty(expression: str) -> bool:
    """Check whether an expression holds nothing.

    Empty, whitespace, a comment or only semicolons are what the core checks
    report as empty. Without sqlglot, only an empty or whitespace-only
    expression is.
    """
    if not SQLGLOT_AVAILABLE:
        return not expression.strip()
    try:
        return all(statement is None for statement in sqlglot.parse(expression))
    except Exception:
        return False


def field_references(expression: str) -> list[FieldReference] | None:
    """Return each field reference in a mapping expression once.

    Only a standalone column is a candidate for bare field lookup. Within
    a formula we check two-part columns, leaving one-part names to the
    formula's own scope. A column inside a subquery whose table part names
    something bound in that query, or in a query around it, is left to that
    query. Correlated references to datasets still count. Mapping expressions declare no dialect,
    so the expression is parsed with the sqlglot default, as an expression
    rather than a statement, and one that does not parse comes back as None.
    A dataset named like many keywords, as in use.x, then reads as a column. A
    statement does not parse, and two expressions separated by a semicolon
    come back as None too. Needs sqlglot.
    """
    try:
        tree = sqlglot.parse_one(expression, into=sqlglot.exp.Condition)
    except Exception:
        # ParseError and TokenError for input sqlglot rejects, RecursionError
        # for deep nesting, and the parser raises AttributeError from inside
        # on token soup such as `{:}`. Every one means it did not parse.
        return None
    exp = sqlglot.exp
    if isinstance(tree, exp.Block):
        return None
    if isinstance(tree, exp.Column) and len(tree.parts) == 1 and isinstance(tree.this, exp.Identifier):
        return [FieldReference((tree.this.sql(),), (normalized_identifier(tree.this),))]
    visible = _names_visible_in_queries(tree)
    references = []
    for column in tree.find_all(exp.Column):
        parts = column.parts
        if len(parts) != 2 or not all(isinstance(p, exp.Identifier) for p in parts):
            continue
        dataset, field = (normalized_identifier(p) for p in parts)
        query = column.find_ancestor(exp.Select)
        if query is not None and dataset in visible[id(query)]:
            continue
        references.append(FieldReference(written=(parts[0].sql(), parts[1].sql()), normalized=(dataset, field)))
    return list(dict.fromkeys(references))


def _names_visible_in_queries(tree) -> dict[int, set[str]]:
    """For each SELECT in the tree, keyed by id, the names bound for a table part.

    A query binds the names of its own FROM, JOIN and WITH clauses: a table
    by its name, or by its alias when it has one, and a derived table, table
    function, VALUES list, PIVOT or CTE by its alias. An inner query also sees
    the names of the queries around it; a name bound in some other query, a
    sibling or a nested one, is not visible. Names are normalized the way the
    references are (expression_language.md).
    """
    exp = sqlglot.exp
    # Each binding node belongs to the nearest query around it. An aliased
    # table is bound by its TableAlias node, so its own name is skipped.
    bound: dict[int, set[str]] = {}
    for node in tree.find_all(exp.Table, exp.TableAlias):
        aliased_table = isinstance(node, exp.Table) and node.args.get("alias")
        if not aliased_table and isinstance(node.this, exp.Identifier):
            query = node.find_ancestor(exp.Select)
            bound.setdefault(id(query), set()).add(normalized_identifier(node.this))
    # find_all walks breadth-first, so a query comes after the queries around it.
    visible: dict[int, set[str]] = {}
    for query in tree.find_all(exp.Select):
        outer = query.find_ancestor(exp.Select)
        visible[id(query)] = bound.get(id(query), set()) | visible.get(id(outer), set())
    return visible


def resolve_document_reference(reference: dict, base: Path | None, label: str) -> tuple[dict | None, list[str]]:
    """Follow a mapping document's DocumentReference and return the document.

    The iri is read as a URI reference. One with a scheme or an authority is
    left to a catalog, and the path of any other is followed, relative to
    base, the mapping document's own directory, as ontology.md specifies. A
    reference with no iri, with a scheme, or with a relative path and no base
    comes back as None with a ValidationWarning. A path that is not a regular
    file, such as a directory, a device or a pipe, is an error and is not
    opened. So is a path that does not read as a YAML document, and a
    document not named as the reference says, but that document is still
    returned for the checks that follow.
    """
    name = reference.get("name")
    iri = reference.get("iri")
    skipped = f"cross-document checks for {label} skipped"
    if not isinstance(iri, str) or not iri:
        return None, [
            ValidationWarning(f"[Reference] Warning: {label} '{name}' has no iri, so only a catalog can resolve it: {skipped}")
        ]
    try:
        parts = urlsplit(iri)
    except ValueError as e:
        return None, [f"[Reference] {label} iri '{iri}' is not a valid URI reference: {e}"]
    if parts.scheme or parts.netloc:
        return None, [
            ValidationWarning(f"[Reference] Warning: {label} iri '{iri}' is not a path reference, so it is not read: {skipped}")
        ]
    path = Path(unquote(parts.path))
    if not path.is_absolute():
        if base is None:
            return None, [
                ValidationWarning(
                    f"[Reference] Warning: {label} iri '{iri}' is relative but the mapping "
                    f"document has no location to resolve it against: {skipped}"
                )
            ]
        path = base / path

    return _read_referenced_document(path, label, name, f"iri '{iri}'")


def _read_referenced_document(path: Path, label: str, name: str, source: str) -> tuple[dict | None, list[str]]:
    """Read a local file after resolving its IRI or taking a literal path from the CLI."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None, [f"[Reference] {label} {source} does not name a regular file"]
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return None, [f"[Reference] {label} {source} does not resolve: {e.strerror or e}"]
    except UnicodeDecodeError:
        return None, [f"[Reference] {label} {source} is not valid UTF-8 text"]
    except UnicodeEncodeError:
        # A lone surrogate, from a \ud800 escape in the iri, cannot name a file.
        return None, [f"[Reference] {label} {source} is not a valid file name"]
    except ValueError:
        # A path with an embedded NUL, from %00 in the iri, is rejected before it is opened,
        # in words that vary across Python versions.
        return None, [f"[Reference] {label} {source} does not resolve: embedded null byte"]
    try:
        document = _load_document(text, path)
    except ValueError as e:
        return None, [f"[Reference] {label} {source} is not valid JSON: {e}"]
    except yaml.YAMLError as e:
        return None, [f"[Reference] {label} {source} is not valid YAML: {str(e).split(chr(10))[0]}"]
    except RecursionError:
        return None, [f"[Reference] {label} {source} is too deeply nested to parse"]
    if not isinstance(document, dict):
        return None, [f"[Reference] {label} {source} does not hold a document"]

    errors = []
    if document.get("name") != name:
        errors.append(
            f"[Reference] {label} names '{name}' but the document at {source} is named '{document.get('name', '<unnamed>')}'"
        )
    return document, errors


@cache
def _schema_at(path: Path) -> dict | None:
    """Return the schema in a file, or None where the script runs without one."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def schema_checked_document(
    document: dict | None, schema_file: str, label: str, iri: object, half: str
) -> tuple[dict | None, list[str]]:
    """Validate a referenced document against the schema its reference promises.

    The checks that read the document assume the shapes that schema
    guarantees, so a document that fails it is dropped with one error that
    names the reference, the schema and the first schema error. The schema
    is read from this checkout, like the ones validate_schema resolves, and
    a copy of the script without it skips that half with a warning.
    """
    if document is None:
        return None, []
    schema = _schema_at(_REPO_ROOT / schema_file)
    if schema is None:
        return None, [
            ValidationWarning(
                f"[Reference] Warning: {schema_file} is not next to this script, so the {half} of {label} are not checked"
            )
        ]
    schema_errors = validate_schema(document, schema)
    if not schema_errors:
        return document, []
    first = schema_errors[0].removeprefix("[Schema] ")
    source = f"file '{iri}'" if isinstance(iri, Path) else f"iri '{iri}'"
    return None, [
        f"[Reference] {label} {source} does not validate against {schema_file} "
        f"({len(schema_errors)} error(s), the first at {first}), so its {half} are not checked"
    ]


class OntologyRelationships:
    """The relationships an ontology declares, looked up through extends.

    A name resolves on the concept or on a concept it extends, the way
    validate_ontology resolves identify_by.
    """

    def __init__(self, components: list[dict]):
        self._declared: dict[str, dict[str, dict]] = {}
        self._supertypes: dict[str, list[str]] = {}
        self._kinds: dict[str, str | None] = dict(BUILT_IN_CONCEPT_KINDS)
        self._identifiers: dict[str, list[str]] = {}
        for component in components:
            # validate_ontology also accepts fragments with schema errors.
            concept = component.get("name")
            if not isinstance(concept, str):
                continue
            self._declared.setdefault(concept, {}).update(
                (r["name"], r)
                for r in as_list(component.get("relationships"))
                if isinstance(r, dict) and isinstance(r.get("name"), str)
            )
            self._supertypes.setdefault(concept, []).extend(s for s in as_list(component.get("extends")) if isinstance(s, str))
            concept_kind = component.get("type")
            if concept_kind in ("EntityType", "ValueType"):
                known_kind = self._kinds.setdefault(concept, concept_kind)
                if known_kind != concept_kind and concept not in BUILT_IN_CONCEPT_KINDS:
                    self._kinds[concept] = None
            if concept_kind != "ValueType":
                self._identifiers[concept] = component.get("identify_by", [])

    def is_value_type(self, concept: str) -> bool:
        return self._kinds.get(concept) == "ValueType"

    def ancestors(self, concept: str) -> list[str]:
        """Return the concept followed by every concept it extends, each once.

        Supertypes are walked depth first in the order extends lists them, as the
        converters' lookup_concept_relationship does.
        """
        found, pending, seen = [], [concept], set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            found.append(current)
            pending.extend(reversed(self._supertypes.get(current, [])))
        return found

    def is_entity_type(self, concept: str) -> bool:
        """Return whether the concept is an entity type, the built-in Any included."""
        return self._kinds.get(concept) == "EntityType"

    def find(self, concept: str, name: str) -> dict | None:
        for current in self.ancestors(concept):
            if name in self._declared.get(current, {}):
                return self._declared[current][name]
        return None

    def allows_expression_only(self, concept: str) -> bool:
        """Return whether one expression can identify an object of this concept."""
        if self.is_value_type(concept):
            return True
        # The first identify_by up the extends chain, in the order ancestors()
        # walks it: a subtype without its own preferred identifier is referenced
        # the way its supertype is. Its names resolve on the concept that declares
        # it, so a relationship of the same name elsewhere does not replace them.
        declaring = next((c for c in self.ancestors(concept) if self._identifiers.get(c)), None)
        if declaring is None or len(self._identifiers[declaring]) != 1:
            return False
        relationship = self.find(declaring, self._identifiers[declaring][0])
        roles = relationship.get("roles", []) if relationship else []
        # The entity plays the implicit first role of a binary relationship.
        return len(roles) == 1 and isinstance(roles[0], dict) and self.is_value_type(roles[0].get("concept"))


def validate_mapping(data: dict, base: Path | None, *, local_files: Mapping[str, Path] | None = None) -> list[str]:
    """Cross-check a mapping document against the two documents it references.

    ontology_ref and semantic_model_ref must name the documents they point at,
    every concept the mapping names must be declared in that ontology or be a
    built-in concept, every relationship a referent or link mapping names must
    be declared on the concept whose mapping names it, directly or through
    extends, a referent mapping must map an entity type through a binary
    relationship, whose other role its nested referent mappings resolve on, a
    link mapping must name one at the level its arity calls for, a link object's
    concept being that relationship's last role (the mapped concept at the root)
    or related to it through extends either way, Any included, a child
    relationship's tuple extending its parent's, an expression alone mapping a
    value type or an entity with a simple identifier, its own or inherited
    through extends, and every dataset.field must identify a single dataset
    declaring that field. A standalone bare field cannot match multiple
    datasets. Compare identifiers the way expression_language.md does: regular
    ones without regard to case, quoted ones as written, and the model's names
    the way a reference to them reads (declared_name). A dataset that declares
    no fields list exposes no fields (spec.md, Name Resolution). An empty
    expression is an error, as in the core checks, and one that does not parse
    as a SQL expression is skipped with a warning, as is every one when sqlglot
    is missing.
    Relative iri are read from base, the mapping document's own directory. A
    reference that cannot be followed, or whose document fails its schema,
    skips its half of the checks, see resolve_document_reference and
    schema_checked_document.
    """
    if not isinstance(data, dict) or "concept_mappings" not in data:
        return []

    errors = []

    def referenced_document(label: str, schema_file: str, half: str) -> dict | None:
        reference = data.get(label) or {}
        path = local_files.get(label) if local_files else None
        if path is None:
            document, diagnostics = resolve_document_reference(reference, base, label)
        else:
            if "iri" in reference:
                errors.append(f"[Reference] {label} already has an iri, cannot supply a local file")
                return None
            document, diagnostics = _read_referenced_document(path, label, reference.get("name"), f"file '{path}'")
        errors.extend(diagnostics)
        document, diagnostics = schema_checked_document(document, schema_file, label, path or reference.get("iri"), half)
        errors.extend(diagnostics)
        return document

    ontology = referenced_document("ontology_ref", "ontology/ontology.json", "concepts")
    model = referenced_document("semantic_model_ref", "core-spec/ossie-schema.json", "fields")

    # Too old, not missing: validate_document already warned about that.
    if model is not None and not SQLGLOT_AVAILABLE and not SQLGLOT_TOO_OLD:
        errors.append(_MAPPING_FIELDS_UNCHECKED)
    errors.extend(validate_concept_mappings(data["concept_mappings"], ontology, model))
    return errors


def validate_concept_mappings(
    concept_mappings: object, ontology: dict | None, model: dict | None, root: str = "concept_mappings"
) -> list[str]:
    """Cross-check concept mappings against an ontology and a semantic model.

    These are the checks validate_mapping describes, once both documents are in
    hand and have passed their schemas. Either may be None, which turns off its
    half of the checks; without sqlglot the fields are not checked either, and
    the caller says so. root starts the path on every diagnostic.
    """
    errors = []
    # None means that half of the checks is off: the document was not followed
    # or is not the kind of document the reference promises.
    concepts = None
    relationships = None
    if ontology is not None:
        concepts = {c["name"] for c in ontology["concepts"]} | BUILT_IN_CONCEPTS
        relationships = OntologyRelationships(ontology["concepts"])
    # A qualifier must identify one dataset before we look up its field.
    # Count owners separately so a unique bare field can still resolve.
    datasets = None
    owners: Counter[str] = Counter()
    if model is not None and SQLGLOT_AVAILABLE:
        datasets = {}
        for dataset in model["datasets"]:
            key = declared_name(dataset["name"])
            fields = {declared_name(f["name"]) for f in dataset.get("fields", [])}
            datasets.setdefault(key, []).append((dataset["name"], fields))
            owners.update(fields)

    def visit(node: object, path: str) -> None:
        if isinstance(node, dict):
            concept = node.get("concept")
            if concepts is not None and isinstance(concept, str) and concept not in concepts:
                errors.append(f"[Reference] {path}: concept '{concept}' is not declared in the ontology")
            expression = node.get("expression")
            if isinstance(expression, str) and expression_is_empty(expression):
                errors.append(f"[Reference] {path}: expression is empty")
            elif datasets is not None and isinstance(expression, str):
                references = field_references(expression)
                if references is None:
                    errors.append(
                        ValidationWarning(
                            f"[Reference] Warning: {path}: expression does not parse as a SQL "
                            f"expression, so the fields it names are not checked"
                        )
                    )
                for reference in references or []:
                    if len(reference.normalized) == 1:
                        if owners[reference.normalized[0]] > 1:
                            errors.append(f"[Reference] {path}: field '{reference.text}' is ambiguous across datasets")
                        continue
                    dataset, field = reference.normalized
                    candidates = datasets.get(dataset)
                    if not candidates:
                        errors.append(
                            f"[Reference] {path}: expression names '{reference.text}' but "
                            f"the semantic model declares no dataset '{reference.written[0]}'"
                        )
                    elif len(candidates) > 1:
                        errors.append(
                            f"[Reference] {path}: expression names '{reference.text}' but "
                            f"dataset '{reference.written[0]}' is ambiguous"
                        )
                    elif field not in candidates[0][1]:
                        errors.append(
                            f"[Reference] {path}: expression names '{reference.text}' but "
                            f"dataset '{candidates[0][0]}' declares no field '{reference.written[1]}'"
                        )
            for key, value in node.items():
                visit(value, f"{path} -> {key}")
        elif isinstance(node, list):
            for index, item in enumerate(node):
                visit(item, f"{path} -> {index}")

    visit(concept_mappings, root)
    if relationships is not None:
        errors.extend(mapping_relationship_errors(concept_mappings, concepts, relationships, root))
    return errors


def mapping_relationship_errors(
    concept_mappings: object, concepts: set, relationships: OntologyRelationships, root: str = "concept_mappings"
) -> list[str]:
    """Report the relationships and identifiers of a mapping that do not fit its ontology.

    A referent mapping maps an entity type and names a binary relationship of
    that concept. Its nested referent mappings name relationships of the concept
    that plays the last role of that relationship. A link mapping names a
    relationship of the concept mapping's concept, at the level that matches the
    relationship's arity. Its root maps that concept and a child maps the
    objects in the last position of its relationship's links, and an object
    mapping that names a concept itself maps that concept instead, at the root
    as well, which must be that last role or related to it through extends (a
    subtype or a supertype, and Any for every entity type). A child
    relationship's tuple must extend its parent's, comparing each position the
    same way. An explicit concept on an unnamed link constrains its position
    in each descendant tuple. A relationship named at the wrong level gets the arity error
    alone, without the role check below the root (ontology.md, Object mappings
    and Link mappings). A relationship written as Concept.name names the concept
    being mapped or one it extends, as in the spec examples. An expression
    without referent mappings maps a value type or an entity with a simple
    identifier (OntologyRelationships.allows_expression_only).
    """
    errors = []

    def role_concept(relationship: dict | None) -> str | None:
        roles = as_list(relationship.get("roles")) if relationship else []
        last = roles[-1] if roles else None
        concept = last.get("concept") if isinstance(last, dict) else None
        return concept if isinstance(concept, str) else None

    def role_concepts(relationship: dict) -> list[str] | None:
        names = []
        for role in as_list(relationship.get("roles")):
            player = role.get("concept") if isinstance(role, dict) else None
            if not isinstance(player, str):
                return None
            names.append(player)
        return names

    def related_through_extends(left: str, right: str) -> bool:
        """Whether *left* and *right* are the same concept or one extends the other.

        Every entity type implicitly extends the built-in Any (ontology.md, Extends),
        which no ontology declares, so Any is related to every entity type.
        """
        if "Any" in (left, right):
            return relationships.is_entity_type(right if left == "Any" else left)
        return left in relationships.ancestors(right) or right in relationships.ancestors(left)

    def resolve(concept: str | None, name: object, path: str) -> dict | None:
        if concept is None or not isinstance(name, str):
            return None
        written = name
        if "." in name:
            prefix, name = name.split(".", 1)
            if prefix not in concepts:
                errors.append(
                    f"[Reference] {path}: relationship '{written}' names concept '{prefix}', "
                    f"which is not declared in the ontology"
                )
                return None
            if prefix not in relationships.ancestors(concept):
                errors.append(
                    f"[Reference] {path}: relationship '{written}' names concept '{prefix}' but this mapping maps '{concept}'"
                )
                return None
            concept = prefix
        relationship = relationships.find(concept, name)
        if relationship is None:
            errors.append(
                f"[Reference] {path}: relationship '{written}' is not declared on concept '{concept}' or a concept it extends"
            )
        return relationship

    def check_identifier(node: dict, concept: str | None, path: str) -> None:
        if "referent_mappings" not in node:
            if "expression" in node and concept in concepts and not relationships.allows_expression_only(concept):
                errors.append(f"[Reference] {path}: entity '{concept}' has no simple identifier and requires referent_mappings")
            return
        if concept in concepts and relationships.is_value_type(concept):
            errors.append(f"[Reference] {path}: value type '{concept}' cannot be mapped with referent_mappings")
            return
        for index, referent in enumerate(as_list(node.get("referent_mappings"))):
            if not isinstance(referent, dict):
                continue
            here = f"{path} -> referent_mappings -> {index}"
            relationship = resolve(concept, referent.get("relationship"), here)
            if relationship is None:
                continue
            # The mapped concept plays the implicit first role of an identifying relationship.
            arity = len(as_list(relationship.get("roles"))) + 1
            if arity != 2:
                errors.append(
                    f"[Reference] {here}: relationship '{referent['relationship']}' has arity {arity} "
                    "but a referent mapping requires a binary relationship"
                )
                continue
            check_identifier(referent, role_concept(relationship), here)

    def check_object_mapping(node: object, concept: str | None, path: str) -> None:
        if not isinstance(node, dict):
            return
        named = node.get("concept")
        if isinstance(named, str):
            # An undeclared concept is reported by the concept check alone.
            if named not in concepts:
                return
            concept = named
        check_identifier(node, concept, path)

    def check_link_mapping(
        node: object,
        concept: str,
        path: str,
        level: int,
        prefix: tuple[str, ...] = (),
        unnamed: tuple[tuple[int, str], ...] = (),
    ) -> None:
        if not isinstance(node, dict):
            return
        relationship = resolve(concept, node.get("relationship"), path)
        next_prefix = prefix
        arity_matches = False
        if relationship is not None:
            arity = len(as_list(relationship.get("roles"))) + 1
            if arity != level:
                errors.append(
                    f"[Reference] {path}: relationship '{node['relationship']}' has arity {arity} but is named at level {level}"
                )
            else:
                arity_matches = True
                extras = role_concepts(relationship)
                if extras is not None:
                    this_tuple = (concept, *extras)
                    if prefix and any(
                        not related_through_extends(have, role)
                        for have, role in zip(prefix, this_tuple[: len(prefix)], strict=True)
                    ):
                        errors.append(
                            f"[Reference] {path}: relationship '{node['relationship']}' "
                            f"does not extend the parent tuple ({', '.join(prefix)})"
                        )
                    for position, player in unnamed:
                        role = this_tuple[position - 1]
                        if not related_through_extends(player, role):
                            errors.append(
                                f"[Reference] {path}: concept '{player}' from the unnamed link does not play role '{role}' "
                                f"at position {position} of relationship '{node['relationship']}'"
                            )
                    next_prefix = this_tuple
        expected_last = concept if level == 1 else role_concept(relationship)
        # The root maps the concept mapping's concept whatever relationship it names. Below
        # it, a relationship named at the wrong level has no role for the object to fill, so
        # the arity error is reported alone.
        check_role = level == 1 or arity_matches
        object_mapping = node.get("object_mapping")
        named = object_mapping.get("concept") if isinstance(object_mapping, dict) else None
        if (
            check_role
            and isinstance(named, str)
            and named in concepts
            and expected_last
            and not related_through_extends(named, expected_last)
        ):
            errors.append(f"[Reference] {path} -> object_mapping: concept '{named}' does not play role '{expected_last}'")
        check_object_mapping(object_mapping, expected_last, f"{path} -> object_mapping")
        # An unnamed link still supplies an object at its level. Leave inferred positions unconstrained.
        if level > 1 and "relationship" not in node and isinstance(named, str) and named in concepts:
            unnamed = (*unnamed, (level, named))
        for index, child in enumerate(as_list(node.get("children"))):
            check_link_mapping(child, concept, f"{path} -> children -> {index}", level + 1, next_prefix, unnamed)

    for index, concept_mapping in enumerate(as_list(concept_mappings)):
        if not isinstance(concept_mapping, dict):
            continue
        concept = concept_mapping.get("concept")
        # An undeclared concept is reported by the concept check and has nothing to resolve on.
        if not isinstance(concept, str) or concept not in concepts:
            continue
        path = f"{root} -> {index}"
        for j, node in enumerate(as_list(concept_mapping.get("object_mappings"))):
            check_object_mapping(node, concept, f"{path} -> object_mappings -> {j}")
        for j, node in enumerate(as_list(concept_mapping.get("link_mappings"))):
            check_link_mapping(node, concept, f"{path} -> link_mappings -> {j}", level=1)
    return errors


# A string source that is plainly a table name: parts with no whitespace, quotes
# or punctuation, joined by ".". Parts exclude ".", so a match runs in linear time.
_DOTTED_NAME_PART = "[^.\\s\"'`\\[\\]();,]+"
_DOTTED_NAME_SOURCE = re.compile(f"{_DOTTED_NAME_PART}(?:\\.{_DOTTED_NAME_PART})*")


def dataset_is_base(dataset: dict) -> bool | None:
    """Return whether a dataset's own source names a table or view.

    True is a base dataset: a kind table source or a string that is a plain
    dotted name (deployment/deployment.md, Base and Derived Datasets). False
    is a derived dataset, whose string source is a query. None when neither
    can be told: the interpretation of a string is consumer-specific (spec.md,
    Source), so one that is neither, such as a quoted name or VALUES (...), is
    not held to the binding rules here.
    """
    source = dataset.get("source")
    if isinstance(source, str):
        if _is_query_source(source):
            return False
        return True if _DOTTED_NAME_SOURCE.fullmatch(source) else None
    if isinstance(source, dict):
        return source.get("kind") == "table"
    return None


def required_source_interface(dataset: dict) -> tuple[frozenset[str], frozenset[str]] | None:
    """Return the portable required source interface of one dataset.

    The columns are the source columns the dataset's portable field
    expressions name, plus every source.column a portable dataset-scoped
    metric names outside AGG; the measures are the source measures named in
    AGG(source.measure) calls (deployment/deployment.md, The Required Source
    Interface). Names come back in normalized identifier form, the form a
    deployment's map keys are written in. None when the interface cannot be
    told: sqlglot is unavailable, a portable expression does not parse, or a
    member also carries a non-portable dialect entry, whose dependencies only
    a consumer of that dialect can derive.
    """
    if not SQLGLOT_AVAILABLE:
        return None
    columns: set[str] = set()
    measures: set[str] = set()
    dataset_name = dataset.get("name", "<unnamed>")
    field_names = _expression_field_names(dataset, PORTABLE_DIALECT)
    members = [("field", field) for field in as_list(dataset.get("fields"))]
    members += [("dataset_metric", metric) for metric in as_list(dataset.get("metrics"))]
    for kind, member in members:
        if not isinstance(member, dict):
            continue
        # An opaque OSSIE_SQL_2026 entry is a dialect entry like any other
        # (spec_changes.md, #868): its dependencies are just as unknown here.
        if any(
            e.dialect != PORTABLE_DIALECT or e.opaque for e in read_expressions(member, kind, dataset_name, include_opaque=True)
        ):
            return None
        for expression in read_expressions(member, kind, dataset_name, PORTABLE_DIALECT):
            tree, _ = _parse_sql_expression(expression.text, PORTABLE_DIALECT, expression.label())
            if tree is None:
                return None
            inside_agg: set[int] = set()
            if kind == "dataset_metric":
                for call in tree.find_all(exp.Agg):
                    arg = call.this
                    if source_agg_problem(call, field_names) is None and isinstance(arg, exp.Column):
                        measures.add(normalized_identifier(_column_idents(arg)[-1]))
                    inside_agg.update(id(c) for c in call.find_all(exp.Column))
            for col in iter_columns(tree, PORTABLE_DIALECT):
                if id(col) in inside_agg:
                    continue
                idents = _column_idents(col)
                if not idents:
                    continue
                if kind == "field":
                    # A field expression's identifiers name source columns
                    # (spec.md, Name Resolution); a qualified one is reported
                    # by the field checks and read by nothing.
                    if not col.table:
                        columns.add(normalized_identifier(idents[-1]))
                elif (
                    col.table and not col.db and _sql_ident(idents[0]) == SOURCE_QUALIFIER and SOURCE_QUALIFIER not in field_names
                ):
                    columns.add(normalized_identifier(idents[-1]))
    return frozenset(columns), frozenset(measures)


def _table_source_parts(source) -> tuple[str, ...] | None:
    """Return the name parts of a table source, exactly as written.

    A plain dotted name splits on its dots; a kind table source lists its
    parts. Any other shape, including a query string, is None.
    """
    if isinstance(source, str):
        if _DOTTED_NAME_SOURCE.fullmatch(source):
            return tuple(source.split("."))
        return None
    if isinstance(source, dict) and source.get("kind") == "table":
        parts = as_list(source.get("identifier"))
        return tuple(parts) if parts and all(isinstance(part, str) for part in parts) else None
    return None


def _ctes_in_scope(table) -> set[tuple[str, bool]]:
    """Return (written name, quoted) of the CTEs visible to a table reference.

    A CTE binds references in the query it is attached to and, among its
    sibling CTE definitions, in the ones declared after it; under WITH
    RECURSIVE a definition also sees itself and its later siblings
    (PostgreSQL, SELECT, WITH clause). A CTE of an unrelated scope binds
    nothing. So only WITH clauses found on the reference's own ancestors
    count, and a non-recursive one entered through a CTE definition offers
    that definition only the CTEs before it. Engines without a RECURSIVE
    keyword read a self-reference as recursion where this reads a relation;
    the caller's check warns rather than fails, so that ambiguity stays a
    reviewable warning instead of a silent read of the original relation.
    """
    exp = sqlglot.exp
    names: set[tuple[str, bool]] = set()
    child = table
    seen: set[int] = set()
    node = table.parent
    while node is not None:
        with_ = node if isinstance(node, exp.With) else (node.args.get("with") or node.args.get("with_"))
        if isinstance(with_, exp.With) and id(with_) not in seen:
            seen.add(id(with_))
            ctes = with_.expressions
            if node is with_ and isinstance(child, exp.CTE) and not with_.args.get("recursive"):
                # The reference sits inside a non-recursive CTE definition:
                # it sees only the CTEs declared before its own.
                index = next((i for i, cte in enumerate(ctes) if cte is child), len(ctes))
                ctes = ctes[:index]
            for cte in ctes:
                alias = cte.args.get("alias")
                ident = alias.this if isinstance(alias, exp.TableAlias) else None
                if isinstance(ident, exp.Identifier) and ident.name:
                    names.add((ident.name, bool(ident.quoted)))
        child = node
        node = node.parent
    return names


def _cte_binds(ident, aliases: set[tuple[str, bool]]) -> bool:
    """Say whether a one-part reference is bound by one of the visible CTEs.

    The query names no dialect, so a reference counts as bound only when it
    binds in every engine: two unquoted names compare folded to upper case,
    since each engine folds both the same way, and two quoted names compare
    as written. A quoted name next to an unquoted one binds under one
    engine's folding convention and not another's (lower in PostgreSQL,
    upper in Snowflake), so the pair is read as the original relation and
    becomes the caller's reviewable warning rather than a suppression that
    is wrong somewhere.
    """
    for name, quoted in aliases:
        if quoted != bool(ident.quoted):
            continue
        if name == ident.name or (not quoted and name.upper() == ident.name.upper()):
            return True
    return False


@_quiet_sqlglot()
def _query_relations(query: str) -> frozenset[tuple[str, ...]]:
    """Return the relations a query reads, as upper-folded identifier part tuples.

    A one-part reference that names a CTE visible in its own scope is bound
    there, not read from storage; a CTE of some other scope does not bind it.
    Needs sqlglot; without it, or when the query does not parse, the query
    reads as no relations, so the check that uses this degrades to silence
    rather than guessing.
    """
    if not SQLGLOT_AVAILABLE:
        return frozenset()
    try:
        statements = sqlglot.parse(query)
    except Exception:
        return frozenset()
    exp = sqlglot.exp
    relations = set()
    for tree in statements:
        if tree is None:
            continue
        for table in tree.find_all(exp.Table):
            idents = [part for part in table.parts if isinstance(part, exp.Identifier)]
            if not idents or len(idents) != len(table.parts):
                continue
            parts = tuple(ident.name.upper() for ident in idents)
            if len(idents) == 1 and _cte_binds(idents[0], _ctes_in_scope(table)):
                continue
            relations.add(parts)
    return frozenset(relations)


def validate_deployment(data: dict, base: Path | None) -> list[str]:
    """Cross-check a deployment document against the model it references.

    semantic_model_ref must name the document it points at, every binding must
    name a base dataset of that model, exactly as the model declares it, no
    dataset may be bound twice, every base dataset must have a binding, and a
    derived dataset must have none (deployment/deployment.md, Stage 2 Rules).
    A binding's own source must name a table or view, so a query is an error
    there. Where the portable required source interface of a dataset can be
    derived, a columns or measures entry that matches none of its members is a
    warning, the first sign that the model moved on without its deployment. A derived
    dataset's query whose text reads a relation this deployment retargets,
    the declared source of a base dataset bound to a different relation, is
    a warning too: the query is not retargeted, so it still reads the
    original relation (deployment/deployment.md, Stage 2 Rules). Identifier
    parts compare folded to upper case there, and the check needs sqlglot:
    without it, or when a query does not parse, it stays silent.
    Relative iri are read from base, the deployment document's own directory.
    A reference that cannot be followed, or whose document fails its schema,
    skips the cross-checks, see resolve_document_reference and
    schema_checked_document.
    """
    if not isinstance(data, dict) or "sources" not in data or "semantic_model_ref" not in data:
        return []

    errors: list[str] = []
    for binding in as_list(data.get("sources")):
        if not isinstance(binding, dict):
            continue
        source = binding.get("source")
        if isinstance(source, str) and _is_query_source(source):
            errors.append(
                f"[Binding] Binding for dataset '{binding.get('dataset', '<unnamed>')}' has a query "
                f"as its source. A deployment binds tables and views; a query cannot be retargeted "
                f"in this version."
            )

    model_ref = data.get("semantic_model_ref") or {}
    model, diagnostics = resolve_document_reference(model_ref, base, "semantic_model_ref")
    errors.extend(diagnostics)
    model, diagnostics = schema_checked_document(
        model, "core-spec/ossie-schema.json", "semantic_model_ref", model_ref.get("iri"), "bindings"
    )
    errors.extend(diagnostics)
    if model is None:
        return errors

    model_name = model.get("name", "<unnamed>")
    datasets = {d["name"]: d for d in model["datasets"]}
    bound: set[str] = set()
    for binding in as_list(data.get("sources")):
        if not isinstance(binding, dict):
            continue
        name = binding.get("dataset")
        dataset = datasets.get(name)
        if dataset is None:
            errors.append(f"[Binding] Binding names dataset '{name}', which model '{model_name}' does not declare")
            continue
        if name in bound:
            errors.append(f"[Binding] Dataset '{name}' is bound more than once")
        bound.add(name)
        if dataset_is_base(dataset) is False:
            errors.append(
                f"[Binding] Dataset '{name}' is a derived dataset: its source is a query, and a "
                f"deployment binds base datasets only. A query cannot be retargeted in this version."
            )
            continue
        interface = required_source_interface(dataset)
        if interface is None:
            continue
        columns, measures = interface
        for map_key, known, kind_label in (("columns", columns, "column"), ("measures", measures, "measure")):
            mapping = binding.get(map_key)
            if not isinstance(mapping, dict):
                continue
            for entry in mapping:
                if entry not in known:
                    errors.append(
                        ValidationWarning(
                            f"[Binding] Warning: {map_key} entry '{entry}' on dataset '{name}' matches "
                            f"no source {kind_label} the dataset's portable expressions name, so it "
                            f"renames nothing; the model may have moved on without this deployment"
                        )
                    )
    for name, dataset in datasets.items():
        if dataset_is_base(dataset) and name not in bound:
            errors.append(
                f"[Binding] Base dataset '{name}' has no binding; a deployment binds every base dataset of model '{model_name}'"
            )

    retargeted: dict[tuple[str, ...], tuple[str, str]] = {}
    for binding in as_list(data.get("sources")):
        if not isinstance(binding, dict):
            continue
        dataset = datasets.get(binding.get("dataset"))
        if dataset is None or dataset_is_base(dataset) is not True:
            continue
        declared = _table_source_parts(dataset.get("source"))
        target = _table_source_parts(binding.get("source"))
        if declared is None or target is None:
            continue
        folded = tuple(part.upper() for part in declared)
        if folded != tuple(part.upper() for part in target):
            retargeted[folded] = (binding["dataset"], ".".join(declared))
    if retargeted:
        for name, dataset in datasets.items():
            if dataset_is_base(dataset) is not False:
                continue
            for relation in sorted(_query_relations(dataset.get("source", ""))):
                hit = retargeted.get(relation)
                if hit is not None:
                    base_name, declared_text = hit
                    errors.append(
                        ValidationWarning(
                            f"[Binding] Warning: derived dataset '{name}' reads '{declared_text}', the "
                            f"declared source of base dataset '{base_name}', which this deployment binds "
                            f"to a different relation; a query is not retargeted, so it still reads the "
                            f"original relation"
                        )
                    )
    return errors


VENDOR_VALIDATOR_GROUP = "ossie.vendor_validators"


@dataclass(frozen=True)
class ExtensionSite:
    """Where a nonportable_extensions entry sits in a semantic model or a mapping document."""

    kind: Literal["model", "dataset", "field", "metric", "relationship", "mapping"]
    name: str
    dataset: str | None = None  # the owning dataset of a field or a dataset-scoped metric
    # A copy of the object the entry sits on, see without_extensions(). Two sites
    # are the same site whatever their copies hold.
    node: dict[str, object] | None = dataclasses.field(default=None, compare=False, repr=False)


# A finding is a message, which is an error, or a dict with a message and an
# optional severity, "error" or "warning".
VendorFinding = str | Mapping[str, object]

# A vendor validator receives a copy of the data object of one nonportable_extensions
# entry and the site it sits at, and returns the findings to report there.
VendorValidator = Callable[[dict[str, object], ExtensionSite], Iterable[VendorFinding] | VendorFinding | None]


def load_vendor_validators(names: list[str]) -> dict[str, VendorValidator] | None:
    """Resolve each vendor token to its registered validator, or report and return None.

    A validator is registered under the entry point group ossie.vendor_validators
    with the vendor token as its name. The names are matched exactly, like the
    tokens in extensions/vendors.md.
    """
    if not names:
        return {}
    names = list(dict.fromkeys(names))
    registered: dict[str, list[EntryPoint]] = {}
    for entry_point in entry_points(group=VENDOR_VALIDATOR_GROUP):
        registered.setdefault(entry_point.name, []).append(entry_point)
    validators: dict[str, VendorValidator] = {}
    failed = False
    for name in names:
        candidates = registered.get(name, [])
        if not candidates:
            print(f"Error: No validator is installed for vendor '{name}' (entry point group {VENDOR_VALIDATOR_GROUP}).")
            print(
                "Install the vendor's package in the environment this script runs in, for a uv run: "
                f"uv run --with <package> validation/validate.py --vendor {name} <file>"
            )
            failed = True
            continue
        if len(candidates) > 1:
            where = ", ".join(sorted(ep.value for ep in candidates))
            print(f"Error: More than one validator is installed for vendor '{name}': {where}")
            failed = True
            continue
        entry_point = candidates[0]
        try:
            validator = entry_point.load()
        except (Exception, SystemExit) as e:
            # The package is installed but its entry point does not import, or exits on
            # import as a CLI module parsing sys.argv does. Name both so the vendor can
            # fix the registration, and keep the traceback on stderr.
            print(f"Error: Could not load the validator for vendor '{name}' from {entry_point.value}: {type(e).__name__}: {e}")
            traceback.print_exc()
            failed = True
            continue
        if not callable(validator):
            print(f"Error: The validator for vendor '{name}' ({entry_point.value}) is not callable")
            failed = True
            continue
        validators[name] = validator
    return None if failed else validators


def iter_nonportable_extensions(document: dict) -> Iterator[tuple[ExtensionSite, dict, dict]]:
    """Yield (site, owner, entry) for every nonportable_extensions entry in a document.

    The schema places nonportable_extensions on a semantic model, its datasets,
    their fields and dataset-scoped metrics, the model-scoped metrics and the
    relationships. A mapping document carries them at its top level only. An
    ontology document has none on the ontology itself; each ontology_mappings
    semantic_model is walked as a core document. owner is the object the entry
    sits on, as it is in the document, and the site has no node.
    """

    def entries(owner: dict, site: ExtensionSite) -> Iterator[tuple[ExtensionSite, dict, dict]]:
        for entry in as_list(owner.get("nonportable_extensions")):
            if isinstance(entry, dict):
                yield site, owner, entry

    def name_of(node: dict, index: int) -> str:
        name = node.get("name")
        return name if isinstance(name, str) else f"#{index}"

    def model_entries(model: dict) -> Iterator[tuple[ExtensionSite, dict, dict]]:
        yield from entries(model, ExtensionSite("model", document_name_of(model)))
        for i, dataset in enumerate(as_list(model.get("datasets"))):
            if not isinstance(dataset, dict):
                continue
            dataset_name = name_of(dataset, i)
            yield from entries(dataset, ExtensionSite("dataset", dataset_name))
            for j, field in enumerate(as_list(dataset.get("fields"))):
                if isinstance(field, dict):
                    yield from entries(field, ExtensionSite("field", name_of(field, j), dataset_name))
            for j, metric in enumerate(as_list(dataset.get("metrics"))):
                if isinstance(metric, dict):
                    yield from entries(metric, ExtensionSite("metric", name_of(metric, j), dataset_name))
        for i, metric in enumerate(as_list(model.get("metrics"))):
            if isinstance(metric, dict):
                yield from entries(metric, ExtensionSite("metric", name_of(metric, i)))
        for i, relationship in enumerate(as_list(model.get("relationships"))):
            if isinstance(relationship, dict):
                yield from entries(relationship, ExtensionSite("relationship", name_of(relationship, i)))

    if "concept_mappings" in document:
        yield from entries(document, ExtensionSite("mapping", document_name_of(document)))
        return
    if "datasets" in document:
        yield from model_entries(document)
        return
    for _, model in embedded_semantic_models(document):
        yield from model_entries(model)


def without_extensions(owner: dict) -> dict:
    """Copy owner deeply, without the nonportable_extensions on it or on the objects nested in it.

    Only the lists of _EXTENSION_CONTAINERS are followed, so a key of that name
    elsewhere, under ai_context for one, is kept as the document has it.
    """
    node = copy.deepcopy(owner)
    # seen only matters on a direct call: a document the schema accepted has no
    # object that holds itself through these lists.
    pending, seen = [node], set()
    while pending:
        holder = pending.pop()
        if not isinstance(holder, dict) or id(holder) in seen:
            continue
        seen.add(id(holder))
        holder.pop("nonportable_extensions", None)
        for key in _EXTENSION_CONTAINERS:
            pending.extend(as_list(holder.get(key)))
    return node


def document_name_of(document: dict) -> str:
    name = document.get("name")
    return name if isinstance(name, str) else "<unnamed>"


def site_label(site: ExtensionSite, document_name: str) -> str:
    """Name the site the way the model checks do: Field 'orders.amount' in model 'sales'.

    A model or a mapping document is named by itself: Mapping 'sales_mapping'.
    """
    if site.kind in ("model", "mapping"):
        return f"{site.kind.capitalize()} '{site.name}'"
    name = f"{site.dataset}.{site.name}" if site.dataset else site.name
    return f"{site.kind.capitalize()} '{name}' in model '{document_name}'"


def _vendor_extension_documents(document: dict) -> Iterator[tuple[str, dict]]:
    """Yield the documents whose entries a vendor validator should see, with a path prefix.

    A semantic model or a mapping document is itself. An ontology document has
    no entries on the ontology; each ontology_mappings semantic_model is one
    document, prefixed ontology_mappings -> i -> semantic_model.
    """
    if "concept_mappings" in document or "datasets" in document:
        yield "", document
    else:
        yield from embedded_semantic_models(document)


def validate_vendor_extensions(document: dict, validators: Mapping[str, VendorValidator]) -> list[str]:
    """Hand each named vendor's nonportable_extensions payloads to that vendor's validator.

    A validator receives its own copy of the data object, so what it does to one
    payload cannot reach another entry that shares it through a YAML alias, and
    its own copy of the object the entry sits on, which carries no entries.
    Entries of vendors that were not named are not handed over. A finding with
    the severity "warning" is returned as a ValidationWarning; every other
    finding is an error. A validator that raises, or exits, is reported against
    its vendor instead of ending the file's report, with the traceback on stderr
    like a built-in check that raises. Ontology documents hand over each
    ontology_mappings semantic_model, with that mapping path on every diagnostic.
    """
    errors: list[str] = []
    for path, target in _vendor_extension_documents(document):
        errors.extend(_validate_vendor_entries(target, validators, path))
    return errors


def _validate_vendor_entries(document: dict, validators: Mapping[str, VendorValidator], path: str) -> list[str]:
    """Hand over the entries of one document, with path, unless it is empty, before each site."""
    errors: list[str] = []
    document_name = document_name_of(document)
    for site, owner, entry in iter_nonportable_extensions(document):
        vendor = entry.get("vendor_name")
        validator = validators.get(vendor) if isinstance(vendor, str) else None
        if validator is None:
            continue
        label = site_label(site, document_name)
        if path:
            label = f"{path}: {label}"
        prefix = f"[Vendor {vendor}] {label}"
        # data that is not an object fails the schema first; a direct call on an unvetted
        # document still gets a report, and the validator still gets an object.
        payload = entry.get("data")
        if not isinstance(payload, dict):
            errors.append(f"{prefix}: data is not an object")
            continue
        handed = dataclasses.replace(site, node=without_extensions(owner))
        # A single finding is one finding, and None, "" or {} is none, so a validator that
        # returns its one finding or falls off the end is read as it was written. Reading
        # the findings can run the validator's code too, so it happens in here.
        try:
            result = validator(copy.deepcopy(payload), handed)
            if isinstance(result, (str, Mapping)) or not isinstance(result, Iterable):
                returned = [result] if result else []
            else:
                returned = list(result)
            findings = [read_vendor_finding(finding) for finding in returned]
        except (Exception, SystemExit) as e:
            # A validator built on a converter's CLI code can call sys.exit(); that must
            # not end the run or pass the file.
            detail = f": {e}" if str(e) else ""
            errors.append(f"{prefix}: validator raised {type(e).__name__}{detail}")
            traceback.print_exc()
            continue
        for severity, message in findings:
            if severity == "warning":
                errors.append(ValidationWarning(f"[Vendor {vendor}] Warning: {label}: {message}"))
            else:
                errors.append(f"{prefix}: {message}")
    return errors


def read_vendor_finding(finding: object) -> tuple[str, str]:
    """Read a finding as (severity, message); one of another shape is an error that says so."""
    if isinstance(finding, str):
        text = str(finding)
        if not text.strip():
            return "error", f"validator returned a finding with an empty message: {text!r}"
        return "error", text
    if not isinstance(finding, Mapping):
        return "error", f"validator returned a finding that is neither a string nor a dict: {finding!r}"
    fields = dict(finding)
    message, severity = fields.get("message"), fields.get("severity", "error")
    unknown = sorted(str(key) for key in fields if key not in ("message", "severity"))
    if not isinstance(message, str):
        problem = "without a message string"
    elif not str(message).strip():
        problem = "with an empty message"
    elif severity not in ("error", "warning"):
        problem = 'whose severity is neither "error" nor "warning"'
    elif unknown:
        problem = f"with keys other than message and severity ({', '.join(unknown)})"
    else:
        return severity, str(message)
    return "error", f"validator returned a finding {problem}: {fields!r}"


@dataclass(frozen=True)
class MemberForm:
    """A field or metric and the forms its expression is written in.

    portable says whether the expression has a top-level `sql`. dialects names
    each dialect of its nonportable_dialects entries once, in document order.
    An OSSIE_SQL_2026 entry is one of them (Expression.opaque).
    """

    kind: Literal["field", "metric"]
    label: str
    portable: bool
    dialects: tuple[str, ...]


@dataclass(frozen=True)
class PortabilityReport:
    """What a semantic model holds in a portable form and what it does not.

    extension_places counts the nonportable_extensions entries by the kind of
    object they sit on, extension_vendors by vendor_name. extension_share is
    the text of the entries over the text of the document, see _text_size():
    a mapping, sequence or set counts once however many aliases lead to it,
    and a string or other scalar counts again wherever an alias repeats it.
    An entry is extension data wherever else an alias repeats it, and a
    mapping, sequence or set that an entry shares with the rest of the model
    counts as the model's.
    """

    members: tuple[MemberForm, ...]
    extension_places: Counter[str]
    extension_vendors: Counter[str]
    extension_share: float


def _text_length(scalar: object) -> int:
    if isinstance(scalar, str):
        return len(scalar)
    try:
        return len(str(scalar))
    except ValueError:
        # An integer past the limit Python sets on printing one in decimal, which a
        # document can still write in hex. About the number of its digits.
        return scalar.bit_length() * 3 // 10


def _text_size(roots: list, seen: set[int]) -> int:
    """Add up the length of every key and scalar under roots, as text.

    A mapping, sequence or set is read the first time it is reached and added to
    seen, so it counts once however many aliases lead to it, and one in seen
    already is passed over.

    A dump of the document is not used for the size, because some documents
    that pass cannot be dumped: under ai_context json.dumps fails on a date as
    a key and on an alias to its own anchor, and yaml.safe_dump on nesting the
    loader still accepts. For the same reason nothing here recurses.
    """
    size = 0
    pending = list(roots)
    while pending:
        node = pending.pop()
        if not isinstance(node, (dict, list, tuple, set)):
            size += _text_length(node)
        elif id(node) not in seen:
            seen.add(id(node))
            if isinstance(node, dict):
                size += sum(map(_text_length, node))
                pending.extend(node.values())
            else:
                pending.extend(node)
    return size


def portability_report(model: dict) -> PortabilityReport:
    """Count what a semantic model the schema accepted holds in a portable form.

    The report says whether a portable form is present. It does not compare
    that form with the dialect entries next to it.
    """
    members: list[MemberForm] = []

    def is_top_level_sql(expression: Expression) -> bool:
        # A nonportable_dialects entry labelled OSSIE_SQL_2026 is opaque.
        return expression.dialect == PORTABLE_DIALECT and not expression.opaque

    def add(member: dict, kind: ExpressionKind, dataset_name: str = "") -> None:
        expressions = read_expressions(member, kind, dataset_name, include_opaque=True)
        if not expressions:
            return
        portable = any(is_top_level_sql(expression) for expression in expressions)
        entries = [expression for expression in expressions if not is_top_level_sql(expression)]
        dialects = tuple(dict.fromkeys(entry.dialect for entry in entries))
        members.append(MemberForm("field" if kind == "field" else "metric", expressions[0].label(), portable, dialects))

    for dataset in model.get("datasets", []):
        dataset_name = dataset.get("name", "<unnamed>")
        for field in dataset.get("fields", []):
            add(field, "field", dataset_name)
        for metric in dataset.get("metrics", []):
            add(metric, "dataset_metric", dataset_name)
    for metric in model.get("metrics", []):
        add(metric, "model_metric")

    places: Counter[str] = Counter()
    vendors: Counter[str] = Counter()
    entries = []
    for site, _, entry in iter_nonportable_extensions(model):
        places[site.kind] += 1
        vendors[str(entry.get("vendor_name"))] += 1
        entries.append(entry)
    # The model first, without its entries, so that a mapping, sequence or set
    # an entry shares with the rest of the model counts as the model's.
    seen = {id(entry) for entry in entries}
    rest = _text_size([model], seen)
    seen.difference_update(id(entry) for entry in entries)
    held = _text_size(entries, seen)
    return PortabilityReport(tuple(members), places, vendors, held / (held + rest) if held else 0.0)


def format_portability_report(report: PortabilityReport) -> list[str]:
    """Return the lines --report prints for one semantic model."""
    lines = ["Portability report:"]
    for kind, title in (("field", "Fields"), ("metric", "Metrics")):
        members = [member for member in report.members if member.kind == kind]
        with_sql = sum(member.portable for member in members)
        lines.append(f"  {title}: {len(members)}, sql {with_sql}, nonportable_dialects only {len(members) - with_sql}")
    named = [member for member in report.members if not member.portable]
    if named:
        lines.append("  nonportable_dialects only:")
        lines.extend(f"    {member.label} ({', '.join(member.dialects)})" for member in named)
    total = sum(report.extension_places.values())
    if not total:
        lines.append("  nonportable_extensions: none")
        return lines
    entries = "entry" if total == 1 else "entries"
    lines.append(f"  nonportable_extensions: {total} {entries}, {report.extension_share:.1%} of the document")
    places = ", ".join(
        f"{kind} {report.extension_places[kind]}"
        for kind in ("model", "dataset", "field", "metric", "relationship")
        if report.extension_places[kind]
    )
    lines.append(f"    on: {places}")
    lines.append("    vendors: " + ", ".join(f"{name} {count}" for name, count in sorted(report.extension_vendors.items())))
    return lines


VERSION = "0.3.0.dev0"
USAGE = (
    "Usage: python validation/validate.py [--help] [--version] "
    "[--schema <schema_file>] [--vendor <name>]... [--report] "
    "[--ontology-file PATH] [--semantic-model-file PATH] [--] <file> [<file> ...]"
)


def read_text_or_report(path: Path, description: str) -> str | None:
    """Read path as UTF-8 text, or report why it could not be read and return None."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        print(f"Error: Could not read {description}: {e}")
        return None
    except UnicodeDecodeError as e:
        print(f"Error: {description} is not valid UTF-8 text: {e}")
        return None


def default_schema_path() -> Path:
    """OSSIE_SCHEMA if set, else the schema in this repository's layout."""
    env = os.environ.get("OSSIE_SCHEMA")
    if env:
        return Path(env)
    return Path(__file__).parent.parent / "core-spec" / "ossie-schema.json"


def load_schema_or_report(schema_path: Path) -> dict | None:
    """Read and metaschema-check a schema file, or report what is wrong and return None."""
    # Read first, then parse. exists() passes for a path that cannot be read as text — a
    # directory, one without read permission, or a binary file — so reading is guarded
    # to report like every other bad input rather than raise.
    schema_text = read_text_or_report(schema_path, f"schema {schema_path}")
    if schema_text is None:
        return None
    try:
        schema = json.loads(schema_text, object_pairs_hook=unique_json_object, parse_constant=_reject_json_constant)
    except ValueError as e:
        print(f"Error: Invalid JSON in schema {schema_path}: {e}")
        return None

    # json.loads accepts any JSON value, but a schema has to be an object or a
    # boolean. Handing the validator anything else raises AttributeError from inside
    # referencing, which names neither the schema nor the file it came from. Checking
    # against the metaschema also catches an object whose keywords are the wrong
    # shape, such as a string "required", which otherwise validates the model against
    # nonsense without complaint.
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as e:
        location = " -> ".join(str(part) for part in e.absolute_path) if e.absolute_path else "(root)"
        print(f"Error: Invalid schema {schema_path}: {location}: {e.message}")
        return None
    return schema


def validate_document(
    data,
    schema: dict,
    base: Path | None = None,
    vendors: Mapping[str, VendorValidator] | None = None,
    *,
    local_files: Mapping[str, Path] | None = None,
) -> list[str]:
    """Run every check on a parsed document and return the diagnostics.

    base is the directory the document was read from. A mapping document
    follows its relative references from there, and without it those checks
    are skipped with a warning. local_files maps name-only reference keys to
    caller-supplied paths. vendors maps a vendor token to its validator;
    the nonportable_extensions of those vendors are handed to it, once the other
    checks have passed, and the rest are left alone.
    """
    errors = []
    # Too old to ship exp.Agg: warn once, then let the checks below skip.
    if SQLGLOT_TOO_OLD:
        errors.append(
            ValidationWarning(
                f"[SQL] Warning: sqlglot {sqlglot.__version__} is installed, but SQL validation "
                f"requires sqlglot >= {SQLGLOT_MIN_VERSION}, so SQL expressions are not checked. "
                f"Upgrade with: pip install -U 'sqlglot>={SQLGLOT_MIN_VERSION}'"
            )
        )
    errors.extend(validate_schema(data, schema))
    # Same severity as a schema type error. The schema does not describe keys
    # under data, so dates and non-finite floats are caught here. Portable
    # checks below still do not read the payload.
    errors.extend(validate_extension_data(data))
    errors.extend(validate_ai_context_data(data))

    def clean() -> bool:
        # A warning is in the same list but must not stop the checks that follow.
        return not any(not isinstance(e, ValidationWarning) for e in errors)

    # Semantic checks rely on valid structure; let schema validation report
    # malformed inputs (including legacy arrays) without traversing them.
    if clean() and isinstance(data, dict) and "datasets" in data:
        errors.extend(validate_semantic_model(data))
    if clean() and isinstance(data, dict) and "concepts" in data:
        errors.extend(validate_ontology(data))
    if clean() and isinstance(data, dict) and "concept_mappings" in data:
        if local_files:
            errors.extend(validate_mapping(data, base, local_files=local_files))
        else:
            errors.extend(validate_mapping(data, base))
    # A deployment document is recognized by semantic_model_ref together with
    # sources (deployment/deployment.md); a mapping document carries
    # semantic_model_ref but never sources.
    if clean() and isinstance(data, dict) and "sources" in data and "semantic_model_ref" in data:
        errors.extend(validate_deployment(data, base))
    # A validator is promised a document the checks above accepted; a warning
    # from them does not withhold it.
    if vendors and clean() and isinstance(data, dict):
        errors.extend(validate_vendor_extensions(data, vendors))

    return errors


def validate_file(
    yaml_path: Path,
    schema: dict,
    vendors: Mapping[str, VendorValidator] | None = None,
    report: bool = False,
    *,
    local_files: Mapping[str, Path] | None = None,
) -> bool:
    """Validate one document, print its report and return True if it passed.

    With report, a semantic model that passes the schema also gets its
    portability report, whether or not the other checks pass.
    """
    if not yaml_path.exists():
        print(f"Error: File not found: {yaml_path}")
        return False

    model_text = read_text_or_report(yaml_path, str(yaml_path))
    if model_text is None:
        return False
    try:
        data = _load_document(model_text, yaml_path)
    except ValueError as e:
        print(f"Error: Invalid JSON: {yaml_path}: {e}")
        return False
    except yaml.YAMLError as e:
        print(f"Error: Invalid YAML: {e}")
        return False
    except RecursionError:
        # Deeply nested input surfaces as RecursionError, not YAMLError.
        kind = "JSON" if yaml_path.suffix.lower() == ".json" else "YAML"
        print(f"Error: Invalid {kind}: input is too deeply nested to parse")
        return False

    try:
        if local_files:
            if not isinstance(data, dict) or "concept_mappings" not in data:
                print("Error: local reference files require a standalone mapping document")
                return False
            errors = validate_document(data, schema, yaml_path.parent, vendors, local_files=local_files)
        else:
            errors = validate_document(data, schema, yaml_path.parent, vendors)
    except Exception as e:
        # A check that raises on this document is a bug in the validator, not in the
        # model. Report it like any other failure so the remaining files still run,
        # and keep the traceback on stderr for whoever fixes the check.
        print(f"Error: {type(e).__name__} while validating {yaml_path}: {e}")
        traceback.print_exc()
        return False

    # Severity must not depend on user-controlled text in a diagnostic.
    warnings = [e for e in errors if isinstance(e, ValidationWarning)]
    actual_errors = [e for e in errors if not isinstance(e, ValidationWarning)]

    for warning in warnings:
        print(f"  {warning}")

    # Only validate_schema(), validate_extension_data(), and
    # validate_ai_context_data() emit [Schema] errors, and any of them stops
    # validate_document() before the semantic checks.
    schema_failed = any(error.startswith("[Schema]") for error in actual_errors)
    if actual_errors:
        print(f"\nValidation FAILED with {len(actual_errors)} error(s):\n")
        for error in actual_errors:
            print(f"  {error}")
        if schema_failed:
            print("\nSemantic checks skipped until schema errors are fixed.")
    else:
        print(f"Validation PASSED: {yaml_path.name}")

    if report and not schema_failed and isinstance(data, dict) and "datasets" in data:
        try:
            lines = format_portability_report(portability_report(data))
        except Exception as e:
            # As above: a report that raises is a bug here, and must neither end the
            # run nor change the result of a document the checks have judged.
            print(f"Error: {type(e).__name__} while reporting on {yaml_path}: {e}")
            traceback.print_exc()
        else:
            for line in lines:
                print(line)
    return not actual_errors


def main():
    # The report echoes text it did not choose: a "\ud800" escape in the document
    # puts a lone surrogate in a diagnostic, and a file name that is not valid UTF-8
    # decodes with a surrogate escape. The strict stdout encoder refuses both, so
    # escape them instead of crashing after the check has already run.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")

    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    paths: list[Path] = []
    local_files: dict[str, Path] = {}
    schema_arg: str | None = None
    vendor_names: list[str] = []
    report = False
    args = sys.argv[1:]
    while args:
        arg = args.pop(0)
        if arg == "--help":
            print(USAGE)
            sys.exit(0)
        elif arg == "--version":
            print(f"Ossie Semantic Model Validator {VERSION}")
            sys.exit(0)
        elif arg in ("--ontology-file", "--semantic-model-file"):
            label = "ontology_ref" if arg == "--ontology-file" else "semantic_model_ref"
            if not args or not args[0] or args[0].startswith("-") or label in local_files:
                print(USAGE)
                sys.exit(1)
            local_files[label] = Path(args.pop(0))
        elif arg == "--schema":
            if not args or not args[0] or args[0].startswith("-") or schema_arg is not None:
                print(USAGE)
                sys.exit(1)
            schema_arg = args.pop(0)
        elif arg == "--vendor":
            if not args or not args[0] or args[0].startswith("-"):
                print(USAGE)
                sys.exit(1)
            vendor_names.append(args.pop(0))
        elif arg == "--report":
            report = True
        elif arg == "--":
            paths.extend(Path(rest) for rest in args)
            break
        elif arg.startswith("-"):
            print(USAGE)
            sys.exit(1)
        else:
            paths.append(Path(arg))
    if not paths or (local_files and len(paths) != 1):
        print(USAGE)
        sys.exit(1)

    # An empty OSSIE_SCHEMA is usually an unset variable in a script, so it is an
    # error rather than a silent fallback to the default schema, as for --schema "".
    if schema_arg is None and os.environ.get("OSSIE_SCHEMA") == "":
        print("Error: OSSIE_SCHEMA is set but empty. Unset it to use the default schema, or set it to a schema file.")
        sys.exit(1)

    schema_path = Path(schema_arg) if schema_arg else default_schema_path()
    if not schema_path.exists():
        print(f"Error: Schema not found: {schema_path}")
        if schema_arg is None:
            print("Pass --schema <schema_file> or set OSSIE_SCHEMA to point at ossie-schema.json.")
        sys.exit(1)

    schema = load_schema_or_report(schema_path)
    if schema is None:
        sys.exit(1)
    vendors = load_vendor_validators(vendor_names)
    if vendors is None:
        sys.exit(1)

    failed = 0
    for yaml_path in paths:
        if len(paths) > 1:
            print(f"== {yaml_path}")
        if not validate_file(yaml_path, schema, vendors, report, local_files=local_files):
            failed += 1

    if len(paths) > 1:
        print(f"\n{len(paths) - failed} of {len(paths)} file(s) passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
