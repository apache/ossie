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
additional semantic checks. It supports semantic models, ontology documents,
mapping documents, and deployment documents.

## Usage

Run from the repository root:

```sh
uv run validation/validate.py examples/minimal.yaml
uv run validation/validate.py examples/tpcds_semantic_model.yaml --report
uv run validation/validate.py examples/flights.yaml --schema ontology/ontology.json
uv run validation/validate.py examples/flights.mapping.yaml --schema ontology/mapping.json
uv run validation/validate.py examples/sales.dev.deployment.yaml --schema deployment/deployment.json
```

You can also run it directly with Python if `jsonschema`, `pyyaml`, and `sqlglot` are installed:

```sh
python validation/validate.py <file>
```

The script includes its dependencies in its PEP 723 header, so it can also be run without a project environment:

```sh
uv run --no-project validation/validate.py <file>
```

For a vendored checkout, install the Python SDK and use `OSSIE_SCHEMA` or `--schema` to
point the validator at the schema. The default is `core-spec/ossie-schema.json`; the
`--help` output has more information about this setup.

| Flag | Effect |
| --- | --- |
| `--help` | Show the usage line. |
| `--version` | Show the validator version. |
| `--schema <file>` | Use the specified schema instead of the default. |
| `--vendor <name>` | Use the registered validator for matching nonportable_extensions entries. Can be specified more than once. |
| `--report` | Print a portability report for each semantic model that passes schema validation. |
| `--` | Treat the remaining arguments as file names, including names starting with `-`. |

The validator checks all input files, even if one of them fails. It exits with status 0 when all files pass and 1 if validation fails or the arguments or schema are invalid. Warnings do not affect the exit status.

Vendor validators need to be installed in the environment where the script is run. For example:

```sh
uv run --with <package> validation/validate.py --vendor THOUGHTSPOT model.yaml
```

See [the examples README](../examples/README.md) for sample documents and
[the nonportable extensions spec](../extensions/nonportable_extensions.md) for the
payload rules.
