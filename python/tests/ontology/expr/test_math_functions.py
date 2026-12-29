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

"""Math functions in ontology formulas (core spec, expression_language.md, Basic Math).

ABS, CEIL/CEILING, FLOOR, MOD, ROUND, SIGN and TRUNC/TRUNCATE parse to a
`FunctionCall` under the function's canonical name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ossie.ontology.expr.common import ScalarFunction
from ossie.ontology.expr.factory import MappingFormulaParserFactory
from ossie.ontology.expr.formula.lexer import FormulaLexer
from ossie.ontology.expr.formula.model import FactRef, Formula, FunctionCall, LiteralHandle, VarHandle
from ossie.ontology.expr.formula.parser import FormulaParser
from ossie.ontology.expr.model import Expression
from ossie.ontology.model import OntologyComponent
from ossie.ontology.parser import OssieParser


def parse(formula: str):
    return FormulaParser(OntologyComponent()).parse_formula(formula)


def tree(node):
    """Render an AST as nested tuples: `(op or function, *args)` or a leaf's text."""
    if isinstance(node, Expression):
        return (node.op().value, *(tree(arg) for arg in node.args()))
    if isinstance(node, FunctionCall):
        return (node.function().value, *(tree(arg) for arg in node.args()))
    assert isinstance(node, (LiteralHandle, VarHandle)), node
    return str(node)


@pytest.mark.parametrize(
    "formula, expected",
    [
        ("ABS(x)", ("ABS", "x")),
        ("CEIL(x)", ("CEIL", "x")),
        ("CEILING(x)", ("CEIL", "x")),
        ("FLOOR(x)", ("FLOOR", "x")),
        ("MOD(x, 100)", ("MOD", "x", "100")),
        ("ROUND(x, 2)", ("ROUND", "x", "2")),
        ("SIGN(x)", ("SIGN", "x")),
        ("TRUNC(x, 2)", ("TRUNC", "x", "2")),
        ("TRUNCATE(x, 2)", ("TRUNC", "x", "2")),
    ],
)
def test_each_function_parses_under_its_canonical_name(formula, expected):
    assert tree(parse(formula)) == expected


@pytest.mark.parametrize(
    "formula, expected",
    [
        # Scale up, cut to a whole number, then scale back.
        ("FLOOR(x * 1000) / 1000", ("/", ("FLOOR", ("*", "x", "1000")), "1000")),
        ("y == ROUND(x, 2)", ("==", "y", ("ROUND", "x", "2"))),
        ("-FLOOR(x)", ("-", "0", ("FLOOR", "x"))),
        ("ROUND(FLOOR(x) + 1, 0)", ("ROUND", ("+", ("FLOOR", "x"), "1"), "0")),
        ("ABS(x) < SIGN(y)", ("<", ("ABS", "x"), ("SIGN", "y"))),
    ],
)
def test_functions_compose_with_operators(formula, expected):
    assert tree(parse(formula)) == expected


@pytest.mark.parametrize(
    "formula, message",
    [
        ("FLOOR(x, 2)", "FLOOR takes 1 argument, got 2"),
        ("MOD(x)", "MOD takes 2 arguments, got 1"),
        ("ROUND(x)", "ROUND takes 2 arguments, got 1"),
        ("TRUNCATE(x, 2, 3)", "TRUNCATE takes 2 arguments, got 3"),
        ("FLOOR()", "Unable to parse"),
    ],
)
def test_a_wrong_argument_count_is_rejected(formula, message):
    with pytest.raises(ValueError, match=message):
        parse(formula)


def test_calls_compare_by_function_and_arguments():
    call = parse("CEILING(x)")
    assert call == parse("CEIL(x)")
    assert hash(call) == hash(parse("CEIL(x)"))
    assert call != parse("FLOOR(x)")
    assert call != parse("CEIL(y)")


def test_a_call_prints_as_it_is_written():
    call = parse("ROUND(x, 2)")
    assert str(call) == "ROUND(x, 2)"
    assert repr(call).startswith("FunctionCall{ROUND(")


def lex(text: str) -> list[tuple[str, object]]:
    lexer = FormulaLexer().lexer
    lexer.input(text)
    return [(t.type, t.value) for t in lexer]


def test_function_names_are_upper_case_like_the_keywords():
    assert lex("FLOOR(x) floor(x) CEILING (x)") == [
        ("FUNCTION", "FLOOR"),
        ("LPAREN", "("),
        ("ID", "x"),
        ("RPAREN", ")"),
        ("ID", "floor"),
        ("LPAREN", "("),
        ("ID", "x"),
        ("RPAREN", ")"),
        ("FUNCTION", "CEILING"),
        ("LPAREN", "("),
        ("ID", "x"),
        ("RPAREN", ")"),
    ]


@pytest.mark.parametrize("text", ["FLOOR", "FLOOR > 0", "Lot.FLOOR", "MYFLOOR(x)", "FLOORS(x)"])
def test_a_function_name_not_called_stays_an_identifier(text):
    """Only a call lexes as FUNCTION, so a concept or relationship may share a name with one."""
    assert "FUNCTION" not in [kind for kind, _ in lex(text)]


@pytest.mark.parametrize("formula", ["Lot.FLOOR(x)", "Lot . FLOOR (x)"])
def test_a_function_name_after_a_dot_is_a_relationship(tmp_path: Path, formula: str):
    fact = FormulaParser(load(tmp_path).ontology).parse_formula(formula)
    assert isinstance(fact, FactRef)
    assert str(fact) == "Lot.FLOOR(x)"


def test_from_name_resolves_aliases_case_insensitively():
    assert ScalarFunction.from_name("ceiling") is ScalarFunction.CEIL
    with pytest.raises(ValueError, match="Unknown function: SQRT"):
        ScalarFunction.from_name("SQRT")


SPEC = """\
version: 0.3.0.dev0
name: MathFunctions
requires: [%(requires)s]
concepts:
- name: Quantity
  type: ValueType
  extends: [Decimal]
- name: Lot
  type: EntityType
  identify_by: [id]
  relationships:
  - name: id
    roles: [{concept: Integer, name: id}]
    verbalizes: ['{Lot} has {Integer:id}']
    multiplicity: OneToOne
  - name: size
    roles: [{concept: Decimal, name: size}]
    verbalizes: ['{Lot} has {Decimal:size}']
    multiplicity: ManyToOne
  - name: whole
    roles: [{concept: Quantity, name: whole}]
    verbalizes: ['{Lot} has whole {Quantity:whole}']
    multiplicity: ManyToOne
    derived_by: ['%(body)s']
  - name: FLOOR
    roles: [{concept: Integer, name: floor}]
    verbalizes: ['{Lot} has floor {Integer:floor}']
    multiplicity: ManyToOne
"""


def load(tmp_path: Path, body: str = "whole == Quantity(Lot.size)", requires: str = ""):
    path = tmp_path / "math.yaml"
    path.write_text(SPEC % {"body": body, "requires": requires}, encoding="utf-8")
    return OssieParser().parse(path)


@pytest.mark.parametrize(
    "body",
    [
        "whole == Quantity(FLOOR(Lot.size))",
        "whole == Quantity(ROUND(Lot.size * 1000, 0) / 1000)",
        "size == Lot.size AND whole == Quantity(MOD(size, 100))",
        # A relationship named like a function is read off as one, and called as the other.
        "whole == Quantity(FLOOR(Lot.FLOOR))",
    ],
)
def test_a_derivation_calling_functions_validates(tmp_path: Path, body: str):
    """Loading a relationship's derivation runs the collector and validator over the call."""
    model = load(tmp_path, body)
    lot = model.ontology.lookup_concept("Lot")
    assert lot is not None, f"Lot concept not found in {model.ontology.concepts}"
    lot_whole = model.ontology.lookup_concept_relationship(lot, "whole")
    assert lot_whole is not None, "Lot.whole relationship not found in the model"
    (rule,) = lot_whole.derived_by

    assert isinstance(rule, Formula)
    assert rule.raw_expr == body


def test_an_unresolved_reference_inside_a_function_is_caught(tmp_path: Path):
    with pytest.raises(ValueError, match="Unresolved reference 'nowhere'"):
        load(tmp_path, "whole == Quantity(FLOOR(nowhere))")


def test_an_ontology_level_constraint_may_call_functions_within_exists(tmp_path: Path):
    (constraint,) = load(tmp_path, requires="'EXISTS(ABS(Lot.size) > 0)'").ontology.requires
    assert constraint.raw_expr == "EXISTS(ABS(Lot.size) > 0)"


def test_an_unbound_reference_inside_a_function_is_caught(tmp_path: Path):
    """The ontology-level unbound-reference pass looks into a call's arguments."""
    with pytest.raises(ValueError, match=r"Unbound reference\(s\) 'Lot'"):
        load(tmp_path, requires="'ABS(Lot.size) > 0'")


def parse_mapping(validation_dir: Path, expression: str):
    model = OssieParser().parse(validation_dir / "mapping_formula_valid.yaml")
    (mapping,) = model.ontology_mappings
    return MappingFormulaParserFactory()(expression, ontology=model.ontology, semantic_model=mapping.semantic_model)


@pytest.mark.parametrize(
    "expression",
    [
        "FLOOR(PAYMENTS.cashReceived)",
        "ROUND(PAYMENTS.cashReceived - PAYMENTS.change, 2)",
        "Amount(FLOOR(PAYMENTS.cashReceived))",
    ],
)
def test_a_mapping_expression_may_call_functions(validation_dir: Path, expression: str):
    assert isinstance(parse_mapping(validation_dir, expression), Formula)


def test_a_value_type_wrapper_stays_outermost_in_a_mapping(validation_dir: Path):
    with pytest.raises(ValueError, match="must enclose the whole mapping expression"):
        parse_mapping(validation_dir, "FLOOR(Amount(PAYMENTS.cashReceived))")
