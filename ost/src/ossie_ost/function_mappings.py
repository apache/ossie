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


"""SQLGlot function mappings for OSSIE_SQL_2026."""

from sqlglot import exp
from sqlglot.dialects.dialect import map_date_part
from sqlglot.errors import ParseError


def _require_args(args, count, name):
    """Validate the number of arguments to a function."""
    if len(args) != count:
        raise ParseError(f"{name} requires {count} arguments")


def _iff(args):
    _require_args(args, 3, "IFF")
    return exp.If.from_arg_list(args)


def _zeroifnull(args):
    _require_args(args, 1, "ZEROIFNULL")
    return exp.Coalesce(
        this=args[0],
        expressions=[exp.Literal.number(0)],
    )


def _nullifzero(args):
    _require_args(args, 1, "NULLIFZERO")
    return exp.Nullif(
        this=args[0],
        expression=exp.Literal.number(0),
    )


def _dateadd(args):
    _require_args(args, 3, "DATEADD")
    return exp.DateAdd(
        this=args[2],
        expression=args[1],
        unit=map_date_part(args[0]),
    )


def _to_date(args):
    _require_args(args, 1, "TO_DATE")
    return exp.Cast(
        this=args[0],
        to=exp.DataType.build("DATE"),
    )


def _to_timestamp(args):
    _require_args(args, 1, "TO_TIMESTAMP")
    return exp.Cast(
        this=args[0],
        to=exp.DataType.build("TIMESTAMP"),
    )


OSSIE_FUNCTIONS = {
    "IFF": _iff,
    "ZEROIFNULL": _zeroifnull,
    "NULLIFZERO": _nullifzero,
    "DATEADD": _dateadd,
    "TO_DATE": _to_date,
    "TO_TIMESTAMP": _to_timestamp,
}
