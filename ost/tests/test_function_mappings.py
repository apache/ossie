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


from datetime import date, datetime

import duckdb
import pytest

from ossie_ost.expander import Catalog, expand


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("IFF(1500 > 1000, 1, 0)", 1),
        ("IFF(NULL, 1, 0)", 0),
        ("IFF(FALSE, 1, 0)", 0),
        ("ZEROIFNULL(NULL)", 0),
        ("ZEROIFNULL(300)", 300),
        ("NULLIFZERO(0)", None),
        ("NULLIFZERO(300)", 300),
        ("NULLIFZERO(NULL)", None),
        (
            "DATEADD(day, 7, DATE '1981-02-20')",
            datetime(1981, 2, 27),
        ),
        (
            "DATEADD(month, -1, DATE '2024-03-31')",
            datetime(2024, 2, 29),
        ),
        (
            "TO_DATE('2024-01-15')",
            date(2024, 1, 15),
        ),
        (
            "TO_TIMESTAMP('2024-01-15 10:30:00')",
            datetime(2024, 1, 15, 10, 30),
        ),
        ("TO_DATE(date_text)", date(2024, 1, 15)),
        (
            "TO_TIMESTAMP(timestamp_text)",
            datetime(2024, 1, 15, 10, 30),
        ),
        ("ZEROIFNULL(NULLIFZERO(0))", 0),
        (
            "DATEADD(day, 7, TO_DATE(date_text))",
            datetime(2024, 1, 22),
        ),
        (
            "DATEADD(day, days_to_add, TO_DATE(date_text))",
            datetime(2024, 1, 22),
        ),
        ("TO_DATE(NULL)", None),
        ("TO_TIMESTAMP(NULL)", None),
    ],
)
def test_required_function_execution(expression, expected):
    sql = expand(
        f"SELECT {expression} FROM (SELECT "
        "'2024-01-15' AS date_text, "
        "'2024-01-15 10:30:00' AS timestamp_text, "
        "7 AS days_to_add) AS t",
        Catalog(),
    )

    with duckdb.connect() as con:
        assert con.execute(sql).fetchone()[0] == expected


@pytest.mark.parametrize(
    "expression, function",
    [
        ("IFF(TRUE, 1)", "IFF"),
        ("IFF(TRUE, 1, 0, 2)", "IFF"),
        ("ZEROIFNULL()", "ZEROIFNULL"),
        ("ZEROIFNULL(1, 2)", "ZEROIFNULL"),
        ("NULLIFZERO()", "NULLIFZERO"),
        ("NULLIFZERO(1, 2)", "NULLIFZERO"),
        ("DATEADD(day, 7)", "DATEADD"),
        ("DATEADD(day, 7, CURRENT_DATE, 1)", "DATEADD"),
        ("TO_DATE()", "TO_DATE"),
        ("TO_TIMESTAMP()", "TO_TIMESTAMP"),
    ],
)
def test_invalid_function_arguments(expression, function):
    with pytest.raises(ValueError, match=function):
        expand(f"SELECT {expression}", Catalog())
