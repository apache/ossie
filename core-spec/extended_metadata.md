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

**Current Status:** Proposed. Part 1 of 2.

**Tracking:** [#100](https://github.com/apache/ossie/issues/100) (proposal), [#287](https://github.com/apache/ossie/pull/287) (part 1)

## Overview

Ossie describes the structure and logic of a semantic model well: datasets, fields, relationships, metrics and their expressions. It says little about how a field or metric should be *presented*. Every BI tool, AI agent and developer re-derives that from names and guesswork: what to call `cust_id` in a field list, whether to sum it, which bucket to use for a date, whether a rising number is good news.

This proposal adds a small set of optional properties that carry those conventions with the model. The normative definitions are in [Presentation Metadata](spec.md#presentation-metadata); this document records why each property exists, the prior art it follows, and the decisions taken in review.

### Principles

1. **Non-executional.** No property changes query results. An implementation that ignores all of them computes the same answers. This is what makes them safe to add to a format whose point is portable semantics.
2. **Optional and additive.** Every property is optional, and a document without them is unchanged. Consumers that do not understand a property ignore it.
3. **Explicit vs. unset.** Where "do nothing" and "no preference" are different statements, the vocabulary has a value for the first (`default_aggregation: none`, `default_time_granularity: auto`) and omission means the second.
4. **Closed vocabularies where consumers must act on the value.** `default_aggregation`, `default_time_granularity` and `desired_direction` are enums, so a typo fails validation instead of passing silently.
5. **Presentation is not access control.** Nothing here restricts who can query what.

### Scope of this part

Review of [#287](https://github.com/apache/ossie/pull/287) suggested landing the low-controversy properties first ([jbonofre](https://github.com/apache/ossie/pull/287#pullrequestreview-5939775500), [christianeu-db](https://github.com/apache/ossie/pull/287#pullrequestreview-5669663399)). Part 1 covers:

| Property | Applies to |
|----------|------------|
| `display_name` | field, metric |
| `group_labels` | field, metric |
| `hidden` | field, metric |
| `desired_direction` | metric |
| `default_aggregation` | field |
| `default_time_granularity` | field |

Part 2 covers the properties that need validator support or wider alignment across vendors: `display_format`, `default_sort` and `sort_by`, `semantic_type`, `measurement`, `glossary_references`, and the localization rules that depend on them.

## Prior art

The summaries below are drawn from each product's public documentation and are intended to show the range of existing practice, not to specify any product's behavior. Corrections are welcome.

| Concept | Looker (LookML) | Power BI | Tableau | dbt Semantic Layer | Cube | Ossie |
|---------|-----------------|----------|---------|--------------------|------|-------|
| Display name | `label` | Column/measure name | Field caption | `label` | `title` | `display_name` |
| Grouping | `group_label`, `view_label` | Display folders | Folders | – | – | `group_labels` |
| Hide from field list | `hidden: yes` | `isHidden` | Hide field | – | `public: false` (also removes from the API) | `hidden` |
| KPI polarity | – | KPI visual direction ("high is good") | Pulse metric sentiment | – | – | `desired_direction` |
| Default aggregation | Measure `type` | "Summarize by", including "Don't summarize" | Default aggregation | – | – | `default_aggregation` |
| Default time bucket | `dimension_group` timeframes | Date hierarchy | Date level | `time_granularity` | Granularities | `default_time_granularity` |

## Properties

### `display_name`

The human-readable name shown instead of `name`. It is a presentation string, not an identifier: nothing resolves against it, and it need not be unique.

The property was proposed as `display_label`. Review asked for `display_name` ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390561486)) because it pairs with `name` (how expressions reference the field) and avoids confusion with the existing `label`, which Ossie uses for categorization. `label` itself, the name Looker and dbt use, was not available.

### `group_labels`

Organizational groups such as folders. It is an array because Power BI display folders and similar features allow one field in several places. Groups are not a hierarchy and not a drill path; hierarchies are a separate concern ([Dimension Groups](https://github.com/apache/ossie/discussions/20)).

### `hidden`

A presentation hint that asks consumers to leave a field or metric out of field lists. The usual case is a helper field that exists to build other fields or metrics.

Review distinguished two needs ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390635109)):

1. **Hidden from the UI**: still queryable and referenceable. This is `hidden`.
2. **Removed from consumers entirely**, like `SELECT * EXCEPT (...)`: usable inside the model's own expressions but not queryable from outside.

The second changes what a query may reference, so it is an access modifier rather than presentation metadata, and it does not belong in a non-executional property. The specification states that `hidden` is not access control. A visibility or `private` modifier is left to a separate core proposal.

### `desired_direction`

Whether a higher value of a metric is a better outcome. Scorecards use it to color a change, and AI summaries use it to call a change an improvement or a regression. It lives on the metric, not the field, because the same column can back metrics with opposite polarity (revenue and refunds). `neutral` exists for metrics where neither direction is better, such as headcount or average order size, so that "not configured" and "deliberately neither" stay different statements.

### `default_aggregation`

The aggregation a consumer should suggest when a field is dragged into a query as a measure. Ossie already defines metrics, which carry their own aggregation; this property serves consumers that let users aggregate fields directly.

- The values follow the aggregates of the [expression language](expression_language.md). `median`, `stddev` and `variance` were added in review ([djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073), item 4). `stddev` and `variance` are the **sample** statistics, matching `STDDEV` and `VARIANCE`; a bare `std_deviation` would have left sample vs. population ambiguous. Population forms can be added when someone needs them.
- `none` means "do not aggregate implicitly", which is the right default for a numeric identifier and matches Power BI's "Don't summarize". It is not the same as omitting the property.
- The specification tables list the type as `string (enum)`, as for `datatype` ([thread](https://github.com/apache/ossie/pull/287#discussion_r4390576967)).

### `default_time_granularity`

The time bucket a consumer should suggest for a temporal field. `auto` was added in review ([djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073), item 4): it asks the consumer to choose the bucket from the query's time range. Omitting the property says nothing was configured; `auto` is an explicit choice. A consumer without range-based bucketing falls back to its own default.

The property is defined on fields only. A metric's time axis comes from the dimension it is grouped by, so a granularity on the metric would be ambiguous when that dimension changes.

## Review decisions

| Topic | Decision | Thread |
|-------|----------|--------|
| Split the PR | Part 1 is this set; part 2 follows separately | [jbonofre](https://github.com/apache/ossie/pull/287#pullrequestreview-5939775500), [christianeu-db](https://github.com/apache/ossie/pull/287#pullrequestreview-5669663399) |
| `display_label` vs. `display_name` | `display_name` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390561486) |
| Enum or string | Enum; tables say `string (enum)` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390576967) |
| Missing aggregations and granularity | Add `median`, `stddev`, `variance` and `auto` | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
| Two kinds of hidden | `hidden` is the UI hint only; an access modifier is a separate core proposal | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390635109) |
| Rationale in the repository | This document | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
