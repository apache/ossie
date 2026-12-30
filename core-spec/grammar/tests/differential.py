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

"""Compare the reference grammar and the Python validator on portable expressions.

Run explicitly from the repository root with Java 11+ on PATH:

    uv run --with pytest --with pyyaml --with antlr4-python3-runtime==4.13.2 \
        --with jsonschema --with sqlglot -m pytest core-spec/grammar/tests/differential.py
"""

import pytest
from test_expression_grammar import REPO, example_expressions, lines, parse


@pytest.fixture
def validate_expression(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "validation"))
    from validate import validate_sql_expression

    def validate(text):
        return validate_sql_expression(text, "OSSIE_SQL_2026", "fixture")

    return validate


def shared_cases():
    for name, accepted in (("valid.txt", True), ("invalid.txt", False)):
        expressions = lines(name)
        assert expressions, name
        for text in expressions:
            yield pytest.param(text, accepted, id=f"{name}: {text}")
    examples = list(example_expressions())
    assert examples, "no expressions found in examples/"
    for label, text in examples:
        yield pytest.param(text, True, id=label)


@pytest.mark.parametrize(("text", "accepted"), list(shared_cases()))
def test_shared_expression(ossie, validate_expression, text, accepted):
    errors = parse(ossie, text)[1]
    diagnostic = validate_expression(text)
    assert (not errors, diagnostic is None) == (accepted, accepted), (errors, diagnostic)


# Record current differences pending a decision on portable syntax. Removing a
# modifier or ordering clause can change the result. Controls only isolate syntax.
@pytest.mark.parametrize(
    ("text", "control"),
    [
        ("COUNT(source.*)", "COUNT(*)"),
        ("FIRST_VALUE(x) IGNORE NULLS OVER (ORDER BY d)", "FIRST_VALUE(x) OVER (ORDER BY d)"),
        ("LAST_VALUE(x) RESPECT NULLS OVER (ORDER BY d)", "LAST_VALUE(x) OVER (ORDER BY d)"),
        ("STRING_AGG(x, ',' ORDER BY y)", "STRING_AGG(x, ',')"),
        ("ARRAY_AGG(x ORDER BY y)", "ARRAY_AGG(x)"),
    ],
)
def test_validator_accepts_syntax_the_grammar_rejects(ossie, validate_expression, text, control):
    assert parse(ossie, text)[1], text
    assert validate_expression(text) is None
    assert not parse(ossie, control)[1], control
    assert validate_expression(control) is None
