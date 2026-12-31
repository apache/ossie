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

import duckdb

from ossie.models import OssieSemanticModel
from ossie_ost.expander import Catalog, expand
from ossie_ost.lowering import lower


def test_from_before_a_number_is_not_a_qualifier():
    """A dot follows the FROM of `IS DISTINCT FROM .5` too: sqlglot reads `.5` as a dot and a number."""
    fields = [{"name": name, "expression": {"sql": name}} for name in ("id", "v")]
    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "m",
            "datasets": [
                {"name": "a", "source": "a", "fields": fields, "metrics": [{"name": "total", "expression": {"sql": "SUM(v)"}}]},
                {"name": "d", "source": "d", "fields": fields},
            ],
            "relationships": [
                {"name": "a_d", "from": "a", "to": "d", "expression": {"sql": "from.id = to.id AND to.v IS DISTINCT FROM .5"}}
            ],
        }
    )

    sql = lower(model, json.dumps({"dimensions": ["d.id"], "metrics": ["a.total"]})).sql

    assert "ON a.id = d.id AND d.v IS DISTINCT FROM 0.5" in " ".join(sql.split())


def test_presence_marker_does_not_read_an_undeclared_source_column():
    """The source of customers has a column `present` that the dataset does not declare."""

    def dataset(name, columns, **more):
        return {"name": name, "source": name, "fields": [{"name": c, "expression": {"sql": c}} for c in columns], **more}

    model = OssieSemanticModel.model_validate(
        {
            "version": "0.3.0.dev0",
            "name": "m",
            "datasets": [
                dataset(
                    "sales",
                    ["id", "customer_id", "v"],
                    primary_key=["id"],
                    metrics=[{"name": "total", "expression": {"sql": "SUM(v)"}}],
                ),
                dataset("customers", ["id", "region"], primary_key=["id"]),
                dataset("territories", ["region", "territory"], primary_key=["territory"]),
            ],
            "relationships": [
                {"name": "s_c", "from": "sales", "to": "customers", "from_columns": ["customer_id"], "to_columns": ["id"]},
                {
                    "name": "c_t",
                    "from": "customers",
                    "to": "territories",
                    "expression": {"sql": "from.region IS NOT DISTINCT FROM to.region"},
                },
            ],
        }
    )
    result = lower(model, json.dumps({"dimensions": ["territories.territory"], "metrics": ["sales.total"]}))
    sql = expand(result.sql, Catalog({"m": result.model}, {}), generated=True)
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE sales AS SELECT * FROM (VALUES (1, 'C1', 100), (2, 'C3', 40), (3, NULL, 25)) t(id, customer_id, v)"
        )
        db.execute(
            "CREATE TABLE customers AS SELECT * FROM (VALUES ('C1', 'EAST', TRUE), ('C3', NULL, FALSE)) t(id, region, present)"
        )
        db.execute(
            "CREATE TABLE territories AS SELECT * FROM (VALUES ('EAST', 'ATLANTIC'), (NULL, 'UNASSIGNED')) t(region, territory)"
        )
        rows = db.execute(sql).fetchall()

    # The sale of C3 is in UNASSIGNED. The sale with no customer has no territory.
    assert sorted(rows, key=str) == [("ATLANTIC", 100), ("UNASSIGNED", 40), (None, 25)]
