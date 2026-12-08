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

# Significant specification changes

This is a **curated history of merged changes** that affect the format,
interpretation, or implementation of Ossie specifications. It complements the
[core specification's version history](../core-spec/spec.md#version-history):
that section records versions, while this page links individual decisions to
their motivation and downstream impact. The source specifications and schemas,
not this summary, define the normative behavior.

The current development version is **`0.3.0.dev0`, which is unreleased and mutable**.
Earlier entries were merged under the former `0.2.0.dev0` development label;
[#691](https://github.com/apache/ossie/pull/691) renamed the in-development version.
There will be no `0.2.0` release.
They are not evidence of a published release or a completed migration in every
converter. Refer to the linked pull requests for review discussions, and check
the [current core specification](../core-spec/spec.md) and
[ontology specification](../ontology/ontology.md) before implementing.

## `0.3.0.dev0` development history (unreleased)

| Merged (UTC) | Area / source | Change and rationale | Impact on producers and consumers |
| --- | --- | --- | --- |
| 2026-09-15 | Core [#397](https://github.com/apache/ossie/pull/397) | **Drop root-level `dialects` and `vendors`.** The two arrays had been added to the schema root to mirror the Python model, but the specification never defined them and no validator or consumer read them. | **Breaking within the unreleased schema.** The document root does not allow additional properties, so documents that declare root-level `dialects` or `vendors` no longer validate; remove both keys. Per-expression `dialects` entries and `custom_extensions` are unchanged. |
| 2026-09-16 | Core [#383](https://github.com/apache/ossie/pull/383) | **One model per document.** Model properties moved to the document root to remove the wrapper and make the exchange unit unambiguous. | **Breaking within the unreleased schema.** Unwrap a single `semantic_model`; split a multi-model wrapper into separate documents. Old wrapped documents do not validate against the new root. See [migration guidance](../core-spec/spec.md#migrating-earlier-document-shapes). |
| 2026-09-22 | Core [#439](https://github.com/apache/ossie/pull/439) | **Register `OSSIE_SQL_2026` as a portable expression dialect.** Its existing language definition could not be used in documents while the dialect token was absent from schema validation. | Additive at merge time; no change to the default dialect. This initially used `expression.dialects`; the later [#617](https://github.com/apache/ossie/pull/617) adds the preferred `expression.sql` form. |
| 2026-09-27 | Ontology [#400](https://github.com/apache/ossie/pull/400) | **Rename the ontology `uri` property to `iri`.** The optional global identifier on concepts and relationships is an IRI (RFC 3987), so the property name, the `prefixes` format, and the descriptions now say so. | **Breaking within the unreleased schema.** Concepts and relationships do not allow additional properties, so documents that still use `uri` no longer validate; rename it to `iri`. See [global identifiers](../ontology/ontology.md#global-identifiers). |
| 2026-10-04 | Ontology [#458](https://github.com/apache/ossie/pull/458) | **Separate ontology, model, and mapping documents.** Independent references allow an ontology and a semantic model to be reused without embedding copies of either. | Mapping authors can use standalone documents validated by `ontology/mapping.json` and references to one ontology and one model. The older embedded `ontology_mappings` form remains accepted but is deprecated; importers should support the standalone form. |
| 2026-10-13 | Expression language [#577](https://github.com/apache/ossie/pull/577) | **Explicit `NULLS FIRST` / `NULLS LAST` in window `ORDER BY`.** Engine defaults differ, so explicit ordering is needed for portable window results. | Expression parsers and SQL translators should accept and preserve the new clause. The placement when the clause is omitted was set later by [#587](https://github.com/apache/ossie/pull/587). |
| 2026-10-19 | Relational interface [#354](https://github.com/apache/ossie/pull/354) | **Layer 2 Relational Query Interface added.** It describes querying model measures through SQL relations and `MEASURE()` with correct aggregation semantics. | Additive specification document, not a new core JSON/YAML field. Query-engine implementers can adopt the interface; schema-only consumers need no migration. See [relational semantics](../core-spec/relational_semantics.md). |
| 2026-10-22 | Core [#591](https://github.com/apache/ossie/pull/591) | **Dataset-scoped metrics.** Metrics can live with the dataset they describe instead of all metrics living at the model root. | Additive optional `datasets[].metrics`. A dataset metric references its own dataset's declared fields by unqualified name; model-scoped metric expressions use qualified `dataset.field` names. The later [#633](https://github.com/apache/ossie/pull/633) also lets dataset metrics reference source columns as `source.column`. Consumers must account for both scopes when reading metrics. |
| 2026-10-22 | Core [#486](https://github.com/apache/ossie/pull/486) | **Name resolution for fields, keys, relationships, and metrics.** The specification did not say whether these names meant dataset fields or source columns, and converters disagreed. Following the dev@ discussion, it now mirrors SQL views: field expressions read source columns, and the constructs above a dataset read its fields. | **Breaking.** `primary_key`, `unique_keys`, relationship `from_columns`/`to_columns`, and metric expressions refer to dataset fields, not source columns, and model-scoped metric expressions must use qualified `dataset.field` references. A dataset that declares no fields exposes nothing to keys, relationships, or model-scoped metrics. Converters that read these names as warehouse columns must resolve them as fields; SQL generators replace each field reference with the field's expression. See [name resolution](../core-spec/spec.md#name-resolution). |
| 2026-10-26 | Core [#617](https://github.com/apache/ossie/pull/617) | **Portable `expression.sql` and open vendor dialect tokens.** The Ossie-defined portable expression becomes primary, while vendor-specific dialects stay opaque and extensible. | Existing `expression.dialects` remains accepted; writers should prefer `expression.sql` for portable SQL, and readers must give it precedence over a duplicate `OSSIE_SQL_2026` dialect entry. Dialect names are no longer a closed enum; consumers must tolerate unknown values. |
| 2026-11-01 | Ontology [#668](https://github.com/apache/ossie/pull/668) | **Non-empty ontology identifiers.** Validation now rejects empty names, IRIs, references, and mapping SQL expressions, matching existing restrictions elsewhere. | Authors should supply non-empty values for identifying strings. Some malformed documents that previously passed schema validation now fail earlier, with schema-layer errors. |
| 2026-11-03 | Core [#633](https://github.com/apache/ossie/pull/633) | **Dataset metrics can reference source columns.** A dataset-scoped metric can aggregate a column of its own `source` directly, written `source.column`. The qualifier is required so that a reference cannot change meaning when a field is added later. | Additive. In `datasets[].metrics`, `source.column` names a column of the dataset's `source`; the qualifier is case-insensitive, and `source.amount` means the source column even when the dataset declares a field `amount`. Unqualified names must still be declared fields. If a dataset declares a field named `source`, its metrics cannot reference source columns. Model-scoped metrics, keys, and relationships still refer to fields only. See [metric scoping](../core-spec/spec.md#metric-scoping). |
| 2026-11-04 | Wide table interface [#653](https://github.com/apache/ossie/pull/653) | **Layer 3 Wide Table Query Interface added.** A query names dimensions, metrics, and an optional filter; the engine chooses the joins and lowers the query to Layer 2, keeping guarantees such as preserving fact rows and avoiding fan-out double counting. | Additive specification document, not a new core JSON/YAML field. Query-engine implementers can adopt the interface; schema-only consumers need no migration. See [wide table semantics](../core-spec/wide_table_semantics.md). |
| 2026-11-05 | Expression language [#587](https://github.com/apache/ossie/pull/587) | **Default NULL placement in window `ORDER BY`.** When `NULLS FIRST` or `NULLS LAST` is omitted, NULL sorts as the largest value: last for `ASC`, first for `DESC`. Engine defaults differ, so portable window results need one defined placement. | Implementations must produce this order whatever the engine's native default: emit the clause where the engine supports it, or a leading `CASE` sort key on MySQL and SQL Server. Converters from native SQL must add the clause where the native placement differs. Only Oracle, PostgreSQL, Redshift, and Snowflake share this default natively. See [window ORDER BY NULL placement](../core-spec/expression_language.md#window-order-by-null-placement). |
| 2026-11-09 | Core / Ontology [#691](https://github.com/apache/ossie/pull/691) | **Move the in-development version to `0.3.0.dev0`.** The next planned release is `0.3.0-incubating`; no `0.2.0` release is planned. | **Breaking for development documents.** Version constants in the current schemas reject `0.2.0.dev0`; producers must declare `0.3.0.dev0` and coordinate schema/package/converter versions. This is a development-version change, not a release announcement. |
| 2026-11-10 | Core [#522](https://github.com/apache/ossie/pull/522) | **Object `nonportable_extensions` data.** Vendor extension payloads become objects, and the field is renamed from `custom_extensions` so portable core semantics stay separate from vendor state. The core schema does not describe keys under `data`. | **Breaking within unreleased `0.3.0.dev0`.** Rename the field to `nonportable_extensions` and write `data` as an object, not a JSON string. The old name does not validate. Quote scalars under `data` that YAML may read as a boolean, number, or date. See [nonportable extensions](../extensions/nonportable_extensions.md). |
| 2026-11-12 | Expression language [#687](https://github.com/apache/ossie/pull/687) | **`ROUND` ties and true division in `OSSIE_SQL_2026`.** `ROUND` rounds half away from zero, and `/` is true division also for two integers, because engines differ on both and the same portable metric returned different numbers ([#643](https://github.com/apache/ossie/issues/643); [dev@ lazy consensus](https://lists.apache.org/thread/c1hy8vw7fqcp2y2hhxzj582516wqkoq6)). | Engines and converters with half-to-even `ROUND` or integer division emit the equivalent expressions the Numeric Semantics section gives; exact where `DECIMAL` arithmetic stays `DECIMAL`, best effort for exact ties of binary floating-point values. Documents need no change. |
| 2026-11-13 | Core / Expression language [#703](https://github.com/apache/ossie/pull/703) | **`AGG(dataset.metric)` in model-scoped metrics.** A model-scoped metric can evaluate a dataset-scoped metric, so a model reuses the metric instead of repeating its definition. | Additive. The argument is a single `dataset.metric` reference, and the call takes no `FILTER (WHERE ...)` clause. A model-scoped metric cannot refer to a metric in any other way. Consumers that read model-scoped metrics must resolve `AGG(dataset.metric)`. Existing documents need no change. |
| 2026-11-13 | Core / Ontology [#705](https://github.com/apache/ossie/pull/705) | **A key, and an ontology list of names or expressions, names each thing once.** A key is the set of fields it names, and a supertype, identifying relationship, constraint or verbalization pattern given twice says nothing the first already said. | **Validation becomes stricter.** `primary_key` and each `unique_keys` definition reject a repeated field, as do the ontology's `extends`, `identify_by` and `verbalizes` lists and `requires` and `derived_by` wherever they appear. Field names resolve case-insensitively, so `[email, EMAIL]` repeats one field; that case is reported by the validator rather than the schema. Remove the duplicate entry; a document that had one declared less than it appeared to. A `unique_keys` definition that restates another remains valid and is reported as a warning. |
| 2026-11-20 | Core / Expression language [#726](https://github.com/apache/ossie/pull/726) | **`AGG(source.measure)` in dataset-scoped metrics.** When a dataset's `source` is a measure relation, a dataset-scoped metric can compose a source measure into its expression, so a model reuses the measure instead of repeating its definition. The measure keeps the rows that it aggregates and their row identity, and is evaluated when a consuming query evaluates the metric. A `source` is a measure relation only if every query reads one multiset of rows, can group and filter every measure by every other column, and can join the `source` with no duplication in a measure. | Additive. Document validation checks only the form of each `AGG` call. A consumer that generates SQL against a dataset's `source` must reject a metric or field that refers to a source measure outside `AGG`, and a metric that calls `AGG` on a column that is not a measure of the `source`. It must not replace `AGG` with an ordinary aggregate, and may reject a `source` that it does not support. Existing documents need no change. |
| 2026-11-26 | Expression language / Relational interface [#774](https://github.com/apache/ossie/pull/774) | **Reserve `METRIC()` for metric definition.** Layer 2 defines a measure with `METRIC(<aggregate expression>) AS name`, the counterpart of `AGG()`, in place of the earlier `TO MEASURE` proposal: the parentheses delimit the measure's expression, and `METRIC`/`AGG` form a definition and evaluation pair. | `OSSIE_SQL_2026` expressions must not call `METRIC`. Dataset-scoped metric expressions are unchanged: the `metrics` declaration defines the measure, so `SUM(amount)` needs no `METRIC()` wrapper. See [metric definition](../core-spec/expression_language.md#metric-definition-metric-reserved). |
| 2026-11-30 | Core / Wide table interface [#794](https://github.com/apache/ossie/pull/794) | **Explicit relationship `cardinality`.** A relationship may declare `ManyToOne`, `OneToMany`, or `OneToOne`, so converters can keep a source tool's cardinality ([dev@ discussion](https://lists.apache.org/thread/1kggjhy5tjqjyvlf6rsvs9ygxt6x9zkr)). Layer 3 paths follow every step that does not increase granularity. | Additive: absent means `ManyToOne`, so existing documents keep their meaning and their Layer 3 results. Consumers that assume that `from` is the many side must read `cardinality`. Layer 2 semantics are unchanged. See [cardinality](../core-spec/spec.md#cardinality). |
| 2026-12-01 | Core [#817](https://github.com/apache/ossie/pull/817) | **`expression.dialects` is renamed to `nonportable_dialects`.** `OSSIE_SQL_2026`, written in the top-level `sql`, is the only expression language this specification defines; every other dialect is opaque and implementations MAY ignore it. The key now says so, as `nonportable_extensions` does since [#522](https://github.com/apache/ossie/pull/522); [dev@ lazy consensus](https://lists.apache.org/thread/h0fot53f9df1v3x4rk1sgs3njwn302s0)). | **Breaking within unreleased `0.3.0.dev0`.** Rename the key `dialects` to `nonportable_dialects` in every expression; the old name is not accepted and there is no alias. Nothing else changes: the entries, the rule that at least one of `sql` or the list is present, and the rule that `sql` is authoritative over an `OSSIE_SQL_2026` entry are the same. The Python model field `OssieExpression.dialects` is renamed with it. Converters rename the key they read and write. |
| 2026-12-03 | Core [#287](https://github.com/apache/ossie/pull/287) | **Display names and extended metadata on fields and metrics (extended metadata, part 1).** Models had no portable place for presentation conventions. Fields and metrics gain optional `display_name` and an `extended_metadata` object holding `group_labels` and `hidden`, plus `desired_direction` on metrics and `default_aggregation` and `default_time_granularity` on fields. See [Extended Metadata](../core-spec/extended_metadata.md). | Additive; existing documents need no change. The properties do not change query results. Unknown enum values, and a property on the wrong kind of object, fail validation. `hidden` is not access control. See [extended metadata](../core-spec/spec.md#extended-metadata). |
| 2026-12-04 | Ontology [#823](https://github.com/apache/ossie/pull/823) | **At most one mapping document per semantic model and ontology.** The specification did not say whether two mapping documents may reference the same ontology and the same semantic model, so a consumer could get two conflicting answers for where a concept lives in one model ([#819](https://github.com/apache/ossie/issues/819)). | Every document that validated before still validates. The rule spans documents, so per-document validation does not check it; a catalog that resolves documents by `name` should reject a second mapping document for the same pair. Producers that wrote several documents for one pair merge them into one. Consumers can assume a single mapping per pair. |
| 2026-12-06 | Expression language [#848](https://github.com/apache/ossie/pull/848) | **`DAYOFWEEK` is the ISO 8601 day number in `OSSIE_SQL_2026`.** The `DAYOFWEEK` part of `EXTRACT` and `DATE_PART` returns 1 for Monday to 7 for Sunday, independent of any session setting, because the specification gave no numbering, engines used three, and the same portable expression selected different days ([dev@ lazy consensus](https://lists.apache.org/thread/y5yzky8gyymtjg7tmb46sg5jswqh11ct)). | Engines and converters whose day-of-week numbering differs, or follows a session setting, emit an equivalent expression that returns the ISO number. A document written for a Sunday-first engine can change meaning. |
| 2026-12-07 | Expression language [#816](https://github.com/apache/ossie/pull/816) | **`DATEDIFF` counts boundaries crossed in `OSSIE_SQL_2026`.** `DATEDIFF(part, start, end)` counts the `part` boundaries between the two values, the reading of engines such as Snowflake, because engines differed and the same portable metric returned different numbers (31 December to 1 January is 1 month or 0; [#743](https://github.com/apache/ossie/issues/743); [dev@ lazy consensus](https://lists.apache.org/thread/mq29nh7404zmgqg9ftnq7l9qnss7162x)). | Engines and converters whose `DATEDIFF` counts whole units elapsed emit the equivalent in [extensions/function_mappings.md](../extensions/function_mappings.md#date-difference-equivalents) (the same function over `DATE_TRUNC`-ed values). `DATEDIFF(day, ...)` over `DATE` values is unchanged. Documents need no change. |
| (on merge) | Core [#880](https://github.com/apache/ossie/pull/880) | **Extended metadata, part 2: format, semantic type, measurement, sorting and glossary references.** Completes the [Extended Metadata](../core-spec/extended_metadata.md) proposal begun in #287. `extended_metadata` gains `display_format`, `semantic_type`, `measurement`, `default_sort` and `glossary_references` on fields and metrics, and `sort_by` on fields. | Additive; existing documents need no change. The properties do not change query results. Validation rejects a `sort_by` that does not name another field of the same dataset or that forms a cycle, a repeated `sort_by` value, and a per-row unit field that does not exist, and warns when `monetary` is paired with a `quantity_kind` other than `currency`. See [extended metadata](../core-spec/spec.md#extended-metadata). |

## Semi-automated discovery and upkeep

The rows above are **curated highlights**, not an exhaustive release log. For
the live stream of all merged work, use the
[GitHub merged-PR list](https://github.com/apache/ossie/pulls?q=is%3Apr+is%3Amerged);
the most recent merge may not be reflected here immediately.

To reduce drift, maintainers can run an **offline, standard-library-only**
audit from a repository checkout:

```bash
python scripts/audit-spec-changes.py --since 2026-09-01
```

The audit examines the commits reachable from `--git-ref` (default `HEAD`)
that touch `core-spec/` or `ontology/` since the `--since` date (UTC),
recognizes squash subjects ending in `(#123)` and `Merge pull request #123`
subjects, and lists those
**not yet represented** in this history. It is advisory, not a release gate:
editorial PRs may be intentionally omitted, and commits without PR numbers
cannot be discovered automatically. Reviewers decide which changes materially
affect interoperability, rather than inferring migration advice from code.
A branch only sees the `main` commits it contains, so run the audit on a branch
that is up to date with `main`, or pass the upstream branch, for example
`--git-ref origin/main`.
For a significant specification PR, add its history entry **in the same PR**
or explain why no entry is warranted in the PR checklist.

## Keeping this history useful

For future **merged** specification changes that materially affect adopters,
add an entry that records:

1. The merge date, affected specification area, and source PR (with relevant
   mailing-list decision linked from the PR when applicable).
2. The rationale for the change, not just the file or field that changed.
3. Whether existing documents become invalid, a construct is deprecated,
   validation becomes stricter, or a new capability is optional.
4. Concrete migration or consumer actions, or an explicit statement that none
   is required.

Keep unreleased changes under their development version; move or annotate them
when the release is actually published. Documentation-only clarifications with
no behavioral impact need not be listed. This is a selected impact history, not
a substitute for the [Git commit log](https://github.com/apache/ossie/commits/main/)
or the release process.
