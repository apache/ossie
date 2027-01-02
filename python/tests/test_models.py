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
import re
from collections.abc import Callable
from enum import Enum
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, ValidationError

from ossie import (
    OssieAIContextObject,
    OssieCardinality,
    OssieDataset,
    OssieDataType,
    OssieDefaultAggregation,
    OssieDesiredDirection,
    OssieDialect,
    OssieDialectExpression,
    OssieDimension,
    OssieExpression,
    OssieField,
    OssieFieldExtendedMetadata,
    OssieFileSource,
    OssieMetric,
    OssieMetricExtendedMetadata,
    OssieNonportableExtension,
    OssieRelationship,
    OssieSemanticModel,
    OssieTableSource,
    OssieTimeGranularity,
    OssieVendor,
)

# ---------------------------------------------------------------------------
# Data type tests
# ---------------------------------------------------------------------------


def test_dialect_is_free_form_in_core_schema() -> None:
    # `dialect` is a free-form string in the core schema (no closed enum).
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    dialect = schema["$defs"]["Dialect"]
    assert "enum" not in dialect
    assert dialect["type"] == "string"
    assert "ANSI_SQL" in dialect["examples"]
    # The portable form is the top-level `sql`, not a dialect token.
    assert "OSSIE_SQL_2026" not in dialect["examples"]


def _registered_tokens(registry: str) -> set[str]:
    """Return the tokens in the table of extensions/<registry>.md."""
    path = Path(__file__).parents[2] / "extensions" / f"{registry}.md"
    return {
        match.group(1)
        for line in path.read_text(encoding="utf-8").splitlines()
        if (match := re.match(r"^\|\s*`([^`]+)`\s*\|", line))
    }


def _registry_mismatch(kind: str, code: str, in_code: set[str], in_registry: set[str]) -> str:
    """Return the message for a pin that failed: which side each token is missing from."""
    registry = f"extensions/{kind}.md"
    parts = []
    if only_registry := sorted(in_registry - in_code):
        parts.append(f"in {registry} but not in {code}: {', '.join(only_registry)}")
    if only_code := sorted(in_code - in_registry):
        parts.append(f"in {code} but not in {registry}: {', '.join(only_code)}")
    return f"{code} and {registry} do not list the same {kind}: " + "; ".join(parts)


def test_registry_mismatch_names_each_side() -> None:
    assert _registry_mismatch("nonportable_dialects", "code", {"A", "B"}, {"B", "C"}) == (
        "code and extensions/nonportable_dialects.md do not list the same nonportable_dialects: "
        "in extensions/nonportable_dialects.md but not in code: C; in code but not in extensions/nonportable_dialects.md: A"
    )
    assert _registry_mismatch("vendors", "code", {"a"}, {"a", "b"}) == (
        "code and extensions/vendors.md do not list the same vendors: in extensions/vendors.md but not in code: b"
    )


def test_dialect_enum_matches_the_registry() -> None:
    # The field accepts any string; the enum is the well-known values, so it
    # carries exactly what extensions/nonportable_dialects.md registers.
    listed = {member.value for member in OssieDialect}
    registered = _registered_tokens("nonportable_dialects")
    assert listed == registered, _registry_mismatch("nonportable_dialects", "OssieDialect", listed, registered)


def test_vendor_enum_matches_the_registry() -> None:
    listed = {member.value for member in OssieVendor}
    registered = _registered_tokens("vendors")
    assert listed == registered, _registry_mismatch("vendors", "OssieVendor", listed, registered)


@pytest.mark.parametrize(
    ("member", "string"),
    [
        (OssieDialect.ANSI_SQL, "OssieDialect.ANSI_SQL"),
        (OssieDataType.STRING, "OssieDataType.STRING"),
        (OssieVendor.SNOWFLAKE, "OssieVendor.SNOWFLAKE"),
    ],
)
def test_enum_stringification_preserves_member_name(member: Enum, string: str) -> None:
    assert str(member) == string


@pytest.mark.parametrize(
    "dialect",
    ["ANSI_SQL", OssieDialect.ANSI_SQL],
    ids=["string", "enum"],
)
def test_dialect_accepts_string_and_enum_input(dialect: str | OssieDialect) -> None:
    expression = OssieExpression.model_validate({"nonportable_dialects": [{"dialect": dialect, "expression": "value"}]})

    assert expression.nonportable_dialects[0].dialect == "ANSI_SQL"


def test_dialect_accepts_unknown_string() -> None:
    # Free-form dialect: an unknown value is accepted and preserved.
    expression = OssieExpression.model_validate({"nonportable_dialects": [{"dialect": "DB_DIALECT", "expression": "value"}]})

    assert expression.nonportable_dialects[0].dialect == "DB_DIALECT"


def test_ossie_sql_2026_dialect_survives_serialization(document_data: dict) -> None:
    data = document_data
    field = data["datasets"][0]["fields"][0]
    metric = data["metrics"][0]
    for item in (field, metric):
        item["expression"]["nonportable_dialects"][0]["dialect"] = "OSSIE_SQL_2026"

    document = OssieSemanticModel.model_validate(data)

    for item in (document.datasets[0].fields[0], document.metrics[0]):
        assert item.expression.nonportable_dialects[0].dialect == "OSSIE_SQL_2026"

    as_json = json.loads(document.to_ossie_json())
    as_yaml = yaml.safe_load(document.to_ossie_yaml())
    for serialized in (as_json, as_yaml):
        assert serialized == data
        assert OssieSemanticModel.model_validate(serialized) == document


def test_portable_expression_round_trips_and_is_omitted_when_absent(
    document_data: dict,
) -> None:
    # The optional portable `sql` round-trips when set and is omitted when unset.
    data = document_data
    data["datasets"][0]["fields"][0]["expression"]["sql"] = "customer_id"

    document = OssieSemanticModel.model_validate(data)
    assert document.datasets[0].fields[0].expression.sql == "customer_id"
    # A metric whose expression omits the portable form keeps it unset.
    assert document.metrics[0].expression.sql is None

    as_json = json.loads(document.to_ossie_json())
    as_yaml = yaml.safe_load(document.to_ossie_yaml())
    for serialized in (as_json, as_yaml):
        assert serialized == data
        assert "sql" not in serialized["metrics"][0]["expression"]
        assert OssieSemanticModel.model_validate(serialized) == document


def test_data_type_enum_matches_core_schema() -> None:
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    assert [member.value for member in OssieDataType] == schema["$defs"]["DataType"]["enum"]
    assert schema["$defs"]["Field"]["properties"]["datatype"] == {"$ref": "#/$defs/DataType"}
    assert schema["$defs"]["Metric"]["properties"]["datatype"] == {"$ref": "#/$defs/DataType"}


def test_field_and_metric_datatypes_survive_serialization(document_data: dict) -> None:
    document = OssieSemanticModel.model_validate(document_data)
    field = document.datasets[0].fields[0]
    metric = document.metrics[0]

    assert field.datatype is OssieDataType.DATE_TIME_TZ
    assert metric.datatype is OssieDataType.DECIMAL

    as_json = json.loads(document.to_ossie_json())
    as_yaml = yaml.safe_load(document.to_ossie_yaml())
    for serialized in (as_json, as_yaml):
        model = serialized
        assert model["datasets"][0]["fields"][0]["datatype"] == "DateTimeTz"
        assert model["metrics"][0]["datatype"] == "Decimal"


def test_document_serialization_preserves_flat_model_and_metadata(
    document_data: dict,
) -> None:
    data = document_data
    data.update(
        description="A portable model",
        ai_context="Use the event timestamp",
        nonportable_extensions=[{"vendor_name": "SIGMA", "data": {"id": "model-1"}}],
        relationships=[
            {
                "name": "event_link",
                "from": "events",
                "to": "events",
                "from_columns": ["id"],
                "to_columns": ["id"],
            }
        ],
    )
    document = OssieSemanticModel.model_validate(data)

    for serialized in (json.loads(document.to_ossie_json()), yaml.safe_load(document.to_ossie_yaml())):
        assert serialized == data
        assert "semantic_model" not in serialized
        assert OssieSemanticModel.model_validate(serialized) == document


@pytest.mark.parametrize("serialize", ["model_dump", "model_dump_json", "to_ossie_yaml", "to_ossie_json"])
def test_document_serialization_puts_version_first(serialize: str, document_data: dict) -> None:
    data = document_data
    document = OssieSemanticModel.model_validate(data)

    serialized = getattr(document, serialize)()
    if isinstance(serialized, str):
        serialized = yaml.safe_load(serialized)

    assert next(iter(serialized)) == "version"
    assert serialized["version"] == data["version"]


@pytest.mark.parametrize("serialize", ["model_dump", "model_dump_json", "to_ossie_yaml", "to_ossie_json"])
@pytest.mark.parametrize(
    "options",
    [
        {"exclude": {"version"}},
        {"include": {"name", "datasets"}},
        {"exclude_defaults": True},
        {"exclude_unset": True},
    ],
)
def test_document_serialization_can_omit_version(serialize: str, options: dict, document_data: dict) -> None:
    data = document_data
    del data["version"]
    document = OssieSemanticModel.model_validate(data)

    serialized = getattr(document, serialize)(**options)
    if isinstance(serialized, str):
        serialized = yaml.safe_load(serialized)

    assert "version" not in serialized
    assert serialized["name"] == data["name"]


def test_document_serialization_schema_preserves_model_fields() -> None:
    schema = OssieSemanticModel.model_json_schema(mode="serialization")

    assert schema["properties"]["version"]["type"] == "string"
    assert schema["properties"]["datasets"]["type"] == "array"
    # Early Pydantic 2.x versions also require defaulted fields in serialization schemas.
    assert {"name", "datasets"} <= set(schema["required"])
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(
    "legacy_value",
    [
        None,
        [],
        {"name": "legacy", "datasets": []},
        [{"name": "legacy", "datasets": []}],
        [{"name": "first", "datasets": []}, {"name": "second", "datasets": []}],
    ],
)
@pytest.mark.parametrize("include_root_model", [False, True])
def test_document_rejects_legacy_wrapper(document_data: dict, legacy_value: object, include_root_model: bool) -> None:
    data = document_data if include_root_model else {"version": "0.3.0.dev0"}
    data["semantic_model"] = legacy_value

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(data)

    assert any(item["loc"] == ("semantic_model",) and item["type"] == "extra_forbidden" for item in error.value.errors())


@pytest.mark.parametrize("property_name", ["name", "datasets"])
def test_document_requires_root_model_properties(document_data: dict, property_name: str) -> None:
    data = document_data
    del data[property_name]

    with pytest.raises(ValidationError):
        OssieSemanticModel.model_validate(data)


@pytest.mark.parametrize("property_name", ["dialects", "vendors"])
def test_document_rejects_removed_root_metadata(document_data: dict, property_name: str) -> None:
    data = document_data
    data[property_name] = []
    with pytest.raises(ValidationError):
        OssieSemanticModel.model_validate(data)


def test_document_defaults_version_when_omitted(document_data: dict) -> None:
    del document_data["version"]

    document = OssieSemanticModel.model_validate(document_data)

    assert document.version == "0.3.0.dev0"
    assert json.loads(document.to_ossie_json())["version"] == "0.3.0.dev0"


def test_version_matches_the_core_schema_const() -> None:
    """The schema pins `version` with `const`, so the model must accept only that value.

    Read from the schema rather than restated, so bumping the spec version there fails
    here instead of letting the package serialize a version the schema rejects.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())
    const = schema["properties"]["version"]["const"]

    assert OssieSemanticModel.model_fields["version"].default == const

    dataset = {"name": "orders", "source": "db.s.orders"}
    assert OssieSemanticModel.model_validate({"version": const, "name": "m", "datasets": [dataset]}).version == const

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate({"version": "9.9.9", "name": "m", "datasets": [dataset]})
    assert any(item["loc"] == ("version",) for item in error.value.errors())


@pytest.mark.parametrize(
    ("container_path", "unknown_key"),
    [
        ((), "vendor_extension"),
        (("datasets", 0), "datasetn"),
        (("datasets", 0, "fields", 0), "descriptionn"),
        (("datasets", 0, "fields", 0, "expression"), "dialect"),
        (("datasets", 0, "fields", 0, "expression", "nonportable_dialects", 0), "expressions"),
        (("datasets", 0, "fields", 0, "dimension"), "is_tile"),
        (("metrics", 0), "expresssion"),
    ],
    ids=[
        "document",
        "dataset",
        "field",
        "expression",
        "dialect_expression",
        "dimension",
        "metric",
    ],
)
def test_every_object_rejects_unknown_fields(document_data: dict, container_path: tuple, unknown_key: str) -> None:
    """The SDK must reject what the schema rejects, not drop it silently.

    Every node of `ossie-schema.json` but `AIContext` sets
    `additionalProperties: false`. A nested model left at Pydantic's default
    `extra="ignore"` accepts a mistyped key and loses it on serialization, so a
    document the SDK round-trips cleanly still fails `ossie validate`.
    """
    container = document_data
    for part in container_path:
        container = container[part]
    container[unknown_key] = "typo"

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(document_data)

    assert any(
        item["loc"] == (*container_path, unknown_key) and item["type"] == "extra_forbidden" for item in error.value.errors()
    ), error.value.errors()


def test_relationship_rejects_unknown_fields(document_data: dict) -> None:
    document_data["relationships"] = [
        {
            "name": "orders_to_customers",
            "from": "events",
            "to": "orders",
            "from_columns": ["id"],
            "to_columns": ["id"],
            "targeet": "typo",
        }
    ]

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(document_data)

    assert any(
        item["loc"] == ("relationships", 0, "targeet") and item["type"] == "extra_forbidden" for item in error.value.errors()
    )


def test_cardinality_enum_matches_core_schema() -> None:
    schema = json.loads((Path(__file__).parents[2] / "core-spec" / "ossie-schema.json").read_text())

    assert [member.value for member in OssieCardinality] == schema["$defs"]["Cardinality"]["enum"]
    assert schema["$defs"]["Relationship"]["properties"]["cardinality"] == {"$ref": "#/$defs/Cardinality"}


@pytest.mark.parametrize("cardinality", [None, *OssieCardinality], ids=lambda c: "absent" if c is None else c.value)
def test_relationship_cardinality_round_trips(document_data: dict, cardinality: OssieCardinality | None) -> None:
    relationship = {
        "name": "r",
        "from": "events",
        "to": "events",
        "from_columns": ["occurred_at"],
        "to_columns": ["occurred_at"],
    }
    if cardinality is not None:
        relationship["cardinality"] = cardinality.value
    document_data["relationships"] = [relationship]
    document = OssieSemanticModel.model_validate(document_data)

    assert document.relationships[0].cardinality is cardinality
    assert json.loads(document.to_ossie_json())["relationships"][0] == relationship
    assert yaml.safe_load(document.to_ossie_yaml())["relationships"][0] == relationship


def test_unknown_cardinality_is_rejected(document_data: dict) -> None:
    document_data["relationships"] = [
        {
            "name": "r",
            "from": "events",
            "to": "events",
            "from_columns": ["occurred_at"],
            "to_columns": ["occurred_at"],
            "cardinality": "ManyToMany",
        }
    ]

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(document_data)

    assert any(item["loc"] == ("relationships", 0, "cardinality") for item in error.value.errors())


def test_nonportable_extension_rejects_unknown_fields(document_data: dict) -> None:
    document_data["nonportable_extensions"] = [{"vendor_name": "DBT", "data": {}, "datta": "typo"}]

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(document_data)

    assert any(
        item["loc"] == ("nonportable_extensions", 0, "datta") and item["type"] == "extra_forbidden"
        for item in error.value.errors()
    )


def test_ai_context_keeps_unknown_fields(document_data: dict) -> None:
    """`AIContext` is the one open node in the schema, so extras stay allowed."""
    document_data["datasets"][0]["ai_context"] = {"synonyms": ["events"], "glossary": "x"}

    document = OssieSemanticModel.model_validate(document_data)

    assert document.datasets[0].ai_context.glossary == "x"
    assert "glossary" in document.model_dump(by_alias=True, exclude_none=True, mode="json")["datasets"][0]["ai_context"]


def test_unknown_field_names_match_the_schema_allowlist() -> None:
    """Each forbidding schema node needs a forbidding model, and vice versa.

    Without this, a node added to the schema later can keep Pydantic's
    `extra="ignore"` default and reintroduce the silent drop the SDK had before.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    models = {
        "NonportableExtension": OssieNonportableExtension,
        "DialectExpression": OssieDialectExpression,
        "Expression": OssieExpression,
        "Dimension": OssieDimension,
        "Field": OssieField,
        "FieldExtendedMetadata": OssieFieldExtendedMetadata,
        "Dataset": OssieDataset,
        "TableSource": OssieTableSource,
        "FileSource": OssieFileSource,
        "Relationship": OssieRelationship,
        "Metric": OssieMetric,
        "MetricExtendedMetadata": OssieMetricExtendedMetadata,
        "SemanticModel": OssieSemanticModel,
    }

    forbidden_in_schema = {name for name, node in schema["$defs"].items() if node.get("additionalProperties") is False}
    assert forbidden_in_schema == set(models), (
        "the schema gained or dropped an additionalProperties: false node; update the model map and configs together"
    )
    for model in models.values():
        assert model.model_config.get("extra") == "forbid", f"{model.__name__} must forbid"

    assert OssieAIContextObject.model_config.get("extra") == "allow"
    assert schema["$defs"]["AIContext"].get("additionalProperties") is not False


def test_invalid_datatype_is_rejected(document_data: dict) -> None:
    field = document_data["datasets"][0]["fields"][0]
    field["datatype"] = "timestamp"

    with pytest.raises(ValidationError):
        OssieSemanticModel.model_validate(document_data)


@pytest.mark.parametrize(
    ("dimension", "datatype", "expected"),
    [
        (None, OssieDataType.DATE, False),
        (OssieDimension(), OssieDataType.DATE, True),
        (OssieDimension(is_time=False), OssieDataType.DATE_TIME_TZ, False),
        (OssieDimension(is_time=True), OssieDataType.STRING, True),
        (OssieDimension(), OssieDataType.STRING, False),
        (OssieDimension(), None, False),
    ],
)
def test_effective_time_dimension_role(
    make_expression: Callable[[str], OssieExpression],
    dimension: OssieDimension | None,
    datatype: OssieDataType | None,
    expected: bool,
) -> None:
    field = OssieField(
        name="value",
        expression=make_expression(),
        dimension=dimension,
        datatype=datatype,
    )

    assert field.is_time_dimension() is expected


@pytest.mark.parametrize("value", ["yes", "true", "True", "no", "off", "1", 1, 0, 1.0, 0.0])
def test_is_time_rejects_values_the_schema_rejects(value: object) -> None:
    """The schema types `is_time` as `boolean`, so only true and false are valid.

    Without StrictBool, pydantic's lax mode accepts each of these and stores a real
    boolean, so the serialized document passes schema validation and the invalid
    input is lost rather than reported.
    """
    with pytest.raises(ValidationError) as error:
        OssieDimension.model_validate({"is_time": value})
    assert any(item["loc"] == ("is_time",) for item in error.value.errors())


@pytest.mark.parametrize("value", [True, False])
def test_is_time_accepts_the_values_the_schema_allows(value: bool) -> None:
    assert OssieDimension.model_validate({"is_time": value}).is_time is value


def test_is_time_may_be_omitted() -> None:
    """Omitting the property is what the schema permits; it is not a third value.

    An explicit `null` is not schema-legal, since `is_time` is typed `boolean`.
    """
    assert OssieDimension.model_validate({}).is_time is None


# ---------------------------------------------------------------------------
# Identifier constraints
# ---------------------------------------------------------------------------


# Every schema node whose properties the models mirror, so a `minLength` added to
# the schema without a matching model constraint fails the parity test below.
_CONSTRAINED_NODES = {
    "SemanticModel": OssieSemanticModel,
    "Dataset": OssieDataset,
    "TableSource": OssieTableSource,
    "FileSource": OssieFileSource,
    "Field": OssieField,
    "Metric": OssieMetric,
    "Relationship": OssieRelationship,
}


def _model_min_length(model: type[BaseModel], prop: str) -> int | None:
    """Return the `min_length` the model enforces for the field exposed as *prop*."""
    field = next(
        (f for name, f in model.model_fields.items() if (f.alias or name) == prop),
        None,
    )
    assert field is not None, f"{model.__name__} has no field exposed as {prop!r}"
    for meta in field.metadata:
        if getattr(meta, "min_length", None) is not None:
            return meta.min_length
    return None


def test_identifier_min_length_matches_core_schema() -> None:
    """The models must not accept identifiers the schema rejects as empty.

    `to_ossie_yaml()` output is validated against this schema, so a model that
    permits an empty name serializes a document the schema refuses.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    checked = 0
    for node, model in _CONSTRAINED_NODES.items():
        for prop, prop_schema in schema["$defs"][node]["properties"].items():
            # Pydantic spells both as `min_length`: on a str it is a character count,
            # on a list an item count, so one comparison covers minLength and minItems.
            for keyword in ("minLength", "minItems"):
                expected = prop_schema.get(keyword)
                if expected is None:
                    continue
                assert _model_min_length(model, prop) == expected, f"{node}.{prop} requires {keyword} {expected} in the schema"
                checked += 1

    # Guards against the loop silently checking nothing if the schema moves.
    assert checked == 14


def test_unique_key_definitions_may_not_be_empty() -> None:
    """The constraint nests: each definition in `unique_keys` needs a column too.

    The parity test above reads only the top level of each property, so the inner
    `minItems` is pinned here.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())
    unique_keys = schema["$defs"]["Dataset"]["properties"]["unique_keys"]

    assert unique_keys["items"]["minItems"] == 1

    with pytest.raises(ValidationError) as error:
        OssieDataset(name="orders", source="db.s.orders", unique_keys=[[]])
    assert any(item["loc"] == ("unique_keys", 0) for item in error.value.errors())


# One repeat per property the schema marks `uniqueItems`, so a keyword added to the
# schema without a matching model constraint fails the parity test below.
_REPEATED_CASES = {
    ("Dataset", "primary_key"): lambda: OssieDataset(name="orders", source="db.s.orders", primary_key=["order_id", "order_id"]),
}


def test_unique_items_parity_with_core_schema() -> None:
    """The models must reject the repeats the schema rejects.

    Pydantic 2 dropped `unique_items`, so there is no `Field` keyword to compare
    against the schema's; each property is exercised instead.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    checked = 0
    for node, _model in _CONSTRAINED_NODES.items():
        for prop, prop_schema in schema["$defs"][node]["properties"].items():
            if not prop_schema.get("uniqueItems"):
                continue
            build = _REPEATED_CASES.get((node, prop))
            assert build is not None, f"{node}.{prop} is uniqueItems in the schema with no case here"
            with pytest.raises(ValidationError) as error:
                build()
            assert any(item["loc"] == (prop,) for item in error.value.errors())
            checked += 1

    # Guards against the loop silently checking nothing if the schema moves.
    assert checked == 1


def test_a_unique_key_definition_may_be_written_twice() -> None:
    """`unique_keys` carries no `uniqueItems`, so the model does not reject one either.

    A definition written twice is redundant rather than wrong; validate.py warns
    about it, where a rejection here would refuse to build the document at all.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())
    unique_keys = schema["$defs"]["Dataset"]["properties"]["unique_keys"]

    assert "uniqueItems" not in unique_keys

    dataset = OssieDataset(name="orders", source="db.s.orders", unique_keys=[["order_id"], ["order_id"]])

    assert dataset.unique_keys == [["order_id"], ["order_id"]]


def test_a_unique_key_definition_may_not_repeat_a_field() -> None:
    """The constraint nests, as the one on emptiness does.

    The field names inside one definition are a set too, and the parity test
    above reads only the top level of each property.
    """
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())
    unique_keys = schema["$defs"]["Dataset"]["properties"]["unique_keys"]

    assert unique_keys["items"]["uniqueItems"] is True

    with pytest.raises(ValidationError) as error:
        OssieDataset(name="orders", source="db.s.orders", unique_keys=[["a", "a"]])
    assert any(item["loc"] == ("unique_keys", 0) for item in error.value.errors())


def _named_field(name: str) -> OssieField:
    return OssieField(name=name, expression=_expression())


def _named_metric(name: str) -> OssieMetric:
    return OssieMetric(name=name, expression=_expression())


@pytest.mark.parametrize(
    ("build", "loc", "message"),
    [
        (
            lambda: OssieDataset(
                name="orders",
                source="db.s.orders",
                fields=[_named_field("amount"), _named_field("amount")],
            ),
            ("fields",),
            "repeats 'amount'",
        ),
        (
            lambda: OssieDataset(
                name="orders",
                source="db.s.orders",
                fields=[_named_field("amount")],
                metrics=[_named_metric("revenue"), _named_metric("revenue")],
            ),
            ("metrics",),
            "repeats 'revenue'",
        ),
        (
            lambda: OssieDataset(
                name="orders",
                source="db.s.orders",
                fields=[_named_field("total")],
                metrics=[_named_metric("total")],
            ),
            (),
            "name 'total' is used by both a field and a dataset-scoped metric; "
            "a dataset's fields and metrics share one namespace",
        ),
        (
            lambda: OssieSemanticModel(
                name="m",
                datasets=[
                    OssieDataset(name="orders", source="db.s.orders"),
                    OssieDataset(name="orders", source="db.s.orders_v2"),
                ],
            ),
            ("datasets",),
            "repeats 'orders'",
        ),
        (
            lambda: OssieSemanticModel(
                name="m",
                datasets=[OssieDataset(name="orders", source="db.s.orders")],
                metrics=[_named_metric("revenue"), _named_metric("revenue")],
            ),
            ("metrics",),
            "repeats 'revenue'",
        ),
        (
            lambda: OssieSemanticModel(
                name="m",
                datasets=[
                    OssieDataset(name="orders", source="db.s.orders"),
                    OssieDataset(name="customers", source="db.s.customers"),
                ],
                relationships=[
                    _relationship(name="orders_to_customers"),
                    _relationship(name="orders_to_customers"),
                ],
            ),
            ("relationships",),
            "repeats 'orders_to_customers'",
        ),
    ],
    ids=[
        "duplicate-field",
        "duplicate-dataset-metric",
        "field-metric-namespace",
        "duplicate-dataset",
        "duplicate-model-metric",
        "duplicate-relationship",
    ],
)
def test_exact_duplicate_member_names_are_rejected(build: Callable[[], object], loc: tuple[str, ...], message: str) -> None:
    """Each error names the list that holds the repeat, not only the model."""
    with pytest.raises(ValidationError) as error:
        build()
    assert [(item["loc"], item["msg"]) for item in error.value.errors()] == [(loc, f"Value error, {message}")]


def test_every_repeated_member_name_is_reported_once() -> None:
    with pytest.raises(ValidationError) as error:
        OssieSemanticModel(
            name="m",
            datasets=[
                OssieDataset(name="orders", source="db.s.orders"),
                OssieDataset(name="customers", source="db.s.customers"),
                OssieDataset(name="orders", source="db.s.orders_v2"),
                OssieDataset(name="customers", source="db.s.customers_v2"),
                OssieDataset(name="orders", source="db.s.orders_v3"),
            ],
        )
    assert [(item["loc"], item["msg"]) for item in error.value.errors()] == [
        (("datasets",), "Value error, repeats 'orders', 'customers'")
    ]


def test_a_repeated_field_does_not_hide_a_repeated_metric() -> None:
    with pytest.raises(ValidationError) as error:
        OssieDataset(
            name="orders",
            source="db.s.orders",
            fields=[_named_field("amount"), _named_field("amount")],
            metrics=[_named_metric("revenue"), _named_metric("revenue")],
        )
    assert [(item["loc"], item["msg"]) for item in error.value.errors()] == [
        (("fields",), "Value error, repeats 'amount'"),
        (("metrics",), "Value error, repeats 'revenue'"),
    ]


def test_every_name_shared_by_a_field_and_a_metric_is_reported() -> None:
    with pytest.raises(ValidationError) as error:
        OssieDataset(
            name="orders",
            source="db.s.orders",
            fields=[_named_field("total"), _named_field("count"), _named_field("region")],
            metrics=[_named_metric("total"), _named_metric("count")],
        )
    assert [item["msg"] for item in error.value.errors()] == [
        "Value error, names 'count', 'total' are used by both a field and a dataset-scoped metric; "
        "a dataset's fields and metrics share one namespace"
    ]


def test_case_variant_member_names_are_still_accepted() -> None:
    dataset = OssieDataset(
        name="orders",
        source="db.s.orders",
        fields=[_named_field("amount"), _named_field("Amount")],
        metrics=[_named_metric("revenue"), _named_metric("Revenue")],
    )
    assert [field.name for field in dataset.fields] == ["amount", "Amount"]
    assert [metric.name for metric in dataset.metrics] == ["revenue", "Revenue"]

    model = OssieSemanticModel(
        name="m",
        datasets=[
            OssieDataset(name="orders", source="db.s.orders"),
            OssieDataset(name="Orders", source="db.s.orders_v2"),
        ],
    )
    assert [dataset.name for dataset in model.datasets] == ["orders", "Orders"]


@pytest.mark.parametrize(
    ("build", "label"),
    [
        (lambda: OssieSemanticModel(name="", datasets=[_dataset()]), "semantic_model.name"),
        (lambda: OssieDataset(name="", source="db.s.t"), "dataset.name"),
        (lambda: OssieDataset(name="orders", source=""), "dataset.source"),
        (lambda: OssieField(name="", expression=_expression()), "field.name"),
        (lambda: OssieMetric(name="", expression=_expression()), "metric.name"),
        (lambda: _relationship(name=""), "relationship.name"),
        (lambda: _relationship(**{"from": ""}), "relationship.from"),
        (lambda: _relationship(to=""), "relationship.to"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_empty_identifiers_are_rejected(build, label: str) -> None:
    with pytest.raises(ValidationError):
        build()


def _expression() -> OssieExpression:
    return OssieExpression(nonportable_dialects=[OssieDialectExpression(dialect=OssieDialect.ANSI_SQL, expression="x")])


def _dataset() -> OssieDataset:
    return OssieDataset(name="orders", source="db.s.orders")


def _relationship(**overrides) -> OssieRelationship:
    kwargs = {
        "name": "orders_to_customers",
        "from": "orders",
        "to": "customers",
        "from_columns": ["customer_id"],
        "to_columns": ["id"],
    }
    kwargs.update(overrides)
    return OssieRelationship.model_validate(kwargs)


# ---------------------------------------------------------------------------
# Model behavior
# ---------------------------------------------------------------------------


def test_ai_context_object_allows_extra() -> None:
    ai_ctx = OssieAIContextObject(custom_field="custom_value")
    assert ai_ctx.custom_field == "custom_value"


def test_ai_context_accepts_string(document_data: dict) -> None:
    document_data["ai_context"] = "Plain text context"
    document = OssieSemanticModel.model_validate(document_data)
    assert document.ai_context == "Plain text context"


def test_ai_context_accepts_object(document_data: dict) -> None:
    document_data["ai_context"] = {"instructions": "Use this model for analytics"}
    document = OssieSemanticModel.model_validate(document_data)
    ai_ctx = document.ai_context
    assert isinstance(ai_ctx, OssieAIContextObject)
    assert ai_ctx.instructions == "Use this model for analytics"


def test_relationship_with_alias() -> None:
    relationship = OssieRelationship(
        name="order_customer",
        **{"from": "orders"},
        to="customers",
        from_columns=["customer_id"],
        to_columns=["id"],
    )
    assert relationship.from_dataset == "orders"
    assert relationship.to == "customers"


def test_relationship_with_python_name() -> None:
    relationship = OssieRelationship(
        name="order_customer",
        from_dataset="orders",
        to="customers",
        from_columns=["customer_id"],
        to_columns=["id"],
    )
    assert relationship.from_dataset == "orders"


def test_expression_dialects_min_length() -> None:
    with pytest.raises(ValidationError):
        OssieExpression(nonportable_dialects=[])


def test_relationship_columns_min_length() -> None:
    with pytest.raises(ValidationError):
        OssieRelationship(name="rel", from_dataset="a", to="b", from_columns=[], to_columns=["id"])
    with pytest.raises(ValidationError):
        OssieRelationship(name="rel", from_dataset="a", to="b", from_columns=["id"], to_columns=[])


def test_relationship_columns_equal_length() -> None:
    _relationship(from_columns=["a", "b"], to_columns=["x", "y"])
    with pytest.raises(ValidationError, match="must have the same number of columns"):
        _relationship(from_columns=["a", "b"], to_columns=["x"])
    with pytest.raises(ValidationError, match="must have the same number of columns"):
        _relationship(from_columns=["a"], to_columns=["x", "y"])


def test_semantic_model_datasets_min_length() -> None:
    with pytest.raises(ValidationError):
        OssieSemanticModel(name="model", datasets=[])


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("db.s.orders", str),
        ("SELECT * FROM orders", str),
        ({"kind": "table", "identifier": ["db", "s", "orders"]}, OssieTableSource),
        ({"kind": "file", "format": "parquet", "locations": ["s3://bucket/orders/*.parquet"]}, OssieFileSource),
    ],
)
def test_dataset_source_forms_parse_by_kind(source: object, expected: type) -> None:
    dataset = OssieDataset.model_validate({"name": "orders", "source": source})

    assert isinstance(dataset.source, expected)


@pytest.mark.parametrize("kind", ["view", "query", "FILE"])
def test_dataset_source_rejects_unknown_kind(kind: str) -> None:
    with pytest.raises(ValidationError, match="'table'"):
        OssieDataset.model_validate({"name": "o", "source": {"kind": kind, "identifier": ["x"]}})


@pytest.mark.parametrize(
    "identifier",
    [["orders"], ["prod", "sales", "eu.orders"], ["Sales", "my table", '"quoted"'], ["a", "a"]],
)
def test_table_identifier_parts_round_trip_unchanged(identifier: list[str]) -> None:
    source = {"kind": "table", "identifier": identifier}

    dataset = OssieDataset.model_validate({"name": "orders", "source": source})

    assert dataset.source.identifier == identifier
    assert dataset.model_dump(exclude_none=True)["source"] == source


@pytest.mark.parametrize(
    "identifier",
    ["db.s.orders", [], ["db", ""], ["db", 2024], ["db", None], [{"name": "orders", "level": "table"}]],
)
def test_table_identifier_must_be_a_list_of_non_empty_strings(identifier: object) -> None:
    with pytest.raises(ValidationError):
        OssieDataset.model_validate({"name": "o", "source": {"kind": "table", "identifier": identifier}})


@pytest.mark.parametrize("extra", [{"connection": "prod"}, {"qualification": "relative"}])
def test_table_source_rejects_extra_keys(extra: dict) -> None:
    with pytest.raises(ValidationError):
        OssieTableSource.model_validate({"kind": "table", "identifier": ["db", "orders"], **extra})


def test_file_dataset_source_survives_serialization() -> None:
    source_data = {
        "kind": "file",
        "format": "parquet",
        "locations": [
            "file:///tmp/events/*.parquet",
            "s3://analytics/events/*.parquet",
            "gs://analytics-archive/events/*.parquet",
            "https://example.test/events/part-000.parquet",
            "s3://bucket/orders/part*.parquet",
            "s3://bucket/orders/part%2A.parquet",
            "s3://bucket/orders/part%2A%2A.parquet",
            "s3://bucket/orders/part%2A*.parquet",
            "s3://bucket/orders/part*%2A.parquet",
            "s3://bucket/orders/part%2a.parquet",
        ],
    }
    document = OssieSemanticModel(
        name="m",
        datasets=[OssieDataset(name="events", source=source_data)],
    )

    source = document.datasets[0].source
    assert isinstance(source, OssieFileSource)
    assert source.model_dump(mode="json") == source_data

    json_text = document.to_ossie_json()
    yaml_text = document.to_ossie_yaml()
    assert json.loads(json_text)["datasets"][0]["source"] == source_data
    assert yaml.safe_load(yaml_text)["datasets"][0]["source"] == source_data

    for restored in (
        OssieSemanticModel.from_ossie_json(json_text),
        OssieSemanticModel.from_ossie_yaml(yaml_text),
    ):
        assert isinstance(restored.datasets[0].source, OssieFileSource)
        assert restored.datasets[0].source.model_dump(mode="json") == source_data


def test_file_source_definition_matches_core_schema() -> None:
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    assert schema["$defs"]["Dataset"]["properties"]["source"] == {"$ref": "#/$defs/Source"}
    source_schema = schema["$defs"]["Source"]
    assert source_schema["then"] == {"minLength": 1}
    assert source_schema["else"]["properties"]["kind"]["enum"] == ["table", "file"]
    assert source_schema["else"]["then"] == {"$ref": "#/$defs/TableSource"}
    assert source_schema["else"]["else"]["then"] == {"$ref": "#/$defs/FileSource"}
    file_schema = schema["$defs"]["FileSource"]
    assert file_schema["properties"]["format"]["enum"] == ["parquet"]
    assert (
        file_schema["properties"]["locations"]["items"]["pattern"]
        == (OssieFileSource.model_json_schema()["properties"]["locations"]["items"]["pattern"])
    )
    assert file_schema["required"] == [
        "kind",
        "format",
        "locations",
    ]


@pytest.mark.parametrize(
    "source",
    [
        {"kind": "file", "format": "csv", "locations": ["s3://bucket/events.csv"]},
        {"kind": "file", "format": "iceberg", "locations": ["s3://bucket/events.parquet"]},
        {"kind": "file", "format": "delta", "locations": ["s3://bucket/events.parquet"]},
        {"kind": "file", "format": "hudi", "locations": ["s3://bucket/events.parquet"]},
        {"kind": "file", "format": "PARQUET", "locations": ["s3://bucket/events.parquet"]},
        {"kind": "file"},
        {"kind": "file", "format": "parquet"},
        {"kind": "file", "locations": ["s3://bucket/events.parquet"]},
        {"kind": "file", "format": "parquet", "locations": "s3://bucket/events.parquet"},
        {"kind": "file", "format": "parquet", "locations": [42]},
        {"kind": "file", "format": "parquet", "locations": []},
        {"kind": "file", "format": "", "locations": ["s3://bucket/events.parquet"]},
        {"kind": "file", "format": "parquet", "locations": [""]},
        {"kind": "table", "format": "parquet", "locations": ["s3://bucket/events.parquet"]},
        {
            "kind": "file",
            "format": "parquet",
            "locations": ["s3://bucket/events.parquet"],
            "unknown": True,
        },
    ],
)
def test_invalid_file_dataset_source_is_rejected(source: dict) -> None:
    with pytest.raises(ValidationError):
        OssieDataset.model_validate({"name": "events", "source": source})


@pytest.mark.parametrize(
    "location",
    [
        "events.parquet",
        "/tmp/events.parquet",
        "s3:events.parquet",
        "s3:///events.parquet",
        "s3://bucket",
        "s3://bucket/orders/",
        "s3://bucket/orders/**/*.parquet",
        "s3://bucket/orders/part**.parquet",
        "s3://bucket/orders/{a,b}.parquet",
        "s3://bucket/orders/[ab].parquet",
        "s3://bucket/orders/part?.parquet",
        "https://example.test/events.parquet?token=example",
        "https://user:password@example.test/events.parquet",
        "https://example.test/events.parquet#fragment",
        "s3://bucket/orders/part 1.parquet",
        "s3://bucket/orders/part%zz.parquet",
        "s3://bucket/orders/part.parquet\n",
    ],
)
def test_invalid_file_location_is_rejected(location: str) -> None:
    with pytest.raises(ValidationError):
        OssieFileSource(kind="file", format="parquet", locations=[location])


@pytest.mark.parametrize(
    "location",
    [
        "file:///tmp/orders.parquet",
        "s3://bucket/orders/year=*/part-*.parquet",
        "gs://bucket/orders/part%20one.parquet",
        "https://example.test:443/orders/part%2A.parquet",
        "https://[::1]/orders/part.parquet",
        "s3://bucket/orders/part*.parquet",
        "s3://bucket/orders/part%2A.parquet",
        "s3://bucket/orders/part%2A%2A.parquet",
        "s3://bucket/orders/part%2A*.parquet",
        "s3://bucket/orders/part*%2A.parquet",
    ],
)
def test_portable_file_location_is_accepted(location: str) -> None:
    source = OssieFileSource(kind="file", format="parquet", locations=[location])
    assert source.locations == [location]


# ---------------------------------------------------------------------------
# Extended metadata tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("enum", "definition", "owner", "prop"),
    [
        (OssieDefaultAggregation, "DefaultAggregation", "FieldExtendedMetadata", "default_aggregation"),
        (OssieTimeGranularity, "DefaultTimeGranularity", "FieldExtendedMetadata", "default_time_granularity"),
        (OssieDesiredDirection, "DesiredDirection", "MetricExtendedMetadata", "desired_direction"),
    ],
    ids=["default_aggregation", "default_time_granularity", "desired_direction"],
)
def test_extended_metadata_enums_match_core_schema(enum: type[Enum], definition: str, owner: str, prop: str) -> None:
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    schema = json.loads(schema_path.read_text())

    assert [member.value for member in enum] == schema["$defs"][definition]["enum"]
    assert schema["$defs"][owner]["properties"][prop] == {"$ref": f"#/$defs/{definition}"}


def test_extended_metadata_properties_match_core_schema() -> None:
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    defs = json.loads(schema_path.read_text())["$defs"]

    assert defs["Field"]["properties"]["extended_metadata"] == {"$ref": "#/$defs/FieldExtendedMetadata"}
    assert defs["Metric"]["properties"]["extended_metadata"] == {"$ref": "#/$defs/MetricExtendedMetadata"}
    assert set(OssieFieldExtendedMetadata.model_fields) == set(defs["FieldExtendedMetadata"]["properties"])
    assert set(OssieMetricExtendedMetadata.model_fields) == set(defs["MetricExtendedMetadata"]["properties"])


def _with_extended_metadata(document_data: dict) -> dict:
    document_data["datasets"][0]["fields"][0].update(
        display_name="Occurred At",
        extended_metadata={
            "default_aggregation": "none",
            "default_time_granularity": "auto",
            "hidden": True,
            "group_labels": ["Activity", "Timestamps"],
        },
    )
    document_data["metrics"][0].update(
        display_name="Revenue",
        extended_metadata={"desired_direction": "higher_is_better", "hidden": False, "group_labels": ["Revenue"]},
    )
    return document_data


def test_extended_metadata_round_trips(document_data: dict) -> None:
    expected = _with_extended_metadata(document_data)
    document = OssieSemanticModel.model_validate(expected)
    field = document.datasets[0].fields[0]
    metric = document.metrics[0]

    assert field.display_name == "Occurred At"
    assert field.extended_metadata.default_aggregation is OssieDefaultAggregation.NONE
    assert field.extended_metadata.default_time_granularity is OssieTimeGranularity.AUTO
    assert metric.extended_metadata.desired_direction is OssieDesiredDirection.HIGHER_IS_BETTER

    for serialized in (json.loads(document.to_ossie_json()), yaml.safe_load(document.to_ossie_yaml())):
        assert serialized["datasets"][0]["fields"][0] == expected["datasets"][0]["fields"][0]
        assert serialized["metrics"][0] == expected["metrics"][0]
    assert OssieSemanticModel.from_ossie_yaml(document.to_ossie_yaml()) == document


def test_none_aggregation_is_distinct_from_unset(document_data: dict) -> None:
    """`none` says do not aggregate implicitly; omitting the property says nothing."""
    document_data["datasets"][0]["fields"][0]["extended_metadata"] = {"hidden": False}
    unset = OssieSemanticModel.model_validate(document_data)
    assert unset.datasets[0].fields[0].extended_metadata.default_aggregation is None
    assert "default_aggregation" not in json.loads(unset.to_ossie_json())["datasets"][0]["fields"][0]["extended_metadata"]

    document_data["datasets"][0]["fields"][0]["extended_metadata"]["default_aggregation"] = "none"
    explicit = OssieSemanticModel.model_validate(document_data)
    serialized = json.loads(explicit.to_ossie_json())["datasets"][0]["fields"][0]["extended_metadata"]
    assert serialized["default_aggregation"] == "none"


@pytest.mark.parametrize(
    ("prop", "value"),
    [
        ("default_aggregation", "std_deviation"),
        ("default_aggregation", "SUM"),
        ("default_time_granularity", "hour"),
        ("desired_direction", "up"),
    ],
)
def test_extended_metadata_enums_reject_unknown_values(document_data: dict, prop: str, value: str) -> None:
    target = document_data["metrics"][0] if prop == "desired_direction" else document_data["datasets"][0]["fields"][0]
    target["extended_metadata"] = {prop: value}

    with pytest.raises(ValidationError):
        OssieSemanticModel.model_validate(document_data)


@pytest.mark.parametrize(
    ("owner", "prop", "value"),
    [
        ("field", "desired_direction", "higher_is_better"),
        ("metric", "default_aggregation", "sum"),
        ("metric", "default_time_granularity", "month"),
    ],
)
def test_extended_metadata_rejects_a_property_of_the_other_object(document_data: dict, owner: str, prop: str, value: str) -> None:
    target = document_data["metrics"][0] if owner == "metric" else document_data["datasets"][0]["fields"][0]
    target["extended_metadata"] = {prop: value}

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(document_data)
    assert any(item["type"] == "extra_forbidden" and item["loc"][-1] == prop for item in error.value.errors())


@pytest.mark.parametrize("prop", ["default_aggregation", "default_time_granularity", "hidden", "group_labels"])
def test_extended_metadata_properties_are_not_accepted_at_the_top_level(document_data: dict, prop: str) -> None:
    document_data["datasets"][0]["fields"][0][prop] = ["g"] if prop == "group_labels" else "sum"

    with pytest.raises(ValidationError) as error:
        OssieSemanticModel.model_validate(document_data)
    assert any(item["type"] == "extra_forbidden" and item["loc"][-1] == prop for item in error.value.errors())


@pytest.mark.parametrize("model", [OssieFieldExtendedMetadata, OssieMetricExtendedMetadata])
@pytest.mark.parametrize("value", ["yes", "true", 1, 0, 1.0])
def test_hidden_rejects_values_the_schema_rejects(model: type[BaseModel], value: object) -> None:
    """`hidden` is a schema `boolean`; see test_is_time_rejects_values_the_schema_rejects."""
    with pytest.raises(ValidationError) as error:
        model.model_validate({"hidden": value})
    assert any(item["loc"] == ("hidden",) for item in error.value.errors())


def test_dataset_scoped_metrics_accept_extended_metadata(document_data: dict) -> None:
    """Dataset-scoped and model-scoped metrics share one model, so both accept the properties."""
    document_data["datasets"][0]["metrics"] = [
        {
            "name": "event_count",
            "expression": {"sql": "COUNT(occurred_at)"},
            "display_name": "Events",
            "extended_metadata": {"desired_direction": "neutral", "hidden": True, "group_labels": ["Activity"]},
        }
    ]

    document = OssieSemanticModel.model_validate(document_data)

    metric = document.datasets[0].metrics[0]
    assert metric.display_name == "Events"
    assert metric.extended_metadata.desired_direction is OssieDesiredDirection.NEUTRAL
    assert type(metric) is type(document.metrics[0])
