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

"""Validate deployment documents against the local schema and their model."""

import copy
import json
import urllib.request
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
pytest.importorskip("jsonschema")

_REPO = Path(__file__).parents[2]

_VALIDATE_PATH = Path(__file__).parents[1] / "validate.py"
_SPEC = spec_from_file_location("ossie_validate_for_deployment", _VALIDATE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_VALIDATE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_VALIDATE)


@pytest.fixture
def offline(monkeypatch):
    def reject_request(*args, **kwargs):
        pytest.fail("Schema validation must not make HTTP requests")

    monkeypatch.setattr(urllib.request, "urlopen", reject_request)
    monkeypatch.setattr("jsonschema.validators.urlopen", reject_request, raising=False)


@pytest.fixture
def deployment_schema() -> dict:
    return json.loads((_REPO / "deployment/deployment.json").read_text())


def _semantic_model() -> dict:
    return {
        "version": "0.3.0.dev0",
        "name": "sales",
        "datasets": [
            {
                "name": "orders",
                "source": "analytics.sales.fct_orders",
                "primary_key": ["order_id"],
                "fields": [
                    {"name": "order_id", "expression": {"sql": "order_id"}},
                    {
                        "name": "net_revenue",
                        "expression": {"sql": "gross_amount - discount_amount"},
                    },
                ],
                "metrics": [
                    {"name": "total_quantity", "expression": {"sql": "SUM(source.quantity)"}},
                ],
            },
            {
                "name": "customers",
                "source": {"kind": "table", "identifier": ["analytics", "sales", "dim_customers"]},
                "fields": [{"name": "customer_id", "expression": {"sql": "customer_id"}}],
            },
        ],
    }


def _deployment() -> dict:
    return {
        "version": "0.3.0.dev0",
        "name": "sales_dev",
        "semantic_model_ref": {"name": "sales", "iri": "./sales.semantic_model.yaml"},
        "naming": "lower",
        "sources": [
            {
                "dataset": "orders",
                "source": {"kind": "table", "identifier": ["dev", "orders_sample"]},
                "columns": {"GROSS_AMOUNT": "gross_usd"},
            },
            {
                "dataset": "customers",
                "source": {"kind": "table", "identifier": ["dev", "customers_sample"]},
            },
        ],
    }


# --- Schema -------------------------------------------------------------------


def test_deployment_document_validates(offline, deployment_schema):
    assert _VALIDATE.validate_schema(_deployment(), deployment_schema) == []


def test_deployment_reference_iri_and_naming_are_optional(offline, deployment_schema):
    document = _deployment()
    del document["semantic_model_ref"]["iri"]
    del document["naming"]

    assert _VALIDATE.validate_schema(document, deployment_schema) == []


def test_deployment_binding_accepts_a_table_name_string_source(offline, deployment_schema):
    document = _deployment()
    document["sources"][0]["source"] = "dev.orders_sample"

    assert _VALIDATE.validate_schema(document, deployment_schema) == []


def test_deployment_binding_accepts_measures_and_extensions(offline, deployment_schema):
    document = _deployment()
    document["sources"][0]["measures"] = {"TOTAL_REVENUE": "REVENUE_TOTAL"}
    document["sources"][0]["nonportable_extensions"] = [{"vendor_name": "EXAMPLE", "data": {"connection": "warehouse_dev"}}]
    document["nonportable_extensions"] = [{"vendor_name": "EXAMPLE", "data": {"tier": "dev"}}]

    assert _VALIDATE.validate_schema(document, deployment_schema) == []


@pytest.mark.parametrize(
    "required_property",
    ["version", "name", "semantic_model_ref", "sources"],
)
def test_deployment_document_requires_property(offline, deployment_schema, required_property):
    document = _deployment()
    del document[required_property]

    errors = _VALIDATE.validate_schema(document, deployment_schema)

    assert errors == [f"[Schema] (root): '{required_property}' is a required property"]


@pytest.mark.parametrize("required_property", ["dataset", "source"])
def test_deployment_binding_requires_property(offline, deployment_schema, required_property):
    document = _deployment()
    del document["sources"][0][required_property]

    assert _VALIDATE.validate_schema(document, deployment_schema)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d.update(naming="fold"), id="unknown naming policy"),
        pytest.param(lambda d: d.update(sources=[]), id="empty sources"),
        pytest.param(lambda d: d.update(environment="dev"), id="unknown root key"),
        pytest.param(lambda d: d["sources"][0].update(fields=[]), id="unknown binding key"),
        pytest.param(lambda d: d["sources"][0].update(columns={"GROSS_AMOUNT": ""}), id="empty stored name"),
        pytest.param(lambda d: d["sources"][0].update(columns={"": "gross_usd"}), id="empty interface name"),
        pytest.param(lambda d: d["sources"][0].update(source={"kind": "query"}), id="unknown source kind"),
        pytest.param(lambda d: d["semantic_model_ref"].pop("name"), id="reference without name"),
    ],
)
def test_deployment_document_rejects_invalid_shapes(offline, deployment_schema, mutate):
    document = _deployment()
    mutate(document)

    assert _VALIDATE.validate_schema(document, deployment_schema)


@pytest.mark.parametrize(
    "example, schema_path",
    [
        ("sales.semantic_model.yaml", "core-spec/ossie-schema.json"),
        ("sales.prod.deployment.yaml", "deployment/deployment.json"),
        ("sales.dev.deployment.yaml", "deployment/deployment.json"),
    ],
)
def test_sales_examples_validate_offline(offline, example, schema_path):
    document = yaml.safe_load((_REPO / "examples" / example).read_text())
    schema = json.loads((_REPO / schema_path).read_text())

    assert _VALIDATE.validate_schema(document, schema) == []


def test_sales_example_deployments_cross_check_cleanly(offline):
    for example in ("sales.prod.deployment.yaml", "sales.dev.deployment.yaml"):
        document = yaml.safe_load((_REPO / "examples" / example).read_text())

        assert _VALIDATE.validate_deployment(document, _REPO / "examples") == []


# --- Cross-checks against the referenced model ---------------------------------


def _write(tmp_path: Path, name: str, document: dict) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(document, sort_keys=False))
    return path


def _cross_check(tmp_path: Path, deployment: dict, model: dict | None = None) -> list[str]:
    _write(tmp_path, "sales.semantic_model.yaml", model or _semantic_model())
    return _VALIDATE.validate_deployment(deployment, tmp_path)


def _errors(diagnostics: list[str]) -> list[str]:
    return [d for d in diagnostics if not isinstance(d, _VALIDATE.ValidationWarning)]


def _warnings(diagnostics: list[str]) -> list[str]:
    return [d for d in diagnostics if isinstance(d, _VALIDATE.ValidationWarning)]


def test_complete_deployment_cross_checks_cleanly(offline, tmp_path):
    assert _cross_check(tmp_path, _deployment()) == []


def test_deployment_without_iri_skips_cross_checks_with_a_warning(offline, tmp_path):
    deployment = _deployment()
    del deployment["semantic_model_ref"]["iri"]

    diagnostics = _cross_check(tmp_path, deployment)

    assert _errors(diagnostics) == []
    assert any("only a catalog can resolve it" in w for w in _warnings(diagnostics))


def test_deployment_reference_must_name_the_model_it_resolves_to(offline, tmp_path):
    deployment = _deployment()
    deployment["semantic_model_ref"]["name"] = "retail"

    diagnostics = _cross_check(tmp_path, deployment)

    assert any("names 'retail' but the document" in d for d in _errors(diagnostics))


def test_deployment_rejects_a_binding_for_an_undeclared_dataset(offline, tmp_path):
    deployment = _deployment()
    deployment["sources"].append({"dataset": "shipments", "source": {"kind": "table", "identifier": ["dev", "shipments"]}})

    diagnostics = _cross_check(tmp_path, deployment)

    assert _errors(diagnostics) == ["[Binding] Binding names dataset 'shipments', which model 'sales' does not declare"]


def test_deployment_rejects_a_dataset_bound_twice(offline, tmp_path):
    deployment = _deployment()
    deployment["sources"].append(copy.deepcopy(deployment["sources"][1]))

    diagnostics = _cross_check(tmp_path, deployment)

    assert _errors(diagnostics) == ["[Binding] Dataset 'customers' is bound more than once"]


def test_deployment_rejects_a_missing_base_dataset_binding(offline, tmp_path):
    deployment = _deployment()
    del deployment["sources"][1]

    diagnostics = _cross_check(tmp_path, deployment)

    assert _errors(diagnostics) == [
        "[Binding] Base dataset 'customers' has no binding; a deployment binds every base dataset of model 'sales'"
    ]


def test_deployment_does_not_bind_a_derived_dataset(offline, tmp_path):
    model = _semantic_model()
    model["datasets"][1]["source"] = "SELECT customer_id FROM dev.customers_sample"
    deployment = _deployment()

    bound = _cross_check(tmp_path, deployment, model)
    unbound = _cross_check(tmp_path, {**deployment, "sources": deployment["sources"][:1]}, model)

    assert [d for d in _errors(bound) if "derived dataset" in d]
    assert _errors(unbound) == []


def test_deployment_rejects_a_query_string_as_a_binding_source(offline, tmp_path):
    deployment = _deployment()
    deployment["sources"][0]["source"] = "SELECT * FROM dev.orders_sample"

    diagnostics = _cross_check(tmp_path, deployment)

    assert [d for d in _errors(diagnostics) if "cannot be retargeted" in d]


def test_deployment_accepts_a_table_name_string_as_a_binding_source(offline, tmp_path):
    deployment = _deployment()
    deployment["sources"][0]["source"] = "dev.orders_sample"

    assert _cross_check(tmp_path, deployment) == []


def test_deployment_rejects_an_identifier_part_that_is_not_a_string(offline, deployment_schema):
    document = _deployment()
    document["sources"][0]["source"]["identifier"] = [{"name": "dev", "level": "schema"}, "orders_sample"]

    assert _VALIDATE.validate_schema(document, deployment_schema) != []


@pytest.mark.parametrize("source", ['"dev"."customers"', "VALUES (1)"])
def test_deployment_leaves_a_consumer_specific_string_source_undecided(offline, tmp_path, source):
    # Neither a plain table name nor a SELECT or WITH query: the consumer decides
    # what the string is, so a binding is neither required nor rejected.
    model = _semantic_model()
    model["datasets"][1]["source"] = source
    deployment = _deployment()

    assert _errors(_cross_check(tmp_path, deployment, model)) == []
    assert _errors(_cross_check(tmp_path, {**deployment, "sources": deployment["sources"][:1]}, model)) == []


def test_deployment_warns_about_an_entry_with_no_known_dependency(offline, tmp_path):
    deployment = _deployment()
    deployment["sources"][0]["columns"]["TAX_AMOUNT"] = "tax_usd"
    deployment["sources"][0]["measures"] = {"TOTAL_REVENUE": "REVENUE_TOTAL"}

    diagnostics = _cross_check(tmp_path, deployment)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "columns entry 'TAX_AMOUNT'" in w]
    assert [w for w in _warnings(diagnostics) if "measures entry 'TOTAL_REVENUE'" in w]


def test_deployment_accepts_entries_for_every_portable_dependency(offline, tmp_path):
    model = _semantic_model()
    model["datasets"][0]["metrics"].append(
        {"name": "avg_revenue", "expression": {"sql": "AGG(source.total_revenue) / COUNT(order_id)"}}
    )
    deployment = _deployment()
    deployment["sources"][0]["columns"].update({"ORDER_ID": "order_key", "DISCOUNT_AMOUNT": "discount_usd", "QUANTITY": "qty"})
    deployment["sources"][0]["measures"] = {"TOTAL_REVENUE": "revenue_total"}

    assert _cross_check(tmp_path, deployment, model) == []


def test_deployment_does_not_warn_when_a_dataset_has_nonportable_forms(offline, tmp_path):
    model = _semantic_model()
    model["datasets"][0]["fields"][1]["expression"]["nonportable_dialects"] = [
        {"dialect": "VENDOR_SQL", "expression": "gross_amount - discount_amount - tax_amount"}
    ]
    deployment = _deployment()
    deployment["sources"][0]["columns"]["TAX_AMOUNT"] = "tax_usd"

    assert _cross_check(tmp_path, deployment, model) == []


def test_deployment_does_not_warn_when_a_dataset_has_an_opaque_portable_dialect_entry(offline, tmp_path):
    # An OSSIE_SQL_2026 entry in nonportable_dialects is opaque and treated
    # like any other dialect (spec_changes.md, #868), so its dependencies are
    # unknown here too and the interface cannot be derived.
    model = _semantic_model()
    model["datasets"][0]["fields"][1]["expression"]["nonportable_dialects"] = [
        {"dialect": "OSSIE_SQL_2026", "expression": "gross_amount - discount_amount - tax_amount"}
    ]
    deployment = _deployment()
    deployment["sources"][0]["columns"]["TAX_AMOUNT"] = "tax_usd"

    assert _cross_check(tmp_path, deployment, model) == []


def _model_with_derived(query: str) -> dict:
    model = _semantic_model()
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": query,
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )
    return model


def test_deployment_warns_when_a_derived_query_reads_a_retargeted_relation(offline, tmp_path):
    model = _model_with_derived("SELECT order_id FROM analytics.sales.fct_orders")

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "'orders'" in w and "not retargeted" in w]


def test_deployment_does_not_warn_when_the_binding_keeps_the_declared_relation(offline, tmp_path):
    model = _model_with_derived("SELECT order_id FROM analytics.sales.fct_orders")
    deployment = _deployment()
    deployment["sources"][0]["source"] = "analytics.sales.fct_orders"

    assert _cross_check(tmp_path, deployment, model) == []


def test_deployment_does_not_warn_about_a_derived_query_reading_an_unrelated_relation(offline, tmp_path):
    model = _model_with_derived("SELECT order_id FROM analytics.sales.stg_orders")

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_derived_query_warning_folds_identifier_case(offline, tmp_path):
    model = _model_with_derived("SELECT order_id FROM ANALYTICS.SALES.FCT_ORDERS")

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "not retargeted" in w]


def test_derived_query_warning_skips_a_reference_bound_by_a_cte(offline, tmp_path):
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": "WITH fct_orders AS (SELECT 1 AS order_id) SELECT order_id FROM fct_orders",
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_derived_query_warning_skips_a_cte_reference_folding_unquoted_case(offline, tmp_path):
    # An unquoted identifier folds to the engine's convention, so an unquoted
    # reference and an unquoted CTE name that differ only in case are one
    # identifier in every engine.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": "WITH FCT_ORDERS AS (SELECT 1 AS order_id) SELECT order_id FROM fct_orders",
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_derived_query_warning_is_not_hidden_by_a_quoted_cte_of_other_case(offline, tmp_path):
    # Quoted identifiers are exact, so a quoted reference and a quoted CTE
    # name that differ in case are distinct, and the read is of the original
    # relation.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": 'WITH "FCT_ORDERS" AS (SELECT 1 AS order_id) SELECT order_id FROM "fct_orders"',
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "'orders'" in w and "not retargeted" in w]


def test_derived_query_warning_is_not_hidden_by_a_quoted_cte_with_mixed_quoting(offline, tmp_path):
    # Whether an unquoted reference binds a quoted CTE name depends on the
    # engine's folding convention (lower in PostgreSQL, upper in Snowflake),
    # so the pair stays a reviewable warning rather than a silent suppression.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": 'WITH "FCT_ORDERS" AS (SELECT 1 AS order_id) SELECT order_id FROM fct_orders',
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "'orders'" in w and "not retargeted" in w]


def test_derived_query_warning_skips_a_sibling_cte_reference(offline, tmp_path):
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": (
                "WITH fct_orders AS (SELECT 1 AS order_id), "
                "latest AS (SELECT order_id FROM fct_orders) "
                "SELECT order_id FROM latest"
            ),
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_derived_query_warning_is_not_hidden_by_a_cte_shadowing_its_own_read(offline, tmp_path):
    # A CTE that is not recursive cannot see itself, so its body reads the
    # original relation even when the CTE carries that relation's name.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": ("WITH fct_orders AS (SELECT order_id FROM fct_orders) SELECT order_id FROM fct_orders"),
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "'orders'" in w and "not retargeted" in w]


def test_derived_query_warning_is_not_hidden_by_a_later_sibling_cte(offline, tmp_path):
    # A CTE sees only the CTEs declared before it, so an earlier body's read
    # of a name a later sibling declares is a read of the original relation.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": (
                "WITH early AS (SELECT order_id FROM fct_orders), fct_orders AS (SELECT 1 AS order_id) SELECT order_id FROM early"
            ),
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "'orders'" in w and "not retargeted" in w]


def test_derived_query_warning_skips_a_recursive_cte_self_reference(offline, tmp_path):
    # A recursive CTE does see itself, so its self-reference is bound there.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": (
                "WITH RECURSIVE fct_orders AS ("
                "SELECT 1 AS order_id UNION ALL SELECT order_id + 1 FROM fct_orders WHERE order_id < 3"
                ") SELECT order_id FROM fct_orders"
            ),
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_derived_query_warning_skips_a_recursive_with_forward_reference(offline, tmp_path):
    # Under WITH RECURSIVE a definition can reference a sibling declared
    # after it (PostgreSQL, SELECT, WITH clause), so the reference is bound.
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": (
                "WITH RECURSIVE early AS (SELECT order_id FROM fct_orders), "
                "fct_orders AS (SELECT 1 AS order_id) "
                "SELECT order_id FROM early"
            ),
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_derived_query_warning_is_not_hidden_by_a_cte_in_another_scope(offline, tmp_path):
    model = _semantic_model()
    model["datasets"][0]["source"] = "fct_orders"
    model["datasets"].append(
        {
            "name": "order_facts",
            "source": (
                "SELECT order_id FROM fct_orders WHERE EXISTS ("
                "WITH fct_orders AS (SELECT 1 AS order_id) SELECT 1 FROM fct_orders)"
            ),
            "fields": [{"name": "order_id", "expression": {"sql": "order_id"}}],
        }
    )

    diagnostics = _cross_check(tmp_path, _deployment(), model)

    assert _errors(diagnostics) == []
    assert [w for w in _warnings(diagnostics) if "'order_facts'" in w and "'orders'" in w and "not retargeted" in w]


def test_derived_query_warning_skips_a_query_that_does_not_parse(offline, tmp_path):
    model = _model_with_derived("SELECT FROM WHERE (((")

    assert _cross_check(tmp_path, _deployment(), model) == []


def test_validate_document_dispatches_deployment_checks(offline, tmp_path, deployment_schema):
    deployment = _deployment()
    del deployment["sources"][1]
    _write(tmp_path, "sales.semantic_model.yaml", _semantic_model())

    diagnostics = _VALIDATE.validate_document(deployment, deployment_schema, tmp_path)

    assert [d for d in _errors(diagnostics) if "has no binding" in d]
