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

import json
import math
import re
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any, Literal, Self, TypeVar

import simplejson
import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StrictBool,
    TypeAdapter,
    ValidationInfo,
    model_serializer,
    model_validator,
)

from ossie._loading import UniqueKeyLoader, unique_json_object

_AI_CONTEXT_FIELDS = frozenset({"instructions", "synonyms", "examples"})
_AI_CONTEXT_EXTRAS = TypeAdapter(dict[str, Any])
_JSON_VALUE = TypeAdapter(Any)

#: Paths listed in a diagnostic before the rest are counted instead.
_MAX_REPORTED = 20

# Each reads as a whole clause, so one can be followed by the paths it applies to.
_NULL = "property set to null, which the schema does not allow; omit it instead"
_NON_FINITE = "property holds a number JSON cannot represent, so it cannot round-trip"
_NOT_JSON = "property holds a value JSON cannot represent, so it cannot round-trip"
_NOT_STRING_KEY = "mapping key is not a string, which JSON cannot represent"

_JSON_TYPES = (bool, int, float, Decimal, str, dict, list)
# Properties whose value is an open object of arbitrary JSON.
_JSON_OBJECTS = frozenset({"data", "annotations"})


def _contains_decimal(value: Any, active: set[int] | None = None) -> bool:
    """Return whether a value contains a ``Decimal``."""
    if isinstance(value, Decimal):
        return True
    if not isinstance(value, (dict, list, tuple, set, frozenset)):
        return False
    active = active if active is not None else set()
    if id(value) in active:
        raise _cyclic("")
    active.add(id(value))
    items = value.values() if isinstance(value, dict) else value
    try:
        return any(_contains_decimal(item, active) for item in items)
    finally:
        active.remove(id(value))


def _json_key(key: Any) -> str:
    """Apply Pydantic's existing JSON-key conversion to a free-form mapping key."""
    return next(iter(json.loads(_JSON_VALUE.dump_json({key: None}))))


def _json_ready(value: Any) -> Any:
    """Convert free-form values for ``simplejson`` while retaining ``Decimal``."""
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {(key if isinstance(key, str) else _json_key(key)): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_ready(item) for item in value]
    if isinstance(value, Enum):
        return _json_ready(value.value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return _json_ready(_JSON_VALUE.dump_python(value, mode="json"))


def _parse_decimal_float(value: str) -> float | Decimal:
    """Keep a float when it round-trips exactly, otherwise retain its decimal value."""
    try:
        decimal = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("number outside the supported decimal range") from exc
    if not decimal.is_finite():  # InvalidOperation may be untrapped in the caller's context.
        raise ValueError("number outside the supported decimal range")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return decimal
    if math.isfinite(number) and Decimal(repr(number)) == decimal:
        return number
    return decimal


def _cyclic(path: str) -> ValueError:
    return ValueError(
        f"document contains a cyclic alias at {path or 'the root'}, which cannot be represented as an Ossie document"
    )


def _invalid_below(
    node: Any,
    path: str,
    active: tuple[int, ...],
    walked: set[tuple[int, bool, bool, bool]],
    free_form: bool,
    ai_context: bool,
    extension_data: bool,
) -> list[tuple[str, str]]:
    """Paths below `node` holding a value an Ossie document cannot carry.

    A null is one, because no property in `ossie-schema.json` is nullable. So is a
    non-finite number: `yaml.safe_load` reads `.nan` and `.inf`, and `json.loads`
    accepts the non-standard `NaN`, `Infinity` and `-Infinity`, none of which JSON can
    express -- a `NaN` reaching `to_ossie_json` comes back out as `null`.

    A non-JSON value (such as a YAML date, timestamp, set, bytes, or
    ``!!omap``/``!!pairs`` tuple) or a non-string mapping key is rejected everywhere
    except in free-form ``ai_context`` extras, which pass it through. In a typed field,
    Pydantic would otherwise coerce it: it decodes bytes into a string and turns an
    unordered set into a list. The value is reported with its Python type, because an
    unquoted date looks like a string in the source.

    `free_form` marks where a null is legal: an ``ai_context`` extra, since its object
    form sets `additionalProperties: true`, and the values under
    ``nonportable_extensions`` ``data`` and an ontology's ``annotations``. A non-finite
    number is rejected there too, since it still cannot be serialized.

    `extension_data` marks the values under ``data`` and ``annotations``. Those objects
    hold arbitrary JSON, so unlike an ``ai_context`` extra they reject a non-JSON value.

    `active` holds the containers on the current branch, so a self-reference raises
    while an anchor reused on a sibling branch still walks. `walked` holds containers
    already covered: one reached again through another alias is not reported twice,
    because an anchor is one property in the source, and because a chain of anchors
    shaped `[*previous, *previous]` expands to 2^n copies of the anchored subtree.
    """
    if isinstance(node, float) and not math.isfinite(node):
        return [(path or "the root", _NON_FINITE)]
    if isinstance(node, Decimal) and not node.is_finite():
        return [(path or "the root", _NON_FINITE)]
    # Pydantic would decode !!binary into a string or turn an unordered
    # !!set into a list. Only free-form ai_context extras allow YAML types.
    require_json = extension_data or not free_form
    if require_json and node is not None and not isinstance(node, _JSON_TYPES):
        return [(f"{path or 'the root'} ({type(node).__name__})", _NOT_JSON)]
    if not isinstance(node, (dict, list)):
        return []
    if id(node) in active:
        raise _cyclic(path)
    seen = (id(node), free_form, ai_context, extension_data)
    if seen in walked:
        return []
    walked.add(seen)
    inner = (*active, id(node))
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if require_json and not isinstance(key, str):
                where = f"{path}[{key!r}]" if path else repr(key)
                found.append((where, _NOT_STRING_KEY))
            else:
                where = f"{path}.{key}" if path else str(key)
            legal_null = free_form or (ai_context and key not in _AI_CONTEXT_FIELDS)
            if value is None:
                if not legal_null:
                    found.append((where, _NULL))
            else:
                # Null is legal inside nonportable_extensions data. The data
                # property itself stays required; only values under that object
                # may be null. A non-finite number is still rejected. A YAML
                # date, set, or bytes value is allowed only under ai_context
                # extras. Nested extras reset ai_context, so the first turn-on
                # also requires not free_form. An ontology's annotations hold
                # any JSON too, so they follow the same rules.
                found += _invalid_below(
                    value,
                    where,
                    inner,
                    walked,
                    legal_null or key in _JSON_OBJECTS,
                    key == "ai_context",
                    extension_data or (not free_form and not ai_context and key in _JSON_OBJECTS),
                )
    else:
        for index, item in enumerate(node):
            found += _invalid_below(
                item,
                f"{path}[{index}]",
                inner,
                walked,
                free_form,
                False,
                extension_data,
            )
    return found


def _listed(paths: list[str]) -> str:
    """Join paths for a diagnostic.

    A document may hold many; list enough to act on and count the rest.
    """
    listed = ", ".join(paths[:_MAX_REPORTED])
    if len(paths) > _MAX_REPORTED:
        listed += f", and {len(paths) - _MAX_REPORTED} more"
    return listed


def _invalid_properties(node: Any) -> list[tuple[str, str]]:
    """Return every property holding a value an Ossie document cannot carry.

    Raises `ValueError` if the document holds a cyclic alias.
    """
    return _invalid_below(node, "", (), set(), False, False, False)


class OssieDialect(str, Enum):  # noqa: UP042
    """Well-known dialect values.

    The field accepts any string; see `extensions/nonportable_dialects.md`.
    """

    ANSI_SQL = "ANSI_SQL"
    SNOWFLAKE = "SNOWFLAKE"
    MDX = "MDX"
    MAQL = "MAQL"
    TABLEAU = "TABLEAU"
    DATABRICKS = "DATABRICKS"
    BIGQUERY = "BIGQUERY"
    SIGMA = "SIGMA"
    THOUGHTSPOT = "THOUGHTSPOT"
    DAX = "DAX"
    HOLISTICS_AQL = "HOLISTICS_AQL"
    SPARQL = "SPARQL"
    TRINO = "TRINO"
    CLICKHOUSE = "CLICKHOUSE"
    POSTGRES = "POSTGRES"
    REDSHIFT = "REDSHIFT"
    PYICEBERG = "PYICEBERG"
    OMNI = "OMNI"
    DUCKDB = "DUCKDB"
    QLIK_EXPRESSION = "QLIK_EXPRESSION"


class OssieDataType(str, Enum):  # noqa: UP042
    """Portable logical data types for fields and metric results."""

    STRING = "String"
    INTEGER = "Integer"
    DECIMAL = "Decimal"
    FLOAT = "Float"
    BOOLEAN = "Boolean"
    DATE = "Date"
    TIME = "Time"
    DATE_TIME = "DateTime"
    DATE_TIME_TZ = "DateTimeTz"
    OPAQUE = "Opaque"


_TEMPORAL_DATA_TYPES = frozenset(
    {
        OssieDataType.DATE,
        OssieDataType.TIME,
        OssieDataType.DATE_TIME,
        OssieDataType.DATE_TIME_TZ,
    }
)


class OssieCardinality(str, Enum):  # noqa: UP042
    """Relationship cardinality, from `from` to `to`; absent means `MANY_TO_ONE`."""

    MANY_TO_ONE = "ManyToOne"
    ONE_TO_ONE = "OneToOne"
    ONE_TO_MANY = "OneToMany"


class OssieVendor(str, Enum):  # noqa: UP042
    """Well-known vendor values.

    The field accepts any string; see `extensions/vendors.md`.
    """

    SNOWFLAKE = "SNOWFLAKE"
    SALESFORCE = "SALESFORCE"
    DBT = "DBT"
    DATABRICKS = "DATABRICKS"
    GOODDATA = "GOODDATA"
    SEMANTIDO = "SEMANTIDO"
    HONEYDEW = "HONEYDEW"
    WISDOM = "WISDOM"
    POWER_BI = "POWER_BI"
    SIGMA = "SIGMA"
    THOUGHTSPOT = "THOUGHTSPOT"
    HEX = "HEX"
    ATACCAMA = "ATACCAMA"
    OMNI = "OMNI"
    PRECISELY = "PRECISELY"
    GASP = "GASP"
    CARTO = "CARTO"
    DRIZZLE_CUBE = "DRIZZLE_CUBE"
    ELASTICORE = "ELASTICORE"
    RILL = "RILL"
    QLIK = "QLIK"


class OssieDesiredDirection(str, Enum):  # noqa: UP042
    """KPI polarity: whether a higher value of a metric is a better outcome."""

    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"
    NEUTRAL = "neutral"


class OssieDefaultAggregation(str, Enum):  # noqa: UP042
    """Aggregation a consumer should suggest for a field.

    ``NONE`` means do not aggregate implicitly; leaving the property unset means
    no preference. ``STDDEV`` and ``VARIANCE`` are the sample statistics.
    """

    SUM = "sum"
    AVG = "avg"
    MIN = "min"
    MAX = "max"
    COUNT = "count"
    COUNT_DISTINCT = "count_distinct"
    MEDIAN = "median"
    STDDEV = "stddev"
    VARIANCE = "variance"
    NONE = "none"


class OssieTimeGranularity(str, Enum):  # noqa: UP042
    """Time bucket a consumer should suggest for a temporal field.

    ``AUTO`` means the consumer picks the bucket from the query's time range;
    leaving the property unset means no preference.
    """

    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"
    AUTO = "auto"


class OssieAIContextObject(BaseModel):
    """Structured AI context; free-form extras retain null values when serialized."""

    model_config = ConfigDict(frozen=True, extra="allow")

    instructions: str | None = None
    synonyms: tuple[str, ...] | None = None
    examples: tuple[str, ...] | None = None

    @model_serializer(mode="wrap")
    def _serialize_context(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo):
        data = handler(self)
        if info.exclude_none and self.model_extra:
            # Null extras are valid data, unlike omitted optional model fields.
            # Let Pydantic apply include/exclude so an excluded key stays excluded.
            null_extras = {key: value for key, value in self.model_extra.items() if value is None}
            data.update(_AI_CONTEXT_EXTRAS.dump_python(null_extras, include=info.include, exclude=info.exclude))
        return data


OssieAIContext = str | OssieAIContextObject


class OssieNonportableExtension(BaseModel):
    """Vendor-specific metadata as a structured object with vendor-defined keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vendor_name: str = Field(min_length=1)
    data: dict[str, Any]


class OssieDialectExpression(BaseModel):
    """Expression in a specific dialect."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Free-form; see OssieDialect for the well-known values.
    dialect: str = Field(min_length=1)
    expression: str = Field(min_length=1)


class OssieExpression(BaseModel):
    """Expression definition with multi-dialect support."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Primary, portable expression written in OSSIE_SQL_2026.
    sql: str | None = Field(default=None, min_length=1)
    nonportable_dialects: list[OssieDialectExpression] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _require_sql_or_nonportable_dialects(self) -> OssieExpression:
        if self.sql is None and not self.nonportable_dialects:
            raise ValueError("expression requires at least one of 'sql' or 'nonportable_dialects'")
        return self


class OssieDimension(BaseModel):
    """Dimension metadata on a field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The schema types this `boolean`, which admits only true and false. A plain
    # `bool` would let pydantic's lax mode accept "yes", "1", 1 or 1.0 and store a
    # real boolean, so input the schema forbids is silently rewritten into output it
    # allows, and the mistake is never reported.
    is_time: StrictBool | None = None


class OssieFieldExtendedMetadata(BaseModel):
    """Field metadata that does not change query results."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    default_aggregation: OssieDefaultAggregation | None = None
    default_time_granularity: OssieTimeGranularity | None = None
    # StrictBool for the reason given on OssieDimension.is_time.
    hidden: StrictBool | None = None
    group_labels: list[str] | None = None


class OssieMetricExtendedMetadata(BaseModel):
    """Metric metadata that does not change query results."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    desired_direction: OssieDesiredDirection | None = None
    hidden: StrictBool | None = None
    group_labels: list[str] | None = None


class OssieField(BaseModel):
    """Row-level attribute for grouping, filtering, and metric expressions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1)
    expression: OssieExpression
    dimension: OssieDimension | None = None
    label: str | None = None
    display_name: str | None = None
    description: str | None = None
    datatype: OssieDataType | None = None
    ai_context: OssieAIContext | None = None
    extended_metadata: OssieFieldExtendedMetadata | None = None
    nonportable_extensions: list[OssieNonportableExtension] | None = None

    def is_time_dimension(self) -> bool:
        """Return the field's effective temporal-dimension role.

        A field must have dimension metadata to be a dimension. Within that
        block, an explicit ``is_time`` value takes precedence; otherwise the
        role defaults from a temporal ``datatype``.
        """
        if self.dimension is None:
            return False
        if self.dimension.is_time is not None:
            return self.dimension.is_time
        return self.datatype in _TEMPORAL_DATA_TYPES


class OssieMetric(BaseModel):
    """Quantitative measure defined on business data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1)
    expression: OssieExpression
    display_name: str | None = None
    description: str | None = None
    datatype: OssieDataType | None = None
    ai_context: OssieAIContext | None = None
    extended_metadata: OssieMetricExtendedMetadata | None = None
    nonportable_extensions: list[OssieNonportableExtension] | None = None


class OssieTableSource(BaseModel):
    """A table or view, named by its parts, outermost first."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["table"]
    identifier: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)


# Only `table` is defined; later kinds join this alias as a discriminated union.
OssieStructuredSource = OssieTableSource
# A string keeps its consumer-specific meaning: a table reference or a query.
OssieSource = Annotated[str, Field(min_length=1)] | OssieStructuredSource


def _distinct(names: list[str]) -> list[str]:
    """Reject a list that holds the same name more than once.

    This mirrors the schema's `uniqueItems`, which `Field` cannot express, on
    `primary_key`, on each definition inside `unique_keys`, and on the ontology's
    name and expression lists (`extends`, `identify_by`, `derived_by`, `requires`,
    `verbalizes`). Through `_distinct_names` it also mirrors the `[Unique]` checks
    validate.py makes on member names, which no schema keyword can reach.

    Names are compared as written, as `uniqueItems` and those checks do, so case
    variants are distinct. Each repeated name is reported once, in order of first
    appearance, as validate.py reports them.
    """
    repeated = [name for name, count in Counter(names).items() if count > 1]
    if repeated:
        raise ValueError(f"repeats {_listed([repr(name) for name in repeated])}")
    return names


_Named = TypeVar("_Named")


def _distinct_names(members: list[_Named]) -> list[_Named]:
    """Reject a list of members, such as a dataset's fields, in which two share a name."""
    _distinct([member.name for member in members])
    return members


# A list of members no two of which may share a name. As a field type, it puts
# the list in the location of the error.
DistinctlyNamed = Annotated[list[_Named], AfterValidator(_distinct_names)]


class OssieDataset(BaseModel):
    """Logical dataset representing a business entity (fact or dimension table)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1)
    source: OssieSource
    # The schema gives both `minItems: 1`, as it does the relationship column arrays.
    # An empty key names nothing, and `Field` mirrors minItems as `min_length` here.
    # Each key is also `uniqueItems`: one that names a field twice declares fewer
    # columns than it appears to. The list of definitions is not, since two holding
    # the same key are redundant rather than wrong; validate.py warns about them,
    # reordered and recased ones included, which a schema keyword cannot reach.
    primary_key: Annotated[list[str], AfterValidator(_distinct)] | None = Field(default=None, min_length=1)
    unique_keys: list[Annotated[list[str], Field(min_length=1), AfterValidator(_distinct)]] | None = Field(
        default=None, min_length=1
    )
    description: str | None = None
    ai_context: OssieAIContext | None = None
    fields: DistinctlyNamed[OssieField] | None = None
    # Dataset-scoped: expressions reference this dataset's declared fields by single-part
    # (unqualified) name and its source columns as source.column.
    metrics: DistinctlyNamed[OssieMetric] | None = None
    nonportable_extensions: list[OssieNonportableExtension] | None = None

    @model_validator(mode="after")
    def _require_fields_and_metrics_to_share_no_name(self) -> Self:
        field_names = {field.name for field in self.fields or ()}
        shared = sorted(field_names & {metric.name for metric in self.metrics or ()})
        if shared:
            listed = _listed([repr(name) for name in shared])
            used = f"name {listed} is" if len(shared) == 1 else f"names {listed} are"
            raise ValueError(
                f"{used} used by both a field and a dataset-scoped metric; a dataset's fields and metrics share one namespace"
            )
        return self


# The document loaders set this key in the validation context, which pydantic also
# passes to relationships in embedded semantic models. The context stays a dict, so
# a subclass validator can still read it as one.
_DOCUMENT_INPUT = "ossie.document_input"


class OssieRelationship(BaseModel):
    """Equality conditions between the fields of two datasets."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    name: str = Field(..., min_length=1)
    from_dataset: str = Field(..., alias="from", min_length=1)
    to: str = Field(..., min_length=1)
    from_columns: list[str] = Field(..., min_length=1)
    to_columns: list[str] = Field(..., min_length=1)
    # None when omitted, so a round trip does not add the key. None means MANY_TO_ONE.
    cardinality: OssieCardinality | None = None
    ai_context: OssieAIContext | None = None
    nonportable_extensions: list[OssieNonportableExtension] | None = None

    @model_validator(mode="before")
    @classmethod
    def _require_document_key(cls, data: Any, info: ValidationInfo) -> Any:
        context = info.context
        if not (isinstance(context, dict) and context.get(_DOCUMENT_INPUT)):
            return data
        if isinstance(data, dict) and "from_dataset" in data:
            name = data.get("name")
            subject = f"relationship {name!r}" if isinstance(name, str) and name else "relationship"
            if "from" in data:
                fix = "remove the Python field name 'from_dataset'; 'from' is already set"
            else:
                fix = "use 'from' instead of the Python field name 'from_dataset'"
            raise ValueError(f"{subject}: {fix}")
        return data

    @model_validator(mode="after")
    def _require_equal_column_arity(self) -> Self:
        if len(self.from_columns) != len(self.to_columns):
            raise ValueError(
                f"relationship {self.name!r}: from_columns ({len(self.from_columns)}) and "
                f"to_columns ({len(self.to_columns)}) must have the same number of columns"
            )
        return self


# The specification version every Ossie document declares. Each schema pins it with
# `const`, so a document may not declare any other version. Mirrored as a Literal
# rather than a plain str, which would let the package serialize a version the
# schema rejects.
OssieVersion = Literal["0.3.0.dev0"]


# PyYAML leaves some YAML 1.2 Core numbers plain when writing strings,
# e.g. 1e3, 08 and 0o77. A 1.2 reader then changes their type, even as keys.
_YAML_12_NUMBER = re.compile(r"0o[0-7]+|[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")


class _DocumentLoader(UniqueKeyLoader):
    """Keep decimal YAML float scalars exact in document input."""

    def construct_decimal(self, node: yaml.ScalarNode) -> float | Decimal:
        text = self.construct_scalar(node).replace("_", "")
        if ":" in text or text.lstrip("+-").lower() in (".inf", ".nan"):
            return self.construct_yaml_float(node)
        # An explicit !!float can also use Python's non-finite spellings.
        # Let the document check report their path just as it does for .inf and .nan.
        if text.strip().lstrip("+-").lower() in ("inf", "infinity", "nan"):
            return float(text)
        try:
            return _parse_decimal_float(text)
        except ValueError:
            # An explicit !!float tag can contain invalid syntax. Let float
            # diagnose it, but never use its rounded result for a range error.
            float(text)
            raise


_DocumentLoader.add_constructor("tag:yaml.org,2002:float", _DocumentLoader.construct_decimal)


class _DocumentDumper(yaml.SafeDumper):
    """Preserve string keys and values across YAML readers."""

    def represent_scalar(self, tag: str, value: str, style: str | None = None) -> yaml.ScalarNode:
        if tag == "tag:yaml.org,2002:str":
            if any(char in value for char in "\x85  "):
                # PyYAML writes NEXT LINE, LINE SEPARATOR and PARAGRAPH SEPARATOR raw,
                # as line breaks. YAML 1.1 readers fold a raw NEXT LINE into a space,
                # and YAML 1.2 readers keep the indentation after the other two as
                # text. Double quotes escape them as \N, \L and \P.
                style = '"'
            elif _YAML_12_NUMBER.fullmatch(value):
                style = "'"
        return super().represent_scalar(tag, value, style)


def _represent_decimal(dumper: yaml.SafeDumper, value: Decimal) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:float", str(value))


_DocumentDumper.add_representer(Decimal, _represent_decimal)


class OssieDocument(BaseModel):
    """The root of an Ossie file: the `version` it declares and how it is read and written.

    Semantic models, ontologies, and standalone mappings share these document methods.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: OssieVersion = "0.3.0.dev0"

    @model_serializer(mode="wrap")
    def _serialize_document(self, handler: SerializerFunctionWrapHandler):
        # Omit a custom return type to retain Pydantic's serialization schema.
        data = handler(self)
        if "version" in data:
            return {"version": data.pop("version"), **data}
        return data

    def to_ossie_yaml(self, **kwargs: Any) -> str:
        """Serialize to Ossie YAML using aliases and omitting optional fields set to None.

        Null-valued AI context extras are preserved. Both defaults can be overridden
        through kwargs. ``mode`` cannot: YAML output needs the plain scalars only the
        JSON mode produces. With ``by_alias=False`` a relationship is written with the
        Python field name ``from_dataset``; that output is not an Ossie document, and
        :meth:`from_ossie_yaml` rejects it.
        """
        kwargs.setdefault("by_alias", True)
        kwargs.setdefault("exclude_none", True)
        data = self.model_dump(mode="json", **kwargs)
        python_data = self.model_dump(mode="python", **kwargs)
        if _contains_decimal(python_data):
            data = _json_ready(python_data)
        return yaml.dump(data, Dumper=_DocumentDumper, default_flow_style=False, sort_keys=False, allow_unicode=True)

    def to_ossie_json(self, **kwargs: Any) -> str:
        """Serialize to Ossie JSON using aliases and omitting optional fields set to None.

        Null-valued AI context extras are preserved. Both defaults can be overridden
        through kwargs. JSON decimal values under open objects remain JSON numbers
        without losing precision. With ``by_alias=False`` a relationship is written
        with the Python field name ``from_dataset``; that output is not an Ossie
        document, and :meth:`from_ossie_json` rejects it.
        """
        kwargs.setdefault("by_alias", True)
        kwargs.setdefault("exclude_none", True)
        indent = kwargs.pop("indent", None)
        ensure_ascii = kwargs.pop("ensure_ascii", None)
        data = self.model_dump(mode="python", **kwargs)
        if not _contains_decimal(data):
            options = {"indent": indent}
            if ensure_ascii is not None:
                options["ensure_ascii"] = ensure_ascii
            return self.model_dump_json(**kwargs, **options)
        return simplejson.dumps(
            _json_ready(data),
            indent=indent,
            ensure_ascii=False if ensure_ascii is None else ensure_ascii,
            separators=(",", ":") if indent is None else None,
            use_decimal=True,
            ignore_nan=True,
        )

    @classmethod
    def from_ossie_yaml(cls, text: str) -> Self:
        """Parse an Ossie YAML document, checking what pydantic alone cannot.

        The counterpart of :meth:`to_ossie_yaml`. ``model_validate`` stays lenient,
        because a caller building a model in Python routinely passes a value that may
        be ``None`` -- ``label=dim.label`` -- and means "omit it". A document is
        different: it is the artefact the schema governs, so these rules apply to it
        and not to the models.

        Rejected here: a duplicate mapping key, a property set to null, a missing
        ``version`` (on the document or on a document embedded in it, such as an
        ontology mapping's ``semantic_model``), a non-finite number, a cyclic alias,
        a relationship keyed by the Python field name ``from_dataset`` rather than
        ``from`` (``model_validate`` and ``model_validate_json`` accept either), and
        outside free-form ``ai_context`` extras any non-JSON value (such as a YAML
        date, timestamp, set, bytes, or ``!!omap``/``!!pairs`` tuple) or a non-string
        mapping key. A null inside ``nonportable_extensions`` ``data`` or an
        ontology's ``annotations`` is kept; they hold arbitrary JSON. YAML merge
        overrides remain supported. The field types reject the rest of the schema.

        Decimal numbers in open objects use a Python float when its decimal text
        round-trips, and a Decimal otherwise.

        A diagnostic lists at most :data:`_MAX_REPORTED` paths and counts the rest, so
        fixing the ones named can reveal more on the next run.

        Not checked: the free-form content of ``ai_context``, whose object form sets
        ``additionalProperties: true``. A value there outside JSON's own data model --
        a YAML set or date, a non-string mapping key -- is passed through and
        serialized as whatever it maps to, exactly as ``model_validate`` does today.
        Auditing that, and bounding how far a shared alias graph expands on the way
        out, is a property of the models rather than of parsing, and is not in scope
        here.
        """
        return cls._from_document(yaml.load(text, Loader=_DocumentLoader))

    @classmethod
    def from_ossie_json(cls, text: str) -> Self:
        """Parse an Ossie JSON document, checking what pydantic alone cannot.

        The counterpart of :meth:`to_ossie_json`; see :meth:`from_ossie_yaml` for what
        is and is not checked. A leading byte order mark is skipped, as
        :meth:`from_ossie_yaml` does and RFC 8259 allows. Numbers in open
        objects can be Decimal when a float would lose precision.
        """
        return cls._from_document(
            json.loads(text.removeprefix("\ufeff"), object_pairs_hook=unique_json_object, parse_float=_parse_decimal_float)
        )

    @classmethod
    def _embedded_documents(cls, data: dict) -> Iterator[tuple[str, Any]]:
        """Yield the path and value of each whole document nested in `data`.

        Each carries its own required ``version``. A core document embeds none.
        """
        return iter(())

    @classmethod
    def _from_document(cls, data: Any) -> Self:
        invalid = _invalid_properties(data)
        for reason in (_NULL, _NON_FINITE, _NOT_JSON, _NOT_STRING_KEY):
            paths = [path for path, why in invalid if why == reason]
            if paths:
                raise ValueError(f"{reason}: {_listed(paths)}")
        if isinstance(data, dict):
            # The field carries a default so Python construction needs no version, but
            # the schema lists it as required, so a document without one is invalid --
            # and so is an embedded one, which would otherwise be written back with
            # the default filled in.
            documents = [("", data), *cls._embedded_documents(data)]
            missing = [
                f"{path}.version" if path else "version"
                for path, document in documents
                if isinstance(document, dict) and "version" not in document
            ]
            if missing:
                raise ValueError(f"document is missing the required property: {_listed(missing)}")
        return cls.model_validate(data, context={_DOCUMENT_INPUT: True})


class OssieSemanticModel(OssieDocument):
    """Semantic model: the datasets, relationships, and metrics for one business domain."""

    name: str = Field(..., min_length=1)
    description: str | None = None
    ai_context: OssieAIContext | None = None
    datasets: DistinctlyNamed[OssieDataset] = Field(..., min_length=1)
    relationships: DistinctlyNamed[OssieRelationship] | None = None
    # Model-scoped: expressions reference fields by multi-part name (dataset.field) and may span datasets.
    metrics: DistinctlyNamed[OssieMetric] | None = None
    nonportable_extensions: list[OssieNonportableExtension] | None = None


def _require_any(model: BaseModel, *names: str) -> None:
    """Mirror a schema `anyOf` of `required` lists: at least one of `names` is set."""
    if all(getattr(model, name) is None for name in names):
        listed = " or ".join(f"'{name}'" for name in names)
        raise ValueError(f"{type(model).__name__} requires at least one of {listed}")


# ---------------------------------------------------------------------------
# Ontology (ontology/ontology.json)
# ---------------------------------------------------------------------------


NonEmptyStr = Annotated[str, Field(min_length=1)]
# The schema marks these lists `uniqueItems`.
DistinctNames = Annotated[list[NonEmptyStr], AfterValidator(_distinct)]


class OssieConceptType(str, Enum):  # noqa: UP042
    """Whether a concept is an entity type or a value type."""

    ENTITY_TYPE = "EntityType"
    VALUE_TYPE = "ValueType"


class OssieMultiplicity(str, Enum):  # noqa: UP042
    """Multiplicity constraint on the last role of an ontology relationship."""

    MANY_TO_ONE = "ManyToOne"
    ONE_TO_ONE = "OneToOne"


class OssieRole(BaseModel):
    """An additional role in an ontology relationship.

    The first role is implicit: it is played by the concept the relationship is
    declared under.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    concept: NonEmptyStr
    # Needed only when the same concept plays more than one role in the relationship.
    name: NonEmptyStr | None = None
    annotations: dict[str, Any] | None = None


class OssieOntologyRelationship(BaseModel):
    """Relationship between concepts, declared under the concept playing its first role.

    Not to be confused with `OssieRelationship`, the join between two datasets of a
    semantic model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: NonEmptyStr
    description: str | None = None
    roles: list[OssieRole] | None = None
    multiplicity: OssieMultiplicity | None = None
    derived_by: DistinctNames | None = None
    requires: DistinctNames | None = None
    verbalizes: DistinctNames
    annotations: dict[str, Any] | None = None
    iri: NonEmptyStr | None = None


class OssieConceptComponent(BaseModel):
    """A concept and the relationships where it plays the first role.

    The schema calls this node `OntologyComponent`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: NonEmptyStr
    type: OssieConceptType
    description: str | None = None
    extends: DistinctNames | None = None
    derived_by: DistinctNames | None = None
    identify_by: DistinctNames | None = None
    requires: DistinctNames | None = None
    relationships: DistinctlyNamed[OssieOntologyRelationship] | None = None
    annotations: dict[str, Any] | None = None
    iri: NonEmptyStr | None = None


# ---------------------------------------------------------------------------
# Ontology mappings (ontology/ontology.json)
# ---------------------------------------------------------------------------


class OssieReferentMapping(BaseModel):
    """Maps logical constructs to an identifying relationship of an entity type.

    A leaf carries an `expression`; a referent whose player is itself an entity
    nests further `referent_mappings` instead.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    relationship: NonEmptyStr
    expression: NonEmptyStr | None = None
    referent_mappings: list[OssieReferentMapping] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _require_expression_or_referents(self) -> OssieReferentMapping:
        _require_any(self, "expression", "referent_mappings")
        return self


class OssieObjectMapping(BaseModel):
    """Identifies objects of a concept from the values of one or more fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    concept: NonEmptyStr | None = None
    referent_mappings: list[OssieReferentMapping] | None = Field(default=None, min_length=1)
    expression: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _require_expression_or_referents(self) -> OssieObjectMapping:
        _require_any(self, "expression", "referent_mappings")
        return self


class OssieLinkMapping(BaseModel):
    """A node in a tree of mappings to the links of ontology relationships.

    A node's depth equals the arity of the relationship it names; each child extends
    the tuple mapped by its parent by one role.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    relationship: NonEmptyStr | None = None
    object_mapping: OssieObjectMapping
    children: list[OssieLinkMapping] | None = None


class OssieConceptMapping(BaseModel):
    """Mappings that populate one concept and the relationships grouped under it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    concept: NonEmptyStr
    object_mappings: list[OssieObjectMapping] | None = Field(default=None, min_length=1)
    link_mappings: list[OssieLinkMapping] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _require_object_or_link_mappings(self) -> OssieConceptMapping:
        _require_any(self, "object_mappings", "link_mappings")
        return self


class OssieDocumentReference(BaseModel):
    """The logical name of a referenced document and its optional location."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: NonEmptyStr
    iri: NonEmptyStr | None = None


class OssieMappingDocument(OssieDocument):
    """A standalone document mapping one semantic model to one ontology."""

    name: NonEmptyStr
    description: str | None = None
    ontology_ref: OssieDocumentReference
    semantic_model_ref: OssieDocumentReference
    concept_mappings: list[OssieConceptMapping]
    nonportable_extensions: list[OssieNonportableExtension] | None = None


class OssieOntologyMapping(BaseModel):
    """A semantic model embedded in an ontology, with the mappings onto that ontology.

    Deprecated by the schema, which accepts it only so existing documents continue
    to validate. New mappings are standalone documents, `OssieMappingDocument`,
    validated against `ontology/mapping.json`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: NonEmptyStr | None = None
    description: str | None = None
    # The schema embeds the whole core document here, `version` included.
    semantic_model: OssieSemanticModel
    concept_mappings: list[OssieConceptMapping]


class OssieOntologyModel(OssieDocument):
    """An ontology: concepts, the relationships among them, and their rules."""

    name: NonEmptyStr
    description: str | None = None
    ai_context: OssieAIContext | None = None
    requires: DistinctNames | None = None
    concepts: DistinctlyNamed[OssieConceptComponent] = Field(..., min_length=1)
    # Deprecated by the schema; see `OssieOntologyMapping`.
    ontology_mappings: list[OssieOntologyMapping] | None = None
    annotations: dict[str, Any] | None = None
    # Namespace prefix -> the IRI it abbreviates, for `iri` values written as QNames.
    prefixes: dict[str, NonEmptyStr] | None = None

    @classmethod
    def _embedded_documents(cls, data: dict) -> Iterator[tuple[str, Any]]:
        """Each ontology mapping embeds a whole core document as its ``semantic_model``."""
        mappings = data.get("ontology_mappings")
        if not isinstance(mappings, list):
            return
        for index, mapping in enumerate(mappings):
            if isinstance(mapping, dict) and "semantic_model" in mapping:
                yield f"ontology_mappings[{index}].semantic_model", mapping["semantic_model"]
