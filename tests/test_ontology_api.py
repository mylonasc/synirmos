"""An ontology is directly useful without a database, model or artifact lifecycle."""

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError

import pytest
from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.engine import DatalogEngine, ReasoningLimits
from gestaltdb.reasoning.model import Fact

from synirmos import Ontology
from synirmos.extraction.gliner import GlinerExtractor
from synirmos.extraction.gliner_relex import GlinerRelexExtractor
from synirmos.extraction.profiles import allowlist_for_schema
from synirmos.processing.ontology.gliner import gliner_for_release
from synirmos.processing.ontology.vocabulary import _projected_names


@pytest.fixture
def spec():
    return {
        "entities": {
            "Service": {"parents": "Component", "aliases": ["API"], "definition": "A service."},
            "Component": {},
        },
        "relations": {
            "dependsOn": {
                "domain": "Component",
                "range": "Component",
                "definition": "An explicit dependency.",
                "entailment": {"inverse_of": "onto:supports"},
            },
            "supports": {"domain": "Component", "range": "Component"},
        },
    }


def test_simple_names_constraints_shared_vocabulary_and_detached_input(spec):
    ontology = Ontology.from_dict(spec)
    assert ontology.schema.allowed_classes == ("onto:component", "onto:service")
    assert ontology.schema.allowed_predicates == ("onto:depends_on", "onto:supports")
    ontology.schema.check_predicate("onto:depends_on", "onto:service", "onto:component")
    assert ontology.vocabulary.entity_labels() == {
        "onto:component": "component",
        "onto:service": "service",
    }
    assert ontology.vocabulary.relation_labels()["onto:depends_on"] == "depends on"
    assert ontology.vocabulary.aliases()["onto:service"] == ("Service", "API")
    assert ontology.vocabulary.classes[1].parent_ids == ("onto:component",)
    options = ontology.vocabulary.extractor_options()
    assert options["label_descriptions"] == {"onto:service": "A service."}
    options["label_descriptions"].clear()
    spec["entities"]["Service"]["aliases"].clear()
    assert ontology.vocabulary.aliases()["onto:service"] == ("Service", "API")
    assert ontology.vocabulary.extractor_options()["label_descriptions"]
    with pytest.raises(FrozenInstanceError):
        ontology._release = None


def test_compilation_is_reused_and_inference_does_not_replace_validation(spec, monkeypatch):
    from synirmos.ontology import NativeOntologyCompiler

    ontology = Ontology.from_dict(spec)
    compile_native = NativeOntologyCompiler.compile
    calls = []

    def counted(self, release):
        calls.append(release.fingerprint)
        return compile_native(self, release)

    monkeypatch.setattr(NativeOntologyCompiler, "compile", counted)
    assert ontology.compiled is ontology.compiled
    assert ontology.schema is ontology.compiled.schema
    result = DatalogEngine().evaluate(
        ontology.compiled.native.program,
        [
            Fact("gw", TYPE_PREDICATE, "onto:service"),
            Fact("gw", "onto:depends_on", "keycloak"),
        ],
        limits=ReasoningLimits(),
    )
    assert Fact("gw", TYPE_PREDICATE, "onto:component") in result.facts
    assert Fact("keycloak", "onto:supports", "gw") in result.facts
    assert len(calls) == 1
    with pytest.raises(ValueError):
        ontology.schema.check_predicate("onto:depends_on", "onto:unknown", "onto:component")


def test_existing_extractors_use_the_same_vocabulary_without_loading_models(spec):
    ontology = Ontology.from_dict(spec)
    options = ontology.vocabulary.extractor_options()
    gliner = GlinerExtractor(ontology.schema, device="cpu", **options)
    relex = GlinerRelexExtractor(ontology.schema, device="cpu", **options)
    assert gliner.schema.fingerprint == relex.schema.fingerprint == ontology.schema.fingerprint
    assert set(allowlist_for_schema(ontology.schema)[0]) == set(options["class_labels"])
    assert (
        gliner.task_spec.config_fingerprint
        == gliner_for_release(ontology._release, device="cpu").task_spec.config_fingerprint
    )
    without = GlinerExtractor(
        ontology.schema, device="cpu", **ontology.vocabulary.extractor_options(descriptions=False)
    )
    assert gliner.task_spec.config_fingerprint != without.task_spec.config_fingerprint
    assert ontology.vocabulary.extractor_options(descriptions=False)["predicate_descriptions"] == {}


def test_definition_identity_changes_with_meaning_not_mapping_order(spec):
    before = deepcopy(spec)
    first = Ontology.from_dict(spec)
    spec["entities"] = dict(reversed(spec["entities"].items()))
    assert Ontology.from_dict(spec).fingerprint == first.fingerprint
    assert spec == before
    spec["entities"]["Service"]["aliases"].append("Endpoint")
    updated = Ontology.from_dict(spec)
    assert updated.fingerprint != first.fingerprint
    # Aliases affect linking, not allowed predicates; existing extraction plans stay immutable.
    assert updated.schema.fingerprint == first.schema.fingerprint
    assert updated.vocabulary.aliases() != first.vocabulary.aliases()


def test_alternative_domains_are_not_native_conjunctive_type_assertions():
    ontology = Ontology.from_dict(
        {
            "entities": ["Person", "Organization", "Asset"],
            "relations": {"owns": {"domain": ["Person", "Organization"], "range": "Asset"}},
        }
    )
    assert set(ontology.schema.domains.get("onto:owns")) == {"onto:person", "onto:organization"}
    result = DatalogEngine().evaluate(
        ontology.compiled.native.program,
        [Fact("owner", "onto:owns", "asset")],
        limits=ReasoningLimits(),
    )
    assert Fact("owner", TYPE_PREDICATE, "onto:person") not in result.facts
    assert Fact("owner", TYPE_PREDICATE, "onto:organization") not in result.facts
    assert Fact("asset", TYPE_PREDICATE, "onto:asset") in result.facts


@pytest.mark.parametrize(
    "definition",
    [
        {"entities": ["Person", "Person"]},
        {"entities": ["SoftwareComponent", "software_component"]},
        {"entities": ["onto:BadId"]},
        {"entities": ["Person"], "relations": {"worksFor": {"range": "Missing"}}},
        {"entities": {"A": {"parents": "Missing"}}},
        {"entities": {"A": {"parents": [], "parent_ids": []}}},
        {"entities": {"A": {"unknown": "value"}}},
        {"entities": {"A": {"class_id": "onto:b"}}},
        {"entities": ["Person"], "relations": {"owns": {"domain": "Person", "domains": []}}},
        {"entities": ["Person"], "relations": {"owns": {"domain": [1]}}},
        {"entities": {"A": {"aliases": ["B"]}, "B": {}}},
        {"ontology": "unsupported"},
    ],
)
def test_invalid_definitions_fail_instead_of_dropping_constraints(definition):
    with pytest.raises(ValueError):
        Ontology.from_dict(definition)


def test_load_bounded_local_files_and_reject_remote_imports(tmp_path):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps({"entities": ["Person"]}))
    assert (
        Ontology.load(path).fingerprint == Ontology.from_dict({"entities": ["Person"]}).fingerprint
    )
    with pytest.raises(ValueError, match="max_bytes"):
        Ontology.load(path, max_bytes=2)
    with pytest.raises(ValueError, match="positive"):
        Ontology.load(path, max_bytes=True)
    path.write_text('{"entities": [], "entities": ["Person"]}')
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        Ontology.load(path)
    with pytest.raises(ValueError, match="regular file"):
        Ontology.load(tmp_path / "absent.ttl")
    with pytest.raises(ValueError, match="Expected .json"):
        Ontology.load(tmp_path / "schema.yaml")
    path = tmp_path / "schema.ttl"
    path.write_text("""@prefix ex: <https://example.test/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:person a owl:Class ; rdfs:label "Person" .""")
    loaded = Ontology.load(path, base_iri="https://example.test/")
    assert loaded.fingerprint == Ontology.from_dict({"entities": ["Person"]}).fingerprint
    path.write_text(path.read_text() + "\nex:ontology owl:imports <https://example.test/remote> .")
    with pytest.raises(ValueError):
        Ontology.load(path, base_iri="https://example.test/")


def test_model_view_collision_and_bad_options_are_explicit():
    with pytest.raises(ValueError, match="collision"):
        _projected_names({"onto:a": "hasName", "onto:b": "has name"})
    with pytest.raises(ValueError, match="booleans"):
        Ontology.from_dict({}).vocabulary.extractor_options(descriptions="yes")


def test_no_artifact_roundtrip_and_canonical_input_keeps_ids(monkeypatch):
    from synirmos.processing.ontology.document import OntologyDocument

    def forbidden(*args, **kwargs):
        pytest.fail("ordinary ontology construction used an artifact round trip")

    monkeypatch.setattr(OntologyDocument, "from_registry", forbidden)
    ontology = Ontology.from_dict(
        {
            "entities": {"onto:person": {"name": "Person"}},
            "relations": {},
        }
    )
    assert ontology.schema.allowed_classes == ("onto:person",)
    assert ontology.vocabulary.aliases() == {"onto:person": ("Person",)}
