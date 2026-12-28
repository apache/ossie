# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""Direct field references in ontology mapping expressions."""

import re

from ossie.ontology.model import DatasetField, Formula, QuotedReference, SemanticModel

_REGULAR = r"[^\W\d][\w$]*"
_IDENTIFIER = rf'(?:{_REGULAR}|"(?:[^"]|"")+")'
_REFERENCE = re.compile(rf"\s*(?:({_IDENTIFIER})\s*\.\s*)?({_IDENTIFIER})\s*")


def _declared_name(name: str) -> str:
    # Regular names fold before comparison, even when the reference is quoted.
    return name.upper() if re.fullmatch(_REGULAR, name) else name


def _reference_name(token: str) -> str:
    return token[1:-1].replace('""', '"') if token.startswith('"') else token.upper()


def quoted_field(expression: str, model: SemanticModel) -> DatasetField | None:
    """Resolve a single quoted or mixed reference, leaving other expressions to the factory."""
    match = _REFERENCE.fullmatch(expression)
    if not match:
        return None
    qualifier, column = match.groups()
    datasets = model.datasets
    if qualifier is not None:
        name = _reference_name(qualifier)
        datasets = [ds for ds in datasets if _declared_name(ds.name) == name]
        if len(datasets) > 1:
            raise ValueError(f"Dataset reference '{qualifier}' is ambiguous.")
    key = _reference_name(column)
    fields = [field for ds in datasets for field in ds.fields if _declared_name(field.name) == key]
    if len(fields) > 1:
        raise ValueError(f"Field reference '{expression}' is ambiguous.")
    return fields[0] if fields else None


def quoted_reference(
    expression: DatasetField | Formula | None, source: str | None, model: SemanticModel
) -> QuotedReference | None:
    """Choose how to render a resolved field without introducing an ambiguous qualifier."""
    if not isinstance(expression, DatasetField) or not source:
        return None
    quoted = '"' in source
    owner = expression.dataset
    if owner is None:
        return "bare" if quoted else None
    # An exact dataset lookup can succeed even if quoting a renamed field
    # would make the qualifier ambiguous under SQL name folding.
    name = _declared_name(owner.name)
    if any(ds is not owner and _declared_name(ds.name) == name for ds in model.datasets):
        return "bare" if quoted else "bare_if_quoted"
    return "qualified" if quoted else None


def quote_identifier(name: str) -> str:
    """Quote the current declaration, including regular names that are SQL keywords."""
    return '"' + _declared_name(name).replace('"', '""') + '"'


def render_identifier(name: str) -> str:
    """Keep a simple mapping name bare when it survives the direct lookup."""
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else quote_identifier(name)
