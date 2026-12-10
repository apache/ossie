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

# Apache Ossie - Core Metadata Specification

> **DRAFT version** — in development, schema may change before 0.3.0 is released.

**Version:** 0.3.0.dev0

## Goals

- **Standardization**: Establish uniform language and structure for semantic model definitions, ensuring consistency and ease of interpretation across various tools and systems.
- **Extensibility**: Support domain-specific extensions while maintaining core compatibility.
- **Interoperability**: Enable exchange and reuse across different AI and BI applications.

## Table of Contents

1. [Enumerations](#enumerations)
2. [Semantic Model](#semantic-model)
3. [Datasets](#datasets)
4. [Relationships](#relationships)
5. [Fields](#fields)
6. [Metrics](#metrics)
7. [Extended Metadata](#extended-metadata)
8. [Non-portable Extensions](#non-portable-extensions)
9. [Name Resolution](#name-resolution)
10. [Multi-file Models](#multi-file-models)
11. [Complete Example](#complete-example)
12. [AI Context Structure](#ai-context-structure)
13. [Version History](#version-history)
14. [License](#license)

---

## Enumerations

Standard enumeration values used throughout the specification.

### Dialects

The `dialect` field is a free-form string, allowing any expression language to be used
without requiring changes to the core specification.

`OSSIE_SQL_2026` is the only expression language whose semantics this specification defines
(Ossie's portable SQL expression language, see `expression_language.md`), and it is written in
an expression's top-level `sql`, not as a dialect entry. Every `dialect` value identifies a
vendor or third-party expression language, which Ossie treats as opaque and implementations
MAY ignore. Registering a dialect does not mean Ossie supports querying in it (see
[Model Declaration vs. Querying](expression_language.md#model-declaration-vs-querying)).

For a non-normative catalog of dialects, see
[extensions/nonportable_dialects.md](../extensions/nonportable_dialects.md).

### Data types

`DataType` declares the logical value type of a field or metric independently
of its role and physical representation. The shared names align with the
ontology specification's built-in value types; `Time`, `DateTimeTz`, and
`Opaque` are additional core data types.

| DataType | Description |
|----------|-------------|
| `String` | Variable-length Unicode character data; length and collation are unspecified. |
| `Integer` | Exact integral number; width and signedness are unspecified. |
| `Decimal` | Exact base-10 number; precision and scale are unspecified. |
| `Float` | Approximate floating-point number. |
| `Boolean` | Logical two-valued truth type. |
| `Date` | Calendar date with no time-of-day component. |
| `Time` | Time-of-day with no date or timezone. |
| `DateTime` | Local/civil date and time with no timezone or offset. |
| `DateTimeTz` | Date and time with sufficient offset or timezone context to identify an instant. Preservation of a named timezone identifier is not guaranteed. |
| `Opaque` | Known type outside the portable vocabulary. Omit `datatype` when the type is unknown or unspecified. A vendor may record its own type name under `nonportable_extensions`; that record is not part of the portable type. |

## Semantic Model

Each JSON or YAML document represents exactly one semantic model. A model may
also be stored as a split model document plus dataset documents in one folder,
which resolve into one such document (see [Multi-file Models](#multi-file-models)).

A standalone document must contain `version`, `name`, and a non-empty `datasets`
array; for a split model, this applies to the resolved document. For bulk exchange, use separate model documents. This specification does
not define a bundle format or cross-model references.

### Schema

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `version` | string | Yes | Apache Ossie specification version (`0.3.0.dev0`) |
| `name` | string | Yes | Unique identifier for the semantic model |
| `description` | string | No | Human-readable description |
| `ai_context` | string/object | No | Additional context for AI tools (e.g., custom instructions) |
| `datasets` | array | Yes | Collection of logical datasets (fact and dimension tables) |
| `relationships` | array | No | Defines how logical datasets are connected |
| `metrics` | array | No | Model-scoped metrics: for aggregations that span datasets or need to be aware of cross-dataset concepts. See [Metric Scoping](#metric-scoping). |
| `nonportable_extensions` | array | No | Vendor-specific attributes for extensibility |

### Example

```yaml
version: 0.3.0.dev0
name: sales_analytics
description: Sales and customer analytics model
ai_context:
  instructions: "Use this model for sales analysis and customer insights"
datasets:
  - name: orders
    source: sales.public.orders
relationships: []
metrics: []
nonportable_extensions:
  - vendor_name: DBT
    data:
      project_name: tpcds_analytics
      models_path: models/semantic
```

The same document structure in JSON:

```json
{
  "version": "0.3.0.dev0",
  "name": "sales_analytics",
  "datasets": [
    {"name": "orders", "source": "sales.public.orders"}
  ]
}
```

### Migrating earlier document shapes

This is a breaking change in the unreleased `0.3.0.dev0` specification. Earlier
releases and earlier development snapshots use a `semantic_model` array. The
current schema accepts only the flat document shape; it does not accept the array
or an object-valued wrapper.

To migrate a document containing one model, move that model's properties to the
root and remove `semantic_model`. Use `version: 0.3.0.dev0` for the migrated
document. Remove any root-level `dialects` and `vendors` declarations; preserve
per-expression dialects and vendor information in `nonportable_extensions`. For
multiple models, create one document per model and validate each result. An empty
model array cannot produce a valid model document. Preserve model contents and
non-portable extensions; never silently select only the first model or overwrite a file
when splitting a document.

For [ontology maps](../ontology/ontology.md#ontology-mappings), each embedded
model must be a complete core document.

---

## Datasets

Logical datasets represent business entities or concepts (fact and dimension tables). They contain fields and define the structure of the data.

### Schema

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique identifier for the dataset |
| `source` | string | Yes | Reference to underlying physical table/view (e.g., `database.schema.table`) or query |
| `primary_key` | array | No | Dataset fields that uniquely identify rows, each named once |
| `unique_keys` | array of arrays | No | Array of unique key definitions, each a list of dataset fields naming each field once |
| `description` | string | No | Human-readable description |
| `ai_context` | string/object | No | Additional context for AI tools (e.g., synonyms, common terms) |
| `fields` | array | No | Row-level attributes for grouping, filtering, and metric expressions |
| `metrics` | array | No | Dataset-scoped metrics that semantically belong to this dataset; expressions reference its declared fields by single-part name and its source columns as `source.column`, and resolve entirely within it. When the `source` is a measure relation, they may evaluate its measures with `AGG(source.measure)`. See [Metric Scoping](#metric-scoping). |
| `nonportable_extensions` | array | No | Vendor-specific attributes |

### Primary Key Examples

```yaml
# Simple primary key
primary_key: [customer_id]

# Composite primary key
primary_key: [order_id, line_number]
```

### Unique Keys Examples

```yaml
# Multiple unique keys (each can be simple or composite)
unique_keys:
  - [email]                    # Simple unique key
  - [first_name, last_name]    # Composite unique key
```

A key is the set of fields it names, so it names each of them once. Unquoted
field names resolve case-insensitively (see
[Namespacing and Identifier Resolution](expression_language.md#namespacing-and-identifier-resolution)),
so `[email, EMAIL]` names one field twice and is invalid. Two `unique_keys`
definitions that name the same fields, in any order and in any case, declare one
key twice; that is redundant rather than invalid, and validation reports it as a
warning.

### Example

```yaml
datasets:
  - name: orders
    source: sales.public.orders
    primary_key: [order_id]
    unique_keys:
      - [order_id]
      - [order_number]
    description: Order transactions
    ai_context:
      synonyms:
        - "purchases"
        - "sales"
    fields:
      - name: order_id
        expression:
          sql: order_id
      - name: order_number
        expression:
          sql: order_number
    nonportable_extensions:
      - vendor_name: DBT
        data:
          materialized: table
```

---

## Relationships

Relationships connect logical datasets through equality conditions between their fields. They support simple and composite keys.

### Schema

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique identifier for the relationship |
| `from` | string | Yes | The logical dataset containing `from_columns` |
| `to` | string | Yes | The logical dataset containing `to_columns` |
| `from_columns` | array | Yes | Array of field names in the "from" dataset |
| `to_columns` | array | Yes | Array of field names in the "to" dataset |
| `cardinality` | string (enum) | No | `ManyToOne`, `OneToMany`, or `OneToOne`. See [Cardinality](#cardinality). |
| `ai_context` | string/object | No | Additional context for AI tools |
| `nonportable_extensions` | array | No | Vendor-specific attributes |

### Important Notes

- Despite their names, `from_columns` and `to_columns` contain names of fields declared in the `from` and `to` datasets, not columns of those datasets' sources. See [Name Resolution](#name-resolution).
- The order of fields in `from_columns` must correspond to the order in `to_columns`
- Both arrays must have the same number of fields
- For simple relationships, use a single field: `[field1]`
- For composite relationships, use multiple fields: `[field1, field2]`

### Cardinality

`cardinality` describes the maximum number of matching rows on each side of a relationship:

| Value | Meaning |
|-------|---------|
| `ManyToOne` | Each `from` row matches at most one `to` row. |
| `OneToMany` | Each `to` row matches at most one `from` row. |
| `OneToOne` | Both conditions hold. |

The default is `ManyToOne`. Cardinality is informational and does not imply referential integrity, join type, or filter propagation. Many-to-many cardinality is unsupported.

### Examples

**Simple Relationship:**

```yaml
- name: orders_to_customers
  from: orders
  to: customers
  from_columns: [customer_id]
  to_columns: [id]
```

**Composite Relationship:**

```yaml
# order_lines.product_id = products.id AND order_lines.variant_id = products.variant_id
- name: order_lines_to_products
  from: order_lines
  to: products
  from_columns: [product_id, variant_id]
  to_columns: [id, variant_id]
```

---

## Fields

Fields represent row-level attributes that can be used for grouping, filtering, and in metric expressions. They can be simple column references or computed expressions.

Within a dataset, field names and dataset-scoped metric names share one namespace, so a field name MUST NOT collide with a dataset-scoped metric name of the same dataset (see [Metric Scoping](#metric-scoping)).

### Schema

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique identifier for the field within the dataset |
| `expression` | object | Yes | Expression definition with dialect support |
| `dimension` | object | No | Dimension metadata (e.g., `is_time` flag) |
| `label` | string | No | Label for categorization |
| `display_name` | string | No | Name shown to users in place of `name`. Not an identifier; references use `name`. |
| `description` | string | No | Human-readable description |
| `datatype` | string (enum) | No | Logical data type for this field. See [Data types](#data-types). |
| `ai_context` | string/object | No | Additional context for AI tools (e.g., synonyms) |
| `extended_metadata` | object | No | Metadata that does not change query results. See [Extended Metadata](#extended-metadata). |
| `nonportable_extensions` | array | No | Vendor-specific attributes |

### Expression Object

Use `sql` for the primary, portable expression. Optional vendor-specific variants
can be supplied in `nonportable_dialects` (see the multi-dialect example below).
Entries in `nonportable_dialects` are useful for preserving converter round trips, but their
semantics are undefined to Ossie itself (see [Dialects](#dialects)).

**Structure:**

```yaml
expression:
  sql: "customer_id"  # Primary, portable OSSIE_SQL_2026 form
```

**Key Points:**

- Use scalar SQL expressions (no aggregations)
- Can be simple column references (e.g., `customer_id`) or computed expressions (e.g., `first_name || ' ' || last_name`)
- The optional top-level `sql` is the primary, portable form, written in OSSIE_SQL_2026
- At least one of the top-level `sql` or `nonportable_dialects` MUST be present; either MAY stand alone
- The top-level `sql` is the only portable form. An entry in `nonportable_dialects` never stands in for it
- Identifiers refer to columns of the dataset's `source`, not to other fields. See [Name Resolution](#name-resolution).
- A field expression MUST NOT refer to a measure column of the `source`, because a field is never a measure. A dataset-scoped metric evaluates a source measure with `AGG(source.measure)`. A consumer that generates SQL against the `source` checks this rule (see [Metric Scoping](#metric-scoping), rule 9).
- Multiple dialect versions can be provided for the same field

### Dimension Object

| Field | Type | Description |
|-------|------|-------------|
| `is_time` | boolean | Temporal-role marker. When `true`, consumers that distinguish time dimensions (e.g. for time-series analysis or temporal filtering) should treat this field as a time dimension. This is a *role* flag, independent of the field's data type. See [DataType and `is_time`: type vs. role](#datatype-and-is_time-type-vs-role). |

### Examples

**Simple Column Reference for a Dimension:**

```yaml
- name: customer_id
  expression:
    sql: customer_id
  description: Customer identifier
  dimension:
    is_time: false
```

**Computed Field:**

```yaml
- name: full_name
  expression:
    sql: first_name || ' ' || last_name
  description: Customer full name
  ai_context:
    synonyms:
      - "name"
      - "customer name"
```

**Time Dimension:**

```yaml
- name: order_date
  expression:
    sql: order_date
  datatype: Date
  dimension:
    is_time: true
  description: Date when order was placed
  ai_context:
    synonyms:
      - "purchase date"
      - "transaction date"
```

**Multi-Dialect Field:**

```yaml
- name: email_normalized
  expression:
    sql: LOWER(email)
    nonportable_dialects:
      - dialect: SNOWFLAKE
        expression: LOWER(email)::VARCHAR
      - dialect: BIGQUERY
        expression: SAFE_CAST(LOWER(email) AS STRING)
  description: Normalized email address
```

### DataType and `is_time`: type vs. role

`datatype` and `dimension.is_time` are independent properties that answer different questions:

- **`datatype`** describes the *data type* of the field (e.g. `Date`, `Integer`, `String`, `DateTimeTz`): what kind of values the field holds.
- **`dimension.is_time`** is a *temporal-role marker*: whether the field should be treated as a time dimension for time-series analysis or temporal filtering, regardless of its data type.

**Default for `is_time`.** When `is_time` is not set explicitly, it defaults to `true` if `datatype` is one of `Date`, `Time`, `DateTime`, `DateTimeTz`, and `false` otherwise. Explicit `is_time` always wins. Set `is_time: false` on a temporal-typed column (e.g. an audit `created_at` you don't want on the time axis) to opt out of the default.

Common combinations:

| Column example | `datatype` | `is_time` | Effective role | Why |
|---|---|---|---|---|
| `d_date` (calendar date) | `Date` | omitted | time dimension | Temporal `datatype`; `is_time` defaults to `true`. |
| `order_timestamp` | `DateTimeTz` | omitted | time dimension | Same. |
| `created_at` (audit timestamp) | `DateTime` | `false` | regular dimension | Explicit opt-out of the temporal default. |
| `d_year` (integer year grain) | `Integer` | `true` | time dimension | Non-temporal `datatype`; `is_time: true` makes the role explicit. |
| `d_quarter_name` (e.g. `"Q1"`) | `String` | `true` | time dimension | String-valued temporal grain. |
| `customer_id` | `Integer` | omitted | regular dimension | Non-temporal `datatype`; `is_time` defaults to `false`. |

> **Precedent.** This type/role separation mirrors [Snowflake Semantic Views' YAML authoring form](https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec), which has a structural `time_dimensions:` collection whose entries can carry any `data_type`. The published example annotates `order_year` with `data_type: NUMBER`. LookML supports a similar split via its [`dimension_group`](https://cloud.google.com/looker/docs/reference/param-field-dimension-group), whose `datatype` enum covers `date`, `datetime`, `timestamp`, plus the integer-encoded forms `epoch` and `yyyymmdd`.

**Consumer guidance.**

- For *data-type* questions (casting, serialization, downstream type inference): prefer `datatype` when present. If only `is_time: true` is set, do not infer a specific scalar type from it.
- For *role* questions (classifying time dimensions in a query UI, generating time-series output sections, choosing time-aware aggregations): treat the field as a time dimension when `is_time` resolves to `true`, whether explicitly set or defaulted from a temporal `datatype`.

---

## Metrics

Quantitative measures defined on business data, representing key calculations like sums, averages, ratios, etc.

There are two types of metrics:

- **Dataset-scoped** (`datasets[].metrics`): aggregations that belong to a single dataset. The expression references that dataset's declared fields by single-part name and its source columns as `source.column`, and resolves entirely within it.
- **Model-scoped** (the model-root `metrics`): aggregations that span datasets across the model. The expression references fields by multi-part `dataset.field` name and may combine fields across datasets.

Model-scoped metric expressions refer to dataset fields. Dataset-scoped metric expressions refer to the dataset's fields and may also refer to columns of its `source`, written as `source.column`. A model-scoped metric can refer to a dataset-scoped metric only through `AGG(dataset.metric)`. No other metric references are supported. When a dataset's `source` is a measure relation, its dataset-scoped metrics may evaluate the source's measures with `AGG(source.measure)`. See [Metric Scoping](#metric-scoping) for the rules governing each and [Name Resolution](#name-resolution) for how names resolve.

### Schema

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique identifier for the metric |
| `expression` | object | Yes | Expression definition with dialect support |
| `display_name` | string | No | Name shown to users in place of `name`. Not an identifier; references use `name`. |
| `description` | string | No | Human-readable description of what the metric measures |
| `datatype` | string (enum) | No | Logical data type for this metric. See [Data types](#data-types). |
| `ai_context` | string/object | No | Additional context for AI tools (e.g., synonyms) |
| `extended_metadata` | object | No | Metadata that does not change query results. See [Extended Metadata](#extended-metadata). |
| `nonportable_extensions` | array | No | Vendor-specific attributes |

### Expression Object

Use `sql` for the primary, portable metric expression. Optional vendor-specific
variants can be supplied in `nonportable_dialects`.
Entries in `nonportable_dialects` are useful for preserving converter round trips, but their
semantics are undefined to Ossie itself (see [Dialects](#dialects)).

```yaml
expression:
  sql: "SUM(order.sales) / COUNT(DISTINCT order.customer_id)"  # Primary, portable OSSIE_SQL_2026 form
  nonportable_dialects:
    - dialect: BIGQUERY
      expression: "SAFE_DIVIDE(SUM(order.sales), COUNT(DISTINCT order.customer_id))"
```

At least one of the top-level `sql` or `nonportable_dialects` MUST be present; either MAY stand alone. The top-level `sql` is the only portable form; an entry in `nonportable_dialects` never stands in for it.

### Examples

**Simple Aggregation:**

```yaml
- name: total_revenue
  expression:
    sql: SUM(orders.amount)
  description: Total revenue across all orders
  datatype: Decimal
  ai_context:
    synonyms:
      - "total sales"
      - "revenue"
```

**Cross-Dataset Metric:**

```yaml
- name: avg_orders
  expression:
    sql: SUM(orders.amount) / COUNT(DISTINCT customers.id)
  description: Average orders
  datatype: Decimal
  ai_context:
    synonyms:
      - "Order Average by customer"
```

### Metric Scoping

A metric may be defined on an individual dataset or at the model level. Both placements use the identical metric structure; they differ in what the expression may reference and in what the metric is for:

- A **dataset-scoped** metric (`datasets[].metrics`) belongs to a single dataset and is defined on the dataset's relation: it aggregates the dataset's rows, or derives from measures that the dataset's `source` exposes (rules 7 and 8), so the dataset carries its own measures and stays queryable on its own.
- A **model-scoped** metric (the model-root `metrics`) spans datasets across the model: it combines fields from more than one dataset.

| | Dataset-scoped (`datasets[].metrics`) | Model-scoped (model-root `metrics`) |
|---|---|---|
| Expression references | This dataset's declared fields, single-part: `field`; columns of its `source`: `source.column`; inside `AGG`, measures of its `source`: `AGG(source.measure)` | Fields of any dataset, multi-part: `dataset.field`; inside `AGG`, dataset-scoped metrics: `AGG(dataset.metric)` |
| Spans datasets | No | Yes, via relationships |
| Referenced as | `dataset_name.metric_name` | `metric_name` |

**Rules**

1. A dataset-scoped metric's expression MUST reference only the declared fields of the dataset that declares it, written by single-part (unqualified) name: `SUM(net_amount)`, and the columns of that dataset's `source`, written as `source.column`: `SUM(source.quantity)`. It MUST NOT reference a field of another dataset; a metric that must do so is model-scoped and MUST be declared in the model-root `metrics`.
2. In a dataset-scoped metric, an unqualified name MUST be a declared field of the dataset. A source column MUST be qualified with `source`, which is case insensitive: `source.quantity` and `SOURCE.quantity` name the same column. `source.amount` refers to the source column even when the dataset declares a field named `amount`.
3. `source` is not reserved: a field or dataset may be named `source`. If a dataset declares a field named `source`, the name `source` refers to that field, so the dataset's metrics cannot refer to source columns.
4. Within a dataset, declared field names and dataset-scoped metric names share one namespace and MUST all be unique across the two.
5. A model-scoped metric's expression references fields by multi-part name, `dataset.field`, and MAY combine fields from more than one dataset. It cannot reference source columns.
6. A model-scoped metric MAY evaluate a dataset-scoped metric with `AGG(dataset.metric)`: `AGG(orders.total_revenue) / COUNT(DISTINCT customers.customer_id)`. The argument MUST be a single reference to a dataset-scoped metric, written as `dataset.metric`, and the call MUST NOT have a `FILTER (WHERE ...)` clause. A model-scoped metric MUST NOT refer to a metric in any other way: a bare `orders.total_revenue`, `AGG` of a field, and `AGG` of a model-scoped metric are invalid.
7. A dataset-scoped metric MAY evaluate a measure of the dataset's `source` with `AGG(source.measure)` if the `source` is a measure relation (see [Measure Relation as a `source`](#measure-relation-as-a-source)): `AGG(source.total_revenue) / COUNT(DISTINCT order_id)`. The argument MUST be a single reference to a measure of the `source`, written as `source.measure`, and the call MUST NOT have a `FILTER (WHERE ...)` clause. A dataset-scoped metric MUST NOT refer to a source measure in any other way, and MUST NOT call `AGG` in any other way: `SUM(source.total_revenue)`, `AGG` of a field, and `AGG` of a metric are invalid. If the `source` is not a measure relation, a dataset-scoped metric MUST NOT call `AGG`.
8. A dataset-scoped metric that calls `AGG` is a derived measure ([Relational Query Interface](relational_semantics.md), Section 5.2), and its dataset remains a relation with the metric as a measure column. The `AGG(source.measure)` call composes the source measure into the metric and does not evaluate it where the metric is defined: the source measure is evaluated when a consuming query evaluates the metric, in that query's context. Each measure of the `source` keeps the rows that it aggregates and their row identity (Sections 3.2 and 3.3 of that document), also when the `source` has measures with different row identities. So the metric keeps the no-duplication guarantee of each source measure (Section 8.3 of that document), also when a model-scoped metric evaluates it with `AGG(dataset.metric)`. Its other aggregates, such as `COUNT(DISTINCT order_id)`, aggregate the dataset's rows.
9. The Ossie document does not declare which source columns are measures, so document validation checks only the form of each `AGG` call. A consumer that generates SQL against the dataset's `source` MUST reject a metric or field that refers to a source measure outside `AGG`, and a metric that calls `AGG` on a column that is not a measure of the `source`, including when the `source` has no measures. It MUST NOT replace `AGG` with an ordinary aggregate, and MAY reject a `source` that it does not support.

**Example: dataset-scoped metrics**

```yaml
datasets:
  - name: orders
    source: sales.public.orders
    primary_key: [order_id]
    fields:
      - name: order_id
        expression:
          sql: order_id
        description: Order identifier
      - name: net_amount
        expression:
          sql: amount - discount
        description: Order amount after discount

    metrics:
      - name: total_net_amount
        expression:
          sql: SUM(net_amount)
        description: Total order amount after discount
        datatype: Decimal

      - name: order_count
        expression:
          sql: COUNT(order_id)
        description: Number of orders
        datatype: Integer
```

Referenced from a consumer as `orders.total_net_amount` and `orders.order_count`.

**Example: dataset-scoped metrics over a measure relation**

```yaml
datasets:
  - name: orders
    source: sales.semantic.order_metrics   # a measure relation: total_revenue is a measure column
    fields:
      - name: order_id
        expression:
          sql: order_id
      - name: region
        expression:
          sql: region

    metrics:
      - name: revenue
        expression:
          sql: AGG(source.total_revenue)
        description: Revenue, as the source measure defines it

      - name: revenue_per_order
        expression:
          sql: AGG(source.total_revenue) / COUNT(DISTINCT order_id)
        description: Revenue divided by the number of orders
```

In this dataset, `AGG(total_revenue)`, `AGG(region)`, and `SUM(source.total_revenue)` are invalid (rule 7). A field with the expression `total_revenue` is also invalid, because a field expression cannot refer to a measure column (see [Fields](#fields)).

**Example: invalid dataset-scoped metric**

```yaml
datasets:
  - name: orders
    source: sales.public.orders
    fields:
      - name: net_amount
        expression:
          sql: amount - discount
    metrics:
      # INVALID (rule 1): references the customers dataset, so this metric is
      # model-scoped and belongs in the model-root metrics
      - name: revenue_per_customer
        expression:
          sql: SUM(net_amount) / COUNT(DISTINCT customers.id)
```

#### Measure Relation as a `source`

The [Relational Query Interface](relational_semantics.md) defines a measure relation as a relation with at least one measure column (Section 3.1). This section applies that definition to a `source`, which is an object that an engine holds. For rule 7, a `source` is a measure relation if and only if it has at least one measure column and all of these conditions hold. The section numbers refer to that document.

1. **One multiset of rows.** The `source` has one multiset of rows, and every query over the `source` reads it. The multiset does not depend on the columns that a query selects. So, for the same grouping columns and filters, a query returns the same groups whether it evaluates no measure, one measure, or several measures (Section 8.4).
2. **Every measure by every column.** A query can group and filter every measure by every column of the `source` that is not a measure (Sections 7.3 and 7.4).
3. **Measure evaluation.** Each measure aggregates rows that are fixed where the measure is defined. Those rows have a row identity that a query does not change (Section 3.2). A query evaluates the measure as Section 8.1 defines.
4. **Joins.** A query can join the `source` to another relation. In that query, each measure still aggregates each of its rows at most once in each group (Sections 7.6 and 8.3).

An engine that conforms to the Relational Query Interface (Section 12 of that document) exposes measure relations that meet these conditions.

The conditions apply to each `source`, and to the results that its queries return. The Layer 3 wide table ([Wide Table Query Interface](wide_table_semantics.md)) is not a measure relation, even if a query can name it in `FROM` and evaluate its metrics with `AGG`: the groups that a query returns depend on the metrics that it evaluates (Section 6.1 of that document), so condition 1 does not hold.

The relation of an Ossie dataset that has dataset-scoped metrics is a measure relation (Section 3.4 of the Relational Query Interface). This version still does not support a dataset that uses another dataset as its `source` (see [Name Resolution](#name-resolution)).

---

## Extended Metadata

`extended_metadata` on a field or metric holds optional properties that do not change query results: an implementation MUST NOT change query results because one is set. Rationale: [Extended Metadata](extended_metadata.md).

| Property | Applies to | Type |
|----------|------------|------|
| `group_labels` | field, metric | array of strings |
| `hidden` | field, metric | boolean |
| `desired_direction` | metric | string (enum) |
| `default_aggregation` | field | string (enum) |
| `default_time_granularity` | field | string (enum) |

A property on the wrong kind of object, such as `desired_direction` on a field, is a schema error.

### Group labels

One or more groups, such as field-list folders (`Revenue`, `Financial Metrics`). Groups do not form a hierarchy or a drill path.

### Hidden

`hidden: true` asks consumers to leave the field or metric out of field lists. A hidden field or metric can still be queried and referenced by name. `hidden` is not access control; consumers MUST NOT rely on it to protect data.

### Desired direction

Whether a higher value of the metric is better. It is set on the metric, not the field, because one field can back metrics with opposite directions, such as revenue and refunds.

| Value | Meaning |
|-------|---------|
| `higher_is_better` | An increase is better |
| `lower_is_better` | A decrease is better |
| `neutral` | Neither direction is better |

### Default aggregation

The aggregation a consumer should suggest for the field.

| Value | Meaning |
|-------|---------|
| `sum`, `avg`, `min`, `max`, `count`, `count_distinct` | The corresponding aggregate |
| `median` | `MEDIAN` |
| `stddev`, `variance` | `STDDEV`, `VARIANCE` (sample statistics) |
| `none` | Do not aggregate implicitly |

Omitting the property means no preference, and the consumer applies its own default. `none`, for example on a numeric identifier such as `customer_id`, means a consumer SHOULD NOT add an aggregate unless the user requests one.

### Default time granularity

The time bucket a consumer should suggest for a time dimension (see [Dimension Object](#dimension-object)).

| Value | Meaning |
|-------|---------|
| `day`, `week`, `month`, `quarter`, `year` | Suggest that bucket |
| `auto` | The consumer chooses the bucket from the query's time range |

Omitting the property means no preference. A consumer that does not support `auto` uses its own default.

### Example

```yaml
datasets:
  - name: orders
    source: sales.public.orders
    fields:
      - name: customer_id
        expression:
          sql: customer_id
        display_name: Customer ID
        extended_metadata:
          default_aggregation: none
      - name: order_date
        expression:
          sql: order_date
        datatype: Date
        dimension:
          is_time: true
        display_name: Order Date
        extended_metadata:
          default_time_granularity: auto
      - name: amount
        expression:
          sql: amount
        display_name: Sales Amount
        extended_metadata:
          default_aggregation: sum
          group_labels: [Revenue, Financial Metrics]
      - name: refund_amount
        expression:
          sql: refund_amount
        extended_metadata:
          hidden: true
    metrics:
      - name: total_refunds
        expression:
          sql: SUM(refund_amount)
        display_name: Total Refunds
        extended_metadata:
          desired_direction: lower_is_better
          group_labels: [Revenue]
```

---

## Non-portable Extensions

`nonportable_extensions` carries vendor-specific state for a round trip. Each entry
has a vendor name and a structured `data` object. This area is not portable Ossie
behavior.

### Portability

Nothing defined in this specification relies on any property in the extension area.
Core semantics are standalone.

1. Core semantics MUST NOT depend on extensions. The core specification, the schema,
   and compliance tests MUST define and validate portable behavior with the extension
   area ignored. A conforming implementation MUST NOT need to read
   `nonportable_extensions` to produce the behavior this specification defines.
2. Behavior defined only through extensions is non-portable and MUST NOT be presented
   as portable Ossie behavior.
3. Producers SHOULD use core constructs wherever they can express the intended
   semantics, rather than duplicating those concepts in extensions.

The core schema never references the structure under `data`. It defines no reserved
key and no common sub-key. Keys under `data` are entirely vendor-defined. Vendor
schemas live outside core-spec. A schema or validator can check that a payload is
JSON. It cannot decide whether that payload means what its author intended.

Consumers MUST preserve `data` they do not understand and MAY ignore it.

### Schema

```yaml
nonportable_extensions:
  - vendor_name: string  # Free-form string identifying the vendor
    data: object         # Vendor-defined keys; values must be JSON
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `vendor_name` | string | Yes | Free-form identifier for the vendor or organization that owns the extension |
| `data` | object | Yes | Vendor-specific key/value data. May be empty (`{}`) |

Values may be any JSON value: strings, numbers, booleans, `null`, arrays, or nested
objects. A `null` inside `data` is preserved as written, unlike optional core fields,
which are omitted when they are `null`.

### JSON representability

`data` MUST be representable as JSON. Keys are strings. Values are JSON values.

YAML has pitfalls for interoperability with JSON, so quote defensively: quote any
scalar YAML would otherwise read as a boolean, a number, or a date. This table is
not exhaustive.

| Written | What a loader may produce |
|---------|---------------------------|
| `yes`, `NO` | a boolean, or the string that was written |
| `true`, `false` | a boolean in YAML 1.1 and YAML 1.2 |
| `010` | the integer 8, or the integer 10 |
| `1e3` | the number 1000, or the string `1e3` |
| `2024-01-01` | a date, not the string `2024-01-01` |

Quoted and unquoted examples are in
[extensions/nonportable_extensions.md](../extensions/nonportable_extensions.md).

### Vendor Names

The `vendor_name` field is a free-form string, allowing any vendor or organization to
define non-portable extensions without requiring changes to the core specification.

For a non-normative catalog of `vendor_name` values well-known tools use, see
[extensions/vendors.md](../extensions/vendors.md).

### Example

```yaml
- vendor_name: DB_VENDOR
  data:
    some_setting: value
    nested:
      option: true
```

The `data` payload is a structured object that Ossie carries but does not
interpret. For vendor-specific extension examples and the known-vendor catalog,
see [extensions/vendors.md](../extensions/vendors.md).

---

## Name Resolution

An Ossie model has three levels of names:

1. **Source columns.** The columns of the table, view, or query named by a
   dataset's `source`. The Ossie document does not declare them. When the
   `source` is a measure relation, some of its columns are measures; only a
   dataset-scoped metric can refer to them, inside `AGG` (see
   [Metric Scoping](#metric-scoping), rules 7 to 9).
2. **Dataset fields.** The fields declared in a dataset's `fields`. Each field
   is defined in terms of that dataset's source columns, just as a view's
   `SELECT` list can only reference columns from its `FROM` clause. A dataset's
   fields are its public interface.
3. **Metrics.** Dataset-scoped metrics (`datasets[].metrics`) and model-scoped
   metrics (the model-root `metrics`), defined in terms of dataset fields.
   Dataset-scoped metrics may also use their own dataset's source columns,
   written as `source.column`, and evaluate its source measures with
   `AGG(source.measure)`.

Apart from a dataset's own fields and dataset-scoped metrics, nothing reaches
through a dataset to its source columns. A dataset that declares no fields
exposes nothing to keys, relationships, or model-scoped metrics.

| Where the name appears | What it refers to |
|------------------------|-------------------|
| Field `expression` | A column of the same dataset's `source` that is not a measure |
| `datasets[].primary_key`, `datasets[].unique_keys` | A field of the same dataset |
| `relationships[].from_columns` | A field of the `from` dataset |
| `relationships[].to_columns` | A field of the `to` dataset |
| Dataset-scoped metric `expression` (`datasets[].metrics`) | Unqualified: a field of the same dataset. `source.column`: a column of its `source` that is not a measure. Inside `AGG`: a measure column of its `source`, qualified as `source.measure` |
| Model-scoped metric `expression` (model-root `metrics`) | A field of the named dataset, qualified as `dataset.field`. Inside `AGG`: a dataset-scoped metric of the named dataset, qualified as `dataset.metric` |

For example, a dataset can expose the source column `o_totalprice` as the
field `total_amount`, and derive `total_usd` from `total_cents`:

```yaml
datasets:
  - name: orders
    source: sales.public.orders   # columns: o_orderkey, o_custkey, o_totalprice, total_cents
    primary_key: [order_id]       # field name, not o_orderkey
    fields:
      - name: order_id
        expression:
          sql: o_orderkey      # source column
      - name: customer_id
        expression:
          sql: o_custkey
      - name: total_amount
        expression:
          sql: o_totalprice
      - name: total_usd
        expression:
          sql: total_cents / 100.0

relationships:
  - name: orders_to_customers
    from: orders
    to: customers
    from_columns: [customer_id]   # field of orders, not o_custkey
    to_columns: [id]              # field of customers (dataset not shown)

metrics:
  - name: total_revenue
    expression:
      sql: SUM(orders.total_usd)   # field, not a source column
```

In this model, these references are invalid:

- `SUM(orders.o_totalprice)` and `from_columns: [o_custkey]`, because
  `o_totalprice` and `o_custkey` are source columns, not fields of `orders`.
- `SUM(total_usd)` in a model-scoped metric, because model-scoped metric
  expressions must qualify field names with the dataset name, even when only
  one dataset has a field with that name.
- `SUM(o_totalprice)` in a metric declared on `orders`, because an unqualified
  name in a dataset-scoped metric must be a declared field. Write
  `SUM(source.o_totalprice)` to refer to the source column.

If a field and a source column share a name (as in a field `amount` defined as
`amount`), the name refers to the source column inside that dataset's field
expressions and to the field everywhere else. A dataset-scoped metric can
still refer to the source column as `source.amount`.

Consumers that generate SQL against the source tables, rather than against a
layer that exposes the fields, must replace each field reference with the
field's expression, and each `source.column` reference with `column`. For
example, `SUM(orders.total_amount)` compiles to `SUM(o_totalprice)` over
`sales.public.orders`, and a dataset-scoped `AGG(source.total_revenue)`
compiles to `AGG(total_revenue)` over the dataset's `source`.

This version of the specification does not support:

- a field expression that refers to another field, in the same or another
  dataset;
- a metric expression that refers to another metric, except a model-scoped
  metric that evaluates a dataset-scoped metric with `AGG(dataset.metric)`;
- a dataset that uses another dataset as its `source`.

Future versions may add these.

---

## Multi-file Models

A semantic model may be stored as several files in one folder: a **split model
document** that holds the model-level properties and whose `datasets` entries
may be references to **dataset documents**, each holding one dataset. Each dataset can then be edited in its
own file. Resolving the split model document gives one ordinary semantic model
document, and that is what every consumer reads: the exchange unit stays one
model per document.

### Split Model Document

Validated by [`ossie-split-model-schema.json`](ossie-split-model-schema.json): a
[semantic model](#semantic-model) whose `datasets` entries may be references to
dataset documents. `ossie-split-model-schema.json` validates a model document as
authored; `ossie-schema.json` validates it as exchanged.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `version` | string | Yes | Apache Ossie specification version (`0.3.0.dev0`) |
| `name` | string | Yes | Unique identifier for the semantic model |
| `datasets` | array | Yes | Non-empty; each entry an inline dataset or a dataset reference |
| `description`, `ai_context`, `relationships`, `metrics`, `nonportable_extensions` | | No | As in a [semantic model](#semantic-model) |

A dataset reference:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Must equal the `name` of the dataset the referenced document holds |
| `iri` | string | Yes | The referenced document's file name in this document's folder (see [Same-folder Rule](#same-folder-rule)) |

An entry with an `iri` is a reference; any other entry is an inline dataset. A
reference holds only `name` and `iri`.

A reference's `name` must equal the name of the dataset its document holds, so a
dataset document enters a model under its own name only. Two references to one
file in one model are two datasets with one name, a duplicate-name error. Using
one dataset document under several names in one model (`date_dim` as
`sold_date` and `returned_date`) is outside this version of the specification.

Relationships and model-scoped metrics stay in the split model document.

### Dataset Document

Validated by [`ossie-dataset-schema.json`](ossie-dataset-schema.json).

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `version` | string | Yes | Must equal the split model document's `version` |
| `dataset` | object | Yes | One dataset, exactly as in a semantic model's `datasets` (see [Datasets](#datasets)) |

A dataset document is recognized by its top-level `dataset`, not by its file
name. It is not a semantic model and is not validated on its own: it is checked
while resolving a split model document that references it. Naming dataset documents
`<dataset name>.dataset.yaml` is recommended but not required.

### Same-folder Rule

A reference's `iri` is a relative reference of one path segment that
names a file in the split model document's own folder:

- it has no scheme, authority, query or fragment, and no `/` or `\`;
- it is percent-decoded once, strictly: every `%` begins two hexadecimal
  digits, and the decoded bytes are UTF-8;
- the decoded name is not empty, `.` or `..`, and contains no NUL, `/` or `\`.

Where resolution reads from a file system, the decoded name must equal an entry
of the folder exactly, case included, so a reference resolves alike on every
file system. The entry must be a regular file directly inside the folder; a
symbolic link to a file in the same folder is allowed, one that leads out of it
is not.

### Resolution

1. Check the split model document against its schema.
2. For each reference entry, in order: check the same-folder rule; read and
   parse the file it names; the file must be a dataset document that is valid
   against its schema, whose `version` equals the split model document's, and
   whose dataset's `name` equals the entry's `name`.
3. The resolved document is the split model document with each reference
   replaced by the dataset its document holds.
4. The resolved document is validated as an ordinary document, against
   [`ossie-schema.json`](ossie-schema.json) and every rule of this
   specification. Relationships and model-scoped metrics resolve dataset names
   as in any single document; no new rule applies.

Each of these is a resolution error, reported naming the documents involved
(by file path where resolution reads from a file system):

- an `iri` that breaks the same-folder rule, or names a file that is missing,
  not a regular file, unreadable, not UTF-8 text, not YAML or JSON, or not a
  dataset document;
- a dataset document that fails its schema;
- a dataset document whose `version` differs from the split model document's,
  reported once, naming both;
- a reference whose `name` differs from its dataset's `name`.

Resolution reports every error of steps 1 and 2 it finds, and stops before
step 3 if there is any. Duplicate dataset names, two references to one file
included, are reported in step 4, as in any document.

`ossie-schema.json` does not change: a resolved document's `datasets` entries
are all datasets, so a consumer that is given a split model document without
resolving it fails schema validation at the reference entry, whose `iri` names
the document to resolve.

### Splitting

Splitting a document gives a split model document holding every model-level
property, no inline datasets, and one reference per dataset in `datasets`
order, plus one dataset document per dataset, with the document's
`version`. Resolving a split gives back a document equal to the original. The
file names are the splitter's choice.

Sharing one dataset document between several split model documents is outside
this version of the specification.

### Example

A split model document, `sales.semantic_model.yaml`:

```yaml
version: 0.3.0.dev0
name: sales
datasets:
  - name: orders
    iri: orders.dataset.yaml
  - name: customers
    iri: customers.dataset.yaml
relationships:
  - name: orders_to_customers
    from: orders
    to: customers
    from_columns: [customer_id]
    to_columns: [id]
```

and one of its dataset documents, `orders.dataset.yaml`, in the same folder:

```yaml
version: 0.3.0.dev0
dataset:
  name: orders
  source: sales.public.orders
  primary_key: [order_id]
  fields:
    - name: order_id
      expression:
        sql: o_orderkey
    - name: customer_id
      expression:
        sql: o_custkey
```

[`examples/tpcds_split/`](../examples/tpcds_split/) is the
[TPC-DS example](../examples/tpcds_semantic_model.yaml) split this way.

---

## Complete Example

Here's a complete semantic model example showing all components working together:

```yaml
version: 0.3.0.dev0
name: ecommerce_analytics
description: E-commerce sales and customer analytics
ai_context:
  instructions: "Use this model for analyzing sales trends, customer behavior, and product performance"

datasets:
  - name: orders
    source: sales.public.orders
    primary_key: [order_id]
    description: Customer orders
    fields:
      - name: order_id
        expression:
          sql: order_id
        description: Order identifier

      - name: customer_id
        expression:
          sql: customer_id
        description: Customer identifier

      - name: order_date
        expression:
          sql: order_date
        datatype: Date
        dimension:
          is_time: true
        description: Order date

      - name: amount
        expression:
          sql: amount
        description: Order amount

    # Dataset-scoped: resolves entirely within the orders dataset
    metrics:
      - name: total_amount
        expression:
          sql: SUM(amount)
        description: Total order amount
        datatype: Decimal

  - name: customers
    source: sales.public.customers
    primary_key: [id]
    description: Customer information
    fields:
      - name: id
        expression:
          sql: id
        description: Customer identifier

      - name: email
        expression:
          sql: email
        description: Customer email

    # Dataset-scoped: resolves entirely within the customers dataset
    metrics:
      - name: customer_count
        expression:
          sql: COUNT(DISTINCT id)
        description: Total number of customers
        datatype: Integer
        ai_context:
          synonyms:
            - "total customers"
            - "customer base"

relationships:
  - name: orders_to_customers
    from: orders
    to: customers
    from_columns: [customer_id]
    to_columns: [id]

metrics:
  # Model-scoped: spans orders and customers via the relationship
  - name: revenue_per_customer
    expression:
      sql: SUM(orders.amount) / COUNT(DISTINCT customers.id)
    description: Average revenue per customer
    datatype: Decimal

nonportable_extensions:
  - vendor_name: SNOWFLAKE
    data:
      warehouse: ANALYTICS_WH
```

---

## AI Context Structure

The `ai_context` field can be either a simple string or a structured object with specific keys:

**Simple String:**

```yaml
ai_context: "orders, purchases, sales"
```

**Structured Object:**

```yaml
ai_context:
  instructions: "Use this for sales analysis"
  synonyms:
    - "orders"
    - "purchases"
    - "sales"
  examples:
    - "Show total sales last month"
    - "What's the revenue by region?"
```

### Recommended AI Context Fields

| Field | Type | Description |
|-------|------|-------------|
| `instructions` | string | Instructions for AI on how to use this entity |
| `synonyms` | array | Alternative names and terms |
| `examples` | array | Sample questions or use cases |

---

## Version History

For important merged changes within the unreleased development version,
including rationale and migration impact for consumers, see the
[significant specification change history](../docs/spec_changes.md).

- **0.3.0.dev0** (Unreleased): In-development next minor release. Schema is mutable; do not depend on this version in production.
  - Replaces `0.2.0.dev0`: there is no 0.2.0 release. Documents that declare `version: 0.2.0.dev0` must declare `0.3.0.dev0`.
  - Breaking: `custom_extensions` is renamed to `nonportable_extensions`. The old name is not accepted. `data` is an object, not a JSON-encoded string. A date, a timestamp, or a non-finite float under `data` is a schema error. See [Non-portable Extensions](#non-portable-extensions).
  - Breaking: the `dialects` key of an expression is renamed to `nonportable_dialects`. The old name is not accepted. Only the key changes; its entries and the rules for `sql` are the same. See [Expression Object](#expression-object).
  - Breaking: an `OSSIE_SQL_2026` entry in `nonportable_dialects` is opaque like any other entry. The top-level `sql` is the only portable form, and the rule that it is authoritative over such an entry is removed. A document whose portable form was such an entry moves its text into `sql`. See [Expression Object](#expression-object).
  - Breaking: each standalone document contains one model directly at the root; the `semantic_model` array is removed.
  - Breaking: in `OSSIE_SQL_2026`, `DATEDIFF(part, start_date, end_date)` counts the boundaries of `part` crossed, as `DATEDIFF(month, DATE '2015-12-31', DATE '2016-01-01')` is `1`. Earlier versions did not specify it, and engines differ; an engine that counts whole units elapsed must evaluate an equivalent expression. See [Date Difference](expression_language.md#date-difference).
  - Breaking: in `OSSIE_SQL_2026`, `ROUND(x, d)` breaks ties half away from zero and `/` is true division (`5 / 2` is `2.5`). Earlier versions did not specify either, and engines differ on both; an engine with another default must evaluate an equivalent expression. See [Numeric Semantics](expression_language.md#numeric-semantics).
  - Breaking: in `OSSIE_SQL_2026`, the `DAYOFWEEK` part of `EXTRACT` and `DATE_PART` is the ISO 8601 day number: Monday is `1` and Sunday is `7`. Earlier versions did not specify the numbering, and engines differ; an engine with another numbering must evaluate an equivalent expression. See [Alternative Extraction Syntax](expression_language.md#alternative-extraction-syntax-required).
  - Breaking: metric expressions, `primary_key`, `unique_keys`, and relationship `from_columns`/`to_columns` refer to dataset fields, not columns of the dataset's `source`. Model-scoped metric expressions must use qualified `dataset.field` references; dataset-scoped metric expressions use unqualified field names. Earlier versions did not specify this, and some converters read these names as source columns; those converters must now resolve them as fields. See [Name Resolution](#name-resolution).
  - Dataset-scoped metric expressions may reference columns of the dataset's `source`, written as `source.column`. See [Metric Scoping](#metric-scoping).
  - Model-scoped metric expressions may evaluate a dataset-scoped metric with `AGG(dataset.metric)`. See [Metric Scoping](#metric-scoping).
  - Breaking: a key names each field once. `primary_key` and each `unique_keys` definition may no longer repeat a field, and because field names resolve case-insensitively, `[email, EMAIL]` repeats one. Documents that named a field twice declared fewer columns than they appeared to and now fail validation. A `unique_keys` definition that restates another remains valid and is reported as a warning. See [Datasets](#datasets).
  - Dataset-scoped metric expressions may evaluate a measure of the dataset's `source` with `AGG(source.measure)` when the `source` is a measure relation. A field expression must not refer to a measure column. See [Metric Scoping](#metric-scoping).
  - Relationships may declare `cardinality`: `ManyToOne` (the default), `OneToMany`, or `OneToOne`. Consumers that assume that `from` is the many side must read it. See [Cardinality](#cardinality).
  - Fields and metrics may carry `display_name` and an `extended_metadata` object: `group_labels` and `hidden`, plus `desired_direction` on metrics and `default_aggregation` and `default_time_granularity` on fields. Neither changes query results. See [Extended Metadata](#extended-metadata).
  - A model may be stored as a split model document whose `datasets` may reference dataset documents in its folder, validated by the new `ossie-split-model-schema.json` and `ossie-dataset-schema.json`, and resolved into one ordinary document. `ossie-schema.json` is unchanged. See [Multi-file Models](#multi-file-models).
- **0.1.1** (2025-12-11): Initial release
  - Core semantic model structure
  - Support for datasets, relationships, fields, and metrics
  - Multi-dialect metric expressions
  - Vendor extensibility framework
  - Context for agents

---

## License

See LICENSE file for details.
