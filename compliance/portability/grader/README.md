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

# Portability fidelity grader

`grade.py` is the scoring half of apache/ossie-converters#24 (formerly #576).
Conformance (`validate.py` passing) is a floor and says nothing about whether a
model survived a converter round-trip; this grader is the fidelity half.

It does not drive the converters. It takes the input document and the document a
converter returned, and diffs them element by element into the outcome vocabulary
in `../manifest.yaml`. A thin runner (modelled on `cube/tools/interop_matrix.py` in
apache/ossie-converters) drives each converter and feeds the
grader, so the measurement table becomes one command.

Elements are metrics and field expressions. A model-scoped metric is keyed by its
name, a dataset-scoped metric (`datasets[].metrics`) and a field by `dataset.name`,
the way the spec references them. A metric a converter moves between the two scopes
with the same expression is graded REWRITTEN (identity not preserved), not PORTABLE.

## Usage

```
python grade.py --input model.ossie.yaml --returned returned.ossie.yaml \
    --converter dbt [--diagnostics warnings.txt] [--json]
```

## Outcomes

PORTABLE (with a TAG_PRESERVED sub-flag), REWRITTEN, SURVIVED_VENDOR_ONLY,
PLACEHOLDER, ADDED, RELABELED, DROPPED_DIAGNOSED, DROPPED_SILENT, REJECTED.

## Design

- **Standard library for the diff.** `sqlglot` (already used by the converters
  and `validate.py`) is used when available to compare normalized expression
  trees, so a REWRITTEN that is only a requalify, an unquote or a reorder is
  marked cosmetic, while one it cannot prove equivalent is flagged for review.
  Without `sqlglot` the grader still runs and marks every rewrite as needing
  review.
- **A qualifier is checked against the model.** Before trees are compared, each
  column is resolved to the dataset it names: a bare name in a field expression
  or dataset-scoped metric is the element's own dataset, elsewhere it is the one
  dataset that declares it. A requalify that names the same dataset is cosmetic;
  one that names another dataset (`customers.amount` for `sales.amount`) needs
  review. The argument of `AGG(dataset.metric)` is resolved the same way against
  the dataset-scoped metrics, so `AGG(orders.total_amount)` for
  `AGG(sales.total_amount)` needs review too.
- **Textual by default, semantic where it can be.** PORTABLE means the converter
  returned the authored top-level `sql` as `sql`, with the same expression
  (modulo cosmetic whitespace). The `sql` form is the only portable one: every
  entry in `nonportable_dialects`, `ANSI_SQL` and `OSSIE_SQL_2026` included, is
  opaque like any other dialect (#870), so the same text returned only as such an
  entry is RELABELED, and an entry that comes back unchanged survives in a vendor
  dialect only (SURVIVED_VENDOR_ONLY). A returned `sql` whose text differs from the
  authored one is REWRITTEN. True semantic equivalence of SQL is undecidable in general, so
  the grader auto-clears only the changes a normalized tree proves equal and
  leaves the rest for a human.
- **NULL placement in a window `ORDER BY` follows the authored tag.** sqlglot's
  base dialect sorts NULL as the smallest value, the opposite of the
  `OSSIE_SQL_2026` default (#587). A top-level `sql` is compared
  with NULL as the largest value, so making the default explicit (`DESC NULLS
  FIRST`) is cosmetic and flipping it (`DESC NULLS LAST`) needs review. An
  `ANSI_SQL` expression leaves the default to the engine, so an omitted and an
  explicit placement are only cosmetic when they agree under both orderings (the
  tree comparison keeps this rule, although an `ANSI_SQL` entry is no longer graded
  as portable).
- **REJECTED means no document came back.** A valid document with no elements is a
  return, so each element is DROPPED (diagnosed or silent).
- **Identity beyond name.** A dropped input element and an added output element
  that carry an equivalent expression are paired as one element whose identity
  (name) was not preserved, rather than scored as a drop plus an unrelated add.
- **Diagnosed vs silent, and PLACEHOLDER, need the converter's warnings.** Pass
  them with `--diagnostics`.

## Tests

`test_grade.py` has one test per outcome plus an identity check that runs the real
M0-M8 fixtures through a no-op converter and asserts every element grades
PORTABLE. Two manifest checks assert that every element the manifest names is found
by kind and name in each variant, and that each primary variant uses the rung's primary
reference form. Run with `PYTHONPATH=. pytest test_grade.py`.
