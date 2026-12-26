"""Single-machine scale & reliability stress harness for Synirmos (Epic #191, S1).

Runs realistic, fast, deterministic local workloads without waiting on slow CPU
OCR or live LLM calls, streaming Synirmos's own stage-contextualized pipeline
logs (``kb.ingest``, ``kb.pipeline``, ``kb.sync_index``, ``kb.retrieve``,
``integrations.docling``, ``indexing.lancedb``) so inner-pipeline timings,
record counts, and limit hits are immediately visible.

Usage:
    python scripts/stress_scale.py --tier smoke
    python scripts/stress_scale.py --tier medium --workload docling-pdf --log-level DEBUG
    python scripts/stress_scale.py --tier medium --json-out /tmp/scale-baseline.json
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import resource
import sys
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread
from time import perf_counter, sleep
from typing import Any, Literal

import httpx

from synirmos import (
    IngestCancelledError,
    IngestProgress,
    KnowledgeBase,
    Ontology,
    Pipeline,
    configure_logging,
    get_logger,
    log_stage,
)
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import DocumentLimits, TextDocument
from synirmos.core.graph import WriteLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.enrichment import ParserRegistry
from synirmos.integrations.docling import (
    DoclingConvertOptions,
    DoclingServeClient,
    DoclingServeConfig,
    docling_batches,
)
from synirmos.sources.text_document import capture_binary, capture_bytes, capture_file

Tier = Literal["smoke", "medium", "large"]
_LOGGER = get_logger("stress_scale")
_REPO_ROOT = Path(__file__).resolve().parents[1]
_HOUND_ASSET = (
    _REPO_ROOT
    / "apps"
    / "kg-onto-studio-full"
    / "src"
    / "kg_onto_studio_full"
    / "assets"
    / "hound_of_the_baskervilles.txt"
)

TIER_CONFIG: dict[Tier, dict[str, int]] = {
    "smoke": {
        "pdf_mib": 3,
        "pdf_pages": 20,
        "repo_files": 10,
        "novel_chapters": 4,
        "churn_docs": 20,
    },
    "medium": {
        "pdf_mib": 10,
        "pdf_pages": 60,
        "repo_files": 40,
        "novel_chapters": 15,
        "churn_docs": 80,
    },
    "large": {
        "pdf_mib": 25,
        "pdf_pages": 150,
        "repo_files": 120,
        "novel_chapters": 45,
        "churn_docs": 240,
    },
}


@dataclass
class WorkloadOutcome:
    workload: str
    tier: str
    ok: bool
    elapsed_seconds: float
    peak_rss_mib: float
    disk_bytes: int
    metrics: dict[str, Any] = field(default_factory=dict)
    checks: dict[str, bool] = field(default_factory=dict)
    observed_limits: list[str] = field(default_factory=list)
    error: str | None = None


def _rag_available() -> bool:
    return find_spec("lancedb") is not None


def _dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _peak_rss_mib() -> float:
    # Linux ru_maxrss is in KiB.
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


def _architecture_ontology() -> Ontology:
    return Ontology.from_dict(
        {
            "entities": {
                "Component": {},
                "Service": {"parents": ["Component"]},
            },
            "relations": {
                "REQUIRES": {
                    "domain": "Component",
                    "range": "Component",
                    "inverse_of": "SUPPORTS",
                },
                "SUPPORTS": {"domain": "Component", "range": "Component"},
            },
        }
    )


_RE_DEPENDS = re.compile(
    r"\b([A-Z][A-Za-z0-9_-]+)\s+(?:depends on|requires)\s+([A-Z][A-Za-z0-9_-]+)\b"
)


def _architecture_extractor(passage, _schema, _context):
    entities: dict[str, dict[str, str]] = {}
    relations: list[dict[str, str]] = []
    for match in _RE_DEPENDS.finditer(passage.text):
        left, right = match.group(1), match.group(2)
        right_label = (
            "Service"
            if right.endswith(("Service", "Gateway", "Router", "Collector"))
            else "Component"
        )
        entities[left] = {"name": left, "label": "Service", "quote": left}
        if right not in entities or entities[right]["label"] == "Component":
            entities[right] = {"name": right, "label": right_label, "quote": right}
        relations.append(
            {
                "subject": left,
                "predicate": "REQUIRES",
                "object": right,
                "quote": match.group(0),
            }
        )
    return {"entities": list(entities.values()), "relations": relations}


def _synthetic_pdf_bytes(target_mib: int) -> bytes:
    header = b"%PDF-1.7\n% synthetic scale test payload\n"
    trailer = b"\n%%EOF\n"
    pad_len = max(0, target_mib * 1024 * 1024 - len(header) - len(trailer))
    return header + (b"%" + b"A" * 78 + b"\n") * (pad_len // 80) + b"A" * (pad_len % 80) + trailer


def _synthetic_docling_payload(filename: str, pages: int) -> dict[str, Any]:
    """Deterministic multi-page Docling JSON payload with sections, paragraphs, tables, figures."""
    pages_map = {str(p): {"page_no": p} for p in range(1, pages + 1)}
    texts: list[dict[str, Any]] = [
        {
            "self_ref": "#/texts/0",
            "label": "title",
            "text": f"System Architecture Specification ({pages} pages)",
            "prov": [{"page_no": 1, "bbox": {"l": 40, "t": 750, "r": 540, "b": 720}}],
        }
    ]
    tables: list[dict[str, Any]] = []
    pictures: list[dict[str, Any]] = []
    md_lines = [f"# System Architecture Specification ({pages} pages)", ""]

    text_idx = 1
    for p in range(1, pages + 1):
        svc = f"EdgeService{p}"
        dep = f"CoreStore{(p % 8) + 1}"
        if p % 5 == 1:
            heading = f"Section {p}: Regional Cluster {(p // 5) + 1}"
            texts.append(
                {
                    "self_ref": f"#/texts/{text_idx}",
                    "label": "section_header",
                    "text": heading,
                    "prov": [{"page_no": p, "bbox": {"l": 40, "t": 700, "r": 500, "b": 680}}],
                }
            )
            text_idx += 1
            md_lines.extend([f"## {heading}", ""])

        para = (
            f"On page {p}, {svc} depends on {dep} for durable state and "
            f"{svc} depends on AuthGateway for token verification."
        )
        texts.append(
            {
                "self_ref": f"#/texts/{text_idx}",
                "label": "text",
                "text": para,
                "prov": [{"page_no": p, "bbox": {"l": 40, "t": 640, "r": 540, "b": 580}}],
            }
        )
        text_idx += 1
        md_lines.extend([para, ""])

        if p % 10 == 0:
            t_idx = len(tables)
            tables.append(
                {
                    "self_ref": f"#/tables/{t_idx}",
                    "prov": [{"page_no": p, "bbox": {"l": 40, "t": 500, "r": 540, "b": 380}}],
                    "data": {
                        "grid": [
                            [{"text": "Service"}, {"text": "Dependency"}, {"text": "Page"}],
                            [{"text": svc}, {"text": dep}, {"text": str(p)}],
                        ]
                    },
                }
            )
        if p % 15 == 0:
            pic_idx = len(pictures)
            pictures.append(
                {
                    "self_ref": f"#/pictures/{pic_idx}",
                    "prov": [{"page_no": p, "bbox": {"l": 60, "t": 340, "r": 480, "b": 180}}],
                    "captions": [{"text": f"Figure {pic_idx + 1}: Topology on page {p}"}],
                }
            )

    return {
        "status": "success",
        "processing_time": 0.05,
        "errors": [],
        "document": {
            "filename": filename,
            "md_content": "\n".join(md_lines),
            "json_content": {
                "pages": pages_map,
                "texts": texts,
                "tables": tables,
                "pictures": pictures,
            },
        },
    }


def run_docling_pdf(tier: Tier, root: Path) -> WorkloadOutcome:
    """Stress Docling PDF capture, enrichment, batched/large write, sync, and retrieval."""
    cfg = TIER_CONFIG[tier]
    pdf_mib = cfg["pdf_mib"]
    pages = cfg["pdf_pages"]
    t0 = perf_counter()
    observed_limits: list[str] = []
    checks: dict[str, bool] = {}

    filename = f"spec-{pages}p-{pdf_mib}mib.pdf"
    raw_pdf = _synthetic_pdf_bytes(pdf_mib)
    payload = _synthetic_docling_payload(filename, pages)
    at = datetime.now(UTC)
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    doc_ref = TextDocument(key=SourceKey(source_instance="stress:pdf", native_key=filename))

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        if request.url.path == "/v1/convert/file":
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    with log_stage("stress.docling_pdf", tier=tier, pdf_mib=pdf_mib, pages=pages):
        # Capture using explicit binary artifact limits (50 MiB default) and convert once
        # into page-bounded batches so even 60-150 page PDFs fit inside default WriteLimits().
        captured = capture_binary(
            raw_pdf,
            document=doc_ref,
            media_type="application/pdf",
            timing=timing,
            limits=DocumentLimits.for_binary(max_content_bytes=max(50, pdf_mib + 1) * 1024 * 1024),
        )
        ontology = _architecture_ontology()
        embeddings = HashEmbeddings(dimension=64) if _rag_available() else None
        transport = httpx.MockTransport(_mock_handler)
        client_cfg = DoclingServeConfig(max_file_bytes=max(50, pdf_mib + 1) * 1024 * 1024)
        pipeline = Pipeline(extractor=_architecture_extractor, context="none")

        total_entities = 0
        total_relationships = 0
        total_passages = 0
        all_diagnostics: list[str] = []
        all_rejected: list[str] = []

        with (
            DoclingServeClient(client_cfg, transport=transport) as docling,
            KnowledgeBase.open(root, ontology=ontology, embeddings=embeddings) as kb,
        ):
            conversion, batches = docling_batches(
                captured,
                docling,
                options=DoclingConvertOptions(to_formats=("md", "json")),
                document_key=filename,
                max_pages_per_batch=10,
            )
            for batch in batches:
                report = kb.ingest(
                    batch,
                    observed_at=at,
                    pipeline=pipeline,
                    metadata={"project": "Spec"},
                )
                total_entities += report.entities
                total_relationships += report.relationships
                total_passages += report.passages
                all_diagnostics.extend(report.diagnostics)
                all_rejected.extend(report.rejected)

            doc_nodes = list(kb.cypher("MATCH (d:Document) RETURN id(d) AS id"))
            checks["single_canonical_document"] = len(doc_nodes) == 1
            checks["converted_markdown_available"] = bool((conversion.markdown or "").strip())
            checks["ingested_sections_and_tables"] = total_passages >= max(1, pages // 5)
            checks["no_rejected_candidates"] = len(all_rejected) == 0

            sync_info: dict[str, Any] = {}
            if embeddings is not None:
                kb.sync_index()
                if kb.last_sync is not None:
                    sync_info = {
                        "mode": kb.last_sync.mode,
                        "written_rows": kb.last_sync.written_rows,
                        "embedded": kb.last_sync.embedded_items,
                    }

            target_svc = f"EdgeService{pages}"
            ans = kb.retrieve(
                target_svc,
                mode="hybrid" if embeddings is not None else "graph",
                filters={"project": "Spec"},
                entity_types=["Component"],
                reasoning=True,
            )
            inferred_preds = {inf.predicate for inf in ans.inferences}
            checks["retrieved_last_page_entity"] = any(e.name == target_svc for e in ans.entities)
            checks["inverse_reasoning_supports"] = "SUPPORTS" in inferred_preds

            metrics = {
                "pdf_bytes": len(raw_pdf),
                "pages": pages,
                "batches": len(batches),
                "entities": total_entities,
                "relationships": total_relationships,
                "passages": total_passages,
                "diagnostics": all_diagnostics,
                "sync": sync_info,
                "retrieved_entities": len(ans.entities),
                "retrieved_inferences": len(ans.inferences),
            }

    return WorkloadOutcome(
        workload="docling-pdf",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics=metrics,
        checks=checks,
        observed_limits=observed_limits,
    )


def run_repo_corpus(tier: Tier, root: Path) -> WorkloadOutcome:
    """Stress kb.ingest_many() + ParserRegistry on real Python & Markdown files in this repo."""
    cfg = TIER_CONFIG[tier]
    target_files = cfg["repo_files"]
    t0 = perf_counter()
    checks: dict[str, bool] = {}
    observed_limits: list[str] = []

    candidates: list[Path] = []
    for sub, pattern in (("src/synirmos", "*.py"), ("docs", "*.md")):
        base = _REPO_ROOT / sub
        if base.is_dir():
            candidates.extend(sorted(base.rglob(pattern)))
    selected = candidates[:target_files]

    at = datetime.now(UTC)
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    captures = []
    for file_path in selected:
        rel = file_path.relative_to(_REPO_ROOT).as_posix()
        media = "text/markdown" if rel.endswith(".md") else "text/x-python"
        doc = TextDocument(key=SourceKey(source_instance="stress:repo", native_key=rel), title=rel)
        captures.append(
            capture_file(_REPO_ROOT, rel, document=doc, timing=timing, media_type=media)
        )

    with log_stage("stress.repo_corpus", tier=tier, files=len(captures)):
        embeddings = HashEmbeddings(dimension=64) if _rag_available() else None
        registry = ParserRegistry.default()
        write_limits = WriteLimits(max_records=2048, max_payload_bytes=8 * 1024 * 1024)
        with KnowledgeBase.open(root, embeddings=embeddings) as kb:
            report = kb.ingest_many(
                captures,
                registry=registry,
                metadata={"repository": "synirmos"},
                max_observations=max(256, len(captures) + 1),
                limits=write_limits,
            )
            checks["ingested_files"] = report.observations > 0 and report.skipped == 0

            sync_info: dict[str, Any] = {}
            if embeddings is not None:
                kb.sync_index()
                if kb.last_sync is not None:
                    sync_info = {
                        "mode": kb.last_sync.mode,
                        "written_rows": kb.last_sync.written_rows,
                        "storage_bytes": kb.last_sync.storage_bytes,
                    }

            ans = kb.retrieve(
                "KnowledgeBase",
                mode="lexical" if embeddings is not None else "graph",
                filters={"repository": "synirmos"},
                top_k=5,
            )
            checks["retrieved_results"] = (len(ans.passages) + len(ans.entities)) > 0

            metrics = {
                "selected_files": len(captures),
                "observations": report.observations,
                "entities": report.entities,
                "relationships": report.relationships,
                "passages": report.passages,
                "diagnostics": list(report.diagnostics),
                "sync": sync_info,
                "retrieved_passages": len(ans.passages),
                "retrieved_entities": len(ans.entities),
            }

    return WorkloadOutcome(
        workload="repo-corpus",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics=metrics,
        checks=checks,
        observed_limits=observed_limits,
    )


_NARRATIVE_CHARACTERS = (
    "Sherlock Holmes",
    "Holmes",
    "Watson",
    "Sir Henry",
    "Baskerville",
    "Stapleton",
    "Barrymore",
    "Mortimer",
)
_NARRATIVE_LOCATIONS = ("Baskerville Hall", "Dartmoor", "London", "Grimpen Mire", "Devonshire")


def _narrative_ontology() -> Ontology:
    return Ontology.from_dict(
        {
            "entities": {"Character": {}, "Location": {}},
            "relations": {
                "ASSOCIATED_WITH": {"domain": "Character", "range": "Character"},
                "LOCATED_IN": {"domain": "Character", "range": "Location"},
            },
        }
    )


def _narrative_extractor(passage, _schema, _context):
    text = passage.text
    chars = [name for name in _NARRATIVE_CHARACTERS if name in text]
    locs = [loc for loc in _NARRATIVE_LOCATIONS if loc in text]
    # Canonicalize "Holmes" into "Sherlock Holmes" only when both appear so quotes stay verbatim.
    if "Sherlock Holmes" in chars and "Holmes" in chars:
        chars.remove("Holmes")
    entities = [{"name": c, "label": "Character", "quote": c} for c in chars] + [
        {"name": loc, "label": "Location", "quote": loc} for loc in locs
    ]
    relations: list[dict[str, str]] = []
    if len(chars) >= 2:
        relations.append(
            {
                "subject": chars[0],
                "predicate": "ASSOCIATED_WITH",
                "object": chars[1],
                "quote": chars[0],
            }
        )
    if chars and locs:
        relations.append(
            {
                "subject": chars[0],
                "predicate": "LOCATED_IN",
                "object": locs[0],
                "quote": locs[0],
            }
        )
    return {"entities": entities, "relations": relations}


def _load_narrative_chapters(count: int) -> list[tuple[str, str]]:
    if _HOUND_ASSET.is_file():
        raw = _HOUND_ASSET.read_text(encoding="utf-8")
        pattern = re.compile(r"^Chapter (\d+)\.\n(.+)$", re.MULTILINE)
        matches = list(pattern.finditer(raw))
        base: list[tuple[str, str]] = []
        for idx, m in enumerate(matches):
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
            base.append((f"hound-ch{m.group(1)}", raw[start:end].strip()))
        out: list[tuple[str, str]] = []
        for i in range(count):
            key, body = base[i % len(base)]
            suffix = "" if i < len(base) else f"-vol{(i // len(base)) + 1}"
            out.append((f"{key}{suffix}", body))
        return out
    return [
        (
            f"chapter-{i + 1}",
            f"Chapter {i + 1}: Sherlock Holmes met Watson and Mortimer at Baskerville Hall on Dartmoor.",
        )
        for i in range(count)
    ]


def run_narrative_hubs(tier: Tier, root: Path) -> WorkloadOutcome:
    """Stress high-degree hub entities across multi-chapter literary prose."""
    cfg = TIER_CONFIG[tier]
    chapters = _load_narrative_chapters(cfg["novel_chapters"])
    t0 = perf_counter()
    checks: dict[str, bool] = {}
    observed_limits: list[str] = []

    with log_stage("stress.narrative_hubs", tier=tier, chapters=len(chapters)):
        ontology = _narrative_ontology()
        embeddings = HashEmbeddings(dimension=64) if _rag_available() else None
        pipeline = Pipeline(extractor=_narrative_extractor, context="none")
        total_chunks = 0
        with KnowledgeBase.open(root, ontology=ontology, embeddings=embeddings) as kb:
            raised_limits = WriteLimits(max_records=2048, max_payload_bytes=8 * 1024 * 1024)
            for idx, (key, text) in enumerate(chapters, start=1):
                try:
                    rep = kb.ingest_text(
                        text,
                        key=key,
                        metadata={"book": "hound", "chapter": idx},
                        pipeline=pipeline,
                    )
                    total_chunks += rep.chunks
                except Exception as exc:
                    msg = f"default ingest_text chapter {idx} ({key}, {len(text.encode())}B): {type(exc).__name__}: {exc}"
                    observed_limits.append(msg)
                    _LOGGER.warning(
                        "Observed narrative limit (retrying with raised WriteLimits): %s", msg
                    )
                    at = datetime.now(UTC)
                    timing = RevisionTiming(
                        valid=ValidInterval(start=at), observed_at=at, info_horizon=at
                    )
                    doc = TextDocument(
                        key=SourceKey(source_instance=kb._source, native_key=key), title=key
                    )
                    captured = capture_bytes(
                        text.encode("utf-8"),
                        document=doc,
                        timing=timing,
                        media_type="text/markdown",
                    )
                    batch = ParserRegistry.default().parse(captured)
                    assert batch is not None
                    rep_struct = kb.ingest(
                        batch,
                        capture=captured,
                        pipeline=pipeline,
                        metadata={"book": "hound", "chapter": idx},
                        limits=raised_limits,
                    )
                    total_chunks += rep_struct.passages

            hub_rows = list(kb.cypher("MATCH (n:Character) RETURN n.name AS name LIMIT 25"))
            checks["extracted_characters"] = len(hub_rows) >= 2

            sync_info: dict[str, Any] = {}
            if embeddings is not None:
                kb.sync_index()
                if kb.last_sync is not None:
                    sync_info = {
                        "mode": kb.last_sync.mode,
                        "written_rows": kb.last_sync.written_rows,
                        "storage_bytes": kb.last_sync.storage_bytes,
                    }

            ans = kb.retrieve(
                "Baskerville Hall",
                mode="hybrid" if embeddings is not None else "graph",
                filters={"book": "hound"},
                hops=2,
                top_k=5,
                max_tokens=1500,
            )
            checks["retrieved_hub_context"] = (len(ans.entities) + len(ans.passages)) > 0
            checks["passages_preserved_under_hub_budget"] = len(ans.passages) >= 1
            checks["token_budget_respected"] = ans.diagnostics.estimated_tokens <= 1500

            metrics = {
                "chapters_requested": len(chapters),
                "total_chunks": total_chunks,
                "character_nodes": len(hub_rows),
                "sync": sync_info,
                "retrieved_passages": len(ans.passages),
                "retrieved_entities": len(ans.entities),
                "retrieved_relations": len(ans.relations),
                "estimated_tokens": ans.diagnostics.estimated_tokens,
            }

    return WorkloadOutcome(
        workload="narrative-hubs",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics=metrics,
        checks=checks,
        observed_limits=observed_limits,
    )


def run_corpus_churn(tier: Tier, root: Path) -> WorkloadOutcome:
    """Stress multi-project ingest -> sync -> replace/withdraw/append -> incremental sync -> retrieve."""
    cfg = TIER_CONFIG[tier]
    doc_count = cfg["churn_docs"]
    projects = ("Apollo", "Hermes", "Orion", "Vega")
    t0 = perf_counter()
    checks: dict[str, bool] = {}
    observed_limits: list[str] = []

    with log_stage("stress.corpus_churn", tier=tier, docs=doc_count):
        ontology = _architecture_ontology()
        embeddings = HashEmbeddings(dimension=64) if _rag_available() else None
        pipeline = Pipeline(extractor=_architecture_extractor, context="none")

        with KnowledgeBase.open(root, ontology=ontology, embeddings=embeddings) as kb:
            revisions: list[tuple[str, str, str]] = []
            for i in range(doc_count):
                proj = projects[i % len(projects)]
                key = f"{proj.lower()}-svc-{i:03d}"
                text = (
                    f"{proj}Service{i:03d} depends on {proj}LegacyStore{i:03d} for primary state.\n"
                    f"{proj}Service{i:03d} depends on SharedAuth for token verification."
                )
                rep = kb.ingest_text(text, key=key, metadata={"project": proj}, pipeline=pipeline)
                revisions.append((key, proj, rep.document.revision_id))

            sync1_rows = 0
            if embeddings is not None:
                kb.sync_index()
                assert kb.last_sync is not None
                sync1_rows = kb.last_sync.written_rows

            # Replace 10% of documents atomically.
            replace_n = max(1, doc_count // 10)
            replaced_keys: list[str] = []
            for key, proj, rev_id in revisions[:replace_n]:
                idx = key.rsplit("-", 1)[-1]
                new_text = (
                    f"{proj}Service{idx} depends on {proj}VaultStore{idx} for encrypted state.\n"
                    f"{proj}Service{idx} depends on SharedAuth for token verification."
                )
                kb.replace_text(new_text, key=key, replacing=rev_id)
                replaced_keys.append(key)

            # Withdraw 5% of documents' observations cleanly.
            withdraw_n = max(1, doc_count // 20)
            withdrawn_slice = revisions[replace_n : replace_n + withdraw_n]
            for _key, _proj, rev_id in withdrawn_slice:
                kb.withdraw_observation(kb._source, rev_id)

            # Append 10% brand-new documents.
            append_n = max(1, doc_count // 10)
            for j in range(append_n):
                proj = projects[j % len(projects)]
                key = f"{proj.lower()}-new-{j:03d}"
                text = f"{proj}NewWorker{j:03d} depends on SharedAuth for event signing."
                kb.ingest_text(text, key=key, metadata={"project": proj}, pipeline=pipeline)

            # Verify incremental sync reuses unchanged vectors.
            sync2_info: dict[str, Any] = {}
            if embeddings is not None:
                kb.sync_index()
                assert kb.last_sync is not None
                sync2_info = {
                    "mode": kb.last_sync.mode,
                    "embedded": kb.last_sync.embedded_items,
                    "reused": kb.last_sync.reused_vectors,
                    "deleted": len(kb.last_sync.deleted_ids),
                    "written_rows": kb.last_sync.written_rows,
                }
                checks["incremental_sync_reused_vectors"] = (
                    kb.last_sync.mode == "incremental" and kb.last_sync.reused_vectors > 0
                )

            # Correctness checks:
            # 1) Replaced doc's old exclusive dependency is gone from active graph.
            first_key, first_proj, _ = revisions[0]
            first_idx = first_key.rsplit("-", 1)[-1]
            old_target = f"{first_proj}LegacyStore{first_idx}"
            stale_rows = list(
                kb.cypher(
                    "MATCH (n {name: $name}) RETURN n.name AS name", params={"name": old_target}
                )
            )
            checks["replaced_old_target_retired"] = len(stale_rows) == 0

            # 2) Project filter isolates Apollo from Hermes + inverse reasoning works.
            apollo_ans = kb.retrieve(
                "SharedAuth",
                mode="hybrid" if embeddings is not None else "graph",
                filters={"project": "Apollo"},
                entity_types=["Component"],
                reasoning=True,
                top_k=6,
            )
            apollo_names = {e.name for e in apollo_ans.entities if e.name}
            checks["project_filter_excludes_hermes"] = not any(
                name.startswith("Hermes") for name in apollo_names
            )
            checks["inverse_reasoning_present"] = any(
                inf.predicate == "SUPPORTS" for inf in apollo_ans.inferences
            )

            # 3) Lexical + vector modes return results when LanceDB is installed.
            if embeddings is not None:
                lex_ans = kb.retrieve("SharedAuth", mode="lexical", filters={"project": "Hermes"})
                vec_ans = kb.retrieve("SharedAuth", mode="vector", filters={"project": "Hermes"})
                checks["lexical_mode_ok"] = (len(lex_ans.entities) + len(lex_ans.passages)) > 0
                checks["vector_mode_ok"] = (len(vec_ans.entities) + len(vec_ans.passages)) > 0

            metrics = {
                "initial_docs": doc_count,
                "replaced_docs": replace_n,
                "withdrawn_docs": withdraw_n,
                "appended_docs": append_n,
                "sync1_rows": sync1_rows,
                "sync2": sync2_info,
                "apollo_retrieved_entities": len(apollo_ans.entities),
                "apollo_inferences": len(apollo_ans.inferences),
            }

    return WorkloadOutcome(
        workload="corpus-churn",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics=metrics,
        checks=checks,
        observed_limits=observed_limits,
    )


def run_resumable_async(tier: Tier, root: Path) -> WorkloadOutcome:
    """Stress resumable async Docling ingestion with fault injection, cancel, and concurrent reads."""
    cfg = TIER_CONFIG[tier]
    pages = max(15, cfg["pdf_pages"])
    pdf_mib = min(cfg["pdf_mib"], 10)
    max_pages_per_batch = 5 if tier == "smoke" else 10
    filename = f"resumable_spec_{pages}p.pdf"
    t0 = perf_counter()
    observed_limits: list[str] = []
    checks: dict[str, bool] = {}

    with log_stage("stress.resumable_async", tier=tier, pages=pages):
        raw = _synthetic_pdf_bytes(pdf_mib)
        payload = _synthetic_docling_payload(filename, pages)
        docling_calls = 0

        def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal docling_calls
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "ok"})
            if request.url.path == "/v1/convert/file":
                docling_calls += 1
                sleep(0.02)
                return httpx.Response(200, json=payload)
            return httpx.Response(404)

        at = datetime.now(UTC)
        captured = capture_binary(
            raw,
            document=TextDocument(
                key=SourceKey(source_instance="stress:async-pdf", native_key=filename)
            ),
            media_type="application/pdf",
            timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
        )

        ontology = _architecture_ontology()
        embeddings = HashEmbeddings(dimension=32) if find_spec("lancedb") is not None else None
        run_id = f"stress-async-{tier}-{pages}p"

        # Injector: fails once on passage #4 (into batch 1 after batch 0 committed + passages cached).
        extractor_calls = 0
        fault_injected = False
        fail_on_call = 4

        def _faulty_extractor(passage: str, schema: Any, context: Any = None) -> dict[str, Any]:
            nonlocal extractor_calls, fault_injected
            extractor_calls += 1
            sleep(0.008)
            if not fault_injected and extractor_calls == fail_on_call:
                fault_injected = True
                raise RuntimeError(
                    f"Injected transient extractor failure at call {extractor_calls}"
                )
            return _architecture_extractor(passage, schema, context)

        pipeline = Pipeline(extractor=_faulty_extractor, context="structural")
        config = DoclingServeConfig(
            base_url="http://127.0.0.1:5001", max_file_bytes=max(50 * 1024 * 1024, len(raw) + 1024)
        )

        with (
            DoclingServeClient(config, transport=httpx.MockTransport(_handler)) as client,
            KnowledgeBase.open(root, ontology=ontology, embeddings=embeddings) as kb,
        ):
            # Seed baseline data so concurrent retrieve() probes read real indexed content.
            kb.ingest_text(
                "SeedGateway depends on SeedAuth for session tokens.",
                key="seed-baseline",
                metadata={"project": "Seed"},
                pipeline=Pipeline(extractor=_architecture_extractor, context="none"),
            )
            if embeddings is not None:
                kb.sync_index()

            # Concurrent reader thread hammering kb.retrieve(mode="graph") while async ingest
            # runs conversion, per-passage extraction, and serialized batch commits.
            # (Hybrid mode intentionally fails closed with StaleIndexError once batch 0 commits
            # until kb.sync_index() runs; graph mode stays continuously readable via LMDB MVCC.)
            stop_reads = Event()
            read_latencies_ms: list[float] = []
            read_errors: list[str] = []

            def _reader_loop() -> None:
                while not stop_reads.is_set():
                    t_r = perf_counter()
                    try:
                        ans = kb.retrieve("SeedGateway", mode="graph", reasoning=True, top_k=4)
                        if not ans.entities:
                            read_errors.append("empty retrieve result during concurrent ingest")
                    except Exception as exc:  # pragma: no cover - defensive probe capture
                        read_errors.append(f"{type(exc).__name__}: {exc}")
                    read_latencies_ms.append((perf_counter() - t_r) * 1000.0)
                    sleep(0.005)

            reader_thread = Thread(target=_reader_loop, daemon=True)
            reader_thread.start()
            try:
                # Attempt 1: hits injected transient fault partway through extraction.
                attempt1_events: list[IngestProgress] = []
                h1 = kb.ingest_docling_async(
                    captured,
                    client,
                    options=DoclingConvertOptions(to_formats=("md", "json")),
                    max_pages_per_batch=max_pages_per_batch,
                    run_id=run_id,
                    pipeline=pipeline,
                    metadata={"tier": tier, "workload": "resumable-async"},
                    on_progress=attempt1_events.append,
                )
                failed_as_expected = False
                try:
                    h1.wait(timeout=30.0)
                except RuntimeError as exc:
                    failed_as_expected = "Injected transient extractor failure" in str(exc)
                checks["attempt1_failed_on_injected_fault"] = failed_as_expected
                checks["attempt1_status_failed"] = h1.progress.status == "failed"

                # Attempt 2: resume, observe 1 more passage progress, then cleanly cancel.
                cancelled_trigger = Event()
                attempt2_events: list[IngestProgress] = []

                def _cancel_after_progress(ev: IngestProgress) -> None:
                    attempt2_events.append(ev)
                    if ev.stage == "passage" and not cancelled_trigger.is_set():
                        cancelled_trigger.set()
                        h2.cancel()

                h2 = kb.ingest_docling_async(
                    captured,
                    client,
                    options=DoclingConvertOptions(to_formats=("md", "json")),
                    max_pages_per_batch=max_pages_per_batch,
                    run_id=run_id,
                    pipeline=pipeline,
                    metadata={"tier": tier, "workload": "resumable-async"},
                    on_progress=_cancel_after_progress,
                )
                cancelled_as_expected = False
                try:
                    h2.wait(timeout=30.0)
                except IngestCancelledError:
                    cancelled_as_expected = True
                checks["attempt2_cancelled_cleanly"] = cancelled_as_expected
                checks["attempt2_status_cancelled"] = h2.progress.status == "cancelled"

                # Attempt 3: final resume completes without re-converting or re-extracting cached work.
                attempt3_events: list[IngestProgress] = []
                h3 = kb.ingest_docling_async(
                    captured,
                    client,
                    options=DoclingConvertOptions(to_formats=("md", "json")),
                    max_pages_per_batch=max_pages_per_batch,
                    run_id=run_id,
                    pipeline=pipeline,
                    metadata={"tier": tier, "workload": "resumable-async"},
                    on_progress=attempt3_events.append,
                )
                report = h3.wait(timeout=60.0)
            finally:
                stop_reads.set()
                reader_thread.join(timeout=5.0)

            doc_rows = list(
                kb.cypher(
                    "MATCH (d:Document) WHERE d.source_kind = 'docling' RETURN count(d) AS docs"
                )
            )
            doc_count = int(doc_rows[0]["docs"]) if doc_rows else 0
            if embeddings is not None:
                kb.sync_index()
            last_svc = f"EdgeService{pages}"
            ans = kb.retrieve(
                last_svc,
                mode="hybrid" if embeddings is not None else "graph",
                reasoning=True,
                top_k=5,
            )

            checks["docling_converted_only_once"] = docling_calls == 1
            checks["conversion_reused_on_resume"] = report.conversion_reused is True
            checks["passages_reused_from_checkpoint"] = report.passages_cached > 0
            checks["no_duplicate_extractor_work"] = extractor_calls == report.passages + 1
            checks["concurrent_reads_ran"] = len(read_latencies_ms) >= 3
            checks["concurrent_reads_zero_errors"] = len(read_errors) == 0
            checks["single_canonical_document"] = doc_count == 1
            checks["retrieved_last_page_entity"] = any(e.name == last_svc for e in ans.entities)
            checks["inverse_reasoning_supports"] = any(
                inf.predicate == "SUPPORTS" for inf in ans.inferences
            )

            sorted_lat = sorted(read_latencies_ms)
            p95_ms = sorted_lat[int(0.95 * (len(sorted_lat) - 1))] if sorted_lat else 0.0
            metrics = {
                "pages": pages,
                "batches": report.batches,
                "batches_reused": report.batches_reused,
                "docling_convert_calls": docling_calls,
                "extractor_calls": extractor_calls,
                "total_passages": report.passages,
                "passages_cached_final_resume": report.passages_cached,
                "passages_extracted_final_resume": report.passages_extracted,
                "concurrent_read_probes": len(read_latencies_ms),
                "concurrent_read_errors": len(read_errors),
                "concurrent_read_p95_ms": round(p95_ms, 2),
                "progress_events": len(attempt1_events)
                + len(attempt2_events)
                + len(attempt3_events),
                "entities": report.entities,
                "relationships": report.relationships,
            }

    return WorkloadOutcome(
        workload="resumable-async",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics=metrics,
        checks=checks,
        observed_limits=observed_limits,
    )


def run_ann_crossover(tier: Tier, root: Path) -> WorkloadOutcome:
    """Measure exact cosine vs. IVF_FLAT ANN crossover, recall, scope isolation, and reuse."""
    t0 = perf_counter()
    if find_spec("lancedb") is None:
        return WorkloadOutcome(
            workload="ann-crossover",
            tier=tier,
            ok=True,
            elapsed_seconds=0.0,
            peak_rss_mib=_peak_rss_mib(),
            disk_bytes=0,
            metrics={"skipped": "lancedb not installed"},
            checks={"lancedb_optional_skip": True},
        )

    from synirmos.core.contracts import json_fingerprint
    from synirmos.embeddings.hybrid import IndexIdentity, IndexItem
    from synirmos.integrations.lancedb import LanceDBHybridIndex, default_ann_nprobes

    sizes_by_tier: dict[Tier, tuple[int, ...]] = {
        "smoke": (1_000, 5_000),
        "medium": (1_000, 10_000, 25_000),
        "large": (1_000, 10_000, 25_000, 50_000),
    }
    sizes = sizes_by_tier[tier]
    dim = 32
    rng = random.Random(192)
    clusters = [[rng.gauss(0.0, 1.0) for _ in range(dim)] for _ in range(24)]

    def _unit_vec(idx: int) -> list[float]:
        base = clusters[idx % len(clusters)]
        vec = [b + rng.gauss(0.0, 0.22) for b in base]
        norm = math.hypot(*vec)
        return [v / norm for v in vec]

    class _ClusterEmbedder:
        dimension = dim

        def __init__(self, lookup: dict[str, list[float]]) -> None:
            self._lookup = lookup
            self.doc_calls = 0

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            self.doc_calls += 1
            return [self._lookup[t] for t in texts]

        def embed_query(self, text: str) -> list[float]:
            return self._lookup[text]

    checks: dict[str, bool] = {}
    scale_rows: list[dict[str, Any]] = []
    with log_stage("stress.ann_crossover", tier=tier, max_items=sizes[-1]):
        root.mkdir(parents=True, exist_ok=True)
        for n_items in sizes:
            vec_lookup: dict[str, list[float]] = {}
            items: list[IndexItem] = []
            for i in range(n_items):
                proj = "Apollo" if i % 2 == 0 else "Hermes"
                txt = f"Service{i} cluster {i % len(clusters)} project {proj}"
                vec_lookup[txt] = _unit_vec(i)
                items.append(
                    IndexItem(
                        item_id=f"hybrid-item:{i:06d}",
                        kind="entity",
                        text=txt,
                        metadata={"project": [proj], "labels": ["Service"]},
                    )
                )
            query_texts = [items[i * (n_items // 12)].text for i in range(12)]
            emb = _ClusterEmbedder(vec_lookup)

            exact_id = IndexIdentity(
                scope_fingerprint=json_fingerprint(["ann-bench", tier, n_items]),
                projection_fingerprint=json_fingerprint(["proj", n_items]),
                embedding_fingerprint=json_fingerprint(["emb", dim]),
                dimension=dim,
                vector_search="exact",
            )
            ann_id = exact_id.model_copy(update={"vector_search": "ann"})

            t_eb = perf_counter()
            exact_idx = LanceDBHybridIndex.build(root / f"exact-{n_items}", exact_id, items, emb)
            exact_build_ms = (perf_counter() - t_eb) * 1000.0

            # Measure exact cosine ground truth and latency.
            exact_gt: list[set[str]] = []
            exact_lats: list[float] = []
            for qt in query_texts:
                ts = perf_counter()
                hits = exact_idx.search(qt, top_k=10, mode="vector")
                exact_lats.append((perf_counter() - ts) * 1000.0)
                exact_gt.append({h.item.item_id for h in hits})

            # Reuse vectors via export_vectors() to build IVF_FLAT ANN generation (zero re-embedding!).
            exported, _ = exact_idx.export_vectors()
            precomputed = {iid: vec for iid, (_, vec) in exported.items()}
            emb.doc_calls = 0
            t_ab = perf_counter()
            ann_idx = LanceDBHybridIndex.build(
                root / f"ann-{n_items}",
                ann_id,
                items,
                emb,
                precomputed_vectors=precomputed,
            )
            ann_build_ms = (perf_counter() - t_ab) * 1000.0
            checks[f"ann_reuse_zero_embeds_{n_items}"] = emb.doc_calls == 0

            # Measure adaptive default nprobes vs legacy nprobes=1.
            adaptive_nprobes = default_ann_nprobes(n_items)
            ann_lats: list[float] = []
            ann_recalls: list[float] = []
            np1_recalls: list[float] = []
            for qt, gt in zip(query_texts, exact_gt, strict=True):
                ts = perf_counter()
                hits = ann_idx.search(qt, top_k=10, mode="vector")
                ann_lats.append((perf_counter() - ts) * 1000.0)
                ann_recalls.append(len({h.item.item_id for h in hits} & gt) / max(1, len(gt)))
                hits_1 = ann_idx.search(qt, top_k=10, mode="vector", nprobes=1)
                np1_recalls.append(len({h.item.item_id for h in hits_1} & gt) / max(1, len(gt)))

            # Verify scope/metadata prefilter isolation under ANN search.
            scoped_hits = ann_idx.search(
                query_texts[0],
                top_k=10,
                mode="vector",
                sql_filter="array_has(col_project, 'Apollo')",
            )
            checks[f"ann_scope_isolation_{n_items}"] = bool(scoped_hits) and all(
                "Apollo" in (h.item.metadata.get("project") or []) for h in scoped_hits
            )

            exact_lats.sort()
            ann_lats.sort()
            mean_adaptive_r10 = sum(ann_recalls) / len(ann_recalls)
            mean_np1_r10 = sum(np1_recalls) / len(np1_recalls)
            checks[f"ann_adaptive_recall_ok_{n_items}"] = mean_adaptive_r10 >= 0.90
            checks[f"ann_adaptive_beats_or_matches_np1_{n_items}"] = (
                mean_adaptive_r10 >= mean_np1_r10 - 1e-9
            )

            scale_rows.append(
                {
                    "items": n_items,
                    "partitions": max(2, math.isqrt(n_items)),
                    "adaptive_nprobes": adaptive_nprobes,
                    "exact_build_ms": round(exact_build_ms, 1),
                    "ann_build_ms": round(ann_build_ms, 1),
                    "exact_p50_ms": round(exact_lats[len(exact_lats) // 2], 2),
                    "exact_p95_ms": round(exact_lats[int(0.95 * (len(exact_lats) - 1))], 2),
                    "ann_p50_ms": round(ann_lats[len(ann_lats) // 2], 2),
                    "ann_p95_ms": round(ann_lats[int(0.95 * (len(ann_lats) - 1))], 2),
                    "ann_recall_at_10": round(mean_adaptive_r10, 3),
                    "legacy_np1_recall_at_10": round(mean_np1_r10, 3),
                }
            )

    return WorkloadOutcome(
        workload="ann-crossover",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics={"scales": scale_rows},
        checks=checks,
    )


def run_subgraph_read(tier: Tier, root: Path) -> WorkloadOutcome:
    """Benchmark scoped/paginated subgraph reads and high-hub retrieval budget balancing."""
    t0 = perf_counter()
    docs_by_tier: dict[Tier, int] = {"smoke": 24, "medium": 60, "large": 120}
    n_docs = docs_by_tier[tier]
    checks: dict[str, bool] = {}

    with log_stage("stress.subgraph_read", tier=tier, docs=n_docs):
        ontology = _architecture_ontology()
        embeddings = HashEmbeddings(dimension=32) if find_spec("lancedb") is not None else None
        pipeline = Pipeline(extractor=_architecture_extractor, context="none")

        with KnowledgeBase.open(root, ontology=ontology, embeddings=embeddings) as kb:
            first_doc_id = None
            first_rev_id = None
            for i in range(n_docs):
                proj = "Apollo" if i % 2 == 0 else "Hermes"
                rep = kb.ingest_text(
                    f"EdgeService{i} depends on SharedAuth for OIDC and "
                    f"EdgeService{i} depends on Cache{(i % 6) + 1} for sessions.",
                    key=f"svc-doc-{i}",
                    metadata={"project": proj},
                    pipeline=pipeline,
                )
                if i == 0:
                    first_doc_id = rep.document.document_id
                    first_rev_id = rep.document.revision_id
            if embeddings is not None:
                kb.sync_index()

            # Locate high-degree hub entity ID (`SharedAuth`).
            hub_rows = list(kb.cypher("MATCH (n {name: 'SharedAuth'}) RETURN id(n) AS id LIMIT 1"))
            hub_id = str(hub_rows[0]["id"]) if hub_rows else ""
            checks["hub_entity_found"] = bool(hub_id)

            def _bench(fn: Callable[[], Any], repeats: int = 8) -> tuple[Any, float, float]:
                lats: list[float] = []
                last = None
                for _ in range(repeats):
                    ts = perf_counter()
                    last = fn()
                    lats.append((perf_counter() - ts) * 1000.0)
                lats.sort()
                return (
                    last,
                    round(lats[len(lats) // 2], 2),
                    round(lats[int(0.95 * (len(lats) - 1))], 2),
                )

            # 1) Document-scoped subgraph read.
            doc_page, doc_p50, doc_p95 = _bench(
                lambda: kb.subgraph(document_id=first_doc_id, include_structure=True)
            )
            checks["doc_subgraph_scoped"] = 1 <= doc_page.returned_nodes <= 4 and any(
                n.name == "EdgeService0" for n in doc_page.nodes
            )

            # 2) Metadata-scoped paginated subgraph read (walk all pages via cursor).
            t_page_start = perf_counter()
            seen_ids: set[str] = set()
            pages_walked = 0
            cursor = None
            has_hermes = False
            while True:
                p = kb.subgraph(
                    filters={"project": "Apollo"},
                    entity_types=["Component"],
                    limit=10,
                    max_edges=40,
                    cursor=cursor,
                )
                pages_walked += 1
                for node in p.nodes:
                    if node.name.startswith("Hermes"):
                        has_hermes = True
                    seen_ids.add(node.id)
                cursor = p.next_cursor
                if cursor is None:
                    total_apollo = p.total_matched_nodes
                    break
            paginate_total_ms = (perf_counter() - t_page_start) * 1000.0
            checks["metadata_pagination_complete"] = (
                pages_walked >= 2 and len(seen_ids) == total_apollo and not has_hermes
            )

            # 3) High-hub ego-neighborhood with fanout cap.
            ego_page, ego_p50, ego_p95 = _bench(
                lambda: kb.subgraph(seed_entity_ids=[hub_id], hops=1, fanout=12, limit=30)
            )
            checks["ego_hub_bounded_and_honest"] = (
                ego_page.truncated is True
                and "hop-fanout-limit" in ego_page.truncation_reasons
                and ego_page.returned_edges <= 12
                and any(n.id == hub_id and n.is_seed for n in ego_page.nodes)
            )

            # 4) Retrieval-seeded subgraph read.
            q_mode = "hybrid" if embeddings is not None else "graph"
            seed_page, seed_p50, seed_p95 = _bench(
                lambda: kb.subgraph(
                    query="SharedAuth",
                    query_mode=q_mode,
                    filters={"project": "Apollo"},
                    top_k=5,
                    hops=1,
                    fanout=12,
                    limit=25,
                ),
                repeats=5,
            )
            checks["query_seeded_subgraph_ok"] = seed_page.returned_nodes >= 2

            # 5) High-hub RetrievalContext balanced token budget (passages + relations preserved).
            ret_ans, ret_p50, ret_p95 = _bench(
                lambda: kb.retrieve(
                    "SharedAuth",
                    mode=q_mode,
                    filters={"project": "Apollo"},
                    hops=1,
                    fanout=20,
                    top_k=6,
                    max_tokens=700,
                ),
                repeats=5,
            )
            checks["hub_retrieve_preserves_passages_and_relations"] = (
                len(ret_ans.passages) >= 1
                and len(ret_ans.relations) >= 1
                and ret_ans.diagnostics.estimated_tokens <= 700
            )

            metrics = {
                "docs": n_docs,
                "first_revision_id": first_rev_id,
                "pages_walked": pages_walked,
                "total_apollo_nodes": total_apollo,
                "doc_subgraph_p50_ms": doc_p50,
                "doc_subgraph_p95_ms": doc_p95,
                "ego_hub_p50_ms": ego_p50,
                "ego_hub_p95_ms": ego_p95,
                "query_subgraph_p50_ms": seed_p50,
                "query_subgraph_p95_ms": seed_p95,
                "paginate_all_ms": round(paginate_total_ms, 2),
                "hub_retrieve_p50_ms": ret_p50,
                "hub_retrieve_p95_ms": ret_p95,
                "hub_retrieve_passages": len(ret_ans.passages),
                "hub_retrieve_relations": len(ret_ans.relations),
                "hub_retrieve_tokens": ret_ans.diagnostics.estimated_tokens,
            }

    return WorkloadOutcome(
        workload="subgraph-read",
        tier=tier,
        ok=all(checks.values()),
        elapsed_seconds=round(perf_counter() - t0, 3),
        peak_rss_mib=_peak_rss_mib(),
        disk_bytes=_dir_bytes(root),
        metrics=metrics,
        checks=checks,
    )


WORKLOADS: dict[str, Callable[[Tier, Path], WorkloadOutcome]] = {
    "docling-pdf": run_docling_pdf,
    "repo-corpus": run_repo_corpus,
    "narrative-hubs": run_narrative_hubs,
    "corpus-churn": run_corpus_churn,
    "resumable-async": run_resumable_async,
    "ann-crossover": run_ann_crossover,
    "subgraph-read": run_subgraph_read,
}


def run_suite(
    *,
    tier: Tier = "smoke",
    workloads: list[str] | None = None,
    keep_dir: Path | None = None,
) -> list[WorkloadOutcome]:
    names = workloads or list(WORKLOADS)
    outcomes: list[WorkloadOutcome] = []
    for name in names:
        fn = WORKLOADS[name]
        if keep_dir is not None:
            ws = keep_dir / name
            ws.mkdir(parents=True, exist_ok=True)
            outcomes.append(fn(tier, ws))
        else:
            with tempfile.TemporaryDirectory(prefix=f"synirmos-stress-{name}-") as tmp:
                outcomes.append(fn(tier, Path(tmp) / "kb"))
    return outcomes


def _print_summary(outcomes: list[WorkloadOutcome]) -> None:
    print("\n=== Synirmos Scale & Reliability Summary ===")
    header = f"{'Workload':<16} {'Tier':<7} {'Status':<7} {'Time(s)':>8} {'RSS(MiB)':>9} {'Disk(KiB)':>10}  Notes"
    print(header)
    print("-" * len(header))
    for o in outcomes:
        status = "PASS" if o.ok else "FAIL"
        notes = []
        if o.observed_limits:
            notes.append(f"limits_hit={len(o.observed_limits)}")
        failed_checks = [k for k, v in o.checks.items() if not v]
        if failed_checks:
            notes.append(f"failed={','.join(failed_checks)}")
        if o.error:
            notes.append(o.error)
        print(
            f"{o.workload:<16} {o.tier:<7} {status:<7} {o.elapsed_seconds:>8.2f} "
            f"{o.peak_rss_mib:>9.1f} {o.disk_bytes / 1024.0:>10.1f}  {'; '.join(notes)}"
        )
        for lim in o.observed_limits:
            print(f"    [observed limit] {lim}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Synirmos single-machine backend scale stress tests."
    )
    parser.add_argument("--tier", choices=tuple(TIER_CONFIG), default="smoke")
    parser.add_argument(
        "--workload",
        action="append",
        choices=tuple(WORKLOADS),
        help="Run only selected workload(s); repeatable (default: all).",
    )
    parser.add_argument(
        "--log-level", default="INFO", help="Synirmos log level (DEBUG, INFO, WARNING)."
    )
    parser.add_argument(
        "--json-out", type=Path, help="Optional path to write JSON telemetry report."
    )
    parser.add_argument(
        "--keep-dir", type=Path, help="Optional directory to inspect stores after run."
    )
    args = parser.parse_args(argv)

    configure_logging(level=args.log_level, force=True)
    outcomes = run_suite(tier=args.tier, workloads=args.workload, keep_dir=args.keep_dir)
    _print_summary(outcomes)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps([asdict(o) for o in outcomes], indent=2), encoding="utf-8"
        )
        print(f"\nWrote JSON report to {args.json_out}")

    return 0 if all(o.ok for o in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
