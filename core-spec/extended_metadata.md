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

**Current Status:** Proposed (part 1 of 2)

**Tracking:** [#100](https://github.com/apache/ossie/issues/100), [#287](https://github.com/apache/ossie/pull/287)

## Overview

This proposal adds optional properties for presentation conventions: display names, grouping, visibility in field lists, KPI polarity, default aggregation and default time bucket. The normative definitions are in [Extended Metadata](spec.md#extended-metadata). This document records rationale and review decisions.

## Principles

- **Non-executional.** No property changes query results.
- **Explicit vs. unset.** Where "do nothing" differs from "no preference", the vocabulary has a value for the first (`default_aggregation: none`, `default_time_granularity: auto`), and omission means the second.
- **Closed vocabularies** for values consumers act on, so an unknown value fails validation.

## Scope

| Part | Properties |
|------|------------|
| 1 ([#287](https://github.com/apache/ossie/pull/287)) | `display_name`; under `extended_metadata`: `group_labels`, `hidden`, `desired_direction`, `default_aggregation`, `default_time_granularity` |
| 2 (separate PR) | `display_format`, `default_sort`, `semantic_type`, `measurement`, `glossary_references`, localization rules |

The split follows review ([jbonofre](https://github.com/apache/ossie/pull/287#pullrequestreview-5939775500), [christianeu-db](https://github.com/apache/ossie/pull/287#pullrequestreview-5669663399)).

## Rationale

### The `extended_metadata` object

Review asked for the new properties to be grouped, separating properties that affect query semantics from those that do not, as the list grows ([thread](https://github.com/apache/ossie/pull/287#discussion_r4774337378)). The object is named `extended_metadata` rather than `presentation_metadata` because part 2 adds `measurement` and `semantic_type`, which describe meaning rather than presentation. What its properties share is that none changes query results.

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

## Review decisions

| Topic | Decision | Thread |
|-------|----------|--------|
| Split the PR | Part 1 is this set; part 2 follows separately | [jbonofre](https://github.com/apache/ossie/pull/287#pullrequestreview-5939775500), [christianeu-db](https://github.com/apache/ossie/pull/287#pullrequestreview-5669663399) |
| Group the new properties | Under `extended_metadata`, one object type each for fields and metrics; `display_name` stays at the top level | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4774337378) |
| `display_label` vs. `display_name` | `display_name` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390561486) |
| Enum or string | Enum; tables say `string (enum)` | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390576967) |
| Missing aggregations and granularity | Add `median`, `stddev`, `variance` and `auto` | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
| Two kinds of hidden | `hidden` is the UI case; removal is a separate core proposal | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4390635109) |
| Vendor prior art | In the PR description, not the specification | [christianeu-db](https://github.com/apache/ossie/pull/287#discussion_r4774195561) |
| Rationale in the repository | This document | [djwaldo](https://github.com/apache/ossie/pull/287#issuecomment-6966310073) |
