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

This document specifies two document types in Apache Ossie:

- An **actions document** (`<name>.actions.yaml`) describes write operations and the
  business rules they expect to hold. It references exactly one host: a semantic model
  or an ontology.
- A **binding profile** (`<name>.binding.<profile>.yaml`) attaches the actions of one
  actions document to callable targets on a platform.

Conformance keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) follow
[RFC 2119](https://www.rfc-editor.org/rfc/rfc2119).

Ossie describes an operation. It does not execute, authorize, or orchestrate it. Every
rule in this document can be checked statically, from the documents alone
([Appendix A](#appendix-a-definition-level-checks)).

## Table of Contents

1. [Documents and Hosts](#1-documents-and-hosts)
2. [Action Object](#2-action-object)
3. [Constraint Object](#3-constraint-object)
4. [Binding Profiles and Targets](#4-binding-profiles-and-targets)
5. [Conformance](#5-conformance)
6. [End-to-End Example](#6-end-to-end-example)
7. [Governance and Roadmap](#7-governance-and-roadmap)
8. [Open Questions](#8-open-questions)
9. [Appendix A: Definition-Level Checks](#appendix-a-definition-level-checks)
10. [Appendix B: Example Fixture](#appendix-b-example-fixture-recordemployeeexit)

---

## 1. Documents and Hosts

### 1.1 Actions Document

An actions document is its own file. It references the document whose names it uses,
the same way a [mapping document](../ontology/ontology.md#mapping-documents) references
an ontology and a semantic model.

| Field | Type | Required | Description |
|---|---|---|---|
| `version` | string | Yes | Ossie specification version |
| `name` | string | Yes | Unique name of this actions document; must be non-empty |
| `description` | string | No | Human-readable description |
| `semantic_model_ref` | object | One of | Reference to the semantic model that hosts these actions |
| `ontology_ref` | object | One of | Reference to the ontology that hosts these actions |
| `constraints` | `Constraint[]` | No | Named business rules that actions list as preconditions (§3) |
| `actions` | `Action[]` | Yes | Write operations (§2) |
| `nonportable_extensions` | array | No | Vendor-specific attributes. See [Non-portable Extensions](spec.md#non-portable-extensions) |

`semantic_model_ref` and `ontology_ref` have the `DocumentReference` shape used by mapping
documents: a `name` equal to the referenced document's own `name`, and an optional `iri`
saying where to resolve it from.

An actions document MUST declare exactly one of `semantic_model_ref` and `ontology_ref`.
Declaring both, or neither, is invalid. The referenced document is the **host**: every
dataset, field, concept, and relationship that an action or constraint names MUST
resolve in the host.

```yaml
# people_hr.actions.yaml, hosted on a semantic model
version: "0.3.0.dev0"
name: people_hr_actions
semantic_model_ref:
  name: people_hr
  iri: ./people_hr.semantic_model.yaml
constraints: [ ... ]
actions: [ ... ]
```

```yaml
# people.actions.yaml, hosted on an ontology
version: "0.3.0.dev0"
name: people_actions
ontology_ref:
  name: people
  iri: ./people.ontology.yaml
constraints: [ ... ]
actions: [ ... ]
```

### 1.2 References Follow the Host

The keys an action uses depend on its host:

| | Semantic model host | Ontology host |
|---|---|---|
| What an action changes | `dataset`, with optional `fields` | `concept`, with optional `relationships` |
| Parameter types | `field: <Dataset>.<field>` or `datatype` | `concept` (an entity type or a value type) |
| Constraint expressions | Core [Expression Object](spec.md#expression-object) (`sql`) | Expression string, as in `requires` and `derived_by` |

A document MUST NOT mix the two sets of keys. An action hosted on an ontology that says
`concept: Employee` means the ontology concept `Employee`; an action hosted on a semantic
model names the dataset `EMPLOYEE` instead.

### 1.3 Choosing a Host

The host is the level at which the action is defined. An operation on a business concept,
written once for every model mapped to an enterprise ontology, belongs on the ontology.
An operation that is naturally expressed against one semantic model belongs on that
model, even when an ontology also exists. The two can sit side by side.

If the same operation is described at both levels, those are two actions, each with its
own bindings. This version does not relate them.

### 1.4 What Does Not Change

- The semantic model document and its schema are unchanged. Actions add no root field
  to a semantic model.
- The ontology document and its schema are unchanged.
- Mapping documents describe how data populates concepts and relationships. They are not
  used to execute actions: a mapping need not be invertible, and the datasets it reads
  need not be writable. How an action runs is stated by its binding (§4), whatever the
  host.

---

## 2. Action Object

An `Action` describes the platform-independent contract of one write operation.

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `Identifier` | **Yes** | Unique within the actions document (`^[A-Za-z][A-Za-z0-9_]*$`) |
| `description` | string | Recommended | Human-readable summary of business intent |
| `parameters` | `ActionParameter[]` | No | Typed scalar inputs (§2.1) |
| `affects` | `Affected[]` | Recommended | What the action creates, modifies, or deletes (§2.2) |
| `reversibility` | `Reversibility` | No | Whether and how completed changes can be undone (§2.3) |
| `preconditions` | `Identifier[]` | No | Names of constraints (§3) the action expects to hold before it runs (§2.4) |
| `ai_context` | string/object | No | Non-normative planning guidance (§2.5) |
| `nonportable_extensions` | array | No | Vendor-specific metadata preserved verbatim |

An action carries no target. Targets live in binding profiles (§4).

### 2.1 Parameters (`parameters`)

Each parameter carries one scalar value. List-valued parameters for bulk operations are
reserved for a later version.

**Semantic model host.** A parameter either projects a dataset field, inheriting its
type, or declares a `datatype`:

```yaml
parameters:
  - name: employee_id
    field: EMPLOYEE.EMPLOYEE_ID   # Projected; also written as dataset: EMPLOYEE, field: EMPLOYEE_ID
    description: Employee who is leaving.
  - name: exit_date
    datatype: Date                # Ossie data type (see spec.md, Data types)
  - name: reason
    datatype: String
    required: false
```

- `field` MUST resolve to a field declared on a dataset of the host. A projected
  parameter inherits `datatype` from the field and MUST NOT restate it. `description`,
  `label`, and `ai_context` on the parameter override the inherited values.
- An omitted `name` defaults to the projected field's name.
- A dataset name MUST NOT appear in `datatype`. Project its key field instead; a
  composite key uses one projected parameter per key field.

**Ontology host.** A parameter names a `concept`, which is either a value type (passed
as a value) or an entity type (passed by its identifier):

```yaml
parameters:
  - name: employee
    concept: Employee             # Entity type, passed by its identifier (Employee.nr)
    description: Employee who is leaving.
  - name: exit_date
    concept: Date                 # Built-in value type
  - name: regrettable
    concept: Boolean
    required: false
```

- `concept` MUST resolve to a concept declared in the host ontology or to a built-in
  concept.
- An entity-type parameter passes the value of the concept's identifying relationship.
  In this version, its concept MUST declare `identify_by` with exactly one relationship,
  and the concept that plays that relationship's second role MUST be a value type.
- An omitted `name` defaults to the concept's name.

**Both hosts:**

- A parameter with neither `default` nor `required: false` is required. Setting
  `required: true` alongside `default` MUST be rejected.
- Parameters on the same action that share a type (the same projected field, `datatype`,
  or `concept`) MUST each provide a distinct `description`.
- Parameter names MUST be unique within an action.

### 2.2 What an Action Changes (`affects`)

`affects` lists what an action creates, modifies, or deletes:

```yaml
# Semantic model host
affects:
  - dataset: EMPLOYEE
    operation: modify            # create | modify | delete
    fields: [STATUS]             # Optional: narrows which fields are written
  - dataset: EMPLOYEE_EXIT
    operation: create
```

```yaml
# Ontology host
affects:
  - concept: Employee
    operation: modify
    relationships: [status]      # Optional: names of relationships declared under the concept
  - concept: ExitEvent
    operation: create
  - ExitEvent                    # Shorthand for { concept: ExitEvent }, operation unspecified
```

- `dataset` MUST resolve to a dataset of the host semantic model, and `fields` to fields
  declared on it. `concept` MUST resolve to a concept of the host ontology, and
  `relationships` to relationships declared under it.
- `operation: delete` removes whole instances, so `fields` and `relationships` MUST be
  omitted with it. Clearing a value on an existing instance is `operation: modify`.
- `operation` is optional. When it is omitted (including the bare-name shorthand), the
  action writes the dataset or concept without saying how, and consumers MUST treat it
  as possibly creating, modifying, or deleting instances.
- Duplicate entries for the same dataset or concept and `operation` MUST be rejected.

Query engines can intersect `affects` with metric dependencies to invalidate cached
results, and gateways can restrict actions by what they change, for example by blocking
`operation: delete`.

### 2.3 Reversibility (`reversibility`)

```yaml
reversibility:
  kind: compensating
  compensating_action: ReinstateEmployee
  window: "P30D"                 # Optional ISO-8601 duration during which undo is valid
```

- `kind` MUST be `compensating` or `irreversible`.
- With `kind: compensating`, `compensating_action` is REQUIRED and MUST name an action in
  the same actions document. `window`, when present, MUST be an ISO-8601 duration.
- With `kind: irreversible`, `compensating_action` MUST NOT be set.
- In this version, the compensating action's inputs correspond to the forward action's
  parameters by name. Explicit parameter and output mapping is deferred (§7).

Orchestrators can undo completed steps by calling `compensating_action` within `window`,
and planners can run `irreversible` steps last or ask for confirmation first.

### 2.4 Preconditions (`preconditions`)

`preconditions` lists, by name, the constraints (§3) an action expects to hold before it
runs. Every name MUST resolve to a constraint in the same actions document. Listing a
constraint is declarative: it does not evaluate or enforce it. Whether and how a runtime
checks preconditions belongs to the governance profile (§7).

### 2.5 Planning Guidance (`ai_context`)

`ai_context` gives natural-language hints (`instructions`, `synonyms`, `examples`) that
help agents find and plan action calls, with the same structure as
[AI Context](spec.md#ai-context-structure) in the core specification. It is never an
enforcement gate: platforms MUST NOT use `ai_context` in place of constraints.

---

## 3. Constraint Object

`constraints` are named, deterministic business rules. Several actions can list the same
constraint, and a later governance profile can attach checks to them by name (§7). Names
matter because the ontology's own `requires` entries are unnamed.

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `Identifier` | **Yes** | Unique within the actions document |
| `description` | string | **Yes** | Human-readable explanation of the rule |
| `datasets` / `concepts` | `Identifier[]` | No | What the rule is about: `datasets` on a semantic model host, `concepts` on an ontology host |
| `expression` | object / string | No | The rule, in the host's expression language (below). Omitted for externally enforced rules |
| `external_ref` | `ExternalRuleRef` | No | Reference (`uri`, or `{ uri, version }`) to an externally maintained rule |
| `ai_context` | string/object | No | Non-normative context |
| `nonportable_extensions` | array | No | Vendor-specific metadata preserved verbatim |

```yaml
# Semantic model host: core Expression Object
constraints:
  - name: EmployeeIsActive
    datasets: [EMPLOYEE]
    description: Only active employees can be exited.
    expression:
      sql: "EMPLOYEE.STATUS = 'ACTIVE'"
```

```yaml
# Ontology host: expression string, as in requires
constraints:
  - name: EmployeeIsActive
    concepts: [Employee]
    description: Only active employees can be exited.
    expression: "Employee.status == 'ACTIVE'"
  - name: ExitApprovedInHrSystem
    concepts: [ExitEvent]
    description: The exit is approved in the HR case system.
    external_ref:
      uri: "urn:acme:policy:hr:exit-approved"
      version: "3"
```

**Rules:**

- On a semantic model host, `expression` is a core
  [Expression Object](spec.md#expression-object): a row-level boolean predicate in the
  portable `sql` form, valid in a SQL `WHERE` or `CHECK` clause, that references
  `<Dataset>.<field>`. Vendor variants MAY be given in `nonportable_dialects`.
- On an ontology host, `expression` is a non-empty string in the expression syntax that
  the ontology specification uses for `requires` and `derived_by`, and it references
  concepts, relationships, and role names of the host.
- Every name an expression references, and every entry in `datasets` or `concepts`,
  MUST resolve in the host.
- A constraint without `expression` records a rule enforced outside Ossie. `external_ref`,
  when present, MUST have a non-empty `uri`. Declaring it gives catalog visibility only;
  it does not show that the rule is enforced.
- Declaring a constraint has no side effect. Consumers opt into evaluating it, for
  example a data quality check or a governance profile.

---

## 4. Binding Profiles and Targets

A binding profile attaches the actions of one actions document to callable targets on a
platform or in an environment. It is its own document, and an actions document can have
several.

| Field | Type | Required | Description |
|---|---|---|---|
| `version` | string | Yes | Ossie specification version |
| `name` | string | Yes | Name of this profile; must be non-empty |
| `description` | string | No | Human-readable description |
| `actions_ref` | object | Yes | `DocumentReference` to the actions document this profile binds |
| `actions` | list | Yes | One entry per bound action: `name` and `target` |

```yaml
# people.binding.hr_saas.yaml
version: "0.3.0.dev0"
name: hr_saas
actions_ref:
  name: people_actions
  iri: ./people.actions.yaml
actions:
  - name: RecordEmployeeExit
    target:
      mcp:
        server: "https://hr.example.com/mcp"
        tool: terminate_employee
        parameter_map: { employee: id, exit_date: effective_date }
```

**Profile rules:**

- Every `name` in `actions` MUST name an action in the referenced actions document, and
  each action appears at most once per profile.
- A profile only sets `target`. It MUST NOT restate or change `parameters`, `affects`,
  `reversibility`, `preconditions`, `ai_context`, or constraints.
- An action that no profile binds is declared but not performable. It is still useful for
  catalogs, lineage, and interchange.
- A profile with `sql` targets uses the physical names of one store, so it is specific to
  that store and environment, like a query-backed dataset in a deployment document.

### 4.1 Targets

A `target` MUST specify at most one standard protocol target: `mcp`, `http`, `grpc`, or
`sql`. If it specifies none of them, it MUST declare at least one vendor-namespaced
callable in `nonportable_extensions`.

```yaml
target:
  mcp:
    server: "https://hr.example.com/mcp"
    tool: terminate_employee
    parameter_map: { employee: id }     # Optional (mcp, http, grpc): parameter -> wire name
```

```yaml
target:
  http:
    endpoint: "https://api.example.com/v1/employees/{employee}:exit"
    method: POST                        # POST | PUT | PATCH | DELETE
```

```yaml
target:
  grpc:
    service: acme.hr.v1.EmployeeService
    method: RecordExit
```

```yaml
target:
  sql:
    dialect: POSTGRES                   # Optional when inferred from the data source
    statements:
      - "CALL people.record_employee_exit(@employee_id, @exit_date, @regrettable)"
```

```yaml
target:
  nonportable_extensions:
    - vendor_name: ACME_SDK
      data:
        runtime: python
        callable: "acme_hr.exits:record_exit"
```

**Target rules:**

- **Required coordinates:** `server` and `tool` (`mcp`), `endpoint` and `method`
  (`http`), `service` and `method` (`grpc`), and at least one non-blank statement (`sql`)
  MUST be non-empty.
- **Parameter mapping:** `mcp`, `http`, and `grpc` targets MAY declare `parameter_map`
  to rename parameters to wire names; unmapped parameters keep their `name`. Every key
  MUST name a parameter of the bound action, every value MUST be non-empty, and the
  resulting wire names MUST be unique.
- **Type compatibility:** a binding renames parameters only. It MUST NOT perform lossy
  coercions or semantic transformations such as unit scaling or enum remapping.
  Lossless wire encodings (ISO-8601 strings for dates, string-encoded decimals,
  URL-encoded path parameters) are allowed. A lossy or incompatible mismatch between a
  parameter's type and the target's declared schema (MCP `inputSchema`, OpenAPI, gRPC
  descriptor, SQL signature) MUST fail validation when that schema is available.
- **`sql` statements:** each entry is a single `INSERT`, `UPDATE`, `DELETE`, `MERGE`, or
  `CALL` statement with no embedded `;` (a trailing `;` is allowed), and every
  `@<param>` placeholder MUST name a parameter of the bound action, so values bind as
  prepared parameters rather than by string interpolation. Direct DML statements are
  meant to run in one transaction; `CALL` leaves transaction boundaries to the procedure.
- **Security metadata:** a target MAY declare a descriptive `security` block with
  `scheme` (for example `oauth2`, `api_key`, `bearer`, `iam`, `basic`, or `none`) and
  `scopes` (`string[]`). It MUST NOT contain credentials or secret values, and it neither
  grants nor checks access. A call resolves under the caller's authorized execution
  identity, which this specification does not model.
- **Retries:** this version defines no idempotency metadata (§7). Without it, callers
  MUST NOT assume an action is safe to retry automatically after a timeout or lost
  response.

---

## 5. Conformance

Validators, translators, catalogs, and authoring tools conform to this specification by
performing the static checks in [Appendix A](#appendix-a-definition-level-checks). They
verify document structure, host resolution, references between actions, constraints and
profiles, and type compatibility where target schemas are available, without executing
anything.

Runtime behavior (evaluating preconditions, fail-closed handling, transactions, retries)
is not part of this version's conformance. It moves to the governance profile (§7).

---

## 6. End-to-End Example

The same `RecordEmployeeExit` operation, written once per host. Both use the
[People example](../examples/people.ontology.yaml), whose ontology and semantic model are
already in `examples/`.

### 6.1 Hosted on the Ontology (`people.actions.yaml`)

```yaml
version: "0.3.0.dev0"
name: people_actions
ontology_ref:
  name: people
  iri: ./people.ontology.yaml

constraints:
  - name: EmployeeIsActive
    concepts: [Employee]
    description: Only active employees can be exited.
    expression: "Employee.status == 'ACTIVE'"

actions:
  - name: RecordEmployeeExit
    description: Record that an employee has left the company.
    parameters:
      - name: employee
        concept: Employee
        description: Employee who is leaving.
      - name: exit_date
        concept: Date
        description: Last day of employment.
      - name: regrettable
        concept: Boolean
        required: false
        description: Whether this is regrettable attrition.
    affects:
      - concept: ExitEvent
        operation: create
      - concept: Employee
        operation: modify
        relationships: [status]
    preconditions: [EmployeeIsActive]
    reversibility:
      kind: compensating
      compensating_action: ReinstateEmployee

  - name: ReinstateEmployee
    description: Reverse a recorded exit.
    parameters:
      - name: employee
        concept: Employee
      - name: exit_date
        concept: Date
        description: Last day of employment in the exit being reversed.
    affects:
      - concept: Employee
        operation: modify
        relationships: [status]
      - concept: ExitEvent
        operation: delete
```

### 6.2 Hosted on the Semantic Model (`people_hr.actions.yaml`)

```yaml
version: "0.3.0.dev0"
name: people_hr_actions
semantic_model_ref:
  name: people_hr
  iri: ./people.semantic_model.yaml

constraints:
  - name: EmployeeIsActive
    datasets: [EMPLOYEE]
    description: Only active employees can be exited.
    expression:
      sql: "EMPLOYEE.STATUS = 'ACTIVE'"

actions:
  - name: RecordEmployeeExit
    description: Record that an employee has left the company.
    parameters:
      - name: employee_id
        field: EMPLOYEE.EMPLOYEE_ID
        description: Employee who is leaving.
      - name: exit_date
        datatype: Date
        description: Last day of employment.
      - name: regrettable
        datatype: Boolean
        required: false
        description: Whether this is regrettable attrition.
    affects:
      - dataset: EMPLOYEE_EXIT
        operation: create
      - dataset: EMPLOYEE
        operation: modify
        fields: [STATUS]
    preconditions: [EmployeeIsActive]
    reversibility:
      kind: compensating
      compensating_action: ReinstateEmployee

  - name: ReinstateEmployee
    description: Reverse a recorded exit.
    parameters:
      - name: employee_id
        field: EMPLOYEE.EMPLOYEE_ID
      - name: exit_date
        datatype: Date
        description: Last day of employment in the exit being reversed.
    affects:
      - dataset: EMPLOYEE
        operation: modify
        fields: [STATUS]
      - dataset: EMPLOYEE_EXIT
        operation: delete
```

### 6.3 Binding Profiles

```yaml
# people.binding.hr_saas.yaml: binds the ontology-hosted actions to an HR SaaS MCP server
version: "0.3.0.dev0"
name: hr_saas
actions_ref:
  name: people_actions
  iri: ./people.actions.yaml
actions:
  - name: RecordEmployeeExit
    target:
      mcp:
        server: "https://hr.example.com/mcp"
        tool: terminate_employee
        parameter_map: { employee: id, exit_date: effective_date }
  - name: ReinstateEmployee
    target:
      mcp:
        server: "https://hr.example.com/mcp"
        tool: rehire_employee
        parameter_map: { employee: id, exit_date: effective_date }
```

```yaml
# people_hr.binding.hr_db_prod.yaml: binds the model-hosted actions to stored procedures
version: "0.3.0.dev0"
name: hr_db_prod
actions_ref:
  name: people_hr_actions
  iri: ./people_hr.actions.yaml
actions:
  - name: RecordEmployeeExit
    target:
      sql:
        dialect: POSTGRES
        statements:
          - "CALL people.record_employee_exit(@employee_id, @exit_date, @regrettable)"
  - name: ReinstateEmployee
    target:
      sql:
        dialect: POSTGRES
        statements:
          - "CALL people.reinstate_employee(@employee_id, @exit_date)"
```

In the MCP profile, `employee` is sent as `id` and carries the employee's `EmployeeNumber`
(the value of `Employee.nr`). Neither profile uses the mapping document.

---

## 7. Governance and Roadmap

### 7.1 Governance Profile (Staged Follow-Up)

Governance is a separate, later profile. It is not out of scope. The working group's
requirements list deterministic constraint checks and fail-closed defaults as P0, and the
governance profile is where they land:

- attaching checks to actions by constraint name, with an outcome per check (`reject`,
  `escalate`, or `warn`), applied strictest first;
- a fail-closed default when a check cannot be evaluated (error, timeout, missing state,
  or an unsupported evaluator);
- per-environment overrides, so a `dev` profile can relax an approval gate without
  touching bindings;
- runtime conformance for platforms that enforce these checks.

Named constraints (§3) and `preconditions` (§2.4) are the attachment points, so the
governance profile can be added without changing actions documents.

### 7.2 Roadmap

| Target | Requirement(s) | Where | Summary |
|---|---|---|---|
| **P0 (staged)** | Governance | Governance profile | Deterministic pre-execution checks and fail-closed defaults (§7.1). |
| **P1** | **R3.3** | Binding | Identifier lookup between the host and the target API, and unique target-record resolution (holding calls on 0 or more than 1 match). |
| **P1** | **R3.4** | Binding | Idempotency keys, TTLs, conflict rules, and outcome lookup for safe retries after timeouts. |
| **P1** | **R4.1** | Action | Caller context for business authorization rules, including who the caller is (user, service, or agent). |
| **P1** | **R6.1** | Governance profile | Staged autonomy (`recommend_only`, `require_approval`, `auto`) and approver roles. |
| **P1** | **R6.4** | Governance profile | One result schema for shadow, warning, and enforcing checks. |
| **P1 / P2** | **R2.7**, **R2.4** | Governance profile | Post-execution checks, rollback consistency, preview semantics, and platform capability declarations. |
| **P1 / P2** | **R6.2**, **R6.3** | Governance profile | Independent approvers, request-bound approvals with expiry, and re-evaluation after approval. |
| **P1 / P2** | **R7.1**, **R7.2** | Evidence profile | Call records linking writes to read evidence, approvals, checks, outcomes, and definition revisions. |
| **P2** | **R2.6**, **R5.2** | Action / profiles | Delayed post-write verification, residual undo effects, list-valued parameters (§2.1), and explicit compensation mapping (§2.3). |

---

## 8. Open Questions

1. **File names and location.** `<name>.actions.yaml` and `<name>.binding.<profile>.yaml`,
   and whether this specification stays in `core-spec/` or moves to its own folder, as
   deployment documents do in #869.
2. **Built-in types on an ontology host.** The core data types include `Time`,
   `DateTimeTz`, and `Opaque`, which are not ontology built-in concepts, so an
   ontology-hosted parameter cannot use them today.
3. **Composite identifiers.** An entity-type parameter needs a single identifying
   relationship in this version (§2.1). `ExitEvent`, identified by `employee` and
   `exit_date`, cannot be a parameter yet.
4. **Action IRIs.** Whether an action gets an optional `iri`, for example to say it is a
   schema.org `CreateAction`, `UpdateAction`, or `DeleteAction`.
5. **Relating the same operation at two levels** (§1.3).
6. **Dry runs.** Whether a target can declare a preview or dry-run mode.
7. **Provenance and authority.** Whether an action can carry an optional `external_ref`
   to an authoritative, versioned contract, with an explicit origin and an optional
   authority identifier, and whether a binding records the contract version it claims to
   implement. Raised by Paul Gale on dev@
   (https://lists.apache.org/thread/87c7wp81k35tmmlzltx6xqghxzqo655o).

---

## Appendix A: Definition-Level Checks

The checks below need only the documents; nothing is executed. Each restates a rule from
§§1–4 and adds no new requirement. A document that fails one is invalid. Letters follow
the previous draft, so Ryuto's fixtures keep their check names. The governance checks
(previously F) move to the governance profile, and G7 (where inline `sql` executors may
appear) no longer applies, since targets only appear in binding profiles.

### A. Documents and Hosts (§1, §4)

- **A1.** An actions document declares exactly one of `semantic_model_ref` and
  `ontology_ref`, and the reference resolves to a document with that `name`.
- **A2.** A binding profile only sets `target`. It does not restate or change
  `parameters`, `affects`, `reversibility`, `preconditions`, `ai_context`, or
  constraints.
- **A3.** Every action `name` in a binding profile names an action in the actions
  document its `actions_ref` resolves to, at most once per profile.
- **A4.** A document uses the keys of its host only (§1.2): no `concept`, `concepts`, or
  `relationships` on a semantic model host, and no `dataset`, `datasets`, `fields`,
  `field`, or `datatype` on an ontology host.

### B. Action Object (§2)

- **B1.** An action's `name` matches `^[A-Za-z][A-Za-z0-9_]*$` and is unique in the
  actions document.
- **B2.** Every name in `preconditions` names a constraint in the same actions document.
- **B3.** An action declares no `target`.

### C. Parameters (§2.1)

- **C1.** On a semantic model host, a projected `field` resolves to a field of a dataset
  in the host. On an ontology host, `concept` resolves to a concept of the host or a
  built-in concept.
- **C2.** On a semantic model host, `datatype` does not name a dataset. On an ontology
  host, an entity-type parameter's concept declares `identify_by` with exactly one
  relationship, whose second role is played by a value type.
- **C3.** A projected parameter does not restate `datatype`.
- **C4.** Parameters on the same action that share a type each provide a distinct
  `description`, and parameter names are unique within the action.
- **C5.** `required: true` is not set alongside `default`.

### D. Affects (§2.2)

- **D1.** Each `dataset` or `concept` in `affects` resolves in the host.
- **D2.** `fields` resolve to fields of that dataset; `relationships` resolve to
  relationships declared under that concept.
- **D3.** With `operation: delete`, `fields` and `relationships` are omitted.
- **D4.** Duplicate entries for the same dataset or concept and `operation` are rejected.

### E. Reversibility (§2.3)

- **E1.** `kind` is `compensating` or `irreversible`.
- **E2.** With `kind: compensating`, `compensating_action` is present and names an action
  in the same actions document.
- **E3.** With `kind: irreversible`, `compensating_action` is not set.
- **E4.** `window`, when present, is a valid ISO-8601 duration.

### G. Targets (§4.1)

- **G1.** A `target` specifies at most one of `mcp`, `http`, `grpc`, and `sql`; if none,
  it declares at least one vendor-namespaced callable in `nonportable_extensions`.
- **G2.** Required coordinates are non-empty: `server` and `tool` (`mcp`); `endpoint` and
  `method` (`http`); `service` and `method` (`grpc`); at least one non-blank statement
  (`sql`).
- **G3.** In `parameter_map`, every key names a parameter of the bound action, every
  value is non-empty, and the resulting wire names are unique.
- **G4.** A lossy or incompatible mismatch between a parameter's type and the target's
  schema fails validation when that schema is available.
- **G5.** Each `sql` statement is a single `INSERT`, `UPDATE`, `DELETE`, `MERGE`, or `CALL`
  with no embedded `;`, and every `@<param>` names a parameter of the bound action.
- **G6.** A target stores no credentials or secrets.
- **G8.** A `security` block contains no credentials or secret values, and `scopes`, when
  present, is a list of strings.

### H. Constraints (§3)

- **H1.** A constraint's `name` is unique in the actions document, and `description` is
  present.
- **H2.** Every entry in `datasets` or `concepts` resolves in the host.
- **H3.** Every name an `expression` references resolves in the host.
- **H4.** `external_ref`, when present, has a non-empty `uri`.
- **H5.** `expression` has the host's form: an Expression Object on a semantic model
  host, a non-empty string on an ontology host.

---

## Appendix B: Example Fixture (RecordEmployeeExit)

Contributed by Ryuto, updated to the actions document. The positive fixture is §6: the
ontology-hosted `people.actions.yaml` with `people.binding.hr_saas.yaml`, and the
model-hosted `people_hr.actions.yaml` with `people_hr.binding.hr_db_prod.yaml`. Both
resolve against the People example in `examples/`.

### B.1 Expected Results

| Check | Ontology host (§6.1) | Semantic model host (§6.2) |
|---|---|---|
| A1 | Pass: only `ontology_ref`, resolving to `people` | Pass: only `semantic_model_ref`, resolving to `people_hr` |
| A2 | Pass: `hr_saas` only sets `target` | Pass: `hr_db_prod` only sets `target` |
| A3 | Pass: both bound names are declared, once each | Pass |
| A4 | Pass: only ontology keys | Pass: only semantic model keys |
| B1, B2, B3 | Pass: unique names; `EmployeeIsActive` is declared; no `target` in the document | Pass |
| C1 | Pass: `Employee`, plus built-ins `Date` and `Boolean` | Pass: `EMPLOYEE.EMPLOYEE_ID` exists |
| C2 | Pass: `Employee` is identified by `nr` alone, played by the value type `EmployeeNumber` | Pass: `Date` and `Boolean` are data types |
| C3 | n/a | Pass: `employee_id` does not restate `datatype` |
| C4, C5 | Pass: no shared types; no `required: true` with `default` | Pass |
| D1, D2 | Pass: `ExitEvent`, `Employee`, and `Employee.status` exist | Pass: `EMPLOYEE_EXIT`, `EMPLOYEE`, and `EMPLOYEE.STATUS` exist |
| D3, D4 | Pass: the `ExitEvent` delete names no relationships; no duplicates | Pass |
| E1–E3 | Pass: `ReinstateEmployee` is declared | Pass |
| E4 | n/a | n/a |
| G1, G2 | Pass: one `mcp` target each, with `server` and `tool` | Pass: one `sql` target each, one statement each |
| G3 | Pass: `employee` and `exit_date` are parameters; wire names `id`, `effective_date`, `regrettable` are unique | n/a |
| G4 | Not exercised (see B.3) | Not exercised (see B.3) |
| G5 | n/a | Pass: single `CALL` statements; `@employee_id`, `@exit_date`, `@regrettable` are parameters |
| G6, G8 | Pass: no secrets; no `security` block | Pass |
| H1–H3 | Pass: `Employee.status` exists | Pass: `EMPLOYEE.STATUS` exists |
| H4 | n/a | n/a |
| H5 | Pass: a string | Pass: an Expression Object |

### B.2 Negative Fixtures

Each is a one-line change to the fixture above and fails only the named check.

| # | Change | Fails | Note |
|---|---|---|---|
| N1 | In `hr_saas`, `parameter_map` key `emp` instead of `employee` | G3 | Every key must name a parameter of the bound action. |
| N2 | `compensating_action: ReinstateEmployees`, while `ReinstateEmployee` stays declared | E2 | The bindings still resolve, so only E2 fails. |
| N3 | `hr_db_prod` also sets `parameters` on `RecordEmployeeExit` | A2 | A binding profile only sets `target`. |
| N4 | The `hr_db_prod` `CALL` uses `@employee` instead of `@employee_id` | G5 | `@employee` is not a parameter of the model-hosted action. |
| N5 | `people_hr.actions.yaml` also declares `ontology_ref: { name: people }` | A1 | An actions document has exactly one host. |
| N6 | The ontology-hosted action uses `dataset: EMPLOYEE_EXIT` in `affects` | A4 | Keys follow the host. |

A validator that fails one of these for a different check has found something worth
reporting.

### B.3 G4 Variants and a C4 Extra

**G4 fail.** The target schema, available from the Postgres catalog, is:

```text
people.record_employee_exit(p_employee_id VARCHAR, p_exit_date INTEGER, p_regrettable BOOLEAN)
```

`exit_date` is a `Date` and `p_exit_date` is an `INTEGER`, so the model-hosted fixture
fails G4 and only G4. With `p_exit_date DATE`, it passes.

**C4 extra.** Add this parameter to the model-hosted `RecordEmployeeExit`:

```yaml
      - name: notice_date
        datatype: Date
        description: Last day of employment.
```

`exit_date` has the same `datatype` and description, so the action fails C4 and only C4.
With a distinct description, such as "Date the exit was notified.", it passes.
