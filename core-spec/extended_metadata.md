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

# Ossie Proposal: Extended Metadata

**Current Status:** Part 1 accepted; part 2 proposed

**Tracking:** [#100](https://github.com/apache/ossie/issues/100), [#287](https://github.com/apache/ossie/pull/287) (part 1), [#880](https://github.com/apache/ossie/pull/880) (part 2)

## Overview

This proposal adds optional properties that describe how fields and metrics are presented and interpreted: display names, grouping, visibility in field lists, KPI polarity, default aggregation and time bucket, display format, semantic type, measurement, sort order and glossary references. The normative definitions are in [Extended Metadata](spec.md#extended-metadata). This document records rationale and review decisions.

## Principles

- **Non-executional.** No property changes query results.
- **Explicit vs. unset.** Where "do nothing" differs from "no preference", the vocabulary has a value for the first (`default_aggregation: none`, `default_time_granularity: auto`), and omission means the second.
- **Closed vocabularies** for values consumers act on, so an unknown value fails validation.
- **References are checked.** A rule that names another field is checked by validation, not only stated.

## Scope

| Part | Properties |
|------|------------|
| 1 ([#287](https://github.com/apache/ossie/pull/287)) | `display_name`; under `extended_metadata`: `group_labels`, `hidden`, `desired_direction`, `default_aggregation`, `default_time_granularity` |
| 2 ([#880](https://github.com/apache/ossie/pull/880)) | Under `extended_metadata`: `display_format`, `semantic_type`, `measurement`, `default_sort`, `sort_by`, `glossary_references`; localization rules |

The split follows review ([jbonofre](https://github.com/apache/ossie/pull/287#pullrequestreview-5939775500), [christianeu-db](https://github.com/apache/ossie/pull/287#pullrequestreview-5669663399)).

## Rationale: part 1

### The `extended_metadata` object

Review asked for the new properties to be grouped, separating properties that affect query semantics from those that do not, as the list grows ([thread](https://github.com/apache/ossie/pull/287#discussion_r4774337378)). The object is named `extended_metadata` rather than `presentation_metadata` because `measurement` and `semantic_type` describe meaning rather than presentation. What its properties share is that none changes query results.

Fields and metrics accept different properties, so each has its own object type, and a property on the wrong one fails validation.

### `display_name`

Proposed as `display_label` and renamed in review to pair with `name` and to avoid confusion with `label`, which Ossie uses for categorization ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390561486)). It stays at the top level, next to `name`, `label` and `description`, which describe the object itself.

### `group_labels`

An array, because a field can appear in more than one folder. Hierarchies are out of scope ([Dimension Groups](https://github.com/apache/ossie/discussions/20)).

### `hidden`

Review distinguished hiding a field from the UI from removing it from consumers ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390635109)). Removal changes what a query may reference, so it is an access modifier rather than metadata, and is left to a separate core proposal. `hidden` covers the UI case only.

### `desired_direction`

Defined on metrics, because one field can back metrics with opposite polarity. `neutral` distinguishes "neither direction is better" from "not set".

### `default_aggregation`

Values follow the [expression language](expression_language.md). `median`, `stddev` and `variance` were added in review ([thread](https://github.com/apache/ossie/pull/287#issuecomment-6966310073)). `stddev` and `variance` are sample statistics, matching `STDDEV` and `VARIANCE`. The property is the aggregation to suggest for the field; it does not make the field a measure ([thread](https://github.com/apache/ossie/pull/287#discussion_r4774158454)).

### `default_time_granularity`

`auto` was added in review ([thread](https://github.com/apache/ossie/pull/287#issuecomment-6966310073)). Defined on fields only, because a metric's time axis comes from the dimension it is grouped by.

## Rationale: part 2

### `display_format`

One grammar, so a consumer implements one parser. The pattern uses the SpreadsheetML number format grammar. Review raised ICU/LDML patterns as an alternative ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390899271)); the specification lists the differences, so an ICU-based consumer can translate. Patterns are read locale-invariantly, so one pattern serves every locale. A pattern a consumer cannot render is left as written rather than approximated, so a round trip is lossless.

### `semantic_type`

A well-known token or a URI. The URI form requires a scheme, which keeps the two forms disjoint: a misspelled token fails validation instead of passing as a URI.

Review asked whether `semantic_type` and `measurement` should be one object ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390725888)). They stay separate: most semantic types (`categorical`, `identifier`) have no measurement, and a measurement applies across semantic types, such as a latitude in degrees. The one overlap, `monetary` and `quantity_kind: currency`, has a consistency rule, and validation warns on a conflict.

### `measurement`

- **Scale.** A producer of dimensionless metrics asked how a rate stored as a fraction should be described ([thread](https://github.com/apache/ossie/pull/287#issuecomment-7118556344)). The scale comes from `unit` alone: `"1"` is a plain number and `%` is hundredths. `quantity_kind` names the kind of quantity and never implies a scale.
- **Recommended `quantity_kind` values.** `quantity_kind` stays free text, with a recommended list that includes the dimensionless kinds (`percentage`, `ratio`, `count`, `score`), so producers converge on one spelling.
- **Per-row unit.** A multi-currency table holds amounts in several currencies in one column, with the currency in another ([thread](https://github.com/apache/ossie/pull/287#issuecomment-6966310073), item 3). `unit` accepts `{field: name}` for that case. It is an object because a fixed code and a field name are both strings and could not otherwise be told apart. An aggregate over mixed units has a single unit only where the unit field is constant; Ossie does not convert units.

### `default_sort` and `sort_by`

Proposed as one `default_sort` object with a `by_field` key. Review separated the two ideas it held ([thread](https://github.com/apache/ossie/pull/287#issuecomment-6966310073), items 1 and 2):

- `direction` and `nulls` are a preference a user may override. They stay in `default_sort`.
- The sort key is a property of the data: month names in their own order are wrong. It moves to `sort_by`, which accepts a field name or an explicit list of values, for orders no field encodes (`small`, `medium`, `large`).

`sort_by` is defined on fields only. A sort key orders a dimension's values; a metric's values order themselves ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390677379)). Ordering a field by a metric, such as regions by `SUM(sales)` ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390738771)), is a preference that would bring the expression language into a metadata property, and is left to a follow-up.

### `glossary_references`

Links to concepts in glossaries and ontologies outside Ossie. The baseline predicates are the SKOS mapping properties; any other predicate is an absolute IRI, so two tools cannot give one name different meanings ([review](https://github.com/apache/ossie/pull/880#issuecomment-7493101032)). A target may use any URI scheme, because many glossaries identify terms by internal IDs. A link to an Ossie ontology concept belongs in a mapping document, which takes precedence.

Review also asked how `glossary_references` relates to `knowledge_refs` in [#748](https://github.com/apache/ossie/pull/748): one links to a concept, the other to a document. Whichever of the two merges second states the distinction in the specification.

### Validation

The specification's reference rules are checked by `validation/validate.py` ([thread](https://github.com/apache/ossie/pull/287#issuecomment-6428926549)): a `sort_by` field must exist in the same dataset, must not name its owner and must not form a cycle; a per-row unit field must exist and must not be the field itself. Two combinations are warnings: `monetary` with another `quantity_kind`, and a `%` unit with a format that multiplies by 100 ([review](https://github.com/apache/ossie/pull/880#pullrequestreview-6200841464)). URIs in `semantic_type` and `glossary_references` are checked by the schema: a scheme, then no whitespace. Duplicate values in a `sort_by` list are a schema error. Whether each value of a field has one sort key value depends on the data and is not checked.

## Review decisions

| Topic | Decision | Thread |
|-------|----------|--------|
| Split the PR | Part 1 merged; part 2 follows | [jbonofre](https://github.com/apache/ossie/pull/287#pullrequestreview-5939775500), [christianeu-db](https://github.com/apache/ossie/pull/287#pullrequestreview-5669663399) |
| Group the new properties | Under `extended_metadata`, one object type each for fields and metrics; `display_name` stays at the top level | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4774337378) |
| `display_label` vs. `display_name` | `display_name` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390561486) |
| Enum or string | Enum; tables say `string (enum)` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390576967) |
| Missing aggregations and granularity | Add `median`, `stddev`, `variance` and `auto` | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
| Two kinds of hidden | `hidden` is the UI case; removal is a separate core proposal | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390635109) |
| Vendor prior art | In the PR description, not the specification | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4774195561) |
| Excel vs. ICU patterns | One grammar (SpreadsheetML), with a table of ICU/LDML differences | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390899271) |
| Fold `semantic_type` into `measurement` | Keep separate; `monetary` agrees with `currency` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390725888) |
| Dimensionless values | Scale from `unit` alone; recommended `quantity_kind` values | [403pagelabs](https://github.com/apache/ossie/pull/287#issuecomment-7118556344) |
| Per-row unit | `unit: {field: name}`, with a rule for aggregates over mixed units | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
| Sort preference vs. sort key | `default_sort` keeps `direction` and `nulls`; `sort_by` takes a field name or a value list, on fields only | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073), [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390677379) |
| Sort by an expression | Deferred | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390738771) |
| Validate references | Checked in `validate.py`, with negative tests | [eisber](https://github.com/apache/ossie/pull/287#issuecomment-6428926549) |
| URI syntax | Scheme and no whitespace, in the schema; `semantic_type` may name a type or a property | [ayushtkn](https://github.com/apache/ossie/pull/880#pullrequestreview-6200841464) |
| Glossary predicates and targets | SKOS name or absolute IRI; any target scheme; mapping documents take precedence | [purvaja10-source](https://github.com/apache/ossie/pull/880#issuecomment-7493101032) |
| `glossary_references` vs. `knowledge_refs` | Stated by whichever of #880 and #748 merges second | [purvaja10-source](https://github.com/apache/ossie/pull/880#issuecomment-7493101032) |
| Rationale in the repository | This document | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
