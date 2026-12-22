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

# Apache Ossie

## Overview

The [Apache Ossie](https://ossie.apache.org/) initiative is a collaborative, open-source effort dedicated to standardizing and streamlining semantic model exchange and utilization across the data analytics, AI, and BI ecosystem. Our shared vision is to establish a common, vendor-agnostic semantic model specification, promoting interoperability, efficiency, and collaboration among all participants.

Apache Ossie was formerly known as **Open Semantic Interchange (OSI)**.

By providing a single, consistent source of truth, the Ossie standard ensures that your data's definitions and value remain consistent as they are interchanged between AI agents, BI platforms, and all other tools in your ecosystem — eliminating inconsistencies across your different tools.

### The Problem: Semantic Fragmentation

Today's data ecosystem is fragmented. Organizations rely on a wide array of tools for analytics, business intelligence, data engineering, and AI — each with its own way of defining and interpreting semantic models. This fragmentation leads to:

- **Metric Drift**: The same KPI is defined differently across dashboards and platforms, leading to conflicting numbers and eroded trust in data.
- **Manual Translation**: Teams spend significant effort manually reconciling semantic definitions when data moves between systems — an expensive and error-prone process.
- **AI Hallucinations**: When AI agents encounter conflicting or incomplete business logic across tools, they produce unreliable outputs grounded in inconsistent data definitions.
- **Integration Debt**: Every new tool added to the stack requires custom integration work, creating a web of brittle, point-to-point connectors that are costly to maintain.

### How Apache Ossie Solves It

Ossie addresses semantic fragmentation by providing:

- **Single Source of Truth**: A unified specification for semantic and metric definitions that all tools can read and write, ensuring consistency across the entire data stack.
- **Native Interoperability**: A hub-and-spoke model where tools exchange semantic models through Ossie as a common format — enabling direct platform-to-platform exchange without custom connectors.
- **Trusted AI Grounding**: Consistent business logic and rich AI context annotations ensure that AI agents and LLMs can reliably interpret and query data.
- **Reduced Total Cost of Ownership**: Automated model exchange eliminates manual reconciliation work and reduces the engineering effort needed to integrate new tools.

### Specification at a Glance

The Ossie core specification (current version: **0.3.0.dev0**, latest released: **0.1.1**) defines a JSON/YAML format with one semantic model per document. Model properties such as `name` and `datasets` sit directly at the root alongside `version`, without a `semantic_model` wrapper. See the [migration guidance](../core-spec/spec.md#migrating-earlier-document-shapes). The key constructs are:

| Construct | Description |
|-----------|-------------|
| **Semantic Model** | The top-level container representing a complete semantic model, including datasets, relationships, and metrics. |
| **Datasets** | Logical datasets representing business entities (fact and dimension tables), with fields, primary keys, and unique keys. |
| **Fields** | Row-level attributes for grouping, filtering, and metric expressions. Fields support multiple SQL dialects for cross-platform compatibility. |
| **Relationships** | Equality conditions between the fields of two datasets, supporting both simple and composite keys, with an optional cardinality. |
| **Metrics** | Quantitative measures (sums, averages, ratios, etc.). A model-scoped metric's expression may combine fields from several datasets; a dataset-scoped metric is defined on one dataset's relation: it aggregates the dataset's rows, or derives from measures of the dataset's `source`. |
| **Non-portable Extensions** | Vendor-specific metadata in `nonportable_extensions`. Core semantics do not depend on it. Behavior defined only there is not portable Ossie behavior. |
| **AI Context** | Optional annotations at every level (model, dataset, field, relationship, metric) to help AI tools understand business meaning — including instructions, synonyms, and example queries. |

An [expression object](../core-spec/spec.md#expression-object) may contain
portable `sql` in `OSSIE_SQL_2026`, a non-empty list of `nonportable_dialects`
entries, or both. The `dialect` label is a free-form string, and Ossie does not
define how to evaluate those entries. A dialect-only expression can therefore
be valid without being portable. Supply `sql` when the expression must have the
same defined meaning across Ossie implementations.

For the full specification, see [core-spec/spec.md](../core-spec/spec.md). For validation tooling, see [validation/validate.py](../validation/validate.py). For a complete example, see the [TPC-DS semantic model](../examples/tpcds_semantic_model.yaml).

### Documentation map

Use this map to find the document for the layer you are reading or implementing:

| Area | Documents |
|------|-----------|
| Layers and core model | [Layer overview](../core-spec/spec_layers.md), [core specification](../core-spec/spec.md) |
| Portable expressions | [Expression language](../core-spec/expression_language.md), [grammar](../core-spec/grammar/) |
| Query interfaces | [Relational semantics](../core-spec/relational_semantics.md), [wide-table semantics](../core-spec/wide_table_semantics.md) |
| Machine-readable schemas | [JSON Schema](../core-spec/ossie-schema.json), [YAML reference](../core-spec/spec.yaml) |
| Ontology | [Ontology specification](../ontology/ontology.md), [ontology schema](../ontology/ontology.json), [mapping schema](../ontology/mapping.json) |
| Extensions | [Overview](../extensions/README.md), [dialects](../extensions/nonportable_dialects.md), [vendors](../extensions/vendors.md), [non-portable extensions](../extensions/nonportable_extensions.md) |
| Compliance | [Overview](../compliance/README.md), [expression cases](../compliance/expressions/), [portability ladder](../compliance/portability/), [query cases](../compliance/query/), [wide-table cases](../compliance/wide_table/) |
| Examples | [Examples guide](../examples/README.md), [minimal model](../examples/minimal.yaml), [TPC-DS model](../examples/tpcds_semantic_model.yaml), [BI SQL shapes](../bi-sql-examples/README.md) |
| Tooling | [Validator](../validation/validate.py), [Python SDK](../python/README.md) |
| Project records | [Specification change history](spec_changes.md), [working groups](working_groups.md) |

### Participating Organizations

Ossie is supported by a broad coalition of 50+ organizations across the data ecosystem, including:

Alation, Anomalo, Atlan, AtScale, Bigeye, BlackRock, Blue Yonder, Carto, Cloudera, Coalesce, Collate, Collibra, Cogniti, Count, Credible, Cube, Databricks, DataHub, Denodo, dbt Labs, Dremio, Domo, Elementum AI, Firebolt, GoodData, Hex, Honeydew, Informatica, Instacart, JetBrains, Lightdash, Mistral AI, Omni, Oracle, Preset, Qlik, RelationalAI, Salesforce, Select Star, Sigma, Snowflake, Solid, Starburst Data, Strategy, Sundial, ThoughtSpot, and more.

---

## Project Governance

We wanted the Ossie project to be a collaborative effort from the start. The purpose is to grow a community of developers, contributors, and users who are actively involved in shaping the Ossie Specification as it moves along.
Apache Ossie project governance is inspired by the governance model from [The ASF](https://www.apache.org).

### The Apache Way

The Apache Way articulates around several values:

1. **Meritocracy**
Merit is based on your contribution, and it never expires. Those with merit get more responsibility.
Any constructive contribution earns merit — code, documentation, testing, community support, and specification reviews all count equally.

2. **Peer-based**
The community involves mutual trust and respect. Every participant is treated as a peer regardless of employer affiliation or seniority. Decisions are made by the community, not by any single company or individual.

3. **Consensus decision making**
We strive for consensus in all decisions. When full consensus cannot be reached, a formal vote may be called. This ensures that all voices are heard and that decisions reflect the broadest possible agreement within the community.

4. **Collaborative development and Open Communications**
All technical discussions, design decisions, and specification changes happen in the open — on GitHub issues, pull requests, discussions. Private decisions are discouraged. If it didn't happen on a public resource, it didn't happen.

5. **Responsible oversight**
The community collectively ensures that the specification and its associated tooling remain high quality, secure, and aligned with the project's mission of vendor-agnostic semantic interoperability.

6. **Independence**
The Ossie project operates independently of any single vendor or organization. While contributors may be employed by companies that have a stake in semantic interoperability, the project's direction is determined by the community as a whole.

### Governing Bodies

As an incubating project, Apache Ossie is governed by its **Podling Project Management Committee (PPMC)**, working alongside the project's **Mentors** and under the oversight of the **Apache Incubator PMC (IPMC)**. See [CONTRIBUTING.md](../CONTRIBUTING.md) for the full description of roles and process.

The **PPMC** is responsible for the overall direction and health of the podling. It:

- Reviews significant changes to the core specification and holds the formal vote when one is needed
- Guides the roadmap for new specification features and extensions
- Ensures backward compatibility and coherence across specification versions
- Casts binding votes and votes on committer/PPMC nominations and releases
- Resolves technical disputes that cannot be settled through normal consensus

New committers and PPMC members are nominated and voted on by the PPMC following the standard [ASF process](https://www.apache.org/dev/pmc.html). During incubation, releases are additionally approved by the Incubator PMC.

Current PPMC members and Mentors are listed on the [podling status page](https://incubator.apache.org/projects/ossie.html).

### Roles

- **Contributors**: Anyone who contributes to the project in any form — code, documentation, bug reports, specification feedback, or community support. Contributor votes are non-binding, but everyone is encouraged to participate in all discussions and votes.
- **Committers**: Contributors who have earned write access to the repository through sustained contributions. Committers merge pull requests and have binding votes on the project's technical decisions. All committers have an ICLA on file.
- **PPMC Members**: Committers who also help steer the podling — growing the community, overseeing releases, and mentoring contributors. PPMC votes are binding.
- **Mentors**: Experienced ASF members assigned by the Incubator to guide the podling and shepherd release votes to the IPMC.

### Specification Changes

Changes to the Apache Ossie specification are discussed in a `[DISCUSS]` thread on `dev@ossie.apache.org` for at least 7 days and pass by lazy consensus. A formal `[VOTE]` is called only when needed. See [Specification Changes](../CONTRIBUTING.md#specification-changes) in CONTRIBUTING.md for the full process.

### Working Groups

Working groups are focused teams that drive specific areas of the specification forward. Each working group has a designated lead and members drawn from across the participating organizations.

For the full list of working groups, leads, and members, see the [Working Groups page](working_groups.md).

### Community Meetings

Community meetings are open to all participants and provide a forum for discussing specification progress, working group updates, and community-wide topics. Meetings are held at both the global level and within individual working groups.

- **Global Community Meetings**: Regular meetings open to all community members for cross-cutting discussions, roadmap reviews, and community announcements.
- **Working Group Meetings**: Each working group holds its own meetings to drive focused progress on their specific area of the specification.

Meeting schedules, agendas, and notes are published on the [Ossie website](https://ossie.apache.org/) and the project's GitHub repository. All community members are welcome to attend and participate.

**Google Calendar**: _link TBD_

---

## Architecture

### Hub-and-Spoke Model

Ossie is designed around a hub-and-spoke architecture that dramatically simplifies the integration landscape. Instead of requiring every tool to build custom connectors to every other tool, Ossie acts as the universal interchange format at the center.

```
                        ┌─────────────┐
                        │  Snowflake  │
                        └──────┬──────┘
                               │
      ┌─────────────┐    ┌─────┴─────┐    ┌─────────────┐
      │     dbt     ├────┤   Ossie   ├────┤  Salesforce │
      └─────────────┘    └─────┬─────┘    └─────────────┘
                               │
                        ┌──────┴──────┐
                        │  Databricks │
                        └─────────────┘
```

With N vendors, a point-to-point strategy would require **N×(N-1)** converters. With Ossie as the hub, only **2×N** converters are needed (one import and one export per vendor), and interoperability with all other vendors comes for free.

### How It Flows

A typical Ossie-based workflow looks like this:

1. **Author**: A semantic model is authored in one tool (e.g., dbt) or directly in the Ossie YAML format.
2. **Import**: If authored in a vendor tool, the vendor's import converter translates it into an Ossie model, preserving vendor-specific metadata in `nonportable_extensions`.
3. **Validate**: The Ossie model is validated against the [JSON Schema](../core-spec/ossie-schema.json) and the [validation script](../validation/validate.py) to ensure correctness.
4. **Exchange**: The Ossie model is shared — via Git, a data catalog, or a sync API — with other teams and tools.
5. **Export**: Each consuming tool's export converter translates the Ossie model into its native format, selecting the appropriate SQL dialect and applying vendor-specific extensions.
6. **Round-Trip**: When changes are made in a downstream tool, they can be imported back into the Ossie model, preserving all metadata for lossless round-tripping.

### Multi-Dialect Expression System

A key architectural feature of Ossie is its multi-dialect expression system. An expression may provide portable `sql`, one or more platform-specific `nonportable_dialects` entries, or both. This example provides both:

```yaml
expression:
  sql: LOWER(email)                 # primary, portable OSSIE_SQL_2026 form
  nonportable_dialects:
    - dialect: SNOWFLAKE
      expression: LOWER(email)::VARCHAR
    - dialect: DATABRICKS
      expression: lower(email)
```

This allows a single semantic model to be consumed natively by different platforms without expression translation. Each converter selects the dialect that matches its target platform, falling back to the top-level `sql` if it is present. If neither a matching dialect nor `sql` is available, there is no portable fallback. The `dialect` label is a free-form string, and every dialect is opaque to Ossie: `OSSIE_SQL_2026` is written in the top-level `sql`, not as a dialect.

---

## Frequently Asked Questions

### General

**What is a semantic model?**
A semantic model is a structured description of business data that defines what datasets exist, what their fields mean, how datasets relate to each other, and what metrics (KPIs) can be computed from the data. It serves as a shared vocabulary between data producers and consumers — whether those consumers are humans using BI tools or AI agents generating queries.

**How is Ossie different from existing standards?**
Most existing standards focus on data formats (e.g., Parquet, Arrow), query interfaces (e.g., ODBC, JDBC), or catalog metadata (e.g., Hive Metastore, OpenMetadata). Ossie focuses specifically on the *semantic layer* — the business meaning, metric definitions, and relationships that sit on top of raw data. It is complementary to these other standards rather than a replacement.

**Is Ossie tied to any specific vendor?**
No. Ossie is vendor-agnostic by design. The specification is developed and governed by a community of contributors from many organizations. While vendor-specific metadata can be carried via `nonportable_extensions`, the core specification is neutral.

### Adoption

**Can I use Ossie with my existing BI tool?**
Yes, as long as a converter exists (or is built) for your tool. The hub-and-spoke model means that adding Ossie support to a single tool gives it interoperability with every other Ossie-compatible tool. Check the [Converters Guide](https://github.com/apache/ossie-converters/blob/main/README.md) for currently supported vendors.

**What if my vendor isn't supported yet?**
You can build a converter in your own repository, or contribute one to the [apache/ossie-converters](https://github.com/apache/ossie-converters) repository, which hosts the reference converters and their authoring guide.

**Do I need to rewrite my existing semantic models?**
No. Import converters translate existing vendor-specific models into the Ossie format automatically. Your existing models remain intact — Ossie provides an additional interchange layer on top of them.

**How do I validate an Ossie model?**
Use the [validation script](../validation/validate.py) included in the repository. It checks your model against the [JSON Schema](../core-spec/ossie-schema.json), validates SQL expressions across dialects, and ensures referential integrity between datasets and relationships. Schema errors are reported first; semantic checks run after those errors are fixed so malformed document shapes cannot interrupt validation. With `--report` the script also prints a portability report for the model: how many fields and metrics have a top-level `sql`, which are written in `nonportable_dialects` entries only, and how much of the document sits in `nonportable_extensions`.

### Technical

**Why YAML and not JSON?**
YAML is more human-readable and easier to author by hand, which is important for a specification that teams may edit directly. The Ossie JSON Schema is available for programmatic validation, and converters can work with either format.

**How does Ossie relate to reference ontologies such as FIBO?**
FIBO defines financial concepts and relationships; Ossie provides an interchange format for semantic models, ontologies, and mappings. An Ossie concept can use a FIBO IRI when it denotes that same FIBO concept, and a separate mapping document can map a semantic model to it. This does not import FIBO's axioms. If a local concept has a narrower or otherwise different meaning, keep it as a local concept rather than reusing the FIBO IRI. The ontology `iri` identifies a concept; it does not express alignment predicates such as `skos:exactMatch`, `skos:broadMatch`, or `skos:narrowMatch`.

For example, this ontology identifies `Account` with the FIBO Account concept:

```yaml
version: 0.3.0.dev0
name: FinanceOntology
prefixes:
  fibo-fbc-pas-caa: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/
concepts:
  - name: Account
    type: EntityType
    iri: fibo-fbc-pas-caa:Account
    identify_by: [account_number]
    relationships:
      - name: account_number
        roles:
          - concept: String
        multiplicity: OneToOne
        verbalizes: ["{Account} is identified by {String}"]
```

The semantic model and mapping remain separate documents. Here is a small semantic model:

```yaml
version: 0.3.0.dev0
name: Accounts
datasets:
  - name: accounts
    source: finance.public.accounts
    primary_key: [account_number]
    fields:
      - name: account_number
        expression:
          sql: account_number
        datatype: String
```

The mapping refers to the local Ossie concept name, whose IRI identifies the FIBO concept:

```yaml
version: 0.3.0.dev0
name: AccountsToFibo
ontology_ref:
  name: FinanceOntology
  iri: ./finance.ontology.yaml
semantic_model_ref:
  name: Accounts
  iri: ./accounts.semantic_model.yaml
concept_mappings:
  - concept: Account
    object_mappings:
      - expression: accounts.account_number
```

**How does Ossie handle vendor-specific features?**
Through `nonportable_extensions`. Each vendor can store structured metadata, with any keys it chooses, in extension blocks tagged with its vendor name. Nothing in the core specification relies on those keys. The metadata is preserved on a round trip and ignored by tools that do not understand it. Behavior that exists only there is not portable Ossie behavior. Quoting details for values under `data` are in the [specification](../core-spec/spec.md#json-representability) and [nonportable_extensions.md](../extensions/nonportable_extensions.md).

**Can metrics reference multiple datasets?**
In the expression, only a model-scoped metric can — it uses multi-part `dataset.field` references and combines datasets. A dataset-scoped metric's expression stays within its own dataset. See [Metric Scoping](../core-spec/spec.md#metric-scoping).

**What SQL dialects are supported?**
The `dialect` label is a free-form string, so any dialect can be used without a specification change. Every dialect is opaque to Ossie, and an implementation MAY ignore it; Ossie's own `OSSIE_SQL_2026` is written in the top-level `sql`, not as a dialect. For a non-normative catalog of dialects, see [extensions/nonportable_dialects.md](../extensions/nonportable_dialects.md).

---

## Versioning and Compatibility Policy

For a dated record of important merged Core, Ontology, and Relational Interface
changes, including rationale and impact on consumers, see the
[significant specification change history](spec_changes.md). The current
`0.3.0.dev0` series is unreleased; this history is not a release announcement.

### Specification Versioning

The Ossie specification follows [Semantic Versioning](https://semver.org/) (SemVer):

- **Major version** (e.g., 1.0.0 → 2.0.0): Breaking changes that are not backward compatible. Existing valid models may not be valid under the new version. Major version bumps are rare and go through an extended review and migration period.
- **Minor version** (e.g., 0.1.0 → 0.2.0): New features or constructs added in a backward-compatible way. Existing valid models remain valid.
- **Patch version** (e.g., 0.1.0 → 0.1.1): Bug fixes, clarifications, and editorial improvements to the specification. No functional changes.

### Backward Compatibility

The community is committed to minimizing breaking changes. When backward-incompatible changes are necessary:

1. They are flagged clearly in the specification changelog.
2. A migration guide is provided describing how to update existing models.
3. A deprecation period is observed when possible — deprecated constructs are marked in one version and removed in a subsequent version.

### Extension Compatibility

Non-portable extensions (`nonportable_extensions`) are outside core compatibility guarantees. Core semantics do not depend on them, and a vendor schema for `data` lives outside core-spec. Vendors maintain compatibility inside their own extension schemas. The core specification still requires that `nonportable_extensions` blocks be preserved on a round trip, even by tools that do not understand them.

---

## Adoption Guide

A practical guide for organizations looking to adopt Ossie.

### Phase 1: Evaluate

- **Inventory your semantic layer**: Identify which tools in your organization define semantic models — BI platforms, data modeling tools, AI/ML pipelines, metrics stores.
- **Map your pain points**: Determine where semantic fragmentation causes the most friction — conflicting metric definitions, manual reconciliation, onboarding new tools.
- **Check converter availability**: Review the [Converters Guide](https://github.com/apache/ossie-converters/blob/main/README.md) to see if converters exist for your tools. If not, assess the effort to build one.

### Phase 2: Pilot

- **Start with one model**: Choose a well-understood semantic model (e.g., a core sales or finance model) and express it in the Ossie format.
- **Validate**: Run the [validation script](../validation/validate.py) to ensure the model conforms to the specification.
- **Test round-tripping**: If converters are available, export the Ossie model to your vendor format and compare with the original. Identify any gaps or lossy conversions.
- **Gather feedback**: Share the pilot results with your data team and collect feedback on the experience.

### Phase 3: Expand

- **Convert additional models**: Gradually bring more semantic models into the Ossie format, prioritizing those shared across multiple tools.
- **Integrate into workflows**: Add Ossie validation to your CI/CD pipeline. Store Ossie models in version control alongside your data code.
- **Automate synchronization**: Use converters (and eventually the Sync API) to automate the propagation of semantic model changes across your tool ecosystem.

### Phase 4: Govern

- **Establish ownership**: Define who owns each semantic model and who is responsible for approving changes.
- **Implement review processes**: Use the voting and review processes described in this document (or your own governance model) to manage specification changes.
- **Monitor consistency**: Regularly validate that the semantic models consumed by each tool are in sync with the authoritative Ossie model.

---

## Glossary

| Term | Definition |
|------|------------|
| **Semantic Model** | A structured description of business data that defines datasets, fields, relationships, and metrics. It provides a shared vocabulary for interpreting data across tools and teams. |
| **Dataset** | A logical representation of a business entity, typically corresponding to a fact table or dimension table in a data warehouse. |
| **Field** | A row-level attribute within a dataset, used for grouping, filtering, or as part of metric expressions. Fields can be simple column references or computed expressions. A field's logical data type is declared by the optional top-level `datatype` field (one of `String`, `Integer`, `Decimal`, `Float`, `Boolean`, `Date`, `Time`, `DateTime`, `DateTimeTz`, or `Opaque`). |
| **Dimension** | A categorical attribute used to slice and filter data (e.g., region, product category, date). In Ossie, dimensions are represented as fields with optional metadata such as `is_time`. |
| **Metric** | A quantitative measure computed by aggregating fields (e.g., total revenue, average order value). A dataset-scoped metric is defined on an individual dataset's relation, for a measure that semantically belongs to the dataset: it aggregates the dataset's rows, or derives from measures of the dataset's `source`; a model-scoped metric is defined at the model root and may span datasets. |
| **Relationship** | Equality conditions between the fields of two datasets, defining how they can be joined. Its optional `cardinality` is `ManyToOne` (the default), `OneToMany`, or `OneToOne`. |
| **Dialect** | A SQL or expression language variant an expression is written in (e.g., `ANSI_SQL`). A free-form string, opaque to Ossie. Ossie's own `OSSIE_SQL_2026` is written in the top-level `sql`, not as a dialect. |
| **Non-portable Extension** | Vendor-specific metadata on a model, dataset, field, relationship, or metric, stored as `nonportable_extensions`. The core specification does not interpret it, and portable behavior does not depend on it. |
| **AI Context** | Optional annotations on any Ossie construct (model, dataset, field, relationship, metric) that provide additional context for AI tools — including natural language instructions, synonyms, and example queries. |
| **Converter** | A tool that translates between the Ossie format and a specific vendor's semantic model format. Converters come in pairs: import (vendor → Ossie) and export (Ossie → vendor). |
| **Hub-and-Spoke** | The architectural pattern used by Ossie, where the specification acts as the central format (hub) and vendor converters act as spokes, avoiding the need for point-to-point integrations. |
| **Round-Trip Fidelity** | The ability to convert a model from one format to Ossie and back without losing information. Achieved by preserving vendor-specific metadata in `nonportable_extensions`. |
| **Fact Table** | A dataset that records business events or transactions (e.g., sales, clicks, shipments). Fact tables typically contain numeric measures and foreign keys to dimension tables. |
| **Dimension Table** | A dataset that describes business entities referenced by fact tables (e.g., customers, products, dates). Dimension tables provide the context for analyzing facts. |
| **Semantic Layer** | The abstraction layer between raw data and business users/tools. It defines the business meaning of data, standardizes metric calculations, and provides a consistent query interface. |

---

## Related Resources

- **Website**: [ossie.apache.org](https://ossie.apache.org/)
- **GitHub**: [github.com/apache/ossie](https://github.com/apache/ossie)
- **Slack**: [join slack](https://join.slack.com/t/apache-ossie/shared_invite/zt-4drnzih1v-T0tcnaZZoLlddLh_plY~bw)
- **Core Specification**: [core-spec/spec.md](../core-spec/spec.md)
- **JSON Schema**: [core-spec/ossie-schema.json](../core-spec/ossie-schema.json)
- **YAML Schema**: [core-spec/spec.yaml](../core-spec/spec.yaml)
- **TPC-DS Example Model**: [examples/tpcds_semantic_model.yaml](../examples/tpcds_semantic_model.yaml)
- **Validation Script**: [validation/validate.py](../validation/validate.py)
- **Converters Guide**: [apache/ossie-converters](https://github.com/apache/ossie-converters/blob/main/README.md)

---

## Contributing

We welcome contributions from everyone — whether you are a developer, a data engineer, a BI analyst, or simply someone interested in the future of semantic interoperability.

### Ways to Contribute

- **Specification Feedback**: Review proposed specification changes and share your perspective on GitHub pull requests and issues.
- **Use Case Discussions**: Share how your organization uses semantic models and what challenges you face — this helps shape the specification to address real-world needs.
- **Code Contributions**: Contribute to validation tooling, examples, or any other part of the project. Converters live in the separate [apache/ossie-converters](https://github.com/apache/ossie-converters) repository.
- **Documentation**: Help improve and expand the project documentation.
- **Community Support**: Answer questions, participate in discussions, and help onboard new contributors.

### Getting Started

1. **Read the Specification**: Familiarize yourself with the [core specification](../core-spec/spec.md) to understand the semantic model format.
2. **Explore the Examples**: Review the [TPC-DS example](../examples/tpcds_semantic_model.yaml) to see a complete semantic model in practice.
3. **Join the Conversation**: Open or participate in [GitHub Issues](https://github.com/apache/ossie) and Discussions to share ideas and feedback.
4. **Submit a Pull Request**: Fork the repository, make your changes, and submit a pull request. All contributions go through the standard review process described in the governance section above.
5. **Join the Slack workspace**: You can chat directly with the community by [joining Slack](https://join.slack.com/t/apache-ossie/shared_invite/zt-4drnzih1v-T0tcnaZZoLlddLh_plY~bw).

### Code of Conduct

All participants in the Ossie community are expected to treat each other with respect and professionalism. We are committed to providing a welcoming and inclusive environment for everyone, regardless of background or experience level.

---

## License

All content in this repository — including code, specification, and documentation — is licensed under the [Apache License 2.0](../LICENSE).
