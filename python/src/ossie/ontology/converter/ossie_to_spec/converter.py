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

from collections import Counter
from collections.abc import Mapping
from typing import Any

from ossie.models import (
    OssieConceptComponent,
    OssieConceptMapping,
    OssieConceptType,
    OssieDataset,
    OssieDataType,
    OssieDialectExpression,
    OssieDimension,
    OssieDocumentReference,
    OssieExpression,
    OssieField,
    OssieLinkMapping,
    OssieMappingDocument,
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
from ossie.ontology.converter._field_reference import quote_identifier, render_identifier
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


_UNSET: Any = object()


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

    @staticmethod
    def convert_documents(
        model: OssieOntology,
        *,
        ontology_iri: str | None = _UNSET,
        semantic_model_iris: Mapping[str, str | None] | None = None,
    ) -> tuple[OssieOntologyModel, list[tuple[OssieMappingDocument, OssieSemanticModel]]]:
        """Export *model* as a standalone ontology document plus `(mapping, semantic_model)` pairs."""
        seen_models: dict[str, str] = {}
        for ontology_mapping in model.ontology_mappings:
            sm_name = ontology_mapping.semantic_model.name
            if sm_name in seen_models:
                raise ValueError(
                    f"Cannot export standalone mapping documents for ontology '{model.name}': "
                    f"semantic model '{sm_name}' is mapped more than once "
                    f"('{seen_models[sm_name]}' and '{ontology_mapping.name}')."
                )
            seen_models[sm_name] = ontology_mapping.name

        ont = model.ontology
        version: dict[str, Any] = {"version": model.version} if model.version is not None else {}
        ontology_doc = OssieOntologyModel(
            **version,
            name=model.name,
            description=model.description,
            ai_context=model.ai_context,
            requires=[f.raw_expr for f in ont.requires] or None,
            concepts=_convert_ontology_concepts(ont),
            ontology_mappings=None,
            annotations=model.annotations,
            prefixes=model.prefixes or None,
        )
        mappings = [
            _convert_standalone_mapping(
                ontology_mapping,
                ont,
                ontology_name=model.name,
                default_version=model.version,
                ontology_iri=ontology_iri,
                semantic_model_iris=semantic_model_iris,
            )
            for ontology_mapping in model.ontology_mappings
        ]
        return ontology_doc, mappings


# ---------------------------------------------------------------------------
# Ontology
# ---------------------------------------------------------------------------


def _relationship_reference(
    ontology: OntologyComponent,
    container: Concept,
    relationship: Relationship,
    *,
    identifier: bool = False,
) -> str:
    """Use a bare name only when it preserves relationship identity."""
    # Mapping references must survive parent reordering. Keep the existing
    # first-match policy for identify_by, whose readers differ on qualifiers.
    lookup = ontology.lookup_concept_relationship if identifier else ontology.lookup_unique_relationship
    if lookup(container, relationship.name) is relationship:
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
        identify_by=[_relationship_reference(ontology, concept, rel, identifier=True) for rel in concept.identify_by.values()]
        or None,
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


def _ambiguous_dataset_qualifiers(semantic_model: SemanticModel) -> set[str]:
    # Dataset membership may have changed since parsing. Programmatic mappings
    # also need the current set of qualifiers that fold to the same SQL name.
    counts = Counter(quote_identifier(ds.name) for ds in semantic_model.datasets)
    return {name for name, count in counts.items() if count > 1}


def _convert_ontology_mapping(
    ontology_mapping: OntologyMapping,
    ontology: OntologyComponent,
) -> OssieOntologyMapping:
    ambiguous = _ambiguous_dataset_qualifiers(ontology_mapping.semantic_model)
    return OssieOntologyMapping(
        name=ontology_mapping.name,
        description=ontology_mapping.description,
        semantic_model=_convert_semantic_model(ontology_mapping.semantic_model),
        concept_mappings=[
            _convert_concept_mapping(concept_mapping, ontology, ambiguous)
            for concept_mapping in ontology_mapping.concept_mappings
        ],
    )


def _convert_standalone_mapping(
    ontology_mapping: OntologyMapping,
    ontology: OntologyComponent,
    *,
    ontology_name: str,
    default_version: str | None,
    ontology_iri: str | None,
    semantic_model_iris: Mapping[str, str | None] | None,
) -> tuple[OssieMappingDocument, OssieSemanticModel]:
    ambiguous = _ambiguous_dataset_qualifiers(ontology_mapping.semantic_model)
    semantic_model_doc = _convert_semantic_model(ontology_mapping.semantic_model)
    resolved_ontology_iri = ontology_mapping.ontology_iri if ontology_iri is _UNSET else ontology_iri
    if semantic_model_iris is not None and semantic_model_doc.name in semantic_model_iris:
        resolved_model_iri = semantic_model_iris[semantic_model_doc.name]
    else:
        resolved_model_iri = ontology_mapping.semantic_model_iri
    mapping_version = ontology_mapping.version if ontology_mapping.version is not None else default_version
    version: dict[str, Any] = {"version": mapping_version} if mapping_version is not None else {}
    mapping_doc = OssieMappingDocument(
        **version,
        name=ontology_mapping.name,
        description=ontology_mapping.description,
        ontology_ref=OssieDocumentReference(name=ontology_name, iri=resolved_ontology_iri),
        semantic_model_ref=OssieDocumentReference(name=semantic_model_doc.name, iri=resolved_model_iri),
        concept_mappings=[
            _convert_concept_mapping(concept_mapping, ontology, ambiguous)
            for concept_mapping in ontology_mapping.concept_mappings
        ],
        nonportable_extensions=[_convert_custom_extension(ce) for ce in ontology_mapping.nonportable_extensions] or None,
    )
    return mapping_doc, semantic_model_doc


def _convert_concept_mapping(
    concept_mapping: ConceptMapping,
    ontology: OntologyComponent,
    ambiguous: set[str],
) -> OssieConceptMapping:
    return OssieConceptMapping(
        concept=concept_mapping.concept.name,
        object_mappings=[
            _convert_object_mapping(om, ontology, concept_mapping.concept, ambiguous) for om in concept_mapping.object_mappings
        ]
        or None,
        link_mappings=[
            _convert_link_mapping(lm, ontology, concept_mapping.concept, ambiguous) for lm in concept_mapping.link_mappings
        ]
        or None,
    )


def _convert_object_mapping(
    object_mapping: ObjectMapping,
    ontology: OntologyComponent,
    container: Concept,
    ambiguous: set[str],
) -> OssieObjectMapping:
    referent_mappings = None
    if object_mapping.referent_mappings is not None:
        rm_container = object_mapping.concept if object_mapping.concept is not None else container
        referent_mappings = [
            _convert_referent_mapping(rm, ontology, rm_container, ambiguous) for rm in object_mapping.referent_mappings
        ]
    return OssieObjectMapping(
        concept=object_mapping.concept.name if object_mapping.concept is not None else None,
        expression=_render_mapping_expression(object_mapping, ambiguous),
        referent_mappings=referent_mappings,
    )


def _convert_referent_mapping(
    referent_mapping: ReferentMapping,
    ontology: OntologyComponent,
    container: Concept,
    ambiguous: set[str],
) -> OssieReferentMapping:
    nested = None
    if referent_mapping.referent_mappings is not None:
        nested = [
            _convert_referent_mapping(
                child,
                ontology,
                referent_mapping.relationship.last_role.player,
                ambiguous,
            )
            for child in referent_mapping.referent_mappings
        ]
    return OssieReferentMapping(
        relationship=_relationship_reference(ontology, container, referent_mapping.relationship),
        expression=_render_mapping_expression(referent_mapping, ambiguous),
        referent_mappings=nested,
    )


def _render_mapping_expression(mapping: ObjectMapping | ReferentMapping, ambiguous: set[str]) -> str | None:
    """Render a field using its current names. Richer formulas keep their source text."""
    expr = mapping.expression
    if expr is None:
        return None
    if isinstance(expr, DatasetField):
        ds = expr.dataset
        if ds is not None and ambiguous and quote_identifier(ds.name) in ambiguous:
            return quote_identifier(expr.name)
        render = quote_identifier if mapping.quoted_reference is not None else render_identifier
        column = render(expr.name)
        if ds is None or mapping.quoted_reference == "bare":
            return column
        return f"{render(ds.name)}.{column}"
    return expr.raw_expr if isinstance(expr, Formula) else str(expr)


def _convert_link_mapping(
    link_mapping: LinkMapping,
    ontology: OntologyComponent,
    container: Concept,
    ambiguous: set[str],
) -> OssieLinkMapping:
    relationship = link_mapping.relationship
    target = relationship.last_role.player if relationship is not None else container

    children = None
    if link_mapping.children is not None:
        # Children name relationships of the mapped concept, not of ``target``.
        children = [_convert_link_mapping(child, ontology, container, ambiguous) for child in link_mapping.children]
    return OssieLinkMapping(
        object_mapping=_convert_object_mapping(link_mapping.object_mapping, ontology, target, ambiguous),
        relationship=(_relationship_reference(ontology, container, relationship) if relationship is not None else None),
        children=children,
    )
