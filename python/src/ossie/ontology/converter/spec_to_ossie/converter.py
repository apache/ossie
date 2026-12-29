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

"""Converter from `ossie.models.OssieOntologyModel` (Pydantic DTOs) to OssieOntology (runtime semantic model)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from ossie.models import (
    OssieConceptComponent,
    OssieConceptMapping,
    OssieDataset,
    OssieDialectExpression,
    OssieDimension,
    OssieExpression,
    OssieField,
    OssieLinkMapping,
    OssieMappingDocument,
    OssieMetric,
    OssieNonportableExtension,
    OssieObjectMapping,
    OssieOntologyMapping,
    OssieOntologyModel,
    OssieOntologyRelationship,
    OssieReferentMapping,
    OssieRelationship,
    OssieSemanticModel,
)
from ossie.ontology.common.graph import topological_sort
from ossie.ontology.converter._field_reference import quoted_field, quoted_reference
from ossie.ontology.expr.factory import FormulaParserFactory, MappingFormulaParserFactory
from ossie.ontology.expr.formula.validator import MappingFormulaValidator
from ossie.ontology.model import (
    BUILTIN_CONCEPTS,
    Concept,
    ConceptMapping,
    ConceptType,
    CustomExtension,
    Dataset,
    DatasetField,
    DataType,
    DialectExpression,
    DialectExpressionSet,
    Dimension,
    Formula,
    FormulaFactory,
    JoinPath,
    LinkMapping,
    MappingFormulaFactory,
    Metric,
    ObjectMapping,
    OntologyComponent,
    OntologyMapping,
    OssieOntology,
    ReferentMapping,
    Relationship,
    RelationshipMultiplicity,
    SemanticModel,
)
from ossie.ontology.reasoner import OntologyReasoner

Container = Concept | Relationship

# A mapping expression is treated as a single field reference when it matches
# `DATASET.field` or a bare `field` identifier — no parsing, just a pattern check.
_QUALIFIED_FIELD_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*$")
_BARE_FIELD_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*$")


class SpecToOssieConverter:
    """Converts an OssieOntologyModel (Pydantic DTOs) to OssieOntology (runtime model).

    Pass a *formula_factory* to control how Formula objects are created.
    The default produces plain ``Formula`` instances; downstream packages can
    inject a factory that returns enriched subclasses (e.g. with an AST).

        model = SpecToOssieConverter().convert(spec)
        model = SpecToOssieConverter(formula_factory=my_parser).convert(spec)
    """

    def __init__(
        self, formula_factory: FormulaFactory | None = None, mapping_formula_factory: MappingFormulaFactory | None = None
    ):
        # See OssieParser: parsing is the default, the raw factory is the opt-out.
        self._formula_factory = formula_factory or FormulaParserFactory()
        self._mapping_formula_factory = mapping_formula_factory or MappingFormulaParserFactory()

    def convert(
        self,
        spec: OssieOntologyModel,
        mappings: Sequence[tuple[OssieMappingDocument, OssieSemanticModel]] = (),
    ) -> OssieOntology:
        ontology = OntologyComponent()
        model = OssieOntology(
            name=spec.name,
            ontology=ontology,
            description=spec.description,
            ai_context=spec.ai_context,
            version=spec.version,
            prefixes=spec.prefixes,
            annotations=spec.annotations,
        )

        self._populate_ontology(ontology, spec)

        for om_spec in spec.ontology_mappings or []:
            self._convert_ontology_mapping(model, om_spec)

        for mapping_spec, semantic_model_spec in mappings:
            self.convert_mapping(model, mapping_spec, semantic_model_spec)

        return model

    # ----- Ontology ------------------------------------------------------

    def _populate_ontology(self, ontology: OntologyComponent, spec: OssieOntologyModel) -> None:

        concept_specs = {cc.name: cc for cc in spec.concepts}
        sorted_names = self._sort_spec_dependency_graph(list(concept_specs.values()))
        for name in sorted_names:
            concept_spec = concept_specs[name]
            extends: list[Concept] = []
            if concept_spec.extends:
                for ext in concept_spec.extends:
                    parent = ontology.ensure_builtin_concept(ext)
                    if not parent:
                        raise ValueError(f"Subtype '{ext}' is not declared in ontology '{spec.name}'.")
                    extends.append(parent)
            ontology.add_concept(
                Concept(
                    name=concept_spec.name,
                    type=ConceptType.from_value(concept_spec.type.value),
                    description=concept_spec.description,
                    extends=extends,
                    iri=concept_spec.iri,
                    annotations=concept_spec.annotations,
                )
            )

        for concept_component in spec.concepts:
            container = ontology.lookup_concept(concept_component.name)
            if container is None:
                raise ValueError(f"Internal: container concept '{concept_component.name}' not found")
            for rel_spec in concept_component.relationships or []:
                self._convert_relationship(ontology, container, rel_spec)

        # Identifiers: now that all relationships exist, resolve identify_by.
        for concept_component in spec.concepts:
            concept = ontology.lookup_concept(concept_component.name)
            if concept is None:
                continue
            identifiers: dict[str, Relationship] = {}
            for ref_name in concept_component.identify_by or []:
                rel = ontology.lookup_concept_relationship(concept, ref_name)
                if rel is None:
                    raise ValueError(
                        f"identify_by '{ref_name}' on concept '{concept.name}' refers to an "
                        f"unknown relationship in ontology '{spec.name}'."
                    )
                _check_identifying_relationship(rel, f"identify_by '{ref_name}' on concept '{concept.name}'", spec.name)
                identifiers[rel.full_name] = rel
            concept.set_identify_by(identifiers)

        # Formulas: derived_by + requires (after concepts/relationships exist).
        for concept_component in spec.concepts:
            concept = ontology.lookup_concept(concept_component.name)
            if concept is None:
                continue
            for raw in concept_component.requires or []:
                req = self._build_rule(raw, concept, ontology)
                if req:
                    concept.add_require(req)
            for raw in concept_component.derived_by or []:
                rule = self._build_rule(raw, concept, ontology)
                if rule:
                    concept.add_derived_by(rule)
            for rel_spec in concept_component.relationships or []:
                rel = ontology.lookup_concept_relationship(concept, rel_spec.name)
                if rel is None:
                    continue
                for raw in rel_spec.requires or []:
                    req = self._build_rule(raw, rel, ontology)
                    if req:
                        rel.add_require(req)
                for raw in rel_spec.derived_by or []:
                    rule = self._build_rule(raw, rel, ontology)
                    if rule:
                        rel.add_derived_by(rule)

        # Ontology-level requires are not scoped to any concept/relationship;
        # they attach directly to the ontology component.
        for raw in spec.requires or []:
            req = self._build_rule(raw, None, ontology)
            if req:
                ontology.add_require(req)

    def _convert_relationship(self, ontology: OntologyComponent, container: Concept, rel_spec: OssieOntologyRelationship) -> None:
        relates: list[tuple[Concept, str | None]] = []
        for role_spec in rel_spec.roles or []:
            role_concept = ontology.ensure_builtin_concept(role_spec.concept)
            if role_concept is None:
                raise ValueError(
                    f"Role concept '{role_spec.concept}' in relationship '{container.name}.{rel_spec.name}' "
                    f"is not declared in the ontology."
                )
            relates.append((role_concept, role_spec.name))

        multiplicity = RelationshipMultiplicity.from_value(
            rel_spec.multiplicity.value if rel_spec.multiplicity is not None else None
        )
        # OneToOne is only meaningful for binary relationships (the container
        # concept plus exactly one additional role).
        if multiplicity == RelationshipMultiplicity.ONE_TO_ONE and len(relates) != 1:
            raise ValueError(
                f"Relationship '{container.name}.{rel_spec.name}' declares OneToOne multiplicity, "
                f"which is only valid for binary relationships (exactly one additional role), "
                f"but it has {len(relates)}."
            )
        role_annotations = [role_spec.annotations for role_spec in rel_spec.roles] if rel_spec.roles else None
        relationship = Relationship(
            name=rel_spec.name,
            container=container,
            relates=relates,
            description=rel_spec.description,
            verbalizes=list(rel_spec.verbalizes) if rel_spec.verbalizes else None,
            multiplicity=multiplicity,
            iri=rel_spec.iri,
            annotations=rel_spec.annotations,
            role_annotations=role_annotations,
        )
        ontology.add_relationship(relationship)

    # ----- Logical model -------------------------------------------------

    def _convert_semantic_model(self, lm_spec: OssieSemanticModel) -> SemanticModel:
        semantic_model = SemanticModel(
            version=lm_spec.version,
            name=lm_spec.name,
            description=lm_spec.description,
            ai_context=lm_spec.ai_context,
            nonportable_extensions=[_convert_custom_extension(ce) for ce in lm_spec.nonportable_extensions or []],
        )
        for ds_spec in lm_spec.datasets:
            semantic_model.add_dataset(_convert_dataset(ds_spec))
        for jp_spec in lm_spec.relationships or []:
            semantic_model.add_join_path(_convert_join_path(jp_spec, semantic_model))
        for m_spec in lm_spec.metrics or []:
            semantic_model.add_metric(_convert_metric(m_spec))
        return semantic_model

    # ----- Ontology mapping ---------------------------------------------

    def _convert_ontology_mapping(self, model: OssieOntology, om_spec: OssieOntologyMapping) -> None:
        ontology = model.ontology

        semantic_model = self._convert_semantic_model(om_spec.semantic_model)

        mapping = OntologyMapping(
            # The schema makes the mapping name optional; mappings are indexed by
            # name, so an unnamed one takes its semantic model's name.
            name=om_spec.name if om_spec.name is not None else semantic_model.name,
            ontology=ontology,
            semantic_model=semantic_model,
            description=om_spec.description,
        )
        model.add_ontology_mapping(mapping)

        for cm_spec in om_spec.concept_mappings:
            mapping.add_concept_mapping(self._convert_concept_mapping(model, ontology, semantic_model, cm_spec))

    def convert_mapping(
        self,
        model: OssieOntology,
        mapping_spec: OssieMappingDocument,
        semantic_model_spec: OssieSemanticModel,
    ) -> OntologyMapping:
        """Attach one standalone mapping document and its referenced semantic model to *model*."""
        if mapping_spec.ontology_ref.name != model.name:
            raise ValueError(
                f"Mapping '{mapping_spec.name}' ontology_ref names '{mapping_spec.ontology_ref.name}', "
                f"expected ontology '{model.name}'."
            )
        if mapping_spec.semantic_model_ref.name != semantic_model_spec.name:
            raise ValueError(
                f"Mapping '{mapping_spec.name}' semantic_model_ref names "
                f"'{mapping_spec.semantic_model_ref.name}', expected semantic model "
                f"'{semantic_model_spec.name}'."
            )
        for existing in model.ontology_mappings:
            if existing.semantic_model.name == semantic_model_spec.name:
                raise ValueError(
                    f"Semantic model '{semantic_model_spec.name}' is already mapped to ontology "
                    f"'{model.name}' by mapping '{existing.name}'."
                )

        semantic_model = self._convert_semantic_model(semantic_model_spec)
        mapping = OntologyMapping(
            name=mapping_spec.name,
            ontology=model.ontology,
            semantic_model=semantic_model,
            description=mapping_spec.description,
            nonportable_extensions=[_convert_custom_extension(ce) for ce in mapping_spec.nonportable_extensions or []],
            version=mapping_spec.version,
            ontology_iri=mapping_spec.ontology_ref.iri,
            semantic_model_iri=mapping_spec.semantic_model_ref.iri,
        )
        for cm_spec in mapping_spec.concept_mappings:
            mapping.add_concept_mapping(self._convert_concept_mapping(model, model.ontology, semantic_model, cm_spec))

        model.add_ontology_mapping(mapping)
        return mapping

    def _convert_concept_mapping(
        self,
        model: OssieOntology,
        ontology: OntologyComponent,
        semantic_model: SemanticModel,
        cm_spec: OssieConceptMapping,
    ) -> ConceptMapping:
        concept = ontology.lookup_concept(cm_spec.concept)
        if concept is None:
            raise ValueError(f"ConceptMapping references unknown concept '{cm_spec.concept}' in ontology '{model.name}'.")
        cm = ConceptMapping(concept=concept)
        for object_mapping_spec in cm_spec.object_mappings or []:
            cm.object_mappings.append(self._convert_object_mapping(model, ontology, semantic_model, concept, object_mapping_spec))
        for link_mapping_spec in cm_spec.link_mappings or []:
            cm.link_mappings.append(self._convert_link_mapping(model, ontology, semantic_model, concept, link_mapping_spec))
        return cm

    def _convert_object_mapping(
        self,
        model: OssieOntology,
        ontology: OntologyComponent,
        semantic_model: SemanticModel,
        container: Concept,
        om_spec: OssieObjectMapping,
    ) -> ObjectMapping:
        concept: Concept | None = None
        if om_spec.concept:
            concept = ontology.ensure_builtin_concept(om_spec.concept)
            if concept is None:
                raise ValueError(f"ObjectMapping references unknown concept '{om_spec.concept}' in ontology '{model.name}'.")
        expression: DatasetField | Formula | None = None
        if om_spec.expression is not None:
            # A `concept:` does not exempt the column from its own `datatype`:
            # even where it emits a cast (`StoreNr(T.code)`), a `String` column
            # cannot become an `Integer`-based value type.
            expected_type = SpecToOssieConverter._expression_type(concept if concept is not None else container)
            expression = self._resolve_mapping_expression(om_spec.expression, semantic_model, expected_type, ontology)
        referent_mappings = None
        if om_spec.referent_mappings is not None:
            rm_container = concept if concept is not None else container
            referent_mappings = [
                self._convert_referent_mapping(model, ontology, semantic_model, rm_container, rm)
                for rm in om_spec.referent_mappings
            ]
        return ObjectMapping(
            concept=concept,
            expression=expression,
            referent_mappings=referent_mappings,
            quoted_reference=quoted_reference(expression, om_spec.expression, semantic_model),
        )

    def _convert_referent_mapping(
        self,
        model: OssieOntology,
        ontology: OntologyComponent,
        semantic_model: SemanticModel,
        container: Concept,
        rm_spec: OssieReferentMapping,
    ) -> ReferentMapping:
        rel = ontology.lookup_concept_relationship(container, rm_spec.relationship)
        if rel is None:
            raise ValueError(
                f"ReferentMapping references unknown relationship "
                f"'{container.name}.{rm_spec.relationship}' in ontology '{model.name}'."
            )
        _check_identifying_relationship(
            rel, f"referent_mappings '{rm_spec.relationship}' for concept '{container.name}'", model.name
        )
        sibling_player = rel.last_role.player
        expression: DatasetField | Formula | None = None
        if rm_spec.expression is not None:
            expression = self._resolve_mapping_expression(rm_spec.expression, semantic_model, sibling_player, ontology)
        nested = None
        if rm_spec.referent_mappings is not None:
            nested = [
                self._convert_referent_mapping(model, ontology, semantic_model, sibling_player, child)
                for child in rm_spec.referent_mappings
            ]
        return ReferentMapping(
            relationship=rel,
            expression=expression,
            referent_mappings=nested,
            quoted_reference=quoted_reference(expression, rm_spec.expression, semantic_model),
        )

    def _convert_link_mapping(
        self,
        model: OssieOntology,
        ontology: OntologyComponent,
        semantic_model: SemanticModel,
        container: Concept,
        lm_spec: OssieLinkMapping,
    ) -> LinkMapping:
        relationship: Relationship | None = None
        if lm_spec.relationship is not None:
            relationship = ontology.lookup_concept_relationship(container, lm_spec.relationship)
            if relationship is None:
                raise ValueError(
                    f"LinkMapping references unknown relationship "
                    f"'{container.name}.{lm_spec.relationship}' in ontology '{model.name}'."
                )
        # Resolved first: the object_mapping below describes the *target* of the
        # relationship, not the container it was looked up on, and it needs that
        # target to know what a bare `expression:` holds.
        target = relationship.last_role.player if relationship is not None else container
        object_mapping = self._convert_object_mapping(model, ontology, semantic_model, target, lm_spec.object_mapping)
        children: list[LinkMapping] | None = None
        if lm_spec.children is not None:
            child_container = target
            children = [
                self._convert_link_mapping(model, ontology, semantic_model, child_container, child) for child in lm_spec.children
            ]
        return LinkMapping(object_mapping=object_mapping, relationship=relationship, children=children)

    @staticmethod
    def _expression_type(target: Concept) -> Concept | None:
        """The concept a bare `expression:` on an object mapping actually holds.

        For a value type that is the type itself. For an entity the expression
        is not the entity — it is what identifies it — so the type is the player
        of its identifying relationship, which is what
        `_convert_referent_mapping` already reads off `rel.last_role.player`.
        An entity with a compound identifier, or with several identifiers along
        its `extends` chain, cannot be keyed by one expression at all;
        `_build_entity_binding` reports that, so check nothing and let it.
        """
        identifiers = OntologyReasoner.identifiers(target)
        if not identifiers:
            return target
        if len(identifiers) != 1 or identifiers[0].compound:
            return None
        return identifiers[0].relationships[0].last_role.player

    # ----- Formula helpers -----------------------------------------------

    def _build_rule(self, raw: str | None, parent: Container | None, ontology: OntologyComponent) -> Formula | None:
        if not raw:
            return None
        return self._formula_factory(raw_expr=raw, parent=parent, ontology=ontology)

    def _resolve_mapping_expression(
        self, expression: str, semantic_model: SemanticModel, expected_type: Concept | None, ontology: OntologyComponent
    ) -> DatasetField | Formula:
        """Map a raw spec expression onto either a DatasetField or a Formula.

        A `DATASET.field` or unambiguous bare `field` reference that resolves
        against *semantic_model* is returned as the corresponding DatasetField.

        Everything else — including a `DATASET.field`-shaped expression whose
        dataset or field is not found here — is delegated to the
        MappingFormulaFactory, which receives both the ontology and the semantic
        model. Name resolution and validation of such expressions is deliberately
        the factory's responsibility, not this method's: the default factory
        wraps the raw text in a plain Formula, while downstream packages inject
        enriched factories that parse, resolve, and validate references (e.g.
        against constructs the base semantic-model lookup cannot see). An unknown
        `DATASET.field` is therefore not treated as an error at this layer.

        *expected_type* is what the mapping reads the expression as; a column
        or value-type wrapper is checked against it (None skips the check).
        """
        if '"' in expression:
            field = quoted_field(expression, semantic_model)
            if field is not None:
                _check_field_datatype(field, expected_type)
                return field

        qualified = _QUALIFIED_FIELD_RE.match(expression)
        if qualified:
            ds_name, field_name = qualified.group(1), qualified.group(2)
            dataset = semantic_model.lookup_dataset(ds_name)
            if dataset is not None:
                field = dataset.field(field_name)
                if field is not None:
                    _check_field_datatype(field, expected_type)
                    return field
            # Deferred to the factory by design (see docstring), not an error here.
            return self._mapping_formula_factory(raw_expr=expression, ontology=ontology, semantic_model=semantic_model)

        bare = _BARE_FIELD_RE.match(expression)
        if bare:
            field_name = bare.group(1)
            matches = [
                (dataset, field) for dataset in semantic_model.datasets if (field := dataset.field(field_name)) is not None
            ]
            if len(matches) > 1:
                owners = ", ".join(dataset.name for dataset, _ in matches)
                raise ValueError(
                    f"Bare field reference '{field_name}' is ambiguous: it exists in multiple "
                    f"datasets ({owners}). Qualify it as 'DATASET.{field_name}'."
                )
            if matches:
                _, field = matches[0]
                _check_field_datatype(field, expected_type)
                return field
            return self._mapping_formula_factory(raw_expr=expression, ontology=ontology, semantic_model=semantic_model)

        formula = self._mapping_formula_factory(raw_expr=expression, ontology=ontology, semantic_model=semantic_model)
        _check_value_type_wrapper(formula, expression, expected_type)
        return formula

    # ----- Structural helpers --------------------------

    @staticmethod
    def _sort_spec_dependency_graph(concepts: list[OssieConceptComponent]) -> list[str]:
        nodes: list[str] = []
        edges: list[tuple[str, str]] = []
        for concept in concepts:
            name = concept.name
            nodes.append(name)
            if concept.extends:
                for ext in concept.extends:
                    if ext not in BUILTIN_CONCEPTS:
                        edges.append((ext, name))
        return topological_sort(nodes, edges)


def _check_identifying_relationship(relationship: Relationship, reference: str, ontology_name: str) -> None:
    """Reject a non-binary relationship used as an identifier.

    *reference* says where it is used, such as "identify_by 'nr' on concept
    'Store'". It names the concept that uses the relationship, because the
    `full_name` of an inherited relationship names only the supertype that
    owns it.
    """
    if not relationship.binary:
        raise ValueError(
            f"{reference} refers to '{relationship.full_name}' with arity {relationship.arity} "
            f"in ontology '{ontology_name}', but identifying relationships must be binary."
        )


def _check_field_datatype(field: DatasetField, expected_type: Concept | None) -> None:
    """Reject a column whose declared `datatype` cannot hold *expected_type*.

    Fields are never typed by the mappings that read them, so one column may
    feed several value types. What is checked is the field's own `datatype`
    against the builtin *expected_type* bottoms out in: an `Integer` column
    can key a `StoreNr` that extends `Integer`, a `String` one cannot. A
    `DateTimeTz` column counts as `DateTime`, the builtin it is read as. Nothing
    is checked when the field declares no datatype (or `Opaque`), or when the
    expected type does not reduce to a single builtin.
    """
    if expected_type is None or field.datatype is None or field.datatype is DataType.OPAQUE:
        return
    root = expected_type.primitive_root
    if root is None or root.name == "Any" or root.name == field.datatype.builtin_name:
        return
    owner = f"{field.dataset.name}." if field.dataset is not None else ""
    via = f", which extends '{root.name}'" if root is not expected_type else ""
    raise ValueError(
        f"Field '{owner}{field.name}' is declared '{field.datatype.value}' but this mapping "
        f"reads it as '{expected_type.name}'{via}. A '{field.datatype.value}' column cannot "
        f"hold '{root.name}' values."
    )


def _check_value_type_wrapper(formula: Formula, expression: str, expected_type: Concept | None) -> None:
    """Check a mapping expression wrapped in a value type, `StoreNr(T.id)`.

    The wrapper must be the type the mapping reads or a subtype of it, and a
    wrapped column must still hold the wrapper's base type: the wrapper is a
    cast, not a conversion. A formula the factory did not parse has no wrapper.
    """
    found = MappingFormulaValidator.value_type_wrapper(formula)
    if found is None:
        return
    wrapper_type, field = found
    if expected_type is not None and not (
        wrapper_type is expected_type or OntologyReasoner.in_subtype_closure(wrapper_type, expected_type)
    ):
        raise ValueError(
            f"Mapping expression '{expression}' wraps its value as '{wrapper_type.name}', "
            f"but this mapping reads it as '{expected_type.name}'."
        )
    if field is not None:
        _check_field_datatype(field, wrapper_type)


def _convert_custom_extension(ce: OssieNonportableExtension) -> CustomExtension:
    return CustomExtension(vendor_name=ce.vendor_name, data=ce.data)


def _convert_expression(expr: OssieExpression) -> DialectExpressionSet:
    return DialectExpressionSet(
        nonportable_dialects=[_convert_dialect_expression(d) for d in expr.nonportable_dialects or []],
        sql=expr.sql,
    )


def _convert_dialect_expression(dialect_expr: OssieDialectExpression) -> DialectExpression:
    return DialectExpression(dialect=dialect_expr.dialect, expression=dialect_expr.expression)


def _convert_dimension(dim: OssieDimension | None) -> Dimension | None:
    if dim is None:
        return None
    return Dimension(is_time=dim.is_time)


def _convert_dataset_field(fl: OssieField) -> DatasetField:
    return DatasetField(
        name=fl.name,
        expression=_convert_expression(fl.expression),
        datatype=DataType(fl.datatype.value) if fl.datatype is not None else None,
        dimension=_convert_dimension(fl.dimension),
        label=fl.label,
        display_name=fl.display_name,
        description=fl.description,
        ai_context=fl.ai_context,
        extended_metadata=fl.extended_metadata,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in fl.nonportable_extensions or []],
    )


def _convert_dataset(ds: OssieDataset) -> Dataset:
    fields = [_convert_dataset_field(fl) for fl in ds.fields or []]
    return Dataset(
        name=ds.name,
        source=ds.source,
        metrics=[_convert_metric(metric) for metric in ds.metrics or []],
        fields=fields,
        primary_key=ds.primary_key,
        unique_keys=ds.unique_keys,
        description=ds.description,
        ai_context=ds.ai_context,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in ds.nonportable_extensions or []],
    )


def _convert_join_path(jp: OssieRelationship, lm: SemanticModel) -> JoinPath:
    from_dataset = lm.lookup_dataset(jp.from_dataset)
    to_dataset = lm.lookup_dataset(jp.to)
    if from_dataset is None:
        raise ValueError(f"JoinPath '{jp.name}': unknown 'from' dataset '{jp.from_dataset}'.")
    if to_dataset is None:
        raise ValueError(f"JoinPath '{jp.name}': unknown 'to' dataset '{jp.to}'.")
    from_columns: list[DatasetField] = []
    for col in jp.from_columns:
        field = from_dataset.field(col)
        if field is None:
            raise ValueError(f"JoinPath '{jp.name}': column '{col}' not found in dataset '{from_dataset.name}'.")
        from_columns.append(field)
    to_columns: list[DatasetField] = []
    for col in jp.to_columns:
        field = to_dataset.field(col)
        if field is None:
            raise ValueError(f"JoinPath '{jp.name}': column '{col}' not found in dataset '{to_dataset.name}'.")
        to_columns.append(field)
    return JoinPath(
        name=jp.name,
        cardinality=jp.cardinality,
        from_dataset=from_dataset,
        to_dataset=to_dataset,
        from_columns=from_columns,
        to_columns=to_columns,
        ai_context=jp.ai_context,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in jp.nonportable_extensions or []],
    )


def _convert_metric(m: OssieMetric) -> Metric:
    return Metric(
        name=m.name,
        display_name=m.display_name,
        extended_metadata=m.extended_metadata,
        expression=_convert_expression(m.expression),
        description=m.description,
        ai_context=m.ai_context,
        nonportable_extensions=[_convert_custom_extension(ce) for ce in m.nonportable_extensions or []],
        datatype=DataType(m.datatype.value) if m.datatype is not None else None,
    )
