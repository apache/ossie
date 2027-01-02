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

"""Unit tests for OssieParser and the spec -> OssieOntology conversion, driven by
the vendored `tests/fixtures/specs/flights.yaml` ontology.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from ossie.models import OssieDialectExpression, OssieExpression, OssieOntologyModel
from ossie.ontology import model as ontology_model
from ossie.ontology.converter.ossie_to_spec.converter import (
    OssieToSpecConverter,
    _convert_ontology_concepts,
)
from ossie.ontology.converter.ossie_to_spec.converter import _convert_expression as ossie_to_spec_expression
from ossie.ontology.converter.spec_to_ossie.converter import (
    _convert_expression as spec_to_ossie_expression,
)
from ossie.ontology.expr.sql import field_expression
from ossie.ontology.model import (
    Concept,
    ConceptType,
    Dataset,
    DatasetField,
    DataType,
    Formula,
    MappingFormulaFactory,
    OntologyComponent,
    OssieOntology,
    Relationship,
    RelationshipMultiplicity,
)
from ossie.ontology.parser import OssieParser

# ----- Document-level metadata ------------------------------------------


def test_parse_returns_model_with_metadata(flights_model):
    assert flights_model.name == "Flights"
    assert flights_model.version == "0.3.0.dev0"
    assert flights_model.description == "Ontology of flights into and out of airports."


def test_embedded_core_document_version_survives_roundtrip(flights_model, tmp_path):
    assert all(mapping.semantic_model.version == "0.3.0.dev0" for mapping in flights_model.ontology_mappings)

    exported = OssieToSpecConverter.convert(flights_model).to_ossie_yaml()
    document = yaml.safe_load(exported)
    assert all(mapping["semantic_model"]["version"] == "0.3.0.dev0" for mapping in document["ontology_mappings"])

    path = tmp_path / "roundtrip.yaml"
    path.write_text(exported)
    reparsed = OssieParser().parse(path)
    assert all(mapping.semantic_model.version == "0.3.0.dev0" for mapping in reparsed.ontology_mappings)


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0", 2])
def test_parse_rejects_invalid_embedded_version(flights_path, tmp_path, version):
    document = yaml.safe_load(flights_path.read_text())
    document["ontology_mappings"][0]["semantic_model"]["version"] = version
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(ValidationError) as exc:
        OssieParser().parse(path)

    assert exc.value.errors()[0]["loc"] == ("ontology_mappings", 0, "semantic_model", "version")


def test_parse_rejects_a_null_embedded_version(flights_path, tmp_path):
    """The shared loader rejects any property set to null before validating."""
    document = yaml.safe_load(flights_path.read_text())
    document["ontology_mappings"][0]["semantic_model"]["version"] = None
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(ValueError, match=r"set to null.*ontology_mappings\[0\]\.semantic_model\.version"):
        OssieParser().parse(path)


def test_parse_rejects_a_missing_document_version(flights_path, tmp_path):
    document = yaml.safe_load(flights_path.read_text())
    del document["version"]
    path = tmp_path / "unversioned.yaml"
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(ValueError, match="missing the required property: version"):
        OssieParser().parse(path)


def test_parse_rejects_a_missing_embedded_version(flights_path, tmp_path):
    """The embedded semantic model is a whole core document, so its `version` is
    required too.
    """
    document = yaml.safe_load(flights_path.read_text())
    del document["ontology_mappings"][0]["semantic_model"]["version"]
    path = tmp_path / "unversioned.yaml"
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(
        ValueError,
        match=r"missing the required property: ontology_mappings\[0\]\.semantic_model\.version",
    ):
        OssieParser().parse(path)


@pytest.mark.parametrize("missing", [True, False], ids=["missing", "empty"])
def test_parse_rejects_missing_or_empty_datasets(flights_path, tmp_path, missing):
    document = yaml.safe_load(flights_path.read_text())
    model = document["ontology_mappings"][0]["semantic_model"]
    if missing:
        del model["datasets"]
    else:
        model["datasets"] = []
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(ValidationError) as exc:
        OssieParser().parse(path)

    assert exc.value.errors()[0]["loc"] == ("ontology_mappings", 0, "semantic_model", "datasets")


def test_parse_returns_populated_ontology(flights_model):
    ontology = flights_model.ontology
    # Built-in concepts (String, Integer, Decimal, ...) are always present on top
    # of the ones declared in the spec.
    assert len(ontology.concepts(exclude_builtin=True)) == 44
    assert len(ontology.concepts()) > len(ontology.concepts(exclude_builtin=True))
    assert len(ontology.relationships) == 58


# ----- Ontology-level requires ------------------------------------------


def test_ontology_level_requires(flights_model):
    requires = [str(r) for r in flights_model.ontology.requires]
    assert requires == ["COUNT[Airport] > 0", "COUNT[Carrier] > 0"]


# ----- Concept-level requires -------------------------------------------


@pytest.mark.parametrize(
    "concept_name, expected",
    [
        ("DegreesLatitude", ["DegreesLatitude <= 90", "DegreesLatitude >= -90"]),
        ("DegreesLongitude", ["DegreesLongitude <= 180", "DegreesLongitude >= -180"]),
        (
            "CancelationCode",
            ["CancelationCode == 'A' OR CancelationCode == 'B' OR CancelationCode == 'C' OR CancelationCode == 'D'"],
        ),
    ],
)
def test_concept_requires(flights_model, concept_name, expected):
    concept = flights_model.ontology.lookup_concept(concept_name)
    assert concept is not None
    assert [str(r) for r in concept.requires] == expected


# ----- Value-type inheritance -------------------------------------------


@pytest.mark.parametrize(
    "concept_name, parent_name",
    [
        ("NrFeet", "Decimal"),
        ("NrPounds", "Integer"),
        ("Capacity", "NrPounds"),
        ("CancelationCode", "String"),
        ("Delay", "NrMinutes"),
    ],
)
def test_value_type_extends(flights_model, concept_name, parent_name):
    concept = flights_model.ontology.lookup_concept(concept_name)
    assert concept is not None
    assert concept.type == ConceptType.VALUE_TYPE
    assert [p.name for p in concept.extends] == [parent_name]


# ----- Identifiers -------------------------------------------------------


def test_identify_by(flights_model):
    airport = flights_model.ontology.lookup_concept("Airport")
    assert airport is not None
    assert airport.type == ConceptType.ENTITY_TYPE
    assert list(airport.identify_by.keys()) == ["Airport.code"]


# ----- Relationship multiplicity ----------------------------------------


def test_relationship_multiplicity(flights_model):
    ontology = flights_model.ontology
    airport = ontology.lookup_concept("Airport")
    code_rel = ontology.lookup_concept_relationship(airport, "code")
    assert code_rel is not None
    assert code_rel.multiplicity == RelationshipMultiplicity.ONE_TO_ONE


# ----- Ontology mapping / semantic model --------------------------------


def test_ontology_mapping(flights_model):
    assert len(flights_model.ontology_mappings) == 1
    mapping = flights_model.ontology_mappings[0]
    semantic_model = mapping.semantic_model
    dataset_names = {d.name for d in semantic_model.datasets}
    assert {"AIRPORT", "FLIGHT", "CARRIER", "ROUTE"} <= dataset_names
    assert len(mapping.concept_mappings) == 11


# ----- load_data --------------------------------------------------------

_MINIMAL_SPEC = {
    "version": "0.3.0.dev0",
    "name": "Minimal",
    "concepts": [{"name": "Thing", "type": "EntityType"}],
}


def test_load_data_reads_yaml(tmp_path: Path):
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump(_MINIMAL_SPEC))
    assert OssieParser.load_data(path) == OssieOntologyModel.model_validate(_MINIMAL_SPEC)


def test_load_data_reads_json(tmp_path: Path):
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(_MINIMAL_SPEC))
    assert OssieParser.load_data(path) == OssieOntologyModel.model_validate(_MINIMAL_SPEC)


def test_load_data_accepts_str_path(tmp_path: Path):
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(_MINIMAL_SPEC))
    assert OssieParser.load_data(str(path)) == OssieOntologyModel.model_validate(_MINIMAL_SPEC)


def test_parse_accepts_str_path(flights_path: Path):
    assert OssieParser().parse(str(flights_path)).name == "Flights"


def test_parse_of_flights_as_json(flights_path: Path, tmp_path: Path):
    # The parser selects JSON vs YAML from the file suffix; a .json rendering of
    # the same spec must produce an equivalent model.
    json_path = tmp_path / "flights.json"
    json_path.write_text(json.dumps(yaml.safe_load(flights_path.read_text())))
    model = OssieParser().parse(json_path)
    assert model.name == "Flights"
    assert len(model.ontology.concepts(exclude_builtin=True)) == 44


# ----- Error handling ---------------------------------------------------


def test_parse_rejects_directory(tmp_path: Path):
    with pytest.raises(ValueError, match="is not a file"):
        OssieParser().parse(tmp_path)


def test_parse_rejects_missing_file(tmp_path: Path):
    with pytest.raises(ValueError, match="is not a file"):
        OssieParser().parse(tmp_path / "does_not_exist.yaml")


def test_spec_requires_parse_first():
    parser = OssieParser()
    with pytest.raises(RuntimeError):
        parser.spec()


def test_parsers_do_not_share_formula_factories():
    a, b = OssieParser(), OssieParser()
    assert a._formula_factory is not b._formula_factory
    assert a._mapping_formula_factory is not b._mapping_formula_factory


# ----- Round-trip invariants --------------------------------------------


def _structure_sets(model: OssieOntology):
    ontology = model.ontology
    return (
        {c.name for c in ontology.concepts(exclude_builtin=True)},
        {r.full_name for r in ontology.relationships},
        {str(req) for req in ontology.requires},
    )


def test_roundtrip_preserves_structure(flights_path, tmp_path: Path):
    """Parsing -> spec -> YAML -> parsing preserves the ontology structure.

    Note: concept/relationship *emission order* is not guaranteed to be stable
    across a round-trip (it depends on the topological tie-breaking of the input
    order), so we compare the sets of concepts, relationships, and requires
    rather than the raw YAML.
    """
    model1 = OssieParser().parse(flights_path)
    yaml1 = OssieToSpecConverter.convert(model1).to_ossie_yaml()

    roundtrip_path = tmp_path / "roundtrip.yaml"
    roundtrip_path.write_text(yaml1)
    model2 = OssieParser().parse(roundtrip_path)

    assert _structure_sets(model1) == _structure_sets(model2)


def test_to_ossie_yaml_is_deterministic_for_fixed_input(flights_path):
    """The same input file always dumps to identical YAML (so the snapshot is
    stable across runs).
    """
    yaml_a = OssieToSpecConverter.convert(OssieParser().parse(flights_path)).to_ossie_yaml()
    yaml_b = OssieToSpecConverter.convert(OssieParser().parse(flights_path)).to_ossie_yaml()
    assert yaml_a == yaml_b


# ----- concept dependency errors ----------------------------------------


def _write_spec(tmp_path: Path, concepts: list[dict]) -> Path:
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump({"version": "0.3.0.dev0", "name": "Demo", "concepts": concepts}))
    return path


def _concept(name: str, *, extends: list[str] | None = None) -> dict:
    concept: dict = {
        "name": name,
        "type": "EntityType",
        "relationships": [
            {
                "name": f"{name.lower()}_id",
                "roles": [{"concept": "String"}],
                "verbalizes": [f"{{{name}}} has {{String}}"],
            }
        ],
        "identify_by": [f"{name.lower()}_id"],
    }
    if extends:
        concept["extends"] = extends
    return concept


def test_extends_an_undeclared_concept_names_it(tmp_path: Path):
    """The dependency sort runs before this check, so it must not claim a cycle.

    An `extends` target missing from the document is a dangling edge, not a
    loop, and the author needs to be told which name is missing.
    """
    path = _write_spec(tmp_path, [_concept("Gadget", extends=["Undeclared"])])

    with pytest.raises(ValueError, match="Subtype 'Undeclared' is not declared"):
        OssieParser().parse(path)


def test_extends_in_a_cycle_is_still_reported_as_a_cycle(tmp_path: Path):
    path = _write_spec(tmp_path, [_concept("A", extends=["B"]), _concept("B", extends=["A"])])

    with pytest.raises(ValueError, match="contains a cycle"):
        OssieParser().parse(path)


def test_extends_a_builtin_is_not_a_dependency(tmp_path: Path):
    """Builtins are never declared in the document, and never sorted."""
    path = _write_spec(tmp_path, [{"name": "Code", "type": "ValueType", "extends": ["String"]}])

    model = OssieParser().parse(path)

    concept = model.ontology.lookup_concept("Code")
    assert concept is not None
    assert [p.name for p in concept.extends] == ["String"]


# ----- grouping relationships under their concept -----------------------


def test_relationships_are_grouped_under_their_own_container():
    """Each concept emits exactly its own relationships, in declaration order.

    The conversion groups the ontology's relationships by container in one pass,
    so this pins the assignment: interleaved declarations, a concept that is not
    a component (dropped, along with the relationship it contains), and the
    order within each group.
    """
    ontology = OntologyComponent()
    alpha = Concept(name="Alpha", type=ConceptType.ENTITY_TYPE)
    beta = Concept(name="Beta", type=ConceptType.ENTITY_TYPE)
    hidden = Concept(name="Hidden", type=ConceptType.ENTITY_TYPE, is_component=False)
    for concept in (alpha, beta, hidden):
        ontology.add_concept(concept)
    for container, name in [
        (alpha, "a1"),
        (beta, "b1"),
        (alpha, "a2"),
        (hidden, "h1"),
        (beta, "b2"),
    ]:
        ontology.add_relationship(Relationship(name=name, container=container, relates=[(beta, None)]))

    components = _convert_ontology_concepts(ontology)

    assert {c.name: [r.name for r in c.relationships] for c in components} == {
        "Alpha": ["a1", "a2"],
        "Beta": ["b1", "b2"],
    }


# ----- dataset field datatypes and the mappings that read them -----------


def _keyed_entity(name: str, key_type: str, *extra: dict) -> dict:
    return {
        "name": name,
        "type": "EntityType",
        "identify_by": ["nr"],
        "relationships": [
            {
                "name": "nr",
                "roles": [{"concept": key_type, "name": "n"}],
                "verbalizes": [f"{{{name}}} has {{{key_type}:n}}"],
                "multiplicity": "OneToOne",
            },
            *extra,
        ],
    }


_KEY_TYPES = [
    {"name": "StoreNr", "type": "ValueType", "extends": ["Integer"]},
    {"name": "WarehouseNr", "type": "ValueType", "extends": ["Integer"]},
]


def _write_mapped_spec(
    tmp_path: Path,
    concepts: list[dict],
    concept_mappings: list[dict],
    datatype: str | None = None,
    metrics: list[dict] | None = None,
    untyped_columns: tuple[str, ...] = (),
) -> Path:
    """A spec whose one dataset `T` has a column `id` declared *datatype*, plus
    *untyped_columns* that declare none.
    """
    fields: list[dict] = []
    for name, field_datatype in [("id", datatype), *((name, None) for name in untyped_columns)]:
        field: dict = {"name": name, "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": name}]}}
        if field_datatype is not None:
            field["datatype"] = field_datatype
        fields.append(field)
    semantic_model: dict = {
        "version": "0.3.0.dev0",
        "name": "sm",
        "datasets": [{"name": "T", "source": "DB.S.T", "fields": fields}],
    }
    if metrics is not None:
        semantic_model["metrics"] = metrics
    path = tmp_path / "spec.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "version": "0.3.0.dev0",
                "name": "Demo",
                "concepts": concepts,
                "ontology_mappings": [{"name": "m", "semantic_model": semantic_model, "concept_mappings": concept_mappings}],
            }
        )
    )
    return path


def _key(concept: str, mapping: dict | None = None) -> dict:
    return {"concept": concept, "object_mappings": [mapping or {"expression": "T.id"}]}


def _field(model: OssieOntology, name: str = "id"):
    field = model.ontology_mappings[0].semantic_model.datasets[0].field(name)
    assert field is not None
    return field


def test_mappings_never_type_a_field(behaviours_dir: Path):
    """A field's type is what the spec declares for it, never what a mapping
    reads it as. `ref_scheme.yaml` declares no datatypes and keys Store from
    `STORES.storeNr` and `SALES.storeNr`; both stay untyped.
    """
    model = OssieParser().parse(behaviours_dir / "ref_scheme.yaml")

    assert {
        f"{dataset.name}.{field.name}": field.datatype
        for mapping in model.ontology_mappings
        for dataset in mapping.semantic_model.datasets
        for field in dataset.fields
    } == {
        "STORES.storeNr": None,
        "STORES.region": None,
        "SALES.saleNr": None,
        "SALES.storeNr": None,
        "SALES.storeRegion": None,
        "SALES.amount": None,
    }


def test_one_column_can_key_an_entity_both_ways(behaviours_dir: Path):
    """A referent mapping and a bare expression may both read one column.

    Each used to type the field — one as `StoreNr`, the other as `Store` — and
    the second failed with "A dataset field can only be bound to one ontology
    concept type". Mappings no longer type fields, so there is nothing to clash.
    """
    model = OssieParser().parse(behaviours_dir / "key_column_both_ways.yaml")

    sales = next(
        dataset for mapping in model.ontology_mappings for dataset in mapping.semantic_model.datasets if dataset.name == "SALES"
    )
    store_nr = next(f for f in sales.fields if f.name == "storeNr")
    assert store_nr.datatype is None


@pytest.mark.parametrize("datatype", [None, "Integer"])
def test_one_column_can_key_two_value_types(tmp_path: Path, datatype: str | None):
    """One column of site ids keys both Store (`StoreNr`) and Warehouse
    (`WarehouseNr`): fine whether the column is untyped or `Integer`, the
    builtin both key types extend.
    """
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr"), _keyed_entity("Warehouse", "WarehouseNr")],
        [_key("Store"), _key("Warehouse")],
        datatype=datatype,
    )

    field = _field(OssieParser().parse(path))
    assert (field.datatype.value if field.datatype else None) == datatype


@pytest.mark.parametrize(
    "expression",
    ['"T"."ID"', ' "T" . id ', 'T."ID"', '"ID"'],
)
def test_quoted_field_uses_the_declared_column_and_checks_its_type(tmp_path: Path, expression: str):
    concepts = [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")]
    mappings = [_key("Store", {"expression": expression})]
    model = OssieParser().parse(_write_mapped_spec(tmp_path, concepts, mappings, datatype="Integer"))
    mapping = model.ontology_mappings[0].concept_mappings[0].object_mappings[0]
    assert mapping.expression is _field(model)

    with pytest.raises(ValueError, match=r"Field 'T\.id' is declared 'String'"):
        OssieParser().parse(_write_mapped_spec(tmp_path, concepts, mappings, datatype="String"))


@pytest.mark.parametrize(
    "table, column, expression",
    [
        ("demo/Order", 'line."no"', '"demo/Order"."line.""no"""'),
        ("from", "編號", '"FROM"."編號"'),
        ("École", "line$id", '"ÉCOLE"."LINE$ID"'),
    ],
)
def test_delimited_referent_survives_export_and_reparse(tmp_path: Path, table: str, column: str, expression: str):
    referent = {"relationship": "nr", "expression": expression}
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")],
        [_key("Store", {"referent_mappings": [referent]})],
        datatype="Integer",
    )
    data = yaml.safe_load(path.read_text())
    dataset = data["ontology_mappings"][0]["semantic_model"]["datasets"][0]
    dataset["name"] = table
    dataset["fields"][0]["name"] = column
    path.write_text(yaml.safe_dump(data))

    for _ in range(2):
        model = OssieParser().parse(path)
        mapping = model.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert mapping.referent_mappings[0].expression is _field(model, column)
        exported = OssieToSpecConverter.convert(model)
        mapped = exported.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert mapped.referent_mappings[0].expression == expression
        path.write_text(exported.to_ossie_yaml())


@pytest.mark.parametrize("expression", ['"t"."ID"', '"T"."id"', '"T"."missing"', '"T"."ID" + 1', '"T"."ID'])
def test_unresolved_or_longer_quoted_expressions_still_reach_the_factory(tmp_path: Path, expression: str):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": expression})])
    model = OssieParser(mapping_formula_factory=MappingFormulaFactory()).parse(path)
    mapping = model.ontology_mappings[0].concept_mappings[0].object_mappings[0]
    assert isinstance(mapping.expression, Formula)
    assert mapping.expression.raw_expr == expression


def test_quoted_key_rejects_ambiguous_normalized_columns(tmp_path: Path):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": '"T"."ID"'})], untyped_columns=("ID",))
    with pytest.raises(ValueError, match="ambiguous"):
        OssieParser().parse(path)


@pytest.mark.parametrize("referent", [False, True])
@pytest.mark.parametrize(
    "name, expected",
    [
        ("line.no", 'T."line.no"'),
        ('line "no"', 'T."line ""no"""'),
        ("123x", 'T."123x"'),
        ("金額", 'T."金額"'),
        ("x$1", 'T."X$1"'),
        ("newId", "T.newId"),
    ],
)
def test_renamed_mapping_field_round_trips(tmp_path: Path, referent: bool, name: str, expected: str):
    key = {"expression": "T.id"}
    if referent:
        key = {"referent_mappings": [{"relationship": "nr", **key}]}
    path = _write_mapped_spec(tmp_path, [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")], [_key("Store", key)])
    model = OssieParser().parse(path)
    _field(model).name = name
    exported = OssieToSpecConverter.convert(model)
    obj = exported.ontology_mappings[0].concept_mappings[0].object_mappings[0]
    assert (obj.referent_mappings[0] if referent else obj).expression == expected

    for suffix in ("yaml", "json"):
        path = path.with_suffix("." + suffix)
        path.write_text(exported.to_ossie_yaml() if suffix == "yaml" else exported.to_ossie_json())
        reloaded = OssieParser().parse(path)
        obj = reloaded.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert (obj.referent_mappings[0] if referent else obj).expression is _field(reloaded, name)
        exported = OssieToSpecConverter.convert(reloaded)


@pytest.mark.parametrize(
    "owner, other, expected",
    [("sales.order", "other", '"sales.order".id'), ("straße", "STRASSE", '"ID"')],
)
def test_bare_field_in_delimited_dataset_round_trips(tmp_path: Path, owner: str, other: str, expected: str):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": "id"})])
    data = yaml.safe_load(path.read_text())
    datasets = data["ontology_mappings"][0]["semantic_model"]["datasets"]
    datasets[0]["name"] = owner
    datasets.append({"name": other, "source": "db.other", "fields": [{"name": "code", "expression": {"sql": "code"}}]})
    path.write_text(yaml.safe_dump(data))
    exported = OssieToSpecConverter.convert(OssieParser().parse(path))
    assert exported.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression == expected
    path.write_text(exported.to_ossie_yaml())
    reloaded = OssieParser().parse(path)
    assert reloaded.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression is _field(reloaded)


@pytest.mark.parametrize("referent", [False, True])
@pytest.mark.parametrize("constructed", [False, True])
@pytest.mark.parametrize("source", ["T.id", '"T"."ID"'])
def test_export_checks_current_dataset_names(tmp_path: Path, referent: bool, constructed: bool, source: str):
    key = {"expression": source}
    if referent:
        key = {"referent_mappings": [{"relationship": "nr", **key}]}
    path = _write_mapped_spec(tmp_path, [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")], [_key("Store", key)])
    model = OssieParser().parse(path)
    mapping = model.ontology_mappings[0]
    field = _field(model)
    field.name = "line.no"
    objects = mapping.concept_mappings[0].object_mappings
    if constructed:
        if referent:
            ref = objects[0].referent_mappings[0]
            objects[0].referent_mappings[0] = ontology_model.ReferentMapping(relationship=ref.relationship, expression=field)
        else:
            objects[0] = ontology_model.ObjectMapping(expression=field)

    for other, expected in [("other", 'T."line.no"' if constructed or source == "T.id" else '"T"."line.no"'), ("t", '"line.no"')]:
        mapping.semantic_model.add_dataset(Dataset(other, "db.other", [DatasetField("code", field.expression)]))
        exported = OssieToSpecConverter.convert(model)
        obj = exported.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert (obj.referent_mappings[0] if referent else obj).expression == expected
        path.write_text(exported.to_ossie_yaml())
        reloaded = OssieParser().parse(path)
        obj = reloaded.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert (obj.referent_mappings[0] if referent else obj).expression is _field(reloaded, "line.no")

    mapping.semantic_model.add_dataset(Dataset("third", "db.third", [DatasetField("line.no", field.expression)]))
    path.write_text(OssieToSpecConverter.convert(model).to_ossie_yaml())
    with pytest.raises(ValueError, match="ambiguous"):
        OssieParser().parse(path)


def test_quoting_belongs_to_each_mapping_and_follows_field_edits(tmp_path: Path):
    path = _write_mapped_spec(
        tmp_path,
        _KEY_TYPES,
        [_key("StoreNr", {"expression": '"T"."ID"'}), _key("WarehouseNr", {"expression": "T.id"})],
    )
    model = OssieParser().parse(path)
    column = _field(model)
    assert all(cm.object_mappings[0].expression is column for cm in model.ontology_mappings[0].concept_mappings)
    column.name = "newId"

    exported = OssieToSpecConverter.convert(model)
    mappings = exported.ontology_mappings[0].concept_mappings
    assert [cm.object_mappings[0].expression for cm in mappings] == ['"T"."NEWID"', "T.newId"]


@pytest.mark.parametrize("expression", ['"T"."ID"', '"ID"'])
def test_quoted_field_does_not_pick_the_first_dataset(tmp_path: Path, expression: str):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": expression})])
    data = yaml.safe_load(path.read_text())
    datasets = data["ontology_mappings"][0]["semantic_model"]["datasets"]
    datasets.append(dict(datasets[0], name="t" if "." in expression else "other"))
    path.write_text(yaml.safe_dump(data))

    with pytest.raises(ValueError, match="ambiguous"):
        OssieParser().parse(path)


@pytest.mark.parametrize("referent", [False, True])
@pytest.mark.parametrize(
    "owner, other, expected",
    [
        ("orders", "Orders", '"ID"'),
        ("straße", "STRASSE", '"ID"'),
        ("demo/orders", "demo/Orders", '"demo/orders"."ID"'),
        ("orders", "items", '"ORDERS"."ID"'),
    ],
)
def test_bare_quoted_key_round_trips_with_case_variants(tmp_path: Path, referent: bool, owner: str, other: str, expected: str):
    key = {"expression": '"ID"'}
    if referent:
        key = {"referent_mappings": [{"relationship": "nr", **key}]}
    path = _write_mapped_spec(tmp_path, [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")], [_key("Store", key)])
    data = yaml.safe_load(path.read_text())
    datasets = data["ontology_mappings"][0]["semantic_model"]["datasets"]
    datasets[0]["name"] = owner
    datasets.insert(0, {"name": other, "source": "db.other", "fields": [{"name": "code", "expression": {"sql": "code"}}]})
    path.write_text(yaml.safe_dump(data))

    for _ in range(2):
        model = OssieParser().parse(path)
        mapping = model.ontology_mappings[0]
        obj = mapping.concept_mappings[0].object_mappings[0]
        field = obj.referent_mappings[0].expression if referent else obj.expression
        assert field is mapping.semantic_model.lookup_dataset(owner).field("id")
        exported = OssieToSpecConverter.convert(model)
        saved = exported.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert (saved.referent_mappings[0].expression if referent else saved.expression) == expected
        path.write_text(exported.to_ossie_yaml())


def test_datatype_survives_a_round_trip(tmp_path: Path):
    """`datatype` on a field and on a metric is read, and written back out."""
    metric = {
        "name": "site_count",
        "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "COUNT(T.id)"}]},
        "datatype": "Integer",
    }
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")],
        [_key("Store")],
        datatype="Integer",
        metrics=[metric],
    )

    model = OssieParser().parse(path)
    assert _field(model).datatype is DataType.INTEGER
    assert model.ontology_mappings[0].semantic_model.metrics[0].datatype is DataType.INTEGER

    dumped = yaml.safe_load(OssieToSpecConverter.convert(model).to_ossie_yaml())
    semantic_model = dumped["ontology_mappings"][0]["semantic_model"]
    assert semantic_model["datasets"][0]["fields"][0]["datatype"] == "Integer"
    assert semantic_model["metrics"][0]["datatype"] == "Integer"


@pytest.mark.parametrize(
    "datatype, builtin",
    [
        *((t, t.value) for t in DataType if t.value in ("String", "Integer", "Decimal", "Float", "Boolean", "Date", "DateTime")),
        (DataType.DATETIME_TZ, "DateTime"),
        (DataType.TIME, None),
        (DataType.OPAQUE, None),
    ],
)
def test_each_datatype_names_the_builtin_it_holds(datatype: DataType, builtin: str | None):
    """The one mapping validation, formula typing and pyrel schemas all read."""
    assert datatype.builtin_name == builtin


def test_an_unknown_datatype_is_rejected(tmp_path: Path):
    path = _write_mapped_spec(tmp_path, [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")], [_key("Store")], datatype="Long")

    with pytest.raises(ValidationError, match="datatype"):
        OssieParser().parse(path)


@pytest.mark.parametrize("expression", ["T.ID", " T . Id ", "T.ıD", "t.ID", "t.id", "ID", "Id"])
@pytest.mark.parametrize("referent", [False, True])
def test_unquoted_mapping_column_uses_the_declared_field(tmp_path: Path, expression: str, referent: bool):
    key = {"expression": expression}
    if referent:
        key = {"referent_mappings": [{"relationship": "nr", **key}]}
    concepts = [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")]
    mappings = [_key("Store", key)]
    path = _write_mapped_spec(tmp_path, concepts, mappings, datatype="Integer", untyped_columns=("other",))

    for _ in range(2):
        model = OssieParser().parse(path)
        obj = model.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert (obj.referent_mappings[0] if referent else obj).expression is _field(model)
        exported = OssieToSpecConverter.convert(model)
        mapped = exported.ontology_mappings[0].concept_mappings[0].object_mappings[0]
        assert (mapped.referent_mappings[0] if referent else mapped).expression == "T.id"
        path = tmp_path / "export.json"
        path.write_text(exported.to_ossie_json())

    with pytest.raises(ValueError, match=r"Field 'T\.id' is declared 'String'"):
        OssieParser().parse(_write_mapped_spec(tmp_path, concepts, mappings, datatype="String"))


@pytest.mark.parametrize("expression", ["T.id", "T.ID", "T.Id", "id"])
@pytest.mark.parametrize("reverse", [False, True])
def test_unquoted_mapping_column_rejects_ambiguous_fields(tmp_path: Path, expression: str, reverse: bool):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": expression})], untyped_columns=("ID",))
    if reverse:
        data = yaml.safe_load(path.read_text())
        data["ontology_mappings"][0]["semantic_model"]["datasets"][0]["fields"].reverse()
        path.write_text(yaml.safe_dump(data))

    with pytest.raises(ValueError, match="ambiguous"):
        OssieParser().parse(path)


@pytest.mark.parametrize(
    "name, reference", [("GrossWeight", "grossweight"), ("straße", "STRASSE"), ("ıtem", "ITEM"), ("été", "ÉTÉ"), ("x$1", "X$1")]
)
def test_mapping_column_compares_uppercase_names(tmp_path: Path, name: str, reference: str):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": f"T.{reference}"})], untyped_columns=(name,))
    model = OssieParser().parse(path)
    assert model.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression is _field(model, name)


@pytest.mark.parametrize("expression", ["T.missing", "T.ID + 1", "Missing.ID", 'T."id"', "TRUE", "false", " NULL "])
def test_unresolved_mapping_column_keeps_the_factory_input(tmp_path: Path, expression: str):
    # A bare literal must not start matching a field named "true".
    path = _write_mapped_spec(
        tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": expression})], untyped_columns=("true", "false", "NULL")
    )
    model = OssieParser(mapping_formula_factory=MappingFormulaFactory()).parse(path)
    formula = model.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression
    assert isinstance(formula, Formula)
    assert formula.raw_expr == expression


@pytest.mark.parametrize("expression", ["ÉCOLE.été", "été", "école.X$1", "X$1", "école.true", '"TRUE"'])
def test_mapping_names_share_one_lookup(tmp_path: Path, expression: str):
    path = _write_mapped_spec(
        tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": expression})], untyped_columns=("été", "x$1", "true")
    )
    data = yaml.safe_load(path.read_text())
    data["ontology_mappings"][0]["semantic_model"]["datasets"][0]["name"] = "École"
    path.write_text(yaml.safe_dump(data))
    model = OssieParser().parse(path)
    name = expression.split(".")[-1].strip('"').lower()
    assert model.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression is _field(model, name)


@pytest.mark.parametrize("reverse", [False, True])
def test_unquoted_lookup_checks_the_qualifier_before_the_field(tmp_path: Path, reverse: bool):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr")])
    data = yaml.safe_load(path.read_text())
    mapping = data["ontology_mappings"][0]
    datasets = mapping["semantic_model"]["datasets"]
    datasets.append({"name": "t", "source": "db.other", "fields": [{"name": "code", "expression": {"sql": "code"}}]})
    if reverse:
        datasets.reverse()
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError, match="Dataset reference 'T' is ambiguous"):
        OssieParser().parse(path)

    mapping["concept_mappings"][0]["object_mappings"][0]["expression"] = "ID"
    path.write_text(yaml.safe_dump(data))
    for _ in range(2):
        model = OssieParser().parse(path)
        current = model.ontology_mappings[0]
        assert current.concept_mappings[0].object_mappings[0].expression is current.semantic_model.lookup_dataset("T").field("id")
        path.write_text(OssieToSpecConverter.convert(model).to_ossie_yaml())


def test_mapping_column_search_stays_in_the_selected_dataset(tmp_path: Path):
    path = _write_mapped_spec(tmp_path, _KEY_TYPES, [_key("StoreNr", {"expression": "T.ID"})], datatype="Integer")
    data = yaml.safe_load(path.read_text())
    datasets = data["ontology_mappings"][0]["semantic_model"]["datasets"]
    datasets.insert(0, {"name": "Other", "source": "DB.S.Other", "fields": [{"name": "ID", "expression": {"sql": "x"}}]})
    path.write_text(yaml.safe_dump(data))

    model = OssieParser().parse(path)
    mapping = model.ontology_mappings[0]
    assert mapping.concept_mappings[0].object_mappings[0].expression is mapping.semantic_model.datasets[1].field("id")


@pytest.mark.parametrize("datatype", ["String", "Date"])
def test_a_bare_key_must_match_the_column_datatype(tmp_path: Path, datatype: str):
    """Store is keyed by `StoreNr`, an `Integer`; a column declared otherwise
    cannot key it.
    """
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")],
        [_key("Store")],
        datatype=datatype,
    )

    with pytest.raises(ValueError) as excinfo:
        OssieParser().parse(path)
    assert str(excinfo.value) == (
        f"Field 'T.id' is declared '{datatype}' but this mapping reads it as 'StoreNr', which "
        f"extends 'Integer'. A '{datatype}' column cannot hold 'Integer' values."
    )


@pytest.mark.parametrize("identifier", ["nr", "Store.nr"])
@pytest.mark.parametrize("expression", ["T.id", "id"])
def test_restating_an_inherited_key_keeps_the_datatype_check(tmp_path: Path, identifier: str, expression: str):
    store = _keyed_entity("Store", "StoreNr")
    outlet = {"name": "Outlet", "type": "EntityType", "extends": ["Store"], "identify_by": [identifier]}
    concepts = [*_KEY_TYPES, store, outlet]
    mappings = [_key("Outlet", {"expression": expression})]

    path = _write_mapped_spec(tmp_path, concepts, mappings, datatype="String")
    with pytest.raises(ValueError, match=r"Field 'T\.id' is declared 'String' but this mapping reads it as 'StoreNr'"):
        OssieParser().parse(path)

    path = _write_mapped_spec(tmp_path, concepts, mappings, datatype="Integer")
    model = OssieParser().parse(path)
    assert model.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression is _field(model)


def _outlet_relationship(name: str) -> dict:
    return {
        "name": name,
        "roles": [{"concept": "StoreNr"}],
        "verbalizes": [f"{{Outlet}} has {name} {{StoreNr}}"],
        "multiplicity": "ManyToOne",
    }


@pytest.mark.parametrize(
    "outlet",
    [
        {"identify_by": ["code", "region"], "relationships": [_outlet_relationship("code"), _outlet_relationship("region")]},
        {"extends": ["Store"], "identify_by": ["code"], "relationships": [_outlet_relationship("code")]},
    ],
    ids=["compound", "own-and-inherited"],
)
def test_a_bare_key_is_not_checked_when_one_column_cannot_identify_the_entity(tmp_path: Path, outlet: dict):
    """No single key type to read the column as, so its datatype is not checked."""
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr"), {"name": "Outlet", "type": "EntityType", **outlet}],
        [_key("Outlet")],
        datatype="String",
    )

    model = OssieParser().parse(path)
    assert model.ontology_mappings[0].concept_mappings[0].object_mappings[0].expression is _field(model)


@pytest.mark.parametrize("datatype", ["DateTime", "DateTimeTz"])
def test_a_timestamp_column_can_key_a_datetime_value_type(tmp_path: Path, datatype: str):
    """`DateTimeTz` is read as `DateTime`, as pyrel declares the column."""
    path = _write_mapped_spec(
        tmp_path,
        [{"name": "Opened", "type": "ValueType", "extends": ["DateTime"]}, _keyed_entity("Store", "Opened")],
        [_key("Store")],
        datatype=datatype,
    )

    OssieParser().parse(path)


def test_a_referent_key_must_match_the_column_datatype(tmp_path: Path):
    """A referent mapping reads its column as the identifying role's player."""
    referent = {"referent_mappings": [{"relationship": "nr", "expression": "T.id"}]}
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")],
        [_key("Store", referent)],
        datatype="String",
    )

    with pytest.raises(
        ValueError,
        match=(
            r"^Field 'T\.id' is declared 'String' but this mapping reads it as 'StoreNr', which extends "
            r"'Integer'\. A 'String' column cannot hold 'Integer' values\.$"
        ),
    ):
        OssieParser().parse(path)


def _store_fact(arity: int) -> dict:
    """A unary or ternary relationship of Store, which cannot identify anything."""
    if arity == 1:
        return {"name": "active", "verbalizes": ["{Store} is active"]}
    return {
        "name": "stock",
        "roles": [{"concept": "String"}, {"concept": "Integer"}],
        "verbalizes": ["{Store} stocks {String} in quantity {Integer}"],
    }


def _not_binary(reference: str, name: str, concept: str, arity: int) -> str:
    """The whole error for *reference* naming Store's *name* where *concept* uses it."""
    where = "on" if reference == "identify_by" else "for"
    return (
        rf"^{reference} '{name}' {where} concept '{concept}' refers to 'Store\.{name}' with arity {arity} "
        rf"in ontology 'Demo', but identifying relationships must be binary\.$"
    )


@pytest.mark.parametrize("arity", [1, 3])
@pytest.mark.parametrize("reference", ["identify_by", "referent_mappings"])
def test_only_binary_relationships_can_identify_objects(tmp_path: Path, reference: str, arity: int):
    relationship = _store_fact(arity)
    store = _keyed_entity("Store", "StoreNr", relationship)
    name = relationship["name"]
    mappings = []
    if reference == "identify_by":
        store["identify_by"] = [name]
    else:
        mappings = [_key("Store", {"referent_mappings": [{"relationship": name, "expression": "T.id"}]})]
    path = _write_mapped_spec(tmp_path, [*_KEY_TYPES, store], mappings)

    with pytest.raises(ValueError, match=_not_binary(reference, name, "Store", arity)):
        OssieParser().parse(path)


@pytest.mark.parametrize("arity", [1, 3])
@pytest.mark.parametrize("reference", ["identify_by", "referent_mappings"])
def test_an_inherited_identifier_must_be_binary(tmp_path: Path, reference: str, arity: int):
    """`Outlet` uses a relationship it inherits from `Store`. The error names
    `Outlet`, which holds the bad reference, besides `Store.<name>`.
    """
    relationship = _store_fact(arity)
    name = relationship["name"]
    outlet = {**_keyed_entity("Outlet", "WarehouseNr"), "extends": ["Store"]}
    mappings = []
    if reference == "identify_by":
        outlet["identify_by"] = [name]
    else:
        mappings = [_key("Outlet", {"referent_mappings": [{"relationship": name, "expression": "T.id"}]})]
    concepts = [*_KEY_TYPES, _keyed_entity("Store", "StoreNr", relationship), outlet]
    path = _write_mapped_spec(tmp_path, concepts, mappings)

    with pytest.raises(ValueError, match=_not_binary(reference, name, "Outlet", arity)):
        OssieParser().parse(path)


@pytest.mark.parametrize("arity", [1, 3])
def test_a_nested_referent_must_be_binary(tmp_path: Path, arity: int):
    """`Line` is identified by its number and its store. The nested referent
    that finds the store names a relationship that cannot identify it.
    """
    relationship = _store_fact(arity)
    name = relationship["name"]
    store = {"name": "store", "roles": [{"concept": "Store"}], "verbalizes": ["{Line} is sold in {Store}"]}
    line = {**_keyed_entity("Line", "WarehouseNr", store), "identify_by": ["nr", "store"]}
    referents = {
        "referent_mappings": [
            {"relationship": "nr", "expression": "T.id"},
            {"relationship": "store", "referent_mappings": [{"relationship": name, "expression": "T.id"}]},
        ]
    }
    concepts = [*_KEY_TYPES, _keyed_entity("Store", "StoreNr", relationship), line]
    path = _write_mapped_spec(tmp_path, concepts, [_key("Line", referents)])

    with pytest.raises(ValueError, match=_not_binary("referent_mappings", name, "Store", arity)):
        OssieParser().parse(path)


def _store_with_code(code_mapping: dict, datatype: str) -> list:
    """Store keyed from the untyped `T.key`, its `code` (a `StoreNr`) read from
    `T.id` declared *datatype* through *code_mapping*.
    """
    code = {
        "name": "code",
        "roles": [{"concept": "StoreNr", "name": "c"}],
        "verbalizes": ["{Store} has {StoreNr:c}"],
        "multiplicity": "ManyToOne",
    }
    return [
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr", code)],
        [
            {
                "concept": "Store",
                "link_mappings": [
                    {
                        "object_mapping": {"expression": "T.key"},
                        "children": [{"relationship": "code", "object_mapping": code_mapping}],
                    }
                ],
            }
        ],
        datatype,
    ]


@pytest.mark.parametrize(
    "code_mapping, read_as",
    [
        ({"expression": "T.id"}, "StoreNr"),  # no concept: the role player
        ({"concept": "StoreNr", "expression": "T.id"}, "StoreNr"),  # cast to a custom value type
        ({"concept": "Integer", "expression": "T.id"}, "Integer"),  # a builtin, read as is
    ],
    ids=["no-concept", "custom-value-type", "builtin"],
)
def test_a_concept_does_not_exempt_the_column_from_its_datatype(tmp_path: Path, code_mapping: dict, read_as: str):
    """Naming the type does not make a `String` column hold `Integer`s: even
    the cast `StoreNr(T.id)` needs a column of StoreNr's base type.
    """
    concepts, mappings, datatype = _store_with_code(code_mapping, "String")
    path = _write_mapped_spec(tmp_path, concepts, mappings, datatype=datatype, untyped_columns=("key",))

    with pytest.raises(ValueError, match=rf"^Field 'T\.id' is declared 'String' but this mapping reads it as '{read_as}'"):
        OssieParser().parse(path)


@pytest.mark.parametrize(
    "code_mapping",
    [{"expression": "T.id"}, {"concept": "StoreNr", "expression": "T.id"}, {"concept": "Integer", "expression": "T.id"}],
    ids=["no-concept", "custom-value-type", "builtin"],
)
def test_a_concept_of_the_column_base_type_is_accepted(tmp_path: Path, code_mapping: dict):
    concepts, mappings, datatype = _store_with_code(code_mapping, "Integer")
    path = _write_mapped_spec(tmp_path, concepts, mappings, datatype=datatype, untyped_columns=("key",))

    OssieParser().parse(path)


def test_an_entity_concept_checks_the_column_against_its_key_type(tmp_path: Path):
    """`concept: Store` names the entity the column identifies, so the column
    is read as Store's key type, `StoreNr`, not as `Store`.
    """
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")],
        [_key("Store", {"concept": "Store", "expression": "T.id"})],
        datatype="String",
    )

    with pytest.raises(ValueError, match=r"^Field 'T\.id' is declared 'String' but this mapping reads it as 'StoreNr'"):
        OssieParser().parse(path)


@pytest.mark.parametrize("datatype", [None, "Opaque"], ids=["no-datatype", "opaque"])
def test_a_column_without_a_portable_datatype_is_not_checked(tmp_path: Path, datatype: str | None):
    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _keyed_entity("Store", "StoreNr")],
        [_key("Store", {"concept": "Store", "expression": "T.id"})],
        datatype=datatype,
    )

    OssieParser().parse(path)


# ----- value-type wrappers in mapping expressions ------------------------

_FLAGSHIP_NR = {"name": "FlagshipNr", "type": "ValueType", "extends": ["StoreNr"]}


def _wrapped_key_spec(tmp_path: Path, expression: str, datatype: str | None = "Integer") -> Path:
    return _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, _FLAGSHIP_NR, _keyed_entity("Store", "StoreNr")],
        [_key("Store", {"expression": expression})],
        datatype=datatype,
    )


@pytest.mark.parametrize(
    "expression, datatype",
    [
        ("StoreNr(T.id)", "Integer"),
        ("StoreNr(T.id)", None),  # nothing declared to check against
        ("FlagshipNr(T.id)", "Integer"),  # a subtype of the expected StoreNr
        ("StoreNr(T.id + 1)", "Integer"),  # any mapping expression may be wrapped
    ],
    ids=["qualified", "untyped-column", "subtype", "arithmetic"],
)
def test_a_value_type_wrapper_is_accepted(tmp_path: Path, expression: str, datatype: str | None):
    """`StoreNr(T.id)` reads the column as a `StoreNr`, so it can key Store."""
    model = OssieParser().parse(_wrapped_key_spec(tmp_path, expression, datatype))

    mapping = model.ontology_mappings[0].concept_mappings[0].object_mappings[0]
    assert isinstance(mapping.expression, Formula)
    assert mapping.expression.raw_expr == expression


def test_a_wrapped_column_must_have_the_wrapper_base_type(tmp_path: Path):
    """The wrapper is a cast, not a conversion: a `String` column wrapped in
    `StoreNr` still cannot hold `Integer`s.
    """
    with pytest.raises(
        ValueError,
        match=(
            r"^Field 'T\.id' is declared 'String' but this mapping reads it as 'StoreNr', which extends "
            r"'Integer'\. A 'String' column cannot hold 'Integer' values\.$"
        ),
    ):
        OssieParser().parse(_wrapped_key_spec(tmp_path, "StoreNr(T.id)", "String"))


def test_a_wrapper_must_be_the_type_the_mapping_reads(tmp_path: Path):
    """Store is keyed by `StoreNr`; a `WarehouseNr` is not one, base type or not."""
    with pytest.raises(
        ValueError,
        match=(
            r"^Mapping expression 'WarehouseNr\(T\.id\)' wraps its value as 'WarehouseNr', "
            r"but this mapping reads it as 'StoreNr'\.$"
        ),
    ):
        OssieParser().parse(_wrapped_key_spec(tmp_path, "WarehouseNr(T.id)"))


@pytest.mark.parametrize(
    "expression, message",
    [
        ("Store(T.id)", r"Only a declared value type can wrap a mapping expression, not 'Store'"),
        ("Integer(T.id)", r"Only a declared value type can wrap a mapping expression, not 'Integer'"),
        ("StoreNr(T.id, T.id)", r"The value type 'StoreNr' wraps exactly one expression, got 2"),
        ("StoreNr(T.id) + 1", r"A value-type wrapper must enclose the whole mapping expression"),
        ("StoreNr(StoreNr(T.id))", r"A value-type wrapper must enclose the whole mapping expression"),
    ],
    ids=["entity", "builtin", "two-arguments", "not-whole", "nested"],
)
def test_a_malformed_wrapper_is_rejected(tmp_path: Path, expression: str, message: str):
    with pytest.raises(ValueError, match=message):
        OssieParser().parse(_wrapped_key_spec(tmp_path, expression))


def test_is_primitive_terminates_on_a_cyclic_extends_chain():
    """The property answers rather than exhausting the stack.

    `is_primitive` follows a chain of single-parent `extends` looking for a
    builtin at the root. It used to recurse, so a hand-built cycle raised
    RecursionError from a property — and from inside `OntologyReasoner`, which
    asks it for every concept it ingests. No converter can produce a cycle
    (`spec_to_ossie` rejects them, `palantir_to_ossie` breaks them), but
    `Concept.extend()` is public API.
    """
    a = Concept(name="A", type=ConceptType.ENTITY_TYPE)
    b = Concept(name="B", type=ConceptType.ENTITY_TYPE, extends=[a])
    a.extend(b)  # A extends B extends A

    # No builtin anywhere on the cycle, so neither is primitive.
    assert a.is_primitive is False
    assert b.is_primitive is False


def test_is_primitive_still_follows_a_chain_to_its_builtin_root():
    """The guard must not break the case the property exists for."""
    ontology = OntologyComponent()
    string = ontology.ensure_builtin_concept("String")
    assert string is not None

    code = Concept(name="Code", type=ConceptType.VALUE_TYPE, extends=[string])
    sku = Concept(name="Sku", type=ConceptType.VALUE_TYPE, extends=[code])

    assert code.is_primitive is True
    assert sku.is_primitive is True
    # Two parents is not a chain, so not primitive — unchanged by the guard.
    assert Concept(name="Pair", type=ConceptType.VALUE_TYPE, extends=[code, sku]).is_primitive is False


# ----- Global identifiers -----------------------------------------------

_IRI_SPEC = {
    "version": "0.3.0.dev0",
    "name": "Demo",
    "prefixes": {"foaf": "http://xmlns.com/foaf/0.1/"},
    "concepts": [
        {
            "name": "Person",
            "type": "EntityType",
            "iri": "foaf:Person",
            "identify_by": ["person_name"],
            "relationships": [
                {
                    "name": "person_name",
                    "iri": "foaf:name",
                    "roles": [{"concept": "String"}],
                    "verbalizes": ["{Person} is identified by {String}"],
                    "multiplicity": "OneToOne",
                }
            ],
        }
    ],
}


def test_iri_and_prefixes_survive_a_round_trip(tmp_path: Path):
    """A document that pins its concepts to an external vocabulary must come
    back out carrying the same pins.

    `iri` and `prefixes` are what tie an Ossie ontology to RDF/OWL vocabularies,
    so dropping them silently turns a mapped ontology into an unmapped one.
    """
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump(_IRI_SPEC))

    model = OssieParser().parse(path)

    assert model.prefixes == {"foaf": "http://xmlns.com/foaf/0.1/"}
    person = model.ontology.lookup_concept("Person")
    assert person is not None
    assert person.iri == "foaf:Person"
    person_name = model.ontology.lookup_concept_relationship(person, "person_name")
    assert person_name is not None
    assert person_name.iri == "foaf:name"

    roundtrip_path = tmp_path / "roundtrip.yaml"
    roundtrip_path.write_text(OssieToSpecConverter.convert(model).to_ossie_yaml())
    reparsed = OssieParser().parse(roundtrip_path)

    assert reparsed.prefixes == model.prefixes
    reparsed_person = reparsed.ontology.lookup_concept("Person")
    assert reparsed_person is not None
    assert reparsed_person.iri == "foaf:Person"
    reparsed_name = reparsed.ontology.lookup_concept_relationship(reparsed_person, "person_name")
    assert reparsed_name is not None
    assert reparsed_name.iri == "foaf:name"


def test_a_document_without_iris_dumps_neither_field(tmp_path: Path):
    """Both fields are optional, so a document that declares neither must dump
    exactly as it did before they existed.
    """
    path = _write_spec(tmp_path, [_concept("Gadget")])

    dumped = OssieToSpecConverter.convert(OssieParser().parse(path)).to_ossie_yaml()

    assert "iri:" not in dumped
    assert "prefixes:" not in dumped


# ----- the top-level `sql` of an expression -----------------------------


def test_a_field_with_only_sql_is_read_from_it():
    """Read without its `sql`, such a field had no dialect and fell back to
    the column it is named after.
    """
    expression = spec_to_ossie_expression(OssieExpression(sql="amount * 1.1"))
    field = DatasetField(name="amount_usd", expression=expression)

    assert field_expression(field, ("SNOWFLAKE", "ANSI_SQL")) == "amount * 1.1"


def test_the_top_level_sql_wins_over_an_ossie_sql_entry():
    expression = spec_to_ossie_expression(
        OssieExpression(
            sql="amount * 1.1",
            nonportable_dialects=[
                OssieDialectExpression(dialect="OSSIE_SQL_2026", expression="amount"),
                OssieDialectExpression(dialect="SNOWFLAKE", expression="amount * 1.2"),
            ],
        )
    )

    assert expression.by_dialect("OSSIE_SQL_2026").expression == "amount * 1.1"
    assert expression.primary.expression == "amount * 1.1"
    assert expression.by_dialect("SNOWFLAKE").expression == "amount * 1.2"


def test_a_field_with_only_sql_is_written_back_with_its_expression():
    """Written without its `sql`, such a field was saved as `expression: {}`,
    which the core schema rejects.
    """
    written = ossie_to_spec_expression(spec_to_ossie_expression(OssieExpression(sql="amount * 1.1")))

    assert written.model_dump(exclude_none=True) == {"sql": "amount * 1.1"}


@pytest.mark.parametrize(
    "expression",
    [
        "T.id LIKE 'A%'",
        "T.id ILIKE 'a%'",
        "T.id LIKE 'A%' OR T.id == 'B'",
        "REGEXP_LIKE(T.id, '^[A-Z]+$')",
    ],
)
def test_pattern_matching_mapping_is_rejected(tmp_path: Path, expression: str):
    """Reject pattern matching in mappings until execution is supported."""
    concepts = [
        {"name": "StoreCode", "type": "ValueType", "extends": ["String"]},
        _keyed_entity("Store", "StoreCode"),
    ]
    path = _write_mapped_spec(
        tmp_path,
        concepts,
        [_key("Store", {"expression": expression})],
        datatype="String",
    )

    with pytest.raises(ValueError, match="Pattern matching"):
        OssieParser().parse(path)


@pytest.mark.parametrize(
    "relationship_name, shadowed, expected, exported_name",
    [
        ("order_key", True, "Order.order_key", "order_key"),
        ("Order.order_key", True, "Order.order_key", "order_key"),
        ("Order.order_key", False, "BaseOrder.order_key", "order_key"),
        (
            "BaseOrder.order_key",
            True,
            "BaseOrder.order_key",
            "BaseOrder.order_key",
        ),
        (
            "BaseOrder.order_key",
            False,
            "BaseOrder.order_key",
            "order_key",
        ),
    ],
    ids=[
        "unqualified-child",
        "qualified-child",
        "qualified-inherited",
        "shadowed-parent",
        "unshadowed-parent",
    ],
)
def test_nested_referent_mapping_relationship_name(
    specs_dir: Path,
    tmp_path: Path,
    relationship_name: str,
    shadowed: bool,
    expected: str,
    exported_name: str,
):
    """Nested relationship references preserve identity across a round trip."""
    from copy import deepcopy

    source = specs_dir / "AutoOntologyTPCH.yaml"
    document = yaml.safe_load(source.read_text())

    order = next(c for c in document["concepts"] if c["name"] == "Order")

    order_key = next(r for r in order["relationships"] if r["name"] == "order_key")

    base_key = deepcopy(order_key)
    base_key["verbalizes"] = [v.replace("{Order}", "{BaseOrder}") for v in base_key.get("verbalizes", [])]

    document["concepts"].insert(
        0,
        {
            "name": "BaseOrder",
            "type": order["type"],
            "relationships": [base_key],
        },
    )

    order.setdefault("extends", []).append("BaseOrder")

    if not shadowed:
        order["relationships"].remove(order_key)

    def nested_references(node):
        if isinstance(node, dict):
            if node.get("relationship") == "order":
                for mapping in node.get("referent_mappings") or []:
                    if mapping.get("relationship") in (
                        "order_key",
                        "Order.order_key",
                        "BaseOrder.order_key",
                    ):
                        yield mapping

            for value in node.values():
                yield from nested_references(value)

        elif isinstance(node, list):
            for item in node:
                yield from nested_references(item)

    references = list(nested_references(document))
    assert references

    for mapping in references:
        mapping["relationship"] = relationship_name

    def assert_relationship_identity(model):
        ontology = model.ontology
        order = ontology.lookup_concept("Order")
        assert order is not None

        relationship = ontology.lookup_concept_relationship(order, expected)

        assert relationship is not None
        assert relationship.full_name == expected

        nested_mappings = [
            child
            for om in model.ontology_mappings
            for cm in om.concept_mappings
            if cm.concept.name == "OrderLineItem"
            for obj in cm.object_mappings
            for referent in (obj.referent_mappings or [])
            if referent.relationship.full_name == "OrderLineItem.order"
            for child in (referent.referent_mappings or [])
            if child.relationship.name == "order_key"
        ]

        assert nested_mappings
        assert all(mapping.relationship is relationship for mapping in nested_mappings)

    path = tmp_path / "nested_referent_mapping.yaml"
    path.write_text(yaml.safe_dump(document))

    model = OssieParser().parse(path)
    assert_relationship_identity(model)

    exported = OssieToSpecConverter.convert(model).to_ossie_yaml()

    roundtrip_path = tmp_path / "roundtrip.yaml"
    roundtrip_path.write_text(exported)

    reparsed = OssieParser().parse(roundtrip_path)
    assert_relationship_identity(reparsed)

    exported_references = list(nested_references(yaml.safe_load(exported)))

    assert exported_references
    assert all(mapping["relationship"] == exported_name for mapping in exported_references)


@pytest.mark.parametrize("kind", ["link", "referent"])
@pytest.mark.parametrize("fmt", ["yaml", "json"])
def test_mapping_survives_reordering_parents(tmp_path: Path, kind: str, fmt: str):
    """Editing extends after export must not move either field to the other parent."""
    store = _keyed_entity("Store", "Integer")
    partner = _keyed_entity("Partner", "Integer")
    outlet = {"name": "Outlet", "type": "EntityType", "extends": ["Store", "Partner"]}
    bindings = [("id", "Store.nr"), ("other", "Partner.nr")]
    if kind == "link":
        children = [{"relationship": ref, "object_mapping": {"expression": f"T.{name}"}} for name, ref in bindings]
        mapping = {"concept": "Outlet", "link_mappings": [{"object_mapping": {"expression": "T.key"}, "children": children}]}
    else:
        referents = [{"relationship": ref, "expression": f"T.{name}"} for name, ref in bindings]
        mapping = _key("Outlet", {"referent_mappings": referents})
    path = _write_mapped_spec(tmp_path, [store, partner, outlet], [mapping], datatype="Integer", untyped_columns=("other", "key"))
    model = OssieParser().parse(path)
    path = path.with_suffix(f".{fmt}")
    for _ in range(2):
        spec = OssieToSpecConverter.convert(model)
        document = json.loads(spec.to_ossie_json()) if fmt == "json" else yaml.safe_load(spec.to_ossie_yaml())
        child = next(c for c in document["concepts"] if c["name"] == "Outlet")
        child["extends"].reverse()
        path.write_text(json.dumps(document) if fmt == "json" else yaml.safe_dump(document))
        model = OssieParser().parse(path)
        cm = model.ontology_mappings[0].concept_mappings[0]
        if kind == "link":
            actual = [(link.object_mapping.expression.name, link.relationship.full_name) for link in cm.link_mappings[0].children]
        else:
            actual = [(rm.expression.name, rm.relationship.full_name) for rm in cm.object_mappings[0].referent_mappings]
        assert actual == bindings


@pytest.mark.parametrize(
    "other, expected",
    [("Partner", "Store.nr"), ("Store", "nr"), ("Empty", "nr")],
    ids=["distinct", "diamond", "missing-on-one-branch"],
)
def test_single_mapping_reference_through_inherited_branches(tmp_path: Path, other: str, expected: str):
    """Only distinct declarations require a qualifier, even for a single mapping."""
    concepts = [
        _keyed_entity("Store", "Integer"),
        _keyed_entity("Partner", "Integer"),
        {"name": "Empty", "type": "EntityType"},
        {"name": "Left", "type": "EntityType", "extends": ["Store"]},
        {"name": "Right", "type": "EntityType", "extends": [other]},
        {"name": "Branch", "type": "EntityType", "extends": ["Left", "Right"]},
        {"name": "Outlet", "type": "EntityType", "extends": ["Branch"]},
    ]
    mapping = _key("Outlet", {"referent_mappings": [{"relationship": "Left.nr", "expression": "T.id"}]})
    path = _write_mapped_spec(tmp_path, concepts, [mapping], datatype="Integer")
    document = yaml.safe_load(OssieToSpecConverter.convert(OssieParser().parse(path)).to_ossie_yaml())
    cm = document["ontology_mappings"][0]["concept_mappings"][0]
    assert cm["object_mappings"][0]["referent_mappings"][0]["relationship"] == expected

    branch = next(c for c in document["concepts"] if c["name"] == "Branch")
    branch["extends"].reverse()
    path.write_text(yaml.safe_dump(document))
    model = OssieParser().parse(path)
    obj = model.ontology_mappings[0].concept_mappings[0].object_mappings[0]
    assert obj.referent_mappings[0].relationship.full_name == "Store.nr"


@pytest.mark.parametrize(
    "reference, expected, exported_name",
    [
        ("nr", "Customer.nr", "nr"),
        ("Customer.nr", "Customer.nr", "nr"),
        (
            "BusinessPartner.nr",
            "BusinessPartner.nr",
            "BusinessPartner.nr",
        ),
    ],
    ids=[
        "unqualified-child",
        "qualified-child",
        "shadowed-parent",
    ],
)
def test_identify_by_relationship_roundtrip(
    tmp_path: Path,
    reference: str,
    expected: str,
    exported_name: str,
):
    """Identifier references preserve relationship identity on export."""
    partner = _keyed_entity("BusinessPartner", "String")
    customer = _keyed_entity("Customer", "String")

    customer["extends"] = ["BusinessPartner"]
    customer["identify_by"] = [reference]

    path = _write_mapped_spec(
        tmp_path,
        [partner, customer],
        [_key("Customer")],
        datatype="String",
    )

    def assert_identifier_identity(model):
        ontology = model.ontology
        concept = ontology.lookup_concept("Customer")
        assert concept is not None

        relationship = ontology.lookup_concept_relationship(concept, expected)
        assert relationship is not None
        assert relationship.full_name == expected

        identifiers = list(concept.identify_by.values())
        assert len(identifiers) == 1
        assert identifiers[0] is relationship

    model = OssieParser().parse(path)
    assert_identifier_identity(model)

    exported = OssieToSpecConverter.convert(model).to_ossie_yaml()

    document = yaml.safe_load(exported)
    exported_customer = next(concept for concept in document["concepts"] if concept["name"] == "Customer")

    assert exported_customer["identify_by"] == [exported_name]

    roundtrip_path = tmp_path / "identifier_roundtrip.yaml"
    roundtrip_path.write_text(exported)

    reparsed = OssieParser().parse(roundtrip_path)
    assert_identifier_identity(reparsed)


@pytest.mark.parametrize(
    "reference, shadowed, expected, exported_name",
    [
        ("code", True, "Store.code", "code"),
        ("Store.code", True, "Store.code", "code"),
        ("Store.code", False, "BaseStore.code", "code"),
        (
            "BaseStore.code",
            True,
            "BaseStore.code",
            "BaseStore.code",
        ),
    ],
    ids=[
        "unqualified-child",
        "qualified-child",
        "qualified-inherited",
        "shadowed-parent",
    ],
)
def test_link_mapping_relationship_roundtrip(
    tmp_path: Path,
    reference: str,
    shadowed: bool,
    expected: str,
    exported_name: str,
):
    """Link mappings preserve relationship identity on export."""

    def code_relationship(concept_name):
        return {
            "name": "code",
            "roles": [{"concept": "StoreNr", "name": "c"}],
            "verbalizes": [f"{{{concept_name}}} has {{StoreNr:c}}"],
            "multiplicity": "ManyToOne",
        }

    base = _keyed_entity("BaseStore", "StoreNr", code_relationship("BaseStore"))
    extra = [code_relationship("Store")] if shadowed else []
    store = _keyed_entity("Store", "StoreNr", *extra)
    store["extends"] = ["BaseStore"]

    mappings = [
        {
            "concept": "Store",
            "link_mappings": [
                {
                    "object_mapping": {"expression": "T.key"},
                    "children": [
                        {
                            "relationship": reference,
                            "object_mapping": {"expression": "T.id"},
                        }
                    ],
                }
            ],
        }
    ]

    path = _write_mapped_spec(
        tmp_path,
        [*_KEY_TYPES, base, store],
        mappings,
        datatype="Integer",
        untyped_columns=("key",),
    )

    def assert_link_identity(model):
        ontology = model.ontology
        concept = ontology.lookup_concept("Store")
        assert concept is not None

        relationship = ontology.lookup_concept_relationship(concept, expected)
        assert relationship is not None
        assert relationship.full_name == expected

        concept_mapping = next(cm for om in model.ontology_mappings for cm in om.concept_mappings if cm.concept.name == "Store")

        root = concept_mapping.link_mappings[0]
        assert root.relationship is None
        assert root.children is not None
        assert len(root.children) == 1
        assert root.children[0].relationship is relationship

    model = OssieParser().parse(path)
    assert_link_identity(model)

    exported = OssieToSpecConverter.convert(model).to_ossie_yaml()

    document = yaml.safe_load(exported)

    concept_mapping = next(
        cm for om in document["ontology_mappings"] for cm in om["concept_mappings"] if cm["concept"] == "Store"
    )

    child = concept_mapping["link_mappings"][0]["children"][0]
    assert child["relationship"] == exported_name

    roundtrip_path = tmp_path / "link_roundtrip.yaml"
    roundtrip_path.write_text(exported)

    reparsed = OssieParser().parse(roundtrip_path)
    assert_link_identity(reparsed)


def _item_metrics_spec(tmp_path: Path, *, store_sold_in_for: bool = False) -> Path:
    """The three-level Item → Store → Amount tree from ontology.md."""
    store_relationships = [
        {
            "name": "nr",
            "roles": [{"concept": "Integer"}],
            "verbalizes": ["{Store} is identified by {Integer}"],
            "multiplicity": "OneToOne",
        }
    ]
    if store_sold_in_for:
        store_relationships.append(
            {
                "name": "sold_in_for",
                "roles": [{"concept": "Amount"}],
                "verbalizes": ["{Store} sold_in_for {Amount}"],
                "multiplicity": "ManyToOne",
            }
        )
    document = {
        "version": "0.3.0.dev0",
        "name": "Demo",
        "concepts": [
            {"name": "SkuNr", "type": "ValueType", "extends": ["String"]},
            {"name": "Amount", "type": "ValueType", "extends": ["Decimal"]},
            {
                "name": "Store",
                "type": "EntityType",
                "identify_by": ["nr"],
                "relationships": store_relationships,
            },
            {
                "name": "Item",
                "type": "EntityType",
                "identify_by": ["nr"],
                "relationships": [
                    {
                        "name": "nr",
                        "roles": [{"concept": "SkuNr"}],
                        "multiplicity": "OneToOne",
                        "verbalizes": ["{Item} is identified by {SkuNr}"],
                    },
                    {"name": "active", "verbalizes": ["{Item} is actively sold"]},
                    {
                        "name": "active_in",
                        "roles": [{"concept": "Store"}],
                        "verbalizes": ["{Item} is actively sold in {Store}"],
                    },
                    {
                        "name": "returned_in_for",
                        "roles": [{"concept": "Store"}, {"concept": "Amount"}],
                        "verbalizes": ["{Item} returned in {Store} for {Amount}"],
                        "multiplicity": "ManyToOne",
                    },
                    {
                        "name": "sold_in_for",
                        "roles": [{"concept": "Store"}, {"concept": "Amount"}],
                        "verbalizes": ["{Item} sells in {Store} for {Amount}"],
                        "multiplicity": "ManyToOne",
                    },
                ],
            },
        ],
        "ontology_mappings": [
            {
                "name": "m",
                "semantic_model": {
                    "version": "0.3.0.dev0",
                    "name": "sm",
                    "datasets": [
                        {
                            "name": "METRICS",
                            "source": "metrics",
                            "fields": [
                                {"name": "SKU", "datatype": "String", "expression": {"sql": "sku"}},
                                {"name": "STORE", "datatype": "Integer", "expression": {"sql": "store"}},
                                {"name": "SALES", "datatype": "Decimal", "expression": {"sql": "sales"}},
                                {"name": "RETURNS", "datatype": "Decimal", "expression": {"sql": "returns"}},
                            ],
                        }
                    ],
                },
                "concept_mappings": [
                    {
                        "concept": "Item",
                        "link_mappings": [
                            {
                                "object_mapping": {
                                    "referent_mappings": [{"relationship": "Item.nr", "expression": "METRICS.SKU"}]
                                },
                                "relationship": "active",
                                "children": [
                                    {
                                        "object_mapping": {"concept": "Store", "expression": "METRICS.STORE"},
                                        "relationship": "active_in",
                                        "children": [
                                            {
                                                "object_mapping": {
                                                    "concept": "Amount",
                                                    "expression": "METRICS.SALES",
                                                },
                                                "relationship": "sold_in_for",
                                            },
                                            {
                                                "object_mapping": {
                                                    "concept": "Amount",
                                                    "expression": "METRICS.RETURNS",
                                                },
                                                "relationship": "returned_in_for",
                                            },
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }
    path = tmp_path / "item_metrics.yaml"
    path.write_text(yaml.safe_dump(document))
    return path


def _item_link_leaves(model):
    root = model.ontology_mappings[0].concept_mappings[0].link_mappings[0]
    return root.children[0].children


@pytest.mark.parametrize("store_sold_in_for", [False, True])
def test_three_level_link_mapping_binds_the_mapped_concepts_relationships(tmp_path: Path, store_sold_in_for: bool):
    """Children of active_in name Item's ternary relationships, even if Store has the same name."""
    path = _item_metrics_spec(tmp_path, store_sold_in_for=store_sold_in_for)
    model = OssieParser().parse(path)
    item = model.ontology.lookup_concept("Item")
    sold, returned = _item_link_leaves(model)
    assert sold.relationship is model.ontology.lookup_mapping_relationship(item, "sold_in_for")
    assert returned.relationship is model.ontology.lookup_mapping_relationship(item, "returned_in_for")
    assert sold.relationship.full_name == "Item.sold_in_for"
    assert returned.relationship.full_name == "Item.returned_in_for"

    exported = yaml.safe_load(OssieToSpecConverter.convert(model).to_ossie_yaml())
    leaves = exported["ontology_mappings"][0]["concept_mappings"][0]["link_mappings"][0]["children"][0]["children"]
    assert [leaf["relationship"] for leaf in leaves] == ["sold_in_for", "returned_in_for"]

    roundtrip = tmp_path / "roundtrip.yaml"
    roundtrip.write_text(yaml.safe_dump(exported))
    reparsed = OssieParser().parse(roundtrip)
    sold, returned = _item_link_leaves(reparsed)
    assert sold.relationship.full_name == "Item.sold_in_for"
    assert returned.relationship.full_name == "Item.returned_in_for"
