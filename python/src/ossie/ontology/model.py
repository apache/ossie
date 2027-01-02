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

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Protocol, get_args

from ossie.models import (
    OssieAIContext,
    OssieCardinality,
    OssieFieldExtendedMetadata,
    OssieMetricExtendedMetadata,
    OssieVersion,
)


def _copy_annotations(annotations: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a shallow copy of an open `annotations` mapping, preserving `{}` vs `None`."""
    return dict(annotations) if annotations is not None else None


# ---------------------------------------------------------------------------
# Builtin concept names.
# ---------------------------------------------------------------------------

BUILTIN_CONCEPTS: frozenset[str] = frozenset(
    {"Any", "AnyEntity", "Boolean", "Date", "DateTime", "Decimal", "Float", "Integer", "String"}
)


class DataType(str, Enum):  # noqa: UP042
    """The logical type of a dataset field or metric (core spec, "Data types").

    The shared names are the ontology's builtin value types. `Time` and
    `DateTimeTz` have no builtin counterpart, and `Opaque` is a known type
    outside the portable vocabulary. A field whose type is unknown carries no
    DataType at all.
    """

    STRING = "String"
    INTEGER = "Integer"
    DECIMAL = "Decimal"
    FLOAT = "Float"
    BOOLEAN = "Boolean"
    DATE = "Date"
    TIME = "Time"
    DATETIME = "DateTime"
    DATETIME_TZ = "DateTimeTz"
    OPAQUE = "Opaque"

    @property
    def builtin_name(self) -> str | None:
        """The builtin concept a column of this type holds: the shared names map
        to themselves and `DateTimeTz` to `DateTime`, the nearest builtin. `Time`
        and `Opaque` have none.
        """
        if self is DataType.DATETIME_TZ:
            return "DateTime"
        if self in (DataType.TIME, DataType.OPAQUE):
            return None
        return self.value


# ---------------------------------------------------------------------------
# Free-form metadata, carried as the shared `ossie.models` type
# ---------------------------------------------------------------------------

AiContext = OssieAIContext


@dataclass
class CustomExtension:
    vendor_name: str
    data: dict[str, Any]


# ---------------------------------------------------------------------------
# Ontology (concepts + relationships grouped by container)
# ---------------------------------------------------------------------------


class ConceptType(str, Enum):  # noqa: UP042
    ENTITY_TYPE = "EntityType"
    VALUE_TYPE = "ValueType"

    @classmethod
    def from_value(cls, value: str | None) -> ConceptType | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("value must be a string")
        for member in cls:
            if member.value == value:
                return member
        raise ValueError(f"Unknown concept type: {value}")


class RelationshipMultiplicity(str, Enum):  # noqa: UP042
    """Spec-level multiplicity declared on a relationship.

    Allows OneToOne or ManyToOne (ManyToMany is no longer expressible
    at the spec level — it becomes the default 'unconstrained' case).
    """

    ONE_TO_ONE = "OneToOne"
    MANY_TO_ONE = "ManyToOne"

    @classmethod
    def from_value(cls, value: str | None) -> RelationshipMultiplicity | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("value must be a string")
        normalized = value.strip().lower()
        for member in cls:
            if member.value.lower() == normalized:
                return member
        raise ValueError(f"Unknown relationship multiplicity value: {value}")


class Concept:
    """Type-like ontology node. May be an EntityType (real-world object,
    referenced via identifying relationships) or a ValueType (primitive-ish,
    transitively extending a built-in value type).
    """

    _name: str
    _type: ConceptType | None
    _description: str | None
    _builtin: bool
    _extends: list[Concept]
    _identify_by: dict[str, Relationship]
    _derived_by: list[Formula]
    _requires: list[Formula]
    _is_component: bool
    _iri: str | None
    _annotations: dict[str, Any] | None

    def __init__(
        self,
        name: str,
        type: ConceptType | None = None,
        description: str | None = None,
        builtin: bool = False,
        extends: list[Concept] | None = None,
        identify_by: dict[str, Relationship] | None = None,
        derived_by: list[Formula] | None = None,
        requires: list[Formula] | None = None,
        is_component: bool = True,
        iri: str | None = None,
        annotations: dict[str, Any] | None = None,
    ):
        self._name = name
        self._type = type
        self._description = description
        self._builtin = builtin
        self._extends = extends if extends else []
        self._identify_by = identify_by if identify_by else {}
        self._derived_by = derived_by if derived_by else []
        self._requires = requires if requires else []
        self._is_component = is_component
        self._iri = iri
        self._annotations = _copy_annotations(annotations)

    def add_require(self, require: Formula) -> None:
        self._requires.append(require)

    def add_derived_by(self, rule: Formula) -> None:
        self._derived_by.append(rule)

    def set_identify_by(self, identifiers: dict[str, Relationship]) -> None:
        self._identify_by = identifiers

    def extend(self, parent: Concept) -> None:
        self._extends.append(parent)

    @property
    def name(self) -> str:
        return self._name

    @property
    def type(self) -> ConceptType | None:
        return self._type

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def iri(self) -> str | None:
        return self._iri

    @property
    def annotations(self) -> dict[str, Any] | None:
        return _copy_annotations(self._annotations)

    @property
    def is_builtin(self) -> bool:
        return self._builtin

    # True if this concept identifies a concept component in an Ossie ontology
    @property
    def is_component(self) -> bool:
        return self._is_component

    @property
    def is_value_type(self) -> bool:
        return self._type == ConceptType.VALUE_TYPE

    @property
    def is_entity_type(self) -> bool:
        return self._type == ConceptType.ENTITY_TYPE

    @property
    def is_primitive(self) -> bool:
        return self.primitive_root is not None

    @property
    def primitive_root(self) -> Concept | None:
        """The builtin at the end of this concept's single-parent `extends`
        chain (the concept itself when it is a builtin), or None when the chain
        branches, ends without one, or cycles.
        """
        concept = self
        seen: set[Concept] = set()
        while True:
            if concept.is_builtin:
                return concept
            if len(concept._extends) != 1 or concept in seen:
                return None
            seen.add(concept)
            concept = concept._extends[0]

    @property
    def is_derived(self) -> bool:
        return bool(self._derived_by)

    @property
    def extends(self) -> list[Concept]:
        return list(self._extends)

    @property
    def identify_by(self) -> dict[str, Relationship]:
        return dict(self._identify_by)

    @property
    def identifier(self) -> Identifier | None:
        """This concept's own identifier, not inherited ones, or None."""
        relationships = tuple(self._identify_by.values())
        return Identifier(self, relationships) if relationships else None

    @property
    def derived_by(self) -> list[Formula]:
        return list(self._derived_by)

    @property
    def requires(self) -> list[Formula]:
        return list(self._requires)

    def __str__(self) -> str:
        return self._name


class Relationship:
    """A relationship grouped under its first-role concept (the container).
    In this model class we choose to store all the roles explicitly, including the first implicit role from the Ossie spec.
    """

    _name: str
    _container: Concept
    _roles: tuple[Role, ...]
    _description: str | None
    _verbalizes_raw: list[str] | None
    _verbalizations: list[RelationshipVerbalization]
    _multiplicity: RelationshipMultiplicity | None
    _derived_by: list[Formula]
    _requires: list[Formula]
    _iri: str | None
    _annotations: dict[str, Any] | None

    def __init__(
        self,
        name: str,
        container: Concept,
        relates: list[tuple[Concept, str | None]],
        description: str | None = None,
        verbalizes: list[str] | None = None,
        multiplicity: RelationshipMultiplicity | None = None,
        iri: str | None = None,
        annotations: dict[str, Any] | None = None,
        role_annotations: Sequence[dict[str, Any] | None] | None = None,
    ):
        if role_annotations is not None and len(role_annotations) != len(relates):
            raise ValueError(
                f"Relationship '{container.name}.{name}' received {len(role_annotations)} role_annotations "
                f"for {len(relates)} additional role(s)."
            )
        self._name = name
        self._container = container
        container_role = Role(self, container, 0, None)
        additional = [
            Role(
                self,
                concept,
                idx + 1,
                role_name,
                role_annotations[idx] if role_annotations is not None else None,
            )
            for idx, (concept, role_name) in enumerate(relates)
        ]
        self._roles = tuple([container_role] + additional)
        self._description = description
        self._multiplicity = multiplicity
        self._verbalizes_raw = list(verbalizes) if verbalizes else None
        self._verbalizations = parse_verbalizations(self, verbalizes)
        self._derived_by = []
        self._requires = []
        self._iri = iri
        self._annotations = _copy_annotations(annotations)

    @property
    def name(self) -> str:
        return self._name

    @property
    def full_name(self) -> str:
        return f"{self._container.name}.{self._name}"

    @property
    def container(self) -> Concept:
        return self._container

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def iri(self) -> str | None:
        return self._iri

    @property
    def annotations(self) -> dict[str, Any] | None:
        return _copy_annotations(self._annotations)

    @property
    def signature(self) -> list[Concept]:
        return [role.player for role in self._roles]

    @property
    def arity(self) -> int:
        return len(self._roles)

    @property
    def binary(self) -> bool:
        return self.arity == 2

    @property
    def unary(self) -> bool:
        return self.arity == 1

    def role(self, pos: int | Concept | str) -> Role:
        if isinstance(pos, int):
            return self._roles[pos]
        if isinstance(pos, Concept):
            for role in self._roles:
                if role.player == pos:
                    return role
        elif isinstance(pos, str):
            for role in self._roles:
                if role.name == pos:
                    return role
        raise ValueError(f"Role '{pos}' not found in relationship '{self.full_name}'")

    @property
    def roles(self) -> tuple[Role, ...]:
        return self._roles

    def set_multiplicity(self, mult: RelationshipMultiplicity) -> None:
        if self._multiplicity is not None and self._multiplicity != mult:
            raise ValueError(f"Conflicting multiplicity settings for relationship {self}: {self._multiplicity} and {mult}")
        self._multiplicity = mult

    @property
    def first_role(self) -> Role:
        return self._roles[0]

    @property
    def last_role(self) -> Role:
        return self._roles[-1]

    @property
    def verbalizations(self) -> list[RelationshipVerbalization]:
        return self._verbalizations

    @property
    def verbalizes_raw(self) -> list[str] | None:
        return self._verbalizes_raw

    @property
    def multiplicity(self) -> RelationshipMultiplicity | None:
        return self._multiplicity

    @property
    def derived_by(self) -> list[Formula]:
        return list(self._derived_by)

    @property
    def requires(self) -> list[Formula]:
        return list(self._requires)

    def add_derived_by(self, rule: Formula) -> None:
        self._derived_by.append(rule)

    def add_require(self, rule: Formula) -> None:
        self._requires.append(rule)

    def __str__(self) -> str:
        return self._name


class Role:
    _part_of: Relationship
    _player: Concept
    _name: str | None
    _sibling: Role | None
    _idx: int
    _annotations: dict[str, Any] | None

    def __init__(
        self,
        part_of: Relationship,
        player: Concept,
        idx: int,
        name: str | None = None,
        annotations: dict[str, Any] | None = None,
    ):
        self._part_of = part_of
        self._player = player
        self._idx = idx
        self._name = name
        self._sibling = None
        self._annotations = _copy_annotations(annotations)

    @property
    def player(self) -> Concept:
        return self._player

    @property
    def idx(self) -> int:
        return self._idx

    @property
    def name(self) -> str:
        return self._name or self._player.name

    @property
    def explicit_name(self) -> str | None:
        return self._name

    @property
    def annotations(self) -> dict[str, Any] | None:
        return _copy_annotations(self._annotations)

    @property
    def part_of(self) -> Relationship:
        return self._part_of

    @property
    def sibling(self) -> Role | None:
        if self._part_of.binary and not self._sibling:
            first_role, second_role = self._part_of.roles
            sibling = second_role if self == first_role else first_role
            self._sibling = sibling
        return self._sibling

    @property
    def madlib(self) -> str:
        return f"{self._player.name}:{self._name}" if self._name else self._player.name

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Role):
            return False
        # Position included: the two roles of a self-relationship differ in
        # nothing else when neither carries a name, and conflating them makes
        # `sibling` return the role itself and collapses both into one entry of
        # any set or dict keyed by Role.
        return (
            self._part_of == other._part_of
            and self._player == other._player
            and self._name == other._name
            and self._idx == other._idx
        )

    def __hash__(self) -> int:
        return hash((self._part_of, self._player, self._name, self._idx))


@dataclass(frozen=True)
class Identifier:
    """The relationships a concept's `identify_by` lists."""

    concept: Concept
    relationships: tuple[Relationship, ...]

    @property
    def compound(self) -> bool:
        return len(self.relationships) > 1


# ---------------------------------------------------------------------------
# Formula — raw expression string only.
# ---------------------------------------------------------------------------

FormulaParent = Concept | Relationship | tuple[Concept, Relationship] | None


class Formula:
    _raw_expr: str
    _parent: FormulaParent

    def __init__(self, raw_expr: str, parent: FormulaParent = None):
        self._raw_expr = raw_expr
        self._parent = parent

    @property
    def raw_expr(self) -> str:
        return self._raw_expr

    @property
    def parent(self) -> FormulaParent:
        return self._parent

    def __str__(self) -> str:
        return self._raw_expr


class FormulaFactory:
    """Base factory for ontology-level formulas (derived_by / requires on concepts and relationships).

    Subclass and override __call__ to return an enriched Formula subclass,
    e.g. one carrying an AST produced by a FormulaParser.
    """

    def __call__(self, raw_expr: str, parent: FormulaParent = None, ontology: OntologyComponent | None = None) -> Formula:
        return Formula(raw_expr=raw_expr, parent=parent)


class MappingFormulaFactory:
    """Base factory for mapping-level formulas (object / referent mapping expressions).

    Receives both the ontology and the semantic model so that name resolution
    and field-level validation can be performed against the full mapping context.

    Subclass and override __call__ to return an enriched Formula subclass.
    """

    def __call__(
        self,
        raw_expr: str,
        parent: FormulaParent = None,
        ontology: OntologyComponent | None = None,
        semantic_model: SemanticModel | None = None,
    ) -> Formula:
        return Formula(raw_expr=raw_expr, parent=parent)


# ---------------------------------------------------------------------------
# Semantic model (datasets, join paths, metrics)
# ---------------------------------------------------------------------------


@dataclass
class DialectExpression:
    dialect: str
    expression: str


# The language of the top-level `sql`, and the dialect label of that expression here.
PORTABLE_SQL = "OSSIE_SQL_2026"


@dataclass
class DialectExpressionSet:
    """Runtime equivalent of `ossie.models.OssieExpression` — the portable `sql`
    form (OSSIE_SQL_2026) and/or the same logical expression rendered in one or
    more dialects.
    """

    nonportable_dialects: list[DialectExpression] = field(default_factory=list)
    sql: str | None = None

    def by_dialect(self, dialect: str) -> DialectExpression | None:
        # OSSIE_SQL_2026 names the portable `sql`; an entry with that label is
        # opaque (apache/ossie#868).
        if dialect == PORTABLE_SQL:
            return DialectExpression(dialect=dialect, expression=self.sql) if self.sql is not None else None
        for d in self.nonportable_dialects:
            if d.dialect == dialect:
                return d
        return None

    @property
    def primary(self) -> DialectExpression | None:
        if self.sql is not None:
            return DialectExpression(dialect=PORTABLE_SQL, expression=self.sql)
        return next((entry for entry in self.nonportable_dialects if entry.dialect != PORTABLE_SQL), None)


@dataclass
class Dimension:
    is_time: bool | None = None


@dataclass
class DatasetField:
    name: str
    expression: DialectExpressionSet
    datatype: DataType | None = None
    dimension: Dimension | None = None
    label: str | None = None
    display_name: str | None = None
    description: str | None = None
    ai_context: AiContext | None = None
    extended_metadata: OssieFieldExtendedMetadata | None = None
    nonportable_extensions: list[CustomExtension] = field(default_factory=list)
    # Back-reference to the owning Dataset, wired by Dataset.__init__. Used by
    # mapping-expression rendering to reconstruct `<dataset>.<field>` strings
    # for round-trip output. Not in the spec — purely runtime metadata.
    dataset: Dataset | None = field(default=None, repr=False, compare=False)

    def __str__(self) -> str:
        return self.name


def sanitize_identifier(ref: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", ref)


class Dataset:
    _name: str
    _source: str
    _primary_key: list[str] | None
    _unique_keys: list[list[str]] | None
    _description: str | None
    _ai_context: AiContext | None
    _fields: list[DatasetField]
    _metrics: list[Metric]
    _nonportable_extensions: list[CustomExtension]
    _field_name_map: dict[str, DatasetField]

    def __init__(
        self,
        name: str,
        source: str,
        fields: list[DatasetField],
        primary_key: list[str] | None = None,
        unique_keys: list[list[str]] | None = None,
        description: str | None = None,
        ai_context: AiContext | None = None,
        nonportable_extensions: list[CustomExtension] | None = None,
        metrics: list[Metric] | None = None,
    ):
        self._name = name
        self._source = source
        self._fields = fields
        self._metrics = metrics or []
        self._primary_key = primary_key
        self._unique_keys = unique_keys
        self._description = description
        self._ai_context = ai_context
        self._nonportable_extensions = nonportable_extensions or []
        self._field_name_map = {fl.name: fl for fl in fields}
        # Wire the back-reference so each field knows its owning Dataset —
        # the mapping-expression renderer needs it to reconstruct
        # `<dataset>.<field>` strings on reverse conversion.
        for fl in fields:
            fl.dataset = self

    @property
    def name(self) -> str:
        return self._name

    @property
    def source(self) -> str:
        return self._source

    @property
    def primary_key(self) -> list[str] | None:
        return self._primary_key

    @property
    def unique_keys(self) -> list[list[str]] | None:
        return self._unique_keys

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def ai_context(self) -> AiContext | None:
        return self._ai_context

    def field(self, name: str) -> DatasetField | None:
        return self._field_name_map.get(name)

    @property
    def fields(self) -> list[DatasetField]:
        return list(self._fields)

    @property
    def nonportable_extensions(self) -> list[CustomExtension]:
        return list(self._nonportable_extensions)

    @property
    def metrics(self) -> list[Metric]:
        return list(self._metrics)

    @property
    def schema(self) -> dict[str, DataType | None]:
        return {fl.name: fl.datatype for fl in self._fields}

    def __str__(self) -> str:
        return self._name


class JoinPath:
    """Runtime equivalent of spec.JoinPath — a foreign-key style join
    between two Datasets, matching `from_columns` against `to_columns`.
    """

    _name: str
    _from_dataset: Dataset
    _to_dataset: Dataset
    _from_columns: list[DatasetField]
    _to_columns: list[DatasetField]
    _cardinality: OssieCardinality | None
    _ai_context: AiContext | None
    _nonportable_extensions: list[CustomExtension]

    def __init__(
        self,
        name: str,
        from_dataset: Dataset,
        to_dataset: Dataset,
        from_columns: list[DatasetField],
        to_columns: list[DatasetField],
        ai_context: AiContext | None = None,
        nonportable_extensions: list[CustomExtension] | None = None,
        cardinality: OssieCardinality | None = None,
    ):
        if len(from_columns) != len(to_columns):
            raise ValueError(
                f"JoinPath '{name}': from_columns/to_columns arity mismatch ({len(from_columns)} vs {len(to_columns)})"
            )
        self._name = name
        self._from_dataset = from_dataset
        self._to_dataset = to_dataset
        self._from_columns = from_columns
        self._to_columns = to_columns
        self._cardinality = cardinality
        self._ai_context = ai_context
        self._nonportable_extensions = nonportable_extensions or []

    @property
    def name(self) -> str:
        return self._name

    @property
    def from_dataset(self) -> Dataset:
        return self._from_dataset

    @property
    def to_dataset(self) -> Dataset:
        return self._to_dataset

    @property
    def from_columns(self) -> list[DatasetField]:
        return list(self._from_columns)

    @property
    def to_columns(self) -> list[DatasetField]:
        return list(self._to_columns)

    @property
    def cardinality(self) -> OssieCardinality | None:
        return self._cardinality

    @property
    def ai_context(self) -> AiContext | None:
        return self._ai_context

    @property
    def nonportable_extensions(self) -> list[CustomExtension]:
        return list(self._nonportable_extensions)

    def __str__(self) -> str:
        return self._name


class Metric:
    """Metric scoped to a dataset or its semantic model."""

    _name: str
    _expression: DialectExpressionSet
    _description: str | None
    _ai_context: AiContext | None
    _nonportable_extensions: list[CustomExtension]
    _datatype: DataType | None
    _display_name: str | None
    _extended_metadata: OssieMetricExtendedMetadata | None

    def __init__(
        self,
        name: str,
        expression: DialectExpressionSet,
        description: str | None = None,
        ai_context: AiContext | None = None,
        nonportable_extensions: list[CustomExtension] | None = None,
        datatype: DataType | None = None,
        display_name: str | None = None,
        extended_metadata: OssieMetricExtendedMetadata | None = None,
    ):
        self._name = name
        self._expression = expression
        self._description = description
        self._ai_context = ai_context
        self._nonportable_extensions = nonportable_extensions or []
        self._datatype = datatype
        self._display_name = display_name
        self._extended_metadata = extended_metadata

    @property
    def name(self) -> str:
        return self._name

    @property
    def expression(self) -> DialectExpressionSet:
        return self._expression

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def datatype(self) -> DataType | None:
        return self._datatype

    @property
    def display_name(self) -> str | None:
        return self._display_name

    @property
    def extended_metadata(self) -> OssieMetricExtendedMetadata | None:
        return self._extended_metadata

    @property
    def ai_context(self) -> AiContext | None:
        return self._ai_context

    @property
    def nonportable_extensions(self) -> list[CustomExtension]:
        return list(self._nonportable_extensions)


class SemanticModel:
    """Versioned core semantic model bound by an OntologyMapping."""

    _version: OssieVersion
    _name: str
    _description: str | None
    _ai_context: AiContext | None
    _datasets: list[Dataset]
    _join_paths: list[JoinPath]
    _metrics: list[Metric]
    _nonportable_extensions: list[CustomExtension]
    _dataset_name_map: dict[str, Dataset]
    _join_path_name_map: dict[str, JoinPath]
    _metric_name_map: dict[str, Metric]

    def __init__(
        self,
        name: str,
        description: str | None = None,
        ai_context: AiContext | None = None,
        nonportable_extensions: list[CustomExtension] | None = None,
        version: OssieVersion = "0.3.0.dev0",
    ):
        # Checked at runtime too: callers outside a type checker pass any string.
        (supported,) = get_args(OssieVersion)
        if version != supported:
            raise ValueError(f"Unsupported semantic model version {version!r}; expected {supported!r}")
        self._version = version
        self._name = name
        self._description = description
        self._ai_context = ai_context
        self._datasets = []
        self._join_paths = []
        self._metrics = []
        self._nonportable_extensions = nonportable_extensions or []
        self._dataset_name_map = {}
        self._join_path_name_map = {}
        self._metric_name_map = {}

    @property
    def version(self) -> OssieVersion:
        return self._version

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def ai_context(self) -> AiContext | None:
        return self._ai_context

    @property
    def datasets(self) -> list[Dataset]:
        return list(self._datasets)

    @property
    def join_paths(self) -> list[JoinPath]:
        return list(self._join_paths)

    @property
    def metrics(self) -> list[Metric]:
        return list(self._metrics)

    @property
    def nonportable_extensions(self) -> list[CustomExtension]:
        return list(self._nonportable_extensions)

    def add_dataset(self, dataset: Dataset) -> None:
        if dataset.name in self._dataset_name_map:
            raise ValueError(f"Dataset '{dataset.name}' already exists in logical model '{self._name}'")
        self._datasets.append(dataset)
        self._dataset_name_map[dataset.name] = dataset

    def add_join_path(self, join_path: JoinPath) -> None:
        if join_path.name in self._join_path_name_map:
            raise ValueError(f"JoinPath '{join_path.name}' already exists in logical model '{self._name}'")
        self._join_paths.append(join_path)
        self._join_path_name_map[join_path.name] = join_path

    def add_metric(self, metric: Metric) -> None:
        if metric.name in self._metric_name_map:
            raise ValueError(f"Metric '{metric.name}' already exists in logical model '{self._name}'")
        self._metrics.append(metric)
        self._metric_name_map[metric.name] = metric

    def lookup_dataset(self, name: str) -> Dataset | None:
        return self._dataset_name_map.get(name)

    def lookup_join_path(self, name: str) -> JoinPath | None:
        return self._join_path_name_map.get(name)

    def lookup_metric(self, name: str) -> Metric | None:
        return self._metric_name_map.get(name)


# ---------------------------------------------------------------------------
# Ontology mapping (tree-shaped)
# ---------------------------------------------------------------------------


QuotedReference = Literal["bare", "qualified"]


@dataclass
class ObjectMapping:
    """Maps to objects of some concept — either a direct `expression` (value
    types / simple-id entities) or `referent_mappings` (compound id). XOR —
    never both.

    `expression` carries the *parsed* mapping expression: a `DatasetField`
    when it resolves to a single field reference, or a `Formula` for richer
    expressions. The forward converter parses the spec's raw string and the
    reverse converter reconstructs it — storing the parsed form rather than the
    raw string lets callers introspect the mapping target.
    """

    concept: Concept | None = None
    expression: DatasetField | Formula | None = None
    referent_mappings: list[ReferentMapping] | None = None
    # Quoting belongs to this reference. The same field can also be used unquoted.
    quoted_reference: QuotedReference | None = field(default=None, kw_only=True, repr=False, compare=False)

    def __post_init__(self) -> None:
        has_expr = self.expression is not None
        has_refs = self.referent_mappings is not None
        if has_expr and has_refs:
            raise ValueError("ObjectMapping must not have both expression and referent_mappings")
        if not has_expr and not has_refs:
            raise ValueError("ObjectMapping must have either expression or referent_mappings")


@dataclass
class ReferentMapping:
    """Locates an entity object by walking one of its identifying relationships.

    `expression`, like ObjectMapping's, is the parsed result — a `DatasetField`
    for simple references or a `Formula` for richer expressions. Nested
    `referent_mappings` descend into compound identifiers.
    """

    relationship: Relationship
    expression: DatasetField | Formula | None = None
    referent_mappings: list[ReferentMapping] | None = None
    # Quoting belongs to this reference. The same field can also be used unquoted.
    quoted_reference: QuotedReference | None = field(default=None, kw_only=True, repr=False, compare=False)

    def __post_init__(self) -> None:
        has_expr = self.expression is not None
        has_refs = self.referent_mappings is not None
        if has_expr and has_refs:
            raise ValueError("ReferentMapping must not have both expression and referent_mappings")
        if not has_expr and not has_refs:
            raise ValueError("ReferentMapping must have either expression or referent_mappings")


@dataclass
class LinkMapping:
    """A node in the link-mapping tree. The arity of `relationship` equals the
    node's depth (top-level = unary, depth 2 = binary, ...). `children` extend
    the mapped tuple by one role each, sharing this node's `object_mapping`.
    """

    object_mapping: ObjectMapping
    relationship: Relationship | None = None
    children: list[LinkMapping] | None = None


@dataclass
class ConceptMapping:
    """Mappings that populate one concept and the relationships under it."""

    concept: Concept
    object_mappings: list[ObjectMapping] = field(default_factory=list)
    link_mappings: list[LinkMapping] = field(default_factory=list)


class OntologyMapping:
    """Binds a logical model to an ontology and declares how its fields
    populate the ontology's concepts and relationships.
    """

    _name: str
    _description: str | None
    _ontology: OntologyComponent
    _semantic_model: SemanticModel
    _concept_mappings: list[ConceptMapping]
    _nonportable_extensions: list[CustomExtension]
    _version: str | None
    _ontology_iri: str | None
    _semantic_model_iri: str | None

    def __init__(
        self,
        name: str,
        ontology: OntologyComponent,
        semantic_model: SemanticModel,
        description: str | None = None,
        nonportable_extensions: list[CustomExtension] | None = None,
        version: str | None = None,
        ontology_iri: str | None = None,
        semantic_model_iri: str | None = None,
    ):
        self._name = name
        self._description = description
        self._ontology = ontology
        self._semantic_model = semantic_model
        self._concept_mappings = []
        self._nonportable_extensions = list(nonportable_extensions) if nonportable_extensions else []
        self._version = version
        self._ontology_iri = ontology_iri
        self._semantic_model_iri = semantic_model_iri

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def ontology(self) -> OntologyComponent:
        return self._ontology

    @property
    def semantic_model(self) -> SemanticModel:
        return self._semantic_model

    @property
    def concept_mappings(self) -> list[ConceptMapping]:
        return list(self._concept_mappings)

    @property
    def nonportable_extensions(self) -> list[CustomExtension]:
        return list(self._nonportable_extensions)

    @property
    def version(self) -> str | None:
        return self._version

    @property
    def ontology_iri(self) -> str | None:
        return self._ontology_iri

    @property
    def semantic_model_iri(self) -> str | None:
        return self._semantic_model_iri

    def add_concept_mapping(self, cm: ConceptMapping) -> None:
        self._concept_mappings.append(cm)


# ---------------------------------------------------------------------------
# Observer protocol + Ontology component (mirrors OntologyComponent in spec)
# ---------------------------------------------------------------------------


class OntologyObserver(Protocol):
    """Structural interface for objects that want to be notified when concepts
    or requires are added to an OntologyComponent.  Implement both methods
    and pass an instance to OntologyComponent.register().
    """

    def on_concept_added(self, concept: Concept) -> None: ...

    def on_require_added(self, require: Formula) -> None: ...


class OntologyComponent:
    """Structural container for concepts, relationships, constraints, and rules.
    Document-level metadata (name, description, ai_context) lives on OssieOntology.
    """

    _concepts: list[Concept]
    _relationships: list[Relationship]
    _requires: list[Formula]
    _concept_name_map: dict[str, Concept]
    _relationship_name_map: dict[str, Relationship]
    _observers: list[OntologyObserver]

    def __init__(self):
        self._concepts = []
        self._relationships = []
        self._requires = []
        self._concept_name_map = {}
        self._relationship_name_map = {}
        self._observers = []

    def register(self, observer: OntologyObserver) -> None:
        self._observers.append(observer)
        for concept in self._concepts:
            observer.on_concept_added(concept)
        for require in self._requires:
            observer.on_require_added(require)

    def add_concept(self, concept: Concept) -> None:
        if concept.name in self._concept_name_map:
            raise ValueError(f"Concept '{concept.name}' already exists in the ontology")
        self._concepts.append(concept)
        self._concept_name_map[concept.name] = concept
        for obs in self._observers:
            obs.on_concept_added(concept)

    def add_relationship(self, relationship: Relationship) -> None:
        full_name = relationship.full_name
        if full_name in self._relationship_name_map:
            raise ValueError(f"Relationship '{full_name}' already exists in the ontology")
        self._relationships.append(relationship)
        self._relationship_name_map[full_name] = relationship

    def add_require(self, require: Formula) -> None:
        self._requires.append(require)
        for obs in self._observers:
            obs.on_require_added(require)

    def concepts(self, exclude_builtin: bool = False) -> list[Concept]:
        if exclude_builtin:
            return [c for c in self._concepts if not c.is_builtin]
        return list(self._concepts)

    @property
    def relationships(self) -> list[Relationship]:
        return list(self._relationships)

    @property
    def requires(self) -> list[Formula]:
        return list(self._requires)

    def lookup_concept(self, name: str | None) -> Concept | None:
        """The concept called *name*, or None. Adds nothing.

        Use `ensure_builtin_concept` where a builtin should be created on
        demand: this one answers "is that name taken?", and callers rely on it
        for exactly that.
        """
        if not name:
            return None
        return self._concept_name_map.get(name)

    def ensure_builtin_concept(self, name: str | None) -> Concept | None:
        """The concept called *name*, creating it if *name* is a builtin.

        The mutating half of what `lookup_concept` used to do. Builtins are
        declared nowhere, so a model that first mentions `String` in a role or a
        field type gets it added here, on demand.
        """
        existing = self.lookup_concept(name)
        if existing is not None:
            return existing
        if name in BUILTIN_CONCEPTS:
            concept = Concept(name=name, builtin=True, is_component=False)
            self.add_concept(concept)
            return concept
        return None

    def lookup_unique_relationship(self, concept: Concept, name: str) -> Relationship | None:
        """Return the declaration a local name selects under every parent ordering."""
        match = None
        pending = [concept]
        seen: set[Concept] = set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            candidate = self._relationship_name_map.get(f"{current.name}.{name}")
            if candidate is None:
                pending.extend(current.extends)
            elif match is not None and candidate is not match:
                return None
            else:
                # A declaration hides its own ancestors. Two branches may
                # still lead to this same declaration through a diamond.
                match = candidate
        return match

    def lookup_concept_relationship(self, concept: Concept, name: str) -> Relationship | None:
        # Preserve literal-name lookup across the entire hierarchy before
        # interpreting a name as a qualified relationship reference.
        rel = self._lookup_literal_relationship(concept, name)
        if rel is not None:
            return rel

        rel = self._relationship_name_map.get(name)
        if rel is not None and self._relationship_in_scope(concept, rel.container):
            return rel

        return None

    def lookup_mapping_relationship(self, concept: Concept, name: str) -> Relationship | None:
        """Resolve a link or referent mapping, preserving literal and direct matches."""
        rel = self.lookup_concept_relationship(concept, name)
        if rel is not None or name.count(".") != 1:
            return rel

        # A qualifier can name a concept that inherits the relationship.
        # Start there so a descendant's override cannot change the binding.
        qualifier, local_name = name.split(".")
        owner = self.lookup_concept(qualifier)
        if owner is None or not self._relationship_in_scope(concept, owner):
            return None
        return self._lookup_literal_relationship(owner, local_name)

    def _lookup_literal_relationship(self, concept: Concept, name: str) -> Relationship | None:
        rel = self._relationship_name_map.get(f"{concept.name}.{name}")
        if rel is not None:
            return rel

        for ext in concept.extends:
            rel = self._lookup_literal_relationship(ext, name)
            if rel is not None:
                return rel

        return None

    def _relationship_in_scope(self, concept: Concept, container: Concept) -> bool:
        if concept is container:
            return True

        return any(self._relationship_in_scope(ext, container) for ext in concept.extends)


# ---------------------------------------------------------------------------
# Root semantic model (per ossie.models.OssieOntologyModel)
# ---------------------------------------------------------------------------


class OssieOntology:
    _name: str
    _description: str | None
    _ai_context: AiContext | None
    _version: str | None
    _ontology: OntologyComponent
    _ontology_mappings: list[OntologyMapping]
    _ontology_mapping_index: dict[str, OntologyMapping]
    _prefixes: dict[str, str]
    _annotations: dict[str, Any] | None

    def __init__(
        self,
        name: str,
        ontology: OntologyComponent,
        description: str | None = None,
        ai_context: AiContext | None = None,
        version: str | None = None,
        prefixes: dict[str, str] | None = None,
        annotations: dict[str, Any] | None = None,
    ):
        self._name = name
        self._description = description
        self._ai_context = ai_context
        self._version = version
        self._ontology = ontology
        self._ontology_mappings = []
        self._ontology_mapping_index = {}
        self._prefixes = dict(prefixes) if prefixes else {}
        self._annotations = _copy_annotations(annotations)

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str | None:
        return self._description

    @property
    def ai_context(self) -> AiContext | None:
        return self._ai_context

    @property
    def version(self) -> str | None:
        return self._version

    @property
    def ontology(self) -> OntologyComponent:
        return self._ontology

    def add_ontology_mapping(self, mapping: OntologyMapping) -> None:
        if mapping.name in self._ontology_mapping_index:
            raise ValueError(f"OntologyMapping '{mapping.name}' already exists in model")
        self._ontology_mappings.append(mapping)
        self._ontology_mapping_index[mapping.name] = mapping

    @property
    def ontology_mappings(self) -> list[OntologyMapping]:
        return list(self._ontology_mappings)

    @property
    def prefixes(self) -> dict[str, str]:
        """Namespace prefixes the document's QName `iri` values resolve against."""
        return dict(self._prefixes)

    @property
    def annotations(self) -> dict[str, Any] | None:
        return _copy_annotations(self._annotations)


# ---------------------------------------------------------------------------
# Verbalization parser (handles a list of verbalization patterns)
# ---------------------------------------------------------------------------


@dataclass
class Verbalization:
    text: str


@dataclass
class RelationshipVerbalization(Verbalization):
    roles: list[VerbalizationRole]


@dataclass
class VerbalizationRole:
    concept: Concept
    name: str | None = None
    preceding_text: str | None = None
    prefix: str | None = None
    following_text: str | None = None
    postfix: str | None = None

    def verbalization_name(self) -> str:
        return f"{{{self.concept.name}:{self.name}}}" if self.name else f"{{{self.concept.name}}}"


_CONCEPT_TOKEN_RE = re.compile(r"\{([^:}]+?)(?::([^}]+))?\}")


def parse_verbalizations(relationship: Relationship, verbalizations: list[str] | None) -> list[RelationshipVerbalization]:
    if not verbalizations:
        return [_build_verbalization(relationship)]
    return [_parse_verbalization(relationship, v) for v in verbalizations]


def _build_verbalization(relationship: Relationship) -> RelationshipVerbalization:
    roles: list[VerbalizationRole] = []
    parts: list[str] = []
    for role in relationship.roles:
        vr = VerbalizationRole(concept=role.player, name=role.explicit_name)
        roles.append(vr)
        parts.append(vr.verbalization_name())
    if relationship.unary:
        return RelationshipVerbalization(text=f"{relationship.name} {parts[0]}", roles=roles)
    return RelationshipVerbalization(text=" has ".join(parts), roles=roles)


def _parse_verbalization(relationship: Relationship, verbalization: str) -> RelationshipVerbalization:
    """
    Parse a verbalization string into an ordered list of :class:`VerbalizationRole` objects.

    Tokens are matched to the relationship's roles by concept name (and role name
    when given), so a reading may list the roles in any order; the returned roles
    follow the reading order. Each role must appear exactly once. When a concept
    plays several unnamed roles, its tokens take those roles in declared order.

    Format example:

        'every chain- super {Store} reports returns of {Item} big -box for average- {Amount:amt}'

    The string may contain any number of ``{Concept}`` / ``{Concept:roleName}`` tokens.
    Text between tokens is split uniformly by :func:`_split_segment` into
    ``(postfix, middle, prefix)`` and assigned to the adjacent roles:

    +-----------+------------------------+------------------------------+----------------------+
    | position  | postfix                | middle                       | prefix               |
    +===========+========================+==============================+======================+
    | segment 0 | *ignored*              | → roles[0].preceding_text    | → roles[0].prefix    |
    +-----------+------------------------+------------------------------+----------------------+
    | segment i | → roles[i-1].postfix   | → roles[i-1].following_text  | → roles[i].prefix    |
    +-----------+------------------------+------------------------------+----------------------+
    | last seg  | → roles[-1].postfix    | → roles[-1].following_text   | *ignored*            |
    +-----------+------------------------+------------------------------+----------------------+
    """
    tokens = list(_CONCEPT_TOKEN_RE.finditer(verbalization))
    if len(tokens) != relationship.arity:
        raise ValueError(
            f"Number of roles in verbalization '{verbalization}' for relationship "
            f"{relationship.full_name} doesn't match its arity ({relationship.arity})"
        )
    segments: list[str] = []
    roles: list[VerbalizationRole] = []
    used: set[int] = set()
    prev_end = 0
    for m in tokens:
        segments.append(verbalization[prev_end : m.start()].strip())
        verb_concept_name = m.group(1).strip()
        verb_role_name = m.group(2).strip() if m.group(2) else None
        matches = [
            role for role in relationship.roles if role.player.name == verb_concept_name and role.explicit_name == verb_role_name
        ]
        if not matches:
            declared = ", ".join(
                VerbalizationRole(concept=r.player, name=r.explicit_name).verbalization_name() for r in relationship.roles
            )
            raise ValueError(
                f"No role of relationship {relationship.full_name} ({declared}) "
                f"matches verbalization role '{m.group(0)}' in '{verbalization}'"
            )
        # Match by concept (and role name) so readings may list roles in any order.
        # When several roles still match (e.g. a ring without role names), take the
        # first unused one, which keeps them in declared order.
        role = next((r for r in matches if r.idx not in used), None)
        if role is None:
            # If the same concept still has an unused role under another name, the
            # token most likely just lacks that role name, so point the author to it.
            unused = [
                VerbalizationRole(concept=r.player, name=r.explicit_name).verbalization_name()
                for r in relationship.roles
                if r.player.name == verb_concept_name and r.idx not in used
            ]
            hint = f"; did you mean {' or '.join(repr(u) for u in unused)}?" if unused else ""
            raise ValueError(
                f"Verbalization '{verbalization}' uses role '{m.group(0)}' more than once "
                f"for relationship {relationship.full_name}{hint}"
            )
        used.add(role.idx)
        roles.append(VerbalizationRole(concept=role.player, name=verb_role_name))
        prev_end = m.end()
    segments.append(verbalization[prev_end:].strip())
    for i, seg in enumerate(segments):
        if not seg:
            continue
        postfix, middle, prefix = _split_segment(seg)
        if i == 0:
            roles[0].preceding_text = middle
            roles[0].prefix = prefix
        elif i == len(tokens):
            roles[-1].postfix = postfix
            roles[-1].following_text = middle
        else:
            roles[i - 1].postfix = postfix
            roles[i - 1].following_text = middle
            roles[i].prefix = prefix
    return RelationshipVerbalization(text=verbalization, roles=roles)


def _split_segment(segment: str) -> tuple[str | None, str | None, str | None]:
    """Split a text segment into ``(postfix, middle, prefix)`` using the dash
    conventions (dashes are stripped from the returned text):

    - **postfix** — text glued to the *preceding* concept. A leading-dash word
      (e.g. ``-box``) marks the segment's opening run as a postfix: the first
      word plus any following dash-prefixed words (so ``"big -box"`` -> ``"big box"``).
    - **prefix** — text glued to the *following* concept. A trailing-dash word
      (e.g. ``chain-``) marks the start of the closing run (so ``"chain- super"``
      -> ``"chain super"``).
    - **middle** — the free text left between the postfix and prefix runs.

    See tests/test_verbalization_parsing.py for the full set of expected splits.
    """
    words = segment.split()
    if not words:
        return None, None, None

    # Postfix run: first word plus any following dash-prefixed words, but only
    # when the segment actually contains a leading-dash marker somewhere.
    postfix_end = 0
    if any(w.startswith("-") for w in words):
        postfix_end = 1
        while postfix_end < len(words) and words[postfix_end].startswith("-"):
            postfix_end += 1

    # Prefix run: begins at the first trailing-dash word (after the postfix run)
    # and extends to the end of the segment.
    prefix_start = len(words)
    for i in range(postfix_end, len(words)):
        if words[i].endswith("-"):
            prefix_start = i
            break

    postfix = " ".join(w.lstrip("-") for w in words[:postfix_end]) if postfix_end > 0 else None
    prefix = " ".join(w.rstrip("-") for w in words[prefix_start:]) if prefix_start < len(words) else None
    middle = " ".join(words[postfix_end:prefix_start]) if postfix_end < prefix_start else None

    return postfix, middle, prefix
