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

"""Relationship keys in joins emitted by the wide table lowering."""

import json

import duckdb
import pytest

from ossie import OssieSemanticModel
from ossie_ost.expander import Catalog, expand
from ossie_ost.lowering import Model, lower


def model(*, reverse=False, key="STRASSE", extra=None, alias=False):
    def field(name):
        return {"name": name, "expression": {"sql": name}}

    fields = [field("straße"), field("region"), field("zone")]
    if alias:
        fields[0]["expression"]["sql"] = "raw_id"
    if extra:
        fields.append(field(extra))
    sales = {
        "name": "sales",
        "source": "raw_sales",
        "primary_key": ["käufer", "site"],
        "fields": [field("käufer"), field("site")],
        "metrics": [{"name": "n", "expression": {"sql": "COUNT(*)"}}],
    }
    customers = {
        "name": "customers",
        "source": "raw_customers",
        "fields": fields,
        "primary_key": ["straße", "region"],
    }
    relationship = {
        "name": "buyer",
        "from": "sales",
        "to": "customers",
        "from_columns": ["KÄUFER", "site"],
        "to_columns": [key, "REGION"],
    }
    if reverse:
        relationship["from"], relationship["to"] = "customers", "sales"
        relationship["from_columns"], relationship["to_columns"] = (relationship["to_columns"], relationship["from_columns"])
        relationship["cardinality"] = "OneToMany"
    return OssieSemanticModel.model_validate(
        {"version": "0.3.0.dev0", "name": "shop", "datasets": [sales, customers], "relationships": [relationship]}
    )


QUERY = json.dumps({"dimensions": ["customers.zone"], "metrics": ["sales.n"]})


@pytest.mark.parametrize("dimensions", [[], ["sales.site"]])
def test_local_query_skips_path_enumeration(monkeypatch, dimensions):
    def unexpected_paths(self, start):
        pytest.fail(f"no join paths needed from {start.name}")

    monkeypatch.setattr(Model, "paths", unexpected_paths)
    query = json.dumps({"dimensions": dimensions, "metrics": ["sales.n"]})
    assert "JOIN" not in lower(model(), query).sql


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("shadow", [False, True])
@pytest.mark.parametrize("alias", [False, True])
def test_join_uses_the_declared_fields_on_both_sides(reverse, shadow, alias):
    result = lower(model(reverse=reverse, alias=alias), QUERY)
    sql = expand(result.sql, Catalog({"shop": result.model}, {}), generated=True)
    with duckdb.connect() as db:
        db.execute('CREATE TABLE raw_sales AS SELECT 1 AS "käufer", 7 AS site')
        db.execute(
            """CREATE TABLE raw_customers AS
            SELECT * FROM (VALUES (1, 7, 'WEST'), (1, 8, 'EAST')) AS t("straße", region, zone)"""
        )
        if alias:
            db.execute('ALTER TABLE raw_customers RENAME COLUMN "straße" TO raw_id')
        if shadow:
            db.execute('ALTER TABLE raw_sales ADD COLUMN "KÄUFER" INTEGER DEFAULT 2')
            db.execute('ALTER TABLE raw_customers ADD COLUMN "STRASSE" INTEGER DEFAULT 3')
        assert db.execute(sql).fetchall() == [("WEST", 1)]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("key", "extra", "error"),
    [
        ("missing", None, "unknown"),
        ("STRASSE", "Strasse", "ambiguous"),
        # An exact spelling must not hide a second match after case folding.
        ("straße", "Strasse", "ambiguous"),
        ("Strasse", "Strasse", "ambiguous"),
    ],
)
def test_invalid_key_is_reported_only_when_the_join_is_needed(key, extra, error, reverse):
    document = model(key=key, extra=extra, reverse=reverse)
    lower(document, '{"metrics": ["sales.n"]}')
    with pytest.raises(ValueError, match=rf"{error} relationship key customers\.{key}"):
        lower(document, QUERY)
