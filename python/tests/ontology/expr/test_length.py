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
from ossie.ontology.expr.common import ScalarFunction
from ossie.ontology.expr.formula.model import ConceptRefHandle, FunctionCall
from ossie.ontology.expr.formula.parser import FormulaParser
from ossie.ontology.model import FormulaFactory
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
        ("LENGTH(Missing) <= 3", "Unresolved reference"),
        ("LENGTH() <= 3", "Unable to parse"),
        ("LENGTH(CountryCode, CountryCode) <= 3", "LENGTH takes 1 argument"),
        ("UNKNOWN(CountryCode) <= 3", "Unresolved reference"),
        ("length(CountryCode) <= 3", "Unresolved reference"),
    ],
)
def test_invalid_length_rule(tmp_path, rule, message):
    with pytest.raises(ValueError, match=message):
        parse(tmp_path, document(rule))


def test_length_does_not_bind_free_references(tmp_path):
    data = document("LENGTH(CountryCode) <= 3")
    data["requires"] = ["LENGTH(CountryCode) <= 3"]
    with pytest.raises(ValueError, match="Unbound reference"):
        parse(tmp_path, data)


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


def test_length_bare_raw_and_function(tmp_path):
    data = document("LENGTH(CountryCode) <= 3")
    data["concepts"].append({"name": "LENGTH", "type": "ValueType", "extends": ["String"]})
    parser = FormulaParser(parse(tmp_path, data))
    assert isinstance(parser.parse_formula("LENGTH"), ConceptRefHandle)
    call = parser.parse_formula("LENGTH(CountryCode)")
    assert isinstance(call, FunctionCall)
    assert call.function() is ScalarFunction.LENGTH
    assert len(call.args()) == 1
    text = "LENGTH(Missing) <= 3"
    raw = parse(tmp_path, document(text), formula_factory=FormulaFactory())
    assert raw.lookup_concept("CountryCode").requires[0].raw_expr == text


def test_length_in_compound_rule(tmp_path):
    text = "LENGTH(CountryCode) + 1 <= 4 AND LENGTH('台灣') == 2"
    rule = parse(tmp_path, document(text)).lookup_concept("CountryCode").requires[0]
    assert rule.raw_expr == text
    assert len(rule.expr_info().concept_ref_handles) == 1
    assert not rule.expr_info().fact_refs
