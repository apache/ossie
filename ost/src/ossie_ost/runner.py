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

"""Runs an .ost script, and generates the regenerated script.

Each command is run against an in-memory DuckDB database. Its output
is compared with the expected output (see *MATCHING* in
``docs/ost.md``); if they match, the expected output is kept as
written, otherwise it is replaced with the actual output.
"""

from __future__ import annotations

import collections
import datetime
import decimal
import json
import math
import os
import re
import struct
import threading
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from importlib import resources
from pathlib import Path

import duckdb

from ossie_ost import json_binding
from ossie_ost.expander import Catalog, expand, primary_key_query, references
from ossie_ost.lowering import Lowering, Model, lower, parse_query
from ossie_ost.parser import (
    Command,
    Kind,
    ScriptError,
    parse,
    parse_args,
    read_raw_string,
    split_call,
)

ORDER_BY = re.compile(r"\border\s+by\b", re.IGNORECASE)
VALUE_TYPE = re.compile(r" *: *([a-z]+)")
# Characters that json.dumps does not escape, but that are hard to see
# or that an editor may treat as a line break: DEL, the C1 control
# characters, U+2028 (line separator) and U+2029 (paragraph separator).
UNESCAPED = re.compile("[\x7f-\x9f\u2028\u2029]")

INTEGER_TYPES = {
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "UHUGEINT",
}
FAMILIES = {
    "BOOLEAN": "boolean",
    "FLOAT": "real",
    "DOUBLE": "double",
    "VARCHAR": "string",
    "DATE": "date",
    "TIME": "time",
    "TIMESTAMP": "timestamp",
    "TIMESTAMP_S": "timestamp",
    "TIMESTAMP_MS": "timestamp",
    "TIMESTAMP_NS": "timestamp",
    "TIMESTAMP WITH TIME ZONE": "timestamptz",
    "INTERVAL": "interval",
    # The type of a bare NULL literal; every value is NULL.
    '"NULL"': "string",
}
NUMERIC_FAMILIES = {"integer", "decimal", "real", "double"}

# Statements whose result is a set of rows. Other statements (such as
# CREATE) have no output, and so do INSERT, UPDATE and DELETE unless
# they have a RETURNING clause.
ROW_STATEMENTS = {
    duckdb.StatementType.SELECT,
    duckdb.StatementType.EXPLAIN,
    duckdb.StatementType.PRAGMA,
    duckdb.StatementType.CALL,
    duckdb.StatementType.EXECUTE,
    duckdb.StatementType.RELATION,
}
DML_STATEMENTS = {
    duckdb.StatementType.INSERT,
    duckdb.StatementType.UPDATE,
    duckdb.StatementType.DELETE,
    duckdb.StatementType.MERGE_INTO,
}


class OstError(Exception):
    """An error raised by ``ost`` itself, rather than the database."""

    def __init__(self, message: str) -> None:
        super().__init__("ost: " + message)


class Timeout(OstError):
    """A command ran for longer than the timeout."""


# Outputs.


@dataclass(frozen=True)
class Table:
    """A set of rows.

    Each cell is a formatted value (unquoted), or None for NULL.
    """

    columns: tuple[str, ...]
    families: tuple[str, ...]
    rows: tuple[tuple[str | None, ...], ...]
    ordered: bool


@dataclass(frozen=True)
class Value:
    """A value returned by a function.

    ``text`` is the formatted value; for a string, its content.
    """

    type: str
    text: str
    quoted: bool = False


@dataclass(frozen=True)
class Error:
    """The failure of a command.

    ``message`` is the first line of the error message. A fatal error,
    from the database or a timeout, has ``fatal``, the message that
    reports it; it never matches the expected output, and it fails the
    script.
    """

    message: str
    fatal: str | None = None


# The output of a command. A function that returns a tuple has several
# outputs, one after another.
Part = Table | Value | Error
Output = Part | tuple[Part, ...] | None


# Formatting values.


def family(type_name: str) -> str | None:
    """Return the family of a DuckDB type, or None if it is outside the common core."""
    if type_name in INTEGER_TYPES:
        return "integer"
    if type_name.startswith("DECIMAL("):
        return "decimal"
    return FAMILIES.get(type_name)


def format_cell(value: object, family_: str, type_name: str, double_digits: int = -1) -> str | None:
    if value is None:
        return None
    if family_ == "boolean":
        return "true" if value else "false"
    if family_ == "decimal":
        scale = int(type_name.rstrip(")").split(",")[1])
        return f"{value:.{scale}f}"
    if family_ == "real":
        return format_real(value)
    if family_ == "double":
        if double_digits >= 0 and math.isfinite(value):
            return round_double(value, double_digits)
        return repr(value)
    if family_ == "date":
        return value.isoformat()
    if family_ == "time":
        return format_time(value)
    if family_ == "timestamp":
        return value.date().isoformat() + " " + format_time(value.time())
    if family_ == "timestamptz":
        value = value.astimezone(datetime.UTC)
        return value.date().isoformat() + " " + format_time(value.time()) + "+00"
    if family_ == "interval":
        return format_interval(value)
    return str(value)


def round_double(x: float, digits: int) -> str:
    """Format a finite double rounded to ``digits`` digits after the point.

    Rounds halves away from zero, as SQL's ``ROUND`` does.
    """
    # Enough precision for the largest double, plus the digits.
    context = decimal.Context(prec=310 + digits, rounding=decimal.ROUND_HALF_UP)
    exponent = decimal.Decimal(1).scaleb(-digits)
    s = format(decimal.Decimal(x).quantize(exponent, context=context), "f")
    # Rounding a small negative number gives "-0.00"; write "0.00".
    return s[1:] if s.startswith("-") and not s.strip("-0.") else s


def format_real(x: float) -> str:
    """Format a 32-bit float as the shortest decimal that converts back to it."""
    if math.isfinite(x):
        for digits in range(1, 10):
            s = f"{x:.{digits}g}"
            try:
                round_tripped = _to_real(float(s))
            except OverflowError:
                continue
            if round_tripped == x:
                return repr(float(s))
    return repr(x)


def _to_real(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


def format_time(t: datetime.time) -> str:
    s = f"{t.hour:02d}:{t.minute:02d}:{t.second:02d}"
    if t.microsecond:
        s += f".{t.microsecond:06d}".rstrip("0")
    return s


def format_interval(d: datetime.timedelta) -> str:
    """Format an interval as an ISO 8601 duration, such as ``P3DT4H5M6.5S``."""
    us = (d.days * 86400 + d.seconds) * 1_000_000 + d.microseconds
    if us == 0:
        return "PT0S"
    sign = "-" if us < 0 else ""
    days, us = divmod(abs(us), 86400 * 1_000_000)
    hours, us = divmod(us, 3600 * 1_000_000)
    minutes, us = divmod(us, 60 * 1_000_000)
    seconds, us = divmod(us, 1_000_000)
    s = sign + "P"
    if days:
        s += f"{days}D"
    if hours or minutes or seconds or us:
        s += "T"
        if hours:
            s += f"{hours}H"
        if minutes:
            s += f"{minutes}M"
        if seconds or us:
            s += str(seconds)
            if us:
                s += f".{us:06d}".rstrip("0")
            s += "S"
    return s


def needs_quotes(s: str) -> bool:
    """Whether a string cell must be written in quotes."""
    return (
        s == ""
        or s[0] == " "
        or s[-1] == " "
        or s[0] == '"'
        or "|" in s
        or any((c.isspace() and c != " ") or unicodedata.category(c) == "Cc" for c in s)
    )


def quote(s: str) -> str:
    """Write a string in quotes, with the escapes of JSON.

    Escapes every control character, and U+2028 and U+2029, but writes
    other non-ASCII characters verbatim.
    """
    return UNESCAPED.sub(lambda m: f"\\u{ord(m.group()):04x}", json.dumps(s, ensure_ascii=False))


def to_value(v: object) -> Value | None:
    """Convert the result of a function to a value."""
    if v is None:
        return None
    if isinstance(v, bool):
        return Value("boolean", "true" if v else "false")
    if isinstance(v, int):
        return Value("int", str(v))
    if isinstance(v, float):
        return Value("double", repr(v))
    if isinstance(v, str):
        return Value("string", v, True)
    raise OstError(f"unsupported type {type(v).__name__}")


# Writing outputs.


def parts(output: Output) -> tuple[Part, ...]:
    """Return the outputs of a command, in order."""
    if output is None:
        return ()
    if isinstance(output, tuple):
        return output
    return (output,)


def render(output: Output, *, show_types: bool = False) -> str:
    if output is None:
        return ""
    if isinstance(output, tuple):
        return "".join(render(part, show_types=show_types) for part in output)
    if isinstance(output, Error):
        return f"> error: {output.message}\n"
    if isinstance(output, Value):
        text = output.text
        if output.type == "string":
            text = raw_string(text) if can_be_raw(text) else quote(text)
        return f"> {text} : {output.type}\n"
    return render_table(output, show_types=show_types)


def render_table(table: Table, *, show_types: bool = False) -> str:
    rows = [[_cell_text(c, f) for c, f in zip(row, table.families, strict=True)] for row in table.rows]
    headers = [_cell_text(h, "string") for h in table.columns]
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    if show_types:
        widths = [max(w, len(t)) for w, t in zip(widths, table.families, strict=True)]
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+\n"
    left = [False] * len(widths)
    lines = [border, _row_line(headers, widths, left)]
    if show_types:
        lines.append(_row_line(list(table.families), widths, left))
    lines.append(border)
    right = [f in NUMERIC_FAMILIES for f in table.families]
    lines.extend(_row_line(r, widths, right) for r in rows)
    lines.append(border)
    return "".join(lines)


def _cell_text(cell: str | None, family_: str) -> str:
    if cell is None:
        return ""
    if family_ == "string" and needs_quotes(cell):
        return quote(cell)
    return cell


def _row_line(cells, widths: list[int], right: list[bool]) -> str:
    parts = [c.rjust(w) if r else c.ljust(w) for c, w, r in zip(cells, widths, right, strict=True)]
    return "| " + " | ".join(parts) + " |\n"


def can_be_raw(s: str) -> bool:
    """Whether a string value is written as a raw string."""
    return "\n" in s and " \n" not in s and all(c == "\n" or " " <= c <= "~" for c in s)


def raw_string(s: str) -> str:
    lines = s.split("\n")
    prefix = "_" if len(lines) > 1 and lines[1].startswith(" ") else ""
    for tag in _tags():
        tag = prefix + tag
        close = "|" + tag + "}"
        if close not in s:
            newline = "\n" if prefix else ""
            return "{" + tag + "|" + newline + s + close
    raise AssertionError("unreachable")


def _tags():
    """Yield "", "a", ..., "z", "aa", "ab", ..."""
    yield ""
    n = 0
    while True:
        n += 1
        tag = ""
        i = n
        while i > 0:
            i, r = divmod(i - 1, 26)
            tag = chr(ord("a") + r) + tag
        yield tag


# Reading expected outputs.


def parse_block(block: str) -> Output:
    """Parse a block of expected output.

    Returns None if it cannot be parsed.
    """
    if block.startswith("> error: "):
        return Error(block[len("> error: ") :].rstrip("\n"))
    if block.startswith("> "):
        return _parse_value(block[2:].rstrip("\n"))
    if block.startswith("+"):
        return _parse_table(block.removesuffix("\n").split("\n"))
    return None


def _parse_value(text: str) -> Value | None:
    try:
        if text.startswith('"'):
            content, end = json.JSONDecoder().raw_decode(text)
            quoted = True
        elif text.startswith("{"):
            content, end = read_raw_string(text, 0)
            quoted = True
        else:
            content, sep, _ = text.rpartition(":")
            if not sep:
                return None
            content, end, quoted = content.strip(" "), len(content), False
    except ValueError:
        return None
    m = VALUE_TYPE.fullmatch(text, end)
    if not m:
        return None
    return Value(m.group(1), content, quoted)


def _is_border(line: str) -> bool:
    return line.startswith("+") and set(line) <= {"+", "-"}


def _parse_table(lines: list[str]) -> Table | None:
    if len(lines) < 4 or not (_is_border(lines[0]) and _is_border(lines[-1])):
        return None
    header = _parse_row(lines[1])
    if header is None:
        return None
    families = ()
    border = 2
    if not _is_border(lines[2]):
        # An optional second header row gives one type family per column.
        types = _parse_row(lines[2])
        if len(lines) < 5 or not _is_border(lines[3]) or types is None or len(types) != len(header):
            return None
        families = tuple(t or "" for t in types)
        border = 3
    rows = [_parse_row(line) for line in lines[border + 1 : -1]]
    if any(r is None or len(r) != len(header) for r in rows):
        return None
    columns = tuple(h or "" for h in header)
    return Table(columns, families, tuple(tuple(r) for r in rows), False)


def _parse_row(line: str) -> list[str | None] | None:
    """Parse a row such as ``| 10 | "a|b" |  |``; an empty cell is None."""
    if not line.startswith("|"):
        return None
    cells: list[str | None] = []
    i = 1
    while i < len(line):
        while i < len(line) and line[i] == " ":
            i += 1
        if line.startswith('"', i):
            try:
                cell, i = json.JSONDecoder().raw_decode(line, i)
            except ValueError:
                return None
            while i < len(line) and line[i] == " ":
                i += 1
            if not line.startswith("|", i):
                return None
            cells.append(cell)
        else:
            j = line.find("|", i)
            if j < 0:
                return None
            cell = line[i:j].rstrip(" ")
            cells.append(cell or None)
            i = j
        i += 1
    return cells


# Matching.


def matches(command: Command, actual: Output, strict: bool, *, show_types: bool = False) -> bool:
    if any(isinstance(p, Error) and p.fatal for p in parts(actual)):
        return False
    if strict:
        return command.expected == render(actual, show_types=show_types)
    actuals = parts(actual)
    return len(actuals) == len(command.blocks) and all(
        _matches(block, part, show_types) for block, part in zip(command.blocks, actuals, strict=True)
    )


def _matches(block: str, actual: Part, show_types: bool) -> bool:
    expected = parse_block(block)
    if isinstance(actual, Table) and isinstance(expected, Table):
        if [c.lower() for c in actual.columns] != [c.lower() for c in expected.columns]:
            return False
        if expected.families != (actual.families if show_types else ()):
            return False
        if actual.ordered:
            return actual.rows == expected.rows
        return sorted(actual.rows, key=_row_key) == sorted(expected.rows, key=_row_key)
    if isinstance(actual, Value) and isinstance(expected, Value):
        return actual.type == expected.type and actual.text == expected.text and (expected.quoted or actual.type != "string")
    if isinstance(actual, Error) and isinstance(expected, Error):
        return actual.message == expected.message
    return False


def _row_key(row: tuple[str | None, ...]) -> tuple:
    return tuple((c is not None, c or "") for c in row)


def reorder(actual: Part, block: str | None) -> Part:
    """Put the rows of an unordered table that match a row of ``block`` first.

    They go in the order of the expected output ``block``, so that a
    diff shows only the rows that changed.
    """
    if not isinstance(actual, Table) or actual.ordered or block is None:
        return actual
    expected = parse_block(block)
    if not isinstance(expected, Table):
        return actual
    unused = collections.Counter(actual.rows)
    first = []
    for row in expected.rows:
        if unused[row] > 0:
            unused[row] -= 1
            first.append(row)
    used = collections.Counter(first)
    rest = []
    for row in actual.rows:
        if used[row] > 0:
            used[row] -= 1
        else:
            rest.append(row)
    return Table(actual.columns, actual.families, tuple(first + rest), False)


# Running scripts.


@dataclass(frozen=True)
class Function:
    """A function that a script can call.

    ``kinds`` are the kinds of its parameters. ``fn`` is called with the
    :class:`Session` and the arguments, and returns a value, a
    :class:`Table`, or None for no output. If it raises, the command's
    output is an error.
    """

    kinds: tuple[Kind, ...]
    fn: Callable[..., object]


def _connect(session: Session, name: str) -> None:
    session.connect(name)
    session.catalog = replace(session.catalog, models={}, views={})


def _set(session: Session, name: str, value: object) -> None:
    if name not in PROPERTIES:
        raise OstError(f"unknown property {quote(name)}")
    default = PROPERTIES[name]
    if type(value) is not type(default):
        raise OstError(f"property {quote(name)} must be {type(default).__name__}")
    session.properties[name] = value


def _model_inline(session: Session, name: str, yaml: str) -> None:
    session.catalog.add_model(name, yaml)


def _model_file(session: Session, name: str, path: str) -> None:
    text = session.read_file(path)
    if Path(path).suffix.lower() == ".json":
        session.catalog.add_json_model(name, text)
    else:
        session.catalog.add_model(name, text)


def _check_primary_key(session: Session, model: str, name: str) -> None:
    document = session.catalog.models.get(model.lower())
    if document is None:
        raise OstError(f"unknown model {quote(model)}")
    matches = [d for d in document.datasets if d.name.lower() == name.lower()]
    if not matches:
        raise OstError(f"unknown dataset {quote(name)} in model {quote(model)}")
    if len(matches) > 1:
        raise OstError(f"ambiguous dataset {quote(name)} in model {quote(model)}")
    dataset = matches[0]
    if not dataset.primary_key:
        raise OstError(f"dataset {quote(name)} has no primary key")
    if len({key.casefold() for key in dataset.primary_key}) != len(dataset.primary_key):
        raise OstError(f"primary key of {quote(name)} repeats a field")
    result = session.query(primary_key_query(document.name, dataset))
    duplicates, nulls = result.rows[0]
    if duplicates != "0" or nulls != "0":
        keys = ", ".join(quote(key) for key in dataset.primary_key)
        raise OstError(
            f"primary key {quote(document.name)}.{quote(dataset.name)} [{keys}]: "
            f"duplicate rows = {duplicates}, null rows = {nulls}"
        )


def _create_view(session: Session, name: str, sql: str) -> None:
    session.catalog.add_view(name, sql)


def _expand(session: Session, sql: str) -> str:
    session._refresh_catalog()
    return expand(sql, session.catalog) + "\n"


def _execute_expand(session: Session, sql: str) -> tuple[str, Table | Error | None]:
    expanded = _expand(session, sql)
    try:
        table = session.query(expanded, bool(ORDER_BY.search(sql)))
    except Exception as e:  # noqa: BLE001 - every failure is output
        table = _to_error(e)
    return expanded, table


def _lower(session: Session, model: str, query: str) -> Lowering:
    document = session.catalog.models.get(model.lower())
    if document is None:
        raise OstError(f"unknown model {quote(model)}")
    return lower(document, query)


def _lower_sql(session: Session, model: str, query: str) -> str:
    return _lower(session, model, query).sql + "\n"


def _execute_lower(session: Session, model: str, query: str) -> tuple[str, Table | Error | None]:
    lowering = _lower(session, model, query)
    # Expand over the model with the measures that the lowering added.
    session._refresh_catalog()
    catalog = replace(session.catalog, models={**session.catalog.models, model.lower(): lowering.model})
    try:
        expanded = expand(lowering.sql, catalog, generated=True)
        table = session.query(expanded, False)
    except Exception as e:  # noqa: BLE001 - every failure is output
        table = _to_error(e)
    return lowering.sql + "\n", table


def _execute_json(session: Session, model: str, query: str) -> str:
    lowering = _lower(session, model, query)
    # A binding's errors come after those of Section 8.
    cols = json_binding.columns(parse_query(query), Model(session.catalog.models[model.lower()]))
    catalog = Catalog({**session.catalog.models, model.lower(): lowering.model}, session.catalog.views)
    table = session.query(expand(lowering.sql, catalog, generated=True), False)
    return json_binding.render(cols, table.families, table.rows)


def _skip(session: Session, reason: str) -> None:
    if not reason.strip(" "):
        raise OstError("skip: the reason must contain a character other than a space")
    if not session.command_follows:
        raise OstError("skip: no command follows")
    session.skip_next = True


def _ost(session: Session, script: str) -> str:
    try:
        result = run(
            script,
            timeout=session.timeout,
            functions=session.extra,
            root=session.root,
            script_dir=session.script_dir,
        )
        # A fatal error in the script fails the script that runs it.
        session._nested_errors.extend(m for _, m in result.fatal_errors)
        session.skipped += result.skipped
        return result.output
    except ScriptError as e:
        p = e.problems[0]
        raise ValueError(f"{e.path}:{p.line}:{p.column}: {p.message}") from None


# The fixtures that ``connect`` can load, other than "empty".
FIXTURES = ("history", "retail", "scott", "stores")

# The properties that ``set`` can change, and their default values.
PROPERTIES: dict[str, object] = {"matchStrict": False, "doubleDigits": -1, "showTypes": False}

BUILTINS: dict[str, Function] = {
    "checkPrimaryKey": Function((Kind.STRING, Kind.STRING), _check_primary_key),
    "connect": Function((Kind.STRING,), _connect),
    "createView": Function((Kind.STRING, Kind.QUERY), _create_view),
    "expand": Function((Kind.QUERY,), _expand),
    "executeExpand": Function((Kind.QUERY,), _execute_expand),
    "executeLower": Function((Kind.STRING, Kind.QUERY), _execute_lower),
    "executeJson": Function((Kind.STRING, Kind.QUERY), _execute_json),
    "lower": Function((Kind.STRING, Kind.QUERY), _lower_sql),
    "modelFile": Function((Kind.STRING, Kind.STRING), _model_file),
    "modelInline": Function((Kind.STRING, Kind.STRING), _model_inline),
    "query": Function((Kind.QUERY,), lambda s, sql: s.query(sql)),
    "queryOrdered": Function((Kind.QUERY,), lambda s, sql: s.query(sql, True)),
    "queryUnordered": Function((Kind.QUERY,), lambda s, sql: s.query(sql, False)),
    "plus": Function((Kind.INT, Kind.INT), lambda s, a, b: a + b),
    "set": Function((Kind.STRING, Kind.ANY), _set),
    "skip": Function((Kind.STRING,), _skip),
    "ost": Function((Kind.STRING,), _ost),
}


class Session:
    """The state of a running script: its database, the models and views that it has defined, and its properties.

    The script may read and write files only under ``root``. A relative
    path is looked up in the current directory, then in ``script_dir``.
    """

    def __init__(
        self,
        timeout: float,
        extra: Mapping[str, Function] | None,
        root: str | os.PathLike | None = None,
        script_dir: str | os.PathLike | None = None,
    ) -> None:
        self.timeout = timeout
        self.extra = extra
        self.root = Path(root if root is not None else os.getcwd()).resolve()
        self.script_dir = Path(script_dir).resolve() if script_dir is not None else None
        self.functions = {**BUILTINS, **(extra or {})}
        self.properties: dict[str, object] = dict(PROPERTIES)
        self.catalog = Catalog()
        self.fatal_errors: list[tuple[int, str]] = []
        # Fatal errors of scripts that the current command ran with the
        # ost function.
        self._nested_errors: list[str] = []
        self.skipped = 0
        # Whether the previous command was a successful call to skip.
        self.skip_next = False
        # Whether a command follows the one that is running.
        self.command_follows = False
        self._connection: duckdb.DuckDBPyConnection | None = None

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        if self._connection is None:
            self.connect("empty")
        return self._connection

    def connect(self, name: str) -> None:
        if name == "empty":
            sql = None
        elif name in FIXTURES:
            sql = resources.files("ossie_ost").joinpath(f"fixtures/{name}.sql")
            sql = sql.read_text(encoding="utf-8")
        else:
            raise OstError(f"unknown fixture {quote(name)}")
        self.close()
        self._connection = duckdb.connect(":memory:")
        self._connection.execute("set TimeZone = 'UTC'")
        # An ORDER BY item that omits NULLS FIRST or NULLS LAST sorts NULL as
        # the largest value: last for ASC and first for DESC (expression
        # language, Window ORDER BY NULL Placement). DuckDB's default is
        # NULLS_LAST either way, and a session can change it, so the
        # placement is set here rather than left to the database.
        self._connection.execute("set default_null_order = 'nulls_last_on_asc_first_on_desc'")
        # Once external access is disabled, a script cannot enable it or
        # change the allowed directories.
        root = _sql_string(str(self.root))
        self._connection.execute(f"set allowed_directories = [{root}]")
        self._connection.execute("set enable_external_access = false")
        if self.script_dir is not None:
            search = _sql_string(str(self.script_dir))
            self._connection.execute(f"set file_search_path = {search}")
        if sql:
            self._connection.execute(sql)
        self._refresh_catalog(force=True)

    def _refresh_catalog(self, *, force: bool = False) -> duckdb.DuckDBPyConnection:
        connection = self.connection
        if force or self.catalog.current_catalog is None:
            self.catalog.current_catalog = connection.execute("SELECT current_database()").fetchone()[0]
        return connection

    def read_file(self, path: str) -> str:
        """Read a file, by the rules that the database applies.

        See *FILE ACCESS* in ``docs/ost.md``: a relative path is looked up
        in the current directory, then in the script's directory; the
        file must be under the root; and a path that contains ``..`` is
        not allowed.
        """
        p = Path(path)
        if ".." in p.parts:
            raise OstError(f"cannot access file {quote(path)}: path contains '..'")
        if p.is_absolute():
            candidates = [p]
        else:
            candidates = [Path.cwd() / p]
            if self.script_dir is not None:
                candidates.append(self.script_dir / p)
        for candidate in candidates:
            if candidate.is_file():
                if not candidate.resolve().is_relative_to(self.root):
                    raise OstError(f"cannot access file {quote(path)}: not under the -d directory")
                return candidate.read_text(encoding="utf-8")
        raise OstError(f"file not found: {quote(path)}")

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def query(self, sql: str, ordered: bool | None = None) -> Table | None:
        """Execute SQL, and return the result of its last statement.

        If the SQL reads a model or a view, executes its expansion.
        """
        con = self._refresh_catalog()
        if ordered is None:
            ordered = bool(ORDER_BY.search(sql))
        if references(sql, self.catalog):
            sql = expand(sql, self.catalog)
        timed_out = threading.Event()
        finished = threading.Event()
        lock = threading.Lock()

        def interrupt() -> None:
            # DuckDB ignores an interrupt that arrives between statements,
            # so interrupt until the query finishes. The lock ensures that
            # no interrupt arrives after it has finished.
            timed_out.set()
            while True:
                with lock:
                    if finished.is_set():
                        return
                    con.interrupt()
                finished.wait(0.01)

        timer = threading.Timer(self.timeout, interrupt)
        timer.start()
        try:
            result = self._query(sql, ordered)
            self._refresh_catalog(force=True)
        except duckdb.Error:
            if not timed_out.is_set():
                raise
            result = None
        finally:
            timer.cancel()
            with lock:
                finished.set()
        if timed_out.is_set():
            raise Timeout(f"timeout after {self.timeout:g} seconds")
        return result

    def _query(self, sql: str, ordered: bool) -> Table | None:
        con = self.connection
        statement = cursor = None
        for statement in con.extract_statements(sql):
            cursor = con.execute(statement)
        if cursor is None or cursor.description is None:
            return None
        columns = tuple(d[0] for d in cursor.description)
        if statement.type in DML_STATEMENTS:
            # DuckDB's implicit changed-row result is a one-column Count
            # table. For statements with RETURNING, rowcount is -1, so a
            # returned Count column can be distinguished from that result.
            if columns == ("Count",) and con.rowcount != -1:
                return None
        elif statement.type not in ROW_STATEMENTS:
            return None
        type_names = [str(d[1]) for d in cursor.description]
        families = []
        for t in type_names:
            f = family(t)
            if f is None:
                raise OstError(f"unsupported type {t}")
            families.append(f)
        digits = int(self.properties["doubleDigits"])
        rows = tuple(
            tuple(format_cell(v, f, t, digits) for v, f, t in zip(row, families, type_names, strict=True))
            for row in cursor.fetchall()
        )
        return Table(columns, tuple(families), rows, ordered)

    def execute(self, command: Command) -> Output:
        """Execute a command, and return its output."""
        try:
            call = split_call(command.body, self.functions)
            if call is None:
                return self.query(command.body)
            name, text = call
            function = self.functions[name]
            try:
                args = parse_args(text, list(function.kinds))
            except ValueError as e:
                raise OstError(f"{name}: {e}") from None
            result = function.fn(self, *args)
            if isinstance(result, tuple):
                return tuple(r if isinstance(r, (Table, Error)) else to_value(r) for r in result if r is not None)
            if isinstance(result, Table):
                return result
            return to_value(result)
        except Exception as e:  # noqa: BLE001 - every failure is output
            return _to_error(e)

    def regenerate(self, command: Command) -> str:
        """Run a command, and return the output to write after it.

        A fatal error is written as the output, so that the author can
        see it, but it never matches, and it fails the script.
        """
        if self.skip_next:
            # A skipped command keeps its expected output as written.
            self.skipped += 1
            self.skip_next = False
            return command.expected
        self._nested_errors = []
        actual = self.execute(command)
        for part in parts(actual):
            if isinstance(part, Error) and part.fatal:
                self.fatal_errors.append((command.line, part.fatal))
        for message in self._nested_errors:
            self.fatal_errors.append((command.line, message))
        strict = bool(self.properties["matchStrict"])
        show_types = bool(self.properties["showTypes"])
        if matches(command, actual, strict, show_types=show_types):
            return command.expected
        actuals = parts(actual)
        # In strict mode, the order of rows is part of what is compared,
        # so reordering could make an unordered table match.
        blocks = command.blocks if not strict and len(command.blocks) == len(actuals) else ()
        ordered = tuple(reorder(part, blocks[i] if blocks else None) for i, part in enumerate(actuals))
        return render(ordered, show_types=show_types)


def _to_error(e: Exception) -> Error:
    """Convert an exception to the output of a command.

    A database error or a timeout is fatal.
    """
    if isinstance(e, duckdb.Error):
        message = str(e).rstrip() or type(e).__name__
        return Error(_first_line(message), "database error: " + message)
    if isinstance(e, Timeout):
        return Error(str(e), str(e).removeprefix("ost: "))
    return Error(_first_line(str(e)) or type(e).__name__)


def _sql_string(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _first_line(message: str) -> str:
    line = message.split("\n", 1)[0]
    return line.replace("\t", " ").replace("\r", "").rstrip(" ")


@dataclass(frozen=True)
class Result:
    """The result of running a script.

    ``fatal_errors`` has the line of each command that had a fatal error
    (a database error or a timeout), and the message that reports it; a
    script with such an error fails.
    """

    path: str
    input: str
    output: str
    fatal_errors: tuple[tuple[int, str], ...] = ()
    skipped: int = 0

    @property
    def passed(self) -> bool:
        return self.output == self.input and not self.fatal_errors


def run(
    text: str,
    path: str = "<string>",
    *,
    timeout: float = 60,
    functions: Mapping[str, Function] | None = None,
    echo: Callable[[str], None] | None = None,
    root: str | os.PathLike | None = None,
    script_dir: str | os.PathLike | None = None,
) -> Result:
    """Run a script, and return the regenerated script.

    Raises :class:`ScriptError` if the script is malformed. If ``echo``
    is given, calls it with each piece of the regenerated script as it
    is generated. The script may read and write files only under
    ``root`` (default: the current directory); a relative path is looked
    up in the current directory, then in ``script_dir``, if given.
    Raises :class:`ValueError` if ``timeout`` is non-finite, negative, or
    greater than the platform's maximum supported timer interval.
    """
    timeout = check_timeout(timeout)
    script = parse(text, path)
    session = Session(timeout, functions, root, script_dir)
    pieces = []
    try:
        commands = sum(isinstance(chunk, Command) for chunk in script.chunks)
        for chunk in script.chunks:
            if isinstance(chunk, Command):
                commands -= 1
                session.command_follows = commands > 0
                output = session.regenerate(chunk)
                piece = chunk.text
                if output and not piece.endswith("\n"):
                    piece += "\n"
                piece += output
            else:
                piece = chunk.text
            pieces.append(piece)
            if echo:
                echo(piece)
    finally:
        session.close()
    return Result(path, text, "".join(pieces), tuple(session.fatal_errors), session.skipped)


def check_timeout(timeout: object) -> float:
    """Return ``timeout`` as a float that ``threading.Timer`` accepts.

    Raises :class:`ValueError` if ``timeout`` is not a number, or is
    non-finite, negative, or greater than ``threading.TIMEOUT_MAX``. A
    negative zero becomes ``0.0``, so a timeout never reads "-0 seconds".
    """
    if not _valid_timeout(timeout):
        raise ValueError("timeout must be finite, non-negative, and within the supported timer range")
    return float(timeout) + 0.0


def _valid_timeout(timeout: object) -> bool:
    """Whether a timeout can be passed safely to ``threading.Timer``."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        return False
    try:
        return math.isfinite(timeout) and 0 <= timeout <= threading.TIMEOUT_MAX
    except OverflowError:
        return False
