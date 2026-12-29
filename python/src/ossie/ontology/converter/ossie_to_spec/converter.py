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

"""Reverse converter: OssieOntology (runtime) -> `ossie.models.OssieOntologyModel` (Pydantic DTO).

Pairs with spec_to_ossie.SpecToOssieConverter so a full round-trip
yaml -> spec -> model -> spec -> yaml is structurally stable.
"""

from __future__ import annotations

from typing import Any

from ossie.models import (
    OssieConceptComponent,
    OssieConceptMapping,
    OssieConceptType,
    OssieDataset,
    OssieDataType,
    OssieDialectExpression,
    OssieDimension,
    OssieExpression,
    OssieField,
    OssieLinkMapping,
    OssieMetric,
    OssieMultiplicity,
    OssieNonportableExtension,
    OssieObjectMapping,
    OssieOntologyMapping,
    OssieOntologyModel,
    OssieOntologyRelationship,
    OssieReferentMapping,
    OssieRelationship,
    OssieRole,
    OssieSemanticModel,
)
from ossie.ontology.converter._field_reference import quote_identifier, render_identifier, resolve_field
from ossie.ontology.model import (
    Concept,
    ConceptMapping,
    ConceptType,
    CustomExtension,
    Dataset,
    DatasetField,
    DialectExpressionSet,
    Dimension,
    Formula,
    JoinPath,
    LinkMapping,
    Metric,
    ObjectMapping,
    OntologyComponent,
    OntologyMapping,
    OssieOntology,
    ReferentMapping,
    Relationship,
    SemanticModel,
)

# The shared models leave an absent optional list as None, and serialization
# omits only None, so an empty runtime list is written `... or None` to keep it
# out of the YAML (and, where the schema says `minItems: 1`, valid).


class OssieToSpecConverter:
    """Top-level reverse converter."""

    @staticmethod
    def convert(model: OssieOntology) -> OssieOntologyModel:
        ont = model.ontology
        ontology_mappings = [_convert_ontology_mapping(ontology_mapping, ont) for ontology_mapping in model.ontology_mappings]
        # Without a version the document takes the one the schema pins.
        version: dict[str, Any] = {"version": model.version} if model.version is not None else {}
        return OssieOntologyModel(
            **version,
            name=model.name,
            description=model.description,
            ai_context=model.ai_context,
            requires=[f.raw_expr for f in ont.requires] or None,
            concepts=_convert_ontology_concepts(ont),
            ontology_mappings=ontology_mappings or None,
            annotations=model.annotations,
            prefixes=model.prefixes or None,
        )


# ---------------------------------------------------------------------------
# Ontology
# ---------------------------------------------------------------------------


def _relationship_reference(
    ontology: OntologyComponent,
    container: Concept,
    relationship: Relationship,
) -> str:
    """Use a bare name only when it preserves relationship identity."""
    if ontology.lookup_concept_relationship(container, relationship.name) is relationship:
        return relationship.name

    if ontology.lookup_concept_relationship(container, relationship.full_name) is relationship:
        return relationship.full_name

    raise ValueError(f"Cannot serialize relationship '{relationship.full_name}' unambiguously on concept '{container.name}'.")


def _convert_ontology_concepts(ont: OntologyComponent) -> list[OssieConceptComponent]:
    components: list[OssieConceptComponent] = []
    # Group once: `ont.relationships` rebuilds a list on every access, so scanning
    # it per concept is O(concepts x relationships). Keyed on id() to keep the
    # identity comparison a per-concept scan would do.
    by_container: dict[int, list[Relationship]] = {}
    for rel in ont.relationships:
        by_container.setdefault(id(rel.container), []).append(rel)

    for concept in ont.concepts():
        if not concept.is_component:
            continue
        components.append(_convert_concept(concept, by_container.get(id(concept), []), ont))
    return components


def _convert_concept(
    concept: Concept,
    rels: list[Relationship],
    ontology: OntologyComponent,
) -> OssieConceptComponent:
    if not isinstance(concept.type, ConceptType):
        raise ValueError(f"Concept '{concept.name}' has no type; the schema requires one.")
    extends = [p.name for p in concept.extends] if concept.extends else None

    return OssieConceptComponent(
        name=concept.name,
        type=OssieConceptType(concept.type.value),
        description=concept.description,
        extends=extends,
        identify_by=[_relationship_reference(ontology, concept, rel) for rel in concept.identify_by.values()] or None,
        derived_by=[f.raw_expr for f in concept.derived_by] or None,
        requires=[f.raw_expr for f in concept.requires] or None,
        relationships=[_convert_relationship(rel) for rel in rels] or None,
        annotations=concept.annotations,
        iri=concept.iri,
    )


def _convert_relationship(rel: Relationship) -> OssieOntologyRelationship:
    extra_roles = list(rel.roles)[1:]
    roles = [OssieRole(concept=role.player.name, name=role.explicit_name, annotations=role.annotations) for role in extra_roles]

    multiplicity = OssieMultiplicity(rel.multiplicity.value) if rel.multiplicity is not None else None
    # Required by the schema, so written out even when empty.
    verbalizes = rel.verbalizes_raw if rel.verbalizes_raw is not None else []

    return OssieOntologyRelationship(
        name=rel.name,
        description=rel.description,
        roles=roles or None,
        verbalizes=verbalizes,
        multiplicity=multiplicity,
        derived_by=[f.raw_expr for f in rel.derived_by] or None,
        requires=[f.raw_expr for f in rel.requires] or None,
        annotations=rel.annotations,
        iri=rel.iri,
    )


# ---------------------------------------------------------------------------
# Semantic model
# ---------------------------------------------------------------------------


def _convert_semantic_model(semantic_model: SemanticModel) -> OssieSemanticModel:
    return OssieSemanticModel(
        version=semantic_model.version,
        name=semantic_model.name,
        description=semantic_model.description,
        ai_context=semantic_model.ai_context,
        datasets=[_convert_dataset(ds) for ds in semantic_model.datasets],
        relationships=[_convert_join_path(jp) for jp in semantic_model.join_paths] or None,
        metrics=[_convert_metric(metric) for metric in semantic_model.metrics] or None,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in semantic_model.nonportable_extensions] or None,
    )


def _convert_dataset(ds: Dataset) -> OssieDataset:
    return OssieDataset(
        name=ds.name,
        source=ds.source,
        metrics=[_convert_metric(metric) for metric in ds.metrics] or None,
        primary_key=ds.primary_key,
        unique_keys=ds.unique_keys,
        description=ds.description,
        ai_context=ds.ai_context,
        fields=[_convert_dataset_field(fl) for fl in ds.fields] or None,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in ds.nonportable_extensions] or None,
    )


def _convert_dataset_field(fl: DatasetField) -> OssieField:
    return OssieField(
        name=fl.name,
        expression=_convert_expression(fl.expression),
        datatype=OssieDataType(fl.datatype.value) if fl.datatype is not None else None,
        dimension=_convert_dimension(fl.dimension),
        label=fl.label,
        display_name=fl.display_name,
        description=fl.description,
        ai_context=fl.ai_context,
        extended_metadata=fl.extended_metadata,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in fl.nonportable_extensions] or None,
    )


def _convert_expression(es: DialectExpressionSet) -> OssieExpression:
    return OssieExpression(
        sql=es.sql,
        nonportable_dialects=[OssieDialectExpression(dialect=d.dialect, expression=d.expression) for d in es.nonportable_dialects]
        or None,
    )


def _convert_dimension(dim: Dimension | None) -> OssieDimension | None:
    if dim is None:
        return None
    return OssieDimension(is_time=dim.is_time)


def _convert_join_path(jp: JoinPath) -> OssieRelationship:
    return OssieRelationship(
        name=jp.name,
        cardinality=jp.cardinality,
        from_dataset=jp.from_dataset.name,
        to=jp.to_dataset.name,
        from_columns=[from_col.name for from_col in jp.from_columns],
        to_columns=[to_col.name for to_col in jp.to_columns],
        ai_context=jp.ai_context,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in jp.nonportable_extensions] or None,
    )


def _convert_metric(metric: Metric) -> OssieMetric:
    return OssieMetric(
        name=metric.name,
        display_name=metric.display_name,
        extended_metadata=metric.extended_metadata,
        expression=_convert_expression(metric.expression),
        description=metric.description,
        ai_context=metric.ai_context,
        datatype=OssieDataType(metric.datatype.value) if metric.datatype is not None else None,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in metric.nonportable_extensions] or None,
    )


def _convert_custom_extension(ce: CustomExtension) -> OssieNonportableExtension:
    return OssieNonportableExtension(vendor_name=ce.vendor_name, data=ce.data)


# ---------------------------------------------------------------------------
# Ontology mapping (tree)
# ---------------------------------------------------------------------------


def _convert_ontology_mapping(
    ontology_mapping: OntologyMapping,
    ontology: OntologyComponent,
) -> OssieOntologyMapping:
    # Dataset membership and field names may have changed since parsing, so
    # each reference is checked against the current semantic model.
    model = ontology_mapping.semantic_model
    return OssieOntologyMapping(
        name=ontology_mapping.name,
        description=ontology_mapping.description,
        semantic_model=_convert_semantic_model(ontology_mapping.semantic_model),
        concept_mappings=[
            _convert_concept_mapping(concept_mapping, ontology, model) for concept_mapping in ontology_mapping.concept_mappings
        ],
    )


def _convert_concept_mapping(
    concept_mapping: ConceptMapping,
    ontology: OntologyComponent,
    model: SemanticModel,
) -> OssieConceptMapping:
    return OssieConceptMapping(
        concept=concept_mapping.concept.name,
        object_mappings=[
            _convert_object_mapping(om, ontology, concept_mapping.concept, model) for om in concept_mapping.object_mappings
        ]
        or None,
        link_mappings=[
            _convert_link_mapping(lm, ontology, concept_mapping.concept, model) for lm in concept_mapping.link_mappings
        ]
        or None,
    )


def _convert_object_mapping(
    object_mapping: ObjectMapping,
    ontology: OntologyComponent,
    container: Concept,
    model: SemanticModel,
) -> OssieObjectMapping:
    referent_mappings = None
    if object_mapping.referent_mappings is not None:
        rm_container = object_mapping.concept if object_mapping.concept is not None else container
        referent_mappings = [
            _convert_referent_mapping(rm, ontology, rm_container, model) for rm in object_mapping.referent_mappings
        ]
    return OssieObjectMapping(
        concept=object_mapping.concept.name if object_mapping.concept is not None else None,
        expression=_render_mapping_expression(object_mapping, model),
        referent_mappings=referent_mappings,
    )


def _convert_referent_mapping(
    referent_mapping: ReferentMapping,
    ontology: OntologyComponent,
    container: Concept,
    model: SemanticModel,
) -> OssieReferentMapping:
    nested = None
    if referent_mapping.referent_mappings is not None:
        nested = [
            _convert_referent_mapping(
                child,
                ontology,
                referent_mapping.relationship.last_role.player,
                model,
            )
            for child in referent_mapping.referent_mappings
        ]
    return OssieReferentMapping(
        relationship=_relationship_reference(ontology, container, referent_mapping.relationship),
        expression=_render_mapping_expression(referent_mapping, model),
        referent_mappings=nested,
    )


def _render_mapping_expression(mapping: ObjectMapping | ReferentMapping, model: SemanticModel) -> str | None:
    """Render a field using its current names. Richer formulas keep their source text."""
    expr = mapping.expression
    if expr is None:
        return None
    if isinstance(expr, DatasetField):
        return _render_field_reference(mapping, expr, model)
    return expr.raw_expr if isinstance(expr, Formula) else str(expr)


def _render_field_reference(mapping: ObjectMapping | ReferentMapping, field: DatasetField, model: SemanticModel) -> str:
    """Write a reference that the reader resolves back to *field*, or fail here.

    The qualified reference comes first. When its qualifier folds onto another
    dataset's name, the bare quoted field is the only other reference the
    reader accepts. A field whose name matches another field after
    upper-casing has neither, and a document written anyway fails on reload.
    """
    ds = field.dataset
    render = quote_identifier if mapping.quoted_reference is not None else render_identifier
    if ds is None:
        return render(field.name)
    candidates = [quote_identifier(field.name)]
    if mapping.quoted_reference != "bare":
        candidates.insert(0, f"{render(ds.name)}.{render(field.name)}")
    problems = []
    for text in candidates:
        try:
            if resolve_field(text, model) is field:
                return text
            problems.append(f"'{text}' does not resolve to it.")
        except ValueError as err:
            problems.append(str(err))
    raise ValueError(
        f"Cannot export the mapping to field '{ds.name}.{field.name}': no reference resolves to it alone. " + " ".join(problems)
    )


def _convert_link_mapping(
    link_mapping: LinkMapping,
    ontology: OntologyComponent,
    container: Concept,
    model: SemanticModel,
) -> OssieLinkMapping:
    relationship = link_mapping.relationship
    target = relationship.last_role.player if relationship is not None else container

    children = None
    if link_mapping.children is not None:
        children = [_convert_link_mapping(child, ontology, target, model) for child in link_mapping.children]
    return OssieLinkMapping(
        object_mapping=_convert_object_mapping(link_mapping.object_mapping, ontology, target, model),
        relationship=(_relationship_reference(ontology, container, relationship) if relationship is not None else None),
        children=children,
    )
