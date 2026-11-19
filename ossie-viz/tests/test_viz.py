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

from pathlib import Path

import yaml
from ossie.models import OssieSemanticModel

from ossie_viz.cli import main
from ossie_viz.renderer import build_graph_payload, render_html

ROLE_PLAYING_MODEL = {
    "version": "0.3.0.dev0",
    "name": "telecom_role_playing_test",
    "description": "Synthetic schema testing role-playing dimensions, self-joins, and 0.3.0 expressions",
    "ai_context": {
        "instructions": "Use order_date for bookings and activation_date for revenue recognition. Avoid </script> injection."
    },
    "datasets": [
        {
            "name": "orders",
            "source": "iceberg.gold.fact_orders",
            "primary_key": ["order_id"],
            "fields": [
                {"name": "order_id", "datatype": "Integer", "expression": {"sql": "order_id"}},
                {"name": "order_date_id", "datatype": "Integer", "expression": {"sql": "order_date_id"}},
                {"name": "activation_date_id", "datatype": "Integer", "expression": {"sql": "activation_date_id"}},
                {"name": "subscriber_id", "datatype": "Integer", "expression": {"sql": "subscriber_id"}},
                {
                    "name": "amount_egp",
                    "datatype": "Decimal",
                    "expression": {
                        "sql": "amount_egp",
                        "nonportable_dialects": [
                            {"dialect": "TRINO", "expression": "CAST(amount_egp AS DECIMAL(18,2))"},
                        ],
                    },
                },
            ],
        },
        {
            "name": "dim_date",
            "source": "iceberg.gold.dim_date",
            "primary_key": ["date_id"],
            "fields": [
                {"name": "date_id", "datatype": "Integer", "expression": {"sql": "date_id"}},
                {"name": "calendar_day", "dimension": {"is_time": True}, "expression": {"sql": "calendar_day"}},
            ],
        },
        {
            "name": "subscribers",
            "source": "iceberg.gold.dim_subscribers",
            "primary_key": ["subscriber_id"],
            "fields": [
                {"name": "subscriber_id", "datatype": "Integer", "expression": {"sql": "subscriber_id"}},
                {"name": "referrer_subscriber_id", "datatype": "Integer", "expression": {"sql": "referrer_subscriber_id"}},
            ],
        },
    ],
    "relationships": [
        {
            "name": "orders_order_date",
            "from": "orders",
            "to": "dim_date",
            "from_columns": ["order_date_id"],
            "to_columns": ["date_id"],
        },
        {
            "name": "orders_activation_date",
            "from": "orders",
            "to": "dim_date",
            "from_columns": ["activation_date_id"],
            "to_columns": ["date_id"],
        },
        {
            "name": "orders_to_subscribers",
            "from": "orders",
            "to": "subscribers",
            "from_columns": ["subscriber_id"],
            "to_columns": ["subscriber_id"],
        },
        {
            "name": "subscriber_referral_hierarchy",
            "from": "subscribers",
            "to": "subscribers",
            "from_columns": ["referrer_subscriber_id"],
            "to_columns": ["subscriber_id"],
        },
    ],
    "metrics": [
        {
            "name": "total_revenue_egp",
            "description": "Total order revenue",
            "expression": {
                "sql": "SUM(orders.amount_egp)",
                "nonportable_dialects": [
                    {"dialect": "CLICKHOUSE", "expression": "sum(orders.amount_egp)"},
                ],
            },
        }
    ],
}


def test_rendered_html_has_zero_silent_omissions() -> None:
    doc = OssieSemanticModel.from_ossie_yaml(yaml.safe_dump(ROLE_PLAYING_MODEL, sort_keys=False))
    payload = build_graph_payload(doc)
    rendered = render_html(doc)

    # Verify zero third-party external scripts and safe </script> JSON escaping
    assert "<script src=" not in rendered
    assert "<\\/script>" in rendered

    # Verify every dataset, explicit datatype, and field appears in the rendered HTML
    ds_by_name = {d["name"]: d for d in payload["datasets"]}
    order_fields = {f["name"]: f for f in ds_by_name["orders"]["fields"]}
    assert order_fields["amount_egp"]["col_type"] == "DECIMAL"
    for ds in doc.datasets:
        assert ds.name in rendered
        for fld in ds.fields:
            assert fld.name in rendered

    # Verify role-playing joins, cardinality, and self-joins are preserved on distinct lanes
    rel_by_name = {r["name"]: r for r in payload["relationships"]}
    assert len(rel_by_name) == 4
    assert rel_by_name["orders_order_date"]["pair_total"] == 2
    assert rel_by_name["orders_activation_date"]["pair_total"] == 2
    assert rel_by_name["orders_order_date"]["lane_index"] != rel_by_name["orders_activation_date"]["lane_index"]
    assert rel_by_name["orders_order_date"]["cardinality"] == "ManyToOne"
    assert rel_by_name["subscriber_referral_hierarchy"]["is_self_join"] is True
    for rel in doc.relationships:
        assert rel.name in rendered

    # Verify metrics, metric-to-dataset references, and dialect discovery
    metric_by_name = {m["name"]: m for m in payload["metrics"]}
    assert "total_revenue_egp" in metric_by_name
    assert metric_by_name["total_revenue_egp"]["referenced_datasets"] == ["orders"]
    assert {"OSSIE_SQL_2026", "TRINO", "CLICKHOUSE"}.issubset(set(payload["dialects"]))
    assert "total_revenue_egp" in rendered


def test_cli_end_to_end(tmp_path: Path) -> None:
    model_file = tmp_path / "role_playing.ossie.yaml"
    out_file = tmp_path / "role_playing.html"
    model_file.write_text(yaml.safe_dump(ROLE_PLAYING_MODEL, sort_keys=False), encoding="utf-8")

    exit_code = main([str(model_file), "--out", str(out_file)])
    assert exit_code == 0
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")
    assert "telecom_role_playing_test" in content
    assert "orders_activation_date" in content
