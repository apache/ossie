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

"""Tests for qualified and unqualified relationship lookup."""

from __future__ import annotations

import pytest

from ossie.ontology.model import (
    Concept,
    ConceptType,
    OntologyComponent,
    Relationship,
)


@pytest.fixture
def relationship_model():
    ontology = OntologyComponent()

    partner = Concept(
        name="BusinessPartner",
        type=ConceptType.ENTITY_TYPE,
    )
    customer = Concept(
        name="Customer",
        type=ConceptType.ENTITY_TYPE,
        extends=[partner],
    )
    preferred = Concept(
        name="PreferredCustomer",
        type=ConceptType.ENTITY_TYPE,
        extends=[customer],
    )
    order = Concept(
        name="CustOrder",
        type=ConceptType.ENTITY_TYPE,
    )

    concepts = {concept.name: concept for concept in [partner, customer, preferred, order]}

    for concept in concepts.values():
        ontology.add_concept(concept)

    string = ontology.ensure_builtin_concept("String")
    assert string is not None

    relationships = {}

    for container in [partner, order]:
        rel = Relationship(
            name="nr",
            container=container,
            relates=[(string, None)],
        )
        ontology.add_relationship(rel)
        relationships[rel.full_name] = rel

    return ontology, concepts, relationships


@pytest.mark.parametrize(
    "container, name, expected",
    [
        ("CustOrder", "nr", "CustOrder.nr"),
        ("CustOrder", "CustOrder.nr", "CustOrder.nr"),
        ("Customer", "nr", "BusinessPartner.nr"),
        ("Customer", "BusinessPartner.nr", "BusinessPartner.nr"),
        ("PreferredCustomer", "nr", "BusinessPartner.nr"),
        (
            "PreferredCustomer",
            "BusinessPartner.nr",
            "BusinessPartner.nr",
        ),
        ("Customer", "CustOrder.nr", None),
        ("Customer", "unknown", None),
        ("Customer", "BusinessPartner.unknown", None),
    ],
    ids=[
        "direct-unqualified",
        "direct-qualified",
        "inherited-unqualified",
        "inherited-qualified",
        "transitive-unqualified",
        "transitive-qualified",
        "unrelated-qualified",
        "unknown-unqualified",
        "unknown-qualified",
    ],
)
def test_lookup_concept_relationship(relationship_model, container, name, expected):
    ontology, concepts, relationships = relationship_model

    actual = ontology.lookup_concept_relationship(concepts[container], name)

    expected_rel = relationships[expected] if expected is not None else None
    assert actual is expected_rel


def test_local_relationship_takes_precedence(relationship_model):
    ontology, concepts, relationships = relationship_model
    customer = concepts["Customer"]
    string = ontology.ensure_builtin_concept("String")
    assert string is not None

    local_nr = Relationship(
        name="nr",
        container=customer,
        relates=[(string, None)],
    )
    ontology.add_relationship(local_nr)

    assert ontology.lookup_concept_relationship(customer, "nr") is local_nr

    assert ontology.lookup_concept_relationship(customer, "BusinessPartner.nr") is relationships["BusinessPartner.nr"]


def test_parent_cannot_resolve_child_relationship(relationship_model):
    ontology, concepts, _ = relationship_model
    string = ontology.ensure_builtin_concept("String")
    assert string is not None

    child_nr = Relationship(
        name="nr",
        container=concepts["Customer"],
        relates=[(string, None)],
    )
    ontology.add_relationship(child_nr)

    assert ontology.lookup_concept_relationship(concepts["BusinessPartner"], "Customer.nr") is None


def test_inherited_literal_dotted_name_takes_precedence(
    relationship_model,
):
    ontology, concepts, _ = relationship_model
    customer = concepts["Customer"]
    partner = concepts["BusinessPartner"]

    string = ontology.ensure_builtin_concept("String")
    assert string is not None

    local_nr = Relationship(
        name="nr",
        container=customer,
        relates=[(string, None)],
    )
    ontology.add_relationship(local_nr)

    dotted_nr = Relationship(
        name="Customer.nr",
        container=partner,
        relates=[(string, None)],
    )
    ontology.add_relationship(dotted_nr)

    assert ontology.lookup_concept_relationship(customer, "Customer.nr") is dotted_nr


@pytest.mark.parametrize(
    "name, expected",
    [
        ("nr", "BusinessPartner.nr"),
        ("BusinessPartner.nr", "BusinessPartner.nr"),
        ("Vendor.nr", "Vendor.nr"),
        ("CustOrder.nr", None),
    ],
    ids=[
        "first-parent-precedence",
        "qualified-first-parent",
        "qualified-second-parent",
        "unrelated-concept",
    ],
)
def test_multiple_inheritance_relationship_lookup(relationship_model, name, expected):
    ontology, concepts, relationships = relationship_model

    vendor = Concept(
        name="Vendor",
        type=ConceptType.ENTITY_TYPE,
    )
    ontology.add_concept(vendor)

    agent = Concept(
        name="Agent",
        type=ConceptType.ENTITY_TYPE,
        extends=[concepts["BusinessPartner"], vendor],
    )
    ontology.add_concept(agent)

    string = ontology.ensure_builtin_concept("String")
    assert string is not None

    vendor_nr = Relationship(
        name="nr",
        container=vendor,
        relates=[(string, None)],
    )
    ontology.add_relationship(vendor_nr)
    relationships[vendor_nr.full_name] = vendor_nr

    actual = ontology.lookup_concept_relationship(agent, name)
    expected_rel = relationships[expected] if expected is not None else None

    assert actual is expected_rel


def test_qualified_inherited_mapping_starts_at_the_named_ancestor(relationship_model):
    ontology, concepts, relationships = relationship_model
    preferred = concepts["PreferredCustomer"]
    customer = concepts["Customer"]
    string = ontology.lookup_concept("String")
    assert string is not None
    local = Relationship(name="nr", container=preferred, relates=[(string, None)])
    ontology.add_relationship(local)

    assert ontology.lookup_mapping_relationship(preferred, "nr") is local
    assert ontology.lookup_mapping_relationship(preferred, "Customer.nr") is relationships["BusinessPartner.nr"]
    assert ontology.lookup_mapping_relationship(concepts["CustOrder"], "Customer.nr") is None
    assert ontology.lookup_mapping_relationship(customer, "Customer.missing") is None
    assert ontology.lookup_concept_relationship(customer, "Customer.nr") is None


def test_qualified_inherited_mapping_splits_at_the_first_dot(relationship_model):
    """The validator reads `Customer.nr.v2` as `nr.v2` on `Customer`."""
    ontology, concepts, _ = relationship_model
    preferred = concepts["PreferredCustomer"]
    string = ontology.lookup_concept("String")
    assert string is not None
    inherited = Relationship(name="nr.v2", container=concepts["BusinessPartner"], relates=[(string, None)])
    ontology.add_relationship(inherited)
    local = Relationship(name="nr.v2", container=preferred, relates=[(string, None)])
    ontology.add_relationship(local)

    assert ontology.lookup_mapping_relationship(preferred, "Customer.nr.v2") is inherited
    assert ontology.lookup_mapping_relationship(preferred, "PreferredCustomer.nr.v2") is local
    assert ontology.lookup_mapping_relationship(concepts["CustOrder"], "Customer.nr.v2") is None
    assert ontology.lookup_mapping_relationship(preferred, "Customer.nr.missing") is None
    assert ontology.lookup_mapping_relationship(preferred, "Customer.") is None
    assert ontology.lookup_mapping_relationship(preferred, ".nr.v2") is None
