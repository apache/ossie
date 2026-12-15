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
from typing import Any

import pytest
import yaml
from pydantic import ValidationError, ValidationInfo, model_validator

from ossie import OssieSemanticModel

_YAML_MODEL = """\
version: 0.3.0.dev0
name: sales
datasets:
  - name: orders
    source: production.orders
"""


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (_YAML_MODEL + "name: other\n", "name"),
        (_YAML_MODEL + "    source: staging.orders\n", "source"),
        (
            _YAML_MODEL.replace("source: production.orders", "source: []\n    source: production.orders"),
            "source",
        ),
        (_YAML_MODEL + '    "source": staging.orders\n', "source"),
        (_YAML_MODEL + "    !!str source: staging.orders\n", "source"),
        (
            _YAML_MODEL + "datasets: [{name: customers, source: production.customers}]\n",
            "datasets",
        ),
        (_YAML_MODEL + "ai_context: {note: first, note: second}\n", "note"),
        (_YAML_MODEL + "ai_context: {metadata: {yes: first, true: second}}\n", True),
        (_YAML_MODEL + "ai_context: {metadata: {1: first, 01: second}}\n", 1),
        (_YAML_MODEL + 'ai_context: {=: first, "=": second}\n', "="),
        (_YAML_MODEL + "ai_context: {<<: {note: first, note: second}}\n", "note"),
        (
            _YAML_MODEL + "ai_context: {<<: {note: first}, <<: {note: a, note: b}}\n",
            "note",
        ),
        (
            _YAML_MODEL + "ai_context: {<<: {note: a, note: b}, <<: {note: last}}\n",
            "note",
        ),
        (
            _YAML_MODEL + "ai_context: {note: first, <<: {}, <<: {}, note: last}\n",
            "note",
        ),
        (
            _YAML_MODEL + 'ai_context: {<<: {}, "<<": first, !!str <<: last}\n',
            "<<",
        ),
        (
            _YAML_MODEL
            + """\
metrics:
  - name: revenue
    expression:
      nonportable_dialects:
        - dialect: ANSI_SQL
          expression: SUM(orders.amount)
          expression: AVG(orders.amount)
""",
            "expression",
        ),
    ],
)
def test_yaml_rejects_duplicate_keys(text: str, key: str | bool | int) -> None:
    with pytest.raises(yaml.constructor.ConstructorError, match="duplicate key") as error:
        OssieSemanticModel.from_ossie_yaml(text)

    assert f"duplicate key {key!r}" in str(error.value)
    assert error.value.context_mark is not None
    assert error.value.problem_mark is not None


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (
            ('{"version":"0.3.0.dev0","name":"sales","name":"other","datasets":[{"name":"orders","source":"orders"}]}'),
            "name",
        ),
        (
            (
                '{"version":"0.3.0.dev0","name":"sales","datasets":['
                '{"name":"orders","source":"production.orders",'
                '"source":"staging.orders"}]}'
            ),
            "source",
        ),
        (
            ('{"version":"0.3.0.dev0","name":"sales","datasets":[{"name":"orders","source":[],"source":"orders"}]}'),
            "source",
        ),
        (
            ('{"version":"0.3.0.dev0","name":"sales","datasets":[{"name":"orders","source":"orders","\\u0073ource":"other"}]}'),
            "source",
        ),
        (
            ('{"version":"0.3.0.dev0","name":"sales","datasets":[],"datasets":[{"name":"orders","source":"orders"}]}'),
            "datasets",
        ),
        (
            (
                '{"version":"0.3.0.dev0","name":"sales",'
                '"datasets":[{"name":"orders","source":"orders"}],'
                '"ai_context":{"metadata":{"note":1,"note":2}}}'
            ),
            "note",
        ),
        (
            (
                '{"version":"0.3.0.dev0","name":"sales",'
                '"datasets":[{"name":"orders","source":"orders"}],'
                '"metrics":[{"name":"revenue","expression":{"nonportable_dialects":['
                '{"dialect":"ANSI_SQL","expression":"SUM(orders.amount)",'
                '"expression":"AVG(orders.amount)"}]}}]}'
            ),
            "expression",
        ),
    ],
)
@pytest.mark.parametrize("format_name", ["json", "yaml"])
def test_json_rejects_duplicate_keys(text: str, key: str, format_name: str) -> None:
    # JSON is also accepted by the YAML entry point.
    parse = getattr(OssieSemanticModel, f"from_ossie_{format_name}")
    with pytest.raises((ValueError, yaml.constructor.ConstructorError), match="duplicate key") as error:
        parse(text)

    assert key in str(error.value)


def test_yaml_duplicate_key_diagnostic_identifies_both_locations() -> None:
    with pytest.raises(yaml.constructor.ConstructorError) as error:
        OssieSemanticModel.from_ossie_yaml(_YAML_MODEL + "    source: staging.orders\n")

    assert error.value.context_mark.line == 3
    assert error.value.problem_mark.line == 5
    assert error.value.problem_mark.column == 4


def test_yaml_merge_overrides_and_reused_aliases_are_preserved() -> None:
    text = (
        _YAML_MODEL
        + """\
ai_context:
  first: &first {note: original, other: kept}
  second: &second {<<: *first, note: overridden}
  third: {<<: *second}
  fourth: *second
  sequence: {<<: [*second, *first]}
  literal: {<<: *first, "<<": literal}
  numeric: {"1": string, 1: number}
"""
    )
    document = OssieSemanticModel.from_ossie_yaml(text)
    metadata = document.ai_context.model_dump()

    assert metadata["first"] == {"note": "original", "other": "kept"}
    for name in ("second", "third", "fourth", "sequence"):
        assert metadata[name] == {"note": "overridden", "other": "kept"}
    assert metadata["literal"] == {"note": "original", "other": "kept", "<<": "literal"}
    assert metadata["numeric"] == {"1": "string", 1: "number"}


@pytest.mark.parametrize(
    ("mapping", "expected"),
    [
        ("{<<: {note: first}, <<: {note: second}}", "second"),
        ("{<<: [{note: first}, {note: second}]}", "first"),
        ("{note: local, <<: {note: first}, <<: {note: second}}", "local"),
        ("{<<: {note: first}, note: local, <<: {note: second}}", "local"),
        ("{<<: {note: first}, <<: {note: second}, note: local}", "local"),
    ],
)
def test_yaml_merge_precedence_is_preserved(mapping: str, expected: str) -> None:
    text = _YAML_MODEL + f"ai_context: {mapping}\n"

    document = OssieSemanticModel.from_ossie_yaml(text)

    assert document.ai_context.note == expected
    assert document.ai_context.model_dump(exclude_unset=True) == {"note": expected}


def test_yaml_repeated_merge_aliases_are_preserved() -> None:
    text = (
        _YAML_MODEL
        + """\
ai_context:
  first: &first {note: original, other: kept}
  second: &second {note: replaced}
  merged: &merged {<<: *first, <<: *second}
  reused: *merged
  sequence: {<<: [*second, *first]}
  literal: {<<: *first, <<: *second, "<<": literal}
"""
    )
    document = OssieSemanticModel.from_ossie_yaml(text)

    assert document.ai_context.first == {"note": "original", "other": "kept"}
    assert document.ai_context.second == {"note": "replaced"}
    for name in ("merged", "reused", "sequence"):
        assert getattr(document.ai_context, name) == {"note": "replaced", "other": "kept"}
    assert document.ai_context.literal == {
        "note": "replaced",
        "other": "kept",
        "<<": "literal",
    }


@pytest.mark.parametrize("key", ["=", '!!value "="'])
def test_yaml_value_keys_are_preserved_in_mappings_and_merges(key: str) -> None:
    text = _YAML_MODEL + (
        f"ai_context:\n  original: &original {{{key}: first}}\n  merged: {{<<: *original, {key}: second}}\n  reused: *original\n"
    )

    document = OssieSemanticModel.from_ossie_yaml(text)
    assert document.ai_context.original == {"=": "first"}
    assert document.ai_context.merged == {"=": "second"}
    assert document.ai_context.reused == {"=": "first"}


def test_same_key_in_separate_objects_is_preserved() -> None:
    data = {
        "version": "0.3.0.dev0",
        "name": "sales",
        "datasets": [
            {"name": "orders", "source": "production.orders"},
            {"name": "customers", "source": "production.customers"},
        ],
        "ai_context": {"first": {"note": 1}, "second": {"note": 2}},
    }
    for parse, text in (
        (OssieSemanticModel.from_ossie_json, json.dumps(data)),
        (OssieSemanticModel.from_ossie_yaml, yaml.safe_dump(data)),
    ):
        document = parse(text)
        assert json.loads(document.to_ossie_json()) == data


@pytest.mark.parametrize(
    ("load", "dump"),
    [
        (OssieSemanticModel.from_ossie_yaml, yaml.safe_dump),
        (OssieSemanticModel.from_ossie_json, json.dumps),
    ],
    ids=["yaml", "json"],
)
def test_a_leading_byte_order_mark_is_skipped(load, dump) -> None:
    data = yaml.safe_load(_YAML_MODEL)

    document = load("\ufeff" + dump(data))
    assert json.loads(document.to_ossie_json()) == data


def test_json_entry_point_still_requires_json() -> None:
    with pytest.raises(json.JSONDecodeError):
        OssieSemanticModel.from_ossie_json(_YAML_MODEL)


@pytest.mark.parametrize("key", ["[first, second]", "{first: second}"])
def test_yaml_collection_keys_still_raise_a_constructor_error(key: str) -> None:
    text = _YAML_MODEL + f"ai_context: {{{key}: value}}\n"

    with pytest.raises(yaml.constructor.ConstructorError, match="unhashable key"):
        OssieSemanticModel.from_ossie_yaml(text)


def test_json_number_and_boolean_types_are_preserved() -> None:
    text = (
        '{"version":"0.3.0.dev0","name":"sales",'
        '"datasets":[{"name":"orders","source":"orders"}],'
        '"ai_context":{"number":1e3,"flag":true,"missing":null}}'
    )

    document = OssieSemanticModel.from_ossie_json(text)
    assert document.ai_context.number == 1000.0
    assert isinstance(document.ai_context.number, float)
    assert document.ai_context.flag is True
    assert document.ai_context.missing is None


@pytest.mark.parametrize(
    ("load", "dump"),
    [
        (OssieSemanticModel.from_ossie_yaml, yaml.safe_dump),
        (OssieSemanticModel.from_ossie_json, json.dumps),
    ],
    ids=["yaml", "json"],
)
def test_unequal_relationship_columns_are_rejected_with_the_relationship_name(load, dump) -> None:
    data = yaml.safe_load(_YAML_MODEL)
    data["relationships"] = [
        {"name": "ok", "from": "orders", "to": "orders", "from_columns": ["a", "b"], "to_columns": ["x", "y"]},
        {"name": "uneven", "from": "orders", "to": "orders", "from_columns": ["a", "b"], "to_columns": ["x"]},
    ]
    with pytest.raises(ValidationError) as exc_info:
        load(dump(data))

    (error,) = exc_info.value.errors()
    assert error["loc"] == ("relationships", 1)
    assert error["msg"].endswith(
        "relationship 'uneven': from_columns (2) and to_columns (1) must have the same number of columns"
    )


@pytest.mark.parametrize(
    ("load", "dump"),
    [(OssieSemanticModel.from_ossie_yaml, yaml.safe_dump), (OssieSemanticModel.from_ossie_json, json.dumps)],
    ids=["yaml", "json"],
)
def test_relationship_python_name_is_only_for_python_input(load, dump) -> None:
    data = yaml.safe_load(_YAML_MODEL)
    data["relationships"] = [
        {"name": "parent", "from_dataset": "orders", "to": "orders", "from_columns": ["parent_id"], "to_columns": ["id"]}
    ]
    data["nonportable_extensions"] = [{"vendor_name": "demo", "data": {"from_dataset": "orders"}}]

    model = OssieSemanticModel.model_validate(data)
    assert model.relationships[0].from_dataset == "orders"
    with pytest.raises(ValidationError, match="from_dataset") as exc:
        load(dump(data))
    (error,) = exc.value.errors()
    assert error["loc"] == ("relationships", 0)
    assert error["msg"].endswith("relationship 'parent': use 'from' instead of the Python field name 'from_dataset'")

    relationship = data["relationships"][0]
    relationship["from"] = relationship.pop("from_dataset")
    assert load(dump(data)) == model


@pytest.mark.parametrize(
    ("load", "dump"),
    [(OssieSemanticModel.from_ossie_yaml, yaml.safe_dump), (OssieSemanticModel.from_ossie_json, json.dumps)],
    ids=["yaml", "json"],
)
def test_relationship_with_both_keys_is_told_to_drop_the_python_name(load, dump) -> None:
    data = yaml.safe_load(_YAML_MODEL)
    data["relationships"] = [
        {
            "name": "parent",
            "from": "orders",
            "from_dataset": "orders",
            "to": "orders",
            "from_columns": ["parent_id"],
            "to_columns": ["id"],
        }
    ]
    with pytest.raises(ValidationError) as exc:
        load(dump(data))
    (error,) = exc.value.errors()
    assert error["loc"] == ("relationships", 0)
    assert error["msg"].endswith("relationship 'parent': remove the Python field name 'from_dataset'; 'from' is already set")


@pytest.mark.parametrize(
    ("dump", "load"),
    [
        (OssieSemanticModel.to_ossie_yaml, OssieSemanticModel.from_ossie_yaml),
        (OssieSemanticModel.to_ossie_json, OssieSemanticModel.from_ossie_json),
    ],
    ids=["yaml", "json"],
)
def test_output_without_aliases_is_not_a_loadable_document(dump, load) -> None:
    data = yaml.safe_load(_YAML_MODEL)
    data["relationships"] = [
        {"name": "parent", "from": "orders", "to": "orders", "from_columns": ["parent_id"], "to_columns": ["id"]}
    ]
    model = OssieSemanticModel.model_validate(data)
    with pytest.raises(ValidationError, match="from_dataset"):
        load(dump(model, by_alias=False))


class _ContextReadingModel(OssieSemanticModel):
    @model_validator(mode="before")
    @classmethod
    def _read_context(cls, data: Any, info: ValidationInfo) -> Any:
        (info.context or {}).get("flag")
        return data


@pytest.mark.parametrize(
    ("load", "dump"),
    [(_ContextReadingModel.from_ossie_yaml, yaml.safe_dump), (_ContextReadingModel.from_ossie_json, json.dumps)],
    ids=["yaml", "json"],
)
def test_subclass_validators_can_read_the_loader_context_as_a_dict(load, dump) -> None:
    data = yaml.safe_load(_YAML_MODEL)
    data["relationships"] = [
        {"name": "parent", "from": "orders", "to": "orders", "from_columns": ["parent_id"], "to_columns": ["id"]}
    ]
    assert load(dump(data)).relationships[0].from_dataset == "orders"


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("!!set {a: null}", "the root"),
        (_YAML_MODEL.replace("name: sales", "name: !!binary c2FsZXM="), "name"),
        (_YAML_MODEL + "    primary_key: !!set {a: null, b: null}\n", "datasets[0].primary_key"),
        (_YAML_MODEL + "ai_context: {synonyms: !!set {a: null}}\n", "ai_context.synonyms"),
        (
            _YAML_MODEL + "relationships:\n"
            "- name: parent\n"
            "  from: orders\n"
            "  to: orders\n"
            "  from_columns: !!set {parent_id: null, region: null}\n"
            "  to_columns: [id, region]\n",
            "relationships[0].from_columns",
        ),
    ],
)
def test_document_loader_rejects_yaml_values_that_pydantic_coerces(text: str, path: str) -> None:
    with pytest.raises(ValueError, match="JSON cannot represent") as error:
        OssieSemanticModel.from_ossie_yaml(text)
    assert path in str(error.value)


@pytest.mark.parametrize(
    ("text", "listed"),
    [
        (_YAML_MODEL + "description: 2024-01-01\n", "description (date)"),
        (_YAML_MODEL + "description: 2024-01-01 10:00:00\n", "description (datetime)"),
        (_YAML_MODEL.replace("name: sales", "name: !!binary c2FsZXM="), "name (bytes)"),
        ("!!set {a: null}", "the root (set)"),
    ],
)
def test_document_loader_names_the_type_it_rejects(text: str, listed: str) -> None:
    """An unquoted date looks like a string in the source; the diagnostic says what YAML read."""
    with pytest.raises(ValueError) as error:
        OssieSemanticModel.from_ossie_yaml(text)
    assert str(error.value) == f"property holds a value JSON cannot represent, so it cannot round-trip: {listed}"


def test_document_loader_names_a_non_finite_root() -> None:
    with pytest.raises(ValueError) as error:
        OssieSemanticModel.from_ossie_yaml(".inf")
    assert str(error.value) == "property holds a number JSON cannot represent, so it cannot round-trip: the root"


def test_python_construction_still_accepts_bytes_and_sets() -> None:
    data = yaml.safe_load(_YAML_MODEL)
    data["name"] = b"sales"
    data["datasets"][0]["primary_key"] = {"id"}

    model = OssieSemanticModel.model_validate(data)
    assert model.name == "sales"
    assert model.datasets[0].primary_key == ["id"]
