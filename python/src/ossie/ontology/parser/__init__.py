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

"""Entrypoint: read a YAML/JSON Ossie spec and produce an OssieOntology."""

from __future__ import annotations

from pathlib import Path

from ossie.models import OssieOntologyModel
from ossie.ontology.converter.spec_to_ossie.converter import SpecToOssieConverter
from ossie.ontology.expr.factory import FormulaParserFactory, MappingFormulaParserFactory
from ossie.ontology.model import FormulaFactory, MappingFormulaFactory, OssieOntology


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

    def parse(self, path: str | Path) -> OssieOntology:
        self._spec = OssieParser.load_data(path)
        self._model = SpecToOssieConverter(
            formula_factory=self._formula_factory, mapping_formula_factory=self._mapping_formula_factory
        ).convert(self._spec)
        return self._model

    @staticmethod
    def load_data(path: str | Path) -> OssieOntologyModel:
        path = Path(path)
        # Ossie always expects a single spec file.
        if not path.is_file():
            raise ValueError(f"Expected a single Ossie spec file, but '{path}' is not a file")
        # Pin UTF-8 so parsing is reproducible regardless of the process locale.
        content = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            return OssieOntologyModel.from_ossie_json(content)
        return OssieOntologyModel.from_ossie_yaml(content)

    def spec(self) -> OssieOntologyModel:
        spec = self._spec
        if spec is None:
            raise RuntimeError("You must call 'parse()' before accessing 'spec()'")
        return spec
