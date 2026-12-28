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

Wide table compliance tests
===========================

Compliance tests for the
[Wide Table Query Interface](../../core-spec/wide_table_semantics.md)
(Layer 3). Cases use one of the fixtures below. The `retail` data and its
expected results come from the examples of the specification: Section 1.3,
Section 5.2, Section 6.1, and Appendix B. Appendix B.3 gives no rows, so the
`stores` data is chosen for its cases, and their expected results follow from
it. The `history` data is also chosen for its cases.

The key words MUST, MUST NOT, SHOULD, SHOULD NOT, and MAY are to be
interpreted as described in BCP 14
([RFC 2119](https://www.rfc-editor.org/rfc/rfc2119),
[RFC 8174](https://www.rfc-editor.org/rfc/rfc8174)) when they appear in
uppercase.

Layout
------

| Path | Contents |
|------|----------|
| [`retail/retail.sql`](retail/retail.sql) | Schema and data: customers, orders, returns, visits, and tickets (Appendix B.1, B.2, B.4, B.5) |
| [`retail/retail_model.ossie.yaml`](retail/retail_model.ossie.yaml) | Ossie model over `retail.sql` |
| [`retail/retail_keys.ossie.yaml`](retail/retail_keys.ossie.yaml) | Orders and customers with computed relationship fields |
| [`stores/stores.sql`](stores/stores.sql) | Schema and data: store_sales, store_returns, item, date_dim, store, and customers (Appendix B.3; unmatched home rows) |
| [`stores/stores_model.ossie.yaml`](stores/stores_model.ossie.yaml) | Ossie model over `stores.sql` with one path from `store_sales` to `date_dim` |
| [`stores/stores_ambiguous_model.ossie.yaml`](stores/stores_ambiguous_model.ossie.yaml) | Same as `stores_model`, plus `store` to `date_dim` through `closing_date_id` |
| [`history/history.sql`](history/history.sql) | Schema and data: customers, with a row for each version, and orders (data that violates the declared cardinality) |
| [`history/history_model.ossie.yaml`](history/history_model.ossie.yaml) | Ossie model over `history.sql` |
| `<case>.ost` | A case, as a script for the [`ost`](../../ost/docs/ost.md) test runner |

Cases `a*` return rows. Cases `e*` raise an error. `e01` to `e19` follow the
order of the table in Section 8, without `e10`, and `e20` and `e21` test that
order. `e22` to `e25` use the `stores` data and follow the same order; `e24`
and `e25` cover `E_AMBIGUOUS_PATH` (Section 8, row 17). When the filter
is also unreachable, `e34` requires `E_UNSUPPORTED_FILTER_PATH` (row 16)
before the ambiguous path. `a22` and `e26` use the `retail` data and test
a `OneToMany` relationship (Section 4). `e27` covers
`E_DEFERRED_MULTIPLE_FILTERS` (Section 8, row 2), and `e28` tests its order.
`e32` covers a non-boolean filter (`E_INVALID_QUERY`, Section 3.4).
`a24` tests that an empty list of filters is the same as no filter
(Section 3.4). `a09`, `a25`, and `a26` test the column names of the SQL result
binding (Section 3.8.1): default names and aliases, and equal names within a
branch and across branches. `a27`, `a28`, and `e29` to `e31` test the JSON
result binding (Section 3.8.2): metrics of the same name, aliases and the
model's spelling, equal names from aliases and from an entry listed twice,
and an error of Section 8 before an error of the binding. `a29` to `a31` use
the `history` data and test data that violates the declared cardinality
(Section 4; Section 6, S2): with a dimension, with a filter, and with both.
[`a42`](a42_shared_null_key.ost) and [`a43`](a43_null_metric_value.ost)
distinguish NULL keys and NULL metric values from missing branch rows
(Section 5.5). In `a42`, both branches of `stores_model` have a row for
(NULL, C3), but only sales has one for (NULL, NULL). In `a43`,
`retail_model` reports NULL for a single visit and 0 for no visits.
`a32` and `a33` use the `stores` data and test a filter on a row whose join
found no match, or a NULL value (Section 3.4): a comparison removes the row,
and `IS DISTINCT FROM` keeps it.
`a34` repeats `a05` with expressions on both ends of the relationship
([Name Resolution](../../core-spec/spec.md#name-resolution)).
`a35` to `a38` test a relationship whose predicate is an `expression`
([Relationship Expression](../../core-spec/spec.md#relationship-expression)):
an equality with a condition, which leaves a home row unmatched and does not
remove it; a range join with no equality; a step from the `to` side; and a
step from a dataset that has no matching row (Section 5.4).

[`a44`](a44_filter_on_branch_home.ost) applies the same region filter to
both branches of `stores_model`: the sales branch joins `customers`, and
the other branch reads `customers` directly (Sections 3.4 and 5.4).

A case passes when an implementation loads the case's data and model,
submits its query, and either returns a result equal to the expected rows
(see "Comparing results") or raises the error with the expected code.

The cases cover the full behavior of the specification, and a conforming
implementation can support part of it. An implementation MAY decline a case
that returns rows by raising `E_UNSUPPORTED_QUERY` (Section 9). A declined
case is unsupported rather than failed. For example, an implementation whose
SQL engine cannot return equal column names can decline `a25` and `a26`. A
case that raises an error cannot be declined, because Section 8 gives its
error precedence. Any other outcome fails the case.

Fixtures
--------

A case loads its data with `connect` and its model with `modelFile`. Cases
`a35` to `a38` define their models in the script, with `modelInline`:

| Data | Model | Cases |
|------|-------|-------|
| [`retail/retail.sql`](retail/retail.sql) | [`retail/retail_model.ossie.yaml`](retail/retail_model.ossie.yaml) | `a01` to `a15`, `a22`, `a24` to `a28`, `a43`, `e01` to `e09`, `e11` to `e21`, `e26` to `e32` |
| [`retail/retail.sql`](retail/retail.sql) | [`retail/retail_keys.ossie.yaml`](retail/retail_keys.ossie.yaml) | `a34` |
| [`stores/stores.sql`](stores/stores.sql) | [`stores/stores_model.ossie.yaml`](stores/stores_model.ossie.yaml) | `a16` to `a20`, `a23`, `a32`, `a33`, `a42`, `e22`, `e23` |
| [`stores/stores.sql`](stores/stores.sql) | [`stores/stores_ambiguous_model.ossie.yaml`](stores/stores_ambiguous_model.ossie.yaml) | `a21`, `e24`, `e25`, `e34` |
| [`history/history.sql`](history/history.sql) | [`history/history_model.ossie.yaml`](history/history_model.ossie.yaml) | `a29` to `a31` |
| [`history/history.sql`](history/history.sql) | In the script | `a35` |
| [`../query/scott/scott.sql`](../query/scott/scott.sql) | In the script | `a36` |
| [`retail/retail.sql`](retail/retail.sql) | In the script | `a37` |
| [`stores/stores.sql`](stores/stores.sql) | In the script | `a38` |
| [`stores/stores.sql`](stores/stores.sql) | [`stores/stores_model.ossie.yaml`](stores/stores_model.ossie.yaml) | [`a44`](a44_filter_on_branch_home.ost) (filter on the branch home) |

The `retail` data matches Appendix B.1–B.2 and B.4–B.5: every order, return,
and visit matches a customer in `retail_model`. In `retail_keys`, the field
expressions leave two orders unmatched, one with a NULL key and one with a
non-NULL key.

`retail_model` declares `customers_to_visits` from `customers`, as
`OneToMany`, where Appendix B declares each relationship from the dataset with
the reference. A step crosses it from `visits` to `customers`, so the paths are
those of Appendix B.

The `stores` data matches Appendix B.3 without the closing-date relationship.
Sale SS4 has a NULL `customer_id`, and customer C3 has a NULL `region`, so a
`LEFT JOIN` places both amounts in the NULL region group (Section 5.4;
Section 6, S1). An `INNER JOIN` would drop SS4. Return SR3 has `item_id` I9,
which is not NULL but matches no item, so a `LEFT JOIN` places its amount in
the NULL brand group. A lowering that assumes every non-NULL key has a match
would drop SR3 but keep SS4; `a23` tests it.

`stores_ambiguous_model` adds `store` to `date_dim` through `closing_date_id`,
so `store_sales` has two paths to `date_dim`. Cases `e24` and `e25` use this
model; `a19` and `a20` are the same queries on `stores_model` and succeed.
`a21` also uses this model and succeeds: `E_AMBIGUOUS_PATH` applies only to
paths between datasets that the lowering joins.

In the other fixtures, every dataset that a step ends at has a primary key, so
the data satisfies the declared cardinality. In the `history` data it does not:
`customers` has a row for each version of a customer, and
`orders_to_customers` declares `ManyToOne`. Both rows of customer C1 are in
the same region and segment, so a join without de-duplication counts its orders
twice in one group. The rows of C2 differ, so its order counts in two regions.

Scripts
-------

Each case is a script, such as
[`a01_shared_dimension.ost`](a01_shared_dimension.ost). To run the scripts,
from the root of the repository:

```
uv run --project ost ost -d compliance compliance/wide_table
```

A script loads the case's data and model, and sets `doubleDigits` to 2, as the
scripts of [`../query/`](../query/README.md) do, so `162.5` in `a08` is
written `162.50`. A comment block describes the case: its title, the question
that the query asks in English, the rule under test and why the result has its
values, and the sections of the specification that define the result. For
rows 13, 14, and 16, Section 8 also requires the error to identify the
dimension or the filter, and a metric or the anchor that does not reach its
dataset; the comment names them.

The argument of `executeLower` is the query under test, in the JSON query
representation of Section 3.7. `executeLower` lowers the query to a Layer 2
query by Section 5, expands that query with the view expander of `ost`, and
executes the expansion. Its expected output is one of:

- For a case that returns rows, the lowering, between `{_|` and `|_}`, and
  the expected result: a table with a header of the column names of the SQL
  result binding (Section 3.8.1), and a line for each row. The lowering is not
  normative: Section 5 fixes the datasets, joins, filters, groupings, and
  metric evaluation of the lowering, not its SQL text, so another lowering can
  differ and still conform. Each component of a model-scoped metric is a
  measure of its home dataset with a name of its own, such as `c1` and `c2` in
  `a08`, so the lowering evaluates it with `AGG()` (Section 5.2). A comment at
  the start of the lowering defines each such measure.
- For a case that raises an error, `> error: `, the code from Section 8 that
  the engine MUST raise, and the message of the `ost` lowering. The case
  requires only the code.

Cases `a27`, `a28`, and `e29` to `e31` call `executeJson` instead. It runs
the query as `executeLower` does, and writes the result in the JSON result
binding (Section 3.8.2), with the rows sorted, or raises an error. `e29` and
`e30` expect `E_NAME_COLLISION`, an error of the binding rather than of
Section 8; `e31` expects the error of Section 8 that comes before it.

A case that `ost` cannot run yet is preceded by `skip`, with the URL of the
issue that tracks the gap. `ost` does not run it, and keeps its expected
output as written. A pull request that fixes the issue removes the `skip`, and
the script passes.

Result semantics
----------------

The rules of [`../query/README.md`](../query/README.md), "Result semantics",
apply. For example, `SUM` over no rows is NULL and `COUNT(*)` over no rows is
0, which gives the empty-input values of Section 5.2.

Comparing results
-----------------

Results are compared as in [`../query/README.md`](../query/README.md),
"Comparing results". Rows have no defined order (Section 3.6), and types are
not compared, so `350.00` from an implementation matches `350`. `ost` itself
is stricter: it compares the text of each cell, so a script that expects
`350.00` in `a05` fails.

- The header asserts the SQL result binding (Section 3.8.1). The number and
  order of the columns, and the rows, assert Section 3.6. An implementation
  with another result binding compares the columns by position only.
- In `a27` and `a28`, `columns` and the keys of each row assert the JSON
  result binding (Section 3.8.2). Rows are compared as above, in any order.
  `sql_name` is optional, so an implementation that omits it is compared on
  the other members, and one that returns the rows in another encoding is
  compared on `columns` and on the rows, as for the SQL result binding.
- A number is an exact numeric, unless its column is a metric that returns an
  approximate numeric. Among these cases only `revenue_per_customer` is one
  (`162.50` in `a08_model_metric_components`, and in `a09_aliases`), because its expression casts the
  numerator to DOUBLE.
- An empty cell is SQL NULL. An empty string is written `""`.
