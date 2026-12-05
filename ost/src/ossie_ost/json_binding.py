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

from ossie_ost.lowering import Entry, LoweringError, Query, normalize

NUMERIC_FAMILIES = {"integer", "decimal", "real", "double"}
JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


def column_name(entry: Entry) -> str:
    """Return the alias of an entry, if given, or else its reference as written."""
    return entry.name if entry.alias is not None else entry.text


def _identifiers(entry: Entry) -> tuple[str, ...]:
    """Return the normalized identifiers of an entry's column name."""
    if entry.alias is not None:
        return (normalize(entry.alias),)
    return tuple(normalize(p) for p in entry.parts)


def columns(query: Query) -> list[dict[str, str]]:
    """Return the column descriptions of a query's result, in query order.

    Raises E_NAME_COLLISION if two columns have the same name, as strings
    or after identifier normalization.
    """
    entries = [*query.dimensions, *query.metrics]
    seen: dict[object, int] = {}
    for i, entry in enumerate(entries, 1):
        for key in (column_name(entry), _identifiers(entry)):
            if key in seen:
                raise LoweringError(
                    "E_NAME_COLLISION",
                    f"columns {seen[key]} and {i} are both named {column_name(entry)} in the JSON result binding",
                )
            seen[key] = i
    return [{"name": column_name(e), "reference": e.text, "sql_name": e.name} for e in entries]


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
