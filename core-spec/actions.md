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

# Apache Ossie - Actions Specification

> **DRAFT proposal** — under discussion on `dev@ossie.apache.org`
> ([[DISCUSS] Proposal: Action as a concept in the ontology spec](https://lists.apache.org/thread/fdo1lxy0h9p19jm26w256xxfxjtpl9y8)).
> Not part of `0.3.0.dev0` until the discussion reaches consensus. The JSON schema and
> validator follow in a separate change.

**Status:** Draft.
**Contributors:** Actions working group: Bei Li, Ankit Tandon, Kurt Stirewalt, Molham Aref,
Ryuto, Purvaja Narayanaswamy.

This document specifies the schema and semantics for **Actions** (`actions`),
**Constraints** (`constraints`), **Binding Profiles** (`<model>.profile.<name>.yaml`), and
optional **Governance Profiles** (`<model>.governance.<name>.yaml`) in Apache Ossie.
Conformance keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) follow
[RFC 2119](https://www.rfc-editor.org/rfc/rfc2119).

Ossie describes an operation. It does not execute, authorize, or orchestrate it.

This specification separates **Model Conformance** (structural, reference, and layering
validity, checkable statically from definitions alone by schemas, catalogs, and
translators; listed in [Appendix A](#appendix-a-definition-level-checks-model-conformance))
from **Runtime Conformance** (optional execution and policy-enforcement behavior for
platforms that run actions; [§6](#6-conformance-model-vs-optional-runtime-profile)).

The three layers in this document (description, binding, governance) are layers of an
action definition. They are unrelated to the specification layers described in
[`spec_layers.md`](spec_layers.md).

## Table of Contents

1. [Document Structure and Three-Layer Architecture](#1-document-structure-and-three-layer-architecture)
2. [Action Object](#2-action-object-layer-1-logical-contract)
3. [Execution Bindings](#3-execution-bindings-executor-layer-2)
4. [Constraint Object](#4-constraint-object-layer-1-shared-business-rules)
5. [Governance Profile](#5-governance-profile-hooks-and-on_error-layer-3-optional)
6. [Conformance](#6-conformance-model-vs-optional-runtime-profile)
7. [End-to-End Example](#7-end-to-end-example-three-layers)
8. [Optional Profiles and Post-v0.1 Roadmap](#8-optional-profiles-and-post-v01-roadmap)
9. [Appendix A: Definition-Level Checks](#appendix-a-definition-level-checks-model-conformance)
10. [Appendix B: Example Fixture](#appendix-b-example-fixture-recordemployeeexit)

---

## 1. Document Structure and Three-Layer Architecture

### 1.1 Host Placement

This draft places `actions` and `constraints` in the core specification, as two optional
arrays at the root of a semantic model document, beside `datasets`, `relationships`, and
`metrics`:

```yaml
version: 0.3.0.dev0
name: fulfillment
datasets: [ ... ]          # `concept` resolves to datasets and relationships
relationships: [ ... ]
metrics: [ ... ]
actions: [ ... ]           # Layer 1: logical write contracts (§2)
constraints: [ ... ]       # Layer 1: shared business rules and invariants (§4)
```

In a core document, a `concept` reference names a dataset or relationship declared in the
model, and a `field` reference names a field declared on that dataset.

Logical actions and constraints are defined over a model's business concepts and do not
depend on the host. Whether an ontology document can also host them, and the file-naming
and top-level header conventions of standalone profile files (§1.2), remain open for
working group decision. Whatever the host, `concept` references resolve uniformly
against the host's declared datasets (or entities) and relationships.

### 1.2 Three-Layer Separation: Description, Binding, and Governance

Not every consumer executes or governs actions. Data catalogs, lineage tools, and
ontology translators need portable logical definitions without platform endpoints or
runtime policies; platforms sharing one business action need independent physical
bindings; and governance teams need to adjust policy enforcement without modifying
endpoints or store mappings.

Accordingly, Ossie splits actions into **three composable layers**, where Layer 2 and
Layer 3 are **sibling overlays** that mirror the logical model's own keys (`actions:`
matched by `name:`):

| Layer | Contains | Primary consumers | Packaging |
|---|---|---|---|
| **1. Logical Model and Constraints** | `actions` (`name`, `description`, `parameters`, `affects`, `reversibility`, `preconditions`, `ai_context`) and `constraints` (§2, §4) | All Ossie consumers (catalogs, translators, planners, agents) | `<model>.yaml` |
| **2. Binding Profile** | Physical bindings for the model: each action's `executor` (`mcp`, `http`, `grpc`, `sql`, or extension target) and `parameter_map` (§3) | Agents and platforms that query or invoke actions | `<model>.profile.<name>.yaml` per store or environment (or inline `default` shorthand) |
| **3. Governance Profile (optional)** | Model-wide and per-action enforcement policy (`on_error`, `actions[].hooks.pre`, `on_violation`) (§5) | Platforms that enforce policies over writes | `<model>.governance.<name>.yaml` per environment or tier (or inline `default` shorthand) |

Binding and governance profiles are not mapping documents. The one-per-pair rule for
mapping documents does not apply to them, and a model may carry several profiles.

#### Sibling Overlay Layout (recommended for multi-platform or governed models)

Profiles live beside `<model>.yaml` and merge onto the logical model **by `name`**,
using the same top-level `actions:` section as the model itself (so a binding profile
binds datasets, relationships, and actions with one uniform grammar, without extra
wrapper keys):

```text
fulfillment.yaml                    # Layer 1: logical model, declarations only
fulfillment.profile.prod.yaml       # Layer 2: physical bindings (store + action executors)
fulfillment.profile.warehouse.yaml  # Layer 2: read-only analytical binding (disables writes)
fulfillment.governance.prod.yaml    # Layer 3: optional production governance overlay
fulfillment.governance.dev.yaml     # Layer 3: optional dev governance overlay
```

```yaml
# fulfillment.profile.prod.yaml — Layer 2: physical binding profile
name: prod
actions:
  - name: RerouteShipment
    executor:
      mcp:
        server: "https://logistics.example.com/mcp"
        tool: reroute_shipment
        parameter_map: { target_warehouse_id: warehouse_id }
```

```yaml
# fulfillment.profile.warehouse.yaml — Layer 2: read-only analytical binding profile
name: warehouse
actions:
  - name: RerouteShipment
    executor: null             # Withdraws any default executor; keeps catalog and lineage metadata
```

```yaml
# fulfillment.governance.prod.yaml — Layer 3: optional production governance profile
name: prod
on_error: fail_closed
actions:
  - name: RerouteShipment
    hooks:
      pre:
        - { constraint: ShipmentNotDispatched,  on_violation: reject }
        - { constraint: AirFreightOrderMinimum, on_violation: escalate }
```

```yaml
# fulfillment.governance.dev.yaml — Layer 3: dev governance overlay
name: dev
actions:
  - name: RerouteShipment
    hooks:
      pre:
        - { constraint: AirFreightOrderMinimum, on_violation: warn }
```

#### Single-File Inline Shorthand (`default`)

When targeting a single environment, `executor` (Layer 2) and `hooks` (Layer 3) MAY be
inlined directly on an `Action` inside `<model>.yaml`. Inline declarations form the
reserved `default` profile and obey the same validation and override rules as sibling
profiles; the profile name `default` (case-insensitive) MUST NOT be used for a sibling
profile file.

#### Layering and Override Rules

- **Merge by `name`:** Profiles bind or govern declarations that already exist in
  `<model>.yaml` by matching `name`. A profile MUST NOT introduce an action name that is
  absent from the logical model.
- **Declared vs. performable:** An action whose effective `executor` is non-null is
  *performable*. Omitting `executor` or setting `executor: null` in a binding profile
  leaves the action *declared but not performable*, keeping it available for
  cataloging, lineage, and lossless model interchange.
- **Binding profile boundary (Layer 2):** A binding profile MAY set or override physical
  bindings, including `actions[].executor` (or `executor: null`). It MUST NOT modify
  Layer 1 fields (`parameters`, `affects`, `reversibility`, `preconditions`,
  `ai_context`), `constraints` definitions, or Layer 3 `hooks`/`on_error`.
- **Governance profile boundary (Layer 3):** A governance profile MAY set, patch, or
  clear `on_error` and `actions[].hooks`. It MUST NOT modify Layer 1 fields,
  `constraints` definitions, or Layer 2 `executor`.
- **`sql` executor placement:** Address executors (`mcp`, `http`, `grpc`) MAY be declared
  inline on the logical model as defaults and overridden per binding profile. Because a
  `sql` executor references a specific store's physical table and column names and
  dialect, a multi-profile model MUST place `sql` executors in each store's binding
  profile rather than inline in `<model>.yaml` (single-file models with inline table
  bindings are the exception).
- **Inheritance and `hooks` patching:** A profile that omits an action inherits any
  lower-precedence declaration. In a governance profile, setting `hooks: null` disables
  all inherited hooks on that action. When a governance profile specifies `hooks.pre`
  entries, they merge into inherited hooks keyed by `constraint`: unmentioned hooks
  remain intact, new `constraint` entries are appended, matching entries override
  `on_violation` in either direction (for example `escalate` to `warn` in `dev`, or
  `warn` to `reject` in `prod`), and `on_violation: null` removes that single inherited
  hook. `on_violation: null` MUST NOT appear on an inline base `Action`.

---

## 2. `Action` Object (Layer 1: Logical Contract)

An `Action` defines the platform-independent business contract of a write operation.

| Field | Type | Layer | Required | Description |
|---|---|---|---|---|
| `name` | `Identifier` | 1 | **Yes** | Unique action identifier (`^[A-Za-z][A-Za-z0-9_]*$`). |
| `description` | `string` | 1 | Recommended | Human-readable summary of business intent. |
| `parameters` | `ActionParameter[]` | 1 | No | Typed scalar input arguments (§2.1). |
| `affects` | `AffectedConcept[]` | 1 | Recommended | Concepts and fields created, modified, or deleted (§2.2). |
| `reversibility` | `Reversibility` | 1 | No | Whether and how completed changes can be undone (§2.3). |
| `preconditions` | `Identifier[]` | 1 | No | Constraints (§4) the action expects to hold before it runs. Declarative only: listing a constraint does not enforce it. A governance profile (§5) decides whether and how it is checked. |
| `ai_context` | string/object | 1 | No | Non-normative planning guidance (`instructions`, `synonyms`, `examples`). MUST NOT be used as an enforcement gate (§2.4). |
| `nonportable_extensions` | array | 1 | No | Vendor-specific metadata preserved verbatim. See [Non-portable Extensions](spec.md#non-portable-extensions). |
| `executor` | `Executor \| null` | 2 (shorthand) | No | Optional inline default execution binding (§1.2, §3). Prefer sibling binding profiles for multi-platform models and `sql` executors. |
| `hooks` | `ActionHooks \| null` | 3 (shorthand) | No | Optional inline governance hooks (§1.2, §5). Prefer sibling governance profiles for governed deployments. |

### 2.1 Parameters (`parameters`)

In v0.1, each parameter carries a scalar value and resolves its type either by
**projecting** a concept field or by **declaring** a scalar `datatype` inline
(list-valued parameters for bulk operations are reserved for future versions):

```yaml
parameters:
  # Projected from a concept field
  - field: Order.order_id         # Omitted `name` defaults to `order_id`
  - name: source_account
    concept: Account              # Two-key projection form
    field: account_id
    description: Account debited.
  - name: target_account
    field: Account.account_id     # Dotted shorthand (Concept.field)
    description: Account credited.
  # Declared inline (call-specific inputs)
  - name: amount
    datatype: Decimal             # Ossie DataType (see spec.md, Data types)
    description: Amount to transfer.
  - name: reason
    datatype: String
    required: false               # Required unless `default` or `required: false` is set
```

**Rules:**

- **Concept and field resolution:** In a projected parameter, `concept` MUST resolve to a
  dataset or relationship declared in the model, and `field` MUST resolve to a field
  declared on that `concept` (projecting a field from a concept that declares no fields
  is rejected). Naming a concept in `datatype` MUST be rejected (project its identifier
  field instead). Composite keys use one projected parameter per key field.
- **Inheritance and override:** A projected parameter inherits `datatype`,
  `description`, `label`, and `ai_context` from the referenced field. Specifying
  `description`, `label`, or `ai_context` on the parameter overrides the inherited value
  for that parameter; `datatype` MUST NOT be restated.
- **Disambiguation:** Multiple parameters on the same action sharing a projected
  `Concept.field` or declared `datatype` MUST each provide a distinct `description`.
- **Optionality and defaults:** A parameter with neither `default` nor `required: false`
  is required. Setting `required: true` alongside `default` MUST be rejected.
- **v0.1 identifier mapping boundary:** v0.1 assumes projected parameters map 1:1 to
  target wire identifiers (via `parameter_map` renaming in §3). Cross-system
  identifier lookups and unique target-record resolution (holding calls on zero or
  ambiguous matches) are deferred to P1 (§8).

**Usage:**

- **Scoped discovery and UI binding:** Runtimes or operational UIs inspecting an `Order`
  record can filter the model for actions projecting `Order.order_id` (surfacing
  `CancelOrder` or `IssueCredit` and binding the selected key).
- **Schema consistency and governance:** Validators detect type mismatches when a concept
  field's `datatype` changes, and audit loggers can propagate field-level sensitivity or
  masking metadata to projected arguments.
- **Target record lookup:** Projected parameters identify the target record and proposed
  field values evaluated by `hooks.pre` (§5).

### 2.2 Blast Radius (`affects`)

`affects` lists the concepts and fields an action creates, modifies, or deletes:

```yaml
affects:
  - concept: Account
    operation: modify              # create | modify | delete
    fields: [balance, updated_at]  # Optional: narrows which fields are written
  - concept: Transfer
    operation: create
  - concept: DraftOrder
    operation: delete
  - TransferDebits                 # Shorthand for { concept: TransferDebits }, operation unspecified
```

**Rules:**

- `concept` MUST resolve to a dataset or relationship declared in the model.
- `fields`, when present, MUST resolve to fields declared on `concept` (naming `fields`
  on a concept that declares no fields is rejected). `operation: delete` removes the
  entire concept instance, so `fields` MUST be omitted when `operation: delete`
  (clearing an individual field on an existing record uses `operation: modify` with
  `fields`).
- `operation` is optional. When it is omitted (including the bare-name shorthand), the
  action writes `concept` without saying how, and consumers MUST treat it as possibly
  creating, modifying, or deleting instances.
- Duplicate `(concept, operation)` entries MUST be rejected.

**Usage:**

- **Metric and cache invalidation:** Query engines can intersect `affects` with metric
  dependencies. For example, `CancelOrder` modifying `Order.status` invalidates cached
  results for metrics filtering on `Order.status`, whereas an action modifying
  `Order.memo` does not.
- **Execution sandboxing and write allowlists:** Gateways and policy proxies can restrict
  actions by blast radius (such as blocking `operation: delete` or compiling table and
  column write allowlists).

### 2.3 Reversibility (`reversibility`)

`reversibility` describes whether an action's committed effects can be undone, for
example when a later step in a multi-step workflow fails after this action has already
completed:

```yaml
actions:
  # Undone via a paired action
  - name: RerouteShipment
    parameters: [{ field: Shipment.shipment_id }, { field: Warehouse.warehouse_id }]
    reversibility:
      kind: compensating
      compensating_action: RestoreOriginalWarehouse
      window: "PT2H"               # Optional ISO-8601 duration during which undo is valid
  # Cannot be undone once completed
  - name: PurgeCustomerData
    parameters: [{ field: Customer.customer_id }]
    reversibility:
      kind: irreversible
```

**Rules:**

- `kind` MUST be `compensating` or `irreversible`.
- When `kind: compensating`, `compensating_action` is REQUIRED and MUST resolve to a
  declared `Action` in the model (which defines its own `parameters`, bindings, and
  governance). `window` is an optional ISO-8601 duration after completion within which
  compensation is valid.
- When `kind: irreversible`, `compensating_action` MUST NOT be set.
- **v0.1 parameter binding boundary:** In v0.1, inputs to `compensating_action`
  correspond to matching parameter names or projected `Concept.field` inputs from the
  forward action by convention. Explicit parameter and output mapping (such as
  forwarding newly created IDs returned by the original action) and residual-effect or
  recovery-SLA metadata are deferred to P1/P2 (§8).

**Usage:** Workflow orchestrators can undo completed steps by invoking
`compensating_action` within `window`, while planners can sequence `irreversible` steps
last or require confirmation before running them.

### 2.4 Planning Guidance (`ai_context`)

`ai_context` provides natural-language hints (`instructions`, `synonyms`, `examples`) to
help AI agents discover and plan action calls, using the same structure as
[AI Context](spec.md#ai-context-structure) elsewhere in the core specification.
`ai_context` is **strictly non-normative for enforcement**: platforms MUST NOT treat
`ai_context` prose as a policy gate in place of deterministic `constraints` (§4) and
governance (§5).

---

## 3. Execution Bindings (`Executor`) (Layer 2)

Execution bindings attach a logical `Action` to a concrete callable target on a given
platform or store inside `<model>.profile.<name>.yaml` (or inline as the `default`
profile).

When `executor` is present and non-null, it MUST specify **at most one** standard
protocol target (`mcp`, `http`, `grpc`, or `sql`). If none of the four standard protocol
targets is specified, the `executor` MUST declare at least one vendor-namespaced
callable target in `nonportable_extensions` (for example, platform-native agent tools,
language SDK wrappers, or internal functions).

```yaml
# MCP tool
executor:
  mcp:
    server: "https://logistics-mcp.example.com/mcp"
    tool: reroute_shipment
    parameter_map:                 # Optional (mcp, http, grpc): Action param -> wire name
      target_warehouse_id: warehouse_id
```

```yaml
# HTTP / REST
executor:
  http:
    endpoint: "https://api.example.com/v1/orders/{order_id}:cancel"
    method: POST                   # POST | PUT | PATCH | DELETE
```

```yaml
# gRPC
executor:
  grpc:
    service: acme.fulfillment.v1.OrderService
    method: CancelOrder
```

```yaml
# Transactional SQL (placed in the store's binding profile for multi-profile models)
executor:
  sql:
    dialect: POSTGRES              # Optional when inferred from the bound data source
    statements:
      - "UPDATE accounts SET balance = balance - @amount WHERE id = @source_account"
      - "UPDATE accounts SET balance = balance + @amount WHERE id = @target_account"
```

```yaml
# Platform-native / SDK callable (via nonportable_extensions)
executor:
  nonportable_extensions:
    - vendor_name: ACME_SDK
      data:
        runtime: python
        callable: "acme_fulfillment.orders:cancel_order"
```

**Rules:**

- **Required coordinates:** `server` and `tool` (`mcp`), `endpoint` and `method`
  (`http`), `service` and `method` (`grpc`), and at least one non-blank statement
  (`sql`) MUST be non-empty.
- **Parameter mapping (`parameter_map`):** `mcp`, `http`, and `grpc` targets MAY declare
  `parameter_map` (`map<Identifier, string>`) to rename semantic `Action.parameters` to
  target wire argument, path, or field names; unmapped parameters default to their
  declared `name` (`sql` binds `@<param>` directly inside `statements`). Every key in
  `parameter_map` MUST resolve to a declared parameter on the enclosing `Action`, every
  value MUST be non-empty, and the resulting wire parameter names across mapped and
  unmapped parameters MUST be unique.
- **Type compatibility:** `Executor` bindings rename parameters only and MUST NOT perform
  lossy coercions or semantic value transformations (such as unit scaling or enum
  remapping). Runtimes MAY apply standard lossless wire encodings required by the target
  protocol or schema (such as ISO-8601 strings for `Date`/`DateTime`, string-encoded
  `Decimal` or 64-bit `Integer` values, and URL-encoded `http` path parameters). Any
  incompatible or lossy type mismatch between an `Action` parameter's resolved
  `datatype` (§2.1) and the target callable's schema (such as MCP `inputSchema`, OpenAPI
  schema, gRPC `.proto` descriptor, or SQL parameter type) MUST fail static validation
  when target schema metadata is available (and be rejected before execution by
  conforming runtimes; §6).
- **`sql` statements and transactions:** Each entry in `statements` MUST be a single
  `INSERT`, `UPDATE`, `DELETE`, `MERGE`, or `CALL` statement without embedded `;`
  separators (other than an optional trailing `;`), and every `@<param>` placeholder MUST
  resolve to a declared parameter on the enclosing `Action` so values are bound as
  prepared parameters rather than string interpolation. Statements use the physical
  table and column names of the bound store; in multi-profile models, `sql` executors
  MUST live in the store's binding profile rather than inline in `<model>.yaml` (§1.2).
  For conforming runtimes (§6), direct DML statements (`INSERT`, `UPDATE`, `DELETE`,
  `MERGE`) execute atomically in a single transaction, whereas `CALL` defers transaction
  boundary management to the invoked stored procedure.
- **Authentication and secrets:** An executor MAY declare an optional `security` block
  describing how a caller authenticates to the target: `scheme` (for example `oauth2`,
  `api_key`, `bearer`, `iam`, `basic`, or `none`), `scopes` (`string[]`), and
  `principal_mode` (`service`, `on_behalf_of_user`, or `agent_identity`, where the call
  runs as the agent's own identity). The block is descriptive only. It
  MUST NOT contain credentials or secret values, and declaring it neither grants nor
  checks access. Wire-level discovery (MCP OAuth metadata, OpenAPI `securitySchemes`,
  database IAM) remains authoritative at runtime. Caller context for business
  authorization rules is deferred to P1 (§8). An executor MUST NOT store credentials or
  secrets.
- **Retries and timeouts (v0.1 boundary):** v0.1 does not yet define idempotency or
  outcome-lookup declarations (deferred to P1; §8). Absent explicit idempotency
  metadata, callers and runtimes MUST NOT assume an action is safe to retry
  automatically after a timeout or lost response.

Example of optional binding security metadata (descriptive, no secrets):

```yaml
executor:
  mcp:
    server: "https://hr.example.com/mcp"
    tool: terminate_employee
    security:
      scheme: oauth2
      scopes: [hr.employees.write]
      principal_mode: on_behalf_of_user
```

---

## 4. `Constraint` Object (Layer 1: Shared Business Rules)

`constraints` define reusable, deterministic boolean business rules and data invariants
over the model's concepts (datasets and relationships). Constraints are independent of
any single consumer: they MAY be evaluated by data quality checks, dataset validation
pipelines, query engines, or attached to actions via a Governance Profile (§5).

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `Identifier` | **Yes** | Unique constraint identifier within the model. |
| `description` | string | **Yes** | Human-readable explanation of the rule. |
| `concepts` | `Identifier[]` | No | Concepts (datasets or relationships) governed by this rule (derived from `expression` when omitted; recommended when `expression` is omitted). |
| `expression` | object | No | Deterministic boolean predicate over `<Concept>.<field>`, using the core [Expression Object](spec.md#expression-object). Omitting `expression` declares an externally enforced rule. |
| `external_ref` | `ExternalRuleRef` | No | Authoritative reference (`uri` string, or `{ uri, version }`) to an externally maintained rule without copying its logic. |
| `ai_context` | string/object | No | Optional non-normative semantic context. |
| `nonportable_extensions` | array | No | Vendor-specific metadata preserved verbatim. |

```yaml
constraints:
  - name: ShippedOrdersNotCancelled
    concepts: [Order]
    description: An order with a recorded shipment timestamp cannot have status CANCELLED.
    expression:
      sql: "NOT (Order.status = 'CANCELLED' AND Order.shipped_at IS NOT NULL)"
  - name: ShipmentNotDispatched
    concepts: [Shipment]
    description: Shipment status is PENDING or BACKORDERED.
    expression:
      sql: "Shipment.status IN ('PENDING', 'BACKORDERED')"
  - name: AirFreightOrderMinimum
    concepts: [Shipment]
    description: Air-tier shipments belong to orders valued at $500 or more.
    expression:
      sql: "NOT (Shipment.carrier_tier = 'AIR' AND Shipment.order_value < 500)"
  - name: WarehouseStockReserved
    concepts: [Warehouse, Shipment]
    description: Target warehouse holds reservable stock for the shipment (enforced by inventory service).
    external_ref:
      uri: "urn:acme:policy:inventory:warehouse-stock-reserved"
      version: "2.1"
```

**Rules:**

- **No implicit side effects:** Declaring a `Constraint` has no side effect on its own;
  consumers opt into evaluating it (such as a data quality pipeline checking `Order`
  constraints across a table, or a Governance Profile attaching constraints in
  `hooks.pre`). Listing a constraint in an action's `preconditions` (§2) is likewise
  declarative and triggers no evaluation.
- **Concept resolution:** Every concept listed in `concepts`, when present, MUST resolve
  to a dataset or relationship declared in the model.
- **Deterministic expressions:** When `expression` is present, v0.1 establishes
  row-level boolean predicates in the portable `sql` form (`OSSIE_SQL_2026`, valid in a
  SQL `WHERE` or `CHECK` clause) referencing `<Concept>.<field>` as the portable
  baseline, where every `<Concept>` and `<field>` MUST exist in the model. Evaluators
  synthesize the surrounding `SELECT ... FROM ... JOIN ... WHERE ...` query from the
  host model's physical data bindings and relationship definitions. Vendor variants MAY
  be supplied in `nonportable_dialects`, which also leaves room for aggregate rules and
  non-SQL deterministic dialects (such as OPA/Rego or relational rule languages) without
  breaking v0.1 documents.
- **Externally enforced rules (`external_ref`):** When `expression` is omitted (as in
  `WarehouseStockReserved`), the constraint records a named domain rule enforced
  externally by a backing service or gateway. Providing `external_ref` identifies the
  authoritative external rule (and optionally its configured `version`) without
  duplicating its logic in Ossie. `external_ref` MUST have a non-empty `uri` when
  present. Declaring `external_ref` provides catalog visibility only. It does NOT prove
  runtime enforcement, and recording the *evaluated* revision at execution time belongs
  to the optional Audit/Evidence profile (§8).

---

## 5. Governance Profile (`hooks` and `on_error`) (Layer 3, Optional)

A **Governance Profile** (`<model>.governance.<name>.yaml`) attaches policy enforcement
expectations to logical actions using the same `actions:` overlay shape (matched by
`name`), without modifying Layer 1 action contracts or Layer 2 binding profiles.
Model-only consumers (catalogs, translators) and ungoverned agents MAY ignore Layer 3
completely.

In v0.1, `hooks` supports the `pre` stage (evaluated before execution starts).
Post-execution final-state hooks (`hooks.post`: `rollback`, `halt`, `warn`) are deferred
to an optional post-execution profile (§8).

```yaml
# fulfillment.governance.prod.yaml
name: prod
on_error: fail_closed            # Profile default when a required check errors or times out
actions:
  - name: RerouteShipment
    on_error: fail_closed        # Optional per-action override (fail_closed | escalate | warn)
    hooks:
      pre:
        - { constraint: ShipmentNotDispatched,  on_violation: reject }
        - { constraint: AirFreightOrderMinimum, on_violation: escalate }
```

| Stage | Hook fields | Allowed `on_violation` values | Precedence (strictest wins) |
|---|---|---|---|
| `hooks.pre` | `constraint` (**required**), `on_violation` (**required**) | `reject` (prevent execution)<br>`escalate` (hold call for human approval)<br>`warn` (proceed and record violation) | `reject` > `escalate` > `warn` |

### `on_error` (Unverified Policy Check Outcome)

`on_error` declares the intended outcome when evaluating an expression-backed `reject`
or `escalate` pre-hook fails due to a runtime error, timeout, missing state, or
unsupported evaluator:

- **Allowed values:** `fail_closed` (block or hold using the hook's configured failure
  outcome; **default** when omitted), `escalate` (hold for human review), or `warn`
  (record evaluation failure and proceed; intended only for non-production or shadow
  environments).
- **Precedence:** Per-action `on_error` overrides profile-level `on_error`, which
  defaults to `fail_closed`.

**Model-level rules:**

- Every `constraint` MUST resolve to a declared `Constraint` in `constraints` (§4), and
  duplicate `constraint` references within `hooks.pre` MUST be rejected.
- `on_violation` MUST be one of `reject`, `escalate`, or `warn` (or `null` exclusively in
  a governance overlay profile to remove an inherited hook; §1.2).
- `on_error`, when present, MUST be one of `fail_closed`, `escalate`, or `warn`.
- Attaching a `Constraint` that omits `expression` (§4) records an externally enforced
  check for visibility rather than a predicate evaluated by the Ossie runtime.
- All hook checks apply to the effective `Action` after profile resolution.

**Usage:**

- **Policy reuse with per-action routing:** Multiple actions can attach the same
  `Constraint` with different `on_violation` outcomes (for example, `SelfServiceRefund`
  sets `on_violation: reject` on `RefundUnderLimit`, while `AgentAssistedRefund` sets
  `on_violation: escalate`).
- **Environment and shadow-mode overrides:** A `dev` governance profile can patch
  `{ constraint: AirFreightOrderMinimum, on_violation: warn }` to run automated tests
  without human approval queues while leaving `ShipmentNotDispatched` (`reject`) intact
  and without touching Layer 2 bindings.
- **Pre-execution evaluation with projected parameters:** Before calling
  `RerouteShipment(shipment_id='SHP-42', tier='AIR')`, a conforming runtime evaluates
  `AirFreightOrderMinimum` (`NOT (Shipment.carrier_tier = 'AIR' AND Shipment.order_value < 500)`)
  by substituting the projected input `tier` for `Shipment.carrier_tier` and reading
  `Shipment.order_value` for `'SHP-42'`.

---

## 6. Conformance: Model vs. Optional Runtime Profile

To avoid blocking v0.1 adoption on a reference runtime or conformance test harness,
Apache Ossie defines two distinct conformance levels.

### 6.1 Model Conformance (v0.1 Normative Baseline)

All Ossie Action validators, translators, catalogs, and authoring tools MUST conform to
**Model Conformance**, which consists exclusively of the static definition-level checks
in [Appendix A](#appendix-a-definition-level-checks-model-conformance). Model
Conformance verifies schema validity, concept, field, and constraint resolution,
layering override boundaries, and statically available type compatibility without
executing any action.

### 6.2 Runtime Conformance (Optional Profile for Executing Platforms)

Platforms that execute Ossie Actions and claim **Runtime Conformance** for Governance
Profiles (§5) MUST satisfy the following runtime behaviors:

- **Deterministic pre-hook evaluation:** Evaluate all expression-backed `hooks.pre`
  constraints deterministically before invoking `executor`, applying strictest-wins
  precedence (`reject` > `escalate` > `warn`). Never use `ai_context` prose as an
  enforcement gate.
- **Fail-closed default (`on_error`):** If evaluating an expression-backed `reject` or
  `escalate` hook errors, times out, cannot read required state, or is unsupported by
  the runtime, enforce the effective `on_error` policy (defaulting to `fail_closed`:
  block or hold rather than proceeding silently).
- **Runtime type safety:** Reject any incompatible or lossy parameter type mismatch
  against the target callable before invoking `executor` (§3).
- **SQL transaction and parameterization safety:** Bind `@<param>` placeholders as
  prepared parameters (never string interpolation), and execute direct DML statements
  (`INSERT`, `UPDATE`, `DELETE`, `MERGE`) atomically in a single transaction (`CALL`
  defers transaction boundaries to the stored procedure).
- **No unsafe automatic retries:** Do not automatically retry an action after a timeout
  or lost response absent explicit idempotency guarantees (§3).

---

## 7. End-to-End Example (Three Layers)

### Layer 1: Logical Model (`fulfillment.yaml`)

The model's `datasets` and `relationships` (declaring `Shipment` and `Warehouse`) are
omitted for brevity.

```yaml
constraints:
  - name: ShipmentNotDispatched
    concepts: [Shipment]
    description: Shipment status is PENDING or BACKORDERED.
    expression:
      sql: "Shipment.status IN ('PENDING', 'BACKORDERED')"
  - name: AirFreightOrderMinimum
    concepts: [Shipment]
    description: Air-tier shipments require an order value of at least $500.
    expression:
      sql: "NOT (Shipment.carrier_tier = 'AIR' AND Shipment.order_value < 500)"
  - name: WarehouseStockReserved
    concepts: [Warehouse, Shipment]
    description: Target warehouse holds reservable stock for the shipment.
    external_ref:
      uri: "urn:acme:policy:inventory:warehouse-stock-reserved"
      version: "2.1"

actions:
  - name: RerouteShipment
    description: Reassign a delayed shipment to an alternate warehouse.
    parameters:
      - name: shipment_id
        field: Shipment.shipment_id
        description: Delayed shipment to reroute.
      - name: target_warehouse_id
        field: Warehouse.warehouse_id
        description: Alternate fulfillment warehouse.
      - name: tier
        field: Shipment.carrier_tier
        default: "GROUND"
        description: "Carrier tier for the rerouted leg: GROUND or AIR."
      - name: reason
        datatype: String
        description: Operational reason for the reroute.
    affects:
      - concept: Shipment
        operation: modify
        fields: [warehouse_id, carrier_tier, status]
    reversibility:
      kind: compensating
      compensating_action: RestoreOriginalWarehouse
      window: "PT2H"
    ai_context:
      instructions: Confirm the target warehouse is active before calling.

  - name: RestoreOriginalWarehouse
    description: Revert a pending rerouted shipment back to its original warehouse.
    parameters:
      - field: Shipment.shipment_id
    affects:
      - concept: Shipment
        operation: modify
        fields: [warehouse_id, status]
```

### Layer 2: Binding Profiles (`fulfillment.profile.prod.yaml` and `fulfillment.profile.ops_db.yaml`)

```yaml
# fulfillment.profile.prod.yaml — MCP service binding
name: prod
actions:
  - name: RerouteShipment
    executor:
      mcp:
        server: "https://logistics.example.com/mcp"
        tool: reroute_shipment
        parameter_map: { target_warehouse_id: warehouse_id }
  - name: RestoreOriginalWarehouse
    executor:
      mcp:
        server: "https://logistics.example.com/mcp"
        tool: restore_original_warehouse
```

```yaml
# fulfillment.profile.ops_db.yaml — alternate binding against a relational store
# (dataset and relationship bindings for the same database sit beside `actions` here)
name: ops_db
actions:
  - name: RerouteShipment
    executor:
      sql:
        dialect: POSTGRES
        statements:
          - >-
            UPDATE shipments
            SET warehouse_id = @target_warehouse_id,
                carrier_tier = @tier,
                status = 'REROUTED'
            WHERE shipment_id = @shipment_id
```

### Layer 3: Optional Governance Profiles (`fulfillment.governance.prod.yaml` and `fulfillment.governance.dev.yaml`)

```yaml
# fulfillment.governance.prod.yaml
name: prod
on_error: fail_closed
actions:
  - name: RerouteShipment
    hooks:
      pre:
        - { constraint: ShipmentNotDispatched,  on_violation: reject }
        - { constraint: AirFreightOrderMinimum, on_violation: escalate }
        - { constraint: WarehouseStockReserved, on_violation: reject } # Externally enforced
  - name: RestoreOriginalWarehouse
    hooks:
      pre:
        - { constraint: ShipmentNotDispatched, on_violation: reject }
```

```yaml
# fulfillment.governance.dev.yaml — relaxes the approval gate for automated testing
name: dev
actions:
  - name: RerouteShipment
    hooks:
      pre:
        - { constraint: AirFreightOrderMinimum, on_violation: warn }
```

---

## 8. Optional Profiles and Post-v0.1 Roadmap

The following capabilities from the working group's requirements list are intentionally
scoped out of v0.1 to keep the initial baseline small, portable, and statically
verifiable. Each has a clean extension point in the three-layer model:

| Target | Requirement(s) | Planned layer / profile | Summary |
|---|---|---|---|
| **P1 (fast follow)** | **R3.3** | Layer 2 / Mapping | Identifier lookup between the model and the target API, and unique target-record resolution (holding calls on 0 or >1 matches). |
| **P1 (fast follow)** | **R3.4** | Layer 2 (Binding) | Declarative idempotency keys, TTLs, conflict rules, and outcome-lookup endpoints for safe retries after timeouts. |
| **P1 (fast follow)** | **R4.1** | Layer 1 | Caller context for business authorization rules. (Declarative binding security metadata is in v0.1, §3.) |
| **P1 (fast follow)** | **R6.1** | Layer 3 (Governance) | Staged autonomy (`execution_mode`: `recommend_only` / `require_approval` / `auto`) and `approvers` roles. |
| **P1 (fast follow)** | **R6.4** | Layer 3 / Runtime profile | Unified check evaluation result schema for shadow and warning hooks and standalone checks, so warning-only runs are never confused with enforcement failures. |
| **P1 / P2 (optional profile)** | **R2.7** (and platform capabilities in **R2.4**) | Layer 3 / Runtime profile | Post-execution final-state checks (`hooks.post`: `rollback` / `halt` / `warn`), rollback consistency validation, transactional preview semantics, and platform enforcement and preview capability declarations. (A `Constraint` defines a general domain invariant; a `post` hook specifies when a runtime verifies it for an action and what recovery action to take.) |
| **P1 / P2 (optional profile)** | **R6.2, R6.3** | Layer 3 / Runtime profile | Independent human approvers (separation of duties), request-bound approvals with expiry, and post-approval pre-hook re-evaluation. |
| **P1 / P2 (optional profile)** | **R7.1, R7.2** | Runtime evidence profile | Optional call-record schema linking writes to protected read-evidence references, approvals, checks, outcomes, and active or evaluated definition revisions. |
| **P2 (future)** | **R2.6, R5.2** | Optional profiles / Layer 1 | Delayed post-write verification (expected evidence, deadline, `pending`/`passed`/`failed`/`inconclusive`), residual undo effects and recovery SLAs, bulk or list-valued parameters (§2.1), and explicit compensation parameter and output mapping (§2.3). |

---

## Appendix A: Definition-Level Checks (Model Conformance)

The checks below can be performed on an action model from the definitions alone, without
executing anything. Each check restates a requirement from §§1–5; this appendix adds no
new requirements. A definition that fails any of these checks is invalid at the **Model
Conformance** level (§6.1). Runtime behaviors (§6.2) are part of the optional **Runtime
Conformance** profile and are excluded here.

Checks marked *(draft)* are proposed wording for fields added late in the discussion and
are still under review.

### A. Layering and Profiles (§1.2, §5)

- **A1.** Every action `name` in a binding or governance profile resolves to a declared
  `Action` in the logical model; sibling profile names MUST NOT be `default`
  (case-insensitive).
- **A2.** A binding profile MUST NOT modify Layer 1 fields (`parameters`, `affects`,
  `reversibility`, `preconditions`, `ai_context`), `constraints` definitions, or Layer 3
  `hooks`/`on_error`; it may only set or override physical bindings (`executor` on
  actions).
- **A3.** A governance profile MUST NOT modify Layer 1 fields, `constraints` definitions,
  or Layer 2 `executor`; it may only set, patch, or clear `on_error` and `hooks`.
- **A4.** `on_violation: null` MUST NOT appear on an inline base `Action`; it is only
  valid in a governance overlay profile, where it removes a single inherited hook.

### B. Action Object (§2)

- **B1.** An action's `name` matches `^[A-Za-z][A-Za-z0-9_]*$` and is unique in the
  model.
- **B2** *(draft)*. Every name listed in `preconditions` resolves to a declared
  `Constraint` in the model. The list is declarative only; resolving it does not
  evaluate the constraint.

### C. Parameters (§2.1)

- **C1.** In a projected parameter, `concept` resolves to a dataset or relationship
  declared in the model, and `field` resolves to a field declared on that concept.
- **C2.** A concept named in `datatype` is rejected; the concept's identifier field must
  be projected instead.
- **C3.** `datatype` is not restated on a projected parameter (it is inherited from the
  referenced field).
- **C4.** Multiple parameters on the same action that share a projected `Concept.field`
  or a declared `datatype` each provide a distinct `description`.
- **C5.** `required: true` is not set alongside `default`.

### D. Affects (§2.2)

- **D1.** Each `concept` in `affects` resolves to a dataset or relationship declared in
  the model.
- **D2.** `fields`, when present, resolve to fields declared on that concept.
- **D3.** When `operation: delete`, `fields` is omitted.
- **D4.** Duplicate `(concept, operation)` entries in `affects` are rejected.

### E. Reversibility (§2.3)

- **E1.** `kind` is `compensating` or `irreversible`.
- **E2.** When `kind: compensating`, `compensating_action` is present and resolves to a
  declared `Action` in the model.
- **E3.** When `kind: irreversible`, `compensating_action` is not set.
- **E4.** `window`, when present, is a valid ISO-8601 duration.

### F. Governance Hooks (§5)

- **F1.** Every `constraint` referenced by a hook resolves to a declared `Constraint` in
  the model.
- **F2.** Duplicate `constraint` references within `hooks.pre` are rejected.
- **F3.** `on_violation` is one of `reject`, `escalate`, or `warn` (after profile
  resolution), and `on_error`, when present, is one of `fail_closed`, `escalate`, or
  `warn`.
- **F4.** Hook checks (F1–F3) apply to the effective `Action` after profile resolution.

### G. Execution Bindings (§3)

- **G1.** A non-null `executor` specifies at most one standard protocol target (`mcp`,
  `http`, `grpc`, or `sql`); if none of the four is specified, it specifies at least one
  vendor-namespaced callable target in `nonportable_extensions`.
- **G2.** Required coordinates are non-empty: `server` and `tool` (`mcp`); `endpoint` and
  `method` (`http`); `service` and `method` (`grpc`); at least one non-blank statement
  (`sql`).
- **G3.** In `parameter_map`, every key resolves to a declared parameter on the enclosing
  `Action`, every value is non-empty, and the resulting wire parameter names across
  mapped and unmapped parameters are unique.
- **G4.** An incompatible or lossy type mismatch between an `Action` parameter's resolved
  `datatype` and the target callable's schema fails validation when the target schema
  metadata is statically available.
- **G5.** Each `sql` statement is a single `INSERT`, `UPDATE`, `DELETE`, `MERGE`, or
  `CALL` statement without embedded `;` separators, and every `@<param>` placeholder
  resolves to a declared parameter on the enclosing `Action`.
- **G6.** An `executor` does not store credentials or secrets.
- **G7.** In a multi-profile model, a `sql` executor appears in a binding profile rather
  than inline in `<model>.yaml`.
- **G8** *(draft)*. An executor's `security` block contains no credentials or secret
  values, and the fields it declares are valid: `scopes` is a list of strings and
  `principal_mode`, when present, is `service`, `on_behalf_of_user`, or `agent_identity`.

### H. Constraints (§4)

- **H1.** A constraint's `name` is unique within the model, and `description` is present.
- **H2.** Every concept in `concepts`, when present, resolves to a dataset or
  relationship declared in the model.
- **H3.** In a constraint `expression`, every `<Concept>` and `<field>` referenced exists
  in the model.
- **H4.** `external_ref`, when present, contains a non-empty `uri`.

---

## Appendix B: Example Fixture (RecordEmployeeExit)

Contributed by Ryuto. A worked example of the Appendix A checks: one positive fixture
that passes every applicable check, negative fixtures that each break exactly one check,
and variants that exercise G4 and C4.

**Host-model assumption:** the host model declares `Employee` (fields `employee_id`,
`status`) and `ExitEvent`. Checks that resolve against the host model (C1, D1, D2, H2,
H3) are evaluated under that assumption.

**Projected parameter names:** per §2.1, an omitted `name` on a projected parameter
defaults to the referenced field name, so `field: Employee.employee_id` yields the
parameter name `employee_id`; the `parameter_map` keys in the binding profiles refer to
that name.

### B.1 Positive Fixture (expected: passes every applicable check)

#### `people.yaml` (Layer 1)

```yaml
constraints:
  - name: EmployeeIsActive
    concepts: [Employee]
    description: Only active employees can be exited.
    expression:
      sql: "Employee.status = 'ACTIVE'"

actions:
  - name: RecordEmployeeExit
    description: Record that an employee has left the company.
    parameters:
      - field: Employee.employee_id
        description: Employee who is leaving.
      - name: exit_date
        datatype: Date
        description: Last day of employment.
      - name: regrettable
        datatype: Boolean
        description: Whether this is regrettable attrition.
    affects:
      - concept: Employee
        operation: modify
        fields: [status]
      - concept: ExitEvent
        operation: create
    reversibility:
      kind: compensating
      compensating_action: ReinstateEmployee

  - name: ReinstateEmployee
    description: Reverse a recorded exit.
    parameters:
      - field: Employee.employee_id
    affects:
      - concept: Employee
        operation: modify
        fields: [status]
      - concept: ExitEvent
        operation: delete
```

#### `people.profile.hr_db.yaml` (Layer 2, stored procedures)

```yaml
name: hr_db
actions:
  - name: RecordEmployeeExit
    executor:
      sql:
        dialect: POSTGRES
        statements:
          - "CALL people.record_employee_exit(@employee_id, @exit_date, @regrettable)"
  - name: ReinstateEmployee
    executor:
      sql:
        dialect: POSTGRES
        statements:
          - "CALL people.reinstate_employee(@employee_id)"
```

#### `people.profile.hr_saas.yaml` (Layer 2, MCP tools with different argument names)

```yaml
name: hr_saas
actions:
  - name: RecordEmployeeExit
    executor:
      mcp:
        server: "https://hr.example.com/mcp"
        tool: terminate_employee
        parameter_map: { employee_id: id, exit_date: effective_date }
  - name: ReinstateEmployee
    executor:
      mcp:
        server: "https://hr.example.com/mcp"
        tool: rehire_employee
        parameter_map: { employee_id: id }
```

#### `people.governance.prod.yaml` (Layer 3, optional)

```yaml
name: prod
on_error: fail_closed
actions:
  - name: RecordEmployeeExit
    hooks:
      pre:
        - { constraint: EmployeeIsActive, on_violation: reject }
```

#### Expected results, check by check

| Check | Result | Note |
|---|---|---|
| A1 | Pass | Every action name in the profiles (`RecordEmployeeExit`, `ReinstateEmployee`) resolves to a declared Action in `people.yaml`; no profile is named `default`. |
| A2 | Pass | The binding profiles (`hr_db`, `hr_saas`) only set `executor`; neither modifies Layer 1 fields, constraint definitions, or `hooks`/`on_error`. |
| A3 | Pass | The governance profile (`prod`) only sets `on_error` and `hooks`; it does not modify Layer 1 fields, constraint definitions, or any executor. |
| A4 | Pass | No `on_violation: null` anywhere. |
| B1 | Pass | `RecordEmployeeExit` and `ReinstateEmployee` match the name pattern and are unique. |
| B2 | n/a | No `preconditions` present. |
| C1 | Pass* | `Employee.employee_id` resolves under the host-model assumption. |
| C2 | Pass | `exit_date` (`Date`) and `regrettable` (`Boolean`) name datatypes, not concepts. |
| C3 | Pass | The projected parameter does not restate `datatype`. |
| C4 | Pass | No two parameters share a field or datatype, so C4 passes trivially; see B.3 for a variant that exercises it. |
| C5 | Pass | Neither `required` nor `default` appears in the fixture. |
| D1 | Pass* | `Employee` and `ExitEvent` are declared under the host-model assumption. |
| D2 | Pass* | `status` is a declared field of `Employee`. |
| D3 | Pass | The `ExitEvent` delete entry omits `fields`. |
| D4 | Pass | No duplicate `(concept, operation)` pairs. |
| E1 | Pass | `kind: compensating`. |
| E2 | Pass | `compensating_action: ReinstateEmployee` is present and resolves to a declared Action. |
| E3 | n/a | The action is not `irreversible`. |
| E4 | n/a | No `window` present. |
| F1 | Pass | The pre-hook references `EmployeeIsActive`, which is declared. |
| F2 | Pass | One constraint reference in `hooks.pre`. |
| F3 | Pass | `reject` is an allowed `on_violation`, and `on_error: fail_closed` is an allowed value. |
| F4 | Pass | F1–F3 are evaluated on the effective Action after the governance profile is applied. |
| G1 | Pass | Each executor names exactly one standard protocol target (`sql` or `mcp`). |
| G2 | Pass | The `sql` executors have one non-blank statement each; the `mcp` executors have `server` and `tool`. |
| G3 | Pass | The `parameter_map` keys (`employee_id`, `exit_date`) are declared parameters of `RecordEmployeeExit`; values are non-empty; the resulting wire names (`id`, `effective_date`, plus unmapped `regrettable`) are unique. Same for `ReinstateEmployee` (`employee_id` → `id`). |
| G4 | Not exercised | The fixture includes no target-callable schema metadata. See B.3. |
| G5 | Pass | Each `sql` statement is a single `CALL` with no embedded `;`, and every placeholder (`@employee_id`, `@exit_date`, `@regrettable`) resolves to a declared parameter. |
| G6 | Pass | No credentials or secrets; the MCP server value is a plain URL. |
| G7 | Pass | The model has multiple profiles, and the `sql` executors appear in the `hr_db` binding profile, not inline in `people.yaml`. |
| G8 | n/a | No `security` block present. |
| H1 | Pass | `EmployeeIsActive` is unique in the model and has a `description`. |
| H2 | Pass* | `concepts: [Employee]` resolves under the host-model assumption. |
| H3 | Pass* | The expression references `Employee.status`, which exists under the host-model assumption. |
| H4 | n/a | No `external_ref` present. |

\* Evaluated under the host-model assumption above.

### B.2 Negative Fixtures (each a one-line break of B.1; expected: fails the named check)

| # | Break | Expected failing check | Note |
|---|---|---|---|
| N1 | In `hr_saas`, `parameter_map` key `emp_id` instead of `employee_id` | G3 | Every `parameter_map` key must resolve to a declared parameter on the enclosing Action. |
| N2 | `compensating_action` points at `ReinstateEmployees` (not declared), while `ReinstateEmployee` stays declared | E2 | With `kind: compensating`, `compensating_action` must resolve to a declared Action. Keeping `ReinstateEmployee` declared means the binding profiles still resolve, so only E2 fails. |
| N3 | The `hr_db` profile also redefines `parameters` on `RecordEmployeeExit` | A2 | A binding profile must not modify Layer 1 fields (`parameters`, `affects`, `reversibility`, `preconditions`, `ai_context`). |
| N4 | The `hr_db` `CALL` statement uses `@employee` instead of `@employee_id` | G5 | `@employee` is not a declared parameter of `RecordEmployeeExit`. |
| N5 | The governance hook points at `EmployeeActive`, which is not declared | F1 | Every `constraint` referenced by a hook must resolve to a declared Constraint. |

Each negative fixture is otherwise identical to B.1, so a validator that fails it for a
different check than the named one has found something worth reporting.

### B.3 G4 Variants and C4 Extra

#### G4 fail: stored-procedure type mismatch

Target schema, statically available from the Postgres catalog:

```text
people.record_employee_exit(p_employee_id INTEGER, p_exit_date INTEGER, p_regrettable BOOLEAN)
```

Everything else is identical to B.1. The model parameter `exit_date` is declared `Date`,
but the callable's `p_exit_date` is `INTEGER`, an incompatible type mismatch, so this
variant **fails G4** and only G4. The mismatch is placed on `exit_date` (a declared
`Date`) rather than on the projected `employee_id`, so it can be checked without
assumptions about the type of `Employee.employee_id`.

#### G4 pass companion

Same catalog entry, but with `p_exit_date DATE`:

```text
people.record_employee_exit(p_employee_id INTEGER, p_exit_date DATE, p_regrettable BOOLEAN)
```

This variant **passes G4**: every Action parameter's resolved datatype matches the
callable's argument type.

#### C4 extra: two `Date` parameters sharing a description

Add one parameter to `RecordEmployeeExit` in B.1, otherwise identical:

```yaml
      - name: notice_date
        datatype: Date
        description: Last day of employment.
```

`exit_date` carries the same description and the same declared datatype (`Date`), so
this variant **fails C4** and only C4. (`notice_date` is passed by neither executor; no
check requires every executor to consume every parameter.) With a distinct description
(for example "Date the exit was notified.") the same variant **passes C4**.
