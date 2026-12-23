"""Offline regression tests for the multi-chunk Aurora extraction benchmark harness."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.documents import SourceSpan
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
)


def _load_benchmark():
    path = Path(__file__).resolve().parents[1] / "extraction_benchmark" / "benchmark.py"
    spec = importlib.util.spec_from_file_location("synirmos_extraction_benchmark", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _OracleExtractor:
    """Deterministic gold extractor verifying 1.0/1.0 scoring and progressive linking."""

    def __init__(self, chapters):
        self._chapters = chapters

    def task_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="bench:oracle",
            implementation_version="1",
            config_fingerprint=json_fingerprint("oracle"),
        )

    def model_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="bench:oracle-model",
            implementation_version="1",
            config_fingerprint=json_fingerprint("oracle-model"),
        )

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        subject = operation.subject
        text = subject.text
        claims = next(
            (c for heading, _, c in self._chapters if text.startswith(f"# {heading}\n")),
            (),
        )
        raw_entities = dict.fromkeys(item for left, _, right, _ in claims for item in (left, right))
        keys = {item: f"e{i}" for i, item in enumerate(raw_entities)}

        def _span(quote: str) -> EvidenceSpan:
            idx = text.index(quote)
            enc = subject.revision.encoding
            start = subject.span.start + len(text[:idx].encode(enc))
            end = start + len(quote.encode(enc))
            return EvidenceSpan(
                span=SourceSpan(
                    revision_id=subject.span.revision_id,
                    content=subject.span.content,
                    start=start,
                    end=end,
                ),
                quote=quote,
                encoding=enc,
            )

        entities = tuple(
            EntityCandidate(
                operation_id=operation.operation_id,
                local_key=keys[(name, cls)],
                name=name,
                class_id=cls,
                evidence=(_span(name),),
            )
            for name, cls in raw_entities
        )
        relations = tuple(
            RelationCandidate(
                operation_id=operation.operation_id,
                local_key=f"r{i}",
                subject_key=keys[left],
                predicate_id=pred,
                object_key=keys[right],
                evidence=(_span(quote),),
            )
            for i, (left, pred, right, quote) in enumerate(claims)
        )
        return ExtractionCandidates(
            operation=operation, run_id=run_id, entities=entities, relations=relations
        )


def test_benchmark_harness_scores_oracle_and_lexical_deterministically():
    bench = _load_benchmark()
    assert bench.normalize_surface("The Aurora method") == "aurora method"
    assert bench.normalize_surface("  Ada   Vale ") == "ada vale"

    def oracle_builder(_release, shared, _known, _root):
        if shared is None:
            return _OracleExtractor(bench.CHAPTERS)
        return shared, None

    oracle = bench.run_strategy(
        strategy_name="oracle",
        model_label="Deterministic gold oracle",
        build_extractor=oracle_builder,
        progressive_context=True,
    )
    assert oracle.entity_precision == 1.0
    assert oracle.entity_recall == 1.0
    assert oracle.entity_f1 == 1.0
    assert oracle.relation_precision == 1.0
    assert oracle.relation_recall == 1.0
    assert oracle.relation_f1 == 1.0
    assert oracle.published_canonical_entities == 7
    assert oracle.published_supports == 12
    assert oracle.total_linked_mentions == 11
    assert oracle.total_validation_gaps == 0

    lexical = bench.run_strategy(
        strategy_name="lexical",
        model_label="CapitalizedMentionFake",
        build_extractor=bench._lexical_builder(),
        progressive_context=True,
    )
    table = bench.format_markdown_table([oracle, lexical])
    assert "| `oracle` |" in table
    assert "| `lexical` |" in table
    assert "7/7 · 12/12" in table
