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

# Portability measurement ladder (M0-M8)

A small set of portable fixtures, and a grader, for measuring how faithfully a
model survives a round-trip through each converter. This is
apache/ossie-converters#24 (measurements for model portability across
converters; formerly #576 here). The fixtures are the inputs; `grader/` scores
each returned document against its input, element by element, into the outcome
vocabulary in `manifest.yaml`. A thin runner that drives
the converters (modelled on `cube/tools/interop_matrix.py` in apache/ossie-converters)
turns the whole thing into one command; the grader is written to sit behind it.

## What is here

Each rung adds exactly one capability on top of the one below it, so a
difference in a converter's output localizes to a single construct:

| Rung | Capability added | Construct |
|------|------------------|-----------|
| M0 | baseline | one dataset, one field, one `SUM` metric |
| M1 | a scalar field, no aggregation | `amount * 1.1` calculated column |
| M2 | the core aggregate set | `SUM`, `COUNT`, `COUNT(DISTINCT)`, `AVG`, `MIN`, `MAX` |
| M3 | a filtered aggregate | `SUM(CASE WHEN ... THEN x END)` (no `ELSE`, so it equals the `FILTER` form), and the same with `FILTER (WHERE ...)` |
| M4 | a cross-dataset metric | two datasets, a relationship, a model-scoped metric across the join |
| M5 | metric composition | a model-scoped metric built from two others, with their expressions inlined (primary) or through `AGG(dataset.metric)` over dataset-scoped base metrics (`OSSIE_SQL_2026`) |
| M6 | date and time scalars | `YEAR`, `DATE_TRUNC`, `DATEDIFF(part, start, end)` |
| M7 | window functions with an `ORDER BY` | `LAG`, a running `SUM` with a `ROWS` frame, `RANK() OVER (ORDER BY ... DESC)` on the default NULL placement (in `OSSIE_SQL_2026`, the dialect that defines it) |
| M8 | ratio-to-total | `x / SUM(x) OVER ()` and `x / SUM(x) OVER (PARTITION BY ...)` |
| S1 | source-defined sentinel rules | `CASE WHEN x = '<initial>' THEN NULL ...` for SAP-style initial values (#401): the rule is graded, the sentinel is not declared |

`manifest.yaml` lists the fixtures, the element each rung exercises, and the
per-element outcome vocabulary the grader assigns (PORTABLE / TAG_PRESERVED,
REWRITTEN, SURVIVED-vendor-only, PLACEHOLDER, ADDED, RELABELED,
DROPPED-diagnosed, DROPPED-silent, REJECTED). `grader/grade.py` implements it
and `grader/test_grade.py` has one test per outcome plus an identity check that
grades the real fixtures all-PORTABLE. See `grader/README.md`.

S rungs are source-shape rungs: constructs that test how a source's data
conventions survive a round trip, independent of the expression ladder. S1
adds no expression capability: it reuses M3-class `CASE` forms to carry a
source convention the spec cannot yet declare (#401), and a declared-sentinel
rung would supersede it.

## Design rules

- **Portable form only.** Every fixture is authored in the top-level `sql`
  (`OSSIE_SQL_2026`), the only portable form; every `nonportable_dialects` entry,
  `ANSI_SQL` included, is opaque (#870). A vendor-tagged input would only exercise one
  converter, which defeats a cross-converter measurement.
- **Qualified reference form is primary.** Where a metric references a dataset
  field, the qualified `dataset.field` form is the primary fixture and the bare
  form is a sibling variant, pending the name-resolution decisions in #486 and
  #343.
- **Conformance is a floor, not the measurement.** Every fixture passes
  `validation/validate.py` on current `main`. Fidelity is what the grader
  measures on top of that.

## Scope and placement

The fixtures measure the specification rather than any one converter, so they
live in this repository; the fixtures are self-contained and the manifest paths
are relative.
