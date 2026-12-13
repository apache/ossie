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

# Apache Ossie - Deployment Specification

**Version:** 0.3.0.dev0

## Table of Contents

1. [Overview](#overview)
2. [Deployment Documents](#deployment-documents)
3. [Base and Derived Datasets](#base-and-derived-datasets)
4. [Completeness](#completeness)
5. [One Execution Context](#one-execution-context)
6. [The Required Source Interface](#the-required-source-interface)
7. [Name Resolution](#name-resolution)
8. [Validation Stages](#validation-stages)
9. [Selection and Trust](#selection-and-trust)
10. [What a Deployment Asserts](#what-a-deployment-asserts)
11. [Scope of This Version](#scope-of-this-version)
12. [Conformance](#conformance)
13. [Version History](#version-history)
14. [License](#license)

---

## Overview

A semantic model defines what data means and how it can be queried. A
**deployment** defines which physical data implements that model in one
environment. A deployment document maps each base dataset of one semantic
model to the relation that implements it, so storage can change without a
change to semantic definitions.

One model can have any number of deployments: development, QA and production
warehouses, or different engines. The model is identical in every environment;
only the deployment differs. This serves two needs:

- **Copies stop drifting.** Running one model against several environments no
  longer means a copy of the model per environment.
- **Ownership separates.** The people who define revenue and the people who
  migrate a warehouse are different people. A platform engineer can move a
  model to new storage without edit rights over its semantic definitions.

A deployment is a standalone document that references its model through
`semantic_model_ref`, the same pattern [mapping
documents](../ontology/ontology.md#standalone-mapping-documents) use to
reference an ontology and a model. Deployments apply the same separation in
the other direction, toward physical data.

A deployment names tables, not connections. It standardizes the mapping
document and its failure rules; connections, credentials and execution
infrastructure stay with the consumer, as [Resolving a
Table](../core-spec/spec.md#resolving-a-table) leaves them.

## Deployment Documents

A deployment document references one semantic model and gives one source
binding for every base dataset in it.

| Key | Required | Meaning |
| --- | --- | --- |
| `version` | Yes | Deployment specification version. |
| `name` | Yes | Identifier for this deployment. |
| `description` | No | Human-readable description. |
| `semantic_model_ref` | Yes | A document reference: `name` must equal the model's own `name`; `iri` is optional and says where to resolve it from. |
| `naming` | No | How an unmapped required name resolves to a stored name: `exact` (the default), `upper`, or `lower`. See [Name Resolution](#name-resolution). |
| `sources[]` | Yes | One source binding per base dataset in the referenced model. |
| `sources[].dataset` | Yes | Name of a base dataset in the referenced model, exactly as the model declares it. |
| `sources[].source` | Yes | A `source` exactly as the [core specification](../core-spec/spec.md#source) defines it, with the same resolution rules. In this version it must name a table or view. |
| `sources[].columns` | No | Map from a required source column, in normalized form, to the exact stored column name. |
| `sources[].measures` | No | Map from a required source measure, in normalized form, to the exact stored measure name. |
| `nonportable_extensions` | No | At the root and on each binding, the same mechanism as the [core specification](../extensions/nonportable_extensions.md). Normative behaviour never depends on it. |

A deployment document is recognized by `semantic_model_ref` together with
`sources`. Neither key is a root key of a model or an ontology document, and a
mapping document is recognized by `concept_mappings`, which a deployment does
not have.

`semantic_model_ref` inherits the resolution rules of the [mapping
specification](../ontology/ontology.md#standalone-mapping-documents), not only
its schema: `name` is the reference's identity, and a relative `iri` resolves
against the deployment document's own location. If the document found at `iri`
has a different `name`, or a catalog would resolve `name` to a different
artifact than `iri` identifies, the consumer MUST reject the reference. It
MUST NOT silently choose one.

### Example

One model and two deployments show the whole idea. The model:

```yaml
# sales.semantic_model.yaml (excerpt)
version: 0.3.0.dev0
name: sales
datasets:
  - name: orders
    source: analytics.sales.fct_orders
    primary_key: [order_id]
    fields:
      - name: order_id
        expression: {sql: order_id}
      - name: customer_id
        expression: {sql: customer_id}
      - name: net_revenue
        datatype: Decimal
        expression: {sql: gross_amount - discount_amount}
  - name: customers
    source: analytics.sales.dim_customers
    primary_key: [customer_id]
    fields:
      - name: customer_id
        expression: {sql: customer_id}
```

Production stores upper-case names. Normalized names already match them, so
only the one column whose name truly differs needs an entry:

```yaml
# sales.prod.deployment.yaml
version: 0.3.0.dev0
name: sales_prod
description: Production warehouse deployment
semantic_model_ref:
  name: sales
  iri: ./sales.semantic_model.yaml
sources:
  - dataset: orders
    source:
      kind: table
      identifier:
        - {name: ANALYTICS, level: database}
        - {name: SALES, level: schema}
        - {name: FCT_ORDERS, level: table}
    columns:
      GROSS_AMOUNT: GROSS_AMT
    nonportable_extensions:
      - vendor_name: EXAMPLE
        data: {connection: warehouse_prod}
  - dataset: customers
    source:
      kind: table
      identifier:
        - {name: ANALYTICS, level: database}
        - {name: SALES, level: schema}
        - {name: DIM_CUSTOMERS, level: table}
```

Development runs on an engine that stores lower-case names, with different
table names. `naming: lower` folds every unmapped name once, instead of one
entry per column that renames nothing:

```yaml
# sales.dev.deployment.yaml
version: 0.3.0.dev0
name: sales_dev
semantic_model_ref:
  name: sales
  iri: ./sales.semantic_model.yaml
naming: lower
sources:
  - dataset: orders
    source:
      kind: table
      identifier: [dev, orders_sample]
    columns:
      GROSS_AMOUNT: gross_usd
  - dataset: customers
    source:
      kind: table
      identifier: [dev, customers_sample]
```

The model is identical in both environments. Nothing in it changed to move
from one engine to the other.

## Base and Derived Datasets

A deployment binds **base datasets**: the datasets whose rows come from a
relation outside the model.

- A dataset is a **base dataset** when its `source` names a table or view: a
  structured `kind: table` source or a string in [shorthand
  form](../core-spec/spec.md#string-shorthand).
- A dataset is a **derived dataset** when its `source` is a string that is not
  table shorthand, such as a query. Its definition is part of the model's
  semantics, not of any one environment.

A derived dataset is not bound by a deployment, and a deployment MUST NOT
contain a binding for one. A query source reads tables by name inside its own
text, and this version defines no way to retarget them: a derived dataset is
portable across deployments only once its query reads logical datasets rather
than physical tables, which is a core specification change under separate
discussion. Until then, a model whose derived datasets read physical tables by
name is tied to the environments where those names resolve, deployment or not.

## Completeness

A deployment has exactly one binding for every base dataset in the model. When
a deployment is applied, a bound dataset's own `source` is not used, for any
dataset. There is no fallback to an inline source and no merging of two
deployments.

The reason is safety. If the model's inline sources point at production and a
QA deployment omits one dataset, a fallback would silently query production.
Overlays and partial deployments can come later with explicit composition
rules.

## One Execution Context

All source bindings in a deployment MUST resolve within a single execution
context that can evaluate queries over the referenced model. A consumer MUST
reject a deployment that would require it to federate across systems itself.

An execution context is not a database instance. One Trino connection that
reaches several catalogs is a single context. The test is whether the consumer
would have to implement the cross-system join.

## The Required Source Interface

A dataset faces two ways. The core specification already calls its declared
fields its public interface. This specification names the other side: the
source columns and source measures its expressions depend on. A deployment
binds that inward side, not the fields.

For a field `net_revenue` with the expression `gross_amount -
discount_amount`, the required source interface holds `GROSS_AMOUNT` and
`DISCOUNT_AMOUNT`. It does not hold `net_revenue`.

This changes how a field expression should be read. Once a deployment can
rebind them, `gross_amount` and `discount_amount` are no longer necessarily
names of physical columns. They are logical source members that a deployment
binds to physical ones. In this version those identities are inferred from
expressions; a later version may let a model declare them, with logical types
and descriptions.

The required source interface of a dataset is:

- **Columns:** every source column named by a field expression, plus every
  `source.column` named by a dataset-scoped metric.
- **Measures:** every measure named in `AGG(source.measure)`. If there is at
  least one, the bound relation must be a [measure
  relation](../core-spec/spec.md#measure-relation-as-a-source), as the core
  specification already requires of the `source`.

### Portable and Consumer-Specific Contracts

A consumer derives the interface from the expression forms it will evaluate,
and only those.

- **Portable contract.** The interface derived from `OSSIE_SQL_2026` forms. It
  is the same on every consumer, because that is the one dialect whose
  semantics the specification defines.
- **Consumer-specific contract.** The interface derived from another dialect
  entry that a consumer chooses to evaluate. It exists only for consumers that
  read that dialect.

An unused dialect entry never invalidates a deployment. If a field has a
portable form over `EMAIL_ADDRESS` and a vendor form over `CUSTOMER_EMAIL`, a
deployment that supplies `EMAIL_ADDRESS` is valid for every consumer that
evaluates the portable form. A field with only a vendor or `ANSI_SQL` entry is
deployable only by a consumer that reads that dialect, which is already true
of the field today.

## Name Resolution

The [expression language](../core-spec/expression_language.md) upper-cases
regular identifiers and takes quoted identifiers exactly. The core
specification makes table identifier parts exact stored names, and engines
fold case differently. These rules make the meeting of a normalized column
name and an exact stored column name deterministic:

1. An explicit `columns` or `measures` entry takes precedence over implicit
   resolution.
2. Map keys are required source interface names in normalized form.
3. Map values are exact stored names. The consumer quotes them as delimited
   identifiers, under the rule the core specification sets for [identifier
   parts](../core-spec/spec.md#security).
4. An unmapped name resolves to the stored member whose name exactly matches
   the normalized identifier under the deployment's `naming` policy: the
   normalized name unchanged (`exact`, the default), folded to upper case
   (`upper`), or folded to lower case (`lower`). Where there is no such
   member, an explicit entry is required.
5. Substitution applies to resolved identifiers in the parsed expression,
   never to raw SQL text. A column named `amount` is not rewritten inside a
   string literal, a function name or a reference to a field.

Rule 4 follows the expression language, which compares normalized identifiers
by exact, case-sensitive match. `amount`, `Amount` and `"AMOUNT"` are one
identity there, so they must reach one stored column under a deployment.
Engine-specific folding would let them diverge; the `naming` policy is
declared once in the document, so it stays deterministic and the same on every
consumer. On an engine that stores lower-case names, `naming: lower` replaces
a `columns` map full of entries that rename nothing. The policy folds the
normalized name, including one that came from a quoted identifier; a quoted
name that must keep its case under a folding policy needs an explicit entry. A
model used with no deployment resolves its columns as it does today.

| Mapping entry | Behaviour |
| --- | --- |
| Required entry resolves | Accept |
| Required entry cannot resolve | Reject |
| Applies only to a dialect form the consumer does not evaluate | Ignore |
| Matches no known dependency of the dataset | Warn where the consumer can tell |
| Duplicate key | Reject |
| Two logical members map to one stored member | Permit, subject to semantic realization |

The warning is cheap drift detection: an entry for a column the model no
longer names is the first sign that the model moved on without its deployment.

A mapping keeps the kind of the member, in both directions. A consumer MUST
reject a binding that would satisfy `AGG(source.measure)` with an ordinary
column, and one that would satisfy an ordinary column dependency with a
measure. A `measures` entry is only meaningful when the bound relation is a
measure relation:

```yaml
sources:
  - dataset: order_metrics
    source:
      kind: table
      identifier: [ANALYTICS, SEMANTIC, ORDER_METRICS]   # a measure relation
    measures:
      TOTAL_REVENUE: REVENUE_TOTAL
```

An ordinary fact table with a numeric revenue column is not a measure
relation, and a `measures` entry does not make it one.

The maps rename and nothing else. A deployment that needs a filter, a cast or
a unit conversion binds a view that does that work, and that view must
preserve the dataset's meaning.

## Validation Stages

Ossie documents are read by editors, converters, catalogs and query engines,
and many of them have no database connection. The rules are grouped into four
stages so each tool is held only to the stages it can perform.

| Stage | What is checked | Needs a database | State reached |
| --- | --- | :---: | --- |
| 1. Document validation | Schema, required keys, identifier structure, map shape. | No | Document valid |
| 2. Binding validation | The model reference, dataset references, completeness, and the dependencies that can be derived statically. | No | Binding valid |
| 3. Physical resolution | Relations, columns and measures resolve; types and measure kinds are compatible. | Yes | Physically resolved |
| 4. Semantic verification | Keys, cardinality, grain and expected query results. Optional. | Yes | Semantically verified |

A consumer that does not resolve physical sources is not required to perform
stages 3 or 4. It MUST distinguish a deployment it has only validated from one
whose sources it has resolved. A consumer that executes queries against a
deployment MUST complete physical resolution for the sources it uses before it
uses them. Resolution may be lazy; fallback and partial deployments are still
not allowed.

"Semantically verified" means the stated assertions were checked against
available evidence. It never means semantic equivalence was proved.

### Stage 2 Rules

- A consumer MUST reject a deployment whose `semantic_model_ref` does not
  resolve to exactly one model with that `name`.
- A consumer MUST reject a binding that names a dataset the model does not
  have, a binding that names a derived dataset, a base dataset bound twice,
  and a base dataset with no binding.
- A consumer MUST reject a binding whose `source` does not name a table or
  view: a query cannot be retargeted in this version.
- A consumer MUST reject a `columns` or `measures` map with a duplicate key.
- A consumer that parses queries SHOULD warn when a derived dataset's query
  reads a relation whose identifier equals the declared `source` of a base
  dataset that the deployment binds to a different relation, identifier parts
  compared folded to upper case. The query is not retargeted, so it still
  reads the original relation — the situation the completeness rule exists to
  prevent, reached through a query's own text. A one-part reference that
  names a CTE of its own statement is bound there and is not such a read. A
  consumer that does not parse queries, or a query it cannot parse, skips
  this check; the warning never rejects the document, because the [stated
  limitation](#base-and-derived-datasets) makes the document incomplete, not
  wrong.

### Stage 3 Rules

- Each `sources[].source` resolves under the core specification's [table
  resolution rules](../core-spec/spec.md#resolving-a-table), unchanged. A
  consumer may bind leading parts from its own connection context, and must
  reject with a diagnostic what it cannot bind or represent.
- A consumer MUST reject a deployment whose bindings do not all resolve within
  one execution context.
- A consumer MUST reject, naming the dataset and member, a bound relation that
  lacks a required column or measure for the expression forms it will
  evaluate.
- A consumer MUST reject a `columns` or `measures` entry it cannot apply to a
  form it will evaluate. Within those forms it MUST NOT apply some entries and
  skip others.

## Selection and Trust

### Selection

- A deployment is selected by the user or by explicitly authorized tool
  configuration or policy. If more than one could apply and none was selected,
  the consumer MUST report it and MUST NOT pick one. This mirrors the core
  specification's rule for connections.
- A consumer MUST NOT open a connection or contact a host because a
  deployment, or a document it references, names it.

### Trust

- A deployment can point a model's datasets at any relation. Its authority is
  that of whoever supplied it, not that of the model's author.
- A deployment grants nothing. Every relation resolves under the authorized
  execution identity, whether a user, a service account or a delegated
  identity.
- Access to two relations does not make a mapping between them trustworthy. A
  deployment is a claim that a physical implementation suits a logical model.
  Review and promotion of that claim stay outside the specification; a
  separately managed document is what makes them possible.
- When a deployment is applied, a consumer MUST NOT use connection details
  from the dataset's own `nonportable_extensions` to resolve a source.
- Diagnostics that name tables or columns go to the deploying identity and to
  authorized logs. They are not written into the model or the deployment.

## What a Deployment Asserts

A deployment is correct when each bound relation implements its dataset's
meaning. A consumer can only check part of that, so the obligation is stated
separately from the evidence.

**Semantic realization.** The producer of a deployment asserts that each bound
relation implements the logical dataset's declared semantics: its row grain,
the meaning of each required source column and measure, its declared keys, its
relationships and its measure behaviour. Structural compatibility alone does
not establish this.

Three relations can each supply `GROSS_AMOUNT` with the same type and the same
keys while one holds dollars, one holds cents and one includes sales tax. All
three could pass structural and type validation. Only the one that matches the
model's revenue definition implements it.

| Level | What it establishes | Who establishes it |
| --- | --- | --- |
| Structural | Required columns and measures exist, with the right kind. | Consumer, at stage 3. |
| Type | Expressions evaluate with compatible logical types. | Consumer where it can; partial, because a field's `datatype` describes the result, not its inputs. |
| Semantic | The relation means what the dataset says. | Deployment producer, by assertion. Consumer MAY gather evidence at stage 4. |

**Keys and relationships.** A consumer MAY run physical checks. It SHOULD use
trustworthy constraint metadata where the engine provides it. It MUST reject a
deployment when it knows a declared key or relationship is violated, and say
which.

Violations of declared keys or relationship constraints can invalidate the
intended semantics of a model and produce wrong analytical results.
Implementations that use declared keys to establish measure row identity, or
to optimize execution, must preserve the guarantees of the [Relational Query
Interface](../core-spec/relational_semantics.md).

**Model changes.** A deployment SHOULD be revalidated when the referenced
model changes. A change to a field's expression can add a source dependency,
or change meaning with no structural change at all.

The deployment does not promise that two environments hold the same data. It
promises that the same model means the same thing over each.

## Scope of This Version

This version is one physical relation per base dataset per deployment, with
any number of deployments per model. `Dataset.source` stays required in the
model; making it optional, so a model can be written with no physical source
at all, is a planned follow-up that separates a valid document from an
executable one.

| Left out of this version | Why |
| --- | --- |
| Retargeting a derived dataset's query | A query source reads tables by name, and nothing defines how a deployment reaches inside its text. Derived datasets become portable when they can read logical datasets instead, a core specification change under separate discussion. |
| Several relations for one dataset in one deployment: aggregates, hot and cold tiers | Needs a grain and equivalence claim that conformance tests cannot check yet. `sources` is a list so qualifiers can be added later. |
| Partial deployments, overlays, composing two deployments | Needs explicit composition rules. Until then deployments are complete. |
| Datasets of one model in different systems | Relationships become cross-engine joins, and the dialect for a metric that spans systems is undefined. |
| Query, file and other source kinds in bindings | A binding names a table or view. New kinds are separate work. |
| Expressions in the deployment | A view does this. Expressions here would be a second place to define semantics. |
| A declared, typed source contract | The interface is inferred from expressions in this version. Declaring it with logical types and descriptions is a natural extension. |
| System identity and OpenLineage naming | Environment, database instance, connection, execution identity and lineage namespace are different things. One `system` key would blur them. Consumers supply connection context themselves, under the core specification's resolution rules. |
| Model revision and content identity | Models carry a name and a specification version only. A revision or digest belongs on the shared document reference, not on deployments alone. |

## Conformance

Schema tests show that two tools read the same document. Query-level tests
show whether they compute equivalent answers over equivalent data, which is
the point of a deployment.

**Equivalent results.** Two physical schemas hold the same fixture data under
different table and column names: `ORDER_ID`, `GROSS_AMOUNT` in one,
`order_key`, `gross_amt` in the other. One model, two deployments. Every
portable query in the suite must return the same result over both. The fixture
should grow to cover calculated fields, composite keys, joins, dataset-scoped
and model-scoped metrics, nulls and derived measures.

| Case | Expected |
| --- | --- |
| Complete deployment | Accept |
| Unknown, duplicate or missing dataset binding | Reject at stage 2 |
| Binding for a derived dataset | Reject at stage 2 |
| Wrong or ambiguous model reference | Reject at stage 2 |
| Different table names, different column names | Resolve, same query results |
| Unmapped name with an exact stored match under the naming policy | Resolve |
| Unmapped name with no stored match under the naming policy | Reject, entry required |
| Quoted mixed-case identifiers | Resolved exactly under `naming: exact`; folded under a folding policy unless mapped |
| Missing required source column | Reject at stage 3 |
| Source measure renamed | Measure evaluation preserved |
| Ordinary column bound to a required measure, or the reverse | Reject |
| Unused opaque dialect entry | Portable execution unaffected |
| Map entry with no known dependency | Warn |
| Bindings that span execution contexts | Reject |
| Inline connection details on an overridden source | Never used |
| Known key violation | Reject |
| Several deployments, none selected | Reject |

## Version History

- **0.3.0.dev0 (unreleased, mutable)**
  - Initial deployment specification: a standalone document that binds every
    base dataset of one semantic model to the relation that implements it in
    one environment, with normalized-to-stored name resolution under a
    declared `naming` policy, four validation stages, and the semantic
    realization assertion.

## License

Licensed under the [Apache License, Version 2.0](../LICENSE).
