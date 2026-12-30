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

"""Tests for `Concept.identifier`."""

from __future__ import annotations

import dataclasses

import pytest

from ossie.ontology.model import Concept, ConceptType, Identifier, Relationship

STRING = Concept(name="String", type=ConceptType.VALUE_TYPE, builtin=True)


def identified_by(concept: Concept, *names: str) -> tuple[Relationship, ...]:
    relationships = tuple(Relationship(name=name, container=concept, relates=[(STRING, None)]) for name in names)
    concept.set_identify_by({rel.full_name: rel for rel in relationships})
    return relationships


def test_a_compound_identifier_keeps_its_relationships_together_in_order():
    site = Concept(name="Site", type=ConceptType.ENTITY_TYPE)
    country, site_code = identified_by(site, "country", "site_code")

    assert site.identifier == Identifier(site, (country, site_code))
    assert site.identifier.compound


def test_a_simple_identifier_is_not_compound():
    company = Concept(name="Company", type=ConceptType.ENTITY_TYPE)
    (tax_id,) = identified_by(company, "tax_id")

    assert company.identifier == Identifier(company, (tax_id,))
    assert not company.identifier.compound


def test_a_concept_that_declares_nothing_has_no_identifier_even_if_a_supertype_does():
    site = Concept(name="Site", type=ConceptType.ENTITY_TYPE)
    identified_by(site, "country", "site_code")
    depot = Concept(name="Depot", type=ConceptType.ENTITY_TYPE, extends=[site])

    assert depot.identifier is None


def test_an_identifier_cannot_be_changed_after_the_fact():
    company = Concept(name="Company", type=ConceptType.ENTITY_TYPE)
    identified_by(company, "tax_id")

    with pytest.raises(dataclasses.FrozenInstanceError):
        company.identifier.relationships = ()  # type: ignore[misc]
