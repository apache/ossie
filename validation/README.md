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

# Ossie validator

`validate.py` validates an Ossie YAML or JSON document against the JSON schema and
additional semantic checks. It supports semantic models, ontology documents, and
mapping documents.

The validator reads `.json` files as JSON, including documents referenced by
mappings. For example, `1e-7` is a number and `"1e-7"` is a string. Other
files use the YAML loader. Both loaders reject duplicate keys and skip a
leading UTF-8 byte order mark.

## Usage

Run from the repository root:

```sh
uv run validation/validate.py examples/minimal.yaml
uv run validation/validate.py examples/tpcds_semantic_model.yaml --report
uv run validation/validate.py examples/flights.yaml --schema ontology/ontology.json
uv run validation/validate.py examples/flights.mapping.yaml --schema ontology/mapping.json
```

You can also run it directly with Python if `jsonschema`, `pyyaml`, and `sqlglot` are installed:

```sh
python validation/validate.py <file>
```

The script includes its dependencies in its PEP 723 header, so it can also be run without a project environment:

```sh
uv run --no-project validation/validate.py <file>
```

A checkout of this repository needs no other setup: the script finds the shared YAML loader
and `core-spec/ossie-schema.json` relative to itself. A copy of `validate.py` kept elsewhere
needs the Python SDK for the loader, and `--schema` or `OSSIE_SCHEMA` to point at a copy of
the schema. `--schema` takes precedence over `OSSIE_SCHEMA`. An `OSSIE_SCHEMA` that is set but
empty is an error, not a fallback to the default schema. With Python, install the SDK next to
the dependencies:

```sh
pip install jsonschema pyyaml sqlglot /path/to/ossie/python
python validate.py --schema /path/to/ossie-schema.json <file>
```

`uv run` gives the script its own environment, which does not see an SDK installed elsewhere,
so pass the SDK with `--with`:

```sh
uv run --with /path/to/ossie/python validate.py --schema /path/to/ossie-schema.json <file>
```

| Flag | Effect |
| --- | --- |
| `--help` | Show the usage line. |
| `--version` | Show the validator version, which is the version of the core specification. |
| `--schema <file>` | Use the specified schema instead of the default. An empty value, or one starting with `-`, is rejected with usage and exit code 1; pass a schema whose name starts with `-` as `./-name.json`. |
| `--ontology-file <path>` | Supply a local ontology for a mapping whose `ontology_ref` has no `iri`. |
| `--semantic-model-file <path>` | Supply a local semantic model for a mapping whose `semantic_model_ref` has no `iri`. |
| `--vendor <name>` | Use the registered validator for matching nonportable_extensions entries. Can be specified more than once. |
| `--warnings-as-errors` | Fail files that have validation warnings, including warnings from vendor validators. |
| `--report` | Print a portability report for each semantic model that passes schema validation. |
| `--` | Treat the remaining arguments as file names, including names starting with `-`. |

The validator checks all input files, even if one of them fails. It exits with status 0 when all files pass and 1 if validation fails or the arguments or schema are invalid. Warnings do not affect the exit status unless you pass `--warnings-as-errors`. The option preserves the warning messages and counts each affected file as failed.

This includes warnings about checks the validator could not perform. For
example, an ontology with `derived_by` or `requires` formulas or a mapping
with a referent expression the SQL parser cannot read can fail under
`--warnings-as-errors` even when the document is valid.

### Mapping references without an IRI

A catalog can export a mapping that identifies documents by name alone. For example,
a copy of `examples/flights.mapping.yaml` with the two `iri` entries removed has these references:

```yaml
ontology_ref:
  name: Flights
semantic_model_ref:
  name: Flights semantic model
```

To check that copy, saved as `mapping.yaml`, against the local documents without
editing the mapping, run:

```sh
uv run validation/validate.py mapping.yaml --schema ontology/mapping.json \
  --ontology-file examples/flights.ontology.yaml \
  --semantic-model-file examples/flights.semantic_model.yaml
```

Use either flag or both with one mapping. Relative file arguments start at the
working directory. A relative `iri` still starts at the mapping's directory.
The validator checks each supplied document's name and schema before using it
for the same cross-document checks as a local IRI. An unreadable file, a
repeated flag or a flag for a reference with an existing `iri` fails validation.
If a reference has neither an `iri` nor a supplied file, the validator still
warns and skips that part of the checks.

### Vendor validators

Vendor validators need to be installed in the environment where the script is run. For example:

```sh
uv run --with <package> validation/validate.py --vendor THOUGHTSPOT model.yaml
```

See [the examples README](../examples/README.md) for sample documents,
[the nonportable extensions spec](../extensions/nonportable_extensions.md) for the
payload rules, and [the vendor registry](../extensions/vendors.md#validating-a-vendors-payload) for how a vendor
validator is registered and called.
