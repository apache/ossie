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

import itertools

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


def _hierarchy(parents: dict[str, list[str]], declaring: list[str]):
    """Concepts listed after their supertypes, each in *declaring* with its own `nr`."""
    ontology = OntologyComponent()
    concepts: dict[str, Concept] = {}
    for name, supertypes in parents.items():
        concepts[name] = Concept(name=name, type=ConceptType.ENTITY_TYPE, extends=[concepts[s] for s in supertypes])
        ontology.add_concept(concepts[name])
    string = ontology.ensure_builtin_concept("String")
    assert string is not None
    for name in declaring:
        ontology.add_relationship(Relationship(name="nr", container=concepts[name], relates=[(string, None)]))
    return ontology, concepts


def _orderings(parents: dict[str, list[str]]):
    """Every way of ordering every extends list."""
    for orders in itertools.product(*(itertools.permutations(supertypes) for supertypes in parents.values())):
        yield dict(zip(parents, (list(order) for order in orders), strict=True))


def _full_name(relationship: Relationship | None) -> str | None:
    return relationship.full_name if relationship is not None else None


@pytest.mark.parametrize(
    "parents, declaring, expected",
    [
        ({"Store": [], "Partner": [], "Outlet": ["Store", "Partner"]}, ["Store", "Partner", "Outlet"], "Outlet.nr"),
        ({"Store": [], "Outlet": ["Store"]}, ["Store"], "Store.nr"),
        ({"Store": [], "Mid": ["Store"], "Outlet": ["Mid"]}, ["Store", "Mid"], "Mid.nr"),
        ({"Store": [], "Partner": [], "Outlet": ["Store", "Partner"]}, ["Store", "Partner"], None),
        ({"Store": [], "Partner": [], "Branch": ["Store", "Partner"], "Outlet": ["Branch"]}, ["Store", "Partner"], None),
        ({"Base": [], "Left": ["Base"], "Right": ["Base"], "Outlet": ["Left", "Right"]}, ["Base"], "Base.nr"),
        ({"Base": [], "Left": ["Base"], "Right": ["Base"], "Outlet": ["Left", "Right"]}, ["Base", "Right"], None),
        ({"Store": [], "Empty": [], "Outlet": ["Store", "Empty"]}, ["Store"], "Store.nr"),
        ({"Store": [], "Outlet": ["Store"]}, [], None),
    ],
    ids=[
        "local-hides-parents",
        "inherited",
        "override-hides-ancestor",
        "distinct-parents",
        "distinct-grandparents",
        "diamond",
        "diamond-one-side-overrides",
        "missing-on-one-branch",
        "undeclared",
    ],
)
def test_lookup_unique_relationship(parents, declaring, expected):
    """A local name is unique when first-match lookup agrees under every parent ordering."""
    unique, first_match = set(), set()
    for ordering in _orderings(parents):
        ontology, concepts = _hierarchy(ordering, declaring)
        unique.add(_full_name(ontology.lookup_unique_relationship(concepts["Outlet"], "nr")))
        first_match.add(_full_name(ontology.lookup_concept_relationship(concepts["Outlet"], "nr")))

    assert unique == {expected}
    if expected is not None or not declaring:
        assert first_match == {expected}
    else:
        assert len(first_match) > 1


def test_lookup_unique_relationship_reads_names_literally():
    """Qualified references are left to lookup_concept_relationship."""
    ontology, concepts = _hierarchy({"Store": [], "Outlet": ["Store"]}, ["Store"])

    assert ontology.lookup_unique_relationship(concepts["Outlet"], "Store.nr") is None
    assert _full_name(ontology.lookup_concept_relationship(concepts["Outlet"], "Store.nr")) == "Store.nr"
