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

"""The JSON result binding of a Layer 3 result (``core-spec/wide_table_semantics.md``, Section 3.8.2)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from ossie_ost.lowering import Entry, LoweringError, Model, Query, normalize, normalize_name

NUMERIC_FAMILIES = {"integer", "decimal", "real", "double"}
JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
REGULAR = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
# The keywords of Layer 1 (core-spec/grammar/OssieExpression.g4) that are not
# a nonReservedWord, so that no identifier is spelled like them unquoted.
RESERVED = frozenset(
    {
        "AND", "AS", "BETWEEN", "BY", "CASE", "CAST", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP",
        "DISTINCT", "ELSE", "END", "EXTRACT", "FALSE", "FROM", "ILIKE", "IN", "IS", "LIKE", "NOT", "NULL",
        "OR", "ORDER", "THEN", "TRUE", "TRY_CAST", "WHEN", "WHERE",
    }
)  # fmt: skip


def _identifier(name: str) -> str:
    """Write a name of the model as an identifier, in quotes if it is not regular or is reserved in Layer 1."""
    if REGULAR.fullmatch(name) and name.upper() not in RESERVED:
        return name
    return '"' + name.replace('"', '""') + '"'


def _model_names(entry: Entry, model: Model) -> tuple[str, ...]:
    """Return the names, as the model spells them, that an entry's reference resolves to."""
    ref = model.resolve(entry.parts)
    if ref is None:
        raise LoweringError("E_NAME_NOT_FOUND", f"{entry.text} does not resolve")
    return (ref.name,) if ref.dataset is None else (ref.dataset.name, ref.name)


def columns(query: Query, model: Model) -> list[dict[str, str]]:
    """Return the column descriptions of a query's result, in query order.

    A column without an alias is named by its reference in the model's
    spelling. Raises E_NAME_COLLISION if two columns have the same name,
    as strings or after identifier normalization.
    """
    cols = []
    seen: dict[object, int] = {}
    for i, entry in enumerate([*query.dimensions, *query.metrics], 1):
        names = _model_names(entry, model)
        expression = ".".join(_identifier(n) for n in names)
        if entry.alias is not None:
            name, identifiers = entry.name, (normalize(entry.alias),)
        else:
            name, identifiers = expression, tuple(normalize_name(n) for n in names)
        for key in (name, identifiers):
            if key in seen:
                raise LoweringError(
                    "E_NAME_COLLISION",
                    f"columns {seen[key]} and {i} are both named {name} in the JSON result binding",
                )
            seen[key] = i
        sql_name = entry.name if entry.alias is not None else names[-1]
        cols.append({"name": name, "expression": expression, "sql_name": sql_name})
    return cols


def _value(cell: str | None, family: str) -> str:
    """Return a formatted cell as JSON text."""
    if cell is None:
        return "null"
    if family == "boolean":
        return cell
    if family in NUMERIC_FAMILIES and JSON_NUMBER.fullmatch(cell):
        return cell
    return json.dumps(cell, ensure_ascii=False)


def _row_key(row: Sequence[str | None]) -> tuple:
    return tuple((c is not None, c or "") for c in row)


def render(
    cols: list[dict[str, str]],
    families: Sequence[str],
    rows: Sequence[Sequence[str | None]],
) -> str:
    """Write a result in the JSON result binding, one column and one row per line.

    Rows are sorted, so that the text is deterministic.
    """
    names = [json.dumps(c["name"], ensure_ascii=False) for c in cols]
    column_lines = [json.dumps(c, ensure_ascii=False) for c in cols]
    row_lines = [
        "{" + ", ".join(f"{n}: {_value(c, f)}" for n, c, f in zip(names, row, families, strict=True)) + "}"
        for row in sorted(rows, key=_row_key)
    ]

    def array(lines: list[str]) -> str:
        if not lines:
            return "[]"
        return "[\n" + ",\n".join("    " + line for line in lines) + "\n  ]"

    return '{\n  "columns": ' + array(column_lines) + ',\n  "rows": ' + array(row_lines) + "\n}\n"
