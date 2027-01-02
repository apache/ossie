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

"""Validate ontology mappings and mapping documents against the local schemas."""

import json
import re
import sys
import urllib.request
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

_REPO = Path(__file__).parents[2]


@pytest.fixture
def ontology_validator() -> Draft202012Validator:
    core = json.loads((_REPO / "core-spec/ossie-schema.json").read_text())
    ontology = json.loads((_REPO / "ontology/ontology.json").read_text())
    Draft202012Validator.check_schema(core)
    Draft202012Validator.check_schema(ontology)
    resource = Resource.from_contents(core)
    # Resolve both the core schema's canonical ID and the retrieval URL used by
    # ontology references locally. Registry never fetches over HTTP.
    registry = Registry().with_resources(
        [
            (core["$id"], resource),
            (
                "https://raw.githubusercontent.com/apache/ossie/main/core-spec/ossie-schema.json",
                resource,
            ),
        ]
    )
    return Draft202012Validator(ontology, registry=registry)


def _ontology(semantic_model: object) -> dict:
    return {
        "version": "0.3.0.dev0",
        "name": "sales",
        "ai_context": {"instructions": "Use for sales analysis"},
        "concepts": [{"name": "Order", "type": "EntityType"}],
        "ontology_mappings": [
            {
                "name": "sales_mapping",
                "semantic_model": semantic_model,
                "concept_mappings": [],
            }
        ],
    }


def _semantic_model() -> dict:
    return {
        "version": "0.3.0.dev0",
        "name": "sales_model",
        "datasets": [{"name": "orders", "source": "sales.public.orders"}],
    }


def test_ontology_accepts_complete_core_document(ontology_validator):
    ontology_validator.validate(_ontology(_semantic_model()))


@pytest.mark.parametrize("required_property", ["version", "name", "datasets"])
def test_embedded_model_requires_core_document_properties(ontology_validator, required_property):
    model = _semantic_model()
    del model[required_property]

    errors = list(ontology_validator.iter_errors(_ontology(model)))

    assert len(errors) == 1
    assert errors[0].validator == "required"
    assert required_property in errors[0].message
    assert list(errors[0].absolute_path) == ["ontology_mappings", 0, "semantic_model"]


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0", "0.2.0.dev0", "", None, 2])
def test_embedded_model_rejects_invalid_version(ontology_validator, version):
    model = _semantic_model()
    model["version"] = version

    errors = list(ontology_validator.iter_errors(_ontology(model)))

    assert errors
    assert all(list(error.absolute_path) == ["ontology_mappings", 0, "semantic_model", "version"] for error in errors)


@pytest.mark.parametrize(
    "model",
    [
        {**_semantic_model(), "datasets": []},
        {**_semantic_model(), "unexpected": True},
        {"semantic_model": _semantic_model()},
        [_semantic_model()],
    ],
)
def test_embedded_model_rejects_invalid_document_shapes(ontology_validator, model):
    assert not ontology_validator.is_valid(_ontology(model))


def test_flights_embedded_models_validate_as_core_documents(ontology_validator):
    flights = yaml.safe_load((_REPO / "examples/flights.yaml").read_text())

    assert flights["ontology_mappings"]
    for mapping in flights["ontology_mappings"]:
        # Validate the embedded core documents without expanding this test to
        # unrelated ontology concept and relationship constraints.
        ontology_validator.validate(_ontology(mapping["semantic_model"]))


# --- Standalone mapping documents -------------------------------------------

_VALIDATE_PATH = Path(__file__).parents[1] / "validate.py"
_SPEC = spec_from_file_location("ossie_validate_for_ontology", _VALIDATE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_VALIDATE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_VALIDATE)

_ONTOLOGY_RAW_URL = "https://raw.githubusercontent.com/apache/ossie/main/ontology/ontology.json"


@pytest.fixture
def offline(monkeypatch):
    def reject_request(*args, **kwargs):
        pytest.fail("Schema validation must not make HTTP requests")

    monkeypatch.setattr(urllib.request, "urlopen", reject_request)
    monkeypatch.setattr("jsonschema.validators.urlopen", reject_request, raising=False)


@pytest.fixture
def mapping_schema() -> dict:
    schema = json.loads((_REPO / "ontology/mapping.json").read_text())
    Draft202012Validator.check_schema(schema)
    return schema


def _schema(relative_path: str) -> dict:
    return json.loads((_REPO / relative_path).read_text())


def _mapping_document() -> dict:
    return {
        "version": "0.3.0.dev0",
        "name": "sales_mapping",
        "ontology_ref": {"name": "sales", "iri": "./sales.ontology.yaml"},
        "semantic_model_ref": {
            "name": "sales_model",
            "iri": "./sales.semantic_model.yaml",
        },
        "concept_mappings": [
            {
                "concept": "Order",
                "object_mappings": [{"expression": "orders.order_id"}],
            }
        ],
    }


@pytest.mark.parametrize("uri", ["https://github.com/apache/ossie/ontology/ontology.json", _ONTOLOGY_RAW_URL])
def test_ontology_schema_references_resolve_offline(offline, uri):
    concept_mapping = _mapping_document()["concept_mappings"][0]

    assert _VALIDATE.validate_schema(concept_mapping, {"$ref": uri + "#/$defs/ConceptMapping"}) == []


def test_plain_semantic_model_does_not_load_ontology_schema(offline, monkeypatch):
    core_schema = _schema("core-spec/ossie-schema.json")
    ontology_path = (_REPO / "ontology/ontology.json").resolve()
    original_read_text = Path.read_text
    _VALIDATE._retrieve_local_schema.cache_clear()

    def reject_ontology_read(path, *args, **kwargs):
        if path.resolve() == ontology_path:
            pytest.fail("Plain semantic model validation must not load ontology.json")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", reject_ontology_read)

    assert _VALIDATE.validate_schema(_semantic_model(), core_schema) == []


@pytest.mark.parametrize("failure", ["missing", "malformed"])
def test_unavailable_referenced_ontology_is_validation_error(offline, mapping_schema, monkeypatch, failure):
    ontology_path = (_REPO / "ontology/ontology.json").resolve()
    original_read_text = Path.read_text
    _VALIDATE._retrieve_local_schema.cache_clear()

    def fail_ontology_read(path, *args, **kwargs):
        if path.resolve() == ontology_path:
            if failure == "missing":
                raise FileNotFoundError(path)
            return "{"
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_ontology_read)

    errors = _VALIDATE.validate_schema(_mapping_document(), mapping_schema)
    expected_ref = f"{_ONTOLOGY_RAW_URL}#/$defs/ConceptMapping"

    assert errors == [f"[Schema] Cannot resolve schema reference: {expected_ref}"]


@pytest.mark.parametrize(
    "example, schema_path",
    [
        ("flights.ontology.yaml", "ontology/ontology.json"),
        ("flights.semantic_model.yaml", "core-spec/ossie-schema.json"),
        ("flights.mapping.yaml", "ontology/mapping.json"),
    ],
)
def test_split_flights_examples_validate_offline(offline, example, schema_path):
    document = yaml.safe_load((_REPO / "examples" / example).read_text())

    assert _VALIDATE.validate_schema(document, _schema(schema_path)) == []


def test_split_flights_examples_match_embedded_example():
    flights = yaml.safe_load((_REPO / "examples/flights.yaml").read_text())
    ontology = yaml.safe_load((_REPO / "examples/flights.ontology.yaml").read_text())
    model = yaml.safe_load((_REPO / "examples/flights.semantic_model.yaml").read_text())
    mapping = yaml.safe_load((_REPO / "examples/flights.mapping.yaml").read_text())
    (embedded,) = flights.pop("ontology_mappings")

    assert ontology == flights
    assert model == embedded["semantic_model"]
    assert mapping["concept_mappings"] == embedded["concept_mappings"]
    assert mapping["ontology_ref"]["name"] == ontology["name"]
    assert mapping["semantic_model_ref"]["name"] == model["name"]


def test_mapping_document_accepts_references(offline, mapping_schema):
    assert _VALIDATE.validate_schema(_mapping_document(), mapping_schema) == []


def test_mapping_document_reference_iri_is_optional(offline, mapping_schema):
    document = _mapping_document()
    del document["ontology_ref"]["iri"]
    del document["semantic_model_ref"]["iri"]

    assert _VALIDATE.validate_schema(document, mapping_schema) == []


@pytest.mark.parametrize(
    "required_property",
    ["version", "name", "ontology_ref", "semantic_model_ref", "concept_mappings"],
)
def test_mapping_document_requires_property(offline, mapping_schema, required_property):
    document = _mapping_document()
    del document[required_property]

    errors = _VALIDATE.validate_schema(document, mapping_schema)

    assert errors == [f"[Schema] (root): '{required_property}' is a required property"]


@pytest.mark.parametrize("reference", ["ontology_ref", "semantic_model_ref"])
def test_mapping_document_reference_requires_name(offline, mapping_schema, reference):
    document = _mapping_document()
    del document[reference]["name"]

    assert _VALIDATE.validate_schema(document, mapping_schema)


@pytest.mark.parametrize(
    "container, field",
    [
        (None, "name"),
        ("ontology_ref", "name"),
        ("ontology_ref", "iri"),
        ("semantic_model_ref", "name"),
        ("semantic_model_ref", "iri"),
    ],
)
def test_mapping_document_rejects_empty_identifiers(offline, mapping_schema, container, field):
    document = _mapping_document()
    target = document if container is None else document[container]
    target[field] = ""

    assert _VALIDATE.validate_schema(document, mapping_schema)


def _detailed_ontology() -> dict:
    """Build an ontology exercising every string that names something."""
    return {
        "version": "0.3.0.dev0",
        "name": "sales",
        "prefixes": {"foaf": "http://xmlns.com/foaf/0.1/"},
        "requires": ["orders.total > 0"],
        "concepts": [
            {
                "name": "Order",
                "type": "EntityType",
                "extends": ["Record"],
                "identify_by": ["order_id"],
                "iri": "http://example.org/Order",
                "relationships": [
                    {
                        "name": "order_id",
                        "verbalizes": ["{Order} is identified by {OrderId}"],
                        "iri": "http://example.org/orderId",
                        "roles": [{"concept": "OrderId", "name": "identifier"}],
                    }
                ],
            }
        ],
    }


def _ontology_schema_errors(document) -> list[str]:
    return _VALIDATE.validate_schema(document, _schema("ontology/ontology.json"))


def test_ontology_concepts_cannot_be_empty():
    document = _detailed_ontology()
    document["concepts"] = []

    assert _ontology_schema_errors(document) == ["[Schema] concepts: [] should be non-empty"]


def test_ontology_rejects_the_former_ontology_list():
    """`ontology` was renamed to `concepts`; the old key is not an alias."""
    document = _detailed_ontology()
    document["ontology"] = document.pop("concepts")

    assert _ontology_schema_errors(document) == [
        "[Schema] (root): 'concepts' is a required property",
        "[Schema] (root): Additional properties are not allowed ('ontology' was unexpected)",
    ]


def test_ontology_concepts_are_named_by_name():
    """A concept's own name is `name`; `concept` is kept for references to a concept."""
    document = _detailed_ontology()
    document["concepts"] = [{"concept": "Order", "type": "EntityType"}]

    assert _ontology_schema_errors(document) == [
        "[Schema] concepts -> 0: 'name' is a required property",
        "[Schema] concepts -> 0: Additional properties are not allowed ('concept' was unexpected)",
    ]


def test_ontology_concepts_declare_their_type():
    document = _detailed_ontology()
    document["concepts"] = [{"name": "Order"}]

    assert _ontology_schema_errors(document) == ["[Schema] concepts -> 0: 'type' is a required property"]


def _only_min_length_paths(validator, document) -> list[tuple]:
    """Paths of the minLength errors, so a case cannot pass on another error."""
    return [tuple(error.absolute_path) for error in validator.iter_errors(document) if error.validator == "minLength"]


@pytest.mark.parametrize(
    "mutate, path",
    [
        (lambda d: d.update(name=""), ("name",)),
        (lambda d: d["prefixes"].update(foaf=""), ("prefixes", "foaf")),
        (lambda d: d.update(requires=[""]), ("requires", 0)),
        (lambda d: d["concepts"][0].update(name=""), ("concepts", 0, "name")),
        (lambda d: d["concepts"][0].update(extends=[""]), ("concepts", 0, "extends", 0)),
        (lambda d: d["concepts"][0].update(identify_by=[""]), ("concepts", 0, "identify_by", 0)),
        (lambda d: d["concepts"][0].update(iri=""), ("concepts", 0, "iri")),
        (lambda d: d["concepts"][0]["relationships"][0].update(name=""), ("concepts", 0, "relationships", 0, "name")),
        (
            lambda d: d["concepts"][0]["relationships"][0].update(verbalizes=[""]),
            ("concepts", 0, "relationships", 0, "verbalizes", 0),
        ),
        (lambda d: d["concepts"][0]["relationships"][0].update(iri=""), ("concepts", 0, "relationships", 0, "iri")),
        (
            lambda d: d["concepts"][0]["relationships"][0]["roles"][0].update(concept=""),
            ("concepts", 0, "relationships", 0, "roles", 0, "concept"),
        ),
        (
            lambda d: d["concepts"][0]["relationships"][0]["roles"][0].update(name=""),
            ("concepts", 0, "relationships", 0, "roles", 0, "name"),
        ),
    ],
    ids=[
        "ontology-name",
        "prefix-iri",
        "requires-expression",
        "concept-name",
        "extends",
        "identify_by",
        "concept-iri",
        "relationship-name",
        "verbalizes",
        "relationship-iri",
        "role-concept",
        "role-name",
    ],
)
def test_ontology_rejects_empty_identifiers(ontology_validator, mutate, path):
    """A string that names something cannot be empty; a description still can."""
    document = _detailed_ontology()
    assert not _only_min_length_paths(ontology_validator, document)

    mutate(document)

    assert _only_min_length_paths(ontology_validator, document) == [path]


def test_ontology_still_accepts_an_empty_description(ontology_validator):
    """Descriptions are free text, so the constraint does not reach them."""
    document = _detailed_ontology()
    document["description"] = ""
    document["concepts"][0]["description"] = ""
    document["concepts"][0]["relationships"][0]["description"] = ""

    assert not _only_min_length_paths(ontology_validator, document)


def _only_unique_items_paths(validator, document) -> list[tuple]:
    """Paths of the uniqueItems errors, so a case cannot pass on another error."""
    return [tuple(error.absolute_path) for error in validator.iter_errors(document) if error.validator == "uniqueItems"]


@pytest.mark.parametrize(
    "mutate, path",
    [
        (lambda d: d.update(requires=["1 = 1", "1 = 1"]), ("requires",)),
        (lambda d: d["concepts"][0].update(extends=["Record", "Record"]), ("concepts", 0, "extends")),
        (lambda d: d["concepts"][0].update(derived_by=["1 = 1", "1 = 1"]), ("concepts", 0, "derived_by")),
        (lambda d: d["concepts"][0].update(identify_by=["order_id", "order_id"]), ("concepts", 0, "identify_by")),
        (lambda d: d["concepts"][0].update(requires=["1 = 1", "1 = 1"]), ("concepts", 0, "requires")),
        (
            lambda d: d["concepts"][0]["relationships"][0].update(derived_by=["1 = 1", "1 = 1"]),
            ("concepts", 0, "relationships", 0, "derived_by"),
        ),
        (
            lambda d: d["concepts"][0]["relationships"][0].update(requires=["1 = 1", "1 = 1"]),
            ("concepts", 0, "relationships", 0, "requires"),
        ),
        (
            lambda d: d["concepts"][0]["relationships"][0].update(verbalizes=["{Order} is identified by {OrderId}"] * 2),
            ("concepts", 0, "relationships", 0, "verbalizes"),
        ),
    ],
    ids=[
        "ontology-requires",
        "extends",
        "concept-derived_by",
        "identify_by",
        "concept-requires",
        "relationship-derived_by",
        "relationship-requires",
        "verbalizes",
    ],
)
def test_ontology_rejects_a_list_that_repeats_an_entry(ontology_validator, mutate, path):
    """Each of these lists is a set.

    A second copy says nothing the first did not.
    """
    document = _detailed_ontology()
    assert not _only_unique_items_paths(ontology_validator, document)

    mutate(document)

    assert _only_unique_items_paths(ontology_validator, document) == [path]


def test_ontology_accepts_two_entries_that_differ_only_in_text(ontology_validator):
    """The schema compares entries as written, not by what they mean.

    Two expressions that evaluate alike are still two entries, so this reaches
    only the exact copies a producer emits by mistake.
    """
    document = _detailed_ontology()
    document["concepts"][0]["requires"] = ["1 = 1", "1 = 1 "]

    assert not _only_unique_items_paths(ontology_validator, document)


def _mapping_with_nested_mappings() -> dict:
    document = _mapping_document()
    document["concept_mappings"] = [
        {
            "concept": "Order",
            "object_mappings": [
                {
                    "concept": "Order",
                    "referent_mappings": [{"relationship": "order_id", "expression": "orders.order_id"}],
                }
            ],
            "link_mappings": [
                {
                    "relationship": "customer",
                    "object_mapping": {"expression": "orders.customer_id"},
                }
            ],
        }
    ]
    return document


@pytest.mark.parametrize(
    "mutate, path",
    [
        (lambda d: d["concept_mappings"][0].update(concept=""), ("concept_mappings", 0, "concept")),
        (
            lambda d: d["concept_mappings"][0]["object_mappings"][0].update(concept=""),
            ("concept_mappings", 0, "object_mappings", 0, "concept"),
        ),
        (
            lambda d: d["concept_mappings"][0]["object_mappings"][0]["referent_mappings"][0].update(relationship=""),
            ("concept_mappings", 0, "object_mappings", 0, "referent_mappings", 0, "relationship"),
        ),
        (
            lambda d: d["concept_mappings"][0]["object_mappings"][0]["referent_mappings"][0].update(expression=""),
            ("concept_mappings", 0, "object_mappings", 0, "referent_mappings", 0, "expression"),
        ),
        (
            lambda d: d["concept_mappings"][0]["link_mappings"][0].update(relationship=""),
            ("concept_mappings", 0, "link_mappings", 0, "relationship"),
        ),
        (
            lambda d: d["concept_mappings"][0]["link_mappings"][0]["object_mapping"].update(expression=""),
            ("concept_mappings", 0, "link_mappings", 0, "object_mapping", "expression"),
        ),
    ],
    ids=[
        "concept-mapping-concept",
        "object-mapping-concept",
        "referent-mapping-relationship",
        "referent-mapping-expression",
        "link-mapping-relationship",
        "object-mapping-expression",
    ],
)
def test_mapping_document_rejects_empty_ontology_identifiers(offline, mapping_schema, mutate, path):
    """The mapping schema takes these $defs from ontology.json, constraints included."""
    validator = Draft202012Validator(mapping_schema, registry=_VALIDATE._SCHEMA_REGISTRY)
    document = _mapping_with_nested_mappings()
    assert not _only_min_length_paths(validator, document)

    mutate(document)

    assert _only_min_length_paths(validator, document) == [path]


@pytest.mark.parametrize(
    "mutate",
    [
        # Embedding a complete semantic model instead of referencing one.
        lambda d: d.update(semantic_model_ref=_semantic_model()),
        # More than one semantic model or ontology per mapping document.
        lambda d: d.update(semantic_model_ref=[d["semantic_model_ref"], d["semantic_model_ref"]]),
        lambda d: d.update(ontology_ref=[d["ontology_ref"], d["ontology_ref"]]),
        # Unknown fields, including a document-kind discriminator.
        lambda d: d.update(kind="mapping"),
        lambda d: d["ontology_ref"].update(version="1.0"),
        # Wrong specification version.
        lambda d: d.update(version="0.1.0"),
    ],
    ids=[
        "embedded-semantic-model",
        "two-semantic-models",
        "two-ontologies",
        "kind-field",
        "unknown-reference-field",
        "wrong-version",
    ],
)
def test_mapping_document_rejects_invalid_shapes(offline, mapping_schema, mutate):
    document = _mapping_document()
    mutate(document)

    assert _VALIDATE.validate_schema(document, mapping_schema)


@pytest.mark.parametrize(
    "mutate",
    [
        # A concept mapping populating neither objects nor links.
        lambda d: d["concept_mappings"].append({"concept": "Customer"}),
        # An object mapping that computes nothing and references nothing.
        lambda d: d["concept_mappings"][0]["object_mappings"].append({}),
        lambda d: d["concept_mappings"][0]["object_mappings"].append({"concept": "Order"}),
        # A referent mapping that computes nothing and references nothing.
        lambda d: d["concept_mappings"][0]["object_mappings"].append({"referent_mappings": [{"relationship": "placed_by"}]}),
        # Present but empty: an empty array satisfies `required` on its own.
        lambda d: d["concept_mappings"].append({"concept": "Customer", "object_mappings": []}),
        lambda d: d["concept_mappings"].append({"concept": "Customer", "link_mappings": []}),
        lambda d: d["concept_mappings"][0]["object_mappings"].append({"referent_mappings": []}),
        lambda d: d["concept_mappings"][0]["object_mappings"].append(
            {"referent_mappings": [{"relationship": "placed_by", "referent_mappings": []}]}
        ),
    ],
    ids=[
        "concept-mapping-populates-nothing",
        "empty-object-mapping",
        "object-mapping-names-only-a-concept",
        "referent-mapping-resolves-nothing",
        "empty-object-mappings-array",
        "empty-link-mappings-array",
        "empty-referent-mappings-array",
        "empty-nested-referent-mappings-array",
    ],
)
def test_mapping_document_rejects_a_mapping_that_maps_nothing(offline, mapping_schema, mutate):
    """Each pair is required-if-the-other-is-absent in `ontology.md`.

    The rule is stated in the Concept mappings, Object mappings and Referent mappings
    sections, but was not expressed in the schema, so `{}` was a legal object mapping
    and a document could declare a concept while saying nothing about how to populate
    it. An empty array satisfies `required`, so each array is also `minItems: 1`.
    """
    document = _mapping_document()
    mutate(document)

    assert _VALIDATE.validate_schema(document, mapping_schema)


def test_mapping_document_accepts_either_side_of_each_pair(offline, mapping_schema, tmp_path):
    """The alternative to the one the base document uses is equally valid."""
    document = _write_mapping_set(tmp_path)
    document["concept_mappings"][0]["object_mappings"].append(
        {"referent_mappings": [{"relationship": "customer", "expression": "orders.customer_id"}]}
    )
    document["concept_mappings"].append(
        {
            "concept": "Customer",
            "link_mappings": [{"object_mapping": {"expression": "orders.customer_id"}}],
        }
    )

    assert not _VALIDATE.validate_schema(document, mapping_schema)
    # The document also resolves against the sales ontology and model, so it stays a valid example.
    assert _cross_check(tmp_path, mapping_schema, document) == []


def test_mapping_document_accepts_both_sides_of_each_pair(offline, mapping_schema, tmp_path):
    """The rule is at least one, not exactly one, which is why it is `anyOf`.

    `ontology.md` makes each property required only when the other is absent, so a
    mapping carrying both is not forbidden. `oneOf` would reject this document.
    """
    document = _write_mapping_set(tmp_path)
    document["concept_mappings"][0].update(
        object_mappings=[
            {
                "expression": "orders.order_id",
                "referent_mappings": [
                    {
                        "relationship": "customer",
                        "expression": "orders.customer_id",
                        "referent_mappings": [{"relationship": "nr", "expression": "orders.customer_id"}],
                    }
                ],
            }
        ],
        link_mappings=[{"object_mapping": {"expression": "orders.order_id"}}],
    )

    assert not _VALIDATE.validate_schema(document, mapping_schema)
    # The document also resolves against the sales ontology and model, so it stays a valid example.
    assert _cross_check(tmp_path, mapping_schema, document) == []


# ---------------------------------------------------------------------------
# Mapping documents: cross-checks against the referenced ontology and model.
# ---------------------------------------------------------------------------


def _sales_ontology() -> dict:
    def relationship(name: str, concept: str) -> dict:
        return {
            "name": name,
            "roles": [{"concept": concept}],
            "verbalizes": [f"{{_}} has {{{concept}}}"],
        }

    return {
        "version": "0.3.0.dev0",
        "name": "sales",
        "concepts": [
            {
                "name": "Party",
                "type": "EntityType",
                "relationships": [relationship("nr", "Integer")],
            },
            # Customer inherits nr from Party.
            {
                "name": "Customer",
                "type": "EntityType",
                "extends": ["Party"],
                "identify_by": ["nr"],
            },
            {
                "name": "Order",
                "type": "EntityType",
                "identify_by": ["nr"],
                "relationships": [
                    relationship("nr", "Integer"),
                    relationship("customer", "Customer"),
                    # Named at a link mapping root in the undeclared-concept test, so unary.
                    {"name": "placed_by", "verbalizes": ["{Order} is placed"]},
                    relationship("total", "Decimal"),
                    # Unary: a link at level 1, and nothing for a referent to resolve on.
                    {"name": "active", "verbalizes": ["{Order} is active"]},
                ],
            },
        ],
    }


def _sales_model() -> dict:
    expression = {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "order_id"}]}
    return {
        "version": "0.3.0.dev0",
        "name": "sales_model",
        "datasets": [
            {
                "name": "orders",
                "source": "sales.public.orders",
                "fields": [
                    {"name": "order_id", "expression": expression},
                    {"name": "customer_id", "expression": expression},
                ],
            }
        ],
    }


def _write_mapping_set(tmp_path, mapping=None, ontology=None, model=None) -> dict:
    """Write the three documents next to each other and return the mapping."""
    mapping = _mapping_document() if mapping is None else mapping
    (tmp_path / "sales.ontology.yaml").write_text(yaml.safe_dump(_sales_ontology() if ontology is None else ontology))
    (tmp_path / "sales.semantic_model.yaml").write_text(yaml.safe_dump(_sales_model() if model is None else model))
    return mapping


def _cross_check(tmp_path, mapping_schema, mapping) -> list[str]:
    return _VALIDATE.validate_document(mapping, mapping_schema, tmp_path)


def _mapping_cli(monkeypatch, capsys, *args):
    argv = [str(_VALIDATE_PATH), "--schema", str(_REPO / "ontology/mapping.json"), *map(str, args)]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as caught:
        _VALIDATE.main()
    return caught.value.code, capsys.readouterr().out


def test_local_mapping_files_check_both_references(offline, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    mapping = _mapping_document()
    del mapping["ontology_ref"]["iri"]
    del mapping["semantic_model_ref"]["iri"]
    folder = tmp_path / "exports"
    folder.mkdir()
    path = folder / "mapping.json"
    path.write_text(json.dumps(mapping))
    # An explicit path is a file name relative to the working directory, without URI decoding.
    ontology = Path("sales #1%20.json")
    ontology.write_text(json.dumps(_sales_ontology()))
    model = Path("model.yaml")
    model.write_text(yaml.safe_dump(_sales_model()))
    args = ["--ontology-file", ontology, "--semantic-model-file", model, "--", path]
    code, output = _mapping_cli(monkeypatch, capsys, *args)
    assert code == 0 and "skipped" not in output
    assert path.read_text() == json.dumps(mapping)

    entry = mapping["concept_mappings"][0]
    entry["concept"] = "RetiredOrder"
    entry["object_mappings"][0]["expression"] = "orders.missing"
    path.write_text(json.dumps(mapping))
    code, output = _mapping_cli(monkeypatch, capsys, *args)
    assert code == 1
    assert "RetiredOrder" in output and "orders.missing" in output
    code, output = _mapping_cli(monkeypatch, capsys, path)
    assert code == 0 and output.count("cross-document checks for") == 2


def test_local_mapping_files_leave_the_other_reference_alone(offline, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "exports"
    folder.mkdir()
    mapping = _write_mapping_set(folder)
    del mapping["ontology_ref"]["iri"]
    mapping["concept_mappings"][0]["object_mappings"][0]["expression"] = "orders.missing"
    path = folder / "mapping.yaml"
    path.write_text(yaml.safe_dump(mapping))
    code, output = _mapping_cli(monkeypatch, capsys, path, "--ontology-file", folder / "sales.ontology.yaml")
    assert code == 1 and "orders.missing" in output and "skipped" not in output

    del mapping["semantic_model_ref"]["iri"]
    path.write_text(yaml.safe_dump(mapping))
    code, output = _mapping_cli(monkeypatch, capsys, path, "--semantic-model-file", folder / "sales.semantic_model.yaml")
    assert code == 1 and "orders.missing" in output
    assert "cross-document checks for ontology_ref skipped" in output


def test_local_mapping_files_validate_name_schema_and_file(offline, tmp_path, monkeypatch, capsys):
    mapping = _mapping_document()
    del mapping["ontology_ref"]["iri"]
    path = tmp_path / "mapping.yaml"
    _write_mapping_set(tmp_path, mapping=mapping)
    path.write_text(yaml.safe_dump(mapping))
    ontology = tmp_path / "local.json"
    args = [path, "--ontology-file", ontology]
    code, output = _mapping_cli(monkeypatch, capsys, *args)
    assert code == 1 and "does not resolve" in output
    code, output = _mapping_cli(monkeypatch, capsys, path, "--ontology-file", tmp_path)
    assert code == 1 and "regular file" in output
    ontology.write_text(json.dumps({**_sales_ontology(), "name": "other"}))
    code, output = _mapping_cli(monkeypatch, capsys, *args)
    assert code == 1 and "is named 'other'" in output
    ontology.write_text('{"name":"sales"}')
    code, output = _mapping_cli(monkeypatch, capsys, *args)
    assert code == 1 and "does not validate against ontology/ontology.json" in output


@pytest.mark.parametrize("flag", ["--ontology-file", "--semantic-model-file"])
def test_local_mapping_files_reject_ambiguous_arguments(offline, tmp_path, monkeypatch, capsys, flag):
    mapping = _write_mapping_set(tmp_path)
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(mapping))
    code, output = _mapping_cli(monkeypatch, capsys, path, flag, "ignored.yaml")
    assert code == 1 and "already has an iri" in output
    for args in ([flag], [flag, ""], [flag, "--report"], [flag, "a", flag, "b"], [flag, "a", path]):
        code, output = _mapping_cli(monkeypatch, capsys, path, *args)
        assert code == 1 and output.strip() == _VALIDATE.USAGE


def test_local_mapping_files_require_a_mapping(offline, tmp_path, monkeypatch, capsys):
    model = tmp_path / "model.json"
    model.write_text(json.dumps(_sales_model()))
    monkeypatch.setattr(sys, "argv", [str(_VALIDATE_PATH), str(model), "--ontology-file", "sales.yaml"])
    with pytest.raises(SystemExit) as caught:
        _VALIDATE.main()
    assert caught.value.code == 1
    assert "standalone mapping" in capsys.readouterr().out


def test_split_flights_mapping_cross_checks_against_its_documents(offline, mapping_schema):
    mapping = yaml.safe_load((_REPO / "examples/flights.mapping.yaml").read_text())

    diagnostics = _VALIDATE.validate_document(mapping, mapping_schema, _REPO / "examples")

    # Two Flight link mappings filter with "FLIGHT.id WHERE ( ... == TRUE )", which is
    # not a SQL expression, so their fields are skipped with a warning and nothing fails.
    assert [type(d) for d in diagnostics] == [_VALIDATE.ValidationWarning] * 2
    assert all("expression does not parse as a SQL expression" in d for d in diagnostics)
    assert all("concept_mappings -> 8 -> link_mappings -> " in d for d in diagnostics)


def test_mapping_cross_checks_accept_resolving_references(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    # Customer identifies itself by nr, a relationship declared on Party.
    mapping["concept_mappings"].append({"concept": "Customer", "object_mappings": [{"expression": "orders.customer_id"}]})

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


@pytest.mark.parametrize(
    "identify_by",
    [[], ["nr", "customer"], ["customer"], ["active"]],
    ids=["no-identifier", "compound", "entity-valued", "unary"],
)
def test_expression_only_mapping_requires_a_simple_identifier(offline, mapping_schema, tmp_path, identify_by):
    ontology = _sales_ontology()
    order = next(c for c in ontology["concepts"] if c["name"] == "Order")
    order["identify_by"] = identify_by
    mapping = _write_mapping_set(tmp_path, ontology=ontology)

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0: "
        "entity 'Order' has no simple identifier and requires referent_mappings",
    ]


def test_expression_only_mapping_uses_the_named_object_concept(offline, mapping_schema):
    examples = _REPO / "examples"
    mapping = yaml.safe_load((examples / "flights.mapping.yaml").read_text())
    mapping["concept_mappings"] = [
        {
            "concept": "Runway",
            "object_mappings": [
                {"concept": concept, "expression": "RUNWAY.airport_code"}
                for concept in ("Airport", "AirportCode", "String", "Any")
            ],
        }
    ]

    assert _cross_check(examples, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 3: "
        "entity 'Any' has no simple identifier and requires referent_mappings",
    ]


def test_expression_only_mapping_checks_the_referent_and_link_target(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    concepts = {c["name"]: c for c in ontology["concepts"]}
    del concepts["Customer"]["identify_by"]
    concepts["Order"]["identify_by"].append("customer")
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"] = [
        {
            "concept": "Order",
            "link_mappings": [
                {
                    "object_mapping": {
                        "referent_mappings": [
                            {"relationship": "nr", "expression": "orders.order_id"},
                            {"relationship": "customer", "expression": "orders.customer_id"},
                        ]
                    },
                    "children": [{"relationship": "customer", "object_mapping": {"expression": "orders.customer_id"}}],
                }
            ],
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        f"[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> {path}: "
        "entity 'Customer' has no simple identifier and requires referent_mappings"
        for path in ("object_mapping -> referent_mappings -> 1", "children -> 0 -> object_mapping")
    ]


def test_expression_only_mapping_accepts_an_inherited_simple_identifier(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    concepts = {c["name"]: c for c in ontology["concepts"]}
    # Party declares the identifier; Customer inherits it.
    concepts["Party"]["identify_by"] = concepts["Customer"].pop("identify_by")
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"].append({"concept": "Customer", "object_mappings": [{"expression": "orders.customer_id"}]})

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


@pytest.mark.parametrize(
    ("extends", "expected"),
    [
        (["Party", "License"], []),
        (
            ["License", "Party"],
            [
                "[Reference] concept_mappings -> 1 -> object_mappings -> 0: "
                "entity 'Customer' has no simple identifier and requires referent_mappings"
            ],
        ),
    ],
    ids=["simple-first", "compound-first"],
)
def test_expression_only_mapping_inherits_the_first_supertype_identifier(offline, mapping_schema, tmp_path, extends, expected):
    ontology = _sales_ontology()
    concepts = {c["name"]: c for c in ontology["concepts"]}
    concepts["Party"]["identify_by"] = concepts["Customer"].pop("identify_by")
    # License has a compound identifier; the supertype written first decides.
    ontology["concepts"].append(
        {
            "name": "License",
            "type": "EntityType",
            "identify_by": ["acct", "seat_nr"],
            "relationships": [
                {"name": name, "roles": [{"concept": "Integer"}], "verbalizes": ["{_} has {Integer}"]}
                for name in ("acct", "seat_nr")
            ],
        }
    )
    concepts["Customer"]["extends"] = extends
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"].append({"concept": "Customer", "object_mappings": [{"expression": "orders.customer_id"}]})

    assert _cross_check(tmp_path, mapping_schema, mapping) == expected


def _set_relationship(concept: dict, name: str, *roles: str) -> None:
    """Declare the relationship on the concept, in place of one it already has by that name."""
    others = [r for r in concept.get("relationships", []) if r["name"] != name]
    verbalizes = " ".join(["{_} has", *(f"{{{role}}}" for role in roles)])
    relationship = {"name": name, "roles": [{"concept": role} for role in roles], "verbalizes": [verbalizes]}
    concept["relationships"] = [*others, relationship]


_NO_SIMPLE_IDENTIFIER = [
    "[Reference] concept_mappings -> 1 -> object_mappings -> 0: "
    "entity 'Customer' has no simple identifier and requires referent_mappings"
]


@pytest.mark.parametrize(
    ("inherited", "own", "expected"),
    [("Integer", "Order", []), ("Order", "Integer", _NO_SIMPLE_IDENTIFIER)],
    ids=["simple-inherited", "entity-valued-inherited"],
)
def test_inherited_identifier_is_not_replaced_by_a_relationship_of_the_subtype(
    offline, mapping_schema, tmp_path, inherited, own, expected
):
    ontology = _sales_ontology()
    concepts = {c["name"]: c for c in ontology["concepts"]}
    concepts["Party"]["identify_by"] = concepts["Customer"].pop("identify_by")
    _set_relationship(concepts["Party"], "nr", inherited)
    # Customer.nr is another relationship than Party.nr, which identifies a Party.
    _set_relationship(concepts["Customer"], "nr", own)
    assert _VALIDATE.validate_ontology(ontology) == []
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"].append({"concept": "Customer", "object_mappings": [{"expression": "orders.customer_id"}]})

    assert _cross_check(tmp_path, mapping_schema, mapping) == expected


def test_inherited_identifier_is_not_replaced_by_a_relationship_of_another_supertype(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    concepts = {c["name"]: c for c in ontology["concepts"]}
    concepts["Party"]["identify_by"] = concepts["Customer"].pop("identify_by")
    # Account is written first but has no identifier, so Party's is inherited.
    account = {"name": "Account", "type": "EntityType"}
    _set_relationship(account, "nr", "Order")
    ontology["concepts"].append(account)
    concepts["Customer"]["extends"] = ["Account", "Party"]
    assert _VALIDATE.validate_ontology(ontology) == []
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"].append({"concept": "Customer", "object_mappings": [{"expression": "orders.customer_id"}]})

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


@pytest.mark.parametrize(
    ("extends", "expected"),
    [
        (["Party", "Account"], []),
        (
            ["Account", "Party"],
            [
                "[Reference] concept_mappings -> 1 -> link_mappings -> 0 -> children -> 0: "
                "relationship 'code' has arity 3 but is named at level 2"
            ],
        ),
    ],
    ids=["binary-first", "ternary-first"],
)
def test_mapping_relationship_resolves_on_the_first_supertype_that_declares_it(
    offline, mapping_schema, tmp_path, extends, expected
):
    ontology = _sales_ontology()
    concepts = {c["name"]: c for c in ontology["concepts"]}
    _set_relationship(concepts["Party"], "code", "String")
    account = {"name": "Account", "type": "EntityType"}
    _set_relationship(account, "code", "Date", "String")
    ontology["concepts"].append(account)
    concepts["Customer"]["extends"] = extends
    assert _VALIDATE.validate_ontology(ontology) == []
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"].append(
        {
            "concept": "Customer",
            "link_mappings": [
                {
                    "object_mapping": {"expression": "orders.customer_id"},
                    "children": [{"relationship": "code", "object_mapping": {"expression": "orders.order_id"}}],
                }
            ],
        }
    )

    assert _cross_check(tmp_path, mapping_schema, mapping) == expected


@pytest.mark.parametrize("reference", ["ontology_ref", "semantic_model_ref"])
def test_mapping_reference_must_name_the_document_it_resolves_to(offline, mapping_schema, tmp_path, reference):
    mapping = _write_mapping_set(tmp_path)
    mapping[reference]["name"] = "something_else"
    mapping["concept_mappings"][0]["concept"] = "Ordr"
    iri = mapping[reference]["iri"]
    actual = {"ontology_ref": "sales", "semantic_model_ref": "sales_model"}[reference]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    # The misnamed document is still the one the mapping points at, so the
    # checks against its content run as well.
    assert errors == [
        f"[Reference] {reference} names 'something_else' but the document at iri '{iri}' is named '{actual}'",
        "[Reference] concept_mappings -> 0: concept 'Ordr' is not declared in the ontology",
    ]


def test_mapping_concepts_must_be_declared_in_the_ontology(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"] = [
        {"concept": "Ordr", "object_mappings": [{"expression": "orders.order_id"}]},
        {
            "concept": "Order",
            "link_mappings": [
                {
                    "object_mapping": {"expression": "orders.order_id"},
                    "relationship": "placed_by",
                    "children": [
                        {
                            "object_mapping": {
                                "concept": "Custmer",
                                "expression": "orders.customer_id",
                            }
                        },
                        {
                            "object_mapping": {
                                "concept": "Integer",
                                "expression": "orders.customer_id",
                            }
                        },
                    ],
                }
            ],
        },
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0: concept 'Ordr' is not declared in the ontology",
        "[Reference] concept_mappings -> 1 -> link_mappings -> 0 -> children -> 0 -> object_mapping: "
        "concept 'Custmer' is not declared in the ontology",
    ]


def test_mapping_expressions_must_name_declared_fields(offline, mapping_schema, tmp_path):
    model = _sales_model()
    # A dataset that declares no fields list exposes no fields (spec.md, Name Resolution).
    model["datasets"].append({"name": "customers", "source": "sales.public.customers"})
    mapping = _write_mapping_set(tmp_path, model=model)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {"expression": "orders.order_id"},
        {"expression": "orders.order_nr + orders.order_nr"},
        # Regular identifiers match without regard to case (expression_language.md).
        {"expression": "ORDERS.Order_Id"},
        {"expression": "ORDERS.ORDER_NR"},
        # A quoted identifier matches as written, against the model's regular name upper-cased.
        {"expression": '"ORDERS"."ORDER_ID"'},
        {"expression": '"orders".order_id'},
        {"expression": 'orders."order_id"'},
        {"expression": "CONCAT(orders.order_id, '.', orders.customer_id)"},
        {"expression": "CASE WHEN orders.order_id > 0 THEN 'a.b' END"},
        {"expression": "CAST(orders.order_id AS pg_catalog.int4)"},
        {"expression": "orders.order_id::pg_catalog.int4"},
        {"expression": "transform(orders.order_id, x -> x.y)"},
        {"expression": "customers.anything"},
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 1: expression names "
        "'orders.order_nr' but dataset 'orders' declares no field 'order_nr'",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 3: expression names "
        "'ORDERS.ORDER_NR' but dataset 'orders' declares no field 'ORDER_NR'",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 5: expression names "
        "'\"orders\".order_id' but the semantic model declares no dataset '\"orders\"'",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 6: expression names "
        "'orders.\"order_id\"' but dataset 'orders' declares no field '\"order_id\"'",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 12: expression names "
        "'customers.anything' but dataset 'customers' declares no field 'anything'",
    ]


def test_mapping_correlated_subquery_reference_is_checked(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {"expression": "EXISTS(SELECT 1 FROM t WHERE t.a = orders.order_id)"},
        {"expression": "EXISTS(SELECT 1 FROM t WHERE t.a = orders.nonexistent)"},
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 1: expression names "
        "'orders.nonexistent' but dataset 'orders' declares no field 'nonexistent'",
    ]


def test_warning_before_the_mapping_checks_does_not_skip_them(offline, mapping_schema, tmp_path, monkeypatch):
    # No check that runs before the mapping checks warns on a mapping document
    # today, so one is made to: the gate must count errors, not diagnostics.
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["concept"] = "Ordr"
    validate_schema = _VALIDATE.validate_schema

    def warn_on_the_mapping(data, schema):
        warning = [_VALIDATE.ValidationWarning("[Schema] Warning: probe")] if data is mapping else []
        return warning + validate_schema(data, schema)

    monkeypatch.setattr(_VALIDATE, "validate_schema", warn_on_the_mapping)

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Schema] Warning: probe",
        "[Reference] concept_mappings -> 0: concept 'Ordr' is not declared in the ontology",
    ]


def test_mapping_qualifier_must_resolve_before_field_lookup(offline, mapping_schema, tmp_path):
    model = _sales_model()
    model["datasets"].append(
        {
            "name": "ORDERS",
            "source": "sales.public.orders_v2",
            "fields": [
                {"name": "status", "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "status"}]}}
            ],
        }
    )
    mapping = _write_mapping_set(tmp_path, model=model)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {"expression": "orders.order_id"},
        {"expression": "orders.status"},
        {"expression": "Orders.order_nr"},
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        f"[Reference] concept_mappings -> 0 -> object_mappings -> {index}: expression names "
        f"'{expr}' but dataset '{expr.split('.')[0]}' is ambiguous"
        for index, expr in enumerate(["orders.order_id", "orders.status", "Orders.order_nr"])
    ]


def test_mapping_declared_names_normalize_like_references(offline, mapping_schema, tmp_path):
    model = _sales_model()
    expression = {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "1"}]}
    model["datasets"] += [
        {
            "name": "order items",
            "source": "sales.public.order_items",
            "fields": [{"name": "Order Id", "expression": expression}],
        },
        {
            "name": "été",
            "source": "sales.public.ete",
            "fields": [
                {"name": "jour", "expression": expression},
                {"name": "from", "expression": expression},
            ],
        },
    ]
    mapping = _write_mapping_set(tmp_path, model=model)
    mapping["concept_mappings"][0]["object_mappings"] = [
        # A name that is not a regular identifier can only be written quoted,
        # so it matches as written.
        {"expression": '"order items"."Order Id"'},
        {"expression": '"ORDER ITEMS"."ORDER ID"'},
        # A name the parser reads unquoted is regular, whatever its first
        # letter, and so is a keyword it reads as a field.
        {"expression": "été.jour"},
        {"expression": "ÉTÉ.Jour"},
        {"expression": "été.from"},
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 1: expression names "
        '\'"ORDER ITEMS"."ORDER ID"\' but the semantic model declares no dataset '
        "'\"ORDER ITEMS\"'"
    ]


def test_mapping_dataset_without_fields_still_makes_a_qualifier_ambiguous(offline, mapping_schema, tmp_path):
    model = _sales_model()
    model["datasets"].append({"name": "ORDERS", "source": "sales.public.orders_v2"})
    model["datasets"].append({"name": "empty_ds", "source": "sales.public.empty_ds"})
    mapping = _write_mapping_set(tmp_path, model=model)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {"expression": "orders.order_id"},
        {"expression": "orders.order_nr"},
        {"expression": "empty_ds.order_nr"},
        {"expression": "order_id"},
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0: expression names "
        "'orders.order_id' but dataset 'orders' is ambiguous",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 1: expression names "
        "'orders.order_nr' but dataset 'orders' is ambiguous",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 2: expression names "
        "'empty_ds.order_nr' but dataset 'empty_ds' declares no field 'order_nr'",
    ]


@pytest.mark.parametrize(
    "expression, error",
    [
        # An empty string is rejected by the schema, before any SQL is parsed.
        (
            "",
            "[Schema] concept_mappings -> 0 -> object_mappings -> 0 -> expression: '' should be non-empty",
        ),
        # These carry characters, so minLength passes and the SQL check reports them.
        (
            "   ",
            "[Reference] concept_mappings -> 0 -> object_mappings -> 0: expression is empty",
        ),
        (
            "-- nothing",
            "[Reference] concept_mappings -> 0 -> object_mappings -> 0: expression is empty",
        ),
        (
            ";",
            "[Reference] concept_mappings -> 0 -> object_mappings -> 0: expression is empty",
        ),
    ],
    ids=["empty", "whitespace", "comment", "semicolon"],
)
def test_mapping_expression_that_holds_nothing_is_an_error(offline, mapping_schema, tmp_path, expression, error):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": expression}]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [error]


def test_mapping_expression_that_holds_nothing_is_an_error_without_the_model(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    (tmp_path / "sales.semantic_model.yaml").unlink()
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": "  "}]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert len(errors) == 2
    assert "does not resolve" in errors[0]
    assert errors[1] == ("[Reference] concept_mappings -> 0 -> object_mappings -> 0: expression is empty")


def test_mapping_expression_that_is_not_sql_is_skipped_with_a_warning(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {"expression": "orders.payload:customer.id"},
        {"expression": "orders.order_nr"},
    ]

    diagnostics = _cross_check(tmp_path, mapping_schema, mapping)

    assert [type(d) for d in diagnostics] == [_VALIDATE.ValidationWarning, str]
    assert diagnostics[0] == (
        "[Reference] Warning: concept_mappings -> 0 -> object_mappings -> 0: expression does "
        "not parse as a SQL expression, so the fields it names are not checked"
    )
    assert "declares no field 'order_nr'" in diagnostics[1]


def test_mapping_expressions_are_not_checked_without_sqlglot(offline, mapping_schema, tmp_path, monkeypatch):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": "orders.order_nr"}]
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", False)

    diagnostics = _cross_check(tmp_path, mapping_schema, mapping)

    assert diagnostics == [
        "[Reference] Warning: sqlglot is not installed, so the fields the mapping "
        "expressions name are not checked. Install with: pip install sqlglot"
    ]
    assert isinstance(diagnostics[0], _VALIDATE.ValidationWarning)


def _reference(dataset: str, field: str, dataset_quoted: bool = False, field_quoted: bool = False):
    """Return a FieldReference for a dataset.field written with the given quoting."""
    written = (
        f'"{dataset}"' if dataset_quoted else dataset,
        f'"{field}"' if field_quoted else field,
    )
    normalized = (
        dataset if dataset_quoted else dataset.upper(),
        field if field_quoted else field.upper(),
    )
    return _VALIDATE.FieldReference(written, normalized)


_ORDER_ID = _reference("orders", "order_id")


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("orders.order_id -- see orders.nope", [_ORDER_ID]),
        ("/* orders.nope */ orders.order_id", [_ORDER_ID]),
        ("'it''s a.b' || orders.order_id", [_ORDER_ID]),
        ("'orders.nope' || orders.order_id", [_ORDER_ID]),
        ("order_id", [_VALIDATE.FieldReference(("order_id",), ("ORDER_ID",))]),
        ("order_id + 1", []),
        ("(SELECT order_id FROM orders)", []),
        ("cat.sch.orders.order_id", []),
        ("orders.*", []),
        ("COUNT(*)", []),
        ("sch.fn(orders.order_id)", [_ORDER_ID]),
        ("CAST(orders.order_id AS pg_catalog.int4)", [_ORDER_ID]),
        ("orders.order_id::pg_catalog.int4", [_ORDER_ID]),
        ("transform(orders.order_id, x -> x.y)", [_ORDER_ID]),
        ("orders.order_id + orders.order_id", [_ORDER_ID]),
        ("1.5 * orders.order_id", [_ORDER_ID]),
        (
            "orders.order_id > 0 AND orders.amount > 1.5",
            [_ORDER_ID, _reference("orders", "amount")],
        ),
        ('"Orders".order_id', [_reference("Orders", "order_id", True, False)]),
        ('orders."Order Id"', [_reference("orders", "Order Id", False, True)]),
        # The quoted form is kept as written and the normalized one unescaped.
        ('"it""s".x', [_VALIDATE.FieldReference(('"it""s"', "x"), ('it"s', "X"))]),
        # A column inside a subquery that names a table or alias bound in that
        # query, or in a query around it, resolves there, not in the model. A
        # correlated reference to a dataset is still a reference.
        ("orders.order_id IN (SELECT o.id FROM other o)", [_ORDER_ID]),
        ("(SELECT MAX(o.amount) FROM other o WHERE o.id = orders.order_id)", [_ORDER_ID]),
        ("EXISTS(SELECT 1 FROM t WHERE t.a = orders.order_id)", [_ORDER_ID]),
        ("EXISTS(SELECT 1 FROM t AS u WHERE u.a = orders.order_id)", [_ORDER_ID]),
        ("EXISTS(SELECT 1 FROM sch.t WHERE t.a = orders.order_id)", [_ORDER_ID]),
        (
            "EXISTS(SELECT 1 FROM t JOIN u ON t.id = u.id WHERE u.v = orders.order_id)",
            [_ORDER_ID],
        ),
        (
            "EXISTS(SELECT 1 FROM (SELECT 1 AS k) AS s WHERE s.k = orders.order_id)",
            [_ORDER_ID],
        ),
        (
            "EXISTS(WITH c AS (SELECT 1 AS k FROM z) SELECT 1 FROM c WHERE c.k = orders.order_id)",
            [_ORDER_ID],
        ),
        (
            "EXISTS(SELECT 1 FROM UNNEST(orders.tags) AS u WHERE u.v = orders.order_id)",
            [_reference("orders", "tags"), _ORDER_ID],
        ),
        ("EXISTS(SELECT 1 FROM (VALUES (1)) AS t(k) WHERE t.k = orders.order_id)", [_ORDER_ID]),
        (
            "EXISTS(SELECT 1 FROM a PIVOT (SUM(x) FOR y IN ('p')) AS p WHERE p.x = orders.order_id)",
            [_ORDER_ID],
        ),
        ("EXISTS(SELECT 1 FROM a, b WHERE a.k = b.k AND b.z = orders.order_id)", [_ORDER_ID]),
        ("EXISTS(SELECT a.k FROM a GROUP BY a.k HAVING MAX(a.v) > orders.order_id)", [_ORDER_ID]),
        # Inside the query, a dataset's own name is bound like any table.
        ("EXISTS(SELECT 1 FROM orders AS o WHERE o.k = orders.order_id)", [_ORDER_ID]),
        ("EXISTS(SELECT 1 FROM orders WHERE orders.order_id > 0)", []),
        (
            "EXISTS(SELECT 1 FROM a WHERE EXISTS(SELECT 1 FROM b WHERE b.k = a.k AND a.z = orders.order_id))",
            [_ORDER_ID],
        ),
        # A name bound in a nested query, or in the other branch of a set
        # operation, is not visible outside it.
        (
            "EXISTS(SELECT 1 FROM a UNION ALL SELECT 1 FROM b WHERE a.k = orders.order_id)",
            [_reference("a", "k"), _ORDER_ID],
        ),
        (
            "EXISTS(SELECT 1 FROM a WHERE EXISTS(SELECT 1 FROM b) AND b.k = orders.order_id)",
            [_reference("b", "k"), _ORDER_ID],
        ),
        # Bindings follow identifier normalization: a quoted alias binds as written.
        (
            'EXISTS(SELECT 1 FROM t AS "Orders" WHERE "Orders".x = orders.order_id)',
            [_ORDER_ID],
        ),
        ('EXISTS(SELECT 1 FROM t AS "ORDERS" WHERE orders.order_id > 0)', []),
        # Not SQL expressions: a Snowflake path, a backslash escape, a backtick
        # identifier, nothing at all, token soup, and nesting past the recursion limit.
        ("orders.payload:customer.id", None),
        ("'it\\'s a.b' || orders.order_id", None),
        ("`a.b` + orders.order_id", None),
        ("", None),
        ("orders.order_id = {:}", None),
        ("(" * 5000 + "orders.order_id" + ")" * 5000, None),
        # Parsed as an expression, a dataset named like a keyword reads as a
        # column. A statement, or two expressions, does not parse.
        ("use.no_such_field", [_reference("use", "no_such_field")]),
        ("cache.x", [_reference("cache", "x")]),
        ("analyze.x", [_reference("analyze", "x")]),
        ("truncate.x", [_reference("truncate", "x")]),
        ("update.x", [_reference("update", "x")]),
        ("set.x", [_reference("set", "x")]),
        ("pivot.x", [_reference("pivot", "x")]),
        ("from.x", None),
        ("VALUES (1)", None),
        ("orders.order_id; DROP TABLE t", None),
        ("orders.order_id; orders.customer_id", None),
    ],
)
def test_mapping_field_references(expression, expected):
    assert _VALIDATE.field_references(expression) == expected


@pytest.mark.parametrize(
    "name, expected",
    [
        ("order_id", "ORDER_ID"),
        ("Order_Id", "ORDER_ID"),
        ("été", "ÉTÉ"),
        ("order", "ORDER"),
        ("from", "FROM"),
        ("case", "CASE"),
        ("order items", "order items"),
        ("order_id ", "order_id "),
        ("1x", "1x"),
        ("select", "select"),
    ],
)
def test_declared_name_is_upper_cased_only_when_regular(name, expected):
    assert _VALIDATE.declared_name(name) == expected


def test_mapping_expressions_in_referent_mappings_are_checked(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {
            "referent_mappings": [
                {
                    "relationship": "customer",
                    "referent_mappings": [{"relationship": "nr", "expression": "orders.customer_nr"}],
                }
            ]
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0 "
        "-> referent_mappings -> 0: expression names 'orders.customer_nr' but dataset 'orders' "
        "declares no field 'customer_nr'"
    ]


def test_sales_ontology_fixture_is_a_valid_ontology():
    assert _VALIDATE.validate_ontology(_sales_ontology()) == []


def test_mapping_relationships_resolve_on_their_concept(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"] = [
        {
            "concept": "Order",
            "object_mappings": [
                {
                    "referent_mappings": [
                        {"relationship": "nr", "expression": "orders.order_id"},
                        {
                            # Resolves on Customer, which inherits nr from Party.
                            "relationship": "customer",
                            "referent_mappings": [{"relationship": "Party.nr", "expression": "orders.customer_id"}],
                        },
                    ]
                }
            ],
            "link_mappings": [
                {
                    # The root maps Order itself, at level 1 for a unary relationship.
                    "object_mapping": {"referent_mappings": [{"relationship": "nr", "expression": "orders.order_id"}]},
                    "relationship": "active",
                    "children": [
                        {
                            "object_mapping": {
                                "concept": "Decimal",
                                "expression": "orders.order_id",
                            },
                            "relationship": "total",
                        },
                        {
                            # Maps the Customer in the last position of customer links.
                            "object_mapping": {"referent_mappings": [{"relationship": "nr", "expression": "orders.customer_id"}]},
                            "relationship": "customer",
                        },
                    ],
                }
            ],
        }
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_mapping_relationships_must_be_declared_on_their_concept(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"] = [
        {
            "concept": "Order",
            "object_mappings": [
                {
                    "referent_mappings": [
                        {"relationship": "nmbr", "expression": "orders.order_id"},
                        {
                            "relationship": "customer",
                            "referent_mappings": [{"relationship": "code", "expression": "orders.customer_id"}],
                        },
                    ]
                }
            ],
            "link_mappings": [
                {
                    # The root maps Order even though its own relationship does not resolve.
                    "object_mapping": {"referent_mappings": [{"relationship": "nmbr", "expression": "orders.order_id"}]},
                    "relationship": "placed",
                    "children": [
                        {
                            # Maps a Customer through the customer relationship's role.
                            "object_mapping": {
                                "referent_mappings": [{"relationship": "code", "expression": "orders.customer_id"}],
                            },
                            "relationship": "customer",
                        },
                        {
                            # An undeclared concept is reported once, by the concept check.
                            "object_mapping": {
                                "concept": "Custmer",
                                "referent_mappings": [{"relationship": "nr", "expression": "orders.customer_id"}],
                            },
                            "relationship": "customer",
                        },
                    ],
                }
            ],
        },
        {
            "concept": "Ordr",
            "object_mappings": [{"referent_mappings": [{"relationship": "nr", "expression": "orders.order_id"}]}],
        },
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 1 "
        "-> object_mapping: concept 'Custmer' is not declared in the ontology",
        "[Reference] concept_mappings -> 1: concept 'Ordr' is not declared in the ontology",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "relationship 'nmbr' is not declared on concept 'Order' or a concept it extends",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 1 "
        "-> referent_mappings -> 0: relationship 'code' is not declared on concept 'Customer' "
        "or a concept it extends",
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0: relationship 'placed' is not "
        "declared on concept 'Order' or a concept it extends",
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> object_mapping "
        "-> referent_mappings -> 0: relationship 'nmbr' is not declared on concept 'Order' or a "
        "concept it extends",
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 "
        "-> object_mapping -> referent_mappings -> 0: relationship 'code' is not declared on "
        "concept 'Customer' or a concept it extends",
    ]


def test_mapping_relationship_prefix_names_the_mapped_concept(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [
        {
            "referent_mappings": [
                {"relationship": "Custmer.nr", "expression": "orders.order_id"},
                {
                    "relationship": "customer",
                    "referent_mappings": [
                        # Order is neither Customer nor a concept Customer extends.
                        {"relationship": "Order.nr", "expression": "orders.customer_id"}
                    ],
                },
                {"relationship": "Order.nmbr", "expression": "orders.order_id"},
            ]
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "relationship 'Custmer.nr' names concept 'Custmer', which is not declared in the ontology",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 1 "
        "-> referent_mappings -> 0: relationship 'Order.nr' names concept 'Order' but this "
        "mapping maps 'Customer'",
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 2: "
        "relationship 'Order.nmbr' is not declared on concept 'Order' or a concept it extends",
    ]


@pytest.mark.parametrize(("name", "arity"), [("active", 1), ("Order.shipped", 3)])
@pytest.mark.parametrize("nested", [False, True], ids=["expression", "nested"])
def test_referent_mapping_requires_a_binary_relationship(offline, mapping_schema, tmp_path, name, arity, nested):
    ontology = _sales_ontology()
    order = next(c for c in ontology["concepts"] if c["name"] == "Order")
    _set_relationship(order, "shipped", "Customer", "Integer")
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    referent = {"relationship": name}
    if nested:
        # Do not try to resolve a child on the last role of a non-binary relationship.
        referent["referent_mappings"] = [{"relationship": "nr", "expression": "orders.order_id"}]
    else:
        referent["expression"] = "orders.order_id"
    mapping["concept_mappings"][0]["object_mappings"] = [{"referent_mappings": [referent]}]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        f"relationship '{name}' has arity {arity} but a referent mapping requires a binary relationship",
    ]


def test_nested_referent_checks_the_inherited_relationship(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    party = next(c for c in ontology["concepts"] if c["name"] == "Party")
    _set_relationship(party, "registered", "String", "Integer")
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    customer = {
        "relationship": "customer",
        "referent_mappings": [
            {"relationship": "Party.nr", "expression": "orders.customer_id"},
            {"relationship": "registered", "expression": "orders.customer_id"},
        ],
    }
    mapping["concept_mappings"][0]["object_mappings"] = [{"referent_mappings": [customer]}]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0 "
        "-> referent_mappings -> 1: relationship 'registered' has arity 3 but a referent mapping "
        "requires a binary relationship",
    ]


def test_referent_mapping_cannot_map_a_value_type(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    ontology["concepts"].append(
        {
            "name": "OrderCode",
            "type": "ValueType",
            "extends": ["String"],
            "relationships": [{"name": "length", "roles": [{"concept": "Integer"}], "verbalizes": ["{OrderCode} has {Integer}"]}],
        }
    )
    order = next(c for c in ontology["concepts"] if c["name"] == "Order")
    _set_relationship(order, "code", "OrderCode")
    referents = [{"relationship": "length", "expression": "orders.order_id"}]
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"] = [
        {
            "concept": "OrderCode",
            "object_mappings": [{"referent_mappings": referents}],
            "link_mappings": [{"object_mapping": {"referent_mappings": referents}}],
        },
        {
            "concept": "String",
            "object_mappings": [{"referent_mappings": referents}],
        },
        {
            "concept": "Order",
            "object_mappings": [
                {"concept": "OrderCode", "referent_mappings": referents},
                {"referent_mappings": [{"relationship": "code", "referent_mappings": referents}]},
                {"referent_mappings": [{"relationship": "nr", "referent_mappings": referents}]},
            ],
            "link_mappings": [
                {
                    "object_mapping": {"expression": "orders.order_id"},
                    "children": [
                        {"relationship": "code", "object_mapping": {"referent_mappings": referents}},
                        {"relationship": "total", "object_mapping": {"referent_mappings": referents}},
                    ],
                }
            ],
        },
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0: "
        "value type 'OrderCode' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> object_mapping: "
        "value type 'OrderCode' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 1 -> object_mappings -> 0: value type 'String' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 2 -> object_mappings -> 0: "
        "value type 'OrderCode' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 2 -> object_mappings -> 1 -> referent_mappings -> 0: "
        "value type 'OrderCode' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 2 -> object_mappings -> 2 -> referent_mappings -> 0: "
        "value type 'Integer' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 2 -> link_mappings -> 0 -> children -> 0 -> object_mapping: "
        "value type 'OrderCode' cannot be mapped with referent_mappings",
        "[Reference] concept_mappings -> 2 -> link_mappings -> 0 -> children -> 1 -> object_mapping: "
        "value type 'Decimal' cannot be mapped with referent_mappings",
    ]


def test_mapping_link_level_matches_relationship_arity(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "customer",
            "children": [{"object_mapping": {"expression": "orders.order_id"}, "relationship": "active"}],
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0: relationship 'customer' has arity 2 but is named at level 1",
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0: relationship "
        "'active' has arity 1 but is named at level 2",
    ]


def test_mapping_link_arity_error_is_not_followed_by_a_role_error(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(component for component in ontology["concepts"] if component["name"] == "Order")
    _set_relationship(order, "sold_to_for", "Customer", "Decimal")
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    # Customer plays the middle role, which a level-2 child does not fill: only the level is wrong.
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
                    "relationship": "sold_to_for",
                }
            ],
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0: relationship "
        "'sold_to_for' has arity 3 but is named at level 2",
    ]


def test_mapping_link_object_plays_the_relationships_last_role(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": "Integer", "expression": "orders.order_id"},
                    "relationship": "total",
                }
            ],
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 -> object_mapping: "
        "concept 'Integer' does not play role 'Decimal'",
    ]


@pytest.mark.parametrize(
    ("named", "expected"),
    [
        ("Customer", []),
        (
            "Integer",
            [
                "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 -> object_mapping: "
                "concept 'Integer' does not play role 'Any'",
            ],
        ),
    ],
    ids=["entity", "value-type"],
)
def test_mapping_link_any_role_takes_every_entity_type(offline, mapping_schema, tmp_path, named, expected):
    """Every entity type implicitly extends Any (ontology.md, Extends); a value type does not."""
    ontology = _sales_ontology()
    order = next(component for component in ontology["concepts"] if component["name"] == "Order")
    _set_relationship(order, "related_to", "Any")
    _set_relationship(order, "customer_for", "Customer", "Decimal")
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": named, "expression": "orders.customer_id"},
                    "relationship": "related_to",
                    # (Order, Customer, Decimal) extends (Order, Any).
                    "children": [
                        {
                            "object_mapping": {"concept": "Decimal", "expression": "orders.order_id"},
                            "relationship": "customer_for",
                        }
                    ],
                }
            ],
        }
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == expected


def test_mapping_link_child_extends_the_parent_tuple(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(component for component in ontology["concepts"] if component["name"] == "Order")
    order["relationships"].extend(
        [
            {
                "name": "sold_to_for",
                "roles": [{"concept": "Customer"}, {"concept": "Decimal"}],
                "verbalizes": ["{Order} sold to {Customer} for {Decimal}"],
            },
            {
                "name": "returned_in_for",
                "roles": [{"concept": "Integer"}, {"concept": "Decimal"}],
                "verbalizes": ["{Order} returned in {Integer} for {Decimal}"],
            },
        ]
    )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
                    "relationship": "customer",
                    "children": [
                        {
                            "object_mapping": {"concept": "Decimal", "expression": "orders.order_id"},
                            "relationship": "returned_in_for",
                        },
                        {
                            "object_mapping": {"concept": "Decimal", "expression": "orders.order_id"},
                            "relationship": "sold_to_for",
                        },
                    ],
                }
            ],
        }
    ]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 -> children -> 0: "
        "relationship 'returned_in_for' does not extend the parent tuple (Order, Customer)",
    ]


def test_unnamed_link_constrains_each_child_role(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(c for c in ontology["concepts"] if c["name"] == "Order")
    for name, player in [("sold_to_for", "Party"), ("returned_in_for", "Integer")]:
        order["relationships"].append(
            {
                "name": name,
                "roles": [{"concept": player}, {"concept": "Decimal"}],
                "verbalizes": [f"{{Order}} sold to {{{player}}} for {{Decimal}}"],
            }
        )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    intermediate = {
        "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
        "children": [
            {"relationship": name, "object_mapping": {"expression": "orders.order_id"}}
            for name in ("sold_to_for", "returned_in_for")
        ],
    }
    mapping["concept_mappings"][0]["link_mappings"] = [
        {"object_mapping": {"expression": "orders.order_id"}, "children": [intermediate]}
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 -> children -> 1: "
        "concept 'Customer' from the unnamed link does not play role 'Integer' "
        "at position 2 of relationship 'returned_in_for'"
    ]
    del intermediate["object_mapping"]["concept"]
    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_named_link_subtype_constrains_each_child_role(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    ontology["concepts"].append({"name": "Supplier", "type": "EntityType", "extends": ["Party"]})
    concepts = {c["name"]: c for c in ontology["concepts"]}
    concepts["Party"]["identify_by"] = ["nr"]
    concepts["Order"]["relationships"].append(
        {"name": "buyer", "roles": [{"concept": "Party"}], "verbalizes": ["{Order} is bought by {Party}"]}
    )
    for name, player in [("billed_to_for", "Party"), ("supplied_by_for", "Supplier")]:
        concepts["Order"]["relationships"].append(
            {
                "name": name,
                "roles": [{"concept": player}, {"concept": "Decimal"}],
                "verbalizes": [f"{{Order}} involves {{{player}}} for {{Decimal}}"],
            }
        )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    buyer = {
        "relationship": "buyer",
        "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
        "children": [
            {"relationship": name, "object_mapping": {"expression": "orders.order_id"}}
            for name in ("billed_to_for", "supplied_by_for")
        ],
    }
    mapping["concept_mappings"][0]["link_mappings"] = [{"object_mapping": {"expression": "orders.order_id"}, "children": [buyer]}]

    # The parent tuple (Order, Party) admits Supplier, but the buyer link maps Customer objects.
    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 -> children -> 1: "
        "concept 'Customer' from the 'buyer' link does not play role 'Supplier' "
        "at position 2 of relationship 'supplied_by_for'"
    ]
    del buyer["object_mapping"]["concept"]
    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_link_position_that_breaks_the_parent_tuple_is_reported_once(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(c for c in ontology["concepts"] if c["name"] == "Order")
    for name, players in [
        ("buyer", ["Party"]),
        ("returned_in_for", ["Integer", "Decimal"]),
        ("billed_in", ["Party", "String"]),
        ("returned_in_at_for", ["Integer", "String", "Decimal"]),
    ]:
        order["relationships"].append(
            {
                "name": name,
                "roles": [{"concept": player} for player in players],
                "verbalizes": ["{Order} involves " + " and ".join(f"{{{player}}}" for player in players)],
            }
        )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    customer = {"concept": "Customer", "expression": "orders.customer_id"}
    leaf = {"expression": "orders.order_id"}

    def root(child: dict) -> dict:
        return {"object_mapping": {"expression": "orders.order_id"}, "children": [child]}

    mapping["concept_mappings"][0]["link_mappings"] = [
        # Customer narrows the buyer role, and Integer breaks the parent tuple at the same position.
        root(
            {
                "relationship": "buyer",
                "object_mapping": customer,
                "children": [{"relationship": "returned_in_for", "object_mapping": leaf}],
            }
        ),
        # The same position, constrained by an unnamed link two levels up.
        root(
            {
                "object_mapping": customer,
                "children": [
                    {
                        "relationship": "billed_in",
                        "object_mapping": leaf,
                        "children": [{"relationship": "returned_in_at_for", "object_mapping": leaf}],
                    }
                ],
            }
        ),
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == [
        "[Reference] concept_mappings -> 0 -> link_mappings -> 0 -> children -> 0 -> children -> 0: "
        "relationship 'returned_in_for' does not extend the parent tuple (Order, Party)",
        "[Reference] concept_mappings -> 0 -> link_mappings -> 1 -> children -> 0 -> children -> 0 -> children -> 0: "
        "relationship 'returned_in_at_for' does not extend the parent tuple (Order, Party, String)",
    ]


def test_mapping_link_object_accepts_a_subtype_of_the_role(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(component for component in ontology["concepts"] if component["name"] == "Order")
    order["relationships"].append(
        {
            "name": "buyer",
            "roles": [{"concept": "Party"}],
            "verbalizes": ["{Order} is bought by {Party}"],
        }
    )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
                    "relationship": "buyer",
                }
            ],
        }
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_mapping_link_object_accepts_a_supertype_at_the_root(offline, mapping_schema, tmp_path):
    """Contractor-style: the subtype has no identify_by, so the root names the supertype."""
    ontology = _sales_ontology()
    concepts = {component["name"]: component for component in ontology["concepts"]}
    concepts["Party"]["identify_by"] = ["nr"]
    del concepts["Customer"]["identify_by"]
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"].append(
        {
            "concept": "Customer",
            "link_mappings": [
                {
                    "object_mapping": {
                        "concept": "Party",
                        "referent_mappings": [{"relationship": "nr", "expression": "orders.customer_id"}],
                    }
                }
            ],
        }
    )

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_mapping_link_child_extends_the_parent_tuple_through_a_subtype(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(component for component in ontology["concepts"] if component["name"] == "Order")
    order["relationships"].append(
        {
            "name": "party_for",
            "roles": [{"concept": "Party"}, {"concept": "Decimal"}],
            "verbalizes": ["{Order} billed to {Party} for {Decimal}"],
        }
    )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
                    "relationship": "customer",
                    "children": [
                        {
                            "object_mapping": {"concept": "Decimal", "expression": "orders.order_id"},
                            "relationship": "party_for",
                        }
                    ],
                }
            ],
        }
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_mapping_link_child_extends_the_parent_tuple_through_a_supertype(offline, mapping_schema, tmp_path):
    ontology = _sales_ontology()
    order = next(component for component in ontology["concepts"] if component["name"] == "Order")
    order["relationships"].extend(
        [
            {
                "name": "buyer",
                "roles": [{"concept": "Party"}],
                "verbalizes": ["{Order} is bought by {Party}"],
            },
            {
                "name": "bought_by_for",
                "roles": [{"concept": "Customer"}, {"concept": "Decimal"}],
                "verbalizes": ["{Order} bought by {Customer} for {Decimal}"],
            },
        ]
    )
    mapping = _write_mapping_set(tmp_path, ontology=ontology)
    mapping["concept_mappings"][0]["link_mappings"] = [
        {
            "object_mapping": {"expression": "orders.order_id"},
            "relationship": "active",
            "children": [
                {
                    "object_mapping": {"concept": "Customer", "expression": "orders.customer_id"},
                    "relationship": "buyer",
                    "children": [
                        {
                            "object_mapping": {"concept": "Decimal", "expression": "orders.order_id"},
                            "relationship": "bought_by_for",
                        }
                    ],
                }
            ],
        }
    ]

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (
            lambda ref: ref.pop("iri"),
            "ontology_ref 'sales' has no iri, so only a catalog can resolve it",
        ),
        (
            lambda ref: ref.update(iri="https://example.org/sales.ontology.yaml"),
            "ontology_ref iri 'https://example.org/sales.ontology.yaml' is not a path reference",
        ),
    ],
)
def test_mapping_reference_this_validator_does_not_follow_is_a_warning(offline, mapping_schema, tmp_path, mutate, expected):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["concept"] = "Ordr"
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": "orders.order_nr"}]
    mutate(mapping["ontology_ref"])

    diagnostics = _cross_check(tmp_path, mapping_schema, mapping)

    # The ontology half is skipped with a warning, the model half still runs.
    assert [type(d) for d in diagnostics] == [_VALIDATE.ValidationWarning, str]
    assert diagnostics[0].startswith(f"[Reference] Warning: {expected}")
    assert diagnostics[0].endswith("cross-document checks for ontology_ref skipped")
    assert "declares no field 'order_nr'" in diagnostics[1]


def test_mapping_without_a_location_skips_cross_checks_with_a_warning(offline, mapping_schema):
    diagnostics = _VALIDATE.validate_document(_mapping_document(), mapping_schema)

    assert [type(d) for d in diagnostics] == [_VALIDATE.ValidationWarning] * 2
    assert all(d.startswith("[Reference] Warning: ") for d in diagnostics)
    assert all("has no location to resolve it against" in d for d in diagnostics)


def test_mapping_iri_is_read_as_a_uri_reference(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    (tmp_path / "sales ontology.yaml").write_text(yaml.safe_dump(_sales_ontology()))
    mapping["ontology_ref"]["iri"] = "./sales%20ontology.yaml#concepts"
    mapping["semantic_model_ref"]["iri"] = "sales.semantic_model.yaml?v=1"

    assert _cross_check(tmp_path, mapping_schema, mapping) == []


def test_mapping_absolute_path_iri_is_followed_without_a_location(offline, mapping_schema, tmp_path):
    if urlsplit(str(tmp_path)).scheme:
        pytest.skip("an absolute path that starts with a drive letter reads as a URI scheme")
    mapping = _write_mapping_set(tmp_path)
    mapping["ontology_ref"]["iri"] = str(tmp_path / "sales.ontology.yaml")
    mapping["semantic_model_ref"]["iri"] = str(tmp_path / "sales.semantic_model.yaml")
    mapping["concept_mappings"][0]["concept"] = "Ordr"

    errors = _VALIDATE.validate_document(mapping, mapping_schema)

    assert errors == ["[Reference] concept_mappings -> 0: concept 'Ordr' is not declared in the ontology"]


def test_mapping_reference_to_the_wrong_kind_of_document_is_reported_once(offline, mapping_schema, tmp_path):
    mapping = _write_mapping_set(tmp_path)
    mapping["ontology_ref"] = {"name": "sales_model", "iri": "./sales.semantic_model.yaml"}
    mapping["concept_mappings"].append({"concept": "Customer", "object_mappings": [{"expression": "orders.customer_id"}]})

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    # One line for the document, not one per concept the mapping names.
    assert errors == [
        "[Reference] ontology_ref iri './sales.semantic_model.yaml' does not validate against "
        "ontology/ontology.json (2 error(s), the first at (root): 'concepts' is a required "
        "property), so its concepts are not checked"
    ]


@pytest.mark.parametrize(
    "mutate, label, expected",
    [
        (
            lambda o, m: o["concepts"][2].update(name=["Order"]),
            "ontology_ref",
            "concepts -> 2 -> name: ['Order'] is not of type 'string'",
        ),
        (
            lambda o, m: o["concepts"][2]["relationships"][1].update(roles={"concept": "Customer"}),
            "ontology_ref",
            "concepts -> 2 -> relationships -> 1 -> roles: {'concept': 'Customer'} is not of type 'array'",
        ),
        (
            lambda o, m: m["datasets"][0].update(name=["orders"]),
            "semantic_model_ref",
            "datasets -> 0 -> name: ['orders'] is not of type 'string'",
        ),
        (
            lambda o, m: m["datasets"][0]["fields"][0].update(name={"a": 1}),
            "semantic_model_ref",
            "datasets -> 0 -> fields -> 0 -> name: {'a': 1} is not of type 'string'",
        ),
    ],
)
def test_mapping_referenced_document_that_fails_its_schema_is_one_error(
    offline, mapping_schema, tmp_path, mutate, label, expected
):
    ontology, model = _sales_ontology(), _sales_model()
    mutate(ontology, model)
    mapping = _write_mapping_set(tmp_path, ontology=ontology, model=model)
    # Both halves have something to report. Only the intact half does.
    mapping["concept_mappings"][0]["concept"] = "Custmer"
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": "orders.order_nr"}]

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert len(errors) == 2
    iri = "./sales.ontology.yaml" if label == "ontology_ref" else "./sales.semantic_model.yaml"
    half = "concepts" if label == "ontology_ref" else "fields"
    assert errors[0].startswith(f"[Reference] {label} iri '{iri}' does not validate against ")
    assert errors[0].endswith(f"(1 error(s), the first at {expected}), so its {half} are not checked")
    other = "declares no field 'order_nr'" if label == "ontology_ref" else "concept 'Custmer'"
    assert other in errors[1]


@pytest.mark.parametrize(
    "content, expected",
    [
        # The words for a missing file vary by platform, so the test reads them.
        (None, None),
        ("a: [", "is not valid YAML"),
        ("- just\n- a list\n", "does not hold a document"),
        # SafeLoader raises ValueError, AttributeError or KeyError, not YAMLError,
        # for a scalar it resolves to a tag but cannot build; the loader reports them.
        ("description: 2024-02-30\n", "is not valid YAML: cannot build '2024-02-30' as timestamp"),
        ("description: !!int abc\n", "is not valid YAML: cannot build 'abc' as int"),
        ("description: !!timestamp abc\n", "is not valid YAML: cannot build 'abc' as timestamp"),
        ("description: !!bool abc\n", "is not valid YAML: cannot build 'abc' as bool"),
        ("description: !!int ''\n", "is not valid YAML: cannot build '' as int"),
        (b"name: caf\xe9\n", "is not valid UTF-8 text"),
        ("[" * 5000, "is too deeply nested to parse"),
    ],
)
def test_mapping_reference_that_does_not_read_as_a_document_is_an_error(offline, mapping_schema, tmp_path, content, expected):
    mapping = _write_mapping_set(tmp_path)
    target = tmp_path / "sales.semantic_model.yaml"
    if content is None:
        target.unlink()
        with pytest.raises(FileNotFoundError) as missing:
            target.stat()
        expected = f"does not resolve: {missing.value.strerror}"
    elif isinstance(content, bytes):
        target.write_bytes(content)
    else:
        target.write_text(content)

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert len(errors) == 1
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)
    assert errors[0].startswith("[Reference] semantic_model_ref iri './sales.semantic_model.yaml' ")
    assert expected in errors[0]


def test_schema_at_is_none_for_a_file_that_is_not_there_or_not_json(tmp_path):
    (tmp_path / "broken.json").write_text("{")

    assert _VALIDATE._schema_at(tmp_path / "missing.json") is None
    assert _VALIDATE._schema_at(tmp_path / "broken.json") is None
    assert _VALIDATE._schema_at(_REPO / "ontology/ontology.json")["$id"].endswith("ontology.json")


def test_mapping_referenced_document_is_not_checked_without_its_schema(offline, mapping_schema, tmp_path, monkeypatch):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["concept"] = "Custmer"
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": "orders.order_nr"}]
    monkeypatch.setattr(_VALIDATE, "_schema_at", lambda path: None)

    diagnostics = _cross_check(tmp_path, mapping_schema, mapping)

    assert [type(d) for d in diagnostics] == [_VALIDATE.ValidationWarning] * 2
    assert diagnostics[0] == (
        "[Reference] Warning: ontology/ontology.json is not next to this script, so the concepts of ontology_ref are not checked"
    )
    assert diagnostics[1].startswith("[Reference] Warning: core-spec/ossie-schema.json is not")


@pytest.mark.parametrize(
    "iri, expected",
    [
        ("http://[oops/sales.ontology.yaml", "is not a valid URI reference: Invalid IPv6 URL"),
        ("//[::1/sales.ontology.yaml", "is not a valid URI reference: Invalid IPv6 URL"),
        ("./sales%00.ontology.yaml", "does not resolve: embedded null byte"),
        pytest.param(
            "./sales\ud800.ontology.yaml",
            "is not a valid file name",
            # Windows encodes a lone surrogate in a file name, so the name is valid there.
            marks=pytest.mark.skipif(
                sys.getfilesystemencodeerrors() == "surrogatepass",
                reason="the file system encoding takes a lone surrogate",
            ),
        ),
        # Not a regular file: the mapping document's own directory, and a device.
        (".", "does not name a regular file"),
        pytest.param(
            "/dev/null",
            "does not name a regular file",
            marks=pytest.mark.skipif(not Path("/dev/null").exists(), reason="no /dev/null"),
        ),
    ],
)
def test_mapping_iri_that_cannot_be_followed_is_an_error(offline, mapping_schema, tmp_path, iri, expected):
    mapping = _write_mapping_set(tmp_path)
    mapping["ontology_ref"]["iri"] = iri

    errors = _cross_check(tmp_path, mapping_schema, mapping)

    assert errors == [f"[Reference] ontology_ref iri '{iri}' {expected}"]


def test_validate_file_resolves_mapping_references_from_the_file_location(offline, mapping_schema, tmp_path, capsys):
    mapping = _write_mapping_set(tmp_path)
    mapping["concept_mappings"][0]["object_mappings"] = [{"expression": "orders.order_nr"}]
    mapping_path = tmp_path / "sales.mapping.yaml"
    mapping_path.write_text(yaml.safe_dump(mapping))

    assert _VALIDATE.validate_file(mapping_path, mapping_schema) is False
    assert "declares no field 'order_nr'" in capsys.readouterr().out


_ONTOLOGY_MD = _REPO / "ontology/ontology.md"


def _yaml_examples() -> list[tuple[int, str]]:
    """Every fenced yaml block in ontology.md, as (first body line, text).

    Read as UTF-8 rather than in the platform encoding: the prose around these
    blocks uses curly quotes, which cp1252 cannot decode. This runs at import,
    so the whole module would fail to collect.
    """
    lines = _ONTOLOGY_MD.read_text(encoding="utf-8").splitlines()
    examples = []
    index = 0
    while index < len(lines):
        if re.fullmatch(r"\s*```ya?ml\s*", lines[index]):
            start = index + 1
            end = start
            while end < len(lines) and not re.fullmatch(r"\s*```\s*", lines[end]):
                end += 1
            examples.append((start + 1, "\n".join(lines[start:end])))
            index = end
        index += 1
    return examples


_EXAMPLES = _yaml_examples()


@pytest.mark.parametrize("line, body", _EXAMPLES, ids=[f"L{n}" for n, _ in _EXAMPLES])
def test_every_yaml_example_in_ontology_md_parses(line, body) -> None:
    """A reader copies these out, so each has to be the YAML it claims to be.

    An elision written as a bare `...` is the document-end marker, which YAML
    rejects where a key or an item belongs; ontology.md elides with a comment.
    Loaded the way validate.py loads a document, so a repeated key fails here
    as it would there.
    """
    example = _VALIDATE.load_yaml_named(body, f"ontology.md:{line}")

    assert isinstance(example, dict), f"ontology.md:{line} is not a mapping"


@pytest.mark.parametrize("line, body", _EXAMPLES, ids=[f"L{n}" for n, _ in _EXAMPLES])
def test_every_yaml_example_in_ontology_md_validates(offline, line, body) -> None:
    """The examples must satisfy the schema they illustrate.

    Each is a fragment rather than a document, so it is validated against that
    schema with `required` dropped, which leaves every other root constraint in
    force: a property the root does not declare, or a dedented list beside the
    one the example is about, fails. Only the root's own `required` is dropped,
    so a relationship still needs its `verbalizes`.

    `offline` holds validate.py to resolving the core schema from this checkout,
    as the rest of this module does.
    """
    example = _VALIDATE.load_yaml_named(body, f"ontology.md:{line}")
    assert isinstance(example, dict), f"ontology.md:{line} is not a mapping"

    # A concept_mappings fragment illustrates a mapping document; everything
    # else illustrates an ontology. Neither is read as the deprecated
    # ontology_mappings form.
    path = "ontology/mapping.json" if "concept_mappings" in example else "ontology/ontology.json"
    errors = _VALIDATE.validate_schema(example, {**_schema(path), "required": []})

    assert not errors, f"ontology.md:{line}: " + "; ".join(errors)


_LOOKUP_CASES = yaml.safe_load((Path(__file__).parent / "fixtures/mapping_lookup.yaml").read_text())["cases"]


@pytest.mark.parametrize("case", _LOOKUP_CASES, ids=lambda case: case["expression"])
@pytest.mark.parametrize("reverse", [False, True], ids=["original", "reversed"])
@pytest.mark.parametrize("referent", [False, True], ids=["direct", "referent"])
def test_mapping_lookup_with_case_collisions(case, reverse, referent):
    datasets = list(reversed(case["datasets"])) if reverse else case["datasets"]
    model = {"version": "0.3.0.dev0", "name": "sm", "datasets": datasets}
    obj = {"expression": case["expression"]}
    if referent:
        obj = {"referent_mappings": [{"relationship": "nr", **obj}]}
    mappings = [{"concept": "Store", "object_mappings": [obj]}]

    errors = _VALIDATE.validate_semantic_model(model)
    assert errors == []
    errors = _VALIDATE.validate_concept_mappings(mappings, None, model)
    if case["target"] is None:
        assert len(errors) == 1
        assert "ambiguous" in errors[0].lower()
    else:
        assert errors == []


def test_mapping_bare_field_checks_only_standalone_references():
    model = _sales_model()
    model["datasets"].append(dict(model["datasets"][0], name="archive"))
    expressions = [
        "order_id",
        '"ORDER_ID"',
        '"order_id"',
        "orders.order_id",
        "archive.order_id",
        "order_id + 1",
        "unknown",
        "(SELECT order_id FROM orders)",
        "'order_id'",
    ]
    objects = [{"expression": expression} for expression in expressions]
    mappings = [{"concept": "Order", "object_mappings": objects}]
    assert _VALIDATE.validate_concept_mappings(mappings, None, model) == [
        "[Reference] concept_mappings -> 0 -> object_mappings -> 0: field 'order_id' is ambiguous across datasets",
        """[Reference] concept_mappings -> 0 -> object_mappings -> 1: field '"ORDER_ID"' is ambiguous across datasets""",
    ]


@pytest.mark.parametrize("expression", ["(orders.order_id)", "StoreNr(orders.order_id)", 'StoreNr("ORDERS"."ORDER_ID")'])
def test_mapping_qualifier_in_a_formula_must_identify_one_dataset(expression):
    model = _sales_model()
    model["datasets"].append({"name": "Orders", "source": "sales.archive.orders"})
    mappings = [{"concept": "Store", "object_mappings": [{"expression": expression}]}]
    errors = _VALIDATE.validate_concept_mappings(mappings, None, model)
    assert len(errors) == 1
    assert "is ambiguous" in errors[0]

    model["datasets"][1]["name"] = "archive"
    assert _VALIDATE.validate_concept_mappings(mappings, None, model) == []
