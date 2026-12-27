<!--
  Licensed to the Apache Software Foundation (ASF) under one
  or more contributor license agreements.  See the NOTICE file
  distributed with this work for additional information
  regarding copyright ownership.  The ASF licenses this file
  to you under the Apache License, Version 2.0 (the
  "License"); you may not use this file except in compliance
  with the License.  You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

  Unless required by applicable law or agreed to in writing,
  software distributed under the License is distributed on an
  "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
  KIND, either express or implied.  See the License for the
  specific language governing permissions and limitations
  under the License.
-->

# Dialect Extensions Catalog

A registry of `dialect` tokens the community uses in `nonportable_dialects`
(see [`README.md`](README.md) for how these lists are used). Every token is
opaque to Ossie. Ossie's portable expression language, `OSSIE_SQL_2026`, is
written in an expression's top-level `sql`, not as a dialect, so it is not listed.

## Known dialects

Rows are sorted alphabetically by token. Keep new rows in order.

| Dialect | Description |
|---------|-------------|
| `ANSI_SQL` | Standard SQL dialect |
| `BIGQUERY` | Google BigQuery (GoogleSQL) |
| `CLICKHOUSE` | ClickHouse SQL |
| `DATABRICKS` | Databricks SQL |
| `DAX` | Data Analysis Expressions (Power BI / Analysis Services) |
| `DUCKDB` | DuckDB SQL, also used for MotherDuck |
| `HOLISTICS_AQL` | Holistics AQL (Analytical Query Language) |
| `MAQL` | GoodData MAQL (Multi-Dimensional Analytical Query Language) |
| `MDX` | Multi-Dimensional Expressions |
| `OMNI` | Omni SQL |
| `POSTGRES` | PostgreSQL |
| `PYICEBERG` | PyIceberg predicate strings for boolean fields; see [`dialects/pyiceberg.md`](dialects/pyiceberg.md) |
| `QLIK_EXPRESSION` | Qlik chart expressions |
| `REDSHIFT` | Amazon Redshift SQL |
| `SIGMA` | Sigma Computing's spreadsheet-style formula language |
| `SNOWFLAKE` | Snowflake SQL |
| `SPARQL` | SPARQL Query Language |
| `TABLEAU` | Tableau calculations |
| `THOUGHTSPOT` | ThoughtSpot formula language |
| `TRINO` | Trino SQL |
