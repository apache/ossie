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

from __future__ import annotations

from enum import Enum


class AggMethod(str, Enum):  # noqa: UP042
    SUM = "SUM"
    MIN = "MIN"
    MAX = "MAX"
    COUNT = "COUNT"
    AVG = "AVG"

    @classmethod
    def from_value(cls, value) -> AggMethod:
        """
        Look up an enum instance by a string value (case-insensitive).
        """
        if not isinstance(value, str):
            raise TypeError("value must be a string")
        try:
            return cls(value.strip().upper())
        except ValueError as e:
            raise ValueError(f"Unknown aggregation method: {value}") from e


class ScalarFunction(str, Enum):  # noqa: UP042
    """Scalar functions (expression_language.md), by their canonical names."""

    ABS = "ABS"
    CEIL = "CEIL"
    FLOOR = "FLOOR"
    LENGTH = "LENGTH"
    MOD = "MOD"
    ROUND = "ROUND"
    SIGN = "SIGN"
    TRUNC = "TRUNC"

    @property
    def arity(self) -> int:
        """The number of arguments the function takes."""
        return _SCALAR_FUNCTION_ARITY[self]

    @classmethod
    def from_name(cls, name: str) -> ScalarFunction:
        """
        Look up a function by its name or alias (case-insensitive).
        """
        key = name.strip().upper()
        try:
            return cls(SCALAR_FUNCTION_ALIASES.get(key, key))
        except ValueError as e:
            raise ValueError(f"Unknown function: {name}") from e


SCALAR_FUNCTION_ALIASES = {"CEILING": "CEIL", "TRUNCATE": "TRUNC"}

_SCALAR_FUNCTION_ARITY = {
    ScalarFunction.ABS: 1,
    ScalarFunction.CEIL: 1,
    ScalarFunction.FLOOR: 1,
    ScalarFunction.LENGTH: 1,
    ScalarFunction.MOD: 2,
    ScalarFunction.ROUND: 2,
    ScalarFunction.SIGN: 1,
    ScalarFunction.TRUNC: 2,
}
