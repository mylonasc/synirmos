"""Heuristic extraction through the neutral validation pipeline."""

from __future__ import annotations

from kg_studio.documents import create_document
from kg_studio.models import ClassSpec, PredicateSpec, RunConfig
from kg_studio.pipeline import run_pipeline


def _config() -> RunConfig:
    return RunConfig(
        ner_strategy="heuristic",
        resolution_strategy="normalized",
        classes=[
            ClassSpec(id="onto:person", name="Person"),
            ClassSpec(id="onto:organization", name="Organisation"),
            ClassSpec(id="onto:location", name="Location"),
            ClassSpec(id="onto:product", name="Product"),
            ClassSpec(id="onto:metric", name="Metric"),
        ],
        predicates=[
            PredicateSpec(
                id="onto:works_for",
                name="works for",
                subject_classes=["onto:person"],
                object_classes=["onto:organization"],
            ),
            PredicateSpec(
                id="onto:located_in",
                name="located in",
                subject_classes=["onto:organization"],
                object_classes=["onto:location"],
            ),
            PredicateSpec(
                id="onto:leads",
                name="leads",
                subject_classes=["onto:person"],
                object_classes=["onto:product"],
            ),
            PredicateSpec(
                id="onto:measured_by",
                name="measured by",
                subject_classes=["onto:product"],
                object_classes=["onto:metric"],
            ),
        ],
    )


def test_heuristic_pipeline_produces_grounded_entities_and_relations() -> None:
    text = (
        "Alice Johnson works for Acme Corporation in Berlin. Alice Johnson leads the "
        "Atlas project. Acme Corporation is based in Berlin and employs Bob Smith. "
        "Bob Smith works for Acme Corporation. The Atlas project is a product "
        "measured by Revenue."
    )
    document = create_document(text, title="Heuristic", media_type="text/plain")

    result = run_pipeline(document, _config(), run_id="run-test")

    entities = {(item["name"], item["class_id"]) for item in result["entities"]}
    assert entities == {
        ("Alice Johnson", "onto:person"),
        ("Bob Smith", "onto:person"),
        ("Acme Corporation", "onto:organization"),
        ("Berlin", "onto:location"),
        ("Atlas", "onto:product"),
        ("Revenue", "onto:metric"),
    }
    relations = {
        (item["subject_name"], item["predicate_id"], item["object_name"])
        for item in result["relations"]
    }
    assert relations == {
        ("Alice Johnson", "onto:works_for", "Acme Corporation"),
        ("Bob Smith", "onto:works_for", "Acme Corporation"),
        ("Acme Corporation", "onto:located_in", "Berlin"),
        ("Alice Johnson", "onto:leads", "Atlas"),
        ("Atlas", "onto:measured_by", "Revenue"),
    }
    # Every mention must remain inside the captured text so the browser can
    # highlight it without guessing.
    for mention in result["mentions"]:
        assert 0 <= mention["char_start"] < mention["char_end"] <= len(text)
        assert text[mention["char_start"] : mention["char_end"]] == mention["quote"]
    assert result["diagnostics"]["coverage_gap_count"] == 0
    assert result["graph"]["nodes"]
    assert result["disclaimer"]


def test_manual_mentions_and_relations_are_applied_on_the_next_run() -> None:
    text = "Alice Johnson works for Acme Corporation."
    document = create_document(text, title="Manual", media_type="text/plain")
    first = run_pipeline(document, _config(), run_id="run-first")
    alice = next(item for item in first["extraction_entities"] if item["name"] == "Alice Johnson")
    acme = next(item for item in first["extraction_entities"] if item["name"] == "Acme Corporation")

    from kg_studio.documents import add_mention_annotation, add_relation_annotation

    add_mention_annotation(
        document,
        name="Alice Johnson",
        class_id="onto:person",
        char_start=0,
        char_end=len("Alice Johnson"),
    )
    add_relation_annotation(
        document,
        subject_id=alice["id"],
        object_id=acme["id"],
        predicate_id="onto:works_for",
        quote=text,
    )

    result = run_pipeline(document, _config(), run_id="run-second")

    assert result["diagnostics"]["manual_mention_count"] >= 1
    assert any("manual" in item["source"] for item in result["mentions"])
    works_for = next(
        item for item in result["relations"] if item["predicate_id"] == "onto:works_for"
    )
    assert works_for["subject_name"] == "Alice Johnson"
    assert works_for["object_name"] == "Acme Corporation"
    assert "manual" in works_for["source"]


def test_ollama_relation_span_rejects_ambiguous_repeated_text() -> None:
    from kg_studio.strategies.ollama import _relation_span

    repeated = "Ada works for Harbor. Later, Ada works for Harbor."
    assert _relation_span(repeated, "Ada", "Harbor", "Ada works for Harbor") is None
    unique = "Ada works for Harbor."
    assert _relation_span(unique, "Ada", "Harbor", "Ada works for Harbor") == (0, 20)
