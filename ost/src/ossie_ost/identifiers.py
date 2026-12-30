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

"""Identifier rules shared by lowering and expansion."""

import unicodedata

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


def normalize_name(name: str) -> str:
    """Return the normalized form of a name in the model.

    A name in the model is an identifier without quotes; it is regular
    if it would be valid unquoted.
    """
    return name.upper() if is_regular(name) else name
