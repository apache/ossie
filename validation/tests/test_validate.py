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

import contextlib
import copy
import json
import logging
import os
import re
import sys
import threading
import urllib.request
from datetime import UTC, date, datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

# validate.py exits at import time when its dependencies are missing, which
# would abort the whole pytest session during collection — skip instead.
yaml = pytest.importorskip("yaml")
pytest.importorskip("jsonschema")

_VALIDATE_PATH = Path(__file__).parents[1] / "validate.py"
_SPEC = spec_from_file_location("ossie_validate", _VALIDATE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_VALIDATE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_VALIDATE)

validate_references = _VALIDATE.validate_references
validate_key_declarations = _VALIDATE.validate_key_declarations
validate_relationship_column_arity = _VALIDATE.validate_relationship_column_arity


@pytest.fixture
def core_schema() -> dict:
    schema_path = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    return json.loads(schema_path.read_text())


@pytest.mark.parametrize("number", ["1e3", "1E+3", "1.0e3"])
def test_json_numeric_name_fails_the_string_check(tmp_path, core_schema, capsys, number):
    path = tmp_path / "model.json"
    model = {"version": "0.3.0.dev0", "name": number, "datasets": [{"name": "orders", "source": "orders"}]}
    text = json.dumps(model)
    path.write_text(text)
    assert _VALIDATE.validate_file(path, core_schema)

    path.write_text(text.replace(json.dumps(number), number))
    assert not _VALIDATE.validate_file(path, core_schema)
    assert "is not of type 'string'" in capsys.readouterr().out


@pytest.mark.parametrize("content", ['{"name":"a","name":"b"}', '{"name":NaN}', '{"name":"a",}'])
def test_invalid_json_reports_the_file_without_falling_back_to_yaml(tmp_path, core_schema, capsys, content):
    path = tmp_path / "model.json"
    path.write_text(content)
    assert not _VALIDATE.validate_file(path, core_schema)
    assert f"Invalid JSON: {path}" in capsys.readouterr().out


def test_referenced_json_keeps_exponent_numbers(tmp_path):
    path = tmp_path / "model.json"
    path.write_text('{"name":"sales","threshold":1e-7}')
    reference = {"name": "sales", "iri": path.name}
    document, errors = _VALIDATE.resolve_document_reference(reference, tmp_path, "semantic_model_ref")
    assert not errors
    assert document["threshold"] == 1e-7


def test_json_with_a_byte_order_mark_is_read_like_yaml(tmp_path, core_schema):
    # PyYAML skips a leading BOM; RFC 8259 lets a JSON parser do the same.
    model = {"version": "0.3.0.dev0", "name": "sales", "datasets": [{"name": "orders", "source": "orders"}]}
    path = tmp_path / "model.json"
    path.write_text("\ufeff" + json.dumps(model), encoding="utf-8")
    assert _VALIDATE.validate_file(path, core_schema)

    reference = {"name": "sales", "iri": path.name}
    document, errors = _VALIDATE.resolve_document_reference(reference, tmp_path, "semantic_model_ref")
    assert not errors
    assert document == model


def test_json_byte_order_mark_is_skipped_only_at_the_start(tmp_path, core_schema, capsys):
    path = tmp_path / "model.json"
    path.write_text('\ufeff\ufeff{"name":"sales"}', encoding="utf-8")
    assert not _VALIDATE.validate_file(path, core_schema)
    assert f"Invalid JSON: {path}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("content", "error_path"),
    [
        ("", "(root)"),
        ("[]\n", "(root)"),
        ("scalar\n", "(root)"),
        ("semantic_model: invalid\n", "(root)"),
    ],
)
def test_schema_invalid_documents_report_errors_without_traceback(
    content: str,
    error_path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model_path = tmp_path / "model.yaml"
    model_path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["validate.py", str(model_path)])

    with pytest.raises(SystemExit) as raised:
        _VALIDATE.main()

    output = capsys.readouterr().out
    assert raised.value.code == 1
    assert f"[Schema] {error_path}:" in output
    assert "Semantic checks skipped until schema errors are fixed." in output


def test_schema_errors_defer_semantic_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model_path = tmp_path / "model.yaml"
    model_path.write_text(
        "version: 0.3.0.dev0\n"
        "name: sales\n"
        "unknown: true\n"
        "datasets:\n"
        "  - name: orders\n"
        "    source: db.orders\n"
        "  - name: orders\n"
        "    source: db.orders_archive\n"
        "relationships:\n"
        "  - name: orders_to_customers\n"
        "    from: orders\n"
        "    to: customers\n"
        "    from_columns: [customer_id]\n"
        "    to_columns: [id]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["validate.py", str(model_path)])

    with pytest.raises(SystemExit) as raised:
        _VALIDATE.main()

    output = capsys.readouterr().out
    assert raised.value.code == 1
    assert "[Schema] (root):" in output
    assert "Semantic checks skipped until schema errors are fixed." in output
    assert "[Unique]" not in output
    assert "[Reference]" not in output


def _document(datasets: list[dict], relationships: list[dict]) -> dict:
    # Deep-copied so a test can edit the document it gets back without
    # changing the module-level fixtures below for every test after it.
    return {
        "version": "0.3.0.dev0",
        "name": "m",
        "datasets": copy.deepcopy(datasets),
        "relationships": copy.deepcopy(relationships),
    }


def _expression_in(text: str, dialect: str) -> dict:
    """Build an expression object: OSSIE_SQL_2026 is the top-level `sql`, any other dialect an entry."""
    if dialect == "OSSIE_SQL_2026":
        return {"sql": text}
    return {"nonportable_dialects": [{"dialect": dialect, "expression": text}]}


def _field(name: str, expression: str | None = None, dialect: str = "ANSI_SQL") -> dict:
    """Build a field defined by one expression; by default the same-named source column."""
    return {"name": name, "expression": _expression_in(name if expression is None else expression, dialect)}


_CUSTOMERS = {
    "name": "customers",
    "source": "db.s.customers",
    "primary_key": ["id"],
    "unique_keys": [["email"]],
    "fields": [_field("id"), _field("email"), _field("region"), _field("tenant_id")],
}

_ORDERS = {
    "name": "orders",
    "source": "db.s.orders",
    "fields": [_field("customer_id"), _field("product_id"), _field("variant_id")],
}


def test_accepts_a_single_root_model(core_schema: dict) -> None:
    document = _document([_ORDERS, _CUSTOMERS], [])

    assert _VALIDATE.validate_schema(document, core_schema) == []


@pytest.fixture
def offline(monkeypatch):
    def reject_request(*args, **kwargs):
        pytest.fail("Schema validation must not make HTTP requests")

    monkeypatch.setattr(urllib.request, "urlopen", reject_request)
    monkeypatch.setattr("jsonschema.validators.urlopen", reject_request, raising=False)


@pytest.mark.parametrize(
    "uri",
    [
        "https://github.com/apache/ossie/core-spec/ossie-schema.json",
        "https://raw.githubusercontent.com/apache/ossie/main/core-spec/ossie-schema.json",
    ],
)
@pytest.mark.parametrize(
    "fragment, document",
    [
        ("", _document([_ORDERS], [])),
        ("#/$defs/AIContext", {"instructions": "Use for sales analysis"}),
    ],
)
def test_core_schema_references_resolve_offline(offline, uri, fragment, document):
    assert _VALIDATE.validate_schema(document, {"$ref": uri + fragment}) == []


def test_unresolvable_reference_is_a_validation_error(offline):
    uri = "https://example.invalid/unknown-schema.json"

    errors = _VALIDATE.validate_schema({}, {"$ref": uri})

    assert errors == [f"[Schema] Cannot resolve schema reference: {uri}"]


def test_rejects_empty_root_datasets(core_schema: dict) -> None:
    errors = _VALIDATE.validate_schema(_document([], []), core_schema)

    assert errors == ["[Schema] datasets: [] should be non-empty"]


@pytest.mark.parametrize(
    "keys, expected",
    [
        ({"primary_key": ["id", "id"]}, "primary_key: ['id', 'id']"),
        ({"unique_keys": [["id", "id"]]}, "unique_keys -> 0: ['id', 'id']"),
    ],
    ids=["primary_key", "one key twice over a field"],
)
def test_rejects_a_key_that_names_a_field_twice(core_schema: dict, keys, expected) -> None:
    """A key is a set of fields: repeating one declares fewer columns than it looks like."""
    customers = {**_CUSTOMERS, **keys}

    errors = _VALIDATE.validate_schema(_document([_ORDERS, customers], []), core_schema)

    assert errors == [f"[Schema] datasets -> 1 -> {expected} has non-unique elements"]


def test_accepts_a_unique_key_definition_written_twice(core_schema: dict) -> None:
    """The list of definitions carries no `uniqueItems`, deliberately.

    A definition written twice states nothing untrue, and a schema error stops
    the semantic checks, so the author would lose every reference and SQL
    diagnostic over a redundancy. validate_key_declarations warns instead; this
    asserts that hand-off rather than assuming it.
    """
    customers = {**_CUSTOMERS, "unique_keys": [["email"], ["email"]]}
    document = _document([_ORDERS, customers], [])

    assert _VALIDATE.validate_schema(document, core_schema) == []

    errors = validate_key_declarations(document)
    assert errors == [
        "[Unique] Warning: Dataset 'customers' in model 'm': unique_keys ['email'] declares the same key as unique_keys ['email']"
    ]
    assert all(isinstance(error, _VALIDATE.ValidationWarning) for error in errors)


def test_accepts_a_relationship_column_named_twice(core_schema: dict) -> None:
    """from_columns and to_columns correspond positionally, not as sets.

    One column of the from dataset may be compared with two columns of the to
    dataset, so neither array is constrained the way a key is.
    """
    relationship = {
        "name": "orders_to_customers",
        "from": "orders",
        "to": "customers",
        "from_columns": ["customer_id", "customer_id"],
        "to_columns": ["id", "tenant_id"],
    }

    document = _document([_ORDERS, _CUSTOMERS], [relationship])

    assert _VALIDATE.validate_schema(document, core_schema) == []


def _keyed(**keys) -> dict:
    """Return the customers dataset with its key declarations replaced."""
    return {**_CUSTOMERS, **keys}


def _declaring(*names: str) -> dict:
    """Return a customers dataset declaring exactly the fields named, in that order."""
    return {**_CUSTOMERS, "fields": [_field(name) for name in names]}


@pytest.mark.parametrize(
    "keys, expected",
    [
        ({"primary_key": ["id", "ID"]}, "primary_key names field 'id' more than once"),
        ({"unique_keys": [["email", "EMAIL"]]}, "unique_keys ['email', 'EMAIL'] names field 'email' more than once"),
    ],
    ids=["primary_key", "unique key"],
)
def test_rejects_a_key_that_names_one_field_under_two_spellings(keys, expected) -> None:
    """Key field names resolve case-insensitively, so these claim a column they lack.

    The schema's `uniqueItems` compares the strings, so only this check sees it.
    """
    errors = validate_key_declarations(_document([_ORDERS, _keyed(**keys)], []))

    assert errors == [f"[Unique] Dataset 'customers' in model 'm': {expected}"]


@pytest.mark.parametrize(
    "declared, named",
    [
        (["ID"], "ID"),
        (["Id"], "Id"),
    ],
    ids=["upper", "mixed"],
)
def test_a_repeated_key_entry_is_reported_as_the_field_it_resolves_to(declared, named):
    """Either spelling in the key folds onto the one the dataset declares."""
    dataset = {**_declaring(*declared), "primary_key": ["id", "ID"], "unique_keys": None}

    errors = validate_key_declarations(_document([_ORDERS, dataset], []))

    assert errors == [f"[Unique] Dataset 'customers' in model 'm': primary_key names field '{named}' more than once"]


@pytest.mark.parametrize(
    "keys, expected",
    [
        ({"primary_key": ["id", "ID"]}, "primary_key names field 'id' more than once"),
        ({"primary_key": ["ID", "Id"]}, "primary_key names field 'id' more than once"),
        (
            {"primary_key": ["id"], "unique_keys": [["ID"], ["Id"]]},
            "unique_keys ['Id'] declares the same key as unique_keys ['ID']",
        ),
    ],
    ids=["both spellings", "neither spelling declared first", "a key for each"],
)
def test_a_dataset_declaring_a_name_twice_in_two_cases_has_one_field(keys, expected):
    """Treat identifiers differing only in case as one field.

    Regular identifiers are case insensitive (expression_language.md), so
    `id`, `ID` and `Id` are one field however the dataset spells them.

    validate_unique_names compares field names as written and so does not report
    the duplicate declaration, but that gap does not make these two fields: the
    first declared is the one everything resolves to, per validate_field_shadowing.
    """
    dataset = {**_declaring("id", "ID"), "primary_key": None, "unique_keys": None, **keys}

    errors = validate_key_declarations(_document([_ORDERS, dataset], []))

    assert [error.removeprefix("[Unique] ").removeprefix("Warning: ") for error in errors] == [
        f"Dataset 'customers' in model 'm': {expected}"
    ]


@pytest.mark.parametrize(
    "keys",
    [
        {"primary_key": ["ghost", "GHOST"]},
        {"unique_keys": [["ghost"], ["GHOST"]]},
    ],
    ids=["one key", "a key for each"],
)
def test_says_nothing_about_a_key_entry_that_names_no_declared_field(keys) -> None:
    """Ignore a key entry that names no declared field.

    An undeclared entry names no field, so calling it a repeat of another
    entry would name a field the dataset does not have.

    validate_references is what reports it, which the assertion below checks
    rather than assumes.
    """
    dataset = {**_declaring("id"), "primary_key": None, "unique_keys": None, **keys}
    document = _document([_ORDERS, dataset], [])

    assert validate_key_declarations(document) == []
    assert any("undeclared field 'ghost'" in error for error in validate_references(document))


def test_reports_a_repeated_entry_alongside_an_empty_one() -> None:
    """An empty entry is validate_references' to report, and is dropped here.

    Dropping it rather than skipping the declaration keeps the entries around it
    compared, so one malformed key does not hide the other problem in it.
    """
    dataset = {**_declaring("id"), "primary_key": ["id", "ID", ""], "unique_keys": None}
    document = _document([_ORDERS, dataset], [])

    assert validate_key_declarations(document) == [
        "[Unique] Dataset 'customers' in model 'm': primary_key names field 'id' more than once"
    ]
    assert any("undeclared field ''" in error for error in validate_references(document))


@pytest.mark.parametrize(
    "unique_keys, repeat, first",
    [
        ([["id", "email"], ["email", "id"]], "['email', 'id']", "['id', 'email']"),
        ([["email"], ["EMAIL"]], "['EMAIL']", "['email']"),
    ],
    ids=["reordered", "recased"],
)
def test_warns_when_two_unique_keys_hold_the_same_fields(unique_keys, repeat, first) -> None:
    """A key is a set, so neither order nor case makes a second declaration a new key."""
    errors = validate_key_declarations(_document([_ORDERS, _keyed(unique_keys=unique_keys)], []))

    assert errors == [
        f"[Unique] Warning: Dataset 'customers' in model 'm': unique_keys {repeat} declares the same key as unique_keys {first}"
    ]
    assert all(isinstance(error, _VALIDATE.ValidationWarning) for error in errors)


def test_warns_when_a_yaml_alias_declares_a_unique_key_twice() -> None:
    """An alias makes one list object the value of two definitions.

    Definitions are compared by position rather than by identity, so the second
    is reported even though it is the first one over again.
    """
    document = _document([_ORDERS, _keyed(unique_keys=yaml.safe_load("[&k [email], *k]"))], [])
    declared = document["datasets"][1]["unique_keys"]
    assert declared[0] is declared[1]  # the alias survives _document's deep copy

    assert validate_key_declarations(document) == [
        "[Unique] Warning: Dataset 'customers' in model 'm': unique_keys ['email'] declares the same key as unique_keys ['email']"
    ]


@pytest.mark.parametrize(
    "keys",
    [
        {"unique_keys": [["id"]]},
        {"primary_key": ["id", "email"], "unique_keys": [["email", "id"]]},
    ],
    ids=["single column", "composite reordered"],
)
def test_accepts_a_unique_key_that_restates_the_primary_key(keys) -> None:
    """Accept a unique key that restates the primary key.

    DDL commonly declares both, and examples/tpcds_semantic_model.yaml does so
    in five datasets, so this is not reported.
    """
    assert validate_key_declarations(_document([_ORDERS, _keyed(**keys)], [])) == []


@pytest.mark.parametrize(
    "unique_keys",
    [
        [["email"], ["region"]],
        [["email"], ["email", "region"]],
    ],
    ids=["disjoint", "one a superset of the other"],
)
def test_accepts_unique_keys_that_hold_different_fields(unique_keys) -> None:
    """Only set equality is a repeat; a key that merely contains another is its own."""
    errors = validate_key_declarations(_document([_ORDERS, _keyed(unique_keys=unique_keys)], []))

    assert errors == []


def test_semantic_model_definition_does_not_require_document_version(core_schema: dict) -> None:
    # The reusable contents definition remains independent of document metadata.
    embedded_schema = {
        "$ref": "#/$defs/SemanticModel",
        "$defs": core_schema["$defs"],
    }
    model = _document([_ORDERS, _CUSTOMERS], [])
    del model["version"]

    assert _VALIDATE.validate_schema(model, embedded_schema) == []


@pytest.mark.parametrize("unknown_property", ["dataset", "owner", "dialects", "vendors"])
def test_rejects_unknown_root_properties(core_schema: dict, unknown_property: str) -> None:
    document = _document([_ORDERS], [])
    document[unknown_property] = "unexpected"

    errors = _VALIDATE.validate_schema(document, core_schema)

    assert any("Additional properties are not allowed" in error and unknown_property in error for error in errors)


@pytest.mark.parametrize("required_property", ["version", "name", "datasets"])
def test_requires_model_and_document_properties(core_schema: dict, required_property: str) -> None:
    document = _document([_ORDERS], [])
    del document[required_property]

    errors = _VALIDATE.validate_schema(document, core_schema)

    assert any(f"'{required_property}' is a required property" in error for error in errors)


@pytest.mark.parametrize("property_name", ["name", "datasets"])
def test_rejects_null_model_properties(core_schema: dict, property_name: str) -> None:
    document = _document([_ORDERS], [])
    document[property_name] = None

    errors = _VALIDATE.validate_schema(document, core_schema)

    assert any(f"[Schema] {property_name}:" in error for error in errors)


@pytest.mark.parametrize(
    "wrapped",
    [
        None,
        [],
        {"name": "one", "datasets": []},
        [{"name": "one", "datasets": []}],
        [{"name": "one", "datasets": []}, {"name": "two", "datasets": []}],
    ],
)
def test_rejects_legacy_or_object_wrappers(core_schema: dict, wrapped: object) -> None:
    document = {"version": "0.3.0.dev0", "semantic_model": wrapped}

    assert _VALIDATE.validate_schema(document, core_schema)

    # A wrapper must also be rejected when a valid root model is present.
    document.update(_document([_ORDERS], []))
    errors = _VALIDATE.validate_schema(document, core_schema)

    assert any("Additional properties are not allowed" in error and "semantic_model" in error for error in errors)


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        42,
        {"version": "0.3.0.dev0"},
        {"version": "0.3.0.dev0", "semantic_model": [{"name": "old", "datasets": []}]},
    ],
)
def test_semantic_checks_skip_non_model_payloads(data: object) -> None:
    assert _VALIDATE.validate_unique_names(data) == []
    assert validate_references(data) == []
    assert validate_relationship_column_arity(data) == []
    assert _VALIDATE.validate_sql(data) == []
    assert _VALIDATE.validate_metric_agreement(data) == []


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (["a", "a"], ["a"]),
        (["a", "a", "a"], ["a"]),
        (["a", "b", "a", "b", "a"], ["a", "b"]),
        (["a", "b", "b", "a"], ["a", "b"]),
        (["a", "b", "c"], []),
        ([], []),
    ],
    ids=[
        "twice",
        "three-times",
        "two-names-interleaved",
        "repeats-in-reverse-order",
        "all-unique",
        "empty",
    ],
)
def test_find_duplicates_reports_each_name_once(items: list[str], expected: list[str]) -> None:
    assert _VALIDATE.find_duplicates(items) == expected


def _expression(expr: str = "x") -> dict:
    return {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": expr}]}


def _with_duplicate_fields(name: str) -> dict:
    dataset = {
        "name": "orders",
        "source": "db.s.orders",
        "fields": [
            {"name": name, "expression": _expression()},
            {"name": name, "expression": _expression()},
            {"name": name, "expression": _expression()},
        ],
    }
    return _document([dataset], [])


def _with_duplicate_metrics(name: str) -> dict:
    document = _document([_ORDERS], [])
    document["metrics"] = [
        {"name": name, "expression": _expression("SUM(orders.amount)")},
        {"name": name, "expression": _expression("SUM(orders.amount)")},
        {"name": name, "expression": _expression("SUM(orders.amount)")},
    ]
    return document


def _with_duplicate_relationships(name: str) -> dict:
    rels = [dict(_relationship(to_columns=["id"]), name=name) for _ in range(3)]
    return _document([_ORDERS, _CUSTOMERS], rels)


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (
            lambda: _document([_ORDERS, _ORDERS, _ORDERS], []),
            "[Unique] Duplicate dataset name 'orders' in model 'm'",
        ),
        (
            lambda: _with_duplicate_fields("amount"),
            "[Unique] Duplicate field name 'amount' in dataset 'orders'",
        ),
        (
            lambda: _with_duplicate_metrics("revenue"),
            "[Unique] Duplicate metric name 'revenue' in model 'm'",
        ),
        (
            lambda: _with_duplicate_relationships("orders_to_customers"),
            "[Unique] Duplicate relationship name 'orders_to_customers' in model 'm'",
        ),
    ],
    ids=["dataset", "field", "metric", "relationship"],
)
def test_a_name_repeated_three_times_is_one_error(build, expected: str) -> None:
    """Three copies of a name are one problem, for every kind of name checked."""
    assert _VALIDATE.validate_unique_names(build()) == [expected]


def test_unique_names_are_checked_in_the_root_model() -> None:
    errors = _VALIDATE.validate_unique_names(_document([_ORDERS, _ORDERS], []))

    assert errors == ["[Unique] Duplicate dataset name 'orders' in model 'm'"]


@pytest.mark.parametrize(
    ("mutate", "path"),
    [
        (lambda doc: doc.update(name=""), "name"),
        (lambda doc: doc["datasets"][0].update(name=""), "datasets -> 0 -> name"),
        (lambda doc: doc["datasets"][0].update(source=""), "datasets -> 0 -> source"),
    ],
)
def test_schema_rejects_empty_identifiers(core_schema: dict, mutate, path: str) -> None:
    # Empty identifiers are invalid data. The schema (minLength: 1) rejects them
    # up front, so no downstream check has to special-case "" -- and a single
    # empty name is caught even though it never trips duplicate detection.
    document = _document([_ORDERS], [])
    mutate(document)

    assert _VALIDATE.validate_schema(document, core_schema) == [f"[Schema] {path}: '' should be non-empty"]


def test_schema_rejects_empty_relationship_endpoints(core_schema: dict) -> None:
    document = _document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["id"])])
    document["relationships"][0]["to"] = ""

    assert _VALIDATE.validate_schema(document, core_schema) == ["[Schema] relationships -> 0 -> to: '' should be non-empty"]


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"warehouse": "ANALYTICS_WH", "some_unmapped_flag": True},
        {"text": '{"legacy": true}', "nested": {"tags": ["a", None], "n": 1.5}},
    ],
)
def test_nonportable_extension_data_accepts_objects(core_schema: dict, data: dict) -> None:
    document = _document([dict(_ORDERS)], [])
    document["nonportable_extensions"] = [{"vendor_name": "SNOWFLAKE", "data": data}]
    document["datasets"][0]["nonportable_extensions"] = [{"vendor_name": "DBT", "data": data}]

    assert _VALIDATE.validate_schema(document, core_schema) == []


_EXTENSION_LOCATIONS = {
    "model": lambda d: d,
    "dataset": lambda d: d["datasets"][0],
    "field": lambda d: d["datasets"][0]["fields"][0],
    "dataset_metric": lambda d: d["datasets"][0]["metrics"][0],
    "metric": lambda d: d["metrics"][0],
    "relationship": lambda d: d["relationships"][0],
}


@pytest.mark.parametrize("location", list(_EXTENSION_LOCATIONS))
@pytest.mark.parametrize("data", ['{"warehouse": "ANALYTICS_WH"}', ["warehouse"], 1, True, None])
def test_nonportable_extension_data_rejects_non_objects(core_schema: dict, location: str, data: object) -> None:
    document = _document(
        [dict(_ORDERS, metrics=[_metric("order_count", "COUNT(customer_id)")]), _CUSTOMERS],
        [_relationship(["id"])],
    )
    document["metrics"] = [_metric("customer_count", "COUNT(customers.id)")]
    _EXTENSION_LOCATIONS[location](document)["nonportable_extensions"] = [{"vendor_name": "SNOWFLAKE", "data": data}]

    errors = _VALIDATE.validate_schema(document, core_schema)

    assert len(errors) == 1
    assert "nonportable_extensions -> 0 -> data:" in errors[0]
    assert "is not of type 'object'" in errors[0]


def _extension_document() -> dict:
    document = _document(
        [dict(_ORDERS, metrics=[_metric("order_count", "COUNT(customer_id)")]), _CUSTOMERS],
        [_relationship(["id"])],
    )
    document["metrics"] = [_metric("customer_count", "COUNT(customers.id)")]
    return document


_EXTENSION_ERROR_PREFIX = {
    "model": "",
    "dataset": "datasets -> 0 -> ",
    "field": "datasets -> 0 -> fields -> 0 -> ",
    "dataset_metric": "datasets -> 0 -> metrics -> 0 -> ",
    "metric": "metrics -> 0 -> ",
    "relationship": "relationships -> 0 -> ",
}


def _blocking(errors: list) -> list:
    return [error for error in errors if not isinstance(error, _VALIDATE.ValidationWarning)]


@pytest.mark.parametrize("location", list(_EXTENSION_LOCATIONS))
def test_extension_data_rejects_dates_and_non_finite_floats(core_schema: dict, location: str) -> None:
    # JSON Schema types data as object and does not look inside. PyYAML has
    # already turned an unquoted date into a date, so validate_schema accepts
    # it. validate_document rejects it at schema severity.
    document = _extension_document()
    _EXTENSION_LOCATIONS[location](document)["nonportable_extensions"] = [
        {
            "vendor_name": "DB_VENDOR",
            "data": {
                "released": date(2024, 1, 1),
                "ratio": float("inf"),
                "nested": {"when": datetime(2024, 1, 1, tzinfo=UTC)},
                "missing": float("nan"),
            },
        }
    ]

    assert _VALIDATE.validate_schema(document, core_schema) == []
    prefix = f"[Schema] {_EXTENSION_ERROR_PREFIX[location]}nonportable_extensions -> 0 -> data"
    assert _blocking(_VALIDATE.validate_document(document, core_schema)) == [
        f"{prefix} -> released: date is not a JSON value",
        f"{prefix} -> ratio: non-finite float is not a JSON value",
        f"{prefix} -> nested -> when: timestamp is not a JSON value",
        f"{prefix} -> missing: non-finite float is not a JSON value",
    ]


def test_extension_data_walk_stops_at_a_recursive_yaml_alias() -> None:
    # A YAML anchor can make a container hold itself through a key the schema
    # does not allow. validate_extension_data runs even when the schema fails,
    # so it must stop at an object it is already reading instead of recursing.
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets: &datasets
  - name: orders
    source: db.s.orders
    datasets: *datasets
""",
        "model.yaml",
    )

    assert document["datasets"][0]["datasets"] is document["datasets"]
    assert _VALIDATE.validate_extension_data(document) == []


def test_ai_context_walk_stops_at_a_recursive_yaml_alias() -> None:
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - &ds
    name: orders
    source: db.s.orders
    ai_context: {note: ok}
    relationships: [*ds]
""",
        "model.yaml",
    )

    assert document["datasets"][0] is document["datasets"][0]["relationships"][0]
    assert _VALIDATE.validate_ai_context_data(document) == []


def _anchor_chain(levels: int, embedded: bool) -> object:
    # Each level lists the level below it twice, so a walk that follows every
    # alias reads the bottom level 2^levels times. The file stays a few hundred
    # bytes, and the schema rejects it, but both walks run before the schema gate.
    lines = ["version: 0.3.0.dev0", "name: m", "level0: &level0 {name: f, fields: []}"]
    for level in range(1, levels + 1):
        lines.append(f"level{level}: &level{level} {{name: f, fields: [*level{level - 1}, *level{level - 1}]}}")
    if embedded:
        lines.append(f"ontology_mappings: [{{semantic_model: {{datasets: [*level{levels}]}}}}]")
    else:
        lines.append(f"datasets: [*level{levels}]")
    return _VALIDATE.load_yaml_named("\n".join(lines), "model.yaml")


@pytest.mark.parametrize("embedded", [False, True], ids=["model", "embedded_model"])
@pytest.mark.parametrize(
    ("entry", "walker"),
    [
        ("validate_extension_data", "_collect_extension_data"),
        ("validate_ai_context_data", "_collect_ai_context_data"),
    ],
)
def test_walk_reads_an_aliased_object_once(monkeypatch, entry: str, walker: str, embedded: bool) -> None:
    # Counting calls instead of timing them: following every alias here takes
    # about 2^13 calls, while reading each object once takes about 2 per level.
    document = _anchor_chain(12, embedded)
    walk = getattr(_VALIDATE, walker)
    calls = 0

    def counted(*args: object) -> None:
        nonlocal calls
        calls += 1
        walk(*args)

    monkeypatch.setattr(_VALIDATE, walker, counted)

    assert getattr(_VALIDATE, entry)(document) == []
    assert calls < 100


def test_a_field_shared_through_an_alias_is_reported_once(core_schema: dict) -> None:
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: db.s.orders
    fields:
      - &id
        name: id
        expression: {sql: id}
        ai_context: {score: .inf}
        nonportable_extensions:
          - vendor_name: DB_VENDOR
            data: {released: 2024-01-01}
  - name: customers
    source: db.s.customers
    fields: [*id]
""",
        "model.yaml",
    )

    assert document["datasets"][1]["fields"][0] is document["datasets"][0]["fields"][0]
    assert _blocking(_VALIDATE.validate_document(document, core_schema)) == [
        "[Schema] datasets -> 0 -> fields -> 0 -> nonportable_extensions -> 0 -> data -> released: date is not a JSON value",
        "[Schema] datasets -> 0 -> fields -> 0 -> ai_context -> score: non-finite float is not a JSON value",
    ]


def test_yaml_date_under_data_fails_before_it_can_be_dumped(core_schema: dict) -> None:
    # The case from the dev@ discussion: an unquoted date loads, the schema
    # object check does not see it, and json.dumps cannot write it back.
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: db.s.orders
    nonportable_extensions:
      - vendor_name: DB_VENDOR
        data:
          released: 2024-01-01
          ratio: .inf
""",
        "model.yaml",
    )
    payload = document["datasets"][0]["nonportable_extensions"][0]["data"]
    with pytest.raises(TypeError, match="not JSON serializable"):
        json.dumps(payload)

    errors = _blocking(_VALIDATE.validate_document(document, core_schema))
    assert errors == [
        "[Schema] datasets -> 0 -> nonportable_extensions -> 0 -> data -> released: date is not a JSON value",
        "[Schema] datasets -> 0 -> nonportable_extensions -> 0 -> data -> ratio: non-finite float is not a JSON value",
    ]


@pytest.mark.parametrize("location", list(_EXTENSION_LOCATIONS))
def test_ai_context_rejects_non_finite_floats(core_schema: dict, location: str) -> None:
    # Free-form extras pass schema with .inf / .nan; validate rejects them.
    document = _extension_document()
    _EXTENSION_LOCATIONS[location](document)["ai_context"] = {
        "score": float("inf"),
        "nested": {"ratio": float("nan"), "since": date(2024, 1, 1)},
        "values": [1.5, float("-inf")],
    }

    assert _VALIDATE.validate_schema(document, core_schema) == []
    prefix = f"[Schema] {_EXTENSION_ERROR_PREFIX[location]}ai_context"
    assert _blocking(_VALIDATE.validate_document(document, core_schema)) == [
        f"{prefix} -> score: non-finite float is not a JSON value",
        f"{prefix} -> nested -> ratio: non-finite float is not a JSON value",
        f"{prefix} -> values -> 1: non-finite float is not a JSON value",
    ]


def test_ai_context_accepts_finite_numbers_and_yaml_dates(core_schema: dict) -> None:
    document = _document([_ORDERS], [])
    document["ai_context"] = {
        "score": 1.5,
        "count": 3,
        "since": date(2024, 1, 1),
        "nested": {"rate": 0.25},
    }

    assert _VALIDATE.validate_schema(document, core_schema) == []
    assert _blocking(_VALIDATE.validate_document(document, core_schema)) == []


def test_yaml_non_finite_under_ai_context_fails(core_schema: dict) -> None:
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: db.s.orders
ai_context:
  score: .inf
  missing: .nan
  low: -.inf
""",
        "model.yaml",
    )

    errors = _blocking(_VALIDATE.validate_document(document, core_schema))
    assert errors == [
        "[Schema] ai_context -> score: non-finite float is not a JSON value",
        "[Schema] ai_context -> missing: non-finite float is not a JSON value",
        "[Schema] ai_context -> low: non-finite float is not a JSON value",
    ]


def test_ai_context_rejects_cyclic_alias(core_schema: dict) -> None:
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: db.s.orders
ai_context: &cycle
  self: *cycle
""",
        "model.yaml",
    )

    assert document["ai_context"]["self"] is document["ai_context"]
    errors = _blocking(_VALIDATE.validate_document(document, core_schema))
    assert errors == ["[Schema] ai_context -> self: cyclic structure is not a JSON value"]


def test_ai_context_reports_aliased_non_finite_once(core_schema: dict) -> None:
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: db.s.orders
ai_context:
  first: &bad {score: .inf}
  second: *bad
""",
        "model.yaml",
    )

    errors = _blocking(_VALIDATE.validate_document(document, core_schema))
    assert errors == ["[Schema] ai_context -> first -> score: non-finite float is not a JSON value"]


@pytest.mark.parametrize("location", list(_EXTENSION_LOCATIONS))
def test_embedded_model_ai_context_rejects_non_finite_floats(offline, location: str) -> None:
    ontology_schema = json.loads(_ONTOLOGY_SCHEMA.read_text())
    model = _extension_document()
    _EXTENSION_LOCATIONS[location](model)["ai_context"] = {
        "score": float("inf"),
        "nested": {"ratio": float("nan"), "since": date(2024, 1, 1)},
        "values": [1.5, float("-inf")],
    }
    document = _ontology_with_embedded_model(model)

    assert _VALIDATE.validate_schema(document, ontology_schema) == []
    prefix = f"[Schema] ontology_mappings -> 0 -> semantic_model -> {_EXTENSION_ERROR_PREFIX[location]}ai_context"
    assert _blocking(_VALIDATE.validate_document(document, ontology_schema)) == [
        f"{prefix} -> score: non-finite float is not a JSON value",
        f"{prefix} -> nested -> ratio: non-finite float is not a JSON value",
        f"{prefix} -> values -> 1: non-finite float is not a JSON value",
    ]


@pytest.mark.parametrize("location", list(_EXTENSION_LOCATIONS))
def test_embedded_model_extension_data_rejects_non_json_values(offline, location: str) -> None:
    ontology_schema = json.loads(_ONTOLOGY_SCHEMA.read_text())
    model = _extension_document()
    _EXTENSION_LOCATIONS[location](model)["nonportable_extensions"] = [
        {
            "vendor_name": "DB_VENDOR",
            "data": {
                "released": date(2024, 1, 1),
                "ratio": float("inf"),
                "nested": {"when": datetime(2024, 1, 1, tzinfo=UTC)},
                "missing": float("nan"),
            },
        }
    ]
    document = _ontology_with_embedded_model(model)

    assert _VALIDATE.validate_schema(document, ontology_schema) == []
    prefix = (
        f"[Schema] ontology_mappings -> 0 -> semantic_model -> "
        f"{_EXTENSION_ERROR_PREFIX[location]}nonportable_extensions -> 0 -> data"
    )
    assert _blocking(_VALIDATE.validate_document(document, ontology_schema)) == [
        f"{prefix} -> released: date is not a JSON value",
        f"{prefix} -> ratio: non-finite float is not a JSON value",
        f"{prefix} -> nested -> when: timestamp is not a JSON value",
        f"{prefix} -> missing: non-finite float is not a JSON value",
    ]


def test_yaml_embedded_model_ai_context_and_extension_data_fail(offline) -> None:
    ontology_schema = json.loads(_ONTOLOGY_SCHEMA.read_text())
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: sales
concepts:
  - name: Order
    type: EntityType
ontology_mappings:
  - semantic_model:
      version: 0.3.0.dev0
      name: Flights semantic model
      ai_context: {score: .inf}
      datasets:
        - name: orders
          source: db.s.orders
          nonportable_extensions:
            - vendor_name: DB_VENDOR
              data:
                ratio: .inf
    concept_mappings: []
""",
        "ontology.yaml",
    )

    assert _VALIDATE.validate_schema(document, ontology_schema) == []
    assert _blocking(_VALIDATE.validate_document(document, ontology_schema)) == [
        "[Schema] ontology_mappings -> 0 -> semantic_model -> datasets -> 0 -> "
        "nonportable_extensions -> 0 -> data -> ratio: non-finite float is not a JSON value",
        "[Schema] ontology_mappings -> 0 -> semantic_model -> ai_context -> score: non-finite float is not a JSON value",
    ]


def test_extension_data_accepts_yaml_scalars_that_retype_to_json(core_schema: dict) -> None:
    # Residual cost: these are valid JSON and are not what was written.
    # yes/NO/true/false/010 are not rejected. 1e3 stays a string under PyYAML.
    document = _VALIDATE.load_yaml_named(
        """
version: 0.3.0.dev0
name: m
datasets:
  - name: orders
    source: db.s.orders
    nonportable_extensions:
      - vendor_name: DB_VENDOR
        data:
          yes_flag: yes
          no_flag: NO
          truth: true
          falsehood: false
          octal: 010
          scientific: 1e3
          quoted_date: "2024-01-01"
""",
        "model.yaml",
    )
    payload = document["datasets"][0]["nonportable_extensions"][0]["data"]
    assert payload == {
        "yes_flag": True,
        "no_flag": False,
        "truth": True,
        "falsehood": False,
        "octal": 8,
        "scientific": "1e3",
        "quoted_date": "2024-01-01",
    }
    assert _blocking(_VALIDATE.validate_document(document, core_schema)) == []


def test_extension_data_schema_does_not_describe_keys(core_schema: dict) -> None:
    extension = core_schema["$defs"]["NonportableExtension"]
    data_schema = extension["properties"]["data"]
    assert data_schema["type"] == "object"
    assert "properties" not in data_schema
    assert "patternProperties" not in data_schema
    assert "required" not in data_schema
    assert "additionalProperties" not in data_schema
    assert "if" not in extension
    assert "dependentSchemas" not in extension
    assert set(extension["properties"]) == {"vendor_name", "data"}


def test_old_custom_extensions_name_is_rejected(core_schema: dict) -> None:
    document = _document([_ORDERS], [])
    document["custom_extensions"] = [{"vendor_name": "DB_VENDOR", "data": {"kept": True}}]

    errors = _VALIDATE.validate_schema(document, core_schema)

    assert len(errors) == 1
    assert "custom_extensions" in errors[0]
    assert "Additional properties are not allowed" in errors[0]


def test_portable_checks_ignore_extension_payload(core_schema: dict) -> None:
    # Core diagnostics must not change when a vendor payload copies core names.
    plain = _document([_ORDERS], [_relationship(["id"], to="missing")])
    carrying = copy.deepcopy(plain)
    carrying["nonportable_extensions"] = [
        {
            "vendor_name": "DB_VENDOR",
            "data": {
                "expression": "SUM(orders.amount)",
                "sql": "1",
                "name": "hijack",
                "from": "nowhere",
                "datasets": [{"name": "ghost"}],
            },
        }
    ]
    carrying["datasets"][0]["nonportable_extensions"] = [{"vendor_name": "DB_VENDOR", "data": {"primary_key": ["not_a_field"]}}]

    assert _VALIDATE.validate_document(carrying, core_schema) == _VALIDATE.validate_document(plain, core_schema)
    assert _blocking(_VALIDATE.validate_document(plain, core_schema))


def test_sql_checks_traverse_root_fields_and_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def record_expression(expression: str, dialect: str, context: str) -> None:
        seen.append((expression, dialect, context))

    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", True)
    monkeypatch.setattr(_VALIDATE, "validate_sql_expression", record_expression)
    expression = {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "value"}]}
    dataset = {**_ORDERS, "fields": [{"name": "value", "expression": expression}]}
    document = _document([dataset], [])
    document["metrics"] = [{"name": "total", "expression": expression}]

    assert _VALIDATE.validate_sql(document) == []
    assert seen == [
        ("value", "ANSI_SQL", "Field 'orders.value' in model 'm' (ANSI_SQL)"),
        ("value", "ANSI_SQL", "Metric 'total' in model 'm' (ANSI_SQL)"),
    ]


def test_too_old_sqlglot_warns_and_skips_instead_of_crashing(core_schema: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    # sqlglot < 30.19.0 does not ship exp.Agg, which the AGG checks reference.
    # The validator must report that as a warning and skip the SQL checks, not
    # raise AttributeError mid-validation.
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_TOO_OLD", True)
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", False)
    document = _document([_ORDERS, _CUSTOMERS], [])

    errors = _VALIDATE.validate_document(document, core_schema)

    assert _blocking(errors) == []
    assert any(
        isinstance(error, _VALIDATE.ValidationWarning)
        and _VALIDATE.SQLGLOT_MIN_VERSION in error
        and "SQL validation requires" in error
        for error in errors
    )
    # The too-old case must not claim an installed sqlglot is "not installed".
    assert not any("not installed" in error for error in errors)


@pytest.mark.parametrize("script", ["validate.py", "test_validate.py"])
def test_script_header_declares_the_sqlglot_minimum(script: str) -> None:
    # `uv run` installs from the PEP 723 header, and the too-old warning tells
    # a user to upgrade to SQLGLOT_MIN_VERSION. The two must name one version.
    header = (_VALIDATE_PATH.parent / script).read_text(encoding="utf-8")
    declared = re.search(r'^#\s+"sqlglot>=([^"]+)",$', header, re.MULTILINE)

    assert declared is not None
    assert declared.group(1) == _VALIDATE.SQLGLOT_MIN_VERSION


def test_ossie_sql_2026_maps_to_the_ansi_default() -> None:
    # OSSIE_SQL_2026 is ANSI-SQL-compatible, so it resolves to the same sqlglot
    # default (None) as ANSI_SQL, and is parseable rather than a non-SQL dialect.
    assert _VALIDATE.SQLGLOT_DIALECTS["OSSIE_SQL_2026"] is _VALIDATE.SQLGLOT_DIALECTS["ANSI_SQL"]
    assert "OSSIE_SQL_2026" not in _VALIDATE.NON_SQL_DIALECTS


def test_holistics_aql_is_skipped_rather_than_parsed_as_sql() -> None:
    # AQL is relationship-aware and is not SQL, so sqlglot cannot parse it.
    # Skipping it is what lets a Holistics field carry its body at all, the way
    # MDX, MAQL, THOUGHTSPOT and DAX already do.
    assert "HOLISTICS_AQL" in _VALIDATE.NON_SQL_DIALECTS
    assert "HOLISTICS_AQL" not in _VALIDATE.SQLGLOT_DIALECTS


def test_pyiceberg_is_skipped_rather_than_parsed_as_sql() -> None:
    # PyIceberg predicate strings are SQL-like but are not SQL: a `.` reaches
    # into a nested field and dates are plain strings, so they are carried
    # without being handed to sqlglot.
    assert "PYICEBERG" in _VALIDATE.NON_SQL_DIALECTS
    assert "PYICEBERG" not in _VALIDATE.SQLGLOT_DIALECTS


def test_qlik_expression_is_skipped_rather_than_parsed_as_sql() -> None:
    # Qlik expressions are not SQL.
    assert "QLIK_EXPRESSION" in _VALIDATE.NON_SQL_DIALECTS
    assert "QLIK_EXPRESSION" not in _VALIDATE.SQLGLOT_DIALECTS


def _registered_dialects() -> set[str]:
    """Return the tokens in the table of extensions/nonportable_dialects.md."""
    registry = Path(__file__).parents[2] / "extensions" / "nonportable_dialects.md"
    return {
        match.group(1)
        for line in registry.read_text(encoding="utf-8").splitlines()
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


def test_the_dialect_tables_match_the_registry() -> None:
    # A dialect registered in extensions/nonportable_dialects.md has to be listed here as
    # well, as the sqlglot reader that parses it or as one sqlglot cannot read,
    # or the validator warns about a token the registry says is fine. A dialect
    # listed here but not in the registry is a registration someone skipped.
    # PORTABLE_DIALECT is the top-level `sql`, not a registered token.
    known = (set(_VALIDATE.SQLGLOT_DIALECTS) - {_VALIDATE.PORTABLE_DIALECT}) | _VALIDATE.NON_SQL_DIALECTS
    registered = _registered_dialects()

    assert known == registered, _registry_mismatch(
        "dialects", "validate.py (SQLGLOT_DIALECTS or NON_SQL_DIALECTS)", known, registered
    )
    assert set(_VALIDATE.SQLGLOT_DIALECTS) & _VALIDATE.NON_SQL_DIALECTS == set()


def test_only_the_portable_dialects_use_the_default_reader() -> None:
    # A None reader is sqlglot's default, which only ANSI_SQL and the portable
    # language are meant to be parsed with.
    default_reader = {d for d, reader in _VALIDATE.SQLGLOT_DIALECTS.items() if reader is None}

    assert default_reader == {"ANSI_SQL", _VALIDATE.PORTABLE_DIALECT}


def test_every_sqlglot_reader_exists() -> None:
    # Separate from the registry checks so that those still run without
    # sqlglot. A misspelled reader passes them and then makes sqlglot raise
    # ValueError, which _parse_sql_expression does not catch.
    sqlglot = pytest.importorskip("sqlglot")

    for reader in _VALIDATE.SQLGLOT_DIALECTS.values():
        if reader is not None:
            sqlglot.Dialect.get_or_raise(reader)


def test_a_holistics_aql_expression_is_not_reported_as_invalid_sql() -> None:
    # `|` is AQL's pipe operator. Parsed as SQL it is a bitwise OR over two
    # names, which sqlglot accepts, so the skip is asserted through a body that
    # SQL cannot read at all.
    body = "count(orders.id) | where(orders.status == 'delivered')"
    expression = {"nonportable_dialects": [{"dialect": "HOLISTICS_AQL", "expression": body}]}
    dataset = {**_ORDERS, "fields": [{"name": "delivered", "expression": expression}]}

    assert _VALIDATE.validate_sql(_document([dataset], [])) == []


def test_a_pyiceberg_expression_is_carried_without_a_warning() -> None:
    # sqlglot's default reader accepts most PyIceberg strings, and also the
    # function calls PyIceberg rejects, so parsing them as SQL would pass bodies
    # that are not valid PYICEBERG. A registered non-SQL dialect is carried
    # silently; an unregistered one would get the unchecked-dialect warning.
    body = "ratio IS NOT NAN AND region = 'EMEA'"
    expression = {"nonportable_dialects": [{"dialect": "PYICEBERG", "expression": body}]}
    dataset = {**_ORDERS, "fields": [{"name": "is_emea", "expression": expression}]}

    assert _VALIDATE.validate_sql(_document([dataset], [])) == []


def _qlik_document(sql: str) -> dict:
    # A field with both forms: the portable `sql`, and a Qlik chart expression
    # using set analysis, which sqlglot cannot read.
    expression = {
        "sql": sql,
        "nonportable_dialects": [{"dialect": "QLIK_EXPRESSION", "expression": "Sum({<Year={2025}>} Sales)"}],
    }
    dataset = {**_ORDERS, "fields": [{"name": "amount", "expression": expression}]}
    return _document([dataset], [])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_qlik_expression_is_carried_next_to_the_portable_sql() -> None:
    # The Qlik form is carried silently: an unregistered dialect would get the
    # unchecked-dialect warning, and parsing set analysis as SQL would fail.
    assert _VALIDATE.validate_sql(_qlik_document("amount")) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_portable_sql_is_still_checked_next_to_a_qlik_expression() -> None:
    # Carrying the Qlik form must not skip the whole field: the `sql` next to
    # it is still parsed, so a broken one is an error.
    assert _VALIDATE.validate_sql(_qlik_document("COALESCE(amount,,0)")) == [
        "[SQL] Field 'orders.amount' in model 'm' (OSSIE_SQL_2026): missing expression before a comma"
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validates_a_valid_ossie_sql_2026_expression() -> None:
    error = _VALIDATE.validate_sql_expression("SUM(amount)", "OSSIE_SQL_2026", "ctx")

    assert error is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_flags_an_invalid_ossie_sql_2026_expression() -> None:
    error = _VALIDATE.validate_sql_expression("SUM(", "OSSIE_SQL_2026", "ctx")

    assert error is not None
    assert error.startswith("[SQL] ctx:")


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "DATEDIFF('day', opened, missing)",
        'DATEDIFF("month", opened, closed_at)',
        "COALESCE(DATEDIFF(day, a, b), DaTeDiFf(/* part */ (('week')), a, b))",
        "DATEDIFF('year', opened, CAST(closed_at AS DATE))",
        "DATEDIFF(N'day', opened, missing)",
        "DATEDIFF(n'day', opened, missing)",
        "DATEDIFF(-'day', opened, missing)",
        "DATEDIFF(+'day', opened, missing)",
        "DATEDIFF(-('day'), opened, missing)",
        "\"DATEDIFF\"('day', opened, missing)",
        "\"datediff\"('day', opened, missing)",
    ],
)
def test_portable_datediff_rejects_a_quoted_part(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: DATEDIFF requires an unquoted date part"
    )


# The default reader keeps the end field only when the first argument is a
# bare date part, so any other first argument is rejected, quoted or not.
@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "DATEDIFF(CAST('day' AS VARCHAR), opened, missing)",
        "DATEDIFF(COALESCE('day'), opened, missing)",
        "DATEDIFF(1, opened, missing)",
        "DATEDIFF(NULL, opened, missing)",
        "DATEDIFF(DATE '2026-01-01', opened, missing)",
        "DATEDIFF(opened, opened, missing)",
        "DATEDIFF(fortnight, opened, missing)",
        "DATEDIFF((day), opened, missing)",
        "DATEDIFF(day + 0, opened, missing)",
        "DATEDIFF(opened, missing)",
    ],
)
def test_portable_datediff_requires_a_bare_date_part_first(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: DATEDIFF requires an unquoted date part"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "DATEDIFF(WEEK, opened, missing)",
        "DATEDIFF(\n  second /* part */,\n  opened, missing)",
        '"DATEDIFF"(day, opened, missing)',
        "DATEDIFF(dd, opened, missing)",
    ],
)
def test_portable_datediff_accepts_a_bare_date_part(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        ('DATEDIFF(day, "opened", "closed")', "OSSIE_SQL_2026"),
        ("DATEDIFF(month, DATE_TRUNC('month', opened), DATE '2026-02-01')", "OSSIE_SQL_2026"),
        ("'DATEDIFF(''day'', a, b)'", "OSSIE_SQL_2026"),
        ("x /* DATEDIFF('day', a, b) */ + 1", "OSSIE_SQL_2026"),
        ("DATEDIFF", "OSSIE_SQL_2026"),
        ("custom.DATEDIFF('day', a, b)", "OSSIE_SQL_2026"),
        ("DATEDIFF('day', opened, closed_at)", "ANSI_SQL"),
        ("DATEDIFF('day', opened, closed_at)", "SNOWFLAKE"),
    ],
)
def test_datediff_quoted_part_check_is_limited_to_the_portable_call(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "MAX(DATEDIFF('day', opened, missing))",
        "MAX(DATEDIFF(N'day', opened, missing))",
        "MAX(DATEDIFF(-'day', opened, missing))",
        "MAX(\"DATEDIFF\"('day', opened, missing))",
        "MAX(DATEDIFF(CAST('day' AS VARCHAR), opened, missing))",
        "MAX(DATEDIFF(opened, opened, missing))",
    ],
)
def test_a_datediff_part_cannot_hide_an_undeclared_end_field(expression: str) -> None:
    document = _orders_with(
        fields=[_field("opened")],
        metrics=[{"name": "duration", "expression": {"sql": expression}}],
    )
    assert _VALIDATE.validate_sql(document) == [
        "[SQL] Metric 'orders.duration' in model 'm' (OSSIE_SQL_2026): DATEDIFF requires an unquoted date part"
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "DATEDIFF(day, opened)",
        "DATEDIFF(day, opened, closed_at, cutoff)",
        "DATEDIFF(day, opened, closed_at, NULL)",
        "DATEDIFF(day, opened, closed_at, cutoff, 1)",
        "DATEDIFF(day, opened, closed_at, cutoff, 1, 2)",
        '"datediff"(week, opened, closed_at, 0)',
        "COALESCE(DATEDIFF(day, opened, closed_at), DaTeDiFf(/* part */ day, opened))",
        "DATEDIFF(day, opened, DATEDIFF(month, opened, closed_at, cutoff))",
    ],
)
def test_portable_datediff_arity(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: DATEDIFF requires exactly three arguments"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        ("DATEDIFF(day, COALESCE(opened, cutoff), closed_at)", "OSSIE_SQL_2026"),
        ('DATEDIFF(day, opened, "Closed, At")', "OSSIE_SQL_2026"),
        ("custom.DATEDIFF(opened, closed_at)", "OSSIE_SQL_2026"),
        ("DATE_DIFF(opened, closed_at)", "OSSIE_SQL_2026"),
        ("DATEDIFF(opened, closed_at)", "ANSI_SQL"),
        ("DATEDIFF(opened, closed_at)", "DATABRICKS"),
    ],
)
def test_datediff_arity_is_limited_to_the_portable_call(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("args", ["day, opened", "day, opened, closed_at, cutoff"])
def test_datediff_arity_is_checked_even_when_all_fields_exist(args: str) -> None:
    document = _orders_metric(f"MAX(DATEDIFF({args}))", fields=("day", "opened", "closed_at", "cutoff"))
    assert _VALIDATE.validate_sql(document) == [
        "[SQL] Metric 'orders.total' in model 'm' (OSSIE_SQL_2026): DATEDIFF requires exactly three arguments"
    ]
    assert not _VALIDATE.validate_metric_scoping(document)


_COMPLIANCE_EXPRESSIONS = Path(__file__).parents[2] / "compliance" / "expressions"


def _compliance_expressions(name: str) -> list[str]:
    """One expression per line; blank lines and '#' comments are skipped."""
    text = (_COMPLIANCE_EXPRESSIONS / name).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.strip() and not line.startswith("#")]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", _compliance_expressions("valid.txt"))
def test_valid_compliance_expressions_are_accepted(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", _compliance_expressions("invalid.txt"))
def test_invalid_compliance_expressions_are_rejected(expression: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error is not None
    assert error.startswith("[SQL] ctx:")


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        ("x::int", "POSTGRES"),
        ("?", "POSTGRES"),
        (":start_date", "POSTGRES"),
        # POSTGRES reads @start_date as ABS(start_date); SNOWFLAKE keeps it a parameter.
        ("@start_date", "SNOWFLAKE"),
        ("ARRAY[1, 2]", "POSTGRES"),
        ("x[1]", "POSTGRES"),
        ("{'a': 1}", "POSTGRES"),
        ("SUM(amount) FILTER (amount > 0)", "DUCKDB"),
        ("x LIKE 'a!%' ESCAPE '!'", "POSTGRES"),
        ("*", "POSTGRES"),
        ("t.*", "POSTGRES"),
    ],
)
def test_vendor_syntax_is_still_valid_in_a_vendor_dialect(expression: str, dialect: str) -> None:
    # Only OSSIE_SQL_2026 is held to the grammar; a dialect entry is free to use
    # its engine's syntax.
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CASE WHEN x > 2 x ELSE 0 END",
        "CASE x WHEN 7 10 ELSE 0 END",
        "SUM(CASE WHEN x > 2 /* THEN */ x ELSE 0 END)",
        "CASE WHEN x > 7 THEN x WHEN x > 2 1 ELSE 0 END",
        "CASE WHEN x > 7 x WHEN x > 2 THEN 1 ELSE 0 END",
        "CASE WHEN x IS NULL 'THEN' ELSE 'ok' END",
        "CASE WHEN x > 2 THEN CASE WHEN x = 7 1 ELSE 2 END END",
        "CASE WHEN x > 2 CASE WHEN x = 7 THEN 1 ELSE 2 END END",
    ],
)
def test_each_portable_case_branch_requires_then(expression: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
    assert error == "[SQL] ctx: each WHEN needs THEN, as in CASE WHEN a THEN b END"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CASE x WHEN 1 THEN 0 WHEN 2 THEN 1 END",
        "SUM(CASE WHEN x > 2 /* WHEN */ then x ELSE 0 END)",
        """CASE WHEN "WHEN" = 'THEN' THEN "END" ELSE 'WHEN' END""",
        "CASE WHEN CASE WHEN x > 2 THEN TRUE ELSE FALSE END THEN 1 ELSE 0 END",
        "CASE WHEN x = 1 THEN CASE y WHEN 2 THEN 3 END ELSE 0 END",
    ],
)
def test_portable_case_keeps_nested_and_quoted_keywords(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_case_separator_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("CASE WHEN x > 2 x ELSE 0 END", "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    ["COUNT(*)", "COUNT(source.*)", "a * b", "'a::b'", "x -- a::b", "ARRAY(1, 2)", "STRUCT(1, 2)", "'[a]'", '"a[b]"'],
)
def test_star_arguments_and_quoted_double_colons_stay_portable(expression: str) -> None:
    # `*` as a function's argument is valid, `::` or `[` inside a string, a
    # quoted name or a comment is no vendor syntax, and the grammar reads
    # ARRAY(...) and STRUCT(...) as ordinary calls.
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "detail"),
    [
        ("x <=> y", "<=>"),
        ("COALESCE(x /* gap */ <=> NULL, FALSE)", "<=>"),
        ("x DIV y", "DIV"),
        ("SUM(x dIv /* gap */ (y + 1))", "DIV"),
        ("x COLLATE nocase", "COLLATE"),
        ("LOWER(x) COLLATE (y)", "COLLATE"),
        ("COLLATE(x, y) COLLATE z", "COLLATE"),
        ('x COLLATE "C"', "COLLATE"),
    ],
)
def test_portable_vendor_operators_rejected(expression: str, detail: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
    assert error is not None and detail in error
    assert _VALIDATE.parse_tree(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("operator", ["==", "??", ":="])
@pytest.mark.parametrize(
    "template", ["x {} y", "x{}y", "COALESCE((x {} y), z)", "x /* here */ {} y", "CASE WHEN a = b THEN (x {} y) ELSE z END"]
)
def test_portable_operator_spelling(operator: str, template: str) -> None:
    expression = template.format(operator)
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        f"[SQL] ctx: {operator} is not part of OSSIE_SQL_2026"
    )
    assert _VALIDATE.parse_tree(expression, "OSSIE_SQL_2026", "ctx") is None
    assert _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_unparenthesized_assignment_is_already_invalid_in_case() -> None:
    assert _VALIDATE.validate_sql_expression("CASE WHEN a = b THEN x := y ELSE z END", "OSSIE_SQL_2026", "ctx")


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "x = y",
        "x != y",
        "x <> y",
        "COALESCE(x, y)",
        "'=='",
        '"??"',
        "x /* := */ + y",
        "x -- ==\n + y",
        "x IS NOT DISTINCT FROM y",
        "COALESCE('??', 'x')",
    ],
)
def test_portable_operator_spelling_controls(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "x IS NOT DISTINCT FROM y",
        "x IS DISTINCT FROM y",
        "x / y",
        "x + div",
        "x + collate",
        "COLLATE(x, y)",
        '"COLLATE"(x,y)',
        "COLLATE(x, y) = z",
        "x /* <=> DIV COLLATE */ + y",
        "'<' || '<=>'",
        '"<=>"',
        '"x DIV y"',
        "'x COLLATE nocase'",
    ],
)
def test_portable_vendor_operators_controls(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"), [("x <=> y", "DATABRICKS"), ("x DIV y", "DATABRICKS"), ("x COLLATE nocase", "DUCKDB")]
)
def test_portable_vendor_operators_other_dialects(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "EXTRACT(DAY, d)",
        "eXtRaCt /* FROM */ (MONTH /* FROM */, d)",
        'EXTRACT("YEAR", COALESCE(d, fallback))',
        "SUM(EXTRACT(DAY, orders.d))",
        "EXTRACT(YEAR FROM d) + EXTRACT(MONTH, d)",
        "EXTRACT(DAY FROM COALESCE(d, EXTRACT(YEAR, other_date)))",
    ],
)
def test_portable_extract_rejects_comma_in_place_of_from(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: EXTRACT needs FROM after the date part, as in EXTRACT(DAY FROM d)"
    )
    assert _VALIDATE.parse_tree(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "EXTRACT(YEAR /* , */ FROM COALESCE(d, fallback))",
        "EXTRACT(DAY FROM d) + EXTRACT(MONTH FROM d)",
        "'EXTRACT(DAY, d)'",
        '"EXTRACT"(x, y)',
        "vendor.extract(x, y)",
        "CAST(x AS EXTRACT(10, 2))",
        "COALESCE(extract + d, x)",
        "EXTRACT(DAY FROM CASE WHEN d IS NULL THEN fallback ELSE d END)",
        "DATE_PART('day', d)",
    ],
)
def test_portable_extract_preserves_other_commas(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_extract_separator_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("EXTRACT(DAY, d)", "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "FILTER(a, b)",
        "COALESCE(FILTER(a, b), 0)",
        "SUM(x) FILTER (/* predicate */ WHERE filter > 0)",
        "COUNT(*) FILTER (WHERE name = ') FILTER (x)')",
    ],
)
def test_portable_filter_distinguishes_the_clause_from_names_and_strings(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "EXTRACT(f(x), d)",
        "SUM(EXTRACT(COALESCE(x, y), d))",
        "eXtRaCt /* gap */ (YEAR(x) FROM d)",
        "EXTRACT(DAY FROM EXTRACT(f(x), d))",
        "EXTRACT(DAY FROM d) + EXTRACT(f(x), d)",
        "CASE WHEN active THEN EXTRACT(SUBSTRING(x FROM 1 FOR 2), d) END",
    ],
)
def test_portable_extract_rejects_a_call_as_the_date_part(expression):
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: EXTRACT needs a date part name, as in EXTRACT(DAY FROM d)"
    )
    assert _VALIDATE.parse_tree(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "EXTRACT(DAY FROM COALESCE(d, fallback))",
        "EXTRACT(YEAR FROM (d))",
        "vendor.extract(f(x), d)",
        "EXTRACT + f(x)",
        "COALESCE(f(x), y)",
        "EXTRACT(DAY FROM d)",
        "CAST(x AS EXTRACT(10, 2))",
        '"EXTRACT"(f(x), d)',
        "'EXTRACT(f(x), d)'",
        "COALESCE(x, f(y))",
    ],
)
def test_portable_extract_preserves_calls_outside_the_date_part(expression):
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_portable_extract_does_not_diagnose_a_cast_target_as_a_date_part():
    # Whether the type arguments are valid is a separate check.
    error = _VALIDATE.validate_sql_expression("CAST(x AS EXTRACT(f(x)))", "OSSIE_SQL_2026", "ctx")
    assert "EXTRACT needs a date part" not in (error or "")


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_extract_date_part_check_is_portable_only():
    assert _VALIDATE.validate_sql_expression("EXTRACT(f(x), d)", "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "detail"),
    [
        ("order_date + INTERVAL '7 days'", "INTERVAL is not part of OSSIE_SQL_2026"),
        ("DATE_ADD(d, INTERVAL 7 DAY)", "INTERVAL is not part of OSSIE_SQL_2026"),
        ("INTERVAL '7 days'", "INTERVAL is not part of OSSIE_SQL_2026"),
        (
            "COUNT(*) FILTER (WHERE a) + SUM(x) filter (/* WHERE */ (x > 0))",
            "FILTER needs WHERE before the predicate, as in SUM(x) FILTER (WHERE x > 0)",
        ),
        (
            'COUNT(*) FILTER ("where" > 0)',
            "FILTER needs WHERE before the predicate, as in SUM(x) FILTER (WHERE x > 0)",
        ),
        ("x IN ()", "IN list must contain at least one value"),
        ("x NOT IN ()", "IN list must contain at least one value"),
        ("a b", "expected an expression, found an alias"),
        ("a IS", "expected an expression, found an alias"),
        ("a AS b", "expected an expression, found an alias"),
        ("SUM(DISTINCT)", "DISTINCT requires an argument"),
        ("COUNT(DISTINCT)", "DISTINCT requires an argument"),
        ("AVG(DISTINCT)", "DISTINCT requires an argument"),
        (
            "a = b = c",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "FALSE = NULL IS NULL",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "a < b < c",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x IS NULL = TRUE",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x LIKE y = TRUE",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "FALSE = NULL IS NULL AND (NULL IS NULL)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x NOT IN (1, 2) = TRUE",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x NOT BETWEEN 1 AND 2 = TRUE",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x IS NOT NULL = TRUE",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x = y NOT IN (1, 2)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "ROW_NUMBER() OVER (PARTITION BY a > 0 = TRUE ORDER BY b > 0)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "ROW_NUMBER() OVER (PARTITION BY a > 0 ORDER BY b > 0 = TRUE)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "SUM(x) OVER (ORDER BY a > 0 = TRUE ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "SUM(x) OVER (ORDER BY a = rows BETWEEN 1 AND 2)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "SUM(x) OVER (PARTITION BY a = range BETWEEN 1 AND 2)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "SUM(x) OVER (ORDER BY a = rows BETWEEN t.preceding AND t.following)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            'SUM(x) OVER (PARTITION BY a = range BETWEEN t."preceding" AND t."following")',
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "SUM(x) OVER (ORDER BY a = t.range BETWEEN 1 AND 2 ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "a = rows BETWEEN 1 AND 2",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "COALESCE(x > 0, a = b = c)",
            "comparisons do not chain; parenthesize each comparison, as in (a = b) = c",
        ),
        (
            "x IN (a = b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (c, a = b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x NOT IN (a IS NULL)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (NOT a = b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (a BETWEEN 1 AND 2)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (a AND b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (a OR b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (a = b AND c = d)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (c, a AND b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x NOT IN (NOT a AND b)",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            'x IN ("AND"(a, b), c AND d)',
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "CASE WHEN x IN (a AND b) THEN 1 ELSE 0 END",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            # Parentheses that belong to an outer list or to a function call do
            # not stand in for the inner list's own.
            "x IN ((y IN (a OR b)))",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (COALESCE(y IN (a AND b), FALSE))",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x IN (COALESCE(y IN (a = b), FALSE))",
            "an IN list holds values, not boolean expressions; parenthesize each one in the list, as in x IN ((a = b), c)",
        ),
        (
            "x = NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "x IN (NOT a)",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "x BETWEEN NOT a AND b",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "x LIKE NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "1 + NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "- NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "+ NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "x IS DISTINCT FROM NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "x IS NOT DISTINCT FROM NOT a",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        (
            "2 % NOT flag",
            "NOT makes a boolean expression, not a value; parenthesize it, as in x = (NOT a)",
        ),
        ('""', "quoted identifier cannot be empty"),
        ('x.""', "quoted identifier cannot be empty"),
        ('sum("")', "quoted identifier cannot be empty"),
    ],
    ids=[
        "interval-add",
        "date-add-interval",
        "bare-interval",
        "second-filter-without-where",
        "filter-quoted-where",
        "empty-in",
        "empty-not-in",
        "juxtaposition",
        "dangling-is",
        "explicit-alias",
        "sum-distinct",
        "count-distinct",
        "avg-distinct",
        "chained-eq",
        "eq-then-is-null",
        "chained-lt",
        "is-null-then-eq",
        "like-then-eq",
        "eq-is-null-then-and",
        "not-in-then-eq",
        "not-between-then-eq",
        "is-not-null-then-eq",
        "eq-then-not-in",
        "chained-comparison-in-partition-by",
        "chained-comparison-in-order-by",
        "chained-comparison-before-frame",
        "rows-operand-in-order-by",
        "range-operand-in-partition-by",
        "qualified-frame-keywords-in-order-by",
        "quoted-frame-keywords-in-partition-by",
        "range-operand-before-frame",
        "rows-as-identifier-in-chain",
        "chained-eq-in-argument",
        "eq-in-in-list",
        "eq-later-in-in-list",
        "is-null-in-not-in-list",
        "not-eq-in-in-list",
        "between-in-in-list",
        "and-in-in-list",
        "or-in-in-list",
        "eq-and-eq-in-in-list",
        "and-later-in-in-list",
        "not-and-in-not-in-list",
        "and-beside-quoted-and-call-in-in-list",
        "and-in-in-list-inside-case",
        "or-in-nested-in-list",
        "and-in-in-list-in-a-call-in-a-list",
        "eq-in-in-list-in-a-call-in-a-list",
        "not-as-comparison-operand",
        "not-as-in-list-value",
        "not-as-between-bound",
        "not-as-like-pattern",
        "not-as-arithmetic-operand",
        "not-under-unary-minus",
        "not-under-unary-plus",
        "not-as-is-distinct-from-operand",
        "not-as-is-not-distinct-from-operand",
        "not-as-modulo-operand",
        "empty-quoted-identifier",
        "empty-quoted-after-dot",
        "empty-quoted-function-arg",
    ],
)
def test_rejects_portable_sql_constructs_sqlglot_still_parses(expression: str, detail: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == f"[SQL] ctx: {detail}"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "detail"),
    [
        ("ARRAY_AGG(x ORDER BY y LIMIT 2)", "LIMIT inside"),
        ("ARRAY_AGG(x LIMIT 2)", "LIMIT inside"),
        ("ARRAY_AGG(DISTINCT x ORDER BY x DESC LIMIT 1)", "LIMIT inside"),
        ("SUM(x LIMIT 0)", "LIMIT inside"),
        ("SUM(limit LIMIT 1)", "LIMIT inside"),
        ("STRING_AGG(x, ',' LIMIT 2)", "LIMIT inside"),
        ("COALESCE(ARRAY_AGG(x /* gap */ LiMiT 2), NULL)", "LIMIT inside"),
        ("f(x LIMIT 1, y)", "LIMIT inside"),
    ],
)
def test_portable_inline_limit_rejected(expression: str, detail: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
    assert error is not None and detail in error
    assert _VALIDATE.parse_tree(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(limit)",
        'SUM("LIMIT")',
        "SUM(x /* LIMIT 1 */)",
        "SUM(x) OVER (ORDER BY y)",
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY y)",
        "COUNT(*) FILTER (WHERE x > 0)",
        "'LIMIT 1'",
    ],
)
def test_portable_inline_limit_controls(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(("expression", "dialect"), [("ARRAY_AGG(x ORDER BY y LIMIT 1)", "BIGQUERY")])
def test_portable_inline_limit_other_dialects(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CAST(x AS INT)",
        "CAST(ROUND(x, 0) AS DECIMAL(12, 2))",
        "TRY_CAST(x AS VARCHAR(20))",
        "EXTRACT(YEAR FROM DATE '2024-02-03')",
        "POSITION(')' IN 'abc')",
        "SUBSTRING('a(''b', 1, 2)",
        'CAST(")" AS INT /* ) */)',
    ],
)
def test_portable_function_requires_its_closing_parenthesis(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None
    error = _VALIDATE.validate_sql_expression(expression[:-1], "OSSIE_SQL_2026", "ctx")
    assert error == "[SQL] ctx: parentheses are unbalanced, close each '(' with ')'"


_NONPORTABLE_SQL_DIALECTS = sorted(set(_VALIDATE.SQLGLOT_DIALECTS) - {_VALIDATE.PORTABLE_DIALECT})


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", _NONPORTABLE_SQL_DIALECTS)
@pytest.mark.parametrize(
    "expression",
    [
        "CAST(x AS INT)",
        "TRY_CAST(x AS VARCHAR(20))",
        "EXTRACT(YEAR FROM order_date)",
        "SUBSTRING(name, 1, 2)",
    ],
)
def test_every_sql_dialect_requires_the_closing_parenthesis(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None
    error = _VALIDATE.validate_sql_expression(expression[:-1], dialect, "ctx")
    assert error == "[SQL] ctx: parentheses are unbalanced, close each '(' with ')'"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("dialect", "expression"),
    [
        ("BIGQUERY", "CONCAT(`weird(col`, name)"),
        ("DATABRICKS", "CONCAT(`weird(col`, name)"),
        ("CLICKHOUSE", "concat('a', name) # trailing ( comment"),
        ("SNOWFLAKE", "CONCAT($$a (b$$, name)"),
        ("POSTGRES", "CONCAT($$a (b$$, name)"),
    ],
)
def test_parenthesis_check_reads_the_dialect_quoting(dialect: str, expression: str) -> None:
    # sqlglot's default tokenizer would count the '(' in each of these.
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_parenthesis_check_skips_non_sql_dialects() -> None:
    assert _VALIDATE.validate_sql_expression("CAST(x AS INT", "TABLEAU", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "(a = b) = c",
        "a = (b = c)",
        "FALSE = (NULL IS NULL)",
        "(FALSE = NULL) IS NULL",
        "a = b AND c = d",
        "(a != b) = TRUE",
        "(a <> b) = TRUE",
        "FALSE = (NULL IS NULL) AND (NULL IS NULL)",
        "(x NOT IN (1, 2)) = TRUE",
        "(x IS NOT NULL) = TRUE",
        "(NOT a = b) = c",
        "(x NOT BETWEEN 1 AND 2) = TRUE",
        "(x BETWEEN 1 AND 2) = TRUE",
        "COALESCE(x > 0, y > 0)",
        "IF(x IS NULL, y IS NULL, FALSE)",
        "NULLIF(x = 1, y = 2)",
        "ROW_NUMBER() OVER (PARTITION BY a > 0 ORDER BY b > 0)",
        "SUM(x) OVER (ORDER BY rows BETWEEN 1 AND 2)",
        "SUM(x) OVER (ORDER BY a = (range BETWEEN 1 AND 2))",
        "SUM(x) OVER (ORDER BY a > 0 ROWS BETWEEN CURRENT ROW AND 1 FOLLOWING)",
        "SUM(x) OVER (ORDER BY a > 0 ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY a BETWEEN 1 AND 2 RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (PARTITION BY a > 0 ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)",
        "SUM(x) OVER (PARTITION BY a > 0, b > 0)",
        "ROW_NUMBER() OVER (ORDER BY a > 0, b > 0)",
        "x IN ((a = b), c)",
        "x NOT IN ((a IS NULL))",
        "x IN (CASE WHEN a = b THEN 1 ELSE 0 END)",
        "POSITION('a' IN (s)) > 0",
        "x = (NOT a)",
        "x IN ((NOT a))",
        "x IN ((a AND b))",
        "x IN ((a = b OR c), 1)",
        'x IN ("AND"(a, b))',
        'x IN ("OR"(a, b))',
        'x IN ("LIKE"(a, b))',
        'x IN ("AND"(a, b)) AND c = d',
        'x IN ("AND"(a, b), COALESCE(p AND q, FALSE))',
        'x IN ("AND"(a, b), CASE WHEN p AND q THEN 1 END)',
        'x IN ("AND"(a, b), POSITION(x IN (c AND d)))',
        'x IN ("and"(a, b))',
        "CASE WHEN x IN ((a AND b)) THEN 1 ELSE 0 END",
        # The inner list's own parentheses make it valid, whether the outer
        # parentheses belong to a list or to a function call.
        "x IN ((y IN ((a OR b))))",
        "x IN (COALESCE(y IN ((a AND b)), FALSE))",
        "x IN (COALESCE(y IN ((a = b)), FALSE))",
        '"LIKE"(a, NOT b)',
        '"MOD"(a, NOT b)',
        "mod(NOT flag, 2)",
        "x = a AND b",
        "1 + (a AND b)",
        "x BETWEEN a AND b OR c AND d",
        "COALESCE(a AND b, FALSE)",
        "NOT a * 2",
        "COALESCE(NOT a, FALSE)",
        "CAST(NOT a AS BOOLEAN)",
        "CASE WHEN a THEN NOT b ELSE c END",
        "SUM(x) OVER (PARTITION BY NOT a)",
        "x IS DISTINCT FROM (NOT a)",
        "x IS NOT DISTINCT FROM (NOT a)",
        "EXTRACT(DAY FROM NOT a)",
        "MOD(NOT flag, 2)",
        "MOD(2, NOT flag)",
        "+ x",
    ],
)
def test_parenthesized_comparisons_stay_portable(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        ("order_date + INTERVAL '7 days'", "POSTGRES"),
        ("DATE_ADD(d, INTERVAL 7 DAY)", "BIGQUERY"),
    ],
    ids=["postgres-interval", "bigquery-date-add-interval"],
)
def test_interval_stays_valid_in_vendor_dialects(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "x IN (,,1)",
        "x NOT IN (1,,,9)",
        "x NOT IN (1, /* missing */ ,9)",
        "SUM(/* missing */ ,x)",
        "COALESCE(x,,)",
        "COUNT(DISTINCT /* missing */ ,x)",
        "COALESCE(NULL, -- missing\n, 9)",
        "ROUND(COALESCE(x,,0), 2)",
        "CASE WHEN x IN (1,,2) THEN 1 END",
        "SUM(x) OVER (PARTITION BY /* missing */ ,y)",
        "SUM(x) OVER (PARTITION BY a,,,b)",
        "SUM(x) OVER (PARTITION BY x,,y ORDER BY z)",
        "ROW_NUMBER() OVER (ORDER BY ,x)",
        "ROW_NUMBER() OVER (ORDER BY x DESC NULLS LAST, ,y)",
        "SUM(x) FILTER (WHERE y IN (1,,3))",
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x,,y)",
        "CAST(x AS DECIMAL(10,,2))",
    ],
)
def test_portable_missing_list_item(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: missing expression before a comma"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "x IN (NULL, 9)",
        "x NOT IN (1, /* skipped , */ 9)",
        "x IN (1, NULL, 9)",
        "SUM(x) OVER (PARTITION BY partition, t.rows ORDER BY x DESC NULLS LAST, y)",
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY a, b)",
        "COALESCE(NULL, NULL, x)",
        "COALESCE('a,,b', '(', ',')",
        'COALESCE(t.",,", t."distinct", 0)',
        "COUNT(DISTINCT x)",
        "COUNT(*)",
        "CURRENT_DATE()",
        "SUM(x) OVER (PARTITION BY COALESCE(a, b), c ORDER BY y, z)",
        "CAST(x AS DECIMAL(10, 2))",
    ],
)
def test_portable_list_items_keep_values_and_quoted_commas(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_missing_list_item_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("COALESCE(x,,9)", "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_missing_list_item_keeps_field_and_metric_context() -> None:
    dataset = {
        **_ORDERS,
        "fields": [{"name": "flag", "expression": {"sql": "id IN (1,,9)"}}],
        "metrics": [{"name": "total", "expression": {"sql": "SUM(,amount)"}}],
    }
    assert _VALIDATE.validate_sql(_document([dataset], [])) == [
        "[SQL] Field 'orders.flag' in model 'm' (OSSIE_SQL_2026): missing expression before a comma",
        "[SQL] Metric 'orders.total' in model 'm' (OSSIE_SQL_2026): missing expression before a comma",
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validate_sql_rejects_portable_interval_on_sql() -> None:
    dataset = {
        **_ORDERS,
        "fields": [
            {
                "name": "week_later",
                "expression": {"sql": "order_date + INTERVAL '7 days'"},
            }
        ],
        "metrics": [{"name": "distinct_none", "expression": {"sql": "SUM(DISTINCT)"}}],
    }

    assert _VALIDATE.validate_sql(_document([dataset], [])) == [
        "[SQL] Field 'orders.week_later' in model 'm' (OSSIE_SQL_2026): INTERVAL is not part of OSSIE_SQL_2026",
        "[SQL] Metric 'orders.distinct_none' in model 'm' (OSSIE_SQL_2026): DISTINCT requires an argument",
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "name"),
    [
        # expression_language.md, Window Functions: ranking and offset functions.
        ("ROW_NUMBER()", "ROW_NUMBER"),
        ("RANK()", "RANK"),
        ("DENSE_RANK()", "DENSE_RANK"),
        ("NTILE(4)", "NTILE"),
        ("PERCENT_RANK()", "PERCENT_RANK"),
        ("CUME_DIST()", "CUME_DIST"),
        ("LAG(x, 1, 0)", "LAG"),
        ("LEAD(x)", "LEAD"),
        ("FIRST_VALUE(x)", "FIRST_VALUE"),
        ("LAST_VALUE(x)", "LAST_VALUE"),
        ("NTH_VALUE(x, 2)", "NTH_VALUE"),
        ("x - lag(x)", "LAG"),
        # Only the outer call is the window's function.
        ("RANK() OVER (ORDER BY LAG(x))", "LAG"),
        ("FIRST_VALUE(LAG(x)) OVER (ORDER BY d)", "LAG"),
    ],
)
def test_rejects_a_portable_window_function_without_over(expression: str, name: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == f"[SQL] ctx: {name} is a window function and needs an OVER clause"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "LAG(x, 1, 0) OVER (ORDER BY d)",
        "x - LEAD(x) OVER (PARTITION BY k ORDER BY d)",
        "FIRST_VALUE(x) IGNORE NULLS OVER (ORDER BY d)",
        "LAST_VALUE(x) RESPECT NULLS OVER (ORDER BY d)",
        "NTH_VALUE(x, 2) OVER (ORDER BY d ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)",
        "CUME_DIST() OVER (ORDER BY x)",
        "PERCENT_RANK() OVER (PARTITION BY k ORDER BY x)",
        "DENSE_RANK() OVER (ORDER BY x DESC NULLS LAST)",
    ],
)
def test_accepts_a_portable_window_function_with_over(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "x BETWEEN 1 5",
        "x NOT BETWEEN 1 /* AND */ 5",
        "x between 1 5 and flag",
        "x BETWEEN 'AND' z OR y BETWEEN 2 AND 3",
        "x BETWEEN (a AND b) TRUE",
        'x BETWEEN 1 5 OR "AND"(a, b)',
        'x BETWEEN 1 5 OR "AND" = 1',
        "x BETWEEN 1 5 OR active AND (a OR b)",
        'x BETWEEN 1 5 OR schema."AND"(a, b)',
        'x BETWEEN 1 5 OR "and"(a AND b, c)',
        'x BETWEEN 1 5 OR "OTHER"(a, b)',
        "SUM(CASE WHEN x BETWEEN 1 5 THEN x END)",
        "SUM(x) OVER (ORDER BY x BETWEEN 1 5 ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
    ],
)
def test_between_predicate_requires_and(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: BETWEEN needs AND between its bounds, as in x BETWEEN 1 AND 5"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "x NOT BETWEEN 1 /* low */ and 5 AND y BETWEEN 2 AND 3",
        "x BETWEEN (a AND b) AND TRUE",
        "x BETWEEN (CASE WHEN a AND b THEN 1 ELSE 2 END) AND 5",
        "SUM(x) OVER (ORDER BY x BETWEEN 1 AND 5 ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY x BETWEEN 1 AND 5 ROWS 1 PRECEDING)",
        'x BETWEEN 1 AND 5 OR "AND"(a, b)',
        'x BETWEEN 1 AND 5 OR "and"(a, b)',
        '"And" /* call */ (a, "AND"(b, c)) AND x NOT BETWEEN 1 AND 5',
        'x BETWEEN 1 AND 5 OR "AND"(a AND b, c)',
    ],
)
def test_between_predicate_keeps_its_own_and(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_between_separator_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("x BETWEEN 1 5", "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "frame",
    [
        "ROWS BETWEEN 1 PRECEDING AND t.following",
        "RANGE BETWEEN t.preceding AND CURRENT ROW",
        "ROWS BETWEEN 1 PRECEDING AND following",
        "ROWS BETWEEN UNBOUNDED AND CURRENT ROW",
        'rows between 1 preceding and "following"',
        "ROWS 2",
    ],
)
def test_portable_window_frame_bound_needs_a_direction(frame: str) -> None:
    expression = f"1 + SUM(x) OVER (ORDER BY x {frame})"
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == "[SQL] ctx: a window frame bound must be CURRENT ROW or end in PRECEDING or FOLLOWING"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "frame",
    [
        "ROWS CURRENT ROW PRECEDING",
        "RANGE CURRENT ROW FOLLOWING",
        "ROWS BETWEEN CURRENT ROW PRECEDING AND CURRENT ROW",
        "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW FOLLOWING",
        "rows between current row and current row following",
    ],
)
def test_portable_current_row_bound_takes_no_direction(frame: str) -> None:
    expression = f"1 + SUM(x) OVER (ORDER BY x {frame})"
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == "[SQL] ctx: CURRENT ROW in a window frame does not take PRECEDING or FOLLOWING"
    assert _VALIDATE.validate_sql_expression(expression, "POSTGRES", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("operator", ["+", "-", "*", "/", "%", "||", "+ -"])
def test_frame_direction_after_an_operator_is_an_operand(operator: str) -> None:
    for unit in ("rows", "range"):
        expression = f"SUM(x) OVER (ORDER BY a = {unit} BETWEEN b {operator} preceding AND c {operator} following)"
        error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
        assert error and "comparisons do not chain" in error, expression


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("operator", ["+ ~", "&", "|", "^"])
def test_frame_direction_after_a_non_portable_operator_is_rejected(operator: str) -> None:
    # OSSIE_SQL_2026 has none of these operators, so the error may name the operator instead of the chain.
    for unit in ("rows", "range"):
        expression = f"SUM(x) OVER (ORDER BY a = {unit} BETWEEN b {operator} preceding AND c {operator} following)"
        error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
        assert error and error.startswith("[SQL] ctx:"), expression


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "ordering",
    [
        "a = b ROWS BETWEEN x + preceding PRECEDING AND y - following FOLLOWING",
        'a = b RANGE BETWEEN "+" PRECEDING AND "*" FOLLOWING',
        "rows BETWEEN b + preceding AND c + following",
        "a = b ROWS BETWEEN -1 PRECEDING AND CURRENT ROW",
    ],
)
def test_frame_with_complete_offsets_or_a_single_predicate(ordering: str) -> None:
    expression = f"SUM(x) OVER (ORDER BY {ordering})"
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_frame_bound_check_is_portable_only() -> None:
    expression = "SUM(x) OVER (ORDER BY x ROWS 2)"
    assert _VALIDATE.validate_sql_expression(expression, "POSTGRES", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("bounds", ["2", "BETWEEN 1 AND 2", "2 PRECEDING", "BETWEEN 1 PRECEDING AND CURRENT ROW"])
def test_groups_is_not_a_portable_frame_unit(bounds: str) -> None:
    expression = f"SUM(x) OVER (ORDER BY x GROUPS {bounds})"
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == "[SQL] ctx: a window frame must use ROWS or RANGE"
    assert _VALIDATE.validate_sql_expression(expression, "POSTGRES", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_groups_as_an_ordering_column_is_not_a_frame_unit() -> None:
    expression = "SUM(x) OVER (ORDER BY groups ROWS 2 PRECEDING)"
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


_FRAME_BOUNDS_ERROR = (
    "[SQL] ctx: a window frame needs its bounds; write one after ROWS or RANGE, as in ROWS UNBOUNDED PRECEDING, "
    "or two after BETWEEN, as in ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"
)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "frame",
    [
        "ROWS",
        "RANGE",
        "rows",
        "ROWS BETWEEN",
        "RANGE BETWEEN AND",
        "ROWS BETWEEN AND CURRENT ROW",
        "ROWS AND CURRENT ROW",
        "ROWS BETWEEN 1 PRECEDING",
        "range between current row",
        "ROWS BETWEEN 1 PRECEDING AND",
        "RANGE BETWEEN UNBOUNDED PRECEDING AND",
        "ROWS 1 PRECEDING AND",
        "ROWS BETWEEN (CASE WHEN a AND b THEN 1 ELSE 2 END) PRECEDING",
        "ROWS BETWEEN CASE WHEN a AND b THEN 1 ELSE 2 END PRECEDING",
    ],
)
def test_portable_window_frame_needs_its_bounds(frame: str) -> None:
    expression = f"1 + SUM(x) OVER (ORDER BY x {frame})"
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == _FRAME_BOUNDS_ERROR


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(x) OVER (ROWS)",
        "SUM(x) OVER (PARTITION BY y RANGE)",
        "SUM(x) OVER (PARTITION BY a BETWEEN 1 AND 2 ORDER BY x RANGE BETWEEN 1 PRECEDING)",
        "SUM(x) OVER (ORDER BY x ROWS 1 PRECEDING) + SUM(y) OVER (ORDER BY y ROWS BETWEEN 1 PRECEDING)",
    ],
)
def test_portable_window_frame_needs_its_bounds_in_any_window(expression: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == _FRAME_BOUNDS_ERROR


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(x) OVER (ORDER BY x ROWS UNBOUNDED PRECEDING)",
        "SUM(x) OVER (ORDER BY x RANGE CURRENT ROW)",
        "SUM(x) OVER (ORDER BY x RANGE UNBOUNDED FOLLOWING)",
        "SUM(x) OVER (ROWS 2 PRECEDING)",
        "SUM(x) OVER (ORDER BY x ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY x RANGE BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)",
        "SUM(x) OVER (ORDER BY x ROWS BETWEEN (CASE WHEN a AND b THEN 1 ELSE 2 END) PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY rows BETWEEN 1 AND 2 ROWS UNBOUNDED PRECEDING)",
        "SUM(x) OVER (PARTITION BY a BETWEEN 1 AND 2 ORDER BY x ROWS 1 PRECEDING)",
        "SUM(x) OVER (ORDER BY CASE WHEN a BETWEEN 1 AND 2 THEN 1 END ROWS 1 PRECEDING)",
    ],
)
def test_portable_window_frame_with_its_bounds_is_accepted(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_groups_frame_without_a_bound_is_reported_as_groups() -> None:
    error = _VALIDATE.validate_sql_expression("SUM(x) OVER (ORDER BY x GROUPS)", "OSSIE_SQL_2026", "ctx")

    assert error == "[SQL] ctx: a window frame must use ROWS or RANGE"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_metric_call_over_a_frame_without_a_bound_is_reported_as_metric() -> None:
    error = _VALIDATE.validate_sql_expression("METRIC(SUM(x)) OVER (ROWS)", "OSSIE_SQL_2026", "ctx")

    assert error == f"[SQL] ctx: {_METRIC_CALL_ERROR}"


_FRAME_BETWEEN_ERROR = "[SQL] ctx: two window frame bounds need BETWEEN, as in ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "frame",
    [
        "ROWS 1 PRECEDING AND CURRENT ROW",
        "RANGE UNBOUNDED PRECEDING AND CURRENT ROW",
        "ROWS CURRENT ROW AND UNBOUNDED FOLLOWING",
        "rows 2 preceding and 1 following",
        "ROWS (1) PRECEDING AND (2) FOLLOWING",
        "ROWS CASE WHEN a AND b THEN 1 END PRECEDING AND CURRENT ROW",
        "ROWS 1 PRECEDING AND rows FOLLOWING",
    ],
)
def test_portable_window_frame_with_two_bounds_needs_between(frame: str) -> None:
    expression = f"1 + SUM(x) OVER (ORDER BY x {frame})"
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == _FRAME_BETWEEN_ERROR


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(x) OVER (PARTITION BY y RANGE 1 PRECEDING AND 1 FOLLOWING)",
        "SUM(x) OVER (ORDER BY a BETWEEN 1 AND 2 ROWS 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY a AND b ROWS 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER () + SUM(y) OVER (ORDER BY y ROWS 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY (SUM(y) OVER (ORDER BY y ROWS 1 PRECEDING AND CURRENT ROW)) ROWS 1 PRECEDING)",
    ],
)
def test_portable_window_frame_with_two_bounds_needs_between_in_any_window(expression: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == _FRAME_BETWEEN_ERROR


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(x) OVER (ORDER BY a AND b ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (PARTITION BY a BETWEEN 1 AND 2 ORDER BY x ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING)",
        "SUM(x) OVER (ORDER BY x ROWS BETWEEN CASE WHEN a AND b THEN 1 END PRECEDING AND CURRENT ROW)",
        "SUM(x) OVER (ORDER BY a AND b ROWS 1 PRECEDING) + SUM(y) OVER (ORDER BY y ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
        # Columns named like frame words: this AND is in ORDER BY, and the
        # window has no frame, whatever the other window has.
        "SUM(x) OVER (ORDER BY rows, preceding AND following) + SUM(y) OVER (ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
    ],
)
def test_and_outside_a_window_frame_is_not_a_missing_between(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(x) OVER (ORDER BY x ROWS)",
        "SUM(x) OVER (RANGE)",
        "SUM(x) OVER (ORDER BY x ROWS BETWEEN 1 PRECEDING)",
        "SUM(x) OVER (ORDER BY x ROWS 1 PRECEDING AND)",
        "SUM(x) OVER (ORDER BY x ROWS 1 PRECEDING AND CURRENT ROW)",
    ],
)
@pytest.mark.parametrize("dialect", ["POSTGRES", "DUCKDB", "DATABRICKS", "SNOWFLAKE", "BIGQUERY", "TSQL"])
def test_window_frame_bounds_are_unchanged_in_other_dialects(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(x) OVER (PARTITION BY)",
        "SUM(x) OVER (partition by /* key */ ORDER BY y)",
        "ROW_NUMBER() OVER (PARTITION BY ORDER BY y ROWS 1 PRECEDING)",
        "SUM(x) OVER (PARTITION BY a) + AVG(y) OVER (PARTITION BY /* missing */)",
    ],
)
def test_partition_by_requires_a_key(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: PARTITION BY requires at least one expression"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "window",
    ["", "ORDER BY y", "PARTITION BY rows", 'PARTITION BY "order by"', "PARTITION BY x, y ORDER BY z"],
)
def test_window_without_partition_or_with_keys(window: str) -> None:
    assert _VALIDATE.validate_sql_expression(f"SUM(x) OVER ({window})", "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_partition_key_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("SUM(x) OVER (PARTITION BY)", "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_window_function_without_over_is_left_to_other_dialects() -> None:
    # The rule is the portable language's; a vendor dialect keeps its own.
    assert _VALIDATE.validate_sql_expression("RANK()", "SNOWFLAKE", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "frame",
    [
        "ROWS 2 PRECEDING EXCLUDE CURRENT ROW",
        "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW EXCLUDE GROUP",
        "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW EXCLUDE TIES",
        "range unbounded preceding exclude no others",
    ],
)
def test_window_frame_exclusion_is_not_portable(frame: str) -> None:
    expression = f"SUM(x) OVER (ORDER BY x ROWS CURRENT ROW) + SUM(x) OVER (ORDER BY x {frame})"
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == "[SQL] ctx: EXCLUDE in a window frame is not part of OSSIE_SQL_2026"
    for dialect in ("POSTGRES", "DUCKDB"):
        assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_exclude_in_an_identifier_or_comment_is_not_a_frame_exclusion() -> None:
    expression = 'SUM(x) OVER (ORDER BY "exclude" ROWS 2 PRECEDING /* EXCLUDE GROUP */)'
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


_NAMED_WINDOW_ERROR = (
    "[SQL] ctx: a named window is not part of OSSIE_SQL_2026; write the window inline, as in OVER (PARTITION BY ...)"
)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "COUNT(*) OVER w",
        "SUM(x) OVER W",
        "SUM(x) OVER (w)",
        "SUM(x) OVER (w ORDER BY x)",
        "SUM(x) over (W order by x rows between 1 preceding and current row)",
        "1 + ROW_NUMBER() OVER (w)",
        # The window is on SUM; AGG is only an argument or a sort key.
        "SUM(AGG(orders.order_revenue)) OVER w",
        "SUM(x) OVER (w ORDER BY AGG(orders.order_revenue))",
    ],
)
def test_named_window_reference_is_not_portable(expression: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == _NAMED_WINDOW_ERROR


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "modifier"),
    [
        ("AGG(orders.order_revenue) OVER w", "an OVER clause"),
        ("agg(orders.order_revenue) OVER (w)", "an OVER clause"),
        ("AGG(orders.order_revenue) OVER (w ORDER BY x)", "an OVER clause"),
        ("(AGG(orders.order_revenue)) OVER w", "an OVER clause"),
        ("1 + AGG(orders.order_revenue) OVER w", "an OVER clause"),
        # As for an inline window, the innermost modifier is the one named.
        ("AGG(orders.order_revenue) FILTER (WHERE x = 1) OVER w", "a FILTER (WHERE ...) clause"),
        ("AGG(orders.order_revenue) IGNORE NULLS OVER w", "an IGNORE NULLS clause"),
    ],
)
def test_named_window_on_agg_does_not_suggest_an_inline_window(expression: str, modifier: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == f"[SQL] ctx: AGG(orders.order_revenue) has {modifier}; AGG does not take one"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    ["COUNT(*) OVER w", "SUM(x) OVER (w)", "SUM(x) OVER (w ORDER BY x)"],
)
@pytest.mark.parametrize("dialect", ["POSTGRES", "DUCKDB", "DATABRICKS", "SNOWFLAKE", "BIGQUERY", "TSQL"])
def test_named_window_reference_is_unchanged_in_other_dialects(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


_METRIC_CALL_ERROR = (
    "METRIC is reserved for metric definition and cannot be called. A metrics entry already "
    "marks its expression as a measure: in a metric, remove the METRIC wrapper, as in "
    "SUM(amount) rather than METRIC(SUM(amount)); in a field, define the aggregation as a "
    "metric instead"
)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        # expression_language.md, Metric Definition: METRIC is reserved, and the
        # spec names this expression as the invalid one.
        "METRIC(SUM(amount))",
        # Function names are case insensitive, so the reservation covers every
        # capitalization.
        "metric(SUM(amount))",
        "Metric(SUM(amount))",
        # The call is rejected wherever it sits, not only at the root.
        "SUM(METRIC(amount))",
        "METRIC(SUM(amount)) + 1",
        "COALESCE(METRIC(SUM(amount)), 0)",
        # No aggregate inside, so only the reserved name makes this invalid.
        "METRIC(amount)",
    ],
    ids=[
        "spec-example",
        "lower-case",
        "mixed-case",
        "inside-an-aggregate",
        "as-an-operand",
        "inside-a-scalar-call",
        "no-aggregate",
    ],
)
def test_rejects_a_portable_metric_call(expression: str) -> None:
    error = _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx")

    assert error == f"[SQL] ctx: {_METRIC_CALL_ERROR}"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        # The reservation applies only to OSSIE_SQL_2026.
        ("METRIC(SUM(amount))", "SNOWFLAKE"),
        ("METRIC(SUM(amount))", "POSTGRES"),
        # It covers only the function name, so a column may still be named metric.
        ("SUM(metric)", "OSSIE_SQL_2026"),
        ("metric + 1", "OSSIE_SQL_2026"),
        ('SUM("metric")', "OSSIE_SQL_2026"),
        ("SUM(t.metric)", "OSSIE_SQL_2026"),
        # A different function whose name only contains the reserved one.
        ("METRICS(a)", "OSSIE_SQL_2026"),
        ("MY_METRIC(a)", "OSSIE_SQL_2026"),
    ],
    ids=[
        "snowflake",
        "postgres",
        "column-in-an-aggregate",
        "column-in-arithmetic",
        "quoted-column",
        "qualified-column",
        "longer-function-name",
        "suffixed-function-name",
    ],
)
def test_the_metric_reservation_covers_only_a_portable_call(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validate_sql_rejects_a_metric_call_and_keeps_the_name_free() -> None:
    # The reservation does not stop a metric from being named metric.
    dataset = {
        **_ORDERS,
        "metrics": [
            {"name": "wrapped", "expression": {"sql": "METRIC(SUM(amount))"}},
            {"name": "metric", "expression": {"sql": "SUM(amount)"}},
        ],
    }

    assert _VALIDATE.validate_sql(_document([dataset], [])) == [
        f"[SQL] Metric 'orders.wrapped' in model 'm' (OSSIE_SQL_2026): {_METRIC_CALL_ERROR}"
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validate_semantic_model_rejects_a_metric_call_in_a_field() -> None:
    # The error is the only one reported for the field. Its advice must not be
    # to drop the wrapper alone: SUM(amount) in a field is the field-aggregate
    # error, so the message also points a field at a metric.
    dataset = {
        **_ORDERS,
        "fields": [*_ORDERS["fields"], {"name": "wrapped", "expression": {"sql": "METRIC(SUM(amount))"}}],
    }

    assert _VALIDATE.validate_semantic_model(_document([dataset], [])) == [
        f"[SQL] Field 'orders.wrapped' in model 'm' (OSSIE_SQL_2026): {_METRIC_CALL_ERROR}"
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_select_distinct_is_a_query_not_a_bare_distinct() -> None:
    # SELECT DISTINCT stores an empty Distinct on Select.args["distinct"]; it is
    # a query modifier rather than a bare DISTINCT inside a function call. The
    # query is reported as a query, by its first clause, and never as
    # "DISTINCT requires an argument".
    error = _VALIDATE.validate_sql_expression("SELECT DISTINCT a FROM t", "OSSIE_SQL_2026", "ctx")
    assert error is not None and "not a query" in error
    assert "requires an argument" not in error
    # Another dialect is opaque to the specification and keeps it.
    assert _VALIDATE.validate_sql_expression("SELECT DISTINCT a FROM t", "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "order_date + INTERVAL '7 days'",
        "x IN ()",
        "a b",
        "SUM(DISTINCT)",
        "(SELECT SUM(o.amount) FROM orders o)",
        "SUM(x) UNION SELECT 1",
    ],
    ids=["interval", "empty-in", "alias", "bare-distinct", "subquery", "set-operation"],
)
def test_parse_tree_returns_none_for_rejected_portable_constructs(expression: str) -> None:
    assert _VALIDATE.parse_tree(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_parse_tree_keeps_interval_in_vendor_dialects() -> None:
    assert _VALIDATE.parse_tree("order_date + INTERVAL '7 days'", "POSTGRES", "ctx") is not None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_rejected_portable_constructs_do_not_emit_secondary_scope_or_drift_diagnostics() -> None:
    # A portable expression that validate_sql rejects must be treated as unparsed
    # by downstream checks so they do not add [Scope] or [Drift] noise.
    dataset = {
        **_ORDERS,
        "metrics": [
            {"name": "alias_metric", "expression": {"sql": "unknown_col b"}},
            {
                "name": "distinct_metric",
                "expression": {
                    "sql": "SUM(DISTINCT)",
                    "nonportable_dialects": [{"dialect": "POSTGRES", "expression": "SUM(DISTINCT customer_id)"}],
                },
            },
            # The columns inside a subquery are not the metric's references.
            {"name": "subquery_metric", "expression": {"sql": "(SELECT SUM(o.amount) FROM orders o)"}},
        ],
    }
    document = _document([dataset], [])

    assert _VALIDATE.validate_metric_scoping(document) == []
    assert _VALIDATE.validate_metric_agreement(document) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "price quantity",
        "SUM(price) no_such_field",
        "SUM(orders.price) AS total",
        "a b",
        "a AS b",
        "a IS",
    ],
    ids=["juxtaposition", "trailing-name", "explicit-as", "a-b", "a-as-b", "a-is"],
)
@pytest.mark.parametrize(
    "dialect",
    ["OSSIE_SQL_2026", "ANSI_SQL", "POSTGRES", "BIGQUERY"],
)
def test_rejects_an_alias_root_in_every_dialect(expression: str, dialect: str) -> None:
    """Reject a trailing name sqlglot parsed as Alias; wrap already refused that shape."""
    error = _VALIDATE.validate_sql_expression(expression, dialect, "ctx")

    assert error == "[SQL] ctx: expected an expression, found an alias"
    assert _VALIDATE.parse_tree(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CAST(v AS DECIMAL(10, 2, 3))",
        "TRY_CAST(v AS NUMERIC(10, 2, 3))",
        "SUM(CAST(v AS VARCHAR(10, 2, 3)))",
        "CAST(CAST(v AS DECIMAL(10, 2 /* scale */, 3, 4)) AS INTEGER)",
        "CAST(v AS DECIMAL(10, 2)) + CAST(w AS DECIMAL(10, 2, 3))",
        "CONVERT(v, DECIMAL(10, 2, 3))",
        "SAFE_CAST(v AS DECIMAL(10, 2, 3))",
    ],
)
def test_portable_cast_limits_type_parameters(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: a cast target type takes at most two parameters"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CAST(v AS INTEGER)",
        "CAST('a,b,c' AS VARCHAR(10))",
        "TRY_CAST(ROUND(v, 2) AS DECIMAL(10 /* , 3 */, 2))",
        "CAST(CAST(v AS DECIMAL(10, 2)) AS DECIMAL(12, 3))",
        "COALESCE(a, b, c)",
    ],
)
def test_portable_cast_counts_only_parameters_of_each_type(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_cast_parameter_limit_is_specific_to_portable_sql() -> None:
    assert _VALIDATE.validate_sql_expression("CAST(v AS DECIMAL(10, 2, 3))", "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", ["CAST(price AS DECIMAL)", "a IS NULL"], ids=["cast", "is-null"])
@pytest.mark.parametrize("dialect", ["OSSIE_SQL_2026", "ANSI_SQL"])
def test_cast_and_is_null_are_not_an_alias_root(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CAST(v AS DECIMAL(10 2,1))",
        "CAST(v AS DECIMAL(10,2 2))",
        "TRY_CAST(v AS DECIMAL(10 /* , */ 2))",
        "CAST(v AS VARCHAR(1 2))",
        "SUM(CAST(v AS DECIMAL(10, 2 /* gap */ 3)))",
        "CAST(CAST(v AS DECIMAL(10 2)) AS INTEGER)",
        "CAST(v AS DECIMAL(10 .2))",
        "CAST(v AS DECIMAL(10 .2, 1))",
        "CAST(v AS DECIMAL(10, 2 .5))",
        "TRY_CAST(v AS DECIMAL(10 /* , */ .2))",
        "CAST(v AS DECIMAL(1.2.3))",
        "CAST(v AS DECIMAL(.5 2))",
        "CAST(v AS DECIMAL(.5.3))",
    ],
)
def test_portable_invalid_cast_parameters(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: missing comma between numeric type parameters"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "CAST(v AS DECIMAL(10,2))",
        "TRY_CAST(v AS DECIMAL(10 /* 2 */, 2))",
        "CAST(v AS VARCHAR(10))",
        "CAST(CAST(v AS DECIMAL(10, 2)) AS INTEGER)",
        "CAST(v AS DECIMAL(10, .5))",
        "CAST(v AS DECIMAL(.5e3))",
        "CAST('10 2' AS VARCHAR)",
        'CAST("10 2" AS INTEGER)',
        "'AS DECIMAL(10 2)'",
    ],
)
def test_portable_valid_cast_parameters(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_cast_parameters_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("CAST(v AS DECIMAL(10 2,1))", "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validate_sql_rejects_an_alias_root_in_ansi_sql() -> None:
    """Reject an Alias root in ANSI_SQL; #777 only walks aliases in OSSIE_SQL_2026."""
    dataset = {
        **_ORDERS,
        "fields": [
            {
                "name": "line_total",
                "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "price quantity"}]},
            }
        ],
        "metrics": [
            {
                "name": "total_price",
                "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(price) no_such_field"}]},
            }
        ],
    }
    document = _document([dataset], [])
    document["metrics"] = [
        {
            "name": "order_total",
            "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(orders.price) AS total"}]},
        }
    ]

    assert _VALIDATE.validate_sql(document) == [
        "[SQL] Field 'orders.line_total' in model 'm' (ANSI_SQL): expected an expression, found an alias",
        "[SQL] Metric 'orders.total_price' in model 'm' (ANSI_SQL): expected an expression, found an alias",
        "[SQL] Metric 'order_total' in model 'm' (ANSI_SQL): expected an expression, found an alias",
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_alias_root_does_not_report_the_alias_as_an_undeclared_field() -> None:
    """Treat the alias as unparsed so scope does not report no_such_field as a column."""
    dataset = {
        **_ORDERS,
        "fields": [_field("price"), _field("quantity")],
        "metrics": [
            {
                "name": "total_price",
                "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(price) no_such_field"}]},
            }
        ],
    }
    document = _document([dataset], [])

    assert _VALIDATE.validate_sql(document) == [
        "[SQL] Metric 'orders.total_price' in model 'm' (ANSI_SQL): expected an expression, found an alias",
    ]
    assert _VALIDATE.validate_metric_scoping(document) == []


def _parse_ossie_sql(expression: str):
    """Parse *expression* the way the validator parses an OSSIE_SQL_2026 body."""
    return _VALIDATE.sqlglot.parse_one(expression, dialect=_VALIDATE.SQLGLOT_DIALECTS[_VALIDATE.PORTABLE_DIALECT])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "v NOT NULL",
        "v IS NOT NOT NULL",
        "v IS NOT NOT NOT NULL",
        '"x" /* IS */ NOT NULL',
        "COALESCE(x, 0) NOT NULL",
        "CASE WHEN x NOT NULL THEN 1 END",
        "SUM(x) FILTER (WHERE v NOT NULL)",
        "NULL NOT NULL",
        "v is not /* gap */ not null",
    ],
)
def test_portable_invalid_null_predicate(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") == (
        "[SQL] ctx: write IS NULL or IS NOT NULL for a NULL predicate"
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "v IS NULL",
        "v IS NOT NULL",
        "NOT NULL",
        "NOT NOT NULL",
        "CASE NOT NULL WHEN TRUE THEN NOT NULL ELSE NOT NULL END",
        "v AND NOT NULL",
        "COALESCE(v, NOT NULL)",
        "COUNT(DISTINCT NOT NULL)",
        "COUNT(*) FILTER (WHERE NOT NULL)",
        "SUM(x) OVER (PARTITION BY NOT NULL ORDER BY NOT NULL)",
        "EXTRACT(DAY FROM NOT NULL)",
        "POSITION(x IN NOT NULL)",
        "x OR NOT NULL",
        "CASE WHEN NOT NULL THEN 1 ELSE 0 END",
        "COALESCE(NOT NULL, FALSE)",
        "'x NOT NULL'",
        '"x NOT NULL"',
        "SUM(x) FILTER (WHERE x IS NOT NULL)",
        "x IS NOT DISTINCT FROM NULL",
        "x IS /* NOT */ NOT NULL",
        "NOT (x IS NULL)",
    ],
)
def test_portable_valid_null_predicate(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_null_predicate_check_is_portable_only() -> None:
    assert _VALIDATE.validate_sql_expression("v NOT NULL", "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_not_binds_looser_than_comparison() -> None:
    """`NOT a = b` is `NOT (a = b)`, the rank expression_language.md gives NOT.

    Listing NOT among the unary operators would instead read it as `(NOT a) = b`,
    which negates a before comparing it and is a different expression. Pinned so
    the precedence table and the parser behind it cannot drift apart.
    """
    exp = _VALIDATE.sqlglot.exp
    tree = _parse_ossie_sql("NOT a = b")

    assert isinstance(tree, exp.Not)
    assert isinstance(tree.this, exp.EQ)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_unary_minus_binds_tighter_than_comparison() -> None:
    """`- a = b` is `(-a) = b`: the operators NOT was listed beside do bind first."""
    exp = _VALIDATE.sqlglot.exp
    tree = _parse_ossie_sql("- a = b")

    assert isinstance(tree, exp.EQ)
    assert isinstance(tree.this, exp.Neg)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_not_binds_tighter_than_and() -> None:
    """`NOT a AND b` is `(NOT a) AND b`, placing NOT above AND rather than below."""
    exp = _VALIDATE.sqlglot.exp
    tree = _parse_ossie_sql("NOT a AND b")

    assert isinstance(tree, exp.And)
    assert isinstance(tree.this, exp.Not)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_unsupported_dialect_is_skipped() -> None:
    # A dialect this validator cannot parse is skipped, not parsed as ANSI.
    assert "DB_DIALECT" not in _VALIDATE.SQLGLOT_DIALECTS
    error = _VALIDATE.validate_sql_expression("this is not sql @ all", "DB_DIALECT", "ctx")

    assert error is None


def test_portable_expression_is_validated_as_ossie_sql_2026(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The portable `sql` is validated as OSSIE_SQL_2026, alongside `nonportable_dialects`.
    seen = []

    def record_expression(expression: str, dialect: str, context: str) -> None:
        seen.append((expression, dialect, context))

    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", True)
    monkeypatch.setattr(_VALIDATE, "validate_sql_expression", record_expression)
    expression = {
        "sql": "amount",
        "nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "amount"}],
    }
    dataset = {**_ORDERS, "fields": [{"name": "value", "expression": expression}]}
    document = _document([dataset], [])

    assert _VALIDATE.validate_sql(document) == []
    assert seen == [
        ("amount", "OSSIE_SQL_2026", "Field 'orders.value' in model 'm' (OSSIE_SQL_2026)"),
        ("amount", "ANSI_SQL", "Field 'orders.value' in model 'm' (ANSI_SQL)"),
    ]


def test_schema_accepts_portable_only_expression(core_schema: dict) -> None:
    # The portable `sql` may stand alone, with no `nonportable_dialects` (schema anyOf).
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": {"sql": "amount"}}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == []


def test_schema_rejects_expression_with_neither_form(core_schema: dict) -> None:
    # An expression object carrying neither `sql` nor `nonportable_dialects` is invalid.
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": {}}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == [
        "[Schema] datasets -> 0 -> fields -> 0 -> expression: {} is not valid under any of the given schemas"
    ]


def test_schema_rejects_empty_dialects_without_portable_form(core_schema: dict) -> None:
    # An explicitly empty `nonportable_dialects` list still fails min_length.
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": {"nonportable_dialects": []}}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == [
        "[Schema] datasets -> 0 -> fields -> 0 -> expression -> nonportable_dialects: [] should be non-empty"
    ]


def test_schema_rejects_empty_portable_sql(core_schema: dict) -> None:
    # `sql` requires minLength 1, so an empty portable form fails the schema
    # rather than slipping through to the SQL validator.
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": {"sql": ""}}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == [
        "[Schema] datasets -> 0 -> fields -> 0 -> expression -> sql: '' should be non-empty"
    ]


def test_schema_rejects_empty_dialect(core_schema: dict) -> None:
    # `dialect` requires minLength 1, so an empty dialect fails the schema rather
    # than producing an "is not supported by this validator" warning.
    expression = {"nonportable_dialects": [{"dialect": "", "expression": "x"}]}
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": expression}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == [
        "[Schema] datasets -> 0 -> fields -> 0 -> expression -> nonportable_dialects -> 0 -> dialect: '' should be non-empty"
    ]


def test_schema_rejects_empty_dialect_expression(core_schema: dict) -> None:
    # The per-dialect `expression` requires minLength 1, like `sql`.
    expression = {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": ""}]}
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": expression}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == [
        "[Schema] datasets -> 0 -> fields -> 0 -> expression -> nonportable_dialects -> 0 -> expression: '' should be non-empty"
    ]


def test_schema_rejects_empty_vendor_name(core_schema: dict) -> None:
    # `vendor_name` requires minLength 1.
    dataset = {**_ORDERS, "nonportable_extensions": [{"vendor_name": "", "data": {}}]}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == [
        "[Schema] datasets -> 0 -> nonportable_extensions -> 0 -> vendor_name: '' should be non-empty"
    ]


def test_unsupported_dialect_emits_one_deduped_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    # A dialect this validator cannot parse is nonfatal, but one warning per dialect
    # reports that its expressions went unchecked. The field and metric below share
    # the dialect, so they collapse into a single warning carrying the count.
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", True)
    expression = {"nonportable_dialects": [{"dialect": "ACME_SQL", "expression": "x"}]}
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": expression}]}
    document = _document([dataset], [])
    document["metrics"] = [{"name": "total", "expression": expression}]

    result = _VALIDATE.validate_sql(document)

    assert result == ["[SQL] Warning: dialect 'ACME_SQL' is not supported by this validator; 2 expressions not syntax-checked"]
    assert all(isinstance(item, _VALIDATE.ValidationWarning) for item in result)


def test_distinct_unsupported_dialects_each_warn_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two different unsupported dialects produce two warnings, sorted by name.
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", True)
    fields = [
        {"name": "a", "expression": {"nonportable_dialects": [{"dialect": "ZETA_SQL", "expression": "x"}]}},
        {"name": "b", "expression": {"nonportable_dialects": [{"dialect": "ACME_SQL", "expression": "y"}]}},
    ]
    dataset = {**_ORDERS, "fields": fields}

    assert _VALIDATE.validate_sql(_document([dataset], [])) == [
        "[SQL] Warning: dialect 'ACME_SQL' is not supported by this validator; 1 expression not syntax-checked",
        "[SQL] Warning: dialect 'ZETA_SQL' is not supported by this validator; 1 expression not syntax-checked",
    ]


def test_known_unparseable_dialect_is_not_flagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # MDX is a known non-SQL dialect: it is skipped silently, not warned as unsupported.
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", True)
    expression = {"nonportable_dialects": [{"dialect": "MDX", "expression": "[Measures].[Sales]"}]}
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": expression}]}

    assert _VALIDATE.validate_sql(_document([dataset], [])) == []


def test_unsupported_dialect_warning_suggests_a_close_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A near-miss of a known dialect gets a "did you mean" hint.
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", True)
    expression = {"nonportable_dialects": [{"dialect": "SNOWFLKE", "expression": "x"}]}
    dataset = {**_ORDERS, "fields": [{"name": "f", "expression": expression}]}

    assert _VALIDATE.validate_sql(_document([dataset], [])) == [
        "[SQL] Warning: dialect 'SNOWFLKE' is not supported by this validator; "
        "1 expression not syntax-checked. Did you mean 'SNOWFLAKE'?"
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "amount; DROP TABLE customers",
        "SUM(amount); SELECT 1",
        "SELECT amount; DROP TABLE customers",
    ],
    ids=["column-then-statement", "aggregate-then-select", "select-then-statement"],
)
def test_rejects_an_expression_holding_more_than_one_statement(expression: str) -> None:
    """A field or metric holds one expression; `parse_one` returns a Block for a list."""
    error = _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx")

    assert error == "[SQL] ctx: expected a single expression but found 2 statements"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "kind"),
    [
        ("DROP TABLE t", "DROP"),
        ("DELETE FROM orders", "DELETE"),
        ("GRANT SELECT ON orders TO public", "GRANT"),
        ("REVOKE SELECT ON t FROM u", "REVOKE"),
        ("ANALYZE t", "ANALYZE"),
        ("INSERT INTO orders VALUES (1)", "INSERT"),
        ("UPDATE orders SET x = 1", "UPDATE"),
        ("CREATE TABLE t (id INT)", "CREATE"),
        ("TRUNCATE TABLE orders", "TRUNCATE TABLE"),
        ("ALTER TABLE orders ADD COLUMN x INT", "ALTER"),
        ("BEGIN TRANSACTION", "TRANSACTION"),
        ("COMMIT WORK", "COMMIT"),
        ("SET x = 1", "SET"),
        ("USE db", "USE"),
        ("SHOW TABLES", "COMMAND"),
        ("CALL p()", "COMMAND"),
        ("DESCRIBE t", "DESCRIBE"),
    ],
    ids=[
        "drop",
        "delete",
        "grant",
        "revoke",
        "analyze",
        "insert",
        "update",
        "create",
        "truncate",
        "alter",
        "begin-transaction",
        "commit-work",
        "set",
        "use",
        "show-tables",
        "call",
        "describe",
    ],
)
def test_rejects_a_sql_statement_used_as_an_expression(expression: str, kind: str) -> None:
    """A single DDL/DML/session statement is not a field or metric expression."""
    error = _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx")

    assert error == f"[SQL] ctx: expected an expression, found a {kind} statement"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_rejects_a_sql_statement_in_ossie_sql_2026() -> None:
    error = _VALIDATE.validate_sql_expression("DROP TABLE t", "OSSIE_SQL_2026", "ctx")

    assert error == "[SQL] ctx: expected an expression, found a DROP statement"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["ANSI_SQL", "OSSIE_SQL_2026", "SNOWFLAKE"])
@pytest.mark.parametrize(
    ("expression", "kind"),
    [
        ("DROP TABLE orders; -- cleanup", "DROP"),
        ("DELETE FROM orders; -- x", "DELETE"),
        ("DROP TABLE orders; /* cleanup */", "DROP"),
        ("TRUNCATE TABLE orders;\n-- cleanup", "TRUNCATE TABLE"),
        ("GRANT SELECT ON orders TO public;; -- x", "GRANT"),
    ],
    ids=["drop", "delete", "block-comment", "comment-on-next-line", "two-semicolons"],
)
def test_rejects_a_statement_followed_by_a_comment(expression: str, kind: str, dialect: str) -> None:
    """`parse_one` returns the statement and the comment's Semicolon in a Block.

    That is one statement to the count check, so the kind check has to read the
    statement inside the Block.
    """
    error = _VALIDATE.validate_sql_expression(expression, dialect, "ctx")

    assert error == f"[SQL] ctx: expected an expression, found a {kind} statement"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["ANSI_SQL", "OSSIE_SQL_2026"])
@pytest.mark.parametrize(
    "expression",
    [
        "amount; -- note",
        "SUM(amount); /* total */",
        "commit; -- a column named commit",
        "drop * 2; -- c",
        "comment IS NOT NULL; -- c",
    ],
    ids=["column", "aggregate", "keyword-column", "first-token-quoted", "select-wrap"],
)
def test_accepts_an_expression_followed_by_a_comment(expression: str, dialect: str) -> None:
    """A comment after the semicolon leaves one expression, keyword-named columns included."""
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect", "kind"),
    [
        ("SHOW TABLES", "SNOWFLAKE", "SHOW"),
        ("UNDROP TABLE t", "SNOWFLAKE", "UNDROP"),
        ("PUT file://x @stage", "SNOWFLAKE", "PUT"),
        ("GET @stage 'file://x'", "SNOWFLAKE", "GET"),
        ("LIST @stage", "SNOWFLAKE", "LIST STAGE"),
        ("REFRESH TABLE t", "DATABRICKS", "REFRESH"),
        ("UNCACHE TABLE t", "DATABRICKS", "UNCACHE"),
        ("LOAD DATA INPATH 'x' INTO TABLE t", "DATABRICKS", "LOAD DATA"),
        ("ADD JAR /tmp/x.jar", "DATABRICKS", "COMMAND"),
        ("CACHE TABLE t", "ANSI_SQL", "CACHE"),
        ("KILL 1", "ANSI_SQL", "KILL"),
        ("DECLARE x INT64", "BIGQUERY", "DECLARE"),
        ("EXPORT DATA OPTIONS(uri='gs://b/p') AS SELECT 1", "BIGQUERY", "EXPORT"),
        ("BEGIN TRANSACTION", "BIGQUERY", "TRANSACTION"),
        ("BEGIN TRANSACTION;", "BIGQUERY", "TRANSACTION"),
        ("INSTALL httpfs", "DUCKDB", "INSTALL"),
        ("FORCE INSTALL httpfs", "DUCKDB", "INSTALL"),
        ("ATTACH 'https://example.com/x.db' AS y", "DUCKDB", "ATTACH"),
        ("DETACH y", "DUCKDB", "DETACH"),
        ("SUMMARIZE orders", "DUCKDB", "SUMMARIZE"),
    ],
    ids=[
        "snowflake-show",
        "snowflake-undrop",
        "snowflake-put",
        "snowflake-get",
        "snowflake-list",
        "databricks-refresh",
        "databricks-uncache",
        "databricks-load-data",
        "databricks-add-jar",
        "ansi-cache",
        "ansi-kill",
        "bigquery-declare",
        "bigquery-export",
        "bigquery-begin-transaction",
        "bigquery-begin-transaction-semicolon",
        "duckdb-install",
        "duckdb-force-install",
        "duckdb-attach",
        "duckdb-detach",
        "duckdb-summarize",
    ],
)
def test_rejects_a_dialect_sql_statement_used_as_an_expression(expression: str, dialect: str, kind: str) -> None:
    """Dialect-specific statement classes are not field or metric expressions."""
    error = _VALIDATE.validate_sql_expression(expression, dialect, "ctx")

    assert error == f"[SQL] ctx: expected an expression, found a {kind} statement"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SELECT 1",
        "SELECT amount FROM orders",
        "(SELECT amount FROM orders)",
        "SUM(amount)",
        "amount",
        "commit",
        "begin",
        "rollback",
        "show",
        "comment",
        "fetch",
        "set",
        '"commit"',
        "comment IS NOT NULL",
        "show = 1",
        "comment = 'a'",
        "set * 2",
        "drop * 2",
        "fetch * 2",
        "grant IS NULL",
        "create IS NULL",
        "cache.x",
    ],
    ids=[
        "select-literal",
        "select-query",
        "scalar-subquery",
        "aggregate",
        "column",
        "column-commit",
        "column-begin",
        "column-rollback",
        "column-show",
        "column-comment",
        "column-fetch",
        "column-set",
        "quoted-commit",
        "comment-is-not-null",
        "show-eq",
        "comment-eq",
        "set-times",
        "drop-times",
        "fetch-times",
        "grant-is-null",
        "create-is-null",
        "cache-dot",
    ],
)
def test_still_accepts_queries_and_value_expressions(expression: str) -> None:
    """Top-level SELECT is out of this change; value expressions stay valid.

    Bare commit/begin/rollback/show/comment parse as statements in sqlglot;
    they are still legal column names. Expressions that start with those
    names wrap to a bare SELECT projection. Keyword columns whose wrap
    cannot parse (drop * 2) are retried with the first token quoted.
    """
    assert _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", ["attach", "detach", "attach IS NULL", "orders.attach"])
def test_a_column_named_after_a_duckdb_statement_is_still_an_expression(expression: str) -> None:
    # ATTACH and DETACH are statements under DUCKDB, but a column may carry
    # either name, alone or inside a larger expression.
    assert _VALIDATE.validate_sql_expression(expression, "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        ("begin > 0", "BIGQUERY"),
        ("desc.x", "BIGQUERY"),
        ("undrop * 2", "SNOWFLAKE"),
    ],
    ids=["begin-gt-bigquery", "desc-dot-bigquery", "undrop-times-snowflake"],
)
def test_accepts_keyword_column_expressions_in_dialect(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, dialect, "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    ["DROP TABLE", "DELETE FROM"],
    ids=["drop-missing-name", "delete-missing-name"],
)
def test_rejects_malformed_ddl_or_dml_used_as_an_expression(expression: str) -> None:
    """Incomplete DROP/DELETE still fail the wrap parse."""
    error = _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx")

    assert error is not None
    assert error.startswith("[SQL] ctx:")


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "DELETE FROM orders GROUP BY x",
        "DELETE FROM orders FOR UPDATE",
        "MERGE FROM orders",
        "DELETE FROM orders UNION SELECT 1",
        "TRUNCATE TABLE",
    ],
    ids=[
        "delete-group-by",
        "delete-for-update",
        "merge-from",
        "delete-union",
        "truncate-missing-name",
    ],
)
def test_rejects_a_statement_rescued_by_select_wrap(expression: str) -> None:
    """A wrap that parses is kept only as a bare one-projection SELECT."""
    error = _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx")

    assert error == "[SQL] ctx: expected an expression, found a statement"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validate_sql_rejects_a_delete_used_as_a_field_expression() -> None:
    expression = {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "DELETE FROM orders"}]}
    dataset = {
        **_ORDERS,
        "fields": [{"name": "evil", "expression": expression}],
    }

    assert _VALIDATE.validate_sql(_document([dataset], [])) == [
        "[SQL] Field 'orders.evil' in model 'm' (ANSI_SQL): expected an expression, found a DELETE statement"
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "amount",
        "amount;",
        "amount;;",
        "SUM(amount)",
        "a /* ; */ + b",
        "'a;b'",
        "CONCAT(a, ';', b)",
    ],
    ids=[
        "column",
        "trailing-semicolon",
        "repeated-trailing-semicolons",
        "aggregate",
        "in-comment",
        "in-literal",
        "in-argument",
    ],
)
def test_accepts_a_single_expression_containing_a_semicolon(expression: str) -> None:
    """A semicolon in a literal or comment does not make a statement list."""
    assert _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    ["", "   ", "\n", ";", ";;", "-- comment only", "/* comment only */"],
    ids=[
        "empty",
        "whitespace",
        "newline",
        "semicolon",
        "semicolons",
        "line-comment",
        "block-comment",
    ],
)
def test_rejects_an_expression_holding_no_statement(expression: str) -> None:
    """Nothing to validate is an error, not a pass through `SELECT {expr}`."""
    error = _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx")

    assert error == "[SQL] ctx: expression is empty"


def _relationship(to_columns: list[str], to: str = "customers") -> dict:
    return {
        "name": "orders_to_customers",
        "from": "orders",
        "to": to,
        "from_columns": ["customer_id"],
        "to_columns": to_columns,
    }


def test_warns_when_to_columns_does_not_cover_a_declared_key() -> None:
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["region"])]))

    assert errors == [
        "[Reference] Warning: Relationship 'orders_to_customers' in model 'm': "
        "to_columns ['region'] does not cover the primary key or a unique key of dataset 'customers'"
    ]


def test_accepts_to_columns_matching_the_primary_key() -> None:
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["id"])]))

    assert errors == []


def test_accepts_to_columns_matching_a_unique_key() -> None:
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["email"])]))

    assert errors == []


def test_accepts_to_columns_that_is_a_superset_of_a_key() -> None:
    # e.g. tenant-sharded joins carry extra columns on top of the key;
    # coverage still guarantees the many-to-one semantics.
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["tenant_id", "id"])]))

    assert errors == []


def test_accepts_composite_key_regardless_of_column_order() -> None:
    composite = {
        "name": "order_lines",
        "source": "db.s.order_lines",
        "primary_key": ["order_id", "line_number"],
        "fields": [_field("order_id"), _field("line_number")],
    }
    rel = _relationship(to_columns=["line_number", "order_id"], to="order_lines")

    assert validate_references(_document([_ORDERS, composite], [rel])) == []


def test_skips_datasets_that_declare_no_keys() -> None:
    no_keys = {
        "name": "raw_table",
        "source": "db.s.raw_table",
        "fields": [_field("anything")],
    }
    rel = _relationship(to_columns=["anything"], to="raw_table")

    assert validate_references(_document([_ORDERS, no_keys], [rel])) == []


def test_still_reports_unknown_datasets() -> None:
    errors = validate_references(_document([_ORDERS], [_relationship(to_columns=["id"], to="nope")]))

    assert errors == ["[Reference] Relationship 'orders_to_customers' in model 'm' references unknown dataset 'nope'"]


_PROFILES = {
    "name": "profiles",
    "source": "db.s.profiles",
    "primary_key": ["profile_id"],
    "unique_keys": [["customer_id"]],
    "fields": [_field("profile_id"), _field("customer_id"), _field("tier")],
}


def _customers_to_profiles(from_columns: list[str], to_columns: list[str], cardinality: object) -> dict:
    return {
        "name": "customers_to_profiles",
        "from": "customers",
        "to": "profiles",
        "from_columns": from_columns,
        "to_columns": to_columns,
        "cardinality": cardinality,
    }


@pytest.mark.parametrize(
    ("from_columns", "to_columns", "cardinality", "uncovered"),
    [
        (["id"], ["tier"], "OneToMany", []),
        (["region"], ["customer_id"], "OneToMany", [("from", ["region"], "customers")]),
        (["region"], ["customer_id"], "ManyToOne", []),
        (["id"], ["customer_id"], "OneToOne", []),
        (["region"], ["tier"], "OneToOne", [("from", ["region"], "customers"), ("to", ["tier"], "profiles")]),
    ],
    ids=["one-to-many", "one-to-many-uncovered", "many-to-one-ignores-from", "one-to-one", "one-to-one-uncovered"],
)
def test_key_coverage_checks_each_one_side(
    from_columns: list[str], to_columns: list[str], cardinality: str, uncovered: list
) -> None:
    rel = _customers_to_profiles(from_columns, to_columns, cardinality)

    errors = validate_references(_document([_CUSTOMERS, _PROFILES], [rel]))

    assert errors == [
        "[Reference] Warning: Relationship 'customers_to_profiles' in model 'm': "
        f"{side}_columns {columns} does not cover the primary key or a unique key of dataset '{dataset}'"
        for side, columns, dataset in uncovered
    ]


@pytest.mark.parametrize(
    "cardinality",
    ["ManyToMany", ["ManyToOne"], {"ManyToOne": None}],
    ids=["unknown-string", "list", "mapping"],
)
def test_unknown_cardinality_fails_the_schema_and_skips_key_coverage(core_schema: dict, cardinality: object) -> None:
    document = _document([_CUSTOMERS, _PROFILES], [_customers_to_profiles(["region"], ["tier"], cardinality)])

    schema_errors = _VALIDATE.validate_schema(document, core_schema)

    assert schema_errors and all("-> cardinality:" in error for error in schema_errors)
    assert validate_references(document) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_deeply_nested_sql_reports_a_diagnostic_instead_of_crashing() -> None:
    # Pathologically nested SQL exhausts sqlglot's recursion limit; the
    # validator must turn that into a diagnostic rather than propagating
    # RecursionError and aborting the run.
    expression = "(" * 5000 + "1" + ")" * 5000
    result = _VALIDATE.validate_sql_expression(expression, "ANSI_SQL", "ctx")

    assert result == "[SQL] ctx: expression is too deeply nested to parse"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("wrapped", [False, True])
def test_a_recursion_error_reads_the_same_raised_bare_or_as_a_parse_error(monkeypatch: pytest.MonkeyPatch, wrapped: bool) -> None:
    # Older sqlglot lets RecursionError escape the parser; newer sqlglot raises
    # a ParseError from it. Either way the validator reports one message.
    def parse_one(*args: object, **kwargs: object) -> object:
        if wrapped:
            raise _VALIDATE.ParseError("Maximum recursion depth exceeded while parsing") from RecursionError()
        raise RecursionError()

    monkeypatch.setattr(_VALIDATE.sqlglot, "parse_one", parse_one)

    result = _VALIDATE.validate_sql_expression("((1))", "ANSI_SQL", "ctx")

    assert result == "[SQL] ctx: expression is too deeply nested to parse"


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_non_string_expression_surfaces_instead_of_being_reported_valid() -> None:
    # Only RecursionError is caught, so a genuine bug -- a non-string expression
    # reaching the parser -- raises loudly rather than being masked as valid SQL
    # by the SELECT-wrapped retry.
    with pytest.raises(TypeError):
        _VALIDATE.validate_sql_expression(123, "ANSI_SQL", "ctx")


def test_tolerates_null_unique_keys() -> None:
    # `unique_keys:` present but empty parses to None; the check must not crash.
    dataset = {
        "name": "customers",
        "source": "db.s.customers",
        "primary_key": ["id"],
        "unique_keys": None,
        "fields": [_field("id")],
    }
    errors = validate_references(_document([_ORDERS, dataset], [_relationship(to_columns=["id"])]))

    assert errors == []


def test_skips_non_list_to_columns() -> None:
    # Schema validation reports the shape error; the semantic check must
    # neither crash nor emit a misleading character-set comparison.
    rel = _relationship(to_columns=["id"])
    rel["to_columns"] = "id"

    assert validate_references(_document([_ORDERS, _CUSTOMERS], [rel])) == []


def test_skips_malformed_flat_unique_keys() -> None:
    # unique_keys mistakenly written flat like primary_key: strings are not
    # keys, so with no well-formed key declared the check does not fire.
    dataset = {
        "name": "customers",
        "source": "db.s.customers",
        "unique_keys": ["email"],
        "fields": [_field("email")],
    }
    errors = validate_references(_document([_ORDERS, dataset], [_relationship(to_columns=["email"])]))

    assert errors == []


def test_rejects_from_columns_that_are_not_fields() -> None:
    rel = _relationship(to_columns=["id"])
    rel["from_columns"] = ["GHOST_COLUMN"]

    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [rel]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': from_columns "
        "references undeclared field 'GHOST_COLUMN'. from_columns must be field names "
        "of the from dataset 'orders'."
    ]


def test_rejects_to_columns_that_are_not_fields() -> None:
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["GHOST_TO"])]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': to_columns "
        "references undeclared field 'GHOST_TO'. to_columns must be field names "
        "of the to dataset 'customers'."
    ]


def test_rejects_multiple_undeclared_from_columns() -> None:
    rel = _relationship(to_columns=["id"])
    rel["from_columns"] = ["missing_a", "missing_b"]

    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [rel]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': from_columns "
        "references undeclared fields 'missing_a', 'missing_b'. from_columns must be "
        "field names of the from dataset 'orders'."
    ]


def test_accepts_relationship_columns_that_differ_only_in_case() -> None:
    rel = _relationship(to_columns=["ID"])
    rel["from_columns"] = ["Customer_ID"]

    assert validate_references(_document([_ORDERS, _CUSTOMERS], [rel])) == []


def test_rejects_primary_key_that_is_not_a_field() -> None:
    dataset = {
        "name": "customers",
        "source": "db.s.customers",
        "primary_key": ["GHOST_PK"],
        "fields": [_field("id")],
    }

    errors = validate_references(_document([dataset], []))

    assert errors == [
        "[Reference] Dataset 'customers' in model 'm': primary_key references "
        "undeclared field 'GHOST_PK'. primary_key must be field names of dataset "
        "'customers'."
    ]


def test_rejects_unique_keys_that_are_not_fields() -> None:
    dataset = {
        "name": "customers",
        "source": "db.s.customers",
        "unique_keys": [["GHOST_UK"]],
        "fields": [_field("id")],
    }

    errors = validate_references(_document([dataset], []))

    assert errors == [
        "[Reference] Dataset 'customers' in model 'm': unique_keys references "
        "undeclared field 'GHOST_UK'. unique_keys must be field names of dataset "
        "'customers'."
    ]


def test_rejects_empty_from_column_name() -> None:
    rel = _relationship(to_columns=["id"])
    rel["from_columns"] = [""]

    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [rel]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': from_columns "
        "references undeclared field ''. from_columns must be field names "
        "of the from dataset 'orders'."
    ]


def test_rejects_empty_to_column_name() -> None:
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=[""])]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': to_columns "
        "references undeclared field ''. to_columns must be field names "
        "of the to dataset 'customers'."
    ]


def test_rejects_empty_primary_key_name() -> None:
    dataset = {
        "name": "customers",
        "source": "db.s.customers",
        "primary_key": [""],
        "fields": [_field("id")],
    }

    errors = validate_references(_document([dataset], []))

    assert errors == [
        "[Reference] Dataset 'customers' in model 'm': primary_key references "
        "undeclared field ''. primary_key must be field names of dataset "
        "'customers'."
    ]


def test_rejects_empty_unique_key_name() -> None:
    dataset = {
        "name": "customers",
        "source": "db.s.customers",
        "unique_keys": [[""]],
        "fields": [_field("id")],
    }

    errors = validate_references(_document([dataset], []))

    assert errors == [
        "[Reference] Dataset 'customers' in model 'm': unique_keys references "
        "undeclared field ''. unique_keys must be field names of dataset "
        "'customers'."
    ]


def test_rejects_empty_name_mixed_with_a_declared_from_column() -> None:
    rel = _relationship(to_columns=["id"])
    rel["from_columns"] = ["customer_id", ""]

    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [rel]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': from_columns "
        "references undeclared field ''. from_columns must be field names "
        "of the from dataset 'orders'."
    ]


def test_rejects_empty_name_mixed_with_a_declared_to_column() -> None:
    errors = validate_references(_document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["id", ""])]))

    assert errors == [
        "[Reference] Relationship 'orders_to_customers' in model 'm': to_columns "
        "references undeclared field ''. to_columns must be field names "
        "of the to dataset 'customers'."
    ]


def test_ghost_from_columns_fails_document_validation(core_schema: dict) -> None:
    rel = _relationship(to_columns=["id"])
    rel["from_columns"] = ["GHOST_COLUMN"]

    errors = _VALIDATE.validate_document(_document([_ORDERS, _CUSTOMERS], [rel]), core_schema)

    ghost_errors = [error for error in errors if "GHOST_COLUMN" in error and "from_columns" in error]
    assert ghost_errors
    assert all(not isinstance(error, _VALIDATE.ValidationWarning) for error in ghost_errors)


@pytest.fixture
def run_validator(tmp_path, monkeypatch, capsys):
    def run(document, schema_path=None):
        model_path = tmp_path / "model.json"
        model_path.write_text(json.dumps(document))
        args = [str(_VALIDATE_PATH), str(model_path)]
        if schema_path is not None:
            args.extend(["--schema", str(schema_path)])
        monkeypatch.setattr(_VALIDATE.sys, "argv", args)
        with pytest.raises(SystemExit) as caught:
            _VALIDATE.main()
        return caught.value.code, capsys.readouterr().out

    return run


@pytest.mark.parametrize("version, expected_exit", [("0.3.0.dev0", 0), ("0.1.0", 1)])
def test_ontology_cli_validates_embedded_documents_offline(run_validator, offline, version, expected_exit):
    model = _document([_ORDERS], [])
    model["version"] = version
    document = {
        "version": "0.3.0.dev0",
        "name": "sales",
        "ai_context": {"instructions": "Use for sales analysis"},
        "concepts": [{"name": "Order", "type": "EntityType"}],
        "ontology_mappings": [{"semantic_model": model, "concept_mappings": []}],
    }

    exit_code, output = run_validator(document, Path(__file__).parents[2] / "ontology/ontology.json")

    assert exit_code == expected_exit
    if expected_exit == 0:
        assert "Validation PASSED" in output
    else:
        assert "ontology_mappings -> 0 -> semantic_model -> version" in output


def _ontology_with_embedded_model(model: dict) -> dict:
    return {
        "version": "0.3.0.dev0",
        "name": "sales",
        "ai_context": {"instructions": "Use for sales analysis"},
        "concepts": [{"name": "Order", "type": "EntityType"}],
        "ontology_mappings": [{"semantic_model": model, "concept_mappings": []}],
    }


def test_embedded_model_runs_core_checks(run_validator, offline) -> None:
    orders = {
        "name": "orders",
        "source": "sales.public.orders",
        "primary_key": ["not_a_field"],
        "fields": [{"name": "order_id", "expression": {"sql": "o_orderkey"}}],
    }
    model = _document([orders, {"name": "orders", "source": "sales.public.orders"}], [])
    model["metrics"] = [
        {"name": "dropped", "expression": {"sql": "DROP TABLE x"}},
        {"name": "missing", "expression": {"sql": "SUM(no_such_field)"}},
    ]

    exit_code, output = run_validator(
        _ontology_with_embedded_model(model),
        Path(__file__).parents[2] / "ontology/ontology.json",
    )

    assert exit_code == 1
    assert "ontology_mappings -> 0 -> semantic_model" in output
    assert "Duplicate dataset name 'orders'" in output
    assert "not_a_field" in output
    assert "DROP" in output
    assert "no_such_field" in output


def test_embedded_model_core_errors_name_their_mapping_index(run_validator, offline) -> None:
    document = _ontology_with_embedded_model(_document([_ORDERS], []))
    document["ontology_mappings"].append(
        {
            "semantic_model": _document([_ORDERS, _ORDERS], []),
            "concept_mappings": [],
        }
    )

    exit_code, output = run_validator(document, Path(__file__).parents[2] / "ontology/ontology.json")

    assert exit_code == 1
    assert "ontology_mappings -> 1 -> semantic_model" in output
    assert "Duplicate dataset name 'orders'" in output


def _ontology_with_embedded_mappings(*concept_mappings: list[dict]) -> dict:
    """Return an ontology whose Order is identified by nr, with one embedded mapping per list given."""
    nr = {"name": "nr", "roles": [{"concept": "Integer"}], "verbalizes": ["{Order} has {Integer}"]}
    document = _ontology_with_embedded_model(_document([_ORDERS], []))
    document["concepts"] = [{"name": "Order", "type": "EntityType", "identify_by": ["nr"], "relationships": [nr]}]
    document["ontology_mappings"] = [
        {"semantic_model": _document([_ORDERS], []), "concept_mappings": mappings} for mappings in concept_mappings
    ]
    return document


def _order_by(*expressions: str) -> dict:
    """Return a concept mapping of Order with one object mapping per nr expression."""
    return {
        "concept": "Order",
        "object_mappings": [{"referent_mappings": [{"relationship": "nr", "expression": e}]} for e in expressions],
    }


def test_embedded_concept_mappings_get_the_mapping_cross_checks() -> None:
    mappings = [
        {"concept": "Ghost", "object_mappings": [{"expression": "orders.customer_id"}]},
        _order_by("orders.customer_id", "orders.no_such_field", "   ", ")) AND AND (("),
        {
            "concept": "Order",
            "object_mappings": [{"referent_mappings": [{"relationship": "ghost", "expression": "orders.product_id"}]}],
        },
    ]

    findings = validate_ontology(_ontology_with_embedded_mappings(mappings))

    order = "ontology_mappings -> 0 -> concept_mappings -> 1 -> object_mappings -> {} -> referent_mappings -> 0"
    assert findings == [
        "[Reference] ontology_mappings -> 0 -> concept_mappings -> 0: concept 'Ghost' is not declared in the ontology",
        f"[Reference] {order.format(1)}: expression names 'orders.no_such_field' "
        f"but dataset 'orders' declares no field 'no_such_field'",
        f"[Reference] {order.format(2)}: expression is empty",
        f"[Reference] Warning: {order.format(3)}: expression does not parse as a SQL expression, "
        f"so the fields it names are not checked",
        "[Reference] ontology_mappings -> 0 -> concept_mappings -> 2 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "relationship 'ghost' is not declared on concept 'Order' or a concept it extends",
    ]
    assert isinstance(findings[3], _VALIDATE.ValidationWarning)


def test_embedded_concept_mapping_findings_name_their_mapping_index() -> None:
    document = _ontology_with_embedded_mappings([_order_by("orders.customer_id")], [_order_by("orders.no_such_field")])

    assert validate_ontology(document) == [
        "[Reference] ontology_mappings -> 1 -> concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "expression names 'orders.no_such_field' but dataset 'orders' declares no field 'no_such_field'"
    ]


def test_embedded_concept_mappings_reject_referent_mappings_on_unambiguous_value_types() -> None:
    document = _ontology_with_embedded_mappings(
        [
            {
                "concept": "String",
                "object_mappings": [{"referent_mappings": [{"relationship": "nr", "expression": "orders.customer_id"}]}],
            },
            _order_by("orders.customer_id"),
        ]
    )
    document["concepts"].append(_value_type("Order", extends=["String"]))

    assert validate_ontology(document) == [
        "[Unique] Duplicate concept 'Order' in ontology 'sales'",
        "[Reference] ontology_mappings -> 0 -> concept_mappings -> 0 -> object_mappings -> 0: "
        "value type 'String' cannot be mapped with referent_mappings",
    ]


def test_embedded_concept_mappings_check_fields_against_their_own_model() -> None:
    document = _ontology_with_embedded_mappings([_order_by("orders.customer_id")], [_order_by("orders.customer_id")])
    # The second model's orders has no customer_id, though the first one's does.
    document["ontology_mappings"][1]["semantic_model"]["datasets"][0]["fields"] = [_field("product_id")]

    assert validate_ontology(document) == [
        "[Reference] ontology_mappings -> 1 -> concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "expression names 'orders.customer_id' but dataset 'orders' declares no field 'customer_id'"
    ]


def test_embedded_concept_mappings_without_sqlglot_warn_once(monkeypatch) -> None:
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", False)
    document = _ontology_with_embedded_mappings([_order_by("orders.no_such_field")], [_order_by("   ")])

    findings = validate_ontology(document)

    # Only an empty expression is still found; the fields are not checked, and that is said once.
    missing = (
        "[Reference] Warning: sqlglot is not installed, so the fields the mapping "
        "expressions name are not checked. Install with: pip install sqlglot"
    )
    assert findings.count(missing) == 1
    assert [f for f in findings if not isinstance(f, _VALIDATE.ValidationWarning)] == [
        "[Reference] ontology_mappings -> 1 -> concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "expression is empty"
    ]


def test_ontology_cli_fails_an_embedded_mapping_that_names_a_missing_field(run_validator, offline) -> None:
    flights = yaml.safe_load((Path(__file__).parents[2] / "examples/flights.yaml").read_text())
    flights["ontology_mappings"][0]["concept_mappings"][0]["object_mappings"][0]["referent_mappings"][0]["expression"] = (
        "RUNWAY.no_such_field"
    )

    exit_code, output = run_validator(flights, _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert (
        "[Reference] ontology_mappings -> 0 -> concept_mappings -> 0 -> object_mappings -> 0 -> referent_mappings -> 0: "
        "expression names 'RUNWAY.no_such_field' but dataset 'RUNWAY' declares no field 'no_such_field'"
    ) in output


@pytest.mark.parametrize(
    "target",
    [
        "missing_customers",
        "Warning: missing_customers",
        "[SQL] Warning: missing_customers",
        "[Reference] Warning: missing_customers",
    ],
)
def test_unknown_dataset_is_an_error_regardless_of_its_name(run_validator, target):
    document = _document([_ORDERS], [_relationship(to_columns=["id"], to=target)])

    exit_code, output = run_validator(document)

    assert exit_code == 1
    assert "Validation FAILED with 1 error(s)" in output
    assert f"references unknown dataset '{target}'" in output
    assert "Validation PASSED" not in output


def test_duplicate_dataset_with_warning_in_name_is_an_error(run_validator):
    dataset = {"name": "Warning: orders", "source": "db.s.orders"}

    exit_code, output = run_validator(_document([dataset, dataset], []))

    assert exit_code == 1
    assert "Validation FAILED with 1 error(s)" in output
    assert "Duplicate dataset name 'Warning: orders'" in output


def test_schema_error_containing_warning_text_is_an_error(run_validator):
    document = _document([_ORDERS], [])
    document["Warning: unexpected"] = True

    exit_code, output = run_validator(document)

    assert exit_code == 1
    assert "Validation FAILED with 1 error(s)" in output
    assert "[Schema]" in output
    assert "Warning: unexpected" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_sql_error_in_metric_with_warning_in_name_is_an_error(run_validator):
    document = _document([_ORDERS], [])
    document["metrics"] = [
        {
            "name": "Warning: broken_metric",
            "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM("}]},
        }
    ]

    exit_code, output = run_validator(document)

    assert exit_code == 1
    assert "Validation FAILED with 1 error(s)" in output
    assert "[SQL] Metric 'Warning: broken_metric'" in output


def test_empty_field_expression_fails_validation(run_validator):
    # An empty per-dialect expression now fails the schema (minLength 1), before
    # the SQL check runs.
    dataset = {
        **_ORDERS,
        "fields": [
            {
                "name": "blank",
                "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": ""}]},
            }
        ],
    }
    document = _document([dataset], [])

    exit_code, output = run_validator(document)

    assert exit_code == 1
    assert (
        "[Schema] datasets -> 0 -> fields -> 0 -> expression -> nonportable_dialects -> 0 -> expression: '' should be non-empty"
        in output
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_comment_only_metric_expression_fails_validation(run_validator):
    document = _document([_ORDERS], [])
    document["metrics"] = [
        {
            "name": "blank_total",
            "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "-- TODO"}]},
        }
    ]

    exit_code, output = run_validator(document)

    assert exit_code == 1
    assert "[SQL] Metric 'blank_total' in model 'm' (ANSI_SQL): expression is empty" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_field_expressed_only_in_ossie_sql_2026_validates(run_validator):
    dataset = {
        **_ORDERS,
        "fields": [
            {
                "name": "half_amount",
                "expression": {"nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "amount * 0.5"}]},
            }
        ],
    }
    document = _document([dataset], [])

    exit_code, output = run_validator(document)

    assert exit_code == 0
    assert "Validation PASSED" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_metric_expressed_only_in_ossie_sql_2026_validates(run_validator):
    document = _document([_ORDERS], [])
    document["metrics"] = [
        {
            "name": "total_amount",
            "expression": {"nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(amount)"}]},
        }
    ]

    exit_code, output = run_validator(document)

    assert exit_code == 0
    assert "Validation PASSED" in output


def test_key_coverage_warning_remains_nonfatal(run_validator):
    document = _document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["region"])])

    exit_code, output = run_validator(document)

    assert exit_code == 0
    assert "[Reference] Warning:" in output
    assert "Validation PASSED" in output


def test_missing_sqlglot_warning_remains_nonfatal(run_validator, monkeypatch):
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", False)

    exit_code, output = run_validator(_document([_ORDERS], []))

    assert exit_code == 0
    assert "[SQL] Warning: sqlglot not installed" in output
    assert "Validation PASSED" in output


def test_genuine_warning_does_not_hide_reference_error(run_validator):
    document = _document(
        [_ORDERS, _CUSTOMERS],
        [
            _relationship(to_columns=["region"]),
            {**_relationship(to_columns=["id"], to="Warning: missing"), "name": "broken"},
        ],
    )

    exit_code, output = run_validator(document)

    assert exit_code == 1
    assert "[Reference] Warning:" in output
    assert "references unknown dataset 'Warning: missing'" in output
    assert "Validation FAILED with 1 error(s)" in output


def _arity_relationship(from_columns: list[str], to_columns: list[str]) -> dict:
    return {
        "name": "orders_to_customers",
        "from": "orders",
        "to": "customers",
        "from_columns": from_columns,
        "to_columns": to_columns,
    }


@pytest.mark.parametrize(
    ("from_columns", "to_columns"),
    [
        (["customer_id"], ["id"]),
        (["product_id", "variant_id"], ["id", "variant_id"]),
    ],
)
def test_arity_accepts_equal_length_columns(from_columns: list[str], to_columns: list[str]) -> None:
    rel = _arity_relationship(from_columns, to_columns)

    assert validate_relationship_column_arity(_document([_ORDERS, _CUSTOMERS], [rel])) == []


@pytest.mark.parametrize(
    ("from_columns", "to_columns"),
    [
        (["product_id", "variant_id"], ["id"]),
        (["customer_id"], ["id", "variant_id"]),
    ],
)
def test_arity_rejects_mismatched_length_columns(from_columns: list[str], to_columns: list[str]) -> None:
    rel = _arity_relationship(from_columns, to_columns)

    errors = validate_relationship_column_arity(_document([_ORDERS, _CUSTOMERS], [rel]))

    assert errors == [
        f"[Arity] Relationship 'orders_to_customers' in model 'm': "
        f"from_columns ({len(from_columns)}) and to_columns ({len(to_columns)}) "
        f"must have the same number of columns"
    ]


def test_arity_skips_non_list_columns() -> None:
    # Schema validation reports the shape error; the arity check must not crash.
    rel = _arity_relationship(["customer_id"], ["id"])
    rel["to_columns"] = "id"

    assert validate_relationship_column_arity(_document([_ORDERS, _CUSTOMERS], [rel])) == []


def test_a_multi_statement_expression_fails_validation(run_validator):
    dataset = {
        **_ORDERS,
        "fields": [
            {
                "name": "amount",
                "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "amount; DROP TABLE customers"}]},
            }
        ],
    }

    exit_code, output = run_validator(_document([dataset], []))

    assert exit_code == 1
    assert "expected a single expression but found 2 statements" in output


validate_ontology = _VALIDATE.validate_ontology

_ONTOLOGY_SCHEMA = Path(__file__).parents[2] / "ontology/ontology.json"


def _ontology(components: list[dict], **extra) -> dict:
    return {"version": "0.3.0.dev0", "name": "o", "concepts": components, **extra}


def _concept(name: str, **fields) -> dict:
    return {"name": name, "type": "EntityType", **fields}


def _ontology_relationship(name: str, role: str, **fields) -> dict:
    return {
        "name": name,
        "roles": [{"concept": role}],
        "verbalizes": [f"{{x}} {name} {{{role}}}"],
        **fields,
    }


_UNPARSED = "[Reference] Warning: this validator has no parser for derived_by and requires; {} not syntax-checked"


def test_ontology_checks_accept_the_flights_example() -> None:
    flights = yaml.safe_load((Path(__file__).parents[2] / "examples/flights.yaml").read_text())

    # The first finding counts the example's derived_by and requires expressions.
    # The embedded mapping gets the two warnings examples/flights.mapping.yaml
    # gets for the same expressions, which are not SQL.
    unparsed = "expression does not parse as a SQL expression, so the fields it names are not checked"
    referent = (
        "ontology_mappings -> 0 -> concept_mappings -> 8 -> link_mappings -> {} -> object_mapping -> referent_mappings -> 0"
    )
    assert validate_ontology(flights) == [
        _UNPARSED.format("20 expressions"),
        f"[Reference] Warning: {referent.format(0)}: {unparsed}",
        f"[Reference] Warning: {referent.format(1)}: {unparsed}",
    ]
    assert all(isinstance(finding, _VALIDATE.ValidationWarning) for finding in validate_ontology(flights))


def test_derived_by_and_requires_expressions_are_counted_in_one_warning() -> None:
    net = _ontology_relationship("net", "Integer", requires=["Integer >= 0"])
    total = _ontology_relationship(
        "total", "Integer", derived_by=["Order.net + Order.tax", "Order.gross"], requires=["Integer >= 0"]
    )
    order = _concept("Order", derived_by=["EXISTS ( Order.total )"], requires=["Order.total > 0"], relationships=[net, total])
    price = _ontology_relationship("price", "Integer", requires=["Integer >= 0"])
    item = _concept(
        "Item",
        derived_by=["EXISTS ( Order.total )"],
        requires=["Item.price > 0", "Item.quantity > 0"],
        relationships=[price],
    )
    document = _ontology([order, item], requires=["COUNT[Order] > 0", "COUNT[Item] > 0"])

    findings = validate_ontology(document)

    # 2 on the ontology, 2 on Order, 1 on Order.net, 3 on Order.total, 3 on Item, 1 on Item.price
    assert findings == [_UNPARSED.format("12 expressions")]
    assert isinstance(findings[0], _VALIDATE.ValidationWarning)


@pytest.mark.parametrize(
    ("requires", "counted"),
    [(["Order.total > 0"], "1 expression"), (["Order.total > 0", "Order.total < 100"], "2 expressions")],
)
def test_the_unparsed_warning_agrees_in_number(requires: list[str], counted: str) -> None:
    assert validate_ontology(_ontology([_concept("Order", requires=requires)])) == [_UNPARSED.format(counted)]


def test_an_ontology_with_no_derived_by_or_requires_expression_gets_no_warning() -> None:
    order = _concept("Order", derived_by=[], relationships=[_ontology_relationship("nr", "Integer")])

    assert validate_ontology(_ontology([order], requires=[])) == []


def test_shapes_that_are_not_lists_or_mappings_are_not_counted() -> None:
    order = _concept("Order", derived_by="EXISTS ( Order.nr )", relationships=["nr", {"name": "total", "requires": 3}])
    item = _concept("Item", requires=None, relationships=3)

    assert validate_ontology(_ontology([order, item, "Customer"], requires={"all": "Order.nr > 0"})) == []


def test_an_ontology_with_errors_still_gets_the_unparsed_warning() -> None:
    order = _concept("Order", extends=["Ghost"], requires=["Order.total > 0"])

    assert validate_ontology(_ontology([order])) == [
        "[Reference] Concept 'Order' extends unknown concept 'Ghost'",
        _UNPARSED.format("1 expression"),
    ]


@pytest.mark.parametrize("blank", ["   ", "-- todo", ";", "/* later */"], ids=["whitespace", "comment", "semicolon", "block"])
def test_a_derived_by_or_requires_expression_that_holds_nothing_is_an_error(blank: str) -> None:
    total = _ontology_relationship("total", "Integer", derived_by=["Order.net", blank])
    order = _concept("Order", requires=[blank, "Order.total > 0"], relationships=[total])
    item = _concept("Item", derived_by=[blank])

    findings = validate_ontology(_ontology([order, item], requires=["COUNT[Order] > 0", blank]))

    # Only the three that hold something are counted.
    assert findings == [
        "[Reference] Ontology 'o' requires -> 1: expression is empty",
        "[Reference] Concept 'Order' requires -> 0: expression is empty",
        "[Reference] Relationship 'Order.total' derived_by -> 1: expression is empty",
        "[Reference] Concept 'Item' derived_by -> 0: expression is empty",
        _UNPARSED.format("3 expressions"),
    ]
    assert [type(f) for f in findings] == [str] * 4 + [_VALIDATE.ValidationWarning]


def test_an_ontology_whose_only_expression_is_blank_gets_no_warning() -> None:
    assert validate_ontology(_ontology([_concept("Order", requires=["  "])])) == [
        "[Reference] Concept 'Order' requires -> 0: expression is empty"
    ]


def test_entries_that_are_not_strings_are_not_counted() -> None:
    total = _ontology_relationship("total", "Integer", derived_by=[None, "Order.net"])
    order = _concept("Order", requires=[3, "Order.total > 0", {"sql": "x"}], relationships=[total])

    assert validate_ontology(_ontology([order], requires=[["COUNT[Order] > 0"]])) == [_UNPARSED.format("2 expressions")]


def test_ontology_cli_fails_a_blank_requires_expression(run_validator, offline) -> None:
    document = _ontology([_concept("Order", requires=["-- todo", "Order.nr > 0"])])

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert f"  {_UNPARSED.format('1 expression')}\n" in output
    assert "  [Reference] Concept 'Order' requires -> 0: expression is empty\n" in output


def test_ontology_cli_passes_an_expression_it_cannot_read_with_the_warning(run_validator, offline) -> None:
    document = _ontology([_concept("Order", derived_by=[")) AND AND (( ."])])

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 0
    assert output == f"  {_UNPARSED.format('1 expression')}\nValidation PASSED: model.json\n"


@pytest.mark.parametrize("data", [None, [], {}, {"datasets": []}, {"concepts": {"name": "A"}}])
def test_ontology_checks_skip_non_ontology_payloads(data: object) -> None:
    assert validate_ontology(data) == []


def test_duplicate_concepts_are_reported_once_per_repeat() -> None:
    errors = validate_ontology(_ontology([_concept("Order"), _concept("Order"), _concept("Item")]))

    assert errors == ["[Unique] Duplicate concept 'Order' in ontology 'o'"]


def test_a_duplicate_concept_does_not_repeat_its_reference_errors() -> None:
    first = _concept("Order", extends=["Ghost"], relationships=[_ontology_relationship("nr", "Integer")])
    second = _concept("Order", identify_by=["nr"])

    errors = validate_ontology(_ontology([first, second]))

    assert errors == [
        "[Unique] Duplicate concept 'Order' in ontology 'o'",
        "[Reference] Concept 'Order' extends unknown concept 'Ghost'",
    ]


def test_duplicate_relationship_names_are_scoped_to_their_concept() -> None:
    order = _concept("Order", relationships=[_ontology_relationship("nr", "Integer"), _ontology_relationship("nr", "String")])
    item = _concept("Item", relationships=[_ontology_relationship("nr", "Integer")])

    errors = validate_ontology(_ontology([order, item]))

    assert errors == ["[Unique] Duplicate relationship 'nr' in concept 'Order'"]


@pytest.mark.parametrize(
    ("roles", "duplicate"),
    [
        ([{"concept": "Employee"}], "Employee"),
        ([{"concept": "Employee", "name": "Employee"}], "Employee"),
        ([{"concept": "Date"}, {"concept": "Date"}], "Date"),
        ([{"concept": "Date", "name": "start"}, {"concept": "Date", "name": "start"}], "start"),
        ([{"concept": "String", "name": "Date"}, {"concept": "Date"}], "Date"),
    ],
)
def test_relationship_roles_need_distinct_names(roles: list[dict], duplicate: str) -> None:
    relationship = {"name": "assignment", "roles": roles, "verbalizes": ["{Employee} has an assignment"]}
    employee = _concept("Employee", relationships=[relationship])

    assert validate_ontology(_ontology([employee])) == [
        f"[Unique] Duplicate role name '{duplicate}' in relationship 'Employee.assignment'"
    ]


def test_role_names_are_local_to_each_relationship() -> None:
    relationships = [
        {
            "name": name,
            "roles": [{"concept": "Employee", "name": "manager"}],
            "verbalizes": ["{Employee} reports to {Employee:manager}"],
        }
        for name in ("reports_to", "reports_up_to")
    ]
    assert validate_ontology(_ontology([_concept("Employee", relationships=relationships)])) == []


@pytest.mark.parametrize(
    ("component", "expected"),
    [
        (
            _concept("Order", extends=["Ghost"]),
            "[Reference] Concept 'Order' extends unknown concept 'Ghost'",
        ),
        (
            _concept("Order", identify_by=["nr"]),
            "[Reference] Concept 'Order' identify_by references unknown relationship 'nr'",
        ),
        (
            _concept("Order", relationships=[_ontology_relationship("placed_by", "Nobody")]),
            "[Reference] Relationship 'Order.placed_by' has a role played by unknown concept 'Nobody'",
        ),
        (
            _concept("Order", iri="ex:Order"),
            "[Reference] Concept 'Order' iri uses undeclared prefix 'ex'",
        ),
        (
            _concept("Order", relationships=[_ontology_relationship("nr", "Integer", iri="ex:nr")]),
            "[Reference] Relationship 'Order.nr' iri uses undeclared prefix 'ex'",
        ),
    ],
)
def test_dangling_ontology_references_are_reported(component: dict, expected: str) -> None:
    assert validate_ontology(_ontology([component])) == [expected]


def test_built_in_concepts_resolve_without_being_declared() -> None:
    amount = {"name": "Amount", "type": "ValueType", "extends": ["Decimal"]}
    order = _concept(
        "Order",
        extends=["Any"],
        relationships=[_ontology_relationship("total", "Amount"), _ontology_relationship("placed_on", "DateTime")],
    )

    assert validate_ontology(_ontology([amount, order])) == []


def test_entity_type_cannot_extend_a_value_type() -> None:
    errors = validate_ontology(_ontology([_concept("Bad", extends=["String"])]))

    assert errors == ["[Reference] Entity type 'Bad' cannot extend value type 'String'"]


def test_value_type_without_extends_is_reported() -> None:
    floating = {"name": "Floating", "type": "ValueType"}

    errors = validate_ontology(_ontology([floating]))

    assert errors == ["[Reference] Value type 'Floating' does not extend a built-in value type"]


def test_value_type_cannot_extend_an_entity_type() -> None:
    person = _concept("Person")
    bad = {"name": "BadVT", "type": "ValueType", "extends": ["Person"]}

    errors = validate_ontology(_ontology([person, bad]))

    assert errors == [
        "[Reference] Value type 'BadVT' cannot extend entity type 'Person'",
        "[Reference] Value type 'BadVT' does not extend a built-in value type",
    ]


def test_value_type_may_extend_another_value_type_that_reaches_a_builtin() -> None:
    money = {"name": "Money", "type": "ValueType", "extends": ["Decimal"]}
    salary = {"name": "Salary", "type": "ValueType", "extends": ["Money"]}

    assert validate_ontology(_ontology([money, salary])) == []


def test_entity_type_without_extends_is_accepted() -> None:
    assert validate_ontology(_ontology([_concept("Person")])) == []


def test_entity_type_cannot_extend_a_declared_value_type() -> None:
    amount = {"name": "Amount", "type": "ValueType", "extends": ["Decimal"]}
    order = _concept("Order", extends=["Amount"])

    errors = validate_ontology(_ontology([amount, order]))

    assert errors == ["[Reference] Entity type 'Order' cannot extend value type 'Amount'"]


def test_value_type_cycle_without_built_in_root_terminates() -> None:
    a = {"name": "A", "type": "ValueType", "extends": ["B"]}
    b = {"name": "B", "type": "ValueType", "extends": ["A"]}

    errors = validate_ontology(_ontology([a, b]))

    assert errors == [
        "[Reference] Value type 'A' does not extend a built-in value type",
        "[Reference] Value type 'B' does not extend a built-in value type",
        "[Reference] Concept 'A' extends itself: A -> B -> A",
    ]


def test_value_type_cannot_extend_any() -> None:
    bad = {"name": "BadVT", "type": "ValueType", "extends": ["Any"]}

    errors = validate_ontology(_ontology([bad]))

    assert errors == [
        "[Reference] Value type 'BadVT' cannot extend entity type 'Any'",
        "[Reference] Value type 'BadVT' does not extend a built-in value type",
    ]


def test_value_type_with_empty_extends_is_reported() -> None:
    floating = {"name": "Floating", "type": "ValueType", "extends": []}

    errors = validate_ontology(_ontology([floating]))

    assert errors == ["[Reference] Value type 'Floating' does not extend a built-in value type"]


def test_long_value_type_chain_reaches_built_in() -> None:
    components = [{"name": f"VT{i}", "type": "ValueType", "extends": [f"VT{i + 1}"]} for i in range(_LONG_CHAIN)]
    components.append({"name": f"VT{_LONG_CHAIN}", "type": "ValueType", "extends": ["Decimal"]})

    assert validate_ontology(_ontology(components)) == []


def _value_type(name: str, **fields) -> dict:
    return {"name": name, "type": "ValueType", **fields}


def test_unknown_supertype_is_not_also_reported_as_a_missing_built_in() -> None:
    components = [
        _value_type("Money", extends=["Decmal"]),
        _value_type("Salary", extends=["Money"]),
        _value_type("Bonus", extends=["Money"]),
    ]

    errors = validate_ontology(_ontology(components))

    assert errors == ["[Reference] Concept 'Money' extends unknown concept 'Decmal'"]


@pytest.mark.parametrize("top_fields", [{}, {"extends": ["Any"]}])
def test_missing_built_in_is_reported_once_at_the_top_of_a_value_type_hierarchy(top_fields: dict) -> None:
    components = [
        _value_type("Salary", extends=["Money"]),
        _value_type("Bonus", extends=["Salary"]),
        _value_type("Money", **top_fields),
    ]

    errors = validate_ontology(_ontology(components))

    assert [e for e in errors if "built-in value type" in e] == [
        "[Reference] Value type 'Money' does not extend a built-in value type"
    ]


def test_value_types_below_a_rootless_cycle_are_not_reported() -> None:
    components = [
        _value_type("A", extends=["B"]),
        _value_type("B", extends=["A"]),
        _value_type("C", extends=["A"]),
        _value_type("D", extends=["C"]),
    ]

    errors = validate_ontology(_ontology(components))

    assert errors == [
        "[Reference] Value type 'A' does not extend a built-in value type",
        "[Reference] Value type 'B' does not extend a built-in value type",
        "[Reference] Concept 'A' extends itself: A -> B -> A",
    ]


def test_value_type_cycle_that_reaches_a_built_in_is_only_a_cycle() -> None:
    components = [_value_type("A", extends=["B", "Decimal"]), _value_type("B", extends=["A"])]

    errors = validate_ontology(_ontology(components))

    assert errors == ["[Reference] Concept 'A' extends itself: A -> B -> A"]


def test_duplicate_value_type_reports_a_missing_built_in_once() -> None:
    errors = validate_ontology(_ontology([_value_type("Floating"), _value_type("Floating")]))

    assert errors == [
        "[Unique] Duplicate concept 'Floating' in ontology 'o'",
        "[Reference] Value type 'Floating' does not extend a built-in value type",
    ]


def test_value_type_does_not_reach_a_built_in_through_an_entity_type() -> None:
    errors = validate_ontology(_ontology([_concept("E", extends=["String"]), _value_type("V", extends=["E"])]))

    assert errors == [
        "[Reference] Entity type 'E' cannot extend value type 'String'",
        "[Reference] Value type 'V' cannot extend entity type 'E'",
        "[Reference] Value type 'V' does not extend a built-in value type",
    ]


@pytest.mark.parametrize("swap", [False, True])
def test_concept_declared_with_two_types_is_only_a_duplicate(swap: bool) -> None:
    parties = [_value_type("Party"), _concept("Party")]
    if swap:
        parties.reverse()
    subtypes = [_concept("Person", extends=["Party"]), _value_type("Code", extends=["Party"])]

    assert validate_ontology(_ontology(parties + subtypes)) == ["[Unique] Duplicate concept 'Party' in ontology 'o'"]


@pytest.mark.parametrize(
    ("component", "error"),
    [
        (_concept("String"), "[Reference] Built-in concept 'String' is ValueType, not EntityType"),
        (_value_type("Any"), "[Reference] Built-in concept 'Any' is EntityType, not ValueType"),
    ],
)
def test_built_in_concept_cannot_be_declared_with_another_type(component: dict, error: str) -> None:
    assert validate_ontology(_ontology([component])) == [error]


@pytest.mark.parametrize("component", [_concept("Any"), _value_type("String")])
def test_built_in_concept_may_be_declared_with_its_own_type(component: dict) -> None:
    assert validate_ontology(_ontology([component])) == []


def test_long_value_type_chain_without_a_built_in_is_reported_once() -> None:
    components = [_value_type(f"VT{i}", extends=[f"VT{i + 1}"]) for i in range(_LONG_CHAIN)]
    components.append(_value_type(f"VT{_LONG_CHAIN}"))

    assert validate_ontology(_ontology(components)) == [
        f"[Reference] Value type 'VT{_LONG_CHAIN}' does not extend a built-in value type"
    ]


@pytest.mark.parametrize(
    ("component", "expected"),
    [
        (
            _value_type(
                "Code",
                extends=["String"],
                identify_by=["length"],
                relationships=[_ontology_relationship("length", "Integer")],
            ),
            "[Reference] Value type 'Code' cannot declare identify_by",
        ),
        (
            _value_type("Code", extends=["String"], identify_by=["missing", "also_missing"]),
            "[Reference] Value type 'Code' cannot declare identify_by",
        ),
        (
            _value_type("Code", extends=["String"], identify_by=[]),
            "[Reference] Value type 'Code' cannot declare identify_by",
        ),
        (
            _value_type("Code", extends=["String"], identify_by="nr"),
            "[Reference] Value type 'Code' cannot declare identify_by",
        ),
        (
            _value_type("String", identify_by=["length"], relationships=[_ontology_relationship("length", "Integer")]),
            "[Reference] Value type 'String' cannot declare identify_by",
        ),
    ],
    ids=["binary-relationship", "unknown-relationships", "empty-list", "non-list", "redeclared-builtin"],
)
def test_value_type_cannot_declare_identify_by(component: dict, expected: str) -> None:
    assert validate_ontology(_ontology([component])) == [expected]


def test_value_type_identify_by_is_not_reported_when_concept_type_is_ambiguous_or_builtin_entity() -> None:
    ambiguous = [_value_type("Party", identify_by=["nr"]), _concept("Party")]
    assert validate_ontology(_ontology(ambiguous)) == ["[Unique] Duplicate concept 'Party' in ontology 'o'"]

    misdeclared_any = _value_type("Any", identify_by=["nr"], relationships=[_ontology_relationship("nr", "Integer")])
    assert validate_ontology(_ontology([misdeclared_any])) == ["[Reference] Built-in concept 'Any' is EntityType, not ValueType"]


def test_ontology_cli_rejects_value_type_with_identify_by(run_validator, offline) -> None:
    code = _value_type(
        "Code",
        extends=["String"],
        identify_by=["length"],
        relationships=[_ontology_relationship("length", "Integer")],
    )

    exit_code, output = run_validator(_ontology([code]), _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert "[Reference] Value type 'Code' cannot declare identify_by" in output


@pytest.mark.parametrize("roles", [None, [], [{"concept": "String"}, {"concept": "Date"}]])
def test_identifying_relationships_must_be_binary(roles: list[dict] | None) -> None:
    relationship = {"name": "code", "verbalizes": ["{Order} has a code"]}
    if roles is not None:
        relationship["roles"] = roles
    order = _concept("Order", identify_by=["nr", "code"], relationships=[_ontology_relationship("nr", "Integer"), relationship])

    assert validate_ontology(_ontology([order])) == [
        f"[Arity] Concept 'Order' identify_by references relationship 'code' with arity {1 + len(roles or [])}; "
        "identifying relationships must be binary"
    ]


def test_identifying_relationship_uses_the_first_declaration_in_extends_order() -> None:
    party = _concept("Party", relationships=[{"name": "nr", "verbalizes": ["{Party} is numbered"]}])
    account = _concept("Account", relationships=[_ontology_relationship("nr", "Integer")])
    customer = _concept("Customer", extends=["Party", "Account"], identify_by=["nr"])

    assert validate_ontology(_ontology([customer, account, party])) == [
        "[Arity] Concept 'Customer' identify_by references relationship 'nr' with arity 1; "
        "identifying relationships must be binary"
    ]
    customer["extends"].reverse()
    assert validate_ontology(_ontology([customer, account, party])) == []


def test_identify_by_resolves_relationships_declared_on_a_supertype() -> None:
    party = _concept("Party", relationships=[_ontology_relationship("nr", "Integer")])
    person = _concept("Person", extends=["Party"], identify_by=["nr"])

    assert validate_ontology(_ontology([party, person])) == []


@pytest.mark.parametrize(
    ("components", "expected"),
    [
        (
            [_concept("A", extends=["B"]), _concept("B", extends=["A"])],
            ["[Reference] Concept 'A' extends itself: A -> B -> A"],
        ),
        (
            [_concept("A", extends=["A"])],
            ["[Reference] Concept 'A' extends itself: A -> A"],
        ),
        (
            [_concept("A", extends=["B"]), _concept("B", extends=["C"]), _concept("C", extends=["Any"])],
            [],
        ),
        (
            # A supertype reached through two branches is not a cycle.
            [
                _concept("A", extends=["B", "C"]),
                _concept("B", extends=["D"]),
                _concept("C", extends=["D"]),
                _concept("D"),
            ],
            [],
        ),
        (
            # After B, the walk resumes A's supertypes with B off the path.
            [_concept("A", extends=["B", "C"]), _concept("B", extends=["A"]), _concept("C", extends=["A"])],
            [
                "[Reference] Concept 'A' extends itself: A -> B -> A",
                "[Reference] Concept 'A' extends itself: A -> C -> A",
            ],
        ),
    ],
)
def test_extends_cycles_are_reported_once(components: list[dict], expected: list[str]) -> None:
    assert validate_ontology(_ontology(components)) == expected


# Five times the default recursion limit, so a recursive walk of the extends
# graph still fails here if the limit is raised.
_LONG_CHAIN = 5000


def _long_ontology_chain(size: int) -> dict:
    components = [_concept(f"Concept{i}", extends=[f"Concept{i + 1}"]) for i in range(size)]
    components.append(_concept(f"Concept{size}"))
    return _ontology(components)


def test_long_extends_chain_does_not_exceed_recursion_limit() -> None:
    assert validate_ontology(_long_ontology_chain(_LONG_CHAIN)) == []


def test_cycle_closing_a_long_extends_chain_is_reported_once() -> None:
    ontology = _long_ontology_chain(_LONG_CHAIN)
    ontology["concepts"][-1]["extends"] = ["Concept0"]
    cycle = [f"Concept{i}" for i in range(_LONG_CHAIN + 1)] + ["Concept0"]

    assert validate_ontology(ontology) == [f"[Reference] Concept 'Concept0' extends itself: {' -> '.join(cycle)}"]


def test_cli_accepts_ontology_with_long_extends_chain(run_validator, offline) -> None:
    # Just past the current limit: loading and schema-checking the document
    # cost about 2ms per concept, so _LONG_CHAIN would add seconds to the run.
    document = _long_ontology_chain(sys.getrecursionlimit() + 100)

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 0, output
    assert "Validation PASSED" in output


@pytest.mark.parametrize(
    "iri",
    [
        "ex:Order",
        "http://example.com/Order",
        "urn:isbn:0451450523",
        "urn:x",
        "https://example.com/ns#Order",
        "mailto:orders@example.com",
        "tel:+15551234567",
        "MAILTO:orders@example.com",
    ],
)
def test_declared_prefixes_and_full_iris_are_accepted(iri: str) -> None:
    document = _ontology([_concept("Order", iri=iri)], prefixes={"ex": "http://example.com/"})

    assert validate_ontology(document) == []


def test_undeclared_prefix_is_reported_even_when_prefixes_are_declared() -> None:
    document = _ontology([_concept("Order", iri="foaf:Order")], prefixes={"ex": "http://example.com/"})

    assert validate_ontology(document) == ["[Reference] Concept 'Order' iri uses undeclared prefix 'foaf'"]


@pytest.mark.parametrize(
    "iri",
    [
        "https://example.com/ns#",
        "urn:example:terms:",
    ],
)
def test_prefix_iris_accept_absolute_iris_without_whitespace(iri: str) -> None:
    document = _ontology([_concept("Order")], prefixes={"ex": iri})

    assert validate_ontology(document) == []


@pytest.mark.parametrize(
    "iri",
    [
        "not a valid iri at all !!!",
        "relative/path",
        "1invalid:namespace",
        "https://example.com/has space",
    ],
)
def test_prefix_iris_reject_values_without_absolute_iri_syntax(iri: str) -> None:
    document = _ontology([_concept("Order")], prefixes={"ex": iri})

    assert validate_ontology(document) == ["[Reference] Prefix 'ex' has an invalid IRI value"]


def test_ontology_cli_rejects_invalid_prefix_iri(run_validator, offline) -> None:
    document = _ontology([_concept("Order")], prefixes={"foaf": "not a valid iri at all !!!"})

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert "[Reference] Prefix 'foaf' has an invalid IRI value" in output
    assert "Validation FAILED with 1 error(s)" in output


def test_ontology_checks_tolerate_malformed_shapes() -> None:
    # Schema validation owns shape errors; the semantic pass must not crash on them.
    document = _ontology(
        [
            "not a component",
            _concept(
                "Order",
                extends="Any",
                identify_by="nr",
                relationships=[None, {}, {"name": "bad_roles", "roles": "String", "multiplicity": "OneToOne"}],
            ),
        ],
        prefixes="foaf",
    )

    assert validate_ontology(document) == []


@pytest.mark.parametrize(
    ("roles", "multiplicity"),
    [
        (None, None),
        ([], None),
        ([{"concept": "String"}], None),
        ([{"concept": "String"}], "ManyToOne"),
        ([{"concept": "String"}], "OneToOne"),
        ([{"concept": "String"}, {"concept": "Date"}], None),
        ([{"concept": "String"}, {"concept": "Date"}], "ManyToOne"),
    ],
)
def test_ontology_relationship_multiplicity_accepts_matching_arity(roles: list[dict] | None, multiplicity: str | None) -> None:
    relationship: dict = {"name": "rel", "verbalizes": ["{Order} rel"]}
    if roles is not None:
        relationship["roles"] = roles
    if multiplicity is not None:
        relationship["multiplicity"] = multiplicity

    assert validate_ontology(_ontology([_concept("Order", relationships=[relationship])])) == []


@pytest.mark.parametrize(
    ("roles", "multiplicity", "expected"),
    [
        (
            None,
            "ManyToOne",
            "[Arity] Relationship 'Order.rel' has arity 1; multiplicity 'ManyToOne' needs at least one entry in roles",
        ),
        (
            [],
            "ManyToOne",
            "[Arity] Relationship 'Order.rel' has arity 1; multiplicity 'ManyToOne' needs at least one entry in roles",
        ),
        (
            None,
            "OneToOne",
            "[Arity] Relationship 'Order.rel' has arity 1; multiplicity 'OneToOne' is only valid for binary relationships",
        ),
        (
            [],
            "OneToOne",
            "[Arity] Relationship 'Order.rel' has arity 1; multiplicity 'OneToOne' is only valid for binary relationships",
        ),
        (
            [{"concept": "String"}, {"concept": "Date"}],
            "OneToOne",
            "[Arity] Relationship 'Order.rel' has arity 3; multiplicity 'OneToOne' is only valid for binary relationships",
        ),
    ],
)
def test_ontology_relationship_multiplicity_rejects_mismatched_arity(
    roles: list[dict] | None, multiplicity: str, expected: str
) -> None:
    relationship: dict = {"name": "rel", "multiplicity": multiplicity, "verbalizes": ["{Order} rel"]}
    if roles is not None:
        relationship["roles"] = roles

    assert validate_ontology(_ontology([_concept("Order", relationships=[relationship])])) == [expected]


def test_ontology_cli_rejects_one_to_one_on_non_binary_relationship(run_validator, offline) -> None:
    relationship = {
        "name": "purchased_on",
        "roles": [{"concept": "String"}, {"concept": "Date"}],
        "multiplicity": "OneToOne",
        "verbalizes": ["{Order} purchased {String} on {Date}"],
    }
    document = _ontology([_concept("Order", relationships=[relationship])])

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert (
        "[Arity] Relationship 'Order.purchased_on' has arity 3; multiplicity 'OneToOne' is only valid for binary relationships"
    ) in output
    assert "Validation FAILED with 1 error(s)" in output


def test_ontology_cli_reports_dangling_references(run_validator, offline) -> None:
    document = _ontology([_concept("Order", extends=["Ghost"])])

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert "[Reference] Concept 'Order' extends unknown concept 'Ghost'" in output


def test_ontology_cli_skips_semantic_checks_when_the_schema_fails(run_validator, offline) -> None:
    document = _ontology([{"name": "Order", "extends": ["Ghost"]}])  # missing required type

    exit_code, output = run_validator(document, _ONTOLOGY_SCHEMA)

    assert exit_code == 1
    assert "[Schema]" in output
    assert "[Reference]" not in output


# --- command line: several files, schema lookup -----------------------------


def _write_document(tmp_path, name, document):
    path = tmp_path / name
    path.write_text(json.dumps(document))
    return path


def _run_cli(monkeypatch, capsys, *args):
    monkeypatch.setattr(_VALIDATE.sys, "argv", [str(_VALIDATE_PATH), *map(str, args)])
    with pytest.raises(SystemExit) as caught:
        _VALIDATE.main()
    return caught.value.code, capsys.readouterr().out


def test_cli_validates_every_file_and_summarises(tmp_path, monkeypatch, capsys, offline):
    first = _write_document(tmp_path, "first.json", _document([_CUSTOMERS], []))
    second = _write_document(tmp_path, "second.json", _document([_ORDERS], []))

    code, output = _run_cli(monkeypatch, capsys, first, second)

    assert code == 0
    assert "Validation PASSED: first.json" in output
    assert "Validation PASSED: second.json" in output
    assert "2 of 2 file(s) passed" in output


def test_validate_file_counts_multiple_warnings_in_strict_mode(tmp_path, core_schema, capsys, offline):
    region = _relationship(to_columns=["region"])
    tenant = {**_relationship(to_columns=["tenant_id"]), "name": "orders_to_tenant"}
    model = _document([_ORDERS, _CUSTOMERS], [region, tenant])
    path = _write_document(tmp_path, "orders.json", model)

    assert _VALIDATE.validate_file(path, core_schema)
    assert "Validation PASSED: orders.json" in capsys.readouterr().out
    assert not _VALIDATE.validate_file(path, core_schema, warnings_as_errors=True)
    output = capsys.readouterr().out
    assert output.count("[Reference] Warning:") == 2
    # Skipping SQL validation adds one warning when sqlglot is unavailable.
    expected = 2 if _VALIDATE.SQLGLOT_AVAILABLE else 3
    assert f"Validation FAILED with {expected} warning(s): orders.json" in output


def test_warnings_as_errors_fails_only_the_file_with_a_warning(tmp_path, monkeypatch, capsys, offline):
    model = _document([_ORDERS, _CUSTOMERS], [_relationship(to_columns=["region"])])
    first = _write_document(tmp_path, "first.json", model)
    second = _write_document(tmp_path, "Warning.json", _document([_ORDERS], []))

    code, output = _run_cli(monkeypatch, capsys, first, "--warnings-as-errors", "--report", second)

    assert code == 1
    assert "[Reference] Warning:" in output
    assert "Validation FAILED with 1 warning(s)" in output
    assert "Validation PASSED: Warning.json" in output
    assert "1 of 2 file(s) passed" in output
    assert "Portability" in output


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("missing_field", [False, True])
def test_mapping_warning_with_local_model(tmp_path, monkeypatch, capsys, offline, strict, missing_field):
    root = _VALIDATE_PATH.parents[1]
    examples = root / "examples"
    mapping = yaml.safe_load((examples / "flights.mapping.yaml").read_text())
    mapping["concept_mappings"] = mapping["concept_mappings"][:1]
    for key in ("ontology_ref", "semantic_model_ref"):
        del mapping[key]["iri"]
    text = json.dumps(mapping)
    if missing_field:
        text = text.replace("RUNWAY.designator", "RUNWAY.missing_designator")
    path = tmp_path / "mapping.json"
    path.write_text(text)

    code, output = _run_cli(
        monkeypatch,
        capsys,
        "--schema",
        root / "ontology/mapping.json",
        "--semantic-model-file",
        examples / "flights.semantic_model.yaml",
        path,
        *(["--warnings-as-errors"] if strict else []),
    )

    assert "Warning:" in output
    assert code == int(strict or missing_field)
    if missing_field:
        assert "missing_designator" in output
        assert "error(s)" in output
        assert "warning(s)" not in output
    elif strict:
        assert "Validation FAILED with 1 warning(s)" in output
    else:
        assert "Validation PASSED" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("ontology", "no parser for derived_by and requires"),
        ("mapping", "the fields it names are not checked"),
    ],
)
def test_warnings_as_errors_includes_skipped_checks(monkeypatch, capsys, offline, kind, message):
    root = _VALIDATE_PATH.parents[1]
    path = root / "examples" / f"flights.{kind}.yaml"
    args = ("--schema", root / "ontology" / f"{kind}.json", path)

    code, output = _run_cli(monkeypatch, capsys, *args)
    assert code == 0
    assert f"Validation PASSED: {path.name}" in output
    warnings = [line for line in output.splitlines() if message in line]
    assert warnings

    code, output = _run_cli(monkeypatch, capsys, "--warnings-as-errors", *args)
    assert code == 1
    assert [line for line in output.splitlines() if message in line] == warnings
    assert f"Validation FAILED with {len(warnings)} warning(s): {path.name}" in output


def test_warnings_as_errors_accepts_a_clean_file(tmp_path, monkeypatch, capsys, offline):
    path = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, "--warnings-as-errors", path)

    assert code == 0
    assert "Validation PASSED" in output


def test_cli_fails_when_any_file_fails_but_reports_them_all(tmp_path, monkeypatch, capsys, offline):
    good = _write_document(tmp_path, "good.json", _document([_CUSTOMERS], []))
    bad_document = _document([_CUSTOMERS], [])
    bad_document["version"] = "0.1.0"
    bad = _write_document(tmp_path, "bad.json", bad_document)

    code, output = _run_cli(monkeypatch, capsys, good, bad)

    assert code == 1
    assert "Validation PASSED: good.json" in output
    assert "Validation FAILED with 1 error(s)" in output
    assert "1 of 2 file(s) passed" in output


def test_cli_reports_a_missing_file_and_goes_on(tmp_path, monkeypatch, capsys, offline):
    good = _write_document(tmp_path, "good.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, tmp_path / "missing.json", good)

    assert code == 1
    assert "Error: File not found" in output and "missing.json" in output
    assert "Validation PASSED: good.json" in output


def test_cli_reports_an_unreadable_file_and_goes_on(tmp_path, monkeypatch, capsys, offline):
    good = _write_document(tmp_path, "good.json", _document([_CUSTOMERS], []))
    binary = tmp_path / "binary.yaml"
    binary.write_bytes(b"\xff\xfe\x00")

    code, output = _run_cli(monkeypatch, capsys, binary, tmp_path, good)

    assert code == 1
    assert "is not valid UTF-8 text" in output and "binary.yaml" in output
    assert f"Error: Could not read {tmp_path}" in output
    assert "Validation PASSED: good.json" in output


def test_cli_reports_a_check_that_raises_and_goes_on(tmp_path, monkeypatch, capsys, offline):
    good = _write_document(tmp_path, "good.json", _document([_CUSTOMERS], []))
    bad = _write_document(tmp_path, "bad.json", _document([_ORDERS], []))

    def explode(data, schema, base=None, vendors=None):
        if "orders" in json.dumps(data):
            raise KeyError("dialect")
        return []

    monkeypatch.setattr(_VALIDATE, "validate_document", explode)

    code, output = _run_cli(monkeypatch, capsys, bad, good)

    assert code == 1
    assert f"Error: KeyError while validating {bad}: 'dialect'" in output
    assert "Validation PASSED: good.json" in output
    assert "1 of 2 file(s) passed" in output


@pytest.mark.parametrize(
    "scalar, expected",
    [
        ("2024-02-30", "cannot build '2024-02-30' as timestamp"),
        ("!!int abc", "cannot build 'abc' as int"),
        ("!!timestamp abc", "cannot build 'abc' as timestamp"),
        ("!!bool abc", "cannot build 'abc' as bool"),
        ("!!int ''", "cannot build '' as int"),
    ],
)
def test_cli_reports_a_value_yaml_cannot_build_and_goes_on(tmp_path, monkeypatch, capsys, offline, scalar, expected):
    # SafeLoader raises ValueError, AttributeError, KeyError or IndexError for these,
    # not YAMLError.
    good = _write_document(tmp_path, "good.json", _document([_CUSTOMERS], []))
    bad = tmp_path / "bad.yaml"
    bad.write_text(f'version: "0.3.0.dev0"\nname: {scalar}\ndatasets: []\n')

    code, output = _run_cli(monkeypatch, capsys, bad, good)

    assert code == 1
    assert f"Error: Invalid YAML: {expected}" in output
    assert f'in "{bad}", line 2, column 7' in output
    assert "Validation PASSED: good.json" in output
    assert "1 of 2 file(s) passed" in output


def test_cli_escapes_a_lone_surrogate_in_a_diagnostic(tmp_path, monkeypatch, capsys, offline):
    # A "\ud800" escape loads as a lone surrogate, which the strict stdout encoder
    # refuses when the diagnostic that names it is printed.
    dataset = json.loads(json.dumps(_CUSTOMERS))
    field = dict(dataset["fields"][0], name="\ud800")
    dataset["fields"] = dataset["fields"] + [field, dict(field)]
    bad = _write_document(tmp_path, "bad.json", _document([dataset], []))
    good = _write_document(tmp_path, "good.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, bad, good)

    assert code == 1
    assert "[Unique] Duplicate field name '\\ud800' in dataset 'customers'" in output
    assert "Validation PASSED: good.json" in output
    assert "1 of 2 file(s) passed" in output


def test_cli_escapes_a_file_name_stdout_cannot_encode(tmp_path, monkeypatch, capsys, offline):
    # A name that is not valid UTF-8 decodes with a surrogate escape, which the
    # strict stdout encoder refuses when the report names the file. Windows has no
    # such escape, so the name does not decode there.
    try:
        model = _write_document(tmp_path, os.fsdecode(b"m\xff.json"), _document([_CUSTOMERS], []))
    except (OSError, UnicodeDecodeError):
        pytest.skip("the file system refuses a name that is not valid UTF-8")

    code, output = _run_cli(monkeypatch, capsys, model)

    assert code == 0
    assert "Validation PASSED: m\\udcff.json" in output


def test_cli_takes_files_after_a_double_dash_literally(tmp_path, monkeypatch, capsys, offline):
    _write_document(tmp_path, "-model.json", _document([_CUSTOMERS], []))
    monkeypatch.chdir(tmp_path)

    code, output = _run_cli(monkeypatch, capsys, "--", "-model.json")

    assert code == 0
    assert output.strip() == "Validation PASSED: -model.json"


def test_cli_single_file_output_has_no_summary(tmp_path, monkeypatch, capsys, offline):
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, only)

    assert code == 0
    assert output.strip() == "Validation PASSED: model.json"


def test_cli_accepts_schema_option_before_the_files(tmp_path, monkeypatch, capsys, offline):
    schema = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, "--schema", schema, only)

    assert code == 0
    assert "Validation PASSED: model.json" in output


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (r'{"properties":{"name":{"type":"number"}},"propert\u0069es":{"name":{"type":"string"}}}', "duplicate key 'properties'"),
        ('{"properties":{"name":{"type":"number","type":"string"}}}', "duplicate key 'type'"),
        ('{"examples":[{"unit":"USD","unit":"USD"}]}', "duplicate key 'unit'"),
        *[(f'{{"examples":[{token}]}}', f"{token} is not a JSON number") for token in ("NaN", "Infinity", "-Infinity")],
    ],
)
def test_cli_rejects_invalid_json_in_custom_schema(tmp_path, monkeypatch, capsys, offline, text, message):
    schema = tmp_path / "rules.json"
    schema.write_text(text)
    model = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, "--schema", schema, model)

    assert code == 1
    assert f"Invalid JSON in schema {schema}: " in output
    assert message in output


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"properties":{},"properties":{}}', "duplicate key 'properties'"),
        ('{"examples":[NaN]}', "NaN is not a JSON number"),
    ],
)
def test_cli_rejects_invalid_env_schema_before_processing_files(tmp_path, monkeypatch, capsys, offline, text, message):
    schema = tmp_path / "vendor.json"
    schema.write_text(text)
    monkeypatch.setenv("OSSIE_SCHEMA", str(schema))

    code, output = _run_cli(monkeypatch, capsys, tmp_path / "first.json", tmp_path / "second.json")

    assert code == 1
    assert f"Invalid JSON in schema {schema}: " in output
    assert message in output
    assert "first.json" not in output
    assert "second.json" not in output


def test_cli_accepts_repeated_keys_in_separate_objects_and_quoted_constants(tmp_path, monkeypatch, capsys, offline):
    schema = _write_document(
        tmp_path,
        "rules.json",
        {"properties": {"name": {"type": "string"}, "description": {"type": "string", "enum": ["NaN", "Infinity"]}}},
    )
    model = _document([_CUSTOMERS], [])
    good = _write_document(tmp_path, "good.json", {**model, "description": "NaN"})
    bad = _write_document(tmp_path, "bad.json", {**model, "description": "other"})

    code, output = _run_cli(monkeypatch, capsys, "--schema", schema, good, bad)

    assert code == 1
    assert "Validation PASSED: good.json" in output
    assert "[Schema] description" in output
    assert "1 of 2 file(s) passed" in output


def test_cli_reads_the_schema_from_ossie_schema_env(tmp_path, monkeypatch, capsys, offline, core_schema):
    copied = tmp_path / "vendored-schema.json"
    copied.write_text(json.dumps(core_schema))
    monkeypatch.setenv("OSSIE_SCHEMA", str(copied))
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, only)

    assert code == 0
    assert "Validation PASSED: model.json" in output


@pytest.mark.parametrize("env", ["nowhere.json", ""])
def test_cli_schema_option_wins_over_the_env(tmp_path, monkeypatch, capsys, offline, env):
    monkeypatch.setenv("OSSIE_SCHEMA", str(tmp_path / env) if env else "")
    schema = Path(__file__).parents[2] / "core-spec" / "ossie-schema.json"
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, only, "--schema", schema)

    assert code == 0


def test_cli_missing_default_schema_names_both_overrides(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OSSIE_SCHEMA", str(tmp_path / "nowhere.json"))
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, only)

    assert code == 1
    assert "Schema not found" in output
    assert "--schema" in output and "OSSIE_SCHEMA" in output


def test_cli_rejects_an_empty_ossie_schema_env(tmp_path, monkeypatch, capsys, offline):
    monkeypatch.setenv("OSSIE_SCHEMA", "")
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))

    code, output = _run_cli(monkeypatch, capsys, only)

    assert code == 1
    assert output.strip() == (
        "Error: OSSIE_SCHEMA is set but empty. Unset it to use the default schema, or set it to a schema file."
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["--schema", "--report", "model.json"],
        ["model.json", "--schema", "--vendor", "ACME"],
        ["model.json", "--schema", "--"],
        ["--schema", "-schema.json", "model.json"],
    ],
)
def test_cli_rejects_a_flag_as_the_schema(monkeypatch, capsys, argv):
    code, output = _run_cli(monkeypatch, capsys, *argv)

    assert code == 1
    assert output.strip() == _VALIDATE.USAGE


def test_cli_reads_a_schema_named_with_a_dash_through_a_relative_path(tmp_path, monkeypatch, capsys, offline, core_schema):
    (tmp_path / "-schema.json").write_text(json.dumps(core_schema))
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))
    monkeypatch.chdir(tmp_path)

    code, output = _run_cli(monkeypatch, capsys, "--schema", "./-schema.json", only)

    assert code == 0
    assert "Validation PASSED: model.json" in output


@pytest.mark.parametrize("argv", [["--schema"], ["--verbose", "x.yaml"], ["--schema", "s.json"], ["--"]])
def test_cli_rejects_malformed_arguments(monkeypatch, capsys, argv):
    code, output = _run_cli(monkeypatch, capsys, *argv)

    assert code == 1
    assert output.startswith("Usage:")


@pytest.mark.parametrize("schema_first", [True, False])
@pytest.mark.parametrize("env_schema", [False, True])
def test_cli_rejects_empty_schema(tmp_path, monkeypatch, capsys, offline, schema_first, env_schema):
    only = _write_document(tmp_path, "model.json", _document([_CUSTOMERS], []))
    if env_schema:
        schema = tmp_path / "schema.json"
        schema.write_text("false")
        monkeypatch.setenv("OSSIE_SCHEMA", str(schema))
    else:
        monkeypatch.delenv("OSSIE_SCHEMA", raising=False)
    args = ["--schema", "", only] if schema_first else [only, "--schema", ""]

    code, output = _run_cli(monkeypatch, capsys, *args)

    assert code == 1
    assert output.strip() == _VALIDATE.USAGE


def test_cli_help_exits_zero(monkeypatch, capsys):
    code, output = _run_cli(monkeypatch, capsys, "--help")

    assert code == 0
    assert output.strip() == _VALIDATE.USAGE


def test_cli_version_exits_zero(monkeypatch, capsys):
    code, output = _run_cli(monkeypatch, capsys, "--version")

    assert code == 0
    assert output.strip() == f"Ossie Semantic Model Validator {_VALIDATE.VERSION}"


def test_version_matches_the_core_schema_const(core_schema):
    # Read from the schema rather than restated, so bumping the spec version there
    # fails here instead of leaving --version on the old one.
    assert core_schema["properties"]["version"]["const"] == _VALIDATE.VERSION


def test_validate_document_stops_at_schema_errors(core_schema, offline):
    document = _document([_CUSTOMERS, _CUSTOMERS], [])
    document["version"] = "0.1.0"

    errors = _VALIDATE.validate_document(document, core_schema)

    assert len(errors) == 1 and errors[0].startswith("[Schema]")


def test_validate_document_runs_semantic_checks_on_a_valid_shape(core_schema, offline):
    errors = _VALIDATE.validate_document(_document([_CUSTOMERS, _CUSTOMERS], []), core_schema)

    assert any(error.startswith("[Unique]") for error in errors)


# ---------------------------------------------------------------------------
# Dataset-scoped metrics: field/metric name uniqueness and single-part scoping.
# ---------------------------------------------------------------------------


def _ds_expr(sql: str, dialect: str = "OSSIE_SQL_2026") -> dict:
    return _expression_in(sql, dialect)


def _ds_portable(sql: str) -> dict:
    # A dataset-scoped metric written with only the portable `sql` form, no dialects.
    return {"sql": sql}


def _orders_with(fields=None, metrics=None) -> dict:
    dataset = {"name": "orders", "source": "db.s.orders"}
    if fields is not None:
        dataset["fields"] = fields
    if metrics is not None:
        dataset["metrics"] = metrics
    return _document([dataset, _CUSTOMERS], [])


def test_dataset_scoped_metric_name_may_not_collide_with_a_field() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "amount", "expression": _ds_expr("SUM(amount)")}],
    )

    errors = _VALIDATE.validate_unique_names(doc)

    assert any("used by both a field" in error for error in errors)


def test_duplicate_dataset_scoped_metric_names_are_rejected() -> None:
    doc = _orders_with(
        metrics=[
            {"name": "total", "expression": _ds_expr("SUM(amount)")},
            {"name": "total", "expression": _ds_expr("COUNT(amount)")},
        ],
    )

    errors = _VALIDATE.validate_unique_names(doc)

    assert any("Duplicate metric name 'total' in dataset 'orders'" in error for error in errors)


def test_field_and_dataset_metric_with_distinct_names_are_unique() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_amount", "expression": _ds_expr("SUM(amount)")}],
    )

    assert _VALIDATE.validate_unique_names(doc) == []


def test_dataset_scoped_metric_accepts_single_part_declared_field() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_amount", "expression": _ds_expr("SUM(amount)")}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_rejects_a_self_qualified_reference() -> None:
    doc = _orders_with(
        metrics=[{"name": "total_amount", "expression": _ds_expr("SUM(orders.amount)")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert any(error.startswith("[Scope]") and "'orders'" in error for error in errors)


def test_dataset_scoped_metric_rejects_a_cross_dataset_reference() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "bad", "expression": _ds_expr("SUM(amount) / COUNT(customers.id)")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert any(error.startswith("[Scope]") and "'customers'" in error for error in errors)


def test_dataset_scoped_metric_rejects_an_undeclared_field() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_qty", "expression": _ds_expr("SUM(quantity)")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert any(error.startswith("[Scope]") and "'quantity'" in error for error in errors)


def test_dataset_scoped_metric_rejects_a_quoted_identifier_that_does_not_match() -> None:
    # Quotes cause an exact match (expression_language.md). Field amount is AMOUNT.
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_amount", "expression": _ds_expr('SUM("Amount")')}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert any(error.startswith("[Scope]") and '"Amount"' in error for error in errors)


def test_dataset_scoped_metric_accepts_a_quoted_identifier_in_normalized_form() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[
            {"name": "quoted", "expression": _ds_expr('SUM("AMOUNT")')},
            {"name": "mixed", "expression": _ds_expr("SUM(Amount)")},
            {"name": "lower", "expression": _ds_expr("SUM(amount)")},
        ],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_vendor_dialect_compares_quoted_names_without_regard_to_case() -> None:
    # Quoted versus unquoted matching is DB specific; vendor dialects keep the
    # case-insensitive comparison they had before the OSSIE_SQL_2026 quoting rule.
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[
            {"name": "pg", "expression": _ds_expr('SUM("amount")', "POSTGRES")},
            {"name": "bq", "expression": _ds_expr("SUM(`amount`)", "BIGQUERY")},
        ],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_accepts_source_columns() -> None:
    # The source qualifier is case insensitive, and reaches a column that a field
    # of the same name shadows.
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount * 100")}],
        metrics=[
            {"name": "total_amount", "expression": _ds_expr("SUM(source.amount)")},
            {"name": "total_qty", "expression": _ds_expr("SUM(SOURCE.quantity)")},
            {"name": "total_cents", "expression": _ds_expr("SUM(amount)")},
        ],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_quoted_source_is_not_the_qualifier() -> None:
    # Quoted "source" is the lowercase identifier, not the SOURCE qualifier.
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total", "expression": _ds_expr('SUM("source".amount)')}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert any(error.startswith("[Scope]") and "qualified" in error for error in errors)


def test_dataset_scoped_metric_rejects_a_three_part_source_reference() -> None:
    doc = _orders_with(
        metrics=[{"name": "total", "expression": _ds_expr("SUM(source.orders.amount)")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert any(error.startswith("[Scope]") and "'source'" in error for error in errors)


def test_dataset_scoped_metric_rejects_source_columns_when_a_field_is_named_source() -> None:
    # A field named source takes precedence over the source qualifier.
    doc = _orders_with(
        fields=[{"name": "source", "expression": _ds_expr("channel")}],
        metrics=[
            {"name": "sources", "expression": _ds_expr("COUNT(DISTINCT source)")},
            {"name": "total_amount", "expression": _ds_expr("SUM(source.amount)")},
        ],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == [
        "[Scope] Dataset-scoped metric 'orders.total_amount' in model 'm' (OSSIE_SQL_2026) "
        "uses source.column, but dataset 'orders' declares a field named 'source', which "
        "takes precedence over the source qualifier. This dataset's metrics cannot refer "
        "to source columns."
    ]


def test_dataset_scoped_metric_count_star_references_no_field() -> None:
    doc = _orders_with(metrics=[{"name": "n", "expression": _ds_expr("COUNT(*)")}])

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_reads_a_date_part_as_a_unit_not_a_field() -> None:
    # sqlglot's default parser reads the unit of DATEDIFF as a column, so the
    # check walks iter_columns like the reference checks do.
    doc = _orders_with(
        fields=[
            {"name": "opened_at", "expression": _ds_expr("opened_at")},
            {"name": "closed_at", "expression": _ds_expr("closed_at")},
        ],
        metrics=[
            {"name": "days_open", "expression": _ds_expr("MAX(DATEDIFF(day, opened_at, closed_at))")},
            {"name": "source_days_open", "expression": _ds_expr("MAX(DATEDIFF(day, source.opened_at, source.closed_at))")},
            {"name": "minutes_since_open", "expression": _ds_expr("DATEDIFF(MINUTE, MAX(opened_at), CURRENT_TIMESTAMP)")},
            {"name": "ansi_days_open", "expression": _ds_expr("MAX(DATEDIFF(day, opened_at, closed_at))", "ANSI_SQL")},
        ],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


@pytest.mark.parametrize("dialect", ["OSSIE_SQL_2026", "ANSI_SQL"])
@pytest.mark.parametrize(("end", "field"), [("q", "q"), ('"closed at"', "closed at")])
def test_datediff_checks_the_last_field_even_when_day_is_declared(dialect, end, field):
    metric = {"name": "duration", "expression": _ds_expr(f"MAX(DATEDIFF(day, opened, {end}))", dialect)}
    valid = _orders_with(fields=[_field("opened"), _field(field, "closed_ts")], metrics=[metric])
    missing = _orders_with(fields=[_field("opened"), _field("day")], metrics=[metric])

    assert _VALIDATE.validate_metric_scoping(valid) == []
    errors = _VALIDATE.validate_metric_scoping(missing)
    assert len(errors) == 1
    assert f"'{end}'" in errors[0]


@pytest.mark.parametrize("end", ["'2026-01-01'", "CURRENT_DATE", "CAST(opened AS DATE)"])
def test_datediff_does_not_invent_a_field_for_the_end_expression(end):
    doc = _orders_with(
        fields=[_field("opened")],
        metrics=[{"name": "duration", "expression": _ds_expr(f"MAX(DATEDIFF(day, opened, {end}))")}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_checks_the_end_date_of_datediff() -> None:
    doc = _orders_with(
        fields=[{"name": "opened_at", "expression": _ds_expr("opened_at")}],
        metrics=[{"name": "days_open", "expression": _ds_expr("MAX(DATEDIFF(day, opened_at, closed_at))")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert len(errors) == 1
    assert errors[0].startswith("[Scope]") and "'closed_at'" in errors[0] and "'day'" not in errors[0]


def test_dataset_scoped_metric_still_reports_a_bare_field_named_like_a_unit() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_minutes", "expression": _ds_expr("SUM(minute)")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert len(errors) == 1
    assert errors[0].startswith("[Scope]") and "'minute'" in errors[0]


def test_dataset_scoped_metric_still_rejects_a_qualified_star() -> None:
    # iter_columns skips every `*`; a qualified one names a dataset, or the
    # source, and keeps the scoping rule.
    doc = _orders_with(
        metrics=[
            {"name": "n_customers", "expression": _ds_expr("COUNT(customers.*)")},
            {"name": "n_source", "expression": _ds_expr("COUNT(source.*)")},
        ],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert len(errors) == 1
    assert errors[0].startswith("[Scope]") and "'customers'" in errors[0]


def test_dataset_scoped_metric_under_a_parser_that_knows_the_unit_reads_every_column_as_a_field() -> None:
    # Snowflake and BigQuery put the unit in `unit` themselves, so a field named
    # like a date part next to a unit the alias table lacks is still a field.
    doc = _orders_with(
        fields=[
            {"name": "opened_at", "expression": _ds_expr("opened_at", "SNOWFLAKE")},
            {"name": "d", "expression": _ds_expr("delivered_at", "SNOWFLAKE")},
            {"name": "day", "expression": _ds_expr("delivered_day", "BIGQUERY")},
        ],
        metrics=[
            {"name": "ns_open", "expression": _ds_expr("MAX(DATEDIFF(nanoseconds, opened_at, d))", "SNOWFLAKE")},
            {"name": "weeks_open", "expression": _ds_expr("MAX(DATE_DIFF(day, opened_at, ISOWEEK))", "BIGQUERY")},
        ],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_under_a_parser_that_knows_the_unit_reports_the_date_argument() -> None:
    # BigQuery puts `WEEK(MONDAY)` in `unit`, so `day` in `this` is the date
    # argument and is reported when undeclared.
    doc = _orders_with(
        fields=[{"name": "opened_at", "expression": _ds_expr("opened_at", "BIGQUERY")}],
        metrics=[{"name": "open", "expression": _ds_expr("MAX(DATE_DIFF(day, opened_at, WEEK(MONDAY)))", "BIGQUERY")}],
    )

    errors = _VALIDATE.validate_metric_scoping(doc)

    assert len(errors) == 1
    assert errors[0].startswith("[Scope]") and "undeclared field(s) 'day'." in errors[0]


def test_dataset_scoped_metric_scoping_skips_dialects_sqlglot_cannot_parse() -> None:
    doc = _orders_with(
        metrics=[{"name": "total", "expression": _ds_expr("SUM(orders.amount)", "MDX")}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_qualified_dataset_scoped_metric_fails_document_validation(core_schema, offline) -> None:
    # Conformance test for the qualified-reference error case, per the dev@ossie
    # "[DISCUSS] Dataset-scoped metrics" thread: a qualified reference in a
    # dataset-scoped metric is a hard error (not a warning), so the whole
    # document fails validation.
    orders = {
        "name": "orders",
        "source": "db.s.orders",
        "metrics": [{"name": "total", "expression": _ds_expr("SUM(orders.amount)")}],
    }

    errors = _VALIDATE.validate_document(_document([orders, _CUSTOMERS], []), core_schema)

    scope_errors = [error for error in errors if error.startswith("[Scope]")]
    assert scope_errors
    assert all(not isinstance(error, _VALIDATE.ValidationWarning) for error in scope_errors)


def test_dataset_scoped_metric_portable_sql_accepts_declared_field() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_amount", "expression": _ds_portable("SUM(amount)")}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_dataset_scoped_metric_portable_sql_rejects_a_cross_dataset_reference() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "bad", "expression": _ds_portable("SUM(amount) / COUNT(customers.id)")}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == [
        "[Scope] Dataset-scoped metric 'orders.bad' in model 'm' (OSSIE_SQL_2026) uses "
        "qualified reference(s) 'customers'. A dataset-scoped metric expression must "
        "reference the dataset's fields by single-part (unqualified) name and its source "
        "columns as source.column; a metric that must reference another dataset belongs "
        "in the model-root metrics."
    ]


def test_dataset_scoped_metric_portable_sql_rejects_an_undeclared_field() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total_qty", "expression": _ds_portable("SUM(quantity)")}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == [
        "[Scope] Dataset-scoped metric 'orders.total_qty' in model 'm' (OSSIE_SQL_2026) "
        "references undeclared field(s) 'quantity'. A dataset-scoped metric may reference "
        "only the dataset's declared fields, and its source columns as source.column."
    ]


def test_dataset_scoped_metric_portable_sql_is_sql_validated() -> None:
    doc = _orders_with(
        metrics=[{"name": "broken", "expression": _ds_portable("SUM(")}],
    )

    errors = _VALIDATE.validate_sql(doc)

    # The sqlglot error text varies by version, so assert the context prefix only.
    assert len(errors) == 1
    assert errors[0].startswith("[SQL] Metric 'orders.broken' in model 'm' (OSSIE_SQL_2026):")


def _metric_with_sql_and_ossie_dialect(sql: str, dialect_sql: str) -> dict:
    return _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": sql,
                    "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": dialect_sql}],
                },
            }
        ],
    )


_OSSIE_SQL_ENTRY_UNCHECKED = "dialect 'OSSIE_SQL_2026' is not supported by this validator; 1 expression not syntax-checked"


def test_ossie_sql_2026_dialect_entry_is_not_syntax_checked() -> None:
    # A nonportable_dialects entry is opaque, and OSSIE_SQL_2026 is not in the
    # registry: an entry that is not valid SQL does not fail, and it gets the
    # warning any other unlisted dialect gets.
    issues = _VALIDATE.validate_sql(_metric_with_sql_and_ossie_dialect("SUM(amount)", "SUM("))
    assert [str(issue) for issue in issues] == [f"[SQL] Warning: {_OSSIE_SQL_ENTRY_UNCHECKED}"]
    assert all(isinstance(issue, _VALIDATE.ValidationWarning) for issue in issues)


def test_ossie_sql_2026_dialect_entry_is_not_compared_with_sql() -> None:
    # The entry is not the portable form, so it may differ from the `sql`:
    # the only issue is the unlisted-dialect warning.
    issues = _VALIDATE.validate_sql(_metric_with_sql_and_ossie_dialect("SUM(amount)", "AVG(amount)"))
    assert [str(issue) for issue in issues] == [f"[SQL] Warning: {_OSSIE_SQL_ENTRY_UNCHECKED}"]


def test_ossie_sql_2026_dialect_entry_without_sql_is_not_read() -> None:
    # Without a top-level `sql` the entry still does not stand in for it: an
    # invalid one is carried, and an unknown name in it is not reported. Both
    # entries are counted in one unlisted-dialect warning.
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[
            {"name": "broken", "expression": {"nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM("}]}},
            {
                "name": "elsewhere",
                "expression": {"nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(customers.id)"}]},
            },
        ],
    )

    assert [str(issue) for issue in _VALIDATE.validate_sql(doc)] == [
        "[SQL] Warning: dialect 'OSSIE_SQL_2026' is not supported by this validator; 2 expressions not syntax-checked"
    ]
    assert _VALIDATE.validate_metric_scoping(doc) == []


def test_ossie_sql_2026_dialect_entry_is_not_scope_checked() -> None:
    # The top-level `sql` is scope-checked; an OSSIE_SQL_2026 dialect entry
    # beside it is opaque, so its cross-dataset reference does not fail the
    # document.
    expression = {
        "sql": "SUM(amount)",
        "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(customers.id)"}],
    }
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total", "expression": expression}],
    )

    assert _VALIDATE.validate_metric_scoping(doc) == []


def _orders_metric(sql: str, dialect: str = "OSSIE_SQL_2026", fields: tuple[str, ...] = ("amount",)) -> dict:
    """Return the model with one dataset-scoped metric on orders, in this dialect.

    orders declares each of `fields` as its same-named source column.
    """
    return _orders_with(
        fields=[{"name": name, "expression": _ds_expr(name, dialect)} for name in fields],
        metrics=[{"name": "total", "expression": _ds_expr(sql, dialect)}],
    )


# Every dialect the validator parses but OSSIE_SQL_2026: each is opaque to the
# specification (spec.md, Dialects).
_OPAQUE_SQL_DIALECTS = [d for d in _VALIDATE.SQLGLOT_DIALECTS if d != _VALIDATE.PORTABLE_DIALECT]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", _OPAQUE_SQL_DIALECTS)
@pytest.mark.parametrize(
    ("sql", "field"),
    [
        pytest.param("SUM(address.city)", "address", id="struct-column"),
        pytest.param("SUM(items.price)", "items", id="nested-column"),
        pytest.param("SUM(payload.items)", "payload", id="row-column"),
        pytest.param("COUNT(address.*)", "address", id="qualified-star"),
        pytest.param("SUM(ADDRESS.city)", "address", id="field-in-other-case"),
        pytest.param("SUM(customers.id)", "customers", id="field-named-like-a-dataset"),
    ],
)
def test_a_vendor_dialect_metric_may_read_into_a_declared_field(sql: str, field: str, dialect: str) -> None:
    # Every dialect but OSSIE_SQL_2026 is opaque to the specification, where
    # this parse is also a struct, row or nested column. Read through a field
    # the dataset declares, it is one the metric may use, even when the field
    # carries a dataset's name.
    assert _VALIDATE.validate_metric_scoping(_orders_metric(sql, dialect, fields=("amount", field))) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", _OPAQUE_SQL_DIALECTS)
@pytest.mark.parametrize(
    ("sql", "qualifier"),
    [
        pytest.param("SUM(custmers.id)", "'custmers'", id="misspelled-dataset"),
        pytest.param("SUM(address.city)", "'address'", id="undeclared-struct-column"),
        pytest.param("COUNT(address.*)", "'address'", id="qualified-star"),
        pytest.param("SUM(db.customers.id)", "'db'", id="three-part-path"),
    ],
)
def test_a_vendor_dialect_metric_qualifier_that_names_nothing_declared_is_a_warning(
    sql: str, qualifier: str, dialect: str
) -> None:
    # A dataset-scoped metric reaches a struct, row or nested column only
    # through a declared field or as source.column, so a qualifier that is
    # neither, nor a dataset, is a misspelling or a source column written
    # without source. The dialect is opaque, so it is a warning.
    errors = _VALIDATE.validate_metric_scoping(_orders_metric(sql, dialect))

    assert len(errors) == 1, errors
    assert isinstance(errors[0], _VALIDATE.ValidationWarning)
    assert errors[0].startswith("[Scope] Warning: Dataset-scoped metric 'orders.total'")
    assert (
        f"uses qualified reference(s) {qualifier}, which name neither a declared field of dataset "
        f"'orders' nor a dataset this model declares." in errors[0]
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", _OPAQUE_SQL_DIALECTS)
@pytest.mark.parametrize("sql", ["SUM(source.address.city)", "SUM(SOURCE.address.city)"])
def test_a_vendor_dialect_metric_may_read_into_a_source_column(sql: str, dialect: str) -> None:
    # A struct, row or nested column of the source is read as source.column.
    assert _VALIDATE.validate_metric_scoping(_orders_metric(sql, dialect)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["POSTGRES", "REDSHIFT"])
@pytest.mark.parametrize("schema", ["public", "customers"], ids=["schema", "schema-named-like-a-dataset"])
def test_a_collation_name_is_not_a_reference(schema: str, dialect: str) -> None:
    # The parser reads a schema-qualified collation as a qualified column.
    sql = f"COUNT(DISTINCT amount COLLATE {schema}.case_insensitive)"

    assert _VALIDATE.validate_metric_scoping(_orders_metric(sql, dialect)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", _OPAQUE_SQL_DIALECTS)
@pytest.mark.parametrize(
    ("sql", "qualifier"),
    [
        pytest.param("SUM(customers.id)", "'customers'", id="another-dataset"),
        pytest.param("SUM(orders.amount)", "'orders'", id="own-dataset"),
        pytest.param("SUM(ORDERS.amount)", "'ORDERS'", id="own-dataset-other-case"),
        pytest.param("COUNT(customers.*)", "'customers'", id="qualified-star"),
    ],
)
def test_a_vendor_dialect_metric_qualifier_that_names_a_dataset_is_a_warning(sql: str, qualifier: str, dialect: str) -> None:
    # A struct column can carry a dataset's name and the parse cannot tell the
    # two apart, so the reference the rule is about is reported, but as a
    # warning, and the document still validates.
    errors = _VALIDATE.validate_metric_scoping(_orders_metric(sql, dialect))

    assert len(errors) == 1, errors
    assert isinstance(errors[0], _VALIDATE.ValidationWarning)
    assert errors[0].startswith("[Scope] Warning: Dataset-scoped metric 'orders.total'")
    assert f"uses qualified reference(s) {qualifier}, which name a dataset this model declares" in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("SUM(customers.id)", id="another-dataset"),
        pytest.param("SUM(orders.amount)", id="own-dataset"),
        pytest.param("SUM(address.city)", id="names-no-dataset"),
        pytest.param("SUM(db.orders.amount)", id="three-part"),
        pytest.param("SUM(amount.city)", id="declared-field"),
        pytest.param("SUM(source.address.city)", id="longer-source-path"),
    ],
)
def test_the_portable_dialect_metric_qualifier_is_still_an_error(sql: str) -> None:
    # OSSIE_SQL_2026 has no struct or nested access, so every qualifier is a
    # reference the language does not allow, whatever it names.
    errors = _VALIDATE.validate_metric_scoping(_orders_metric(sql))

    assert len(errors) == 1, errors
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)
    assert errors[0].startswith("[Scope] Dataset-scoped metric 'orders.total'")
    assert "uses qualified reference(s)" in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("sql", ["SUM(customers.id)", "SUM(custmers.id)"], ids=["names-a-dataset", "names-nothing"])
def test_a_vendor_dialect_metric_qualifier_does_not_fail_the_document(sql: str, core_schema: dict, offline) -> None:
    document = _orders_metric(sql, "DATABRICKS")

    findings = _VALIDATE.validate_document(document, core_schema)

    assert len(findings) == 1, findings
    assert isinstance(findings[0], _VALIDATE.ValidationWarning)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_qualified_portable_metric_still_fails_the_document(core_schema: dict, offline) -> None:
    document = _orders_metric("SUM(customers.id)")

    findings = _VALIDATE.validate_document(document, core_schema)

    assert [f for f in findings if not isinstance(f, _VALIDATE.ValidationWarning)]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_vendor_dialect_metric_names_each_qualifier_once() -> None:
    errors = _VALIDATE.validate_metric_scoping(_orders_metric("SUM(customers.id) + customers.region", "DATABRICKS"))

    assert len(errors) == 1, errors
    assert "reference(s) 'customers'," in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["ANSI_SQL", "SNOWFLAKE", "DATABRICKS"])
def test_spellings_of_one_qualifier_a_vendor_dialect_folds_are_named_once(dialect: str) -> None:
    # The dialect compares these two as the same identifier, so they are one
    # qualifier and the warning names it once.
    errors = _VALIDATE.validate_metric_scoping(
        _orders_metric("SUM(customers.id) + CUSTOMERS.region", dialect),
    )

    assert len(errors) == 1, errors
    assert "uses qualified reference(s) 'CUSTOMERS', which name a dataset" in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        pytest.param("SUM(customers.id) + CUSTOMERS.region", "'CUSTOMERS'", id="case-folded-pair"),
        pytest.param('SUM("CUSTOMERS".id) + customers.region', "'customers'", id="quoted-and-regular"),
        pytest.param("SUM(ghost.a) + GHOST.b", "'GHOST'", id="undeclared-dataset"),
        pytest.param("SUM(customers.id) + ghost.b", "'customers', 'ghost'", id="two-distinct-qualifiers"),
    ],
)
def test_spellings_of_one_portable_qualifier_are_named_once(sql: str, expected: str) -> None:
    # A regular identifier upper-cases to one key in OSSIE_SQL_2026, so these
    # spellings are one qualifier, named in the spelling met first; two
    # different qualifiers are still both named.
    errors = _VALIDATE.validate_metric_scoping(_orders_metric(sql))

    assert len(errors) == 1, errors
    assert f"uses qualified reference(s) {expected}." in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_spellings_of_one_undeclared_field_are_named_once() -> None:
    errors = _VALIDATE.validate_metric_scoping(_orders_metric("SUM(nofield) + NOFIELD"))

    assert len(errors) == 1, errors
    assert "references undeclared field(s) 'NOFIELD'." in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_source_and_declared_fields_are_untouched_in_a_vendor_dialect() -> None:
    # The source qualifier and an unqualified declared field read the same in
    # every dialect.
    assert _VALIDATE.validate_metric_scoping(_orders_metric("SUM(source.revenue)", "DATABRICKS")) == []
    assert _VALIDATE.validate_metric_scoping(_orders_metric("SUM(amount)", "DATABRICKS")) == []


# ---------------------------------------------------------------------------
# Field expressions: qualified references.
# ---------------------------------------------------------------------------


def _orders_field(sql: str, dialect: str = "OSSIE_SQL_2026") -> dict:
    return _orders_with(fields=[{"name": "flag", "expression": _ds_expr(sql, dialect)}])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("value", ["NULL", "true", "False", "CURRENT_DATE", "current_time", "CURRENT_TIMESTAMP"])
def test_scope_checks_a_value_used_as_a_qualifier(value: str) -> None:
    sql = f'COALESCE({value}."missing", 0)'
    for errors in (
        _VALIDATE.validate_field_scoping(_orders_field(sql)),
        _VALIDATE.validate_metric_scoping(_orders_metric(f"SUM({sql})")),
    ):
        assert len(errors) == 1
        assert not isinstance(errors[0], _VALIDATE.ValidationWarning)
        assert errors[0].startswith("[Scope]") and repr(value.upper()) in errors[0].upper()

    assert _VALIDATE.validate_field_scoping(_orders_field(value)) == []
    assert _VALIDATE.validate_metric_scoping(_orders_metric(f"COUNT({value})")) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_scope_value_qualifiers_respect_existing_boundaries() -> None:
    errors = _VALIDATE.validate_metric_scoping(_orders_metric("SUM(NULL.x + null.y + source.price + missing)"))
    assert len(errors) == 2
    assert "uses qualified reference(s) 'NULL'." in errors[0]
    assert "undeclared field(s) 'missing'" in errors[1]
    for sql in ("AGG(NULL.x)", "source.TRUE", "'NULL.x'", "NULL /* .x */", "NULL.*"):
        assert _VALIDATE.validate_field_scoping(_orders_field(sql)) == []
        assert _VALIDATE.validate_metric_scoping(_orders_metric(sql)) == []
    assert _VALIDATE.validate_field_scoping(_orders_field("NULL.x", "ANSI_SQL")) == []
    assert _VALIDATE.validate_metric_scoping(_orders_metric("SUM(NULL.x)", "ANSI_SQL")) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("sql", ["NULL.missing", "((NULL)).x", "null /* note */ .x", "NULL.x.y", '"NULL".x'])
def test_scope_reports_the_qualifier_not_an_undeclared_field(sql: str) -> None:
    for errors in (
        _VALIDATE.validate_field_scoping(_orders_field(sql)),
        _VALIDATE.validate_metric_scoping(_orders_metric(f"COUNT({sql})")),
    ):
        assert len(errors) == 1
        assert "uses qualified reference(s)" in errors[0] and "NULL" in errors[0] and "note" not in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "qualifier"),
    [
        pytest.param("customers.id", "'customers'", id="another-datasets-field"),
        pytest.param("customers.spend", "'customers'", id="another-datasets-name"),
        pytest.param("orders.amount", "'orders'", id="its-own-dataset"),
        pytest.param("ghost.col", "'ghost'", id="a-dataset-that-does-not-exist"),
        pytest.param("db.orders.amount", "'db'", id="three-part"),
        pytest.param("UPPER(ghost.col)", "'ghost'", id="inside-a-function"),
        pytest.param("ghost.col + 1", "'ghost'", id="as-an-operand"),
        pytest.param("COALESCE(customers.*, 0)", "'customers'", id="a-qualified-star"),
        pytest.param('"Other".x', "'\"Other\"'", id="quoted"),
    ],
)
def test_field_expression_rejects_a_qualified_reference(sql: str, qualifier: str) -> None:
    errors = _VALIDATE.validate_field_scoping(_orders_field(sql))

    assert len(errors) == 1
    assert errors[0].startswith("[Scope]") and qualifier in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_field_scope_error_names_the_field_and_its_qualifiers_once() -> None:
    doc = _orders_with(fields=[{"name": "flag", "expression": _ds_portable("a.x + b.y + a.z")}])

    assert _VALIDATE.validate_field_scoping(doc) == [
        "[Scope] Field 'orders.flag' in model 'm' (OSSIE_SQL_2026) uses qualified reference(s) "
        "'a', 'b'. A field expression refers only to columns of its own dataset's source, by "
        "unqualified name, and this version does not support one that refers to a field "
        "(spec.md, Name Resolution)."
    ]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "dialect", "kept", "dropped"),
    [
        pytest.param("A.x + a.y", "OSSIE_SQL_2026", "'A'", "'a'", id="portable-regular-identifiers"),
        pytest.param("Customers.id || CUSTOMERS.name", "SNOWFLAKE", "'Customers'", "'CUSTOMERS'", id="case-insensitive-dialect"),
    ],
)
def test_the_field_scope_message_names_one_qualifier_once_whatever_its_spelling(
    sql: str, dialect: str, kept: str, dropped: str
) -> None:
    # The qualifiers compare equal in the dialect, so the message names one,
    # in the spelling met first, rather than listing each spelling.
    errors = _VALIDATE.validate_field_scoping(_orders_field(sql, dialect))

    assert len(errors) == 1
    assert kept in errors[0] and dropped not in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_field_scope_message_keeps_two_qualifiers_the_portable_dialect_tells_apart() -> None:
    # In OSSIE_SQL_2026 a quoted identifier is compared as written and a
    # regular one upper-cased, so "a" and a are two names.
    errors = _VALIDATE.validate_field_scoping(_orders_field('"a".x + a.y'))

    assert len(errors) == 1
    assert """reference(s) '"a"', 'a'.""" in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_field_scope_message_shows_a_quoted_qualifier_in_its_dialect() -> None:
    errors = _VALIDATE.validate_field_scoping(_orders_field("`customers`.id", "BIGQUERY"))

    assert len(errors) == 1
    assert "reference(s) '`customers`' name a declared dataset" in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_field_scope_message_does_not_claim_a_field_the_qualifier_does_not_name() -> None:
    # `ghost` names neither a dataset nor a field.
    errors = _VALIDATE.validate_field_scoping(_orders_field("ghost.col"))

    assert len(errors) == 1
    assert "another field" not in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("amount", id="its-own-column"),
        pytest.param("amount * 2", id="arithmetic"),
        pytest.param("UPPER(region)", id="a-function-call"),
        pytest.param("CASE WHEN amount > 0 THEN 1 ELSE 0 END", id="a-case-expression"),
        pytest.param("EXTRACT(YEAR FROM order_date)", id="a-date-part"),
        pytest.param("DATEDIFF(day, opened_at, closed_at)", id="a-datediff-unit"),
        pytest.param("'customers.id'", id="a-string-literal-that-looks-qualified"),
        pytest.param("source.amount", id="the-source-qualifier"),
        pytest.param("SOURCE.amount", id="the-source-qualifier-in-another-case"),
    ],
)
def test_field_expression_accepts_an_unqualified_or_source_reference(sql: str) -> None:
    # `source.column` is left alone deliberately: spec.md, Name Resolution
    # grants it to a dataset-scoped metric and says nothing about a field.
    assert _VALIDATE.validate_field_scoping(_orders_field(sql)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["ANSI_SQL", "SNOWFLAKE", "DATABRICKS"])
def test_the_field_scope_check_reads_every_dialect(dialect: str) -> None:
    # Name resolution is the model's rule, not a dialect's, and the reported
    # case (apache/ossie#459) was a vendor dialect expression.
    errors = _VALIDATE.validate_field_scoping(_orders_field("customers.id", dialect))

    assert len(errors) == 1
    assert f"({dialect})" in errors[0] and "'customers'" in errors[0]
    assert isinstance(errors[0], _VALIDATE.ValidationWarning)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "dialect"),
    [
        pytest.param("address.city", "DATABRICKS", id="a-databricks-struct-field"),
        pytest.param("address.city", "BIGQUERY", id="a-bigquery-struct-field"),
        pytest.param("payload.items[0].name", "BIGQUERY", id="a-bigquery-nested-field"),
        pytest.param("address.city", "TRINO", id="a-trino-row-field"),
        pytest.param("items.price", "CLICKHOUSE", id="a-clickhouse-nested-column"),
        pytest.param("customer_name COLLATE public.case_insensitive", "POSTGRES", id="a-collation-schema"),
        pytest.param("db.customers.id", "BIGQUERY", id="a-longer-vendor-path"),
    ],
)
def test_a_vendor_dialect_qualifier_that_names_no_dataset_is_left_alone(sql: str, dialect: str) -> None:
    # An opaque dialect (spec.md, Dialects) parses each of these the way it
    # parses a dataset reference, so the dialect keeps them. The last one is
    # read by its first part, 'db', which names no dataset.
    assert _VALIDATE.validate_field_scoping(_orders_field(sql, dialect)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("sql", ["orders.amount", "ORDERS.amount", "customers.id"])
def test_a_vendor_dialect_qualifier_that_names_a_dataset_is_a_warning(sql: str) -> None:
    # _declared_key reads the YAML name as _sql_ident reads the parsed one, so
    # a case-insensitive dialect still matches ORDERS against orders. A warning,
    # not an error: in an opaque dialect a struct column can share the name.
    errors = _VALIDATE.validate_field_scoping(_orders_field(sql, "BIGQUERY"))

    assert len(errors) == 1 and errors[0].startswith("[Scope] Warning:")
    assert isinstance(errors[0], _VALIDATE.ValidationWarning)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_struct_column_named_like_a_dataset_does_not_fail_the_document() -> None:
    # `customers` here is a STRUCT column of orders' source; the parse cannot
    # tell it from the dataset of that name, so it is only a warning.
    doc = _orders_with(
        fields=[
            {"name": "amount", "expression": _ds_expr("amount")},
            {"name": "customer_name", "expression": _ds_expr("customers.name", "BIGQUERY")},
        ]
    )

    scope = [error for error in _VALIDATE.validate_semantic_model(doc) if error.startswith("[Scope]")]

    assert len(scope) == 1
    assert all(isinstance(error, _VALIDATE.ValidationWarning) for error in scope)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("address.city", id="a-struct-field"),
        pytest.param("ghost.col", id="a-name-that-is-not-a-dataset"),
        pytest.param("db.customers.id", id="a-longer-path"),
    ],
)
def test_the_portable_dialect_reports_a_qualifier_whatever_it_names(sql: str) -> None:
    # OSSIE_SQL_2026 is the dialect this specification defines, and its
    # expression language has no struct or nested access to read these as.
    assert len(_VALIDATE.validate_field_scoping(_orders_field(sql))) == 1


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_an_unqualified_field_reference_is_left_to_validate_field_shadowing() -> None:
    # The unqualified half is a warning about which reading was meant; only the
    # qualified half is this check's.
    doc = _orders_with(
        fields=[
            {"name": "net", "expression": _ds_expr("amount - cost")},
            {"name": "flag", "expression": _ds_expr("net")},
        ]
    )

    assert _VALIDATE.validate_field_scoping(doc) == []
    assert any("is the source column, not the field 'net'" in str(w) for w in _VALIDATE.validate_field_shadowing(doc))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_agg_in_a_portable_field_expression_is_reported_once() -> None:
    # validate_agg_placement reports the call itself, so the names inside it
    # are not reported again. It skips the other dialects, which are read here.
    portable = _orders_field("AGG(customers.spend)")

    assert _VALIDATE.validate_field_scoping(portable) == []
    assert [error for error in _VALIDATE.validate_agg_placement(portable) if "calls AGG" in error]
    assert len(_VALIDATE.validate_field_scoping(_orders_field("AGG(customers.spend)", "ANSI_SQL"))) == 1


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_field_scope_check_leaves_metric_expressions_alone() -> None:
    doc = _orders_with(
        fields=[{"name": "amount", "expression": _ds_expr("amount")}],
        metrics=[{"name": "total", "expression": _ds_expr("SUM(source.amount)")}],
    )
    doc["metrics"] = [{"name": "revenue", "expression": _ds_expr("AGG(orders.total)")}]

    assert _VALIDATE.validate_field_scoping(doc) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_field_expression_that_does_not_parse_is_left_to_the_sql_check() -> None:
    doc = _orders_field("customers.id +")

    assert _VALIDATE.validate_field_scoping(doc) == []
    assert any(error.startswith("[SQL]") for error in _VALIDATE.validate_sql(doc))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_ossie_sql_2026_dialect_entry_is_not_field_scope_checked() -> None:
    # As for a metric: the top-level `sql` is checked, and the opaque
    # OSSIE_SQL_2026 dialect entry beside it is not.
    expression = {
        "sql": "amount",
        "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "customers.id"}],
    }
    doc = _orders_with(fields=[{"name": "flag", "expression": expression}])

    assert _VALIDATE.validate_field_scoping(doc) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_validate_semantic_model_runs_the_field_scope_check() -> None:
    errors = _VALIDATE.validate_semantic_model(_orders_field("customers.id"))

    assert [error for error in errors if error.startswith("[Scope]") and "'customers'" in error]


# Direct tests for iter_expressions(), which validate_sql and
# validate_metric_scoping both walk.


def _iter(data: dict) -> list:
    return list(_VALIDATE.iter_expressions(data))


def _one_field(expression: dict) -> dict:
    return {
        "name": "m",
        "datasets": [{"name": "orders", "fields": [{"name": "amount", "expression": expression}]}],
    }


def test_iter_expressions_yields_top_level_sql_as_ossie_sql_2026() -> None:
    [expr] = _iter(_one_field({"sql": "amount"}))

    assert (expr.kind, expr.dataset_name, expr.name) == ("field", "orders", "amount")
    assert (expr.dialect, expr.text, expr.opaque) == ("OSSIE_SQL_2026", "amount", False)
    assert expr.field_names == frozenset({"AMOUNT"})


def test_iter_expressions_yields_each_dialect_entry() -> None:
    exprs = _iter(
        _one_field(
            {
                "nonportable_dialects": [
                    {"dialect": "SNOWFLAKE", "expression": "amount::number"},
                    {"dialect": "DATABRICKS", "expression": "CAST(amount AS DECIMAL)"},
                ]
            }
        )
    )

    assert [(e.dialect, e.text) for e in exprs] == [
        ("SNOWFLAKE", "amount::number"),
        ("DATABRICKS", "CAST(amount AS DECIMAL)"),
    ]
    assert not any(e.opaque for e in exprs)


def test_iter_expressions_yields_sql_before_dialects_and_marks_an_ossie_sql_2026_entry_opaque() -> None:
    exprs = _iter(
        _one_field(
            {
                "sql": "amount",
                "nonportable_dialects": [
                    {"dialect": "SNOWFLAKE", "expression": "amount::number"},
                    {"dialect": "OSSIE_SQL_2026", "expression": "amount + 0"},
                ],
            }
        )
    )

    assert [(e.dialect, e.text, e.opaque) for e in exprs] == [
        ("OSSIE_SQL_2026", "amount", False),
        ("SNOWFLAKE", "amount::number", False),
        ("OSSIE_SQL_2026", "amount + 0", True),
    ]


def test_iter_expressions_covers_dataset_and_model_metrics_in_order() -> None:
    data = {
        "name": "m",
        "datasets": [
            {
                "name": "orders",
                "fields": [{"name": "Amount", "expression": {"sql": "amount"}}],
                "metrics": [{"name": "total", "expression": {"sql": "SUM(amount)"}}],
            }
        ],
        "metrics": [{"name": "avg_total", "expression": {"sql": "AVG(orders.amount)"}}],
    }

    exprs = _iter(data)

    assert [(e.kind, e.dataset_name, e.name) for e in exprs] == [
        ("field", "orders", "Amount"),
        ("dataset_metric", "orders", "total"),
        ("model_metric", "", "avg_total"),
    ]
    # Dataset members see declared field names; model metrics see none.
    assert exprs[1].field_names == frozenset({"AMOUNT"})
    assert exprs[2].field_names == frozenset()


def test_iter_expressions_yields_empty_text_and_skips_missing_expressions() -> None:
    data = {
        "name": "m",
        "datasets": [
            {
                "name": "orders",
                "fields": [
                    {"name": "blank", "expression": {"sql": ""}},
                    {"name": "no_expression"},
                    {"name": "no_text", "expression": {"nonportable_dialects": [{"dialect": "SNOWFLAKE"}]}},
                ],
            }
        ],
    }

    assert [(e.name, e.dialect, e.text) for e in _iter(data)] == [
        ("blank", "OSSIE_SQL_2026", ""),
    ]


@pytest.mark.parametrize(
    ("kind", "dataset_name", "expected"),
    [
        ("field", "orders", "Field 'orders.x' in model 'm' (SNOWFLAKE)"),
        ("dataset_metric", "orders", "Metric 'orders.x' in model 'm' (SNOWFLAKE)"),
        ("model_metric", "", "Metric 'x' in model 'm' (SNOWFLAKE)"),
    ],
)
def test_expression_context_names_the_declaring_element(kind, dataset_name, expected) -> None:
    expr = _VALIDATE.Expression(
        kind=kind,
        dataset_name=dataset_name,
        name="x",
        dialect="SNOWFLAKE",
        text="x",
        field_names=frozenset(),
    )

    assert expr.context("m") == expected


@pytest.mark.parametrize(
    "source",
    [
        "db.s.orders",
        "SELECT * FROM o",
        '"my.table"',
        {"kind": "table", "identifier": ["orders"]},
        {"kind": "table", "identifier": ["db", "s", "orders"]},
        {"kind": "table", "identifier": ["prod", "sales", "eu.orders"]},
        {"kind": "table", "identifier": ["donn\u00e9es", "my table", '"quoted"']},
        {"kind": "table", "identifier": ["prod", "sales", "eu", "deeper", "orders"]},
    ],
)
def test_schema_accepts_each_source_form(core_schema: dict, source: object) -> None:
    dataset = {**_ORDERS, "source": source}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) == []


@pytest.mark.parametrize(
    "source",
    [
        "",
        42,
        ["db", "s", "orders"],
        {"identifier": ["db", "s", "orders"]},
        {"kind": "table"},
        {"kind": "table", "identifier": "db.s.orders"},
        {"kind": "table", "identifier": []},
        {"kind": "table", "identifier": ["db", ""]},
        {"kind": "table", "identifier": ["db", 2024]},
        {"kind": "table", "identifier": ["db", None]},
        {"kind": "table", "identifier": [{"name": "t", "level": "table"}]},
        {"kind": "table", "identifier": ["db", "t"], "connection": "prod"},
    ],
)
def test_schema_rejects_malformed_sources(core_schema: dict, source: object) -> None:
    dataset = {**_ORDERS, "source": source}

    assert _VALIDATE.validate_schema(_document([dataset], []), core_schema) != []


@pytest.mark.parametrize("kind", ["view", "query", "file", "TABLE"])
def test_schema_rejects_unknown_kinds_by_name(core_schema: dict, kind: str) -> None:
    dataset = {**_ORDERS, "source": {"kind": kind, "identifier": ["db", "t"]}}

    errors = _VALIDATE.validate_schema(_document([dataset], []), core_schema)

    assert any("source -> kind" in e and repr(kind) in e and "'table'" in e for e in errors)


@pytest.mark.parametrize("source", ["SELECT * FROM db.s.orders", '"my.table"', "db..t"])
def test_string_sources_keep_their_meaning_without_diagnostics(core_schema: dict, source: str) -> None:
    dataset = {**_ORDERS, "source": source}

    assert _VALIDATE.validate_document(_document([dataset], []), core_schema) == []


def test_dataset_sources_example_is_valid(core_schema: dict) -> None:
    example = Path(__file__).parents[2] / "examples" / "dataset_sources.yaml"

    assert _VALIDATE.validate_document(yaml.safe_load(example.read_text()), core_schema) == []


# ---------------------------------------------------------------------------
# Issue #279: cross-dialect metric drift and expression purity.
# Diagnostics come from validate_document, which runs the shipped checker.
# ---------------------------------------------------------------------------


def _metric_model(name: str, dialects: list[tuple[str, str]]) -> dict:
    document = _document([_ORDERS], [])
    document["metrics"] = [
        {
            "name": name,
            "expression": {
                "nonportable_dialects": [{"dialect": dialect, "expression": expression} for dialect, expression in dialects]
            },
        }
    ]
    return document


def _warning_text(errors: list) -> list[str]:
    return [error for error in errors if isinstance(error, _VALIDATE.ValidationWarning)]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("left", "right", "fragments"),
    [
        ("SUM(amount)", "AVG(amount)", ["SUM", "AVG"]),
        ("COUNT(amount)", "COUNT(DISTINCT amount)", ["ANSI_SQL=['COUNT']", "SNOWFLAKE=['COUNT|DISTINCT']"]),
        ("SUM(amount)", "SUM(price)", ["amount", "price"]),
        ("SUM(amount) * 1.08", "SUM(amount) * 1.18", ["1.08", "1.18"]),
        ("SUM(amount) * (1.08)", "SUM(amount) * (1.18)", ["1.08", "1.18"]),
        ("SUM(amount) * -1.08", "SUM(amount) * -1.18", ["-1.08", "-1.18"]),
        ("SUM(amount) * -1.08", "SUM(amount) * 1.08", ["-1.08"]),
        (
            "SUM(CASE WHEN region = 'EU' THEN amount ELSE 0 END)",
            "SUM(CASE WHEN region = 'US' THEN amount ELSE 0 END)",
            ["EU", "US"],
        ),
        (
            "SUM(CASE WHEN amt > 100 THEN amt ELSE 0 END)",
            "SUM(CASE WHEN amt >= 100 THEN amt ELSE 0 END)",
            ["GT(amt,100)", "GTE(amt,100)"],
        ),
        (
            "SUM(CASE WHEN status IN (1, 2) THEN amt ELSE 0 END)",
            "SUM(CASE WHEN status NOT IN (1, 2) THEN amt ELSE 0 END)",
            ["ANSI_SQL=['IN(status,[1,2])']", "SNOWFLAKE=['NOT(IN(status,[1,2]))']"],
        ),
        (
            "SUM(CASE WHEN col IS NULL THEN amt ELSE 0 END)",
            "SUM(CASE WHEN col IS NOT NULL THEN amt ELSE 0 END)",
            ["ANSI_SQL=['IS(col,null)']", "SNOWFLAKE=['NOT(IS(col,null))']"],
        ),
        (
            "SUM(CASE WHEN col BETWEEN 1 AND 10 THEN amt ELSE 0 END)",
            "SUM(CASE WHEN col NOT BETWEEN 1 AND 10 THEN amt ELSE 0 END)",
            ["ANSI_SQL=['BETWEEN(col,1,10)']", "SNOWFLAKE=['NOT(BETWEEN(col,1,10))']"],
        ),
        (
            "SUM(CASE WHEN col LIKE '%foo%' THEN amt ELSE 0 END)",
            "SUM(CASE WHEN col NOT LIKE '%foo%' THEN amt ELSE 0 END)",
            ["ANSI_SQL=[\"LIKE(col,'%foo%')\"]", "SNOWFLAKE=[\"NOT(LIKE(col,'%foo%'))\"]"],
        ),
        (
            "SUM(CASE WHEN col ILIKE '%foo%' THEN amt ELSE 0 END)",
            "SUM(CASE WHEN col NOT ILIKE '%foo%' THEN amt ELSE 0 END)",
            ["ANSI_SQL=[\"ILIKE(col,'%foo%')\"]", "SNOWFLAKE=[\"NOT(ILIKE(col,'%foo%'))\"]"],
        ),
        (
            "SUM(CASE WHEN other IS DISTINCT FROM col THEN amt ELSE 0 END)",
            "SUM(CASE WHEN other IS NOT DISTINCT FROM col THEN amt ELSE 0 END)",
            ["NULLSAFENEQ(col,other)", "NULLSAFEEQ(col,other)"],
        ),
        (
            "SUM(amount) * 12345678901234567890123",
            "SUM(amount) * 12345678901234567890124",
            ["12345678901234567890123", "12345678901234567890124"],
        ),
        (
            "SUM(amount) * 1e309",
            "SUM(amount) * 1e310",
            ["1E+309", "1E+310"],
        ),
        (
            "SUM(amount) * 1e1000000",
            "SUM(amount) * 1e1000001",
            ["1E+1000000", "1E+1000001"],
        ),
        (
            "SUM(amount) * 1234567890123456789012345678901",
            "SUM(amount) * 1234567890123456789012345678902",
            ["1234567890123456789012345678901", "1234567890123456789012345678902"],
        ),
        ("SUM(orders.amount)", "SUM(returns.amount)", ["orders.amount", "returns.amount"]),
        # A filter that tests a column as a boolean, with no comparison to read.
        (
            "SUM(amount) FILTER (WHERE is_active)",
            "SUM(amount) FILTER (WHERE NOT is_active)",
            ["ANSI_SQL=['EQ(is_active,1)']", "SNOWFLAKE=['NOT(EQ(is_active,1))']"],
        ),
        (
            "SUM(CASE WHEN is_active THEN amount END)",
            "SUM(CASE WHEN NOT is_active THEN amount END)",
            ["ANSI_SQL=['EQ(is_active,1)']", "SNOWFLAKE=['NOT(EQ(is_active,1))']"],
        ),
        # The test may be something other than a bare column.
        (
            "SUM(amount) FILTER (WHERE COALESCE(is_active, FALSE))",
            "SUM(amount) FILTER (WHERE NOT COALESCE(is_active, FALSE))",
            ["ANSI_SQL=['EQ(coalesce(is_active, false),1)']", "SNOWFLAKE=['NOT(EQ(coalesce(is_active, false),1))']"],
        ),
        (
            "SUM(CASE WHEN is_active AND STARTSWITH(status, prefix) THEN amount END)",
            "SUM(CASE WHEN is_active AND NOT STARTSWITH(status, prefix) THEN amount END)",
            [
                "ANSI_SQL=['EQ(is_active,1)', 'EQ(starts_with(status, prefix),1)']",
                "SNOWFLAKE=['EQ(is_active,1)', 'NOT(EQ(starts_with(status, prefix),1))']",
            ],
        ),
        # A simple CASE compares its operand to each WHEN value.
        (
            "SUM(CASE region WHEN 'EU' THEN amount END)",
            "SUM(CASE region WHEN 'US' THEN amount END)",
            ["EQ(region,'EU')", "EQ(region,'US')"],
        ),
        (
            "SUM(CASE is_active WHEN TRUE THEN amount END)",
            "SUM(CASE is_active WHEN FALSE THEN amount END)",
            ["ANSI_SQL=['EQ(is_active,1)']", "SNOWFLAKE=['EQ(is_active,0)']"],
        ),
        # So does a DECODE.
        (
            "SUM(DECODE(region, 'EU', amount))",
            "SUM(DECODE(region, 'US', amount))",
            ["EQ(region,'EU')", "EQ(region,'US')"],
        ),
        # A DECODE matches NULL to NULL, which a simple CASE does not.
        (
            "SUM(DECODE(region, NULL, amount))",
            "SUM(CASE region WHEN NULL THEN amount END)",
            ["IS(region,null)", "EQ(region,null)"],
        ),
        (
            "SUM(DECODE(region, home_region, amount))",
            "SUM(CASE region WHEN home_region THEN amount END)",
            ["ANSI_SQL=['NULLSAFEEQ(home_region,region)']", "SNOWFLAKE=['EQ(home_region,region)']"],
        ),
        # A TRY_CAST may give NULL, so it is not read as the literal it holds.
        (
            "SUM(CASE code WHEN TRY_CAST('7' AS INT) THEN amount END)",
            "SUM(DECODE(code, TRY_CAST('7' AS INT), amount))",
            ["ANSI_SQL=[\"EQ(code,try_cast('7' as int))\"]", "SNOWFLAKE=[\"NULLSAFEEQ(code,try_cast('7' as int))\"]"],
        ),
        # A null-safe comparison against a literal is the plain one only where
        # both drop a NULL: not under NOT, and not as IS DISTINCT FROM.
        (
            "SUM(amount) FILTER (WHERE NOT (region IS NOT DISTINCT FROM 'EU'))",
            "SUM(amount) FILTER (WHERE NOT region = 'EU')",
            ["ANSI_SQL=[\"NOT(NULLSAFEEQ(region,'EU'))\"]", "SNOWFLAKE=[\"NOT(EQ(region,'EU'))\"]"],
        ),
        (
            "SUM(amount) FILTER (WHERE region IS DISTINCT FROM 'EU')",
            "SUM(amount) FILTER (WHERE region <> 'EU')",
            ["ANSI_SQL=[\"NULLSAFENEQ(region,'EU')\"]", "SNOWFLAKE=[\"NEQ(region,'EU')\"]"],
        ),
        # Nor under a NOT above a connective, where the row with a NULL region
        # is kept by one side only ...
        (
            "SUM(amount) FILTER (WHERE NOT (region IS NOT DISTINCT FROM 'EU' OR is_active))",
            "SUM(amount) FILTER (WHERE NOT (region = 'EU' OR is_active))",
            ["ANSI_SQL=['EQ(is_active,1)', \"NULLSAFEEQ(region,'EU')\"]", "SNOWFLAKE=['EQ(is_active,1)', \"EQ(region,'EU')\"]"],
        ),
        (
            "SUM(CASE WHEN NOT (region IS NOT DISTINCT FROM 'EU' AND is_active) THEN amount END)",
            "SUM(CASE WHEN NOT (region = 'EU' AND is_active) THEN amount END)",
            ["ANSI_SQL=['EQ(is_active,1)', \"NULLSAFEEQ(region,'EU')\"]", "SNOWFLAKE=['EQ(is_active,1)', \"EQ(region,'EU')\"]"],
        ),
        # ... nor as a value, where one side is FALSE and the other NULL: in a
        # call, as a result of a CASE, IF or DECODE, or as the whole expression.
        (
            "COUNT(region IS NOT DISTINCT FROM 'EU')",
            "COUNT(region = 'EU')",
            ["ANSI_SQL=[\"NULLSAFEEQ(region,'EU')\"]", "SNOWFLAKE=[\"EQ(region,'EU')\"]"],
        ),
        (
            "SUM(amount) FILTER (WHERE COALESCE(region IS NOT DISTINCT FROM 'EU', TRUE))",
            "SUM(amount) FILTER (WHERE COALESCE(region = 'EU', TRUE))",
            ["ANSI_SQL=[\"NULLSAFEEQ(region,'EU')\"]", "SNOWFLAKE=[\"EQ(region,'EU')\"]"],
        ),
        (
            "MAX(CASE WHEN is_active THEN region IS NOT DISTINCT FROM 'EU' END)",
            "MAX(CASE WHEN is_active THEN region = 'EU' END)",
            ["ANSI_SQL=['EQ(is_active,1)', \"NULLSAFEEQ(region,'EU')\"]", "SNOWFLAKE=['EQ(is_active,1)', \"EQ(region,'EU')\"]"],
        ),
        (
            "MAX(CASE WHEN is_active THEN TRUE ELSE region = 'EU' END)",
            "MAX(IFF(is_active, TRUE, EQUAL_NULL(region, 'EU')))",
            ["ANSI_SQL=['EQ(is_active,1)', \"EQ(region,'EU')\"]", "SNOWFLAKE=['EQ(is_active,1)', \"NULLSAFEEQ(region,'EU')\"]"],
        ),
        (
            "MAX(CASE WHEN is_active THEN region = 'EU' END)",
            "MAX(DECODE(TRUE, is_active, EQUAL_NULL(region, 'EU')))",
            ["ANSI_SQL=['EQ(is_active,1)', \"EQ(region,'EU')\"]", "SNOWFLAKE=['EQ(is_active,1)', \"NULLSAFEEQ(region,'EU')\"]"],
        ),
        (
            "MAX(region) IS NOT DISTINCT FROM 'EU'",
            "MAX(region) = 'EU'",
            ["ANSI_SQL=[\"NULLSAFEEQ(max(region),'EU')\"]", "SNOWFLAKE=[\"EQ(max(region),'EU')\"]"],
        ),
        # The value a simple CASE or a DECODE compares to its operand is one too.
        (
            "SUM(CASE is_active WHEN region IS NOT DISTINCT FROM 'EU' THEN amount END)",
            "SUM(CASE is_active WHEN region = 'EU' THEN amount END)",
            ["\"NULLSAFEEQ(region,'EU')\"], SNOWFLAKE=", "\"EQ(region,'EU')\"])"],
        ),
        (
            "SUM(CASE is_active WHEN region = 'EU' THEN amount END)",
            "SUM(DECODE(is_active, EQUAL_NULL(region, 'EU'), amount))",
            ["\"EQ(region,'EU')\"], SNOWFLAKE=", "\"NULLSAFEEQ(region,'EU')\"])"],
        ),
        # Unquoting a column in a call keeps its qualifier.
        (
            "SUM(amount) FILTER (WHERE STARTSWITH(orders.status, 'A'))",
            'SUM(amount) FILTER (WHERE STARTSWITH("RETURNS"."STATUS", \'A\'))',
            ["ANSI_SQL=[\"EQ(starts_with(orders.status, 'a'),1)\"]", "SNOWFLAKE=[\"EQ(starts_with(returns.status, 'a'),1)\"]"],
        ),
        # sqlglot's default dialect writes TO_CHAR without its format, so the
        # call is spelled out with it, however deep it sits.
        (
            "SUM(amount) FILTER (WHERE TO_CHAR(d, 'YYYY') = '2024')",
            "SUM(amount) FILTER (WHERE TO_CHAR(d, 'MM') = '2024')",
            ["ANSI_SQL=[\"EQ(tochar(d, format='yyyy'),'2024')\"]", "SNOWFLAKE=[\"EQ(tochar(d, format='mm'),'2024')\"]"],
        ),
        (
            "SUM(amount) FILTER (WHERE UPPER(TO_CHAR(d, 'MON')) = 'JAN')",
            "SUM(amount) FILTER (WHERE UPPER(TO_CHAR(d, 'DY')) = 'JAN')",
            ["upper(tochar(d, format='mon'))", "upper(tochar(d, format='dy'))"],
        ),
        # Only DECODE(TRUE, ...) is a searched CASE.
        (
            "SUM(DECODE(TRUE, is_active = 1, amount))",
            "SUM(DECODE(FALSE, is_active = 1, amount))",
            ["ANSI_SQL=['EQ(is_active,1)']", "SNOWFLAKE=['EQ(is_active = 1,0)', 'EQ(is_active,1)']"],
        ),
        (
            "SUM(CASE WHEN orders.region = 'EU' THEN orders.amount ELSE 0 END)",
            "SUM(CASE WHEN returns.region = 'EU' THEN orders.amount ELSE 0 END)",
            ["EQ(orders.region,'EU')", "EQ(returns.region,'EU')"],
        ),
    ],
)
def test_metric_dialect_drift_is_reported(core_schema, offline, left, right, fragments):
    # Two parseable dialects of one metric must not silently disagree.
    errors = _VALIDATE.validate_document(
        _metric_model("revenue", [("ANSI_SQL", left), ("SNOWFLAKE", right)]),
        core_schema,
    )

    warnings = _warning_text(errors)
    assert any("revenue" in warning and all(fragment in warning for fragment in fragments) for warning in warnings)
    assert [error for error in errors if not isinstance(error, _VALIDATE.ValidationWarning)] == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("dialect", "expression", "call"),
    [
        ("ANSI_SQL", "NOW()", "NOW"),
        ("DATABRICKS", "NOW()", "NOW"),
        ("ANSI_SQL", "CURRENT_DATE", "NOW"),
        ("ANSI_SQL", "CURRENT_DATE()", "NOW"),
        ("ANSI_SQL", "CURRENT_TIME", "NOW"),
        ("ANSI_SQL", "CURRENT_TIME()", "NOW"),
        ("ANSI_SQL", "RANDOM()", "RANDOM"),
        ("ANSI_SQL", "pg_read_file('/etc/passwd')", "pg_read_file"),
        ("DUCKDB", "SUM(amount) * epoch(get_current_timestamp())", "NOW"),
        ("DUCKDB", "transaction_timestamp()", "NOW"),
        ("DUCKDB", "COUNT(gen_random_uuid())", "UUID"),
        ("DUCKDB", "COUNT(uuidv7())", "UUID"),
        ("DUCKDB", "SUM(amount) + (SELECT len(content) FROM read_text('/etc/passwd'))", "read_text"),
        ("DUCKDB", "SUM(length(read_blob('/etc/passwd')))", "read_blob"),
    ],
)
def test_impure_metric_call_is_reported_and_not_executed(core_schema, offline, monkeypatch, dialect, expression, call):
    def executed(*args, **kwargs):
        raise AssertionError(f"metric SQL must not be executed: {args!r}")

    monkeypatch.setattr("subprocess.Popen", executed)
    monkeypatch.setattr("subprocess.run", executed)

    errors = _VALIDATE.validate_document(
        _metric_model("revenue", [(dialect, expression)]),
        core_schema,
    )

    assert [error for error in errors if not isinstance(error, _VALIDATE.ValidationWarning)] == []
    assert any("revenue" in warning and call in warning for warning in _warning_text(errors))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "dialects",
    [
        [
            ("ANSI_SQL", "AVG(COALESCE(price, 0))"),
            ("SNOWFLAKE", "AVG(NVL(price, 0))"),
        ],
        [
            ("ANSI_SQL", "SUM(CASE WHEN s = 1 THEN amt ELSE 0 END)"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE s = 1)"),
        ],
        [
            ("ANSI_SQL", "SUM(CASE WHEN s = 1 THEN amt ELSE 0 END)"),
            ("BIGQUERY", "SUM(IF(s = 1, amt, 0))"),
        ],
        [
            ("ANSI_SQL", "is_active = TRUE"),
            ("SNOWFLAKE", "is_active = 1"),
        ],
        [
            # A tested column is the comparison it stands for, in every spelling
            # of the filter.
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE is_active)"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE is_active = TRUE)"),
            ("DATABRICKS", "SUM(CASE WHEN is_active THEN amt END)"),
            ("BIGQUERY", "SUM(IF(is_active = TRUE, amt, NULL))"),
            ("POSTGRES", "SUM(CASE is_active WHEN TRUE THEN amt END)"),
        ],
        [
            # So is any other test.
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE STARTSWITH(status, 'A'))"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE STARTSWITH(status, 'A') = TRUE)"),
            ("DATABRICKS", "SUM(CASE WHEN STARTSWITH(status, 'A') THEN amt END)"),
            ("BIGQUERY", "SUM(IF(STARTS_WITH(status, 'A'), amt, NULL))"),
            ("REDSHIFT", "SUM(DECODE(TRUE, STARTSWITH(status, 'A'), amt))"),
        ],
        [
            # A test that holds a condition of its own is read as that
            # condition, and a literal is not a test.
            ("ANSI_SQL", "SUM(CASE WHEN region = 'EU' THEN amt ELSE 0 END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN COALESCE(region = 'EU', FALSE) THEN amt WHEN TRUE THEN 0 END)"),
        ],
        [
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE region = 'EU' AND is_active)"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE DECODE(region, 'EU', TRUE, FALSE) AND IFF(is_active, TRUE, FALSE))"),
        ],
        [
            # A simple CASE is the comparison it spells out.
            ("ANSI_SQL", "SUM(CASE region WHEN 'EU' THEN amt END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN region = 'EU' THEN amt END)"),
        ],
        [
            ("ANSI_SQL", "SUM(CASE status WHEN 1 THEN amt WHEN 2 THEN 0 END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN status = 1 THEN amt WHEN status = 2 THEN 0 END)"),
        ],
        [
            # Its WHEN value is compared to the operand, not tested as a boolean.
            ("ANSI_SQL", "SUM(CASE region WHEN home_region THEN amt END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN home_region = region THEN amt END)"),
        ],
        [
            # An IF used as the operand is still a condition.
            ("ANSI_SQL", "SUM(CASE IF(is_active, 1, 0) WHEN 1 THEN amt END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN IF(is_active, 1, 0) = 1 THEN amt END)"),
        ],
        [
            # A DECODE over literal search values is the simple CASE it abbreviates.
            ("ANSI_SQL", "SUM(CASE region WHEN 'EU' THEN amt WHEN 'US' THEN 0 ELSE 1 END)"),
            ("SNOWFLAKE", "SUM(DECODE(region, 'EU', amt, 'US', 0, 1))"),
            ("REDSHIFT", "SUM(CASE WHEN region = 'EU' THEN amt WHEN region = 'US' THEN 0 ELSE 1 END)"),
        ],
        [
            # Its NULL search value is IS NULL.
            ("ANSI_SQL", "SUM(CASE WHEN region IS NULL THEN amt END)"),
            ("SNOWFLAKE", "SUM(DECODE(region, NULL, amt))"),
            ("REDSHIFT", "SUM(DECODE(region, (NULL), amt))"),
        ],
        [
            # Any other search value is compared null-safe, which has three
            # more spellings and no operand order.
            ("ANSI_SQL", "SUM(CASE WHEN region IS NOT DISTINCT FROM home_region THEN amt END)"),
            ("REDSHIFT", "SUM(DECODE(home_region, region, amt))"),
            ("DATABRICKS", "SUM(CASE WHEN home_region <=> region THEN amt END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN EQUAL_NULL(region, home_region) THEN amt END)"),
        ],
        [
            # A search value written as a CAST of a literal is that literal.
            ("ANSI_SQL", "SUM(CASE order_date WHEN DATE '2024-01-01' THEN amt END)"),
            ("SNOWFLAKE", "SUM(DECODE(order_date, DATE '2024-01-01', amt))"),
            ("REDSHIFT", "SUM(DECODE(order_date, '2024-01-01'::DATE, amt))"),
            ("DATABRICKS", "SUM(CASE WHEN order_date <=> DATE '2024-01-01' THEN amt END)"),
        ],
        [
            # A null-safe comparison against a literal other than NULL keeps
            # the rows the plain one keeps, as a DECODE over that literal does.
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE region IS NOT DISTINCT FROM 'EU')"),
            ("DATABRICKS", "SUM(CASE WHEN 'EU' <=> region THEN amt END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN EQUAL_NULL(region, 'EU') THEN amt END)"),
            ("REDSHIFT", "SUM(DECODE(region, 'EU', amt))"),
            ("POSTGRES", "SUM(amt) FILTER (WHERE region = 'EU')"),
        ],
        [
            # So it does under AND and OR, which leave a filter's condition a
            # condition, and as a search value of DECODE(TRUE, ...).
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE (region IS NOT DISTINCT FROM 'EU' AND is_active) OR status = 'A')"),
            ("DATABRICKS", "SUM(CASE WHEN (is_active AND region <=> 'EU') OR status = 'A' THEN amt END)"),
            ("SNOWFLAKE", "SUM(DECODE(TRUE, (EQUAL_NULL(region, 'EU') AND is_active) OR status = 'A', amt))"),
            ("POSTGRES", "SUM(amt) FILTER (WHERE (region = 'EU' AND is_active) OR status = 'A')"),
        ],
        [
            # Against NULL it is IS NULL ...
            ("ANSI_SQL", "SUM(CASE WHEN region IS NULL THEN amt END)"),
            ("DATABRICKS", "SUM(CASE WHEN region <=> NULL THEN amt END)"),
            ("SNOWFLAKE", "SUM(CASE WHEN EQUAL_NULL(region, NULL) THEN amt END)"),
            ("REDSHIFT", "SUM(DECODE(region, CAST(NULL AS VARCHAR), amt))"),
        ],
        [
            # ... as a value too ...
            ("ANSI_SQL", "MAX(region) IS NOT DISTINCT FROM NULL"),
            ("DATABRICKS", "MAX(region) <=> NULL"),
            ("SNOWFLAKE", "MAX(region) IS NULL"),
        ],
        [
            # ... and IS NOT NULL when negated, however it is spelled.
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE region IS NOT NULL)"),
            ("POSTGRES", "SUM(amt) FILTER (WHERE region IS DISTINCT FROM NULL)"),
            ("DATABRICKS", "SUM(amt) FILTER (WHERE NOT (region <=> NULL))"),
        ],
        [
            # A column quoted in a call is the column, as it is on its own.
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE STARTSWITH(status, 'A'))"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE STARTSWITH(\"STATUS\", 'A'))"),
            ("DATABRICKS", "SUM(amt) FILTER (WHERE STARTSWITH(`Status`, 'A'))"),
        ],
        [
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE LOWER(status) = 'eu')"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE LOWER(\"STATUS\") = 'eu')"),
        ],
        [
            # DECODE(TRUE, ...) is a searched CASE.
            ("ANSI_SQL", "SUM(CASE WHEN region = 'EU' THEN amt ELSE 0 END)"),
            ("SNOWFLAKE", "SUM(DECODE(TRUE, region = 'EU', amt, 0))"),
        ],
        [
            ("ANSI_SQL", "amt > 100"),
            ("SNOWFLAKE", "100 < amt"),
        ],
        [
            ("ANSI_SQL", "amt > -1"),
            ("SNOWFLAKE", "amt > -1.0"),
            ("DATABRICKS", "amt > -(1)"),
            ("BIGQUERY", "-1 < amt"),
        ],
        [
            ("ANSI_SQL", "a < b"),
            ("SNOWFLAKE", "b > a"),
        ],
        [
            ("ANSI_SQL", "a = b"),
            ("SNOWFLAKE", "b = a"),
        ],
        [
            ("ANSI_SQL", "5 < CAST(x AS INT)"),
            ("SNOWFLAKE", "CAST(x AS INT) > 5"),
        ],
        [
            ("ANSI_SQL", "status IN (1, 2)"),
            ("SNOWFLAKE", "status IN (2, 1)"),
        ],
        [
            # Spelled out, a call the default dialect cannot write whole still
            # has one key wherever it parses to the same tree.
            ("ANSI_SQL", "SUM(amt) FILTER (WHERE TO_CHAR(d, 'YYYY') = '2024')"),
            ("SNOWFLAKE", "SUM(amt) FILTER (WHERE '2024' = TO_VARCHAR(\"D\", 'YYYY'))"),
            ("DATABRICKS", "SUM(amt) FILTER (WHERE TO_CHAR(d, 'YYYY') = '2024')"),
            ("BIGQUERY", "SUM(amt) FILTER (WHERE TO_CHAR(d, 'YYYY') = '2024')"),
        ],
        [
            # The default parser reads `day` as a column; it is the date unit.
            ("ANSI_SQL", "AVG(DATEDIFF(day, orders.opened_at, orders.closed_at))"),
            ("SNOWFLAKE", "AVG(DATEDIFF(day, orders.opened_at, orders.closed_at))"),
            ("REDSHIFT", "AVG(DATEDIFF(day, orders.opened_at, orders.closed_at))"),
        ],
    ],
)
def test_equivalent_spellings_are_not_reported_as_drift(core_schema, offline, dialects):
    errors = _VALIDATE.validate_document(_metric_model("revenue", dialects), core_schema)

    assert not any(isinstance(error, _VALIDATE.ValidationWarning) and "[Drift]" in error for error in errors)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_known_blind_spot_and_vs_or(core_schema, offline):
    # AND versus OR over the same comparisons is a documented heuristic blind
    # spot: _expression_signature collects predicates as an unordered set without
    # modeling the boolean connective tree.
    errors = _VALIDATE.validate_document(
        _metric_model(
            "revenue",
            [("ANSI_SQL", "a = 1 AND b = 2"), ("SNOWFLAKE", "a = 1 OR b = 2")],
        ),
        core_schema,
    )

    warnings = _warning_text(errors)
    assert not any("revenue" in w and "filter predicates" in w for w in warnings)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_known_blind_spot_not_above_a_test_that_holds_a_condition(core_schema, offline):
    # Such a test is read as the comparison it holds, and that comparison does
    # not see a NOT above the test.
    errors = _VALIDATE.validate_document(
        _metric_model(
            "revenue",
            [
                ("ANSI_SQL", "SUM(amt) FILTER (WHERE COALESCE(region = 'EU', FALSE))"),
                ("SNOWFLAKE", "SUM(amt) FILTER (WHERE NOT COALESCE(region = 'EU', FALSE))"),
            ],
        ),
        core_schema,
    )

    warnings = _warning_text(errors)
    assert not any("revenue" in w and "filter predicates" in w for w in warnings)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", ["SUM(amount)", "SUM(amount) * 1e1000000"])
def test_single_dialect_metric_has_no_drift(core_schema, offline, expression):
    errors = _VALIDATE.validate_document(
        _metric_model("revenue", [("ANSI_SQL", expression)]),
        core_schema,
    )

    assert not any(isinstance(error, _VALIDATE.ValidationWarning) and "[Drift]" in error for error in errors)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_same_named_metrics_are_not_compared_as_dialects(core_schema, offline):
    # Two metrics that share a name are a [Unique] error, not one metric whose
    # dialects disagree.
    doc = _document([_ORDERS], [])
    doc["metrics"] = [
        {"name": "revenue", "expression": {"sql": "SUM(amount)"}},
        {"name": "revenue", "expression": {"sql": "AVG(amount)"}},
    ]

    errors = _VALIDATE.validate_document(doc, core_schema)

    assert any(error.startswith("[Unique]") for error in errors)
    assert not any("[Drift]" in warning for warning in _warning_text(errors))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_dataset_metric_source_column_and_field_are_not_the_same_column(core_schema, offline):
    # In a dataset metric, `source.amount` is the raw column and `amount` the
    # declared field, which can be defined differently.
    orders = copy.deepcopy(_ORDERS)
    orders["fields"].append(_field("amount", "amount_cents / 100"))
    orders["metrics"] = [
        {
            "name": "revenue",
            "expression": {
                "nonportable_dialects": [
                    {"dialect": "ANSI_SQL", "expression": "SUM(amount)"},
                    {"dialect": "SNOWFLAKE", "expression": "SUM(source.amount)"},
                ]
            },
        }
    ]

    errors = _VALIDATE.validate_document(_document([orders], []), core_schema)

    assert any(
        "[Drift]" in warning and "'orders.revenue'" in warning and "source.amount" in warning for warning in _warning_text(errors)
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_unparsed_dialect_is_skipped_without_warning(core_schema, offline):
    # MDX is not parsed by sqlglot. It should not raise, drift, or purity-warn.
    errors = _VALIDATE.validate_document(
        _metric_model("revenue", [("ANSI_SQL", "SUM(amount)"), ("MDX", "[Measures].[Total]")]),
        core_schema,
    )

    warnings = _warning_text(errors)
    assert not any("revenue" in warning and ("[Drift]" in warning or "[Purity]" in warning) for warning in warnings)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_cli_exits_zero_when_document_has_drift_only(run_validator):
    document = _metric_model("revenue", [("ANSI_SQL", "SUM(amount)"), ("SNOWFLAKE", "AVG(amount)")])

    exit_code, output = run_validator(document)

    assert exit_code == 0
    assert "[Drift]" in output
    assert "revenue" in output
    assert "SUM" in output and "AVG" in output
    assert "Validation PASSED" in output
    assert "Validation FAILED" not in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_metric_portable_sql_and_dialect_drift_is_reported(core_schema, offline):
    doc = _document([_ORDERS], [])
    doc["metrics"] = [
        {
            "name": "revenue",
            "expression": {
                "sql": "SUM(amount)",
                "nonportable_dialects": [{"dialect": "SNOWFLAKE", "expression": "AVG(amount)"}],
            },
        }
    ]

    errors = _VALIDATE.validate_document(doc, core_schema)

    warnings = _warning_text(errors)
    assert any("revenue" in w and "SUM" in w and "AVG" in w for w in warnings)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_metric_portable_sql_purity_is_reported(core_schema, offline):
    doc = _document([_ORDERS], [])
    doc["metrics"] = [
        {
            "name": "now_metric",
            "expression": {"sql": "NOW()"},
        }
    ]

    errors = _VALIDATE.validate_document(doc, core_schema)

    warnings = _warning_text(errors)
    assert any("now_metric" in w and "NOW" in w for w in warnings)


# --- field references (core-spec/spec.md "Name Resolution") ---


def _field_reference_findings(document: dict) -> list[str]:
    """Return the two Name Resolution checks together, in the order validate_document runs them."""
    return _VALIDATE.validate_metric_references(document) + _VALIDATE.validate_field_shadowing(document)


def _metric(name: str, expression: str, dialect: str = "ANSI_SQL") -> dict:
    """Build a metric carrying its expression the way a field does."""
    return _field(name, expression, dialect)


def _renamed_model(**overrides) -> dict:
    document = {
        "version": "0.3.0.dev0",
        "name": "m",
        "datasets": [
            {
                "name": "orders",
                "source": "db.s.orders",
                "primary_key": ["order_id"],
                "fields": [
                    _field("order_id", "o_orderkey"),
                    _field("customer_id", "o_custkey"),
                    _field("total_usd", "total_cents / 100.0"),
                ],
            },
            {
                "name": "customers",
                "source": "db.s.customers",
                "primary_key": ["id"],
                "unique_keys": [["email"]],
                "fields": [_field("id", "c_custkey"), _field("email", "c_email")],
            },
        ],
        "relationships": [
            {
                "name": "orders_to_customers",
                "from": "orders",
                "to": "customers",
                "from_columns": ["customer_id"],
                "to_columns": ["id"],
            },
        ],
        "metrics": [
            _metric("total_revenue", "SUM(orders.total_usd)"),
        ],
    }
    document.update(overrides)
    return document


def test_accepts_metrics_and_fields_that_name_declared_fields() -> None:
    assert _field_reference_findings(_renamed_model()) == []


def test_field_reference_findings_are_warnings_for_now() -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(total_usd)"
    document["datasets"][0]["fields"].append(_field("total", "total_usd"))
    findings = _field_reference_findings(document)
    assert len(findings) == 2
    assert all(isinstance(f, _VALIDATE.ValidationWarning) for f in findings)


def test_warns_on_metric_that_references_a_source_column() -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(orders.o_totalprice)"
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "'orders.o_totalprice' is not a declared field of dataset 'orders'" in errors[0]


def _model_metric_over_order_revenue(expression: str, dialect: str = "OSSIE_SQL_2026") -> dict:
    """Build the renamed model with metrics over orders.order_revenue.

    It has a dataset-scoped metric orders.order_revenue and a model-scoped
    metric whose expression and dialect are given. AGG is defined for
    OSSIE_SQL_2026, so that is the default.
    """
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [_metric("order_revenue", "SUM(total_usd)")]
    document["metrics"] = [_metric("total_revenue", expression, dialect)]
    return document


def test_accepts_agg_of_a_dataset_scoped_metric() -> None:
    document = _model_metric_over_order_revenue("AGG(orders.order_revenue) / COUNT(DISTINCT customers.id)")
    assert _field_reference_findings(document) == []


def test_warns_on_a_bare_dataset_scoped_metric_reference() -> None:
    # A bare metric reference is the existing "names another metric" finding, so
    # it stays a warning, with a hint toward AGG.
    errors = _field_reference_findings(_model_metric_over_order_revenue("orders.order_revenue"))
    assert len(errors) == 1
    assert isinstance(errors[0], _VALIDATE.ValidationWarning)
    assert ("'orders.order_revenue' names a dataset-scoped metric; write AGG(orders.order_revenue) to evaluate it") in errors[0]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("AGG(orders.total_usd)", "names a field, and fields are never measures"),
        ("AGG(total_revenue)", "names the model-scoped metric 'total_revenue'"),
        ("AGG(order_revenue)", "AGG(order_revenue) is not qualified"),
        ("AGG(orders.order_revenue + 1)", "AGG(orders.order_revenue + 1): AGG takes a single"),
        ("AGG(orders.missing)", "'missing' is not a dataset-scoped metric of dataset 'orders'"),
        ("AGG(shipments.revenue)", "references unknown dataset 'shipments'"),
        (
            "AGG(orders.order_revenue) FILTER (WHERE orders.customer_id = 1)",
            "has a FILTER (WHERE ...) clause; AGG does not take one",
        ),
        ("AGG(orders.order_revenue) OVER ()", "has an OVER clause; AGG does not take one"),
        ("(AGG(orders.order_revenue)) OVER ()", "has an OVER clause; AGG does not take one"),
        (
            "AGG(orders.order_revenue) OVER (PARTITION BY orders.customer_id)",
            "has an OVER clause; AGG does not take one",
        ),
        ("AGG(orders.order_revenue) IGNORE NULLS", "has an IGNORE NULLS clause; AGG does not take one"),
        # sqlglot parses a null treatment inside the parentheses as one after them.
        ("AGG(orders.order_revenue IGNORE NULLS)", "has an IGNORE NULLS clause; AGG does not take one"),
        ("AGG(orders.order_revenue) RESPECT NULLS", "has a RESPECT NULLS clause; AGG does not take one"),
        (
            "AGG(orders.order_revenue) WITHIN GROUP (ORDER BY orders.customer_id)",
            "has a WITHIN GROUP (ORDER BY ...) clause; AGG does not take one",
        ),
    ],
)
def test_rejects_an_invalid_agg_call(expression: str, expected: str) -> None:
    # A misused AGG call is an error, unlike the other reference findings: no
    # model written before AGG was allowed can contain one.
    errors = _field_reference_findings(_model_metric_over_order_revenue(expression))
    assert len(errors) == 1, errors
    assert expected in errors[0]
    assert errors[0].startswith("[Reference] Metric 'total_revenue'")
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)


def test_rejects_agg_of_a_quoted_metric_that_does_not_match() -> None:
    errors = _field_reference_findings(_model_metric_over_order_revenue('AGG(orders."order_revenue")'))
    assert len(errors) == 1, errors
    assert "'\"order_revenue\"' is not a dataset-scoped metric of dataset 'orders'" in errors[0]
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)


def test_accepts_agg_of_a_quoted_metric_in_normalized_form() -> None:
    assert _field_reference_findings(_model_metric_over_order_revenue('AGG(orders."ORDER_REVENUE")')) == []
    assert _field_reference_findings(_model_metric_over_order_revenue("AGG(ORDERS.order_revenue)")) == []


def test_rejects_agg_of_quoted_lowercase_total() -> None:
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [_metric("total", "SUM(total_usd)")]
    document["metrics"] = [_metric("grand", 'AGG(orders."total")', "OSSIE_SQL_2026")]
    errors = _field_reference_findings(document)
    assert len(errors) == 1, errors
    assert "'\"total\"' is not a dataset-scoped metric of dataset 'orders'" in errors[0]


def test_accepts_agg_of_quoted_uppercase_total() -> None:
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [_metric("total", "SUM(total_usd)")]
    document["metrics"] = [_metric("grand", 'AGG(orders."TOTAL")', "OSSIE_SQL_2026")]
    assert _field_reference_findings(document) == []


def test_rejects_agg_in_a_field_expression() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] = [{"name": "revenue", "expression": {"sql": "AGG(source.revenue)"}}]

    errors = _VALIDATE.validate_agg_placement(document)

    assert len(errors) == 1
    assert ("Field 'orders.revenue' in model 'm' (OSSIE_SQL_2026) calls AGG in a field expression") in errors[0]
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)


def _orders_metrics(**metrics: str) -> dict:
    """Build the renamed model with the given dataset-scoped metrics on orders.

    The OSSIE_SQL_2026 metrics are keyed by name. The source of orders stands
    for a measure relation.
    """
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [{"name": name, "expression": {"sql": sql}} for name, sql in metrics.items()]
    return document


def _source_measure_findings(document: dict) -> list[str]:
    """Return the checks that read the AGG calls of dataset-scoped metrics."""
    return _VALIDATE.validate_metric_scoping(document) + _VALIDATE.validate_agg_placement(document)


@pytest.mark.parametrize(
    "expression",
    [
        "AGG(source.revenue)",
        "agg(SOURCE.revenue)",
        'AGG(source."Revenue")',
        "AGG(source.revenue) / COUNT(DISTINCT order_id)",
        "COALESCE(AGG(source.revenue), 0) - AGG(source.refunds)",
        "CASE WHEN COUNT(*) > 0 THEN AGG(source.revenue) END",
    ],
)
def test_accepts_agg_of_a_source_measure(expression: str) -> None:
    assert _source_measure_findings(_orders_metrics(revenue_total=expression)) == []


def test_accepts_agg_of_quoted_source_in_normalized_form() -> None:
    assert _source_measure_findings(_orders_metrics(revenue_total='AGG("SOURCE".revenue)')) == []


def test_rejects_agg_of_quoted_lowercase_source() -> None:
    errors = _source_measure_findings(_orders_metrics(revenue_total='AGG("source".revenue)'))
    assert len(errors) == 1, errors
    assert "AGG in a dataset-scoped metric takes" in errors[0]


def test_accepts_a_model_that_evaluates_source_measures(core_schema: dict) -> None:
    # A model-scoped metric can evaluate a dataset-scoped metric that evaluates
    # a source measure.
    document = _orders_metrics(
        revenue_total="AGG(source.revenue)",
        revenue_per_order="AGG(source.revenue) / COUNT(DISTINCT order_id)",
    )
    document["metrics"] = [
        {
            "name": "revenue_per_customer",
            "expression": {"sql": "AGG(orders.revenue_total) / COUNT(DISTINCT customers.id)"},
        }
    ]

    assert _VALIDATE.validate_document(document, core_schema) == []


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("AGG(total_usd)", "AGG(total_usd): AGG in a dataset-scoped metric takes"),
        ("AGG(order_count)", "AGG(order_count): AGG in a dataset-scoped metric takes"),
        ("AGG(orders.order_count)", "AGG(orders.order_count): AGG in a dataset-scoped metric"),
        ("AGG(source.revenue + 1)", "AGG(source.revenue + 1): AGG in a dataset-scoped metric"),
        ("AGG(DISTINCT source.revenue)", "AGG(DISTINCT source.revenue): AGG in a dataset-scoped"),
        ("AGG(source.*)", "AGG(source.*): AGG in a dataset-scoped metric takes"),
        ("AGG(db.source.revenue)", "AGG(db.source.revenue): AGG in a dataset-scoped metric"),
        (
            "AGG(source.revenue) FILTER (WHERE order_id = 1)",
            "AGG(source.revenue) has a FILTER (WHERE ...) clause; AGG does not take one",
        ),
        ("AGG(source.revenue) OVER ()", "AGG(source.revenue) has an OVER clause; AGG does not take one"),
        ("(AGG(source.revenue)) OVER ()", "AGG(source.revenue) has an OVER clause; AGG does not take one"),
        (
            "AGG(source.revenue) OVER (PARTITION BY total_usd)",
            "AGG(source.revenue) has an OVER clause; AGG does not take one",
        ),
        ("agg(source.revenue) OVER ()", "AGG(source.revenue) has an OVER clause; AGG does not take one"),
        (
            "AGG(source.revenue) IGNORE NULLS",
            "AGG(source.revenue) has an IGNORE NULLS clause; AGG does not take one",
        ),
        (
            "AGG(source.revenue IGNORE NULLS)",
            "AGG(source.revenue) has an IGNORE NULLS clause; AGG does not take one",
        ),
        (
            "AGG(source.revenue) RESPECT NULLS",
            "AGG(source.revenue) has a RESPECT NULLS clause; AGG does not take one",
        ),
        (
            "AGG(source.revenue) WITHIN GROUP (ORDER BY total_usd)",
            "AGG(source.revenue) has a WITHIN GROUP (ORDER BY ...) clause; AGG does not take one",
        ),
    ],
)
def test_rejects_an_invalid_dataset_scoped_agg_call(expression: str, expected: str) -> None:
    # As in a model-scoped metric, a misused AGG call is an error: no model
    # written before AGG was allowed in dataset-scoped metrics can contain one.
    document = _orders_metrics(order_count="COUNT(*)", revenue_total=expression)

    errors = _source_measure_findings(document)

    assert len(errors) == 1, errors
    assert errors[0].startswith("[Scope] Metric 'orders.revenue_total' in model 'm' (OSSIE_SQL_2026): ")
    assert expected in errors[0]
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("AGG(source.revenue)", None),
        ("AGG(source.revenue) FILTER (WHERE order_id = 1)", "a FILTER (WHERE ...) clause"),
        ("AGG(source.revenue) OVER ()", "an OVER clause"),
        ("AGG(source.revenue) IGNORE NULLS", "an IGNORE NULLS clause"),
        ("AGG(source.revenue) RESPECT NULLS", "a RESPECT NULLS clause"),
        ("AGG(source.revenue) WITHIN GROUP (ORDER BY order_id)", "a WITHIN GROUP (ORDER BY ...) clause"),
        # The innermost modifier of a stack, so one call gives one finding.
        ("AGG(source.revenue) IGNORE NULLS OVER ()", "an IGNORE NULLS clause"),
        ("AGG(source.revenue) FILTER (WHERE order_id = 1) OVER ()", "a FILTER (WHERE ...) clause"),
        # Parentheses are transparent: the modifier still modifies the call.
        ("(AGG(source.revenue)) OVER ()", "an OVER clause"),
        ("(AGG(source.revenue)) FILTER (WHERE order_id = 1)", "a FILTER (WHERE ...) clause"),
        ("(AGG(source.revenue)) IGNORE NULLS", "an IGNORE NULLS clause"),
        ("(AGG(source.revenue)) WITHIN GROUP (ORDER BY order_id)", "a WITHIN GROUP (ORDER BY ...) clause"),
        ("(AGG(source.revenue))", None),
        # sqlglot attaches a null treatment among a call's arguments to the call.
        ("AGG(source.revenue IGNORE NULLS)", "an IGNORE NULLS clause"),
        # Not the modified call: the AGG is in the window's PARTITION BY list,
        # which parentheses around it do not change.
        ("SUM(total_usd) OVER (PARTITION BY AGG(source.revenue))", None),
        ("SUM(total_usd) OVER (PARTITION BY (AGG(source.revenue)))", None),
        # Not the modified call: the AGG is in the FILTER predicate. This only
        # says the call has no modifier of its own; whether an AGG may stand
        # in a FILTER predicate is a placement question that no check answers
        # yet, so validate_document reports nothing for this expression.
        ("COUNT(order_id) FILTER (WHERE AGG(source.revenue) > 0)", None),
    ],
)
def test_agg_call_modifier_names_the_modifier_of_the_call(expression: str, expected: str | None) -> None:
    tree, _ = _VALIDATE._parse_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
    calls = list(tree.find_all(_VALIDATE.exp.Agg))

    assert len(calls) == 1, expression
    assert _VALIDATE.agg_call_modifier(calls[0]) == expected


def test_a_stack_of_agg_modifiers_is_reported_once() -> None:
    # Every modifier has to go before the call is valid, so naming the
    # innermost one keeps the call to a single finding.
    document = _orders_metrics(revenue_total="AGG(source.revenue) IGNORE NULLS OVER ()")

    errors = _source_measure_findings(document)

    assert len(errors) == 1, errors
    assert "AGG(source.revenue) has an IGNORE NULLS clause; AGG does not take one" in errors[0]


def test_an_agg_in_a_window_partition_is_not_read_as_a_modified_call() -> None:
    # The AGG is a child of the window without being the windowed call, so it
    # is not reported as a call with an OVER clause.
    document = _orders_metrics(revenue_total="SUM(total_usd) OVER (PARTITION BY AGG(source.revenue))")

    assert [error for error in _source_measure_findings(document) if "does not take one" in error] == []


def test_the_agg_argument_is_reported_before_its_modifier() -> None:
    # A call whose argument is wrong too gives the argument finding, which is
    # the more basic of the two, and still only one finding.
    document = _orders_metrics(order_count="COUNT(*)", revenue_total="AGG(total_usd) OVER ()")

    errors = _source_measure_findings(document)

    assert len(errors) == 1, errors
    assert "AGG(total_usd): AGG in a dataset-scoped metric takes" in errors[0]


def test_an_ordinary_aggregate_in_a_metric_may_still_be_windowed() -> None:
    # The rule is about AGG, which evaluates a measure over the measure's own
    # input set; it does not reach the other aggregates of a metric.
    document = _orders_metrics(revenue_total="SUM(total_usd) OVER (PARTITION BY customer_id) / COUNT(order_id)")

    assert _source_measure_findings(document) == []


def test_agg_modifier_checks_skip_other_dialects_in_a_dataset_scoped_metric() -> None:
    # AGG is defined for OSSIE_SQL_2026 only, so in another dialect a modified
    # AGG call is an ordinary windowed function call.
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [_metric("revenue_total", "AGG(total_usd) OVER ()", "SNOWFLAKE")]

    assert _source_measure_findings(document) == []


def test_agg_modifier_checks_skip_other_dialects_in_a_model_scoped_metric() -> None:
    # In another dialect, AGG(orders.order_revenue) is an ordinary call whose
    # argument is read as a column, so it gets the usual warning about an
    # undeclared field. A modifier on the call adds nothing to that.
    windowed = _field_reference_findings(_model_metric_over_order_revenue("AGG(orders.order_revenue) OVER ()", "SNOWFLAKE"))
    bare = _field_reference_findings(_model_metric_over_order_revenue("AGG(orders.order_revenue)", "SNOWFLAKE"))

    assert windowed == bare
    assert windowed
    assert all(isinstance(finding, _VALIDATE.ValidationWarning) for finding in windowed)


def test_the_agg_argument_is_reported_before_its_modifier_in_a_model_scoped_metric() -> None:
    errors = _field_reference_findings(_model_metric_over_order_revenue("AGG(orders.missing) OVER ()"))

    assert len(errors) == 1, errors
    assert "AGG(orders.missing): 'missing' is not a dataset-scoped metric of dataset 'orders'" in errors[0]


def test_a_modified_agg_call_in_a_model_scoped_metric_is_reported_once() -> None:
    document = _model_metric_over_order_revenue("AGG(orders.order_revenue) OVER (PARTITION BY orders.customer_id)")

    errors = _field_reference_findings(document)

    assert len(errors) == 1, errors
    assert "AGG(orders.order_revenue) has an OVER clause; AGG does not take one" in errors[0]
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)


def test_rejects_agg_of_a_source_measure_when_a_field_is_named_source() -> None:
    document = _orders_metrics(revenue_total="AGG(source.revenue)")
    document["datasets"][0]["fields"].append(_field("source", "src"))

    errors = _source_measure_findings(document)

    assert len(errors) == 1, errors
    assert "declares a field named 'source'" in errors[0]


def test_agg_placement_accepts_agg_in_a_model_scoped_metric() -> None:
    document = _model_metric_over_order_revenue("AGG(orders.order_revenue)")
    assert _VALIDATE.validate_agg_placement(document) == []


def test_agg_placement_skips_other_dialects() -> None:
    # The AGG rules are for OSSIE_SQL_2026; other dialects are not affected.
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("revenue", "AGG(x)", "SNOWFLAKE"))
    document["datasets"][0]["metrics"] = [_metric("revenue_total", "AGG(total_usd)", "SNOWFLAKE")]

    assert _VALIDATE.validate_agg_placement(document) == []
    assert _VALIDATE.validate_metric_scoping(document) == []


def test_dataset_scoped_agg_is_reported_once() -> None:
    # The placement check reports the call; the scoping check does not also
    # report the name inside it as an undeclared field.
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [{"name": "revenue", "expression": {"sql": "AGG(order_revenue)"}}]

    assert _VALIDATE.validate_metric_scoping(document) == []
    assert len(_VALIDATE.validate_agg_placement(document)) == 1


def test_model_metric_agg_checks_skip_other_dialects() -> None:
    # In another dialect, AGG is an ordinary function call: no AGG warnings, and
    # the names inside it are read as field references, as before AGG was defined.
    document = _model_metric_over_order_revenue("AGG(orders.total_usd) FILTER (WHERE orders.customer_id = 1)", "SNOWFLAKE")
    assert _field_reference_findings(document) == []


def _orders_with_field(expression: str | dict) -> dict:
    """Return the renamed model with one more field, revenue, on orders.

    A string is the field's top-level `sql`; a dict is its whole expression object.
    """
    document = _renamed_model()
    if isinstance(expression, str):
        expression = {"sql": expression}
    document["datasets"][0]["fields"].append({"name": "revenue", "expression": expression})
    return document


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_field_column_drift_is_a_warning(run_validator):
    document = _orders_with_field(
        {
            "sql": "price",
            "nonportable_dialects": [
                {"dialect": "TRINO", "expression": "price * (1 + tax)"},
                {"dialect": "MDX", "expression": "[Measures].[Price]"},
            ],
        }
    )

    code, output = run_validator(document)

    assert code == 0
    assert output.count("[Drift]") == 1
    assert "[Drift] Warning: Field 'orders.revenue' in model 'm': referenced columns differ across dialects" in output
    assert "OSSIE_SQL_2026=['price'], TRINO=['price', 'tax']" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_field_drift_compares_parseable_variants_without_portable_sql():
    document = _orders_with_field(
        {
            "nonportable_dialects": [
                {"dialect": "TRINO", "expression": "price"},
                {"dialect": "SNOWFLAKE", "expression": "net_price"},
            ],
        }
    )

    warnings = _VALIDATE.validate_field_agreement(document)

    assert len(warnings) == 1
    assert "TRINO=['price'], SNOWFLAKE=['net_price']" in warnings[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "dialect", "variant", "warn"),
    [
        ("orders.Amount", "SNOWFLAKE", "orders.amount", False),
        ("Store.Orders.Amount", "TRINO", "store.orders.amount", False),
        ("(payload).Price", "DUCKDB", "payload.price", False),
        ("orders.Amount", "SNOWFLAKE", "returns.amount", True),
        ("orders.Amount", "DUCKDB", "orders.cost", True),
        ("orders.Amount", "DUCKDB", "orders.amount + orders.tax", True),
        ("JSON_VALUE(payload, '$.City')", "DUCKDB", "payload.City", False),
        ("JSON_VALUE(payload, '$.city')", "DUCKDB", "payload.City", True),
        ("CONCAT(JSON_VALUE(payload, '$.City'), orders.Amount)", "DUCKDB", "CONCAT(payload.City, orders.amount)", False),
        ("JSON_VALUE(payload, '$.City')", "DUCKDB", "(payload).city", True),
        ("JSON_VALUE(payload, '$.City')", "POSTGRES", "payload->>'city'", True),
        ("JSON_VALUE(payload, '$.City')", "DUCKDB", "payload['city']", True),
        ("JSON_VALUE(payload, '$.City')", "DUCKDB", "payload['City']", False),
        ("JSON_VALUE(orders.Payload, '$.City')", "POSTGRES", "orders.payload->>'City'", False),
    ],
)
def test_field_drift_folds_identifiers_but_preserves_explicit_keys(sql, dialect, variant, warn):
    document = _orders_with_field({"sql": sql, "nonportable_dialects": [{"dialect": dialect, "expression": variant}]})
    assert bool(_VALIDATE.validate_field_agreement(document)) is warn


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_field_drift_folds_dotted_names_without_portable_sql():
    variants = [
        {"dialect": "BIGQUERY", "expression": "payload.Price"},
        {"dialect": "DUCKDB", "expression": "payload.price"},
    ]
    for pair in (variants, variants[::-1]):
        assert _VALIDATE.validate_field_agreement(_orders_with_field({"nonportable_dialects": pair})) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("dialect", "variant"),
    [
        ("SNOWFLAKE", "PARSE_JSON(payload):City"),
        ("DATABRICKS", "PARSE_JSON(payload):City"),
        ("BIGQUERY", "JSON_VALUE(PARSE_JSON(payload), '$.City')"),
        ("TRINO", "json_extract_scalar(json_parse(payload), '$.City')"),
    ],
)
def test_field_drift_through_parse_json(dialect, variant):
    for key in ("City", "city"):
        document = _orders_with_field(
            {
                "sql": f"JSON_VALUE(payload, '$.{key}')",
                "nonportable_dialects": [{"dialect": dialect, "expression": variant}],
            }
        )
        warnings = _VALIDATE.validate_field_agreement(document)
        if key == "City":
            assert warnings == []
        else:
            assert len(warnings) == 1
            assert "payload.City" in warnings[0]
            assert "payload.city" in warnings[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "variant"),
    [
        ("payload.home.City", "JSON_VALUE(PARSE_JSON(JSON_VALUE(payload, '$.home')), '$.City')"),
        ("payload + key_name", "JSON_VALUE(PARSE_JSON(payload), key_name)"),
        ("payload", "JSON_VALUE(PARSE_JSON(payload), '$.items[0]')"),
        ("payload", "JSON_VALUE(vendor.PARSE_JSON(payload), '$.City')"),
        ("payload", "JSON_VALUE(LOWER(payload), '$.City')"),
        ("payload.City + mode", "JSON_VALUE(PARSE_JSON(payload, wide_number_mode => mode), '$.City')"),
    ],
)
def test_field_drift_parse_json_only_follows_static_keys_on_the_input(sql, variant):
    document = _orders_with_field({"sql": sql, "nonportable_dialects": [{"dialect": "BIGQUERY", "expression": variant}]})
    assert _VALIDATE.validate_field_agreement(document) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_parse_json_option_is_not_the_source_of_the_key():
    # SQLGlot stores the second argument separately from the input.
    tree = _VALIDATE.parse_tree("PARSE_JSON(payload, mode):City", "SNOWFLAKE", "ctx")
    paths = {_VALIDATE._field_path(col)[0] for col in _VALIDATE.iter_columns(tree, "SNOWFLAKE")}
    assert paths == {("payload", "City"), ("mode",)}


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_field_drift_parse_json_on_both_sides(run_validator):
    document = _orders_with_field(
        {
            "nonportable_dialects": [
                {"dialect": "SNOWFLAKE", "expression": "LOWER(TRY_PARSE_JSON(payload):City)"},
                {"dialect": "TRINO", "expression": "LOWER(json_extract_scalar(json_parse(payload), '$.city'))"},
            ]
        }
    )
    code, output = run_validator(document)
    assert code == 0
    assert "[Drift]" in output
    assert "payload.City" in output
    assert "payload.city" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("key", ["City", "city"])
def test_field_drift_uses_the_same_key_boundary_in_either_order(key):
    variants = [
        {"dialect": "DUCKDB", "expression": "CONCAT(payload.City, orders.Amount)"},
        {"dialect": "POSTGRES", "expression": f"CONCAT(payload->>'{key}', orders.amount)"},
        {"dialect": "BIGQUERY", "expression": "CONCAT(payload.City, ORDERS.AMOUNT)"},
    ]
    for group in (variants, variants[1:] + variants[:1], variants[::-1]):
        document = _orders_with_field({"nonportable_dialects": group})
        assert bool(_VALIDATE.validate_field_agreement(document)) is (key != "City")


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("dialect", "expression", "path"),
    [
        ("SNOWFLAKE", "payload:city::number", "payload.city"),
        ("POSTGRES", "payload->>'city'", "payload.city"),
        ("POSTGRES", "(payload->'home')->>'city'", "payload.home.city"),
        ("DUCKDB", "payload['home']['city']", "payload.home.city"),
        ("DUCKDB", "(payload).city", "payload.city"),
        ("POSTGRES", "payload->>'a.b'", 'payload."a.b"'),
        ("TRINO", "JSON_VALUE(payload, '$.city')", "payload.city"),
        ("BIGQUERY", "JSON_VALUE(payload, '$.city')", "payload.city"),
        ("ANSI_SQL", "json_value(PAYLOAD, '$.home.city')", "payload.home.city"),
        ("ANSI_SQL", "JSON_QUERY(payload, '$.home')", "payload.home"),
    ],
)
def test_field_drift_compares_static_paths(dialect, expression, path):
    def findings(other):
        return _VALIDATE.validate_field_agreement(
            _orders_with_field(
                {
                    "nonportable_dialects": [
                        {"dialect": dialect, "expression": expression},
                        {"dialect": "DATABRICKS", "expression": other},
                    ]
                }
            )
        )

    assert findings(path) == []
    for other in ("payload.cost", f"{path} + payload.tax", path.replace("payload", "other")):
        warnings = findings(other)
        assert len(warnings) == 1
        assert repr(path) in warnings[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "variant", "warn"),
    [
        ("JSON_VALUE(payload, '$.city')", "payload.city", False),
        ("JSON_VALUE(payload, '$.city')", "payload.state", True),
        ("JSON_VALUE(payload, '$.City')", "payload.city", True),
        ("JSON_VALUE(payload, '$.\"a.b\"')", 'payload."a.b"', False),
        ("JSON_VALUE(payload, '$.\"a.b\"')", "payload.a.b", True),
        ('"payload.city"', "payload.city", True),
        ("JSON_VALUE(payload, '$.a[0]')", "payload", False),
        ("JSON_VALUE(payload, '$.*')", "payload", False),
        ("JSON_VALUE(payload, '$.bad[')", "payload", False),
        ("JSON_VALUE(payload, '$[(')", "payload", False),
        ("JSON_VALUE(payload, 'city')", "payload", False),
        ("custom.JSON_VALUE(payload, '$.city')", "payload", False),
        ("JSON_VALUE('$.city', payload)", "payload", False),
        ("JSON_VALUE(payload, '$.city', 'extra')", "payload", False),
        ("JSON_VALUE(JSON_QUERY(payload, '$.home'), '$.city')", "payload.home.city", False),
        ("JSON_VALUE(JSON_QUERY(payload, '$.home'), '$.cities[0]')", "payload", False),
        ("JSON_VALUE(JSON_QUERY(payload, '$.home'), key_name)", "payload + key_name", False),
        ("JSON_VALUE(JSON_QUERY(payload, '$.home'), key_name)", "payload", True),
        ("JSON_VALUE(payload, '$.city')", "payload['city'][0]", True),
        ("JSON_VALUE(payload, '$.a[0]')", "payload['a'][0]", False),
        ("JSON_VALUE(payload, '$.city')", "payload['city']", False),
        ("JSON_VALUE(payload, '$.city')", "payload['state']", True),
        ("payload", "payload[0]", False),
        ("payload", "payload[other_key]", True),
        ("payload", "JSON_EXTRACT(payload, '$.home[0].city')", False),
        ("payload", "JSON_VALUE(payload, '$..city')", False),
        ("payload", "JSON_VALUE(payload, '$.city')", True),
        ("JSON_VALUE(payload, '$.city')", "payload[other_key]", True),
        ("JSON_VALUE(payload, JSON_VALUE(keys, '$.name'))", "payload + keys.name", False),
        ("JSON_VALUE(payload, key_name)", "payload", True),
        ("JSON_VALUE(payload, key_name)", "payload + key_name", False),
        ("JSON_EXTRACT(payload, '$.a', '$.b')", "payload", False),
        ("other_function(payload, '$.city')", "payload", False),
    ],
)
def test_field_drift_json_value_and_column_fallback(sql, variant, warn):
    document = _orders_with_field({"sql": sql, "nonportable_dialects": [{"dialect": "DUCKDB", "expression": variant}]})
    assert bool(_VALIDATE.validate_field_agreement(document)) is warn


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("sql", "dialect", "variant", "warn"),
    [
        ("JSON_VALUE(payload, '$.City')", "DUCKDB", "JSON_VALUE(CAST(payload AS JSON), '$.City')", False),
        ("JSON_VALUE(CAST(payload AS JSON), '$.City')", "DUCKDB", "JSON_VALUE(CAST(payload AS JSON), '$.city')", True),
        ("JSON_VALUE(payload, '$.City')", "POSTGRES", "(payload::jsonb)->>'City'", False),
        ("JSON_VALUE(payload, '$.City')", "POSTGRES", "(other::jsonb)->>'City'", True),
        ("JSON_VALUE(payload, '$.City')", "DUCKDB", "TRY_CAST((payload) AS JSON)['City']", False),
        ("JSON_VALUE(payload, '$.City')", "BIGQUERY", "JSON_VALUE(SAFE_CAST(payload AS JSON), '$.City')", False),
        ("payload.home.City", "DUCKDB", "JSON_VALUE(CAST(JSON_QUERY(payload, '$.home') AS JSON), '$.City')", False),
        (
            "payload.City + backup",
            "ANSI_SQL",
            "JSON_VALUE(CAST(payload AS JSON DEFAULT backup ON CONVERSION ERROR), '$.City')",
            False,
        ),
        ("payload", "DUCKDB", "JSON_VALUE(CAST(payload AS VARCHAR), '$.City')", False),
        ("payload", "DUCKDB", "JSON_VALUE(CAST(payload AS JSON), '$.a[0]')", False),
        ("payload + key_name", "DUCKDB", "JSON_VALUE(CAST(payload AS JSON), key_name)", False),
    ],
)
def test_field_drift_through_json_cast(sql, dialect, variant, warn):
    document = _orders_with_field({"sql": sql, "nonportable_dialects": [{"dialect": dialect, "expression": variant}]})
    assert bool(_VALIDATE.validate_field_agreement(document)) is warn


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("key", ["City", "city", "State"])
def test_field_drift_json_cast_in_function(run_validator, key):
    document = _orders_with_field(
        {
            "sql": "LOWER(JSON_VALUE(CAST(payload AS JSON), '$.City'))",
            "nonportable_dialects": [{"dialect": "POSTGRES", "expression": f"LOWER((payload::jsonb)->>'{key}')"}],
        }
    )
    code, output = run_validator(document)
    assert code == 0
    if key == "City":
        assert "[Drift]" not in output
    else:
        assert "[Drift]" in output
        assert "payload.City" in output
        assert f"payload.{key}" in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_field_drift_json_value_with_dotted_access(run_validator):
    document = _orders_with_field(
        {
            "sql": "JSON_VALUE(payload, '$.city')",
            "nonportable_dialects": [{"dialect": "DUCKDB", "expression": "payload.city"}],
        }
    )
    code, output = run_validator(document)
    assert code == 0
    assert "[Drift]" not in output


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("variant", ["PRICE * 2", "COALESCE(price, 0)", "price + ("])
def test_field_drift_ignores_other_changes_and_parse_failures(variant):
    document = _orders_with_field(
        {
            "sql": "price",
            "nonportable_dialects": [{"dialect": "TRINO", "expression": variant}],
        }
    )

    assert not any("[Drift]" in finding for finding in _VALIDATE.validate_semantic_model(document))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(("end", "other"), [("q", "w"), ('"closed at"', '"due at"')])
def test_field_drift_compares_datediff_end_columns(end, other):
    def findings(dialect, variant):
        doc = _orders_with_field(
            {
                "sql": f"DATEDIFF(day, opened, {end})",
                "nonportable_dialects": [{"dialect": dialect, "expression": variant}],
            }
        )
        return _VALIDATE.validate_field_agreement(doc)

    assert findings("DUCKDB", f"date_diff('day', opened, {end})") == []
    warnings = findings("ANSI_SQL", f"DATEDIFF(day, opened, {other})")
    assert len(warnings) == 1
    for name in (end, other):
        assert repr(name.strip('"')) in warnings[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(("sql", "variant"), [("price", "1"), ("1", "price")])
def test_field_drift_compares_an_empty_column_set(sql, variant):
    doc = _orders_with_field(
        {
            "sql": sql,
            "nonportable_dialects": [{"dialect": "TRINO", "expression": variant}],
        }
    )

    warnings = _VALIDATE.validate_field_agreement(doc)

    assert len(warnings) == 1
    assert "=[]" in warnings[0] and "=['price']" in warnings[0]


@pytest.mark.parametrize(
    ("expression", "names"),
    [
        ("SUM(total_cents)", "SUM"),
        ("COUNT(*)", "COUNT"),
        ("COUNT(DISTINCT o_custkey)", "COUNT"),
        ("SUM(total_cents) FILTER (WHERE total_cents > 0)", "SUM"),
        ("CASE WHEN AVG(total_cents) > 100 THEN 1 ELSE 0 END", "AVG"),
        ("total_cents / SUM(total_cents)", "SUM"),
        # Each function is named once, in the order it appears.
        ("MIN(total_cents) + MAX(total_cents) + MIN(total_cents)", "MIN, MAX"),
        ("PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY total_cents)", "PERCENTILE_CONT"),
        # sqlglot's default dialect reads this one as an unknown function.
        ("APPROX_PERCENTILE(total_cents, 0.95)", "APPROX_PERCENTILE"),
        # Only the outer call has the OVER clause; the inner one still aggregates.
        ("SUM(SUM(total_cents)) OVER ()", "SUM"),
        # An aggregate in a window's own clauses is not the window's function.
        ("ROW_NUMBER() OVER (ORDER BY SUM(total_cents))", "SUM"),
        ("ROW_NUMBER() OVER (PARTITION BY MAX(total_cents) ORDER BY o_orderkey)", "MAX"),
        ("SUM(total_cents) FILTER (WHERE total_cents > AVG(total_cents)) OVER ()", "AVG"),
    ],
)
def test_rejects_an_aggregate_in_a_field_expression(expression: str, names: str) -> None:
    errors = _VALIDATE.validate_field_aggregates(_orders_with_field(expression))

    assert len(errors) == 1, errors
    assert errors[0].startswith(
        f"[Scope] Field 'orders.revenue' in model 'm' (OSSIE_SQL_2026) calls {names} "
        "without an OVER clause in a field expression."
    )
    assert not isinstance(errors[0], _VALIDATE.ValidationWarning)


@pytest.mark.parametrize(
    ("call", "name"),
    [
        # expression_language.md, Aggregation Functions: core, statistical,
        # percentile and approximate.
        ("SUM(x)", "SUM"),
        ("COUNT(x)", "COUNT"),
        ("COUNT(*)", "COUNT"),
        ("COUNT(DISTINCT x)", "COUNT"),
        ("AVG(x)", "AVG"),
        ("MIN(x)", "MIN"),
        ("MAX(x)", "MAX"),
        ("STDDEV(x)", "STDDEV"),
        ("STDDEV_POP(x)", "STDDEV_POP"),
        ("STDDEV_SAMP(x)", "STDDEV_SAMP"),
        ("VARIANCE(x)", "VARIANCE"),
        ("VAR_POP(x)", "VAR_POP"),
        ("VAR_SAMP(x)", "VAR_SAMP"),
        ("MEDIAN(x)", "MEDIAN"),
        ("PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x)", "PERCENTILE_CONT"),
        ("PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY x)", "PERCENTILE_DISC"),
        ("APPROX_COUNT_DISTINCT(x)", "APPROX_COUNT_DISTINCT"),
        ("APPROX_PERCENTILE(x, 0.95)", "APPROX_PERCENTILE"),
    ],
)
def test_field_aggregates_knows_each_aggregate_of_the_expression_language(call: str, name: str) -> None:
    # The name is the one the expression writes, not sqlglot's: VAR_SAMP and
    # VARIANCE parse to the same class.
    errors = _VALIDATE.validate_field_aggregates(_orders_with_field(call))

    assert len(errors) == 1, errors
    assert f" calls {name} without an OVER clause in a field expression" in errors[0]


@pytest.mark.parametrize(
    ("expression", "names"),
    [
        ("var_samp(total_cents)", "VAR_SAMP"),
        ("VAR_SAMP(total_cents) + VARIANCE(total_cents)", "VAR_SAMP, VARIANCE"),
        ("VARIANCE(total_cents) + VAR_SAMP(total_cents)", "VARIANCE, VAR_SAMP"),
        ("  /* sample */ VAR_SAMP(total_cents)", "VAR_SAMP"),
    ],
)
def test_field_aggregates_names_each_function_as_written(expression: str, names: str) -> None:
    errors = _VALIDATE.validate_field_aggregates(_orders_with_field(expression))

    assert len(errors) == 1, errors
    assert f" calls {names} without an OVER clause in a field expression" in errors[0]


@pytest.mark.parametrize(
    "expression",
    [
        # Parsed as written.
        "x + VAR_POP(y)",
        # Parsed as `SELECT {expression}`.
        "begin + VAR_POP(y)",
        "comment IS NOT NULL OR VAR_POP(y) > 0",
        # Parsed with the first token quoted.
        "drop * VAR_POP(y)",
    ],
)
def test_unwindowed_aggregates_reads_the_name_on_each_parse(expression: str) -> None:
    # _parse_sql_expression can parse the text in three ways, which moves the
    # call's position in the string sqlglot read.
    tree, error = _VALIDATE._parse_sql_expression(expression, "OSSIE_SQL_2026", "ctx")
    assert tree is not None, error

    assert _VALIDATE.unwindowed_aggregates(tree, expression) == ["VAR_POP"]
    # Without the text, the name is sqlglot's.
    assert _VALIDATE.unwindowed_aggregates(tree) == ["VARIANCE_POP"]


@pytest.mark.parametrize("expression", ["RANK()", "ROW_NUMBER()", "total_cents - LAG(total_cents)"])
def test_a_field_window_function_without_over_is_reported_once(expression: str) -> None:
    # It is not an aggregation, so the portable SQL check reports it, not this one.
    document = _orders_with_field(expression)

    assert _VALIDATE.validate_field_aggregates(document) == []
    findings = _VALIDATE.validate_semantic_model(document)
    assert len(findings) == 1, findings
    assert findings[0].startswith("[SQL] Field 'orders.revenue' in model 'm' (OSSIE_SQL_2026): ")
    assert findings[0].endswith(" is a window function and needs an OVER clause")


@pytest.mark.parametrize(
    "expression",
    [
        "total_cents",
        "total_cents / 100.0",
        "COALESCE(total_cents, 0)",
        "GREATEST(total_cents, 0)",
        # An aggregate with an OVER clause is a window function: one value per row.
        "total_cents / SUM(total_cents) OVER ()",
        "total_cents / SUM(total_cents) OVER (PARTITION BY o_custkey)",
        "SUM(total_cents) FILTER (WHERE total_cents > 0) OVER ()",
        "COUNT(DISTINCT o_custkey) OVER ()",
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY total_cents) OVER (PARTITION BY o_custkey)",
        "ROW_NUMBER() OVER (PARTITION BY o_custkey ORDER BY o_orderkey)",
        # A source column may be named like an aggregate.
        "count",
        "sum",
    ],
)
def test_accepts_a_scalar_or_windowed_field_expression(expression: str) -> None:
    assert _VALIDATE.validate_field_aggregates(_orders_with_field(expression)) == []


def test_field_aggregates_skips_other_dialects() -> None:
    # The check is for OSSIE_SQL_2026, like the other checks of the portable language.
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("revenue", "SUM(total_cents)", "ANSI_SQL"),
        _field("orders_seen", "COUNT(*)", "SNOWFLAKE"),
    ]

    assert _VALIDATE.validate_field_aggregates(document) == []


def test_field_aggregates_skips_an_ossie_sql_dialect_entry() -> None:
    # A nonportable_dialects entry is opaque whatever its dialect; only the
    # top-level `sql` is checked.
    entry = {"nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(total_cents)"}]}

    assert _VALIDATE.validate_field_aggregates(_orders_with_field(entry)) == []

    scalar = _orders_with_field({"sql": "total_cents", **entry})
    assert _VALIDATE.validate_field_aggregates(scalar) == []

    aggregate = _orders_with_field({"sql": "MAX(total_cents)", **entry})
    errors = _VALIDATE.validate_field_aggregates(aggregate)
    assert len(errors) == 1, errors
    assert "calls MAX without an OVER clause" in errors[0]


def test_field_aggregates_leaves_metrics_alone() -> None:
    document = _renamed_model()
    document["datasets"][0]["metrics"] = [{"name": "order_revenue", "expression": {"sql": "SUM(total_usd)"}}]
    document["metrics"] = [{"name": "orders_seen", "expression": {"sql": "COUNT(orders.order_id)"}}]

    assert _VALIDATE.validate_field_aggregates(document) == []


def test_agg_in_a_field_expression_is_reported_once() -> None:
    # sqlglot classes AGG as an aggregate too; the placement check owns it.
    document = _orders_with_field("AGG(source.revenue)")

    assert _VALIDATE.validate_field_aggregates(document) == []
    assert len(_VALIDATE.validate_agg_placement(document)) == 1


def test_field_aggregates_leaves_a_query_to_the_query_checks() -> None:
    # An aggregate inside a query belongs to that query. Whether an expression
    # may hold a query at all is a separate question.
    for expression in (
        "(SELECT MAX(o.total_cents) FROM db.s.orders AS o)",
        "total_cents IN (SELECT MAX(o.total_cents) FROM db.s.orders AS o)",
    ):
        assert _VALIDATE.validate_field_aggregates(_orders_with_field(expression)) == []


def test_a_field_aggregate_fails_the_model() -> None:
    findings = _VALIDATE.validate_semantic_model(_orders_with_field("SUM(total_cents)"))

    assert len(findings) == 1, findings
    assert "calls SUM without an OVER clause in a field expression" in findings[0]
    assert not isinstance(findings[0], _VALIDATE.ValidationWarning)


def test_warns_on_metric_with_unqualified_field_reference() -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(total_usd)"
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "'total_usd' is not qualified" in errors[0]


def test_warns_on_metric_that_references_an_unknown_dataset() -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(order.total_usd)"
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "references unknown dataset 'order'" in errors[0]


def test_metric_check_skips_dialects_that_are_not_sql() -> None:
    document = _renamed_model()
    dax = {"dialect": "DAX", "expression": "SUM(Orders[Total])"}
    document["metrics"][0]["expression"]["nonportable_dialects"].append(dax)
    assert _field_reference_findings(document) == []


def test_metric_check_leaves_unparseable_sql_to_the_sql_check() -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(CASE WHEN"
    assert _field_reference_findings(document) == []


def test_warns_when_a_field_expression_names_another_field_of_its_dataset() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("total_with_tax", "total_usd * 1.1"))
    errors = _field_reference_findings(document)
    assert errors == [
        "[Reference] Warning: Field 'orders.total_with_tax' in model 'm' (ANSI_SQL): "
        "'total_usd' is the source column, not the field 'total_usd' defined as "
        "'total_cents / 100.0'"
    ]
    assert isinstance(errors[0], _VALIDATE.ValidationWarning)


def test_field_expression_may_name_a_field_that_passes_its_column_through() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("amount"))
    document["datasets"][0]["fields"].append(_field("amount_with_tax", "amount * 1.1"))
    assert _field_reference_findings(document) == []


def test_field_expression_may_name_its_own_source_column() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("amount", "amount * 100"))
    assert _field_reference_findings(document) == []


def test_field_shadowing_check_reads_the_same_dialect_as_the_expression() -> None:
    document = _renamed_model()
    amount = {
        "name": "amount",
        "expression": {
            "nonportable_dialects": [
                {"dialect": "ANSI_SQL", "expression": "amount"},
                {"dialect": "SNOWFLAKE", "expression": "AMT"},
            ]
        },
    }
    taxed = {
        "name": "amount_with_tax",
        "expression": {
            "nonportable_dialects": [
                {"dialect": "ANSI_SQL", "expression": "amount * 1.1"},
                {"dialect": "SNOWFLAKE", "expression": "amount * 1.1"},
            ]
        },
    }
    document["datasets"][0]["fields"] += [amount, taxed]
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert errors[0].startswith("[Reference] Warning: Field 'orders.amount_with_tax' in model 'm' (SNOWFLAKE): 'amount'")
    assert "defined as 'AMT'" in errors[0]


def test_field_shadowing_check_skips_dialects_that_are_not_sql_and_unparseable_sql() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(
        {
            "name": "x",
            "expression": {
                "nonportable_dialects": [
                    {"dialect": "DAX", "expression": "[total_usd] * 2"},
                    {"dialect": "ANSI_SQL", "expression": "total_usd * ("},
                ]
            },
        }
    )
    assert _field_reference_findings(document) == []


@pytest.mark.parametrize("definition", ["(amount)", '"amount"', "amount -- the amount", "((amount))"])
def test_pass_through_is_read_from_the_parsed_definition(definition: str) -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("amount", definition),
        _field("amount_cents", "amount * 100"),
    ]
    assert _field_reference_findings(document) == []


def test_pass_through_compares_names_without_regard_to_case() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("amount", "AMOUNT"),
        _field("amount_cents", "amount * 100"),
    ]
    assert _field_reference_findings(document) == []


def test_quoted_pass_through_does_not_match_an_unquoted_field() -> None:
    # "amount" is the lowercase identifier; field amount is the regular name AMOUNT.
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("amount", '"amount"', "OSSIE_SQL_2026"),
        _field("amount_cents", "amount * 100", "OSSIE_SQL_2026"),
    ]
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "'amount' is the source column, not the field 'amount' defined as '\"amount\"'" in errors[0]


def test_field_shadowing_check_compares_names_without_regard_to_case() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("total_eur", "Total_USD * 0.9"))

    errors = _field_reference_findings(document)

    assert len(errors) == 1
    assert "'Total_USD' is the source column, not the field 'total_usd'" in errors[0]


def test_quoted_identifier_does_not_shadow_a_regular_field() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("total_eur", '"total_usd" * 0.9', "OSSIE_SQL_2026"))
    assert _field_reference_findings(document) == []


def test_quoted_identifier_in_vendor_dialect_shadows_without_regard_to_case() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("total_eur", '"total_usd" * 0.9', "POSTGRES"))
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "'\"total_usd\"' is the source column, not the field 'total_usd'" in errors[0]


def test_field_shadowing_check_reads_a_date_part_as_a_unit_not_a_column() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("day", "EXTRACT(DAY FROM order_date)"),
        _field("month", "EXTRACT(MONTH FROM order_date)"),
        _field("days_open", "DATEDIFF(day, opened_at, closed_at)"),
        _field("months_open", "DATEDIFF(month, opened_at, closed_at)"),
    ]
    assert _field_reference_findings(document) == []


def test_field_shadowing_check_needs_a_sql_definition_to_compare() -> None:
    document = _renamed_model()
    dax_only = _field("amount", "[amount]", dialect="DAX")
    document["datasets"][0]["fields"] += [dax_only, _field("amount_cents", "amount * 100")]
    assert _field_reference_findings(document) == []


def test_field_shadowing_check_falls_back_to_any_dialect_of_the_other_field() -> None:
    document = _renamed_model()
    snowflake_only = _field("amount", dialect="SNOWFLAKE")
    document["datasets"][0]["fields"] += [snowflake_only, _field("amount_cents", "amount * 100")]
    assert _field_reference_findings(document) == []


def test_field_shadowing_check_ignores_qualified_names_and_reports_a_name_once() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("total_usd2", "orders.total_usd * 2"),
        _field("total_usd3", "total_usd + total_usd"),
    ]
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "Field 'orders.total_usd3'" in errors[0]


def test_metric_that_names_another_metric_is_told_so() -> None:
    document = _renamed_model()
    document["metrics"].append(
        {
            "name": "revenue_share",
            "expression": {
                "nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "total_revenue / SUM(orders.total_usd)"}]
            },
        }
    )
    errors = _field_reference_findings(document)
    assert errors == [
        "[Reference] Warning: Metric 'revenue_share' in model 'm' (ANSI_SQL): "
        "'total_revenue' names the metric 'total_revenue'; metric expressions cannot refer "
        "to other metrics"
    ]


def test_metric_check_skips_star_and_reports_more_than_two_parts() -> None:
    document = _renamed_model()
    expression = "COUNT(orders.*) + SUM(db.orders.total_usd)"
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = expression
    errors = _field_reference_findings(document)
    assert errors == [
        "[Reference] Warning: Metric 'total_revenue' in model 'm' (ANSI_SQL): "
        "'db.orders.total_usd' has more than two parts; metric expressions refer to fields "
        "as dataset.field"
    ]


def test_field_references_are_looked_up_on_the_named_dataset_only() -> None:
    document = _renamed_model()
    # id is a field of customers, not of orders.
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(orders.id)"
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "'orders.id' is not a declared field of dataset 'orders'" in errors[0]


def test_every_undeclared_name_is_reported_and_each_only_once() -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"] = [
        {"dialect": "ANSI_SQL", "expression": "SUM(orders.a) + SUM(orders.b)"},
        {"dialect": "SNOWFLAKE", "expression": "SUM(orders.c)"},
    ]
    errors = _field_reference_findings(document)
    assert [e.split("'")[5] for e in errors] == ["orders.a", "orders.b", "orders.c"]


def test_field_shadowing_check_reports_the_other_dialect_definition_it_fell_back_to() -> None:
    document = _renamed_model()
    snowflake_only = _field("amount", "AMT", dialect="SNOWFLAKE")
    document["datasets"][0]["fields"] += [snowflake_only, _field("amount_cents", "amount * 100")]
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "(ANSI_SQL): 'amount' is the source column" in errors[0]
    assert "defined as 'AMT'" in errors[0]


def test_field_shadowing_check_looks_at_the_same_dataset_only() -> None:
    document = _renamed_model()
    # email is a field of customers, so in an orders expression it is only a source column.
    document["datasets"][0]["fields"].append(_field("email_domain", "SPLIT_PART(email, '@', 2)"))
    assert _field_reference_findings(document) == []


@pytest.mark.parametrize("definition", ["t.amount", "CAST(amount AS INT)"])
def test_pass_through_is_the_bare_column_and_nothing_else(definition: str) -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("amount", definition),
        _field("amount_cents", "amount * 100"),
    ]
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert f"defined as '{definition}'" in errors[0]


def test_pass_through_may_carry_an_alias() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("amount", "amount AS a"),
        _field("amount_cents", "amount * 100"),
    ]
    assert _field_reference_findings(document) == []


def test_field_shadowing_check_needs_a_definition_it_can_parse() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("amount", "amount * ("),
        _field("amount_cents", "amount * 100"),
    ]
    assert _field_reference_findings(document) == []


def test_qualified_metric_name_is_reported_as_a_missing_field() -> None:
    document = _renamed_model()
    document["metrics"].append(
        _metric("share", "SUM(orders.total_revenue)"),
    )
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "'orders.total_revenue' is not a declared field of dataset 'orders'" in errors[0]


@pytest.mark.parametrize(
    "name, expression",
    [
        ("total_revenue", "total_revenue + 1"),  # the metric's own name
        ("total_usd_sum", "SUM(total_usd)"),  # a field somewhere in the model
    ],
)
def test_bare_name_of_this_metric_or_a_field_is_reported_as_unqualified(name, expression) -> None:
    document = _renamed_model()
    document["metrics"] = [_metric(name, expression)]
    if name == "total_usd_sum":
        document["metrics"].append(_renamed_model()["metrics"][0] | {"name": "total_usd"})
    errors = _field_reference_findings(document)
    assert len(errors) == 1
    assert "is not qualified" in errors[0]


def test_renamed_fields_example_passes_the_field_reference_check() -> None:
    import yaml

    example = Path(__file__).parents[2] / "examples" / "renamed_fields.yaml"
    assert _field_reference_findings(yaml.safe_load(example.read_text())) == []


@pytest.mark.parametrize(
    "expression",
    [
        "DATEDIFF(day, orders.shipped, orders.ordered)",
        "DATEDIFF(month, orders.shipped, orders.ordered)",
        "DATEDIFF(days, orders.shipped, orders.ordered)",
        "TIMESTAMPDIFF(MINUTE, orders.shipped, orders.ordered)",
        "TIMESTAMPDIFF(MONTH, orders.shipped, orders.ordered)",
        "DATEADD(day, 1, orders.ordered)",
        "DATEADD(dd, 1, orders.ordered)",
        "DATEADD(month, 1, orders.ordered)",
        "DATE_PART(year, orders.ordered)",
        "DATE_PART(month, orders.ordered)",
    ],
)
def test_metric_check_reads_a_date_part_as_a_unit_not_a_column(expression) -> None:
    document = _renamed_model(metrics=[_metric("age", expression)])
    document["datasets"][0]["fields"] += [_field("shipped"), _field("ordered")]

    assert _VALIDATE.validate_metric_references(document) == []


def test_metric_check_reads_the_redshift_pgdate_part_unit_as_a_unit() -> None:
    # The redshift reader leaves PGDATE_PART untyped, so without an entry in
    # DATE_PART_FUNCTIONS `day` would be read as an unqualified column.
    document = _renamed_model(metrics=[_metric("latest_day", "MAX(PGDATE_PART(day, orders.ordered))", "REDSHIFT")])
    document["datasets"][0]["fields"].append(_field("ordered"))

    assert _VALIDATE.validate_metric_references(document) == []


def test_metric_check_warns_on_an_unqualified_pgdate_part_date_expression() -> None:
    # Only the unit (the first argument) is read as a date part; a bare name in
    # the date-expression slot stays an unqualified column, even when it is
    # spelled like a date part, so `year` here is still reported.
    document = _renamed_model(metrics=[_metric("latest_day", "MAX(PGDATE_PART(day, year))", "REDSHIFT")])

    findings = _VALIDATE.validate_metric_references(document)
    assert any("'year' is not qualified" in str(finding) for finding in findings)


def test_metric_check_compares_names_without_regard_to_case() -> None:
    document = _renamed_model(
        metrics=[
            _metric("Revenue", "SUM(ORDERS.TOTAL_USD)"),
            _metric("revenue_eur", "SUM(ORDERS.TOTAL_EUR)"),
            _metric("doubled", "revenue * 2"),
        ]
    )

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == 2
    assert "'ORDERS.TOTAL_EUR' is not a declared field of dataset 'ORDERS'" in errors[0]
    assert "'revenue' names the metric 'Revenue'" in errors[1]


def test_metric_quoted_identifier_matches_as_written() -> None:
    document = _renamed_model(
        metrics=[
            _metric("ok_quoted", 'SUM(orders."TOTAL_USD")', "OSSIE_SQL_2026"),
            _metric("ok_unquoted", "SUM(Orders.Total_Usd)", "OSSIE_SQL_2026"),
            _metric("bad_quoted", 'SUM(orders."total_usd")', "OSSIE_SQL_2026"),
            _metric("bad_amount", 'SUM(orders."amount")', "OSSIE_SQL_2026"),
        ]
    )

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == 2
    assert all(isinstance(e, _VALIDATE.ValidationWarning) for e in errors)
    assert any("'orders.\"total_usd\"' is not a declared field" in e for e in errors)
    assert any("'orders.\"amount\"' is not a declared field" in e for e in errors)


def test_metric_vendor_dialect_compares_quoted_names_without_regard_to_case() -> None:
    # Quoted versus unquoted matching is DB specific; vendor dialects keep the
    # case-insensitive comparison they had before the OSSIE_SQL_2026 quoting rule.
    document = _renamed_model(
        metrics=[
            _metric("pg", 'SUM(orders."total_usd")', "POSTGRES"),
            _metric("bq", "SUM(orders.`total_usd`)", "BIGQUERY"),
        ]
    )

    assert _VALIDATE.validate_metric_references(document) == []


def test_datasets_that_differ_only_in_case_pool_their_fields() -> None:
    # Whether two such names may coexist is validate_unique_names' question;
    # the Name Resolution checks must not warn about either one's own fields.
    document = _renamed_model()
    document["datasets"].append(
        {"name": "Orders", "source": "db.s.orders2", "primary_key": ["order_id"], "fields": [_field("oid", "k")]}
    )
    assert _field_reference_findings(document) == []


def test_a_field_passing_through_its_own_column_in_another_case_is_not_shadowing() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append(_field("Total_USD", "total_usd"))

    assert _field_reference_findings(document) == []


def test_fields_that_differ_only_in_case_compare_against_the_first_declared() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("Total_USD", "total_cents"),
        _field("total_eur", "total_usd * 0.9"),
    ]

    errors = _field_reference_findings(document)

    assert len(errors) == 1
    assert "not the field 'total_usd' defined as 'total_cents / 100.0'" in errors[0]


def test_a_column_named_like_a_unit_outside_the_unit_position_is_a_column() -> None:
    document = _renamed_model(
        metrics=[
            _metric("age", "SUM(DATEDIFF(day, ms, orders.total_usd))"),
            _metric("month_start", "MIN(DATE_TRUNC(month, d))"),
        ]
    )
    document["datasets"][0]["fields"] += [_field("q", "quarter_start"), _field("closed_at")]
    document["datasets"][0]["fields"].append(_field("open_days", "DATEDIFF(day, q, closed_at)"))

    errors = _field_reference_findings(document)

    assert [e.split(": ", 2)[2] for e in errors] == [
        "'ms' is not qualified; metric expressions refer to fields as dataset.field",
        "'d' is not qualified; metric expressions refer to fields as dataset.field",
        "'q' is the source column, not the field 'q' defined as 'quarter_start'",
    ]


def test_a_parser_that_knows_the_unit_leaves_the_date_arguments_as_columns() -> None:
    # Snowflake reads the unit itself and puts the last date argument where
    # the default parser puts the unit, so `d` must still be seen.
    document = _renamed_model(
        metrics=[
            _metric("ok", "SUM(DATEDIFF(day, orders.total_usd, orders.total_usd))", dialect="SNOWFLAKE"),
            _metric("bad", "SUM(DATEDIFF(day, orders.total_usd, d))", dialect="SNOWFLAKE"),
            _metric("unlisted", "SUM(DATEDIFF(nanoseconds, orders.total_usd, d))", dialect="SNOWFLAKE"),
        ]
    )

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == 2
    assert all("'d' is not qualified" in e for e in errors)


def test_metric_check_still_reports_a_bare_column_named_like_a_unit() -> None:
    document = _renamed_model(metrics=[_metric("days", "SUM(day)")])

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == 1
    assert "'day' is not qualified" in errors[0]


@pytest.mark.parametrize(
    "document",
    [
        {
            "version": "0.3.0.dev0",
            "name": "m",
            "datasets": None,
            "metrics": None,
            "relationships": None,
        },
        {
            "version": "0.3.0.dev0",
            "name": "m",
            "datasets": [
                {
                    "name": "orders",
                    "primary_key": [["a"]],
                    "fields": [{"name": "a", "expression": "a"}],
                },
                {"name": None, "fields": [{"name": "b", "expression": {"nonportable_dialects": None}}]},
            ],
            "metrics": [{"name": "m", "expression": "SUM(orders.a)"}, "not a metric"],
            "relationships": [{"name": "r", "from": ["orders"], "to": "orders", "to_columns": "a"}],
        },
    ],
)
def test_field_reference_checks_tolerate_shapes_the_schema_rejects(document) -> None:
    assert _field_reference_findings(document) == []


def test_cli_prints_reference_warnings_and_still_passes(run_validator) -> None:
    document = _renamed_model()
    document["metrics"][0]["expression"]["nonportable_dialects"][0]["expression"] = "SUM(total_usd)"

    exit_code, output = run_validator(document)

    assert exit_code == 0
    assert "Validation PASSED" in output
    assert (
        "[Reference] Warning: Metric 'total_revenue' in model 'm' (ANSI_SQL): 'total_usd' is not "
        "qualified; metric expressions refer to fields as dataset.field"
    ) in output


def test_metric_check_reads_the_portable_sql_form() -> None:
    document = _renamed_model(metrics=[{"name": "revenue", "expression": {"sql": "SUM(total_usd)"}}])

    errors = _VALIDATE.validate_metric_references(document)

    assert errors == [
        "[Reference] Warning: Metric 'revenue' in model 'm' (OSSIE_SQL_2026): 'total_usd' is not "
        "qualified; metric expressions refer to fields as dataset.field"
    ]


def test_metric_check_skips_an_ossie_sql_2026_dialect_entry() -> None:
    # A nonportable_dialects entry is opaque whatever its dialect, so only the
    # top-level `sql` is checked, not an OSSIE_SQL_2026 entry beside it.
    document = _renamed_model(
        metrics=[
            {
                "name": "revenue",
                "expression": {
                    "sql": "SUM(orders.total_usd)",
                    "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(total_usd)"}],
                },
            }
        ]
    )

    assert _VALIDATE.validate_metric_references(document) == []


def test_reference_checks_skip_a_dialect_this_validator_does_not_parse() -> None:
    # A dialect outside SQLGLOT_DIALECTS is carried, not read: validate_sql warns
    # once that it went unchecked, and these checks say nothing about it.
    document = _renamed_model(metrics=[_metric("revenue", "SUM(total_usd)", dialect="ACME_SQL")])
    document["datasets"][0]["fields"].append(_field("total_eur", "total_usd * 0.9", dialect="ACME_SQL"))

    assert _field_reference_findings(document) == []


def test_field_shadowing_check_reads_the_portable_sql_form() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"].append({"name": "total_eur", "expression": {"sql": "total_usd * 0.9"}})

    errors = _VALIDATE.validate_field_shadowing(document)

    assert errors == [
        "[Reference] Warning: Field 'orders.total_eur' in model 'm' (OSSIE_SQL_2026): 'total_usd' is "
        "the source column, not the field 'total_usd' defined as 'total_cents / 100.0'"
    ]


def test_metric_check_reads_the_end_date_of_datediff() -> None:
    document = _renamed_model(
        metrics=[
            _metric("age", "SUM(DATEDIFF(day, orders.total_usd, closed_at))"),
        ]
    )

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == 1
    assert "'closed_at' is not qualified" in errors[0]


def test_field_shadowing_check_reads_the_end_date_of_datediff() -> None:
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        _field("closed_at", "closed_ts"),
        _field("open_days", "DATEDIFF(day, opened_at, closed_at)"),
    ]

    errors = _VALIDATE.validate_field_shadowing(document)

    assert errors == [
        "[Reference] Warning: Field 'orders.open_days' in model 'm' (ANSI_SQL): 'closed_at' is the "
        "source column, not the field 'closed_at' defined as 'closed_ts'"
    ]


def test_validate_module_imports_without_sqlglot(monkeypatch) -> None:
    # A None entry in sys.modules makes `import sqlglot` raise ImportError, the
    # way a missing install does; the module must still load and say so.
    import sys

    for name in [m for m in sys.modules if m == "sqlglot" or m.startswith("sqlglot.")]:
        monkeypatch.setitem(sys.modules, name, None)
    spec = spec_from_file_location("ossie_validate_without_sqlglot", _VALIDATE_PATH)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.SQLGLOT_AVAILABLE is False


@pytest.mark.parametrize(
    "expression, dialect",
    [
        ("SUM(DATEDIFF(day, orders.total_usd, '2026-01-01'))", "ANSI_SQL"),
        ("SUM(DATEDIFF(day, orders.total_usd, 1))", "ANSI_SQL"),
        ("SUM(DATE_DIFF(orders.total_usd, orders.total_usd, ISOWEEK))", "BIGQUERY"),
        ("SUM(DATEDIFF(nanoseconds, orders.total_usd, orders.total_usd))", "SNOWFLAKE"),
        ("SUM(DATEDIFF(day, orders.total_usd, orders.d))", "ANSI_SQL"),
    ],
)
def test_a_literal_or_an_unlisted_unit_in_the_unit_slot_is_not_a_column(expression, dialect) -> None:
    # A literal the default parser leaves in `unit`, a unit alias the table lacks
    # under a parser that knows the function, and a declared column named like
    # a unit alias in the last slot: none of them is a bare column.
    document = _renamed_model(metrics=[_metric("x", expression, dialect=dialect)])
    document["datasets"][0]["fields"].append(_field("d", "delivered_at"))

    assert _VALIDATE.validate_metric_references(document) == []


def test_a_repeated_reference_is_reported_once_per_expression() -> None:
    document = _renamed_model(
        metrics=[
            _metric("ratio", "SUM(orders.zz) / COUNT(orders.zz)"),
            _metric("mean", "SUM(total_usd) / COUNT(total_usd)"),
        ]
    )

    errors = _VALIDATE.validate_metric_references(document)

    assert [e.split(": ", 2)[2] for e in errors] == [
        "'orders.zz' is not a declared field of dataset 'orders'",
        "'total_usd' is not qualified; metric expressions refer to fields as dataset.field",
    ]


@pytest.mark.parametrize(
    ("function", "dialect", "reported"),
    [("DATE_ADD", "ANSI_SQL", "'SHIPPED'"), ("DATEADD", "SNOWFLAKE", "'shipped'")],
)
def test_date_add_reads_its_unit_as_a_unit_and_its_date_as_a_column(function, dialect, reported) -> None:
    # The default parser keeps DATE_ADD's unit in `this` and its date in `unit`;
    # Snowflake's reads DATEADD's date into `this` and keeps its spelling.
    document = _renamed_model(
        metrics=[
            _metric("ok", f"MAX({function}(day, 1, orders.total_usd))", dialect=dialect),
            _metric("bad", f"MAX({function}(day, 1, shipped))", dialect=dialect),
        ]
    )

    errors = _VALIDATE.validate_metric_references(document)

    assert [e.split(": ", 2)[2] for e in errors] == [
        f"{reported} is not qualified; metric expressions refer to fields as dataset.field",
    ]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("SUM(DATEDIFF(x, orders.total_usd, z))", ["'x' is not qualified"]),
        ("SUM(DATEDIFF(orders.day, orders.total_usd, z))", ["'orders.day' is not a declared field"]),
    ],
    ids=["first-argument-not-a-unit", "first-argument-qualified"],
)
def test_the_unit_slot_is_read_back_only_behind_a_bare_unit(expression, expected) -> None:
    # Only a bare date-part name in `this` means the parser shifted the arguments.
    document = _renamed_model(metrics=[_metric("m1", expression)])

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == len(expected)
    assert all(want in got for want, got in zip(expected, errors, strict=False))


def test_field_shadowing_check_falls_back_past_an_empty_definition() -> None:
    # An empty ANSI_SQL entry gives nothing to compare, so the other dialect is read.
    document = _renamed_model()
    document["datasets"][0]["fields"] += [
        {
            "name": "total",
            "expression": {
                "nonportable_dialects": [
                    {"dialect": "ANSI_SQL", "expression": ""},
                    {"dialect": "SNOWFLAKE", "expression": "total_cents / 100"},
                ]
            },
        },
        _field("doubled", "total * 2"),
    ]

    errors = _VALIDATE.validate_field_shadowing(document)

    assert [e.split(": ", 2)[2] for e in errors] == [
        "'total' is the source column, not the field 'total' defined as 'total_cents / 100'",
    ]


@pytest.mark.parametrize("expression", ["MAX(DATE_ADD(d, 7))", "SUM(DATEDIFF(d, orders.total_usd))"])
def test_a_two_argument_date_function_reads_its_first_argument_as_a_column(expression) -> None:
    # With no unit slot filled, a name like `d` is the date, not a unit.
    document = _renamed_model(metrics=[_metric("m1", expression)])

    errors = _VALIDATE.validate_metric_references(document)

    assert len(errors) == 1
    assert "'d' is not qualified" in errors[0]


def test_postgres_and_redshift_are_parsed_as_sql() -> None:
    # Both are SQL dialects sqlglot reads, so an expression in either is
    # parsed the way SNOWFLAKE, BIGQUERY and DATABRICKS are, not skipped.
    assert _VALIDATE.SQLGLOT_DIALECTS["POSTGRES"] == "postgres"
    assert _VALIDATE.SQLGLOT_DIALECTS["REDSHIFT"] == "redshift"
    assert "POSTGRES" not in _VALIDATE.NON_SQL_DIALECTS
    assert "REDSHIFT" not in _VALIDATE.NON_SQL_DIALECTS


def _regex_match_document(dialect: str) -> dict:
    # `~` is the Postgres regular-expression match, which Redshift shares and
    # sqlglot's default reader rejects, so a dialect passing it shows its own
    # reader was used. (`::` and ILIKE parse under the default too.)
    body = "orders.status ~ '^deliv'"
    expression = {"nonportable_dialects": [{"dialect": dialect, "expression": body}]}
    dataset = {**_ORDERS, "fields": [{"name": "delivered", "expression": expression}]}
    return _document([dataset], [])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_regex_match_is_valid_sql_under_postgres() -> None:
    assert _VALIDATE.validate_sql(_regex_match_document("POSTGRES")) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_regex_match_is_valid_sql_under_redshift() -> None:
    assert _VALIDATE.validate_sql(_regex_match_document("REDSHIFT")) == []


def _is_error_not_warning(result: list) -> bool:
    # A registered dialect is parsed, so a body sqlglot cannot read is an error
    # rather than the unchecked-dialect warning an unregistered token gets.
    return result != [] and not any(isinstance(item, _VALIDATE.ValidationWarning) for item in result)


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_regex_match_is_invalid_under_ansi_sql() -> None:
    # The control for the two tests above: the same body under ANSI_SQL is an error.
    assert _is_error_not_warning(_VALIDATE.validate_sql(_regex_match_document("ANSI_SQL")))


def _unparseable_document(dialect: str) -> dict:
    expression = {"nonportable_dialects": [{"dialect": dialect, "expression": "SELECT FROM WHERE"}]}
    dataset = {**_ORDERS, "fields": [{"name": "broken", "expression": expression}]}
    return _document([dataset], [])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_invalid_sql_is_reported_under_postgres() -> None:
    assert _is_error_not_warning(_VALIDATE.validate_sql(_unparseable_document("POSTGRES")))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_invalid_sql_is_reported_under_redshift() -> None:
    assert _is_error_not_warning(_VALIDATE.validate_sql(_unparseable_document("REDSHIFT")))


def test_duckdb_is_parsed_as_sql() -> None:
    # DuckDB is a SQL dialect sqlglot reads, so an expression in it is parsed
    # with sqlglot's duckdb reader, not skipped.
    assert _VALIDATE.SQLGLOT_DIALECTS["DUCKDB"] == "duckdb"
    assert "DUCKDB" not in _VALIDATE.NON_SQL_DIALECTS


def _integer_division_document(dialect: str) -> dict:
    # `//` is DuckDB's integer division, which sqlglot's default reader
    # rejects, so a dialect passing it shows the duckdb reader was used.
    # (`::` casts and list literals parse under the default too.)
    body = "orders.amount_cents // 100"
    expression = {"nonportable_dialects": [{"dialect": dialect, "expression": body}]}
    dataset = {**_ORDERS, "fields": [{"name": "amount_dollars", "expression": expression}]}
    return _document([dataset], [])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_an_integer_division_is_valid_sql_under_duckdb() -> None:
    assert _VALIDATE.validate_sql(_integer_division_document("DUCKDB")) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_integer_division_is_invalid_under_ansi_sql() -> None:
    # The control for the test above: the same body under ANSI_SQL is an error.
    assert _is_error_not_warning(_VALIDATE.validate_sql(_integer_division_document("ANSI_SQL")))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_invalid_sql_is_reported_under_duckdb() -> None:
    assert _is_error_not_warning(_VALIDATE.validate_sql(_unparseable_document("DUCKDB")))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "install",
        "INSTALL",
        "SUM(install)",
        "install + 1",
        "install IS NULL",
        "SUM(force)",
        "map",
        "SUM(map)",
        "map IS NULL",
        "map['k']",
        "cardinality(map) + SUM(install)",
    ],
)
def test_a_duckdb_keyword_named_column_is_an_expression(expression: str) -> None:
    # DuckDB reads install, force and map as column names, while sqlglot's
    # duckdb reader takes them for the start of a statement or a map literal.
    assert _VALIDATE.validate_sql_expression(expression, "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", ["map {'a': 1}", "map(['a'], [1])", "x::MAP(VARCHAR, INTEGER)"])
def test_a_duckdb_map_literal_call_or_type_is_left_unquoted(expression: str) -> None:
    assert _VALIDATE.validate_sql_expression(expression, "DUCKDB", "ctx") is None


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    ["summarize", "SUM(lambda)", "positional", "install +", "SUM(install", "SUM(install) AS x", "install httpfs extra"],
)
def test_quoting_duckdb_keyword_columns_does_not_rescue_invalid_sql(expression: str) -> None:
    # summarize and lambda are reserved in DuckDB and positional is not a
    # column name there; the rest are invalid with the keyword quoted too.
    assert _VALIDATE.validate_sql_expression(expression, "DUCKDB", "ctx").startswith("[SQL] ctx: ")


def _duckdb_tags_metric(sql: str) -> dict:
    """Return the model with a DUCKDB list field, tags, and one metric on orders."""
    return _orders_with(
        fields=[{"name": "tags", "expression": _ds_expr("tags", "DUCKDB")}],
        metrics=[{"name": "x", "expression": _ds_expr(sql, "DUCKDB")}],
    )


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "sql",
    [
        "SUM(len([t FOR t IN tags IF t = 'x']))",
        "SUM(len([T FOR t IN tags]))",
        "SUM(len([t FOR t, i IN tags IF i > 1]))",
        "SUM(len([[u FOR u IN t] FOR t IN tags]))",
    ],
)
def test_a_list_comprehension_variable_is_not_a_field(sql: str) -> None:
    assert _VALIDATE.validate_metric_scoping(_duckdb_tags_metric(sql)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "sql",
    [
        "SUM(len([t || ghost FOR t IN tags]))",
        "SUM(len([t FOR t IN ghost]))",
        "SUM(len([t FOR t IN tags IF ghost]))",
    ],
)
def test_a_column_beside_a_list_comprehension_variable_is_still_checked(sql: str) -> None:
    errors = _VALIDATE.validate_metric_scoping(_duckdb_tags_metric(sql))

    assert len(errors) == 1, errors
    assert "references undeclared field(s) 'ghost'." in errors[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("dialects", "fragment"),
    [
        ([("DUCKDB", "SUM(amount // 100)"), ("DATABRICKS", "SUM(amount DIV 1000)")], "arithmetic constants differ"),
        ([("DUCKDB", "SUM(amount % 7)"), ("ANSI_SQL", "SUM(MOD(amount, 8))")], "arithmetic constants differ"),
        ([("DUCKDB", "fsum(amount)"), ("ANSI_SQL", "AVG(amount)")], "aggregate functions differ"),
    ],
)
def test_duckdb_metric_drift_is_reported(core_schema, offline, dialects, fragment):
    errors = _VALIDATE.validate_document(_metric_model("revenue", dialects), core_schema)

    assert any("[Drift]" in warning and fragment in warning for warning in _warning_text(errors))


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "dialects",
    [
        [("DUCKDB", "SUM(amount // 100)"), ("ANSI_SQL", "SUM(FLOOR(amount / 100))")],
        [("DUCKDB", "SUM(amount % 7)"), ("ANSI_SQL", "SUM(MOD(amount, 7))")],
        [("DUCKDB", "count_star()"), ("ANSI_SQL", "COUNT(*)")],
        [("DUCKDB", "fsum(amount)"), ("ANSI_SQL", "SUM(amount)")],
        [("DUCKDB", "kahan_sum(amount)"), ("ANSI_SQL", "SUM(amount)")],
        [("DUCKDB", "favg(DISTINCT amount)"), ("ANSI_SQL", "AVG(DISTINCT amount)")],
    ],
)
def test_duckdb_metric_spellings_that_agree_are_not_drift(core_schema, offline, dialects):
    errors = _VALIDATE.validate_document(_metric_model("revenue", dialects), core_schema)

    assert not any("[Drift]" in warning for warning in _warning_text(errors))


# ── Portable expressions are expressions, not queries ──────────────────────────


def _metric_document(expression: str, dialect: str = "OSSIE_SQL_2026") -> dict:
    document = _document([_ORDERS], [])
    document["metrics"] = [_metric("m1", expression, dialect)]
    return document


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression, reported",
    [
        ("(SELECT SUM(orders.customer_id) FROM orders)", "contains a subquery"),
        ("SUM(orders.customer_id) + (SELECT 1)", "contains a subquery"),
        ("SELECT SUM(orders.customer_id) FROM orders", "contains a FROM clause"),
        ("SELECT SUM(orders.customer_id) WHERE orders.product_id = 1", "contains a WHERE clause"),
        ("SELECT SUM(orders.customer_id) FROM orders GROUP BY orders.product_id", "contains a FROM clause"),
        # Every clause on the root SELECT is named from the sqlglot argument that holds it (review of #698).
        ("WITH t AS (SELECT 1) SELECT 1", "contains a WITH clause"),
        ("SELECT SUM(orders.customer_id) OVER w WINDOW w AS (PARTITION BY orders.product_id)", "contains a WINDOW clause"),
        ("SELECT SUM(orders.customer_id) LATERAL VIEW explode(orders.product_id) t AS b", "contains a LATERAL VIEW clause"),
        ("SELECT SUM(orders.customer_id) INTO t", "contains an INTO clause"),
        ("SELECT SUM(orders.customer_id) CLUSTER BY orders.product_id", "contains a CLUSTER BY clause"),
        ("SELECT SUM(orders.customer_id) SORT BY orders.product_id", "contains a SORT BY clause"),
        ("SELECT SUM(orders.customer_id) DISTRIBUTE BY orders.product_id", "contains a DISTRIBUTE BY clause"),
        ("SELECT DISTINCT orders.customer_id", "contains a DISTINCT clause"),
        ("SUM(orders.customer_id) UNION SELECT 1", "is a set operation (UNION)"),
        ("SUM(orders.customer_id) INTERSECT SELECT 1", "is a set operation (INTERSECT)"),
        ("SUM(orders.customer_id) EXCEPT SELECT 1", "is a set operation (EXCEPT)"),
        ("orders.product_id IN (SELECT 1)", "contains a subquery"),
        ("SELECT SUM(orders.customer_id) FOR UPDATE", "contains a locking clause"),
        # One expression, so a second projection is a projection list.
        ("SELECT SUM(orders.customer_id), SUM(orders.product_id)", "holds 2 expressions"),
        ("SELECT SUM(orders.customer_id), SUM(orders.product_id) FROM orders", "contains a FROM clause"),
        # A VALUES list is a query with no SELECT under it.
        ("SUM(orders.customer_id) * (VALUES (2))", "contains a subquery"),
        ("orders.product_id = ANY (VALUES 1)", "contains a subquery"),
        ("EXISTS (VALUES (1))", "contains a subquery"),
        ("VALUES (1)", "is a VALUES list"),
    ],
)
def test_a_portable_expression_that_is_a_query_is_an_error(expression: str, reported: str) -> None:
    result = _VALIDATE.validate_sql(_metric_document(expression))
    assert _is_error_not_warning(result)
    assert len(result) == 1
    assert reported in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression, reported",
    [
        ("EXISTS (SELECT * FROM orders WHERE orders.customer_id = 1)", "contains a subquery"),
        ("(SELECT SUM(orders.customer_id) AS total FROM orders)", "contains a subquery"),
        ("orders.product_id IN (SELECT ROW_NUMBER() FROM orders)", "contains a subquery"),
        ("SELECT * FROM a UNION SELECT * FROM b", "is a set operation (UNION)"),
    ],
)
def test_a_portable_query_is_named_before_the_constructs_inside_it(expression: str, reported: str) -> None:
    # The `*`, the alias and the unwindowed ROW_NUMBER are inside the query, so
    # removing the query is the fix and the error names it (follow-up to #698).
    result = _VALIDATE.validate_sql(_metric_document(expression))
    assert len(result) == 1
    assert reported in result[0]


_EXPRESSIONS_BEHIND_A_SELECT = [
    "SELECT SUM(orders.customer_id)",
    "SELECT orders.customer_id",
    "SELECT orders.customer_id AS total",
    "select sum(orders.customer_id)",
    "SELECT SUM(orders.customer_id);",
    "SELECT SUM(orders.customer_id); -- total",
    "-- total\nSELECT SUM(orders.customer_id)",
]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", _EXPRESSIONS_BEHIND_A_SELECT)
def test_a_portable_expression_written_behind_a_select_is_rejected(expression: str) -> None:
    """Reject a SELECT the author wrote, even with one projection and no clause.

    That tree is the one the `SELECT {expr}` wrapper produces, so the tree cannot
    say who wrote the SELECT. The parse can: text that parses alone was not
    wrapped. expression_language.md lists SELECT under Not Supported in
    Expressions.
    """
    result = _VALIDATE.validate_sql(_metric_document(expression, "OSSIE_SQL_2026"))
    assert _is_error_not_warning(result)
    assert len(result) == 1
    assert "is written as a SELECT" in result[0]
    assert "Metric 'm1'" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["SNOWFLAKE", "ANSI_SQL"])
@pytest.mark.parametrize("expression", _EXPRESSIONS_BEHIND_A_SELECT)
def test_an_expression_behind_a_select_in_another_dialect_is_not_shape_checked(expression: str, dialect: str) -> None:
    assert _VALIDATE.validate_sql(_metric_document(expression, dialect)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    ["SUM(orders.customer_id)", "comment IS NOT NULL", "drop * 2", "commit"],
    ids=["parses-alone", "select-wrap", "first-token-quoted", "keyword-column"],
)
def test_a_portable_expression_the_validator_wraps_itself_still_passes(expression: str) -> None:
    """The SELECT the validator adds to parse an expression is not the author's."""
    assert _VALIDATE.validate_sql_expression(expression, "OSSIE_SQL_2026", "ctx") is None


_QUERIES_WITHOUT_SELECT = [
    ("SUM(orders.customer_id) FROM orders", "contains a FROM clause"),
    ("SUM(orders.customer_id) WHERE orders.product_id = 1", "contains a WHERE clause"),
    ("SUM(orders.customer_id) FROM orders GROUP BY orders.product_id", "contains a FROM clause"),
    ("SUM(orders.customer_id) OVER w WINDOW w AS (PARTITION BY orders.product_id)", "contains a WINDOW clause"),
    ("SUM(orders.customer_id) LATERAL VIEW explode(orders.product_id) t AS b", "contains a LATERAL VIEW clause"),
    ("SUM(orders.customer_id) INTO t", "contains an INTO clause"),
    ("SUM(orders.customer_id) CLUSTER BY orders.product_id", "contains a CLUSTER BY clause"),
    ("SUM(orders.customer_id) SORT BY orders.product_id", "contains a SORT BY clause"),
    ("SUM(orders.customer_id) DISTRIBUTE BY orders.product_id", "contains a DISTRIBUTE BY clause"),
    ("SUM(orders.customer_id) FOR UPDATE", "contains a locking clause"),
    ("SUM(orders.customer_id), SUM(orders.product_id)", "holds 2 expressions"),
    ("SUM(orders.customer_id), SUM(orders.product_id) FROM orders", "contains a FROM clause"),
]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(("fragment", "reported"), _QUERIES_WITHOUT_SELECT)
def test_a_portable_query_written_without_its_select_is_named_too(fragment: str, reported: str) -> None:
    """Name what made a fragment a query in the portable dialect.

    The text parses only once it is wrapped in SELECT and the result is more
    than one bare projection, which the statement check from #647 rejects. In
    the portable dialect that error says what made the text a query, as it does
    for the same query written in full in the test above.
    """
    result = _VALIDATE.validate_sql(_metric_document(fragment, "OSSIE_SQL_2026"))
    assert _is_error_not_warning(result)
    assert len(result) == 1
    assert reported in result[0]
    assert "found a statement" not in result[0]
    assert "Metric 'm1'" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("fragment", [fragment for fragment, _ in _QUERIES_WITHOUT_SELECT])
def test_a_query_written_without_its_select_stays_a_statement_in_another_dialect(fragment: str) -> None:
    """Keep #647's statement error in ANSI_SQL.

    The specification defines no expression language for ANSI_SQL, so the error
    is left as it is there.
    """
    result = _VALIDATE.validate_sql(_metric_document(fragment, "ANSI_SQL"))
    assert _is_error_not_warning(result)
    assert len(result) == 1
    assert "expected an expression, found a statement" in result[0]
    assert "Metric 'm1'" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "expression",
    [
        "SUM(orders.customer_id) FILTER (WHERE orders.product_id = 1)",
        "COUNT(*) FILTER (WHERE orders.product_id IN (1, 2))",
        "COUNT(DISTINCT orders.customer_id) FILTER (WHERE orders.product_id IS NOT NULL)",
        "SUM(orders.customer_id) OVER (PARTITION BY orders.product_id ORDER BY orders.variant_id)",
        "CASE WHEN orders.product_id = 1 THEN orders.customer_id ELSE 0 END",
        "CAST(SUM(orders.customer_id) AS DECIMAL) / NULLIF(COUNT(orders.product_id), 0)",
        "orders.customer_id",
        "SUM(orders.customer_id) OVER (ORDER BY orders.variant_id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)",
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY orders.customer_id)",
        "STRING_AGG(CAST(orders.customer_id AS VARCHAR), ',' ORDER BY orders.customer_id)",
        "ARRAY_AGG(orders.customer_id ORDER BY orders.variant_id)",
        "orders.product_id IN (1, 2)",
        "COALESCE(orders.customer_id, orders.product_id)",
        # A comment after the last semicolon is not a second statement.
        "SUM(orders.customer_id); -- the order count",
        "SUM(orders.customer_id) /* orders */;",
    ],
)
def test_filters_windows_and_scalars_are_expressions(expression: str) -> None:
    assert _VALIDATE.validate_sql(_metric_document(expression)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("dialect", ["SNOWFLAKE", "ANSI_SQL"])
def test_a_query_in_another_dialect_is_not_shape_checked(dialect: str) -> None:
    # expression_language.md governs OSSIE_SQL_2026 alone; every other dialect is opaque
    # to Ossie (extensions/dialects.md), ANSI_SQL included.
    assert _VALIDATE.validate_sql(_metric_document("(SELECT SUM(customer_id) FROM orders)", dialect)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_only_semicolons_and_a_comment_is_an_empty_expression() -> None:
    result = _VALIDATE.validate_sql(_metric_document("; -- nothing here"))
    assert _is_error_not_warning(result)
    assert "expression is empty" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_field_expression_is_shape_checked_too() -> None:
    document = _document([_ORDERS], [])
    document["datasets"][0]["fields"].append(_field("total", "(SELECT 1)", "OSSIE_SQL_2026"))
    result = _VALIDATE.validate_sql(document)
    assert _is_error_not_warning(result)
    assert "Field 'orders.total'" in result[0]


# ── A dataset source written as a query parses ─────────────────────────────────


def _source_document(source: str) -> dict:
    return _document([{**_ORDERS, "source": source}], [])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    "source",
    [
        "db.s.orders",
        "SELECT customer_id, product_id, variant_id FROM db.s.orders WHERE product_id IS NOT NULL",
        "(SELECT customer_id, product_id, variant_id FROM db.s.orders)",
        "WITH o AS (SELECT * FROM db.s.orders) SELECT * FROM o",
        "-- the orders with a product\nSELECT customer_id FROM db.s.orders WHERE product_id IS NOT NULL",
        "/* orders */ SELECT customer_id FROM db.s.orders",
        "((SELECT customer_id FROM db.s.orders))",
        # A comment after the last semicolon is not a second statement.
        "SELECT customer_id FROM db.s.orders;\n-- end of query",
        "SELECT customer_id FROM db.s.orders; /* end */",
        # Not read as queries, so not parsed.
        "VALUES (1), (2)",
        "TABLE db.s.orders",
    ],
)
def test_a_table_reference_or_a_query_that_parses_is_accepted(source: str) -> None:
    assert _VALIDATE.validate_dataset_sources(_source_document(source)) == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_query_source_that_does_not_parse_is_a_warning() -> None:
    result = _VALIDATE.validate_dataset_sources(_source_document("SELECT customer_id FROM WHERE ((("))
    assert len(result) == 1
    assert isinstance(result[0], _VALIDATE.ValidationWarning)
    assert "Dataset 'orders'" in result[0]
    assert "source query does not parse" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_vendor_query_the_default_reader_cannot_read_names_the_reader() -> None:
    """Name the reader, so a BigQuery query reported here is not taken for a broken one."""
    result = _VALIDATE.validate_dataset_sources(_source_document("select * from `ecommerce`.`users`"))
    assert len(result) == 1
    assert isinstance(result[0], _VALIDATE.ValidationWarning)
    assert "source query does not parse with the default reader" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_query_source_behind_a_leading_comment_is_still_checked() -> None:
    result = _VALIDATE.validate_dataset_sources(_source_document("-- note\nSELECT customer_id FROM WHERE ((("))
    assert len(result) == 1
    assert "source query does not parse" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_source_holding_two_statements_is_a_warning() -> None:
    result = _VALIDATE.validate_dataset_sources(_source_document("SELECT 1; SELECT 2"))
    assert len(result) == 1
    assert "more than one statement" in result[0]


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_dataset_sources_are_checked_by_validate_document(core_schema: dict) -> None:
    document = _source_document("SELECT customer_id FROM WHERE (((")
    result = _VALIDATE.validate_document(document, core_schema)
    assert any("source query does not parse" in item for item in result)


class _CollectRecords(logging.Handler):
    """Keeps whatever sqlglot's own logger still emits."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextlib.contextmanager
def _sqlglot_log():
    """Collect sqlglot's log records, with its logger pinned at WARNING.

    The handler hangs off sqlglot's own logger rather than the root one, so
    what arrives is what that logger's level allowed through, which is the
    thing under test. The level is pinned rather than left to whatever the
    session configured, so a warning would certainly be emitted if nothing
    held it back.
    """
    logger = logging.getLogger("sqlglot")
    handler = _CollectRecords()
    previous = logger.level
    logger.setLevel(logging.WARNING)
    logger.addHandler(handler)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)


# Columns named with a SQL keyword. sqlglot parses neither as an expression:
# it falls back to Command and says so, and validate.py reads both as columns
# anyway, the first by quoting the keyword, the second through SELECT {expr}.
_KEYWORD_COLUMN_EXPRESSIONS = ("drop * 2", "comment IS NOT NULL")


def _keyword_column_document() -> dict:
    fields = [_field(f"f{index}", expression) for index, expression in enumerate(_KEYWORD_COLUMN_EXPRESSIONS)]
    return _document([{**_ORDERS, "fields": fields}], [])


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize("expression", _KEYWORD_COLUMN_EXPRESSIONS)
def test_sqlglot_warns_about_a_keyword_named_column_on_its_own(expression: str) -> None:
    """The control: these are the parses the validator has to keep quiet.

    Without this, the tests below would still pass on the day sqlglot stops
    warning, and would no longer be checking anything.
    """
    with _sqlglot_log() as records:
        _VALIDATE.sqlglot.parse(expression)

    assert [record.getMessage() for record in records] != []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_keyword_named_column_validates_without_a_parser_warning() -> None:
    document = _keyword_column_document()

    with _sqlglot_log() as records:
        findings = _VALIDATE.validate_sql(document)

    assert findings == []
    assert [record.getMessage() for record in records] == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_an_emptiness_check_leaves_no_parser_warning() -> None:
    # The mapping checks read an expression through this, and a keyword-named
    # column is no emptier than any other.
    with _sqlglot_log() as records:
        empty = _VALIDATE.expression_is_empty("drop * 2")

    assert empty is False
    assert [record.getMessage() for record in records] == []


# Predicates that sqlglot's default dialect cannot write as they are. The drift
# check writes an operand in that dialect to compare it, and sqlglot then warns:
# about the format of TO_CHAR, and from 30.32.0 about a lambda in EXISTS.
@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
@pytest.mark.parametrize(
    ("dialect", "predicate"),
    [
        ("SNOWFLAKE", "TO_CHAR(d, 'YYYY') = '2024'"),
        ("DATABRICKS", "EXISTS(tags, t -> STARTSWITH(t, 'x'))"),
    ],
)
def test_the_drift_check_leaves_no_warning_from_the_default_dialect(core_schema, offline, dialect, predicate) -> None:
    with _sqlglot_log() as control:
        _VALIDATE.sqlglot.parse_one(predicate, read=dialect.lower()).sql()
    if not control:
        # Otherwise the assertion below would hold with nothing to hold back.
        pytest.skip("this sqlglot writes the predicate in its default dialect without a warning")
    dialects = [
        (dialect, f"SUM(amt) FILTER (WHERE {predicate})"),
        ("ANSI_SQL", "SUM(amt) FILTER (WHERE status = 'A')"),
    ]

    with _sqlglot_log() as records:
        errors = _VALIDATE.validate_document(_metric_model("revenue", dialects), core_schema)

    assert any("[Drift]" in error for error in _warning_text(errors))
    assert [record.getMessage() for record in records] == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_drift_check_holds_back_a_warning_from_writing_an_operand(core_schema, offline, monkeypatch) -> None:
    # The same, whichever constructs the installed sqlglot warns about.
    comparison_operand = _VALIDATE._comparison_operand

    def warn_then_write(node):
        logging.getLogger("sqlglot").warning("the default dialect has no such construct")
        return comparison_operand(node)

    monkeypatch.setattr(_VALIDATE, "_comparison_operand", warn_then_write)
    dialects = [
        ("ANSI_SQL", "SUM(amt) FILTER (WHERE status = 'A')"),
        ("SNOWFLAKE", "SUM(amt) FILTER (WHERE status = 'B')"),
    ]

    with _sqlglot_log() as records:
        errors = _VALIDATE.validate_document(_metric_model("revenue", dialects), core_schema)

    assert any("[Drift]" in error for error in _warning_text(errors))
    assert [record.getMessage() for record in records] == []


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_the_sqlglot_logger_is_left_as_it_was_found() -> None:
    # Quieting the probes must not outlive them: whoever imports this module
    # keeps the logging they configured.
    logger = logging.getLogger("sqlglot")
    before = logger.level

    _VALIDATE.validate_sql(_keyword_column_document())

    assert logger.level == before


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_another_thread_keeps_its_sqlglot_warnings_while_one_probes(monkeypatch) -> None:
    """Quieting a probe must not reach past the thread doing it.

    Holding a shared logger level down would silence sqlglot for the whole
    process while any one validation ran, so a caller validating documents in
    a pool, or using sqlglot for anything of its own, would lose warnings it
    never asked to lose.

    The worker is stopped inside a probe, on its first parse, and both threads
    log while it is held there. That the worker's own message is dropped is
    what proves it really is inside a probe, so the other assertion cannot
    pass by looking at the wrong moment.
    """
    probing = threading.Event()
    release = threading.Event()
    parse_one = _VALIDATE.sqlglot.parse_one

    def stop_in_the_first_probe(*args, **kwargs):
        if not probing.is_set():
            logging.getLogger("sqlglot").warning("the worker, mid-probe")
            probing.set()
            assert release.wait(10), "the test never released the worker"
        return parse_one(*args, **kwargs)

    monkeypatch.setattr(_VALIDATE.sqlglot, "parse_one", stop_in_the_first_probe)
    worker = threading.Thread(target=_VALIDATE.validate_sql, args=(_keyword_column_document(),), daemon=True)

    with _sqlglot_log() as records:
        worker.start()
        try:
            assert probing.wait(10), "the worker never reached a probe"
            logging.getLogger("sqlglot").warning("this thread, probing nothing")
        finally:
            release.set()
            worker.join(10)
        messages = [record.getMessage() for record in records]

    assert "this thread, probing nothing" in messages
    assert "the worker, mid-probe" not in messages


@pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")
def test_a_validation_that_finishes_does_not_unquiet_one_still_running(monkeypatch) -> None:
    """Two probes overlapping must not hand each other the wrong state back.

    Threads that each saved and restored a shared logger level would restore
    each other's. `first` saves the level it found, `second` saves the one
    `first` had already set, so when `first` finishes it unquiets `second`
    mid-probe, and when `second` finishes it leaves sqlglot quiet for the rest
    of the process.

    Each thread is stopped inside its own probe, on its first parse, and let
    out in the order that does the damage: `second` enters while `first` is
    still inside, and `first` finishes while `second` is still inside.
    """
    inside = {name: threading.Event() for name in ("first", "second")}
    first_finished = threading.Event()
    parse_one = _VALIDATE.sqlglot.parse_one

    def stop_in_the_first_probe(*args, **kwargs):
        name = threading.current_thread().name
        if name in inside and not inside[name].is_set():
            inside[name].set()
            if name == "first":
                # Hold the outer probe open until the inner one has started.
                assert inside["second"].wait(10), "second never reached a probe"
            else:
                # Report from inside a probe that outlived the other one.
                assert first_finished.wait(10), "first never finished"
                logging.getLogger("sqlglot").warning("second, still probing")
        return parse_one(*args, **kwargs)

    monkeypatch.setattr(_VALIDATE.sqlglot, "parse_one", stop_in_the_first_probe)
    document = _keyword_column_document()

    def validate_then(signal=None):
        _VALIDATE.validate_sql(document)
        if signal is not None:
            signal.set()

    first = threading.Thread(target=validate_then, args=(first_finished,), name="first", daemon=True)
    second = threading.Thread(target=validate_then, name="second", daemon=True)

    with _sqlglot_log() as records:
        first.start()
        assert inside["first"].wait(10), "first never reached a probe"
        second.start()
        first.join(10)
        second.join(10)
        assert not first.is_alive() and not second.is_alive()
        level_after = logging.getLogger("sqlglot").level

    assert [record.getMessage() for record in records] == []
    assert level_after == logging.WARNING
