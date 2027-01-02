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

# Apache Ossie Python Package

The Apache Ossie Python package provides Pydantic v2 models for the Apache Ossie semantic model specification. It is the shared foundation used by Apache Ossie converters to parse, construct, validate, and serialize Ossie documents from Python application.

Each `OssieSemanticModel` is one semantic model: `name`, `datasets`, `relationships`,
and `metrics` sit at the root alongside `version`.
Construct documents with `OssieSemanticModel(name="sales", datasets=[...])` and access
their datasets as `document.datasets`. JSON and YAML serialization use the same
flat shape, with `version` serialized first when included. The former
`semantic_model` wrapper is rejected. Unwrap old
single-model documents and split multi-model documents into separate files,
preserving model contents and setting `version` in each file before loading them.

A dataset `source` is a string or an `OssieTableSource`. A string keeps its
consumer-specific meaning, a table reference or a query.
`OssieTableSource.identifier` is an ordered list of name parts, outermost first.

The same `OssieSemanticModel`, `version` included, is embedded in ontology maps.
Earlier releases used `OssieDocument` for semantic models; that role now belongs to
`OssieSemanticModel`, so replace `OssieDocument(...)` and
`OssieDocument.from_ossie_yaml(...)` with their `OssieSemanticModel` equivalents.

Load serialized documents with `OssieSemanticModel.from_ossie_yaml(text)` or
`OssieSemanticModel.from_ossie_json(text)`. Both reject duplicate mapping keys,
including keys in nested objects, so an earlier value is not silently lost.
The YAML loader preserves aliases, repeated merge directives and explicit
overrides of merged keys.

In a document, write the relationship key as `from`: `from_ossie_yaml()` and
`from_ossie_json()` reject the Python name `from_dataset`, and so does the schema.
Constructors, `model_validate()` and `model_validate_json()` accept either name.
Output written with `by_alias=False` uses `from_dataset`, so it does not load back
as a document.

`OssieOntologyModel` mirrors `ontology/ontology.json`: concepts
(`OssieConceptComponent`), the relationships among them
(`OssieOntologyRelationship`, distinct from the dataset join `OssieRelationship`),
and, deprecated, embedded `ontology_mappings`.

`OssieMappingDocument` mirrors `ontology/mapping.json`: a standalone document that
maps one semantic model onto one ontology, replacing the embedded `ontology_mappings`.
Its `ontology_ref` and `semantic_model_ref` are `OssieDocumentReference` values, each
naming the referenced document by its `name` and optionally giving an `iri` to resolve
it from. Its `concept_mappings` are the same `OssieConceptMapping` models an ontology
embeds. Loading a mapping does not follow its references: it neither reads the
referenced documents nor checks their names. `validation/validate.py` does both for an
`iri` that is a path.

`OssieSemanticModel`, `OssieOntologyModel` and `OssieMappingDocument` all extend
`OssieDocument`, which holds `version` and the `to_ossie_*` and `from_ossie_*` methods.
An ontology file therefore loads with `OssieOntologyModel.from_ossie_yaml(text)`, and a
mapping file with `OssieMappingDocument.from_ossie_yaml(text)`, under the same checks.

## Ontology model

`ossie.ontology` turns an `OssieOntologyModel` into a resolved object model:
concepts linked to their supertypes, relationships to the concepts that play their
roles, and mappings to the datasets and fields they read. Names are resolved when
the model is built, so an unresolved reference fails there. The package was moved
from the `ontology` package of apache/ossie-converters, and keeps its API under the
new name: `ossie_ontology.X` is now `ossie.ontology.X`.

```python
from ossie.ontology.converter.ossie_to_spec.converter import OssieToSpecConverter
from ossie.ontology.converter.spec_to_ossie.converter import SpecToOssieConverter
from ossie.ontology.parser import OssieParser
```

`OssieParser().parse(path)` reads a YAML or JSON ontology file, given as a `str` or a
`pathlib.Path`, and builds the model. For standalone three-document bundles
(`*.ontology.yaml`, `*.semantic_model.yaml`, `*.mapping.yaml`), load from a mapping
file with `OssieParser().parse_mapping(mapping_path)` (or attach mapping files to an
ontology with `OssieParser().parse(ontology_path, mapping_paths=[...])`).
`SpecToOssieConverter` builds the runtime model from an `OssieOntologyModel` (and
optional `(OssieMappingDocument, OssieSemanticModel)` pairs via `mappings=...`), and
`OssieToSpecConverter` writes it back as a single embedded document (`convert`) or
split standalone documents (`convert_documents`). `OntologyReasoner`
(`ossie.ontology.reasoner`) answers which relationships identify a concept and how
concepts sit in the type hierarchy.

`OssieParser` parses and validates `derived_by` and `requires` expressions into
an AST by default. To keep formulas as raw text instead, pass the plain
`FormulaFactory` and `MappingFormulaFactory` from `ossie.ontology.model`.
`SpecToOssieConverter` takes the same argument and defaults the same way.

Formulas and mapping expressions may call `ABS`, `CEIL` (or `CEILING`), `FLOOR`,
`MOD`, `ROUND`, `SIGN` and `TRUNC` (or `TRUNCATE`), as in
`ROUND(Trade.price * Trade.quantity, 2)`. Function names are upper case, like the
keywords.

When reading a field expression, the SQL parser skips `OSSIE_SQL_2026` entries
in `nonportable_dialects`. If only opaque entries are present, it reports the
field name and a missing usable SQL expression. An empty expression retains the
existing fallback to the field's own column name.

## Development

### Prerequisites
- Python 3.11 or later
- uv >= 0.9.0

### Installation
```bash
uv sync
```

### Generating package distributions
```bash
uv build
```

### Running the tests
```bash
uv run pytest
```

The ontology tests compare some output with snapshots under
`tests/ontology/spec/snapshots/`. After an intentional output change, regenerate them:
```bash
uv run pytest tests/ontology --snapshot-update
```
