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

# Vendor Extensions Catalog

Non-portable extensions attach platform-specific metadata to a model (see
[`core-spec/spec.md`](../core-spec/spec.md#non-portable-extensions)):

```yaml
nonportable_extensions:
  - vendor_name: string  # Free-form string identifying the vendor
    data: object         # Vendor-defined keys; values must be JSON
```

`vendor_name` is a free-form string and `data` is a structured object that Ossie
carries but does not interpret. The core schema does not describe keys under
`data`. Vendor schemas live outside core-spec. For the precise extensions a given
vendor emits and consumes, see the
[apache/ossie-converters](https://github.com/apache/ossie-converters) repository.
This is a registry of `vendor_name` tokens the community uses (see
[`README.md`](README.md) for how these lists are used).

Each token identifies one vendor or tool. The registry has no shared,
cross-vendor token. Metadata that more than one vendor needs belongs in the
core specification, where it has defined semantics, and not in an extension
payload. Behavior defined only in `data` is non-portable.

Quoted and unquoted values under `data` are shown in
[`nonportable_extensions.md`](nonportable_extensions.md).

## Validating a vendor's payload

`validation/validate.py` does not interpret `data` unless a vendor is named. With
`--vendor THOUGHTSPOT` it hands the `data` object of every `THOUGHTSPOT` entry in
a semantic model, in a mapping document, or in a semantic model embedded under
the `ontology_mappings` of an ontology document to the validator the vendor's own
package registers under the entry point group `ossie.vendor_validators`, with the
token from the table below as the entry point name. The validator is a callable
`check(payload, site)`: `payload` is a copy of the `data` object, and `site` has
`kind` (one of `model`, `dataset`, `field`, `metric`, `relationship`, `mapping`),
`name` (for `model` and `mapping`, the name of the semantic model or the mapping
document), and `dataset` (the owning dataset of a field or a dataset-scoped
metric, otherwise `None`). Read these by attribute.

A site does not identify one entry. It does not say which `ontology_mappings`
item an embedded semantic model comes from, so entries in two embedded models can
have equal sites, and so do two entries of one vendor on the same object.

`site.node` is a copy of the object the entry sits on: the field, the metric,
the dataset, the relationship, or, for `model` and `mapping`, the whole semantic
model or mapping document. For an embedded semantic model it is that model, not
the ontology document. The copy carries no `nonportable_extensions` where the
schema places them, on the object or on the datasets, fields, metrics and
relationships nested in it, so the entries of other vendors and the validator's
own other entries are not in it. Unlike `payload`, it can hold values JSON does
not have, such as a date under `ai_context`.

The validator returns the findings to report, a single finding, or `None` for
none. Returned on its own, `""` or `{}` is none as well. A finding is a message
string, which is an error, or a dict with a `message` string and an optional
`severity`, `error` (the default) or `warning`:

```python
def check(payload, site):
    if site.kind == "dataset":
        source = site.node["source"]
        if payload.get("source", source) != source:
            return {"message": "written for another source", "severity": "warning"}
```

The script prefixes an error with the vendor and the site (`[Vendor THOUGHTSPOT]
Field 'orders.amount' in model 'sales': ...`). A warning is printed as `[Vendor
THOUGHTSPOT] Warning: Field 'orders.amount' in model 'sales': ...` and does not
fail the file. For an embedded semantic model the site is preceded by its place
in the ontology document (`[Vendor THOUGHTSPOT] ontology_mappings -> 0 ->
semantic_model: Field 'orders.amount' in model 'sales': ...`). A dict with
another key, another `severity`, or no `message` string is reported as an error
that names the problem. So is a message that is empty or only whitespace, and a
finding that is neither a string nor a dict.

A list or a tuple is always read as several findings, so a returned `("stale",
"warning")` is two messages. Each item is a finding, so `""` or `{}` among
them is not skipped and is reported as an error. A validator that raises, or
exits, is reported as an error, with the traceback on stderr, and so is a
finding that raises when it is read, in place of the other findings of that
call.

Vendor checks run on a document that passed the schema and the other checks.
Only the entries of the file being validated are handed over, not those of a
document it references, and entries of other vendors are not handed over at
all. The package has to be installed where the script runs; for a uv run that
is:

```sh
uv run --with <package> validation/validate.py --vendor THOUGHTSPOT model.yaml
```

## Known vendors

Rows are sorted alphabetically by token. Keep new rows in order.

| Vendor | Description |
|--------|-------------|
| `ATACCAMA` | Ataccama-specific attributes |
| `CARTO` | CARTO-specific attributes |
| `DATABRICKS` | Databricks-specific attributes |
| `DBT` | dbt-specific attributes |
| `DRIZZLE_CUBE` | drizzle-cube-specific attributes |
| `ELASTICORE` | ElastiCORE-specific attributes |
| `GASP` | GASP Standard-specific attributes (SaaS metrics) |
| `GOODDATA` | GoodData-specific attributes |
| `HEX` | Hex-specific attributes |
| `HONEYDEW` | Honeydew-specific attributes |
| `OMNI` | Omni-specific attributes |
| `POWER_BI` | Microsoft Power BI-specific attributes |
| `PRECISELY` | Precisely-specific attributes |
| `QLIK` | Qlik-specific attributes |
| `RILL` | Rill-specific attributes (formats, time series and grain settings, measure and dimension options, rollups; versioned by a `_v` key in `data`) |
| `SALESFORCE` | Salesforce/Tableau-specific attributes |
| `SEMANTIDO` | Semantido-specific attributes |
| `SIGMA` | Sigma Computing-specific attributes |
| `SNOWFLAKE` | Snowflake-specific attributes |
| `THOUGHTSPOT` | ThoughtSpot-specific attributes |
| `WISDOM` | WisdomAI-specific attributes |
