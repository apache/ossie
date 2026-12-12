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

import json
from pathlib import Path

import pytest
import yaml

from ossie import OssieConceptMapping, OssieDocument, OssieDocumentReference, OssieMappingDocument


@pytest.fixture
def mapping_data() -> dict:
    # A Gravitino mapping export identifies both documents by name.
    return {
        "version": "0.3.0.dev0",
        "name": "customer_mapping",
        "ontology_ref": {"name": "Sales"},
        "semantic_model_ref": {"name": "sales_model"},
        "concept_mappings": [{"concept": "CustomerId", "object_mappings": [{"expression": "customers.customer_id"}]}],
    }


@pytest.mark.parametrize("name", ["flights", "people", "sap_business_partner"])
def test_mapping_example_round_trip(name: str) -> None:
    text = (Path(__file__).parents[2] / "examples" / f"{name}.mapping.yaml").read_text()
    expected = yaml.safe_load(text)
    mapping = OssieMappingDocument.from_ossie_yaml(text)

    assert isinstance(mapping, OssieDocument)
    assert isinstance(mapping.concept_mappings[0], OssieConceptMapping)
    assert mapping.ontology_ref.iri == expected["ontology_ref"]["iri"]
    assert mapping.semantic_model_ref.iri == expected["semantic_model_ref"]["iri"]
    assert json.loads(mapping.to_ossie_json()) == yaml.safe_load(mapping.to_ossie_yaml()) == expected
    assert OssieMappingDocument.from_ossie_json(mapping.to_ossie_json()) == mapping
    assert OssieMappingDocument.from_ossie_yaml(mapping.to_ossie_yaml()) == mapping


def test_name_only_references(mapping_data: dict) -> None:
    mapping = OssieMappingDocument.from_ossie_json(json.dumps(mapping_data))
    assert mapping.ontology_ref == OssieDocumentReference(name="Sales")
    assert mapping.semantic_model_ref == OssieDocumentReference(name="sales_model")
    assert yaml.safe_load(mapping.to_ossie_yaml()) == mapping_data


def test_optional_fields_and_empty_mappings(mapping_data: dict) -> None:
    mapping_data.update(
        concept_mappings=[],
        description="Catalog export",
        nonportable_extensions=[{"vendor_name": "CUBE", "data": {"tag": None}}],
    )
    mapping = OssieMappingDocument.from_ossie_json(json.dumps(mapping_data))
    assert json.loads(mapping.to_ossie_json()) == mapping_data


@pytest.mark.parametrize("key", ["version", "name", "ontology_ref", "semantic_model_ref", "concept_mappings"])
def test_missing_mapping_property(mapping_data: dict, key: str) -> None:
    del mapping_data[key]
    with pytest.raises(ValueError, match=key):
        OssieMappingDocument.from_ossie_json(json.dumps(mapping_data))


@pytest.mark.parametrize("ref", [{"iri": "./other"}, {"name": ""}, {"name": "Sales", "iri": ""}, {"name": "Sales", "extra": 1}])
def test_invalid_mapping_reference(mapping_data: dict, ref: dict) -> None:
    mapping_data["ontology_ref"] = ref
    with pytest.raises(ValueError, match="ontology_ref"):
        OssieMappingDocument.from_ossie_json(json.dumps(mapping_data))


def test_standalone_mapping_rejects_embedded_model(mapping_data: dict) -> None:
    mapping_data["semantic_model"] = {"version": "0.3.0.dev0", "name": "sales_model", "datasets": []}
    with pytest.raises(ValueError, match="semantic_model"):
        OssieMappingDocument.from_ossie_json(json.dumps(mapping_data))
