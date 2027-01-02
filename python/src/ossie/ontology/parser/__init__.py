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

"""Entrypoint: read YAML/JSON Ossie ontology and mapping documents into an OssieOntology."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TypeVar
from urllib.parse import unquote, urlsplit

from ossie.models import (
    OssieDocument,
    OssieDocumentReference,
    OssieMappingDocument,
    OssieOntologyModel,
    OssieSemanticModel,
)
from ossie.ontology.converter.spec_to_ossie.converter import SpecToOssieConverter
from ossie.ontology.expr.factory import FormulaParserFactory, MappingFormulaParserFactory
from ossie.ontology.model import FormulaFactory, MappingFormulaFactory, OssieOntology

_DocT = TypeVar("_DocT", bound=OssieDocument)


def _load_document(path: str | Path, model_cls: type[_DocT], kind: str) -> _DocT:
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Expected a single Ossie {kind} file, but '{path}' is not a file")
    # Pin UTF-8 so parsing is reproducible regardless of the process locale.
    content = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return model_cls.from_ossie_json(content)
    return model_cls.from_ossie_yaml(content)


def _resolve_reference_path(reference: OssieDocumentReference, base_dir: Path, label: str) -> Path:
    iri = reference.iri
    if not iri:
        raise ValueError(
            f"{label} '{reference.name}' has no iri; pass an explicit file path or "
            "convert pre-loaded documents with SpecToOssieConverter."
        )
    parts = urlsplit(iri)
    if parts.scheme or parts.netloc:
        raise ValueError(
            f"{label} iri '{iri}' is not a local path reference; pass an explicit file path or "
            "convert pre-loaded documents with SpecToOssieConverter."
        )
    decoded = unquote(parts.path)
    if not decoded or "\x00" in decoded:
        raise ValueError(f"{label} iri '{iri}' does not name a valid file path.")
    resolved = Path(decoded)
    if not resolved.is_absolute():
        resolved = base_dir / resolved
    return resolved


class OssieParser:
    _model: OssieOntology | None
    _spec: OssieOntologyModel | None
    _debug: bool

    def __init__(
        self,
        debug: bool = False,
        formula_factory: FormulaFactory | None = None,
        mapping_formula_factory: MappingFormulaFactory | None = None,
    ):
        self._debug = debug
        self._model = None
        self._spec = None
        # Parse formulas by default: an unparsed one reaches the model as raw
        # text, is skipped by every downstream converter, and vanishes silently.
        # Pass the plain `FormulaFactory` to opt out.
        self._formula_factory = formula_factory or FormulaParserFactory()
        self._mapping_formula_factory = mapping_formula_factory or MappingFormulaParserFactory()

    def parse(self, path: str | Path, *, mapping_paths: Sequence[str | Path] = ()) -> OssieOntology:
        spec = OssieParser.load_data(path)
        mappings: list[tuple[OssieMappingDocument, OssieSemanticModel]] = []
        for mapping_path in mapping_paths:
            mp = Path(mapping_path)
            mapping_spec = OssieParser.load_mapping_data(mp)
            sm_path = _resolve_reference_path(mapping_spec.semantic_model_ref, mp.parent, "semantic_model_ref")
            sm_spec = OssieParser.load_semantic_model_data(sm_path)
            mappings.append((mapping_spec, sm_spec))
        model = SpecToOssieConverter(
            formula_factory=self._formula_factory, mapping_formula_factory=self._mapping_formula_factory
        ).convert(spec, mappings=mappings)
        self._spec = spec
        self._model = model
        return model

    def parse_mapping(
        self,
        mapping_path: str | Path,
        *,
        ontology_path: str | Path | None = None,
        semantic_model_path: str | Path | None = None,
    ) -> OssieOntology:
        """Load a standalone mapping document together with its ontology and semantic model."""
        mp = Path(mapping_path)
        mapping_spec = OssieParser.load_mapping_data(mp)
        resolved_ontology = (
            Path(ontology_path)
            if ontology_path is not None
            else _resolve_reference_path(mapping_spec.ontology_ref, mp.parent, "ontology_ref")
        )
        resolved_model = (
            Path(semantic_model_path)
            if semantic_model_path is not None
            else _resolve_reference_path(mapping_spec.semantic_model_ref, mp.parent, "semantic_model_ref")
        )
        spec = OssieParser.load_data(resolved_ontology)
        semantic_model_spec = OssieParser.load_semantic_model_data(resolved_model)
        model = SpecToOssieConverter(
            formula_factory=self._formula_factory, mapping_formula_factory=self._mapping_formula_factory
        ).convert(spec, mappings=[(mapping_spec, semantic_model_spec)])
        self._spec = spec
        self._model = model
        return model

    @staticmethod
    def load_data(path: str | Path) -> OssieOntologyModel:
        return _load_document(path, OssieOntologyModel, "spec")

    @staticmethod
    def load_mapping_data(path: str | Path) -> OssieMappingDocument:
        return _load_document(path, OssieMappingDocument, "mapping")

    @staticmethod
    def load_semantic_model_data(path: str | Path) -> OssieSemanticModel:
        return _load_document(path, OssieSemanticModel, "semantic model")

    def spec(self) -> OssieOntologyModel:
        spec = self._spec
        if spec is None:
            raise RuntimeError("You must call 'parse()' before accessing 'spec()'")
        return spec
