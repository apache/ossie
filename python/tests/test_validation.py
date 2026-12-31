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

import logging
from collections.abc import Callable
from contextlib import contextmanager

import pytest
import yaml
from pydantic import ValidationError

from ossie import (
    OssieAIContextObject,
    OssieDataset,
    OssieDialect,
    OssieDialectExpression,
    OssieDimension,
    OssieExpression,
    OssieField,
    OssieMetric,
    OssieNonportableExtension,
    OssieRelationship,
    OssieSemanticModel,
)

# ---------------------------------------------------------------------------
# Missing required fields
# ---------------------------------------------------------------------------


def test_dataset_missing_required() -> None:
    with pytest.raises(ValidationError):
        OssieDataset()


def test_field_missing_name(make_expression: Callable[[str], OssieExpression]) -> None:
    with pytest.raises(ValidationError):
        OssieField(expression=make_expression("order_id"))


def test_field_missing_expression() -> None:
    with pytest.raises(ValidationError):
        OssieField(name="order_id")


def test_relationship_missing_name() -> None:
    with pytest.raises(ValidationError):
        OssieRelationship(
            **{"from": "orders"},
            to="customers",
            from_columns=["customer_id"],
            to_columns=["id"],
        )


def test_relationship_missing_from() -> None:
    with pytest.raises(ValidationError):
        OssieRelationship(
            name="order_customer",
            to="customers",
            from_columns=["customer_id"],
            to_columns=["id"],
        )


def test_relationship_missing_to() -> None:
    with pytest.raises(ValidationError):
        OssieRelationship(
            name="order_customer",
            **{"from": "orders"},
            from_columns=["customer_id"],
            to_columns=["id"],
        )


def test_relationship_missing_from_columns() -> None:
    with pytest.raises(ValidationError):
        OssieRelationship(
            name="order_customer",
            **{"from": "orders"},
            to="customers",
            to_columns=["id"],
        )


def test_relationship_missing_to_columns() -> None:
    with pytest.raises(ValidationError):
        OssieRelationship(
            name="order_customer",
            **{"from": "orders"},
            to="customers",
            from_columns=["customer_id"],
        )


def test_metric_missing_name(make_expression: Callable[[str], OssieExpression]) -> None:
    with pytest.raises(ValidationError):
        OssieMetric(expression=make_expression("order_id"))


def test_metric_missing_expression() -> None:
    with pytest.raises(ValidationError):
        OssieMetric(name="total_sales")


def test_semantic_model_missing_name() -> None:
    with pytest.raises(ValidationError):
        OssieSemanticModel(datasets=[OssieDataset(name="orders", source="database.schema.orders")])


def test_semantic_model_missing_datasets() -> None:
    with pytest.raises(ValidationError):
        OssieSemanticModel(name="sales_model")


def test_nonportable_extension_missing_vendor_name() -> None:
    with pytest.raises(ValidationError):
        OssieNonportableExtension(data={})


def test_nonportable_extension_missing_data() -> None:
    with pytest.raises(ValidationError):
        OssieNonportableExtension(vendor_name="ASF")


@pytest.mark.parametrize("data", ['{"id": "model-1"}', ["id"], 1, None])
def test_nonportable_extension_rejects_non_object_data(data: object) -> None:
    with pytest.raises(ValidationError):
        OssieNonportableExtension(vendor_name="ASF", data=data)


def test_nonportable_extension_accepts_empty_object_data() -> None:
    assert OssieNonportableExtension(vendor_name="ASF", data={}).data == {}


def test_dialect_expression_missing_dialect() -> None:
    with pytest.raises(ValidationError):
        OssieDialectExpression(expression="order_id")


def test_dialect_expression_missing_expression() -> None:
    with pytest.raises(ValidationError):
        OssieDialectExpression(dialect=OssieDialect.ANSI_SQL)


def test_expression_requires_sql_or_dialects() -> None:
    # Neither the portable `sql` nor `nonportable_dialects`: rejected (schema anyOf).
    with pytest.raises(ValidationError):
        OssieExpression()


def test_expression_portable_only_is_valid() -> None:
    expr = OssieExpression(sql="c_first_name || ' ' || c_last_name")
    assert expr.sql == "c_first_name || ' ' || c_last_name"
    assert expr.nonportable_dialects is None


def test_expression_dialects_only_is_valid() -> None:
    # `nonportable_dialects` alone, with no portable `sql`, is accepted.
    expr = OssieExpression(nonportable_dialects=[OssieDialectExpression(dialect="ANSI_SQL", expression="x")])
    assert expr.sql is None
    assert expr.nonportable_dialects == [OssieDialectExpression(dialect="ANSI_SQL", expression="x")]


def test_expression_both_present_is_valid() -> None:
    expr = OssieExpression(
        sql="x",
        nonportable_dialects=[OssieDialectExpression(dialect="ANSI_SQL", expression="x")],
    )
    assert expr.sql == "x"
    assert expr.nonportable_dialects == [OssieDialectExpression(dialect="ANSI_SQL", expression="x")]


def test_expression_empty_dialects_is_rejected() -> None:
    # An explicitly empty `nonportable_dialects` list fails min_length even without a portable form.
    with pytest.raises(ValidationError):
        OssieExpression(nonportable_dialects=[])


def test_expression_empty_sql_is_rejected() -> None:
    # `sql` has min_length 1, matching the schema, so an empty portable form is rejected.
    with pytest.raises(ValidationError):
        OssieExpression(sql="")


@pytest.mark.parametrize("blank", ["   ", "\n"])
def test_expression_whitespace_sql_is_rejected(blank: str) -> None:
    with pytest.raises(ValidationError, match="expression is empty"):
        OssieExpression(sql=blank)


@pytest.mark.parametrize(
    "blank",
    [";", ";;", "-- comment only", "/* comment only */", "; -- comment", "/* only */;"],
)
def test_expression_comment_or_semicolon_sql_is_rejected(blank: str) -> None:
    pytest.importorskip("sqlglot")
    with pytest.raises(ValidationError, match="expression is empty"):
        OssieExpression(sql=blank)


@pytest.mark.parametrize("sql", ["'-- value'", "/* only */ 1"])
def test_expression_comment_lookalike_sql_is_kept(sql: str) -> None:
    pytest.importorskip("sqlglot")
    assert OssieExpression(sql=sql).sql == sql


def test_dialect_expression_empty_dialect_is_rejected() -> None:
    # `dialect` has min_length 1, matching the schema, so an empty dialect is rejected.
    with pytest.raises(ValidationError):
        OssieDialectExpression(dialect="", expression="order_id")


def test_dialect_expression_empty_expression_is_rejected() -> None:
    # The per-dialect `expression` has min_length 1, matching the schema.
    with pytest.raises(ValidationError):
        OssieDialectExpression(dialect="ANSI_SQL", expression="")


@pytest.mark.parametrize("blank", ["   ", "\n"])
def test_dialect_expression_whitespace_is_rejected(blank: str) -> None:
    with pytest.raises(ValidationError, match="expression is empty"):
        OssieDialectExpression(dialect="ANSI_SQL", expression=blank)


@pytest.mark.parametrize(
    ("dialect", "expression"),
    [("MYSQL", "--price"), ("DAX", "-- x"), ("ACME", "-- x"), ("SNOWFLAKE", "// todo")],
)
def test_dialect_expression_is_opaque(dialect: str, expression: str) -> None:
    # `--price` is two minus signs in MySQL, so no SQL dialect is assumed here.
    entry = OssieDialectExpression(dialect=dialect, expression=expression)
    assert entry.expression == expression


def test_expression_keeps_opaque_mysql_dialect_entry() -> None:
    expr = OssieExpression(
        sql="price",
        nonportable_dialects=[{"dialect": "MYSQL", "expression": "--price"}],
    )
    assert expr.sql == "price"
    assert expr.nonportable_dialects is not None
    assert expr.nonportable_dialects[0].expression == "--price"


@contextmanager
def _sqlglot_log():
    logger = logging.getLogger("sqlglot")
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Collect()
    previous = logger.level
    logger.setLevel(logging.WARNING)
    logger.addHandler(handler)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)


def test_sqlglot_warns_about_drop_star_on_its_own() -> None:
    sqlglot = pytest.importorskip("sqlglot")
    with _sqlglot_log() as records:
        sqlglot.parse("drop * 2")
    assert [record.getMessage() for record in records] != []


def test_keyword_column_sql_emptiness_leaves_no_parser_warning() -> None:
    pytest.importorskip("sqlglot")
    with _sqlglot_log() as records:
        expr = OssieExpression(sql="drop * 2")
    assert expr.sql == "drop * 2"
    assert [record.getMessage() for record in records] == []


def test_nonportable_extension_empty_vendor_name_is_rejected() -> None:
    # `vendor_name` has min_length 1, matching the schema.
    with pytest.raises(ValidationError):
        OssieNonportableExtension(vendor_name="", data={})


def test_free_form_dialect_in_expression() -> None:
    # `dialect` is free-form: an unknown value is accepted and preserved.
    dialect_expr = OssieDialectExpression(dialect="DB_DIALECT", expression="order_id")
    assert dialect_expr.dialect == "DB_DIALECT"


# ---------------------------------------------------------------------------
# Frozen models
# ---------------------------------------------------------------------------


def test_frozen_dataset() -> None:
    dataset = OssieDataset(name="orders", source="database.schema.orders")
    with pytest.raises(ValidationError):
        dataset.name = "other"


def test_frozen_field(make_expression: Callable[[str], OssieExpression]) -> None:
    field = OssieField(
        name="order_id",
        expression=make_expression("order_id"),
    )
    with pytest.raises(ValidationError):
        field.name = "other"


def test_frozen_document(document_data: dict) -> None:
    document = OssieSemanticModel.model_validate(document_data)
    with pytest.raises(ValidationError):
        document.version = "new.version"


def test_frozen_relationship() -> None:
    relationship = OssieRelationship(
        name="order_customer",
        **{"from": "orders"},
        to="customers",
        from_columns=["customer_id"],
        to_columns=["id"],
    )
    with pytest.raises(ValidationError):
        relationship.name = "other"


def test_frozen_ai_context_object() -> None:
    ai_ctx = OssieAIContextObject(instructions="Use this field for filtering")
    with pytest.raises(ValidationError):
        ai_ctx.instructions = "Updated instructions"


def test_frozen_nonportable_extension() -> None:
    custom_ext = OssieNonportableExtension(vendor_name="ASF", data={})
    with pytest.raises(ValidationError):
        custom_ext.vendor_name = "other"


def test_frozen_dialect_expression() -> None:
    dialect_expr = OssieDialectExpression(dialect=OssieDialect.ANSI_SQL, expression="order_id")
    with pytest.raises(ValidationError):
        dialect_expr.expression = "other_column"


def test_frozen_expression(make_expression: Callable[[str], OssieExpression]) -> None:
    expr = make_expression("order_id")
    with pytest.raises(ValidationError):
        expr.nonportable_dialects = []


def test_frozen_dimension() -> None:
    dim = OssieDimension(is_time=True)
    with pytest.raises(ValidationError):
        dim.is_time = False


def test_frozen_metric(make_expression: Callable[[str], OssieExpression]) -> None:
    expr = make_expression("order_id")
    m = OssieMetric(name="total_sales", expression=expr)
    with pytest.raises(ValidationError):
        m.name = "other"


def test_frozen_semantic_model() -> None:
    semantic_model = OssieSemanticModel(
        name="sales_model",
        datasets=[OssieDataset(name="orders", source="database.schema.orders")],
    )
    with pytest.raises(ValidationError):
        semantic_model.name = "other"


def test_nonportable_extension_data_serializes_yaml_dates_as_json_strings() -> None:
    # JSON mode stringifies a date on the model. validate.py rejects that value
    # in a document; constructing the model does not make the date valid.
    data = yaml.safe_load("released: 2026-10-29")
    custom_ext = OssieNonportableExtension(vendor_name="ASF", data=data)
    assert custom_ext.model_dump(mode="json")["data"] == {"released": "2026-10-29"}


def test_nonportable_extension_rejects_non_string_data_keys() -> None:
    with pytest.raises(ValidationError):
        OssieNonportableExtension(vendor_name="ASF", data=yaml.safe_load("1: one"))
