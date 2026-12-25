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


"""Rule formulas using the string length constraints from the SAP example."""

import json
from pathlib import Path

import pytest
import yaml

from ossie.ontology.converter.ossie_to_spec.converter import OssieToSpecConverter
from ossie.ontology.expr.formula.model import ConceptRefHandle, FactRef, VarHandle
from ossie.ontology.expr.formula.parser import FormulaParser
from ossie.ontology.model import FormulaFactory, OntologyComponent, SemanticModel
from ossie.ontology.parser import OssieParser


def document(rule):
    return {
        "version": "0.3.0.dev0",
        "name": "codes",
        "concepts": [
            {"name": "TextCode", "type": "ValueType", "extends": ["String"]},
            {"name": "IntegerValue", "type": "ValueType", "extends": ["Integer"]},
            {"name": "CountryCode", "type": "ValueType", "extends": ["TextCode"], "requires": [rule]},
        ],
    }


def parse(tmp_path, data, **kwargs):
    path = tmp_path / "codes.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return OssieParser(**kwargs).parse(path).ontology


@pytest.mark.parametrize("suffix", ["yaml", "json"])
def test_sap_length_constraints_round_trip(tmp_path, suffix):
    example = Path(__file__).resolve().parents[4] / "examples" / "sap_business_partner.ontology.yaml"
    original = example.read_text(encoding="utf-8")
    path = tmp_path / f"sap.{suffix}"
    path.write_text(original if suffix == "yaml" else json.dumps(yaml.safe_load(original)), encoding="utf-8")
    limits = {
        "BusinessPartnerNumber": 10,
        "CustomerNumber": 10,
        "CountryCode": 3,
        "SalesOrganization": 4,
        "DistributionChannel": 2,
        "Division": 2,
    }
    for _ in range(2):
        model = OssieParser().parse(path)
        for name, limit in limits.items():
            concept = model.ontology.lookup_concept(name)
            (rule,) = concept.requires
            assert rule.raw_expr == f"LENGTH({name}) <= {limit}"
            assert str(rule.expr()[0]) == rule.raw_expr
            assert rule.expr_info().concept_ref_handles == [(ConceptRefHandle(concept), concept)]
            assert not rule.expr_info().fact_refs
        spec = OssieToSpecConverter.convert(model)
        path.write_text(spec.to_ossie_yaml() if suffix == "yaml" else spec.to_ossie_json(), encoding="utf-8")


@pytest.mark.parametrize(
    "rule, message",
    [
        ("LENGTH(CountryCode) <= 3 AND LENGTH(Missing) > 0", "Unresolved reference 'Missing'"),
        ("LENGTH('ok') == 2 OR LENGTH(IntegerValue) > 0", "String"),
        ("LENGTH(IntegerValue) > 0 AND LENGTH(CountryCode) <= 3", "String"),
        ("LENGTH(Missing) <= 3", "Unresolved reference 'Missing'"),
        ("LENGTH(CountryCode,) <= 3", "Unable to parse"),
        ("LENGTH(,CountryCode) <= 3", "Unable to parse"),
        ("LENGTH() <= 3", "Unable to parse"),
        ("LENGTH(CountryCode, CountryCode) <= 3", "exactly one"),
        ("LENGTH(IntegerValue) <= 3", "String"),
        ("LENGTH(TRUE) <= 3", "String"),
        ("LENGTH(42) <= 3", "String"),
        ("LENGTH(LENGTH(CountryCode)) <= 3", "String"),
        ("UNKNOWN(CountryCode) <= 3", "Unresolved reference 'UNKNOWN'"),
        ("LENGTH_EXTRA(CountryCode) <= 3", "Unresolved reference 'LENGTH_EXTRA'"),
        ("length(CountryCode) <= 3", "Unresolved reference 'length'"),
    ],
)
def test_invalid_length_rule(tmp_path, rule, message):
    with pytest.raises(ValueError, match=message):
        parse(tmp_path, document(rule))


@pytest.mark.parametrize("reverse", [False, True])
def test_length_checks_supertypes_across_both_branches(tmp_path, reverse):
    data = document("LENGTH(CountryCode) <= 3")
    code = data["concepts"][-1]
    data["concepts"].append({"name": "ShortCode", "type": "ValueType", "extends": ["String"]})
    code["extends"] = ["TextCode", "ShortCode"]
    if reverse:
        code["extends"].reverse()
        data["concepts"].reverse()
    rule = parse(tmp_path, data).lookup_concept("CountryCode").requires[0]
    assert str(rule.expr()[0]) == "LENGTH(CountryCode) <= 3"

    # The ontology still declares String, but neither branch leads to it.
    data["concepts"].append({"name": "NumberCode", "type": "ValueType", "extends": ["Integer"]})
    code["extends"] = ["IntegerValue", "NumberCode"]
    with pytest.raises(ValueError, match="String"):
        parse(tmp_path, data)


def test_length_in_compound_rule(tmp_path):
    text = "LENGTH(CountryCode) + 1 <= 4 AND LENGTH('台灣') == 2"
    rule = parse(tmp_path, document(text)).lookup_concept("CountryCode").requires[0]
    assert rule.raw_expr == text
    assert [str(call) for call in rule.expr_info().lengths] == ["LENGTH(CountryCode)", "LENGTH('台灣')"]
    assert len(rule.expr_info().concept_ref_handles) == 1
    assert not rule.expr_info().var_handles
    assert not rule.expr_info().fact_refs


def test_length_does_not_bind_free_references(tmp_path):
    data = document("LENGTH(CountryCode) <= 3")
    data["requires"] = ["LENGTH(CountryCode) <= 3"]
    with pytest.raises(ValueError, match="Unbound reference"):
        parse(tmp_path, data)


def test_length_preserves_declared_names_and_raw_factory(tmp_path):
    data = document("LENGTH == 'x'")
    data["concepts"].append({"name": "LENGTH", "type": "ValueType", "extends": ["String"]})
    ontology = parse(tmp_path, data)
    parser = FormulaParser(ontology)
    assert isinstance(parser.parse_formula("LENGTH"), ConceptRefHandle)
    assert isinstance(parser.parse_formula("LENGTH(CountryCode)"), FactRef)
    text = "LENGTH(Missing) <= 3"
    raw = parse(tmp_path, document(text), formula_factory=FormulaFactory())
    assert raw.lookup_concept("CountryCode").requires[0].raw_expr == text


def test_length_is_not_reserved_in_other_scopes():
    ontology = OntologyComponent()
    parser = FormulaParser(ontology)
    assert isinstance(parser.parse_formula("LENGTH"), VarHandle)
    string = ontology.ensure_builtin_concept("String")
    assert isinstance(parser.parse_formula("LENGTH(x)", {VarHandle("LENGTH"): string}), FactRef)
    mapping_parser = FormulaParser(ontology, SemanticModel("sales"))
    assert isinstance(mapping_parser.parse_formula("LENGTH(x)"), FactRef)


@pytest.mark.parametrize("suffix", ["(CountryCode)", ".id"])
def test_length_result_cannot_be_called_or_traversed(tmp_path, suffix):
    with pytest.raises(ValueError, match="result of LENGTH"):
        parse(tmp_path, document(f"LENGTH(CountryCode){suffix}"))


def test_length_keeps_relationship_calls_and_named_roles(tmp_path):
    data = document("LENGTH(CountryCode) <= 3")
    data["concepts"].append(
        {
            "name": "Country",
            "type": "EntityType",
            "identify_by": ["LENGTH"],
            "relationships": [
                {
                    "name": "LENGTH",
                    "roles": [{"concept": "CountryCode", "name": "code"}],
                    "multiplicity": "OneToOne",
                    "verbalizes": ["{Country} has {CountryCode:code}"],
                    "requires": ["LENGTH(code) <= 3"],
                }
            ],
            "requires": ["Country.LENGTH(CountryCode)"],
        }
    )
    country = parse(tmp_path, data).lookup_concept("Country")
    assert len(country.requires[0].expr_info().fact_refs) == 1
    (relationship,) = country.identify_by.values()
    assert relationship.name == "LENGTH"
    assert relationship.requires[0].expr_info().lengths[0].argument == VarHandle("code")


def test_length_round_trip_distinguishes_text_and_references(tmp_path):
    text = "LENGTH('LENGTH(Missing),()') > 0 AND LENGTH ((CountryCode)) IN (2, 3)"
    path = tmp_path / "codes.yaml"
    path.write_text(yaml.safe_dump(document(text)), encoding="utf-8")
    parser = OssieParser()
    model = parser.parse(path)
    path = path.with_suffix(".json")
    path.write_text(OssieToSpecConverter.convert(model).to_ossie_json(), encoding="utf-8")
    concept = parser.parse(path).ontology.lookup_concept("CountryCode")
    (rule,) = concept.requires
    assert rule.raw_expr == text
    # IN becomes two comparisons. Only the real references bind to CountryCode.
    assert [str(call) for call in rule.expr_info().lengths] == [
        "LENGTH('LENGTH(Missing),()')",
        "LENGTH(CountryCode)",
        "LENGTH(CountryCode)",
    ]
    assert [ref for _, ref in rule.expr_info().concept_ref_handles] == [concept, concept]


def test_length_parser_recovers_after_an_invalid_call():
    parser = FormulaParser(OntologyComponent())
    with pytest.raises(ValueError, match="exactly one"):
        parser.parse_formula("LENGTH('a', 'b')")
    assert str(parser.parse_formula("LENGTH('') == 0")) == "LENGTH('') == 0"


def test_length_accepts_builtin_string_and_checks_types_without_it(tmp_path):
    data = document("LENGTH(String) <= 3")
    ontology = parse(tmp_path, data)
    (rule,) = ontology.lookup_concept("CountryCode").requires
    assert rule.expr_info().concept_ref_handles[0][1] is ontology.lookup_concept("String")

    integer = data["concepts"][1]
    data["concepts"] = [integer]
    integer["requires"] = ["LENGTH(IntegerValue) <= 3"]
    with pytest.raises(ValueError, match="String"):
        parse(tmp_path, data)
    integer["requires"] = ["LENGTH('台灣') == 2"]
    assert parse(tmp_path, data).lookup_concept("String") is None


def test_user_defined_string_name_does_not_make_an_integer_a_string(tmp_path):
    data = document("LENGTH(String) <= 3")
    code = data["concepts"][-1]
    code.update(name="String", extends=["Integer"])
    data["concepts"] = [code]
    with pytest.raises(ValueError, match="LENGTH expects a String"):
        parse(tmp_path, data)


def test_rule_support_does_not_enable_length_in_mappings(validation_dir, tmp_path):
    source = (validation_dir / "mapping_formula_valid.yaml").read_text(encoding="utf-8")
    path = tmp_path / "mapping.yaml"
    path.write_text(source.replace("PAYMENTS.cashReceived - PAYMENTS.change", "LENGTH(PAYMENTS.id)"), encoding="utf-8")
    with pytest.raises(ValueError, match="Unresolved variable 'LENGTH' in mapping expression"):
        OssieParser().parse(path)
