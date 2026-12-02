"""RH-12 live evaluation: timed bounded run, budgets, resume, quality notes.

Default is offline (recorded GitHub evidence, read-only Git clone, no model
calls).  Flags opt in to more:

- ``--online``: refresh GitHub evidence from the API first (bounded).
- ``--llm``: exercise one enabled LangChain model call (needs OPENAI_API_KEY).

Stages checkpoint in the ``--output`` directory. Reusing that directory skips
completed stages, writes no duplicates, and spends no additional budget.
Results are saved there as ``evaluation.md`` and ``run-manifest.json``.
``--checkout`` and ``--cache`` explicitly select the local input evidence.
"""

import argparse
import json
import time
from datetime import UTC, datetime
from itertools import chain
from pathlib import Path

from synirmos.core.config import config_fingerprint, load_config
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus, GraphWriteBatch
from synirmos.core.ids import IdFactory
from synirmos.core.models import LLMSettings, ensure_utc
from synirmos.processing.agentic import build_chat_model
from synirmos.processing.enrichment import Enricher, EnrichmentCache
from synirmos.processing.repository.content import ContentExtractor
from synirmos.reporting.evaluate import (
    EvaluationReport,
    Timer,
    storage_bytes,
    summarize_ledger,
)
from synirmos.runtime.orchestration import (
    JournalManifest,
    StageRunner,
    TemporalCoordinator,
    git_selection_events,
    software_version,
)
from synirmos.sources.git import GitHistory, GitIndex
from synirmos.sources.github import (
    EvidenceCache,
    GitHubCredentials,
    GitHubDiscoverer,
    GitHubDiscovery,
)
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.repository import RepositoryMapper
from synirmos.storage.repository import EDGE_INDEXES, NODE_INDEXES, NODE_LABELS
from synirmos.storage.write_policy import WritePolicy

HERE = Path(__file__).resolve().parent
RUN_ID = "live-eval"
GRAPH_CAPTURE_LIMIT = 16 * 1024 * 1024


def save_graph_capture(path: Path, *, identity: str, captured_at: datetime, payload: dict) -> None:
    """Bounded application-owned projection input, not a new source/journal engine."""
    if path.exists():
        raise FileExistsError(
            "Uncheckpointed capture exists; preserve it and use a fresh output directory"
        )
    content = {
        "format": "repository-graph-capture-v2",
        "identity": identity,
        "captured_at": ensure_utc(captured_at).isoformat(),
        "payload": payload,
    }
    raw = json.dumps(content | {"fingerprint": json_fingerprint(content)}).encode("utf-8")
    if len(raw) > GRAPH_CAPTURE_LIMIT:
        raise ValueError("Graph capture exceeds the 16 MiB serialized-input ceiling")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_bytes(raw)
    temporary.replace(path)


def load_graph_capture(path: Path, *, identity: str) -> dict:
    """Never re-observe mutable branches/API values when resuming graph publication."""
    if not path.is_file():
        raise ValueError("Missing neutral capture inputs; v1 outputs need a fresh output directory")
    with path.open("rb") as stream:
        raw = stream.read(GRAPH_CAPTURE_LIMIT + 1)
    if len(raw) > GRAPH_CAPTURE_LIMIT:
        raise ValueError("Graph capture exceeds the 16 MiB serialized-input ceiling")
    content = json.loads(raw)
    if not isinstance(content, dict):
        raise ValueError("Graph capture must be an object")
    fingerprint = content.pop("fingerprint", None)
    if (
        content.get("format") != "repository-graph-capture-v2"
        or content.get("identity") != identity
        or fingerprint != json_fingerprint(content)
    ):
        raise ValueError("Graph capture format/identity/integrity mismatch")
    ensure_utc(datetime.fromisoformat(content["captured_at"]))
    return content


def main() -> None:
    parser = argparse.ArgumentParser(description="Bounded live evaluation")
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--config", type=Path, default=HERE / "config.toml")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=HERE / "output")
    args = parser.parse_args()
    EVAL_ROOT = args.output

    overall_start = time.perf_counter()
    started_at = datetime.now(UTC)
    config = load_config(args.config)
    ids = IdFactory(config.repository.url)
    timings: dict[str, float] = {}
    notes: list[str] = []

    EVAL_ROOT.mkdir(parents=True, exist_ok=True)
    manifest = JournalManifest(
        run_id=RUN_ID,
        repository_id=ids.repository_id,
        repository_url=ids.repository_url,
        anchor=config.repository.anchor,
        window_start=config.repository.window.start,
        window_end=config.repository.window.end,
        config_fingerprint=config_fingerprint(config),
        software_version=software_version(),
        created_at=started_at,
    )
    runner = StageRunner.resume_or_create(
        EVAL_ROOT / "events.jsonl",
        EVAL_ROOT / "checkpoint.json",
        manifest,
        config.budgets,
    )
    persisted_manifest = runner.journal.read().manifest
    capture_identity = json_fingerprint(
        {
            "repository": ids.repository_id,
            "config": config_fingerprint(config),
            "journal_created_at": persisted_manifest.created_at.isoformat(),
        }
    )
    git_capture_path = EVAL_ROOT / "git-projection-v2.json"
    github_capture_path = EVAL_ROOT / "github-projection-v2.json"
    state: dict = {}

    snapshot_before = runner.journal.read()
    ran: set[str] = set()

    def git_stage():
        ran.add("git")
        if git_capture_path.exists():
            raise ValueError(
                "Uncheckpointed Git capture exists; preserve output and start a fresh directory"
            )
        with Timer() as timer:
            history = GitHistory.open(str(args.checkout), repository_url=config.repository.url)
            try:
                selection = history.select(
                    config.repository.anchor,
                    config.repository.window,
                    max_depth=config.git.max_depth,
                )
                index = history.index(selection, ledger=runner.ledger)
            finally:
                history.close()
        timings["git-select-index"] = timer.seconds
        state["selection"] = selection
        state["index"] = index
        state["git_captured_at"] = datetime.now(UTC)
        save_graph_capture(
            git_capture_path,
            identity=capture_identity,
            captured_at=state["git_captured_at"],
            payload={"index": index.model_dump(mode="json")},
        )
        print(
            f"git: {len(selection.selected_commits)} selected, "
            f"{len(selection.boundary_commits)} boundary, "
            f"{len(index.snapshots)} snapshots",
            flush=True,
        )
        return (
            git_selection_events(selection, ids, observed_at=state["git_captured_at"]),
            selection.gaps,
        )

    def github_stage():
        ran.add("github")
        if github_capture_path.exists():
            raise ValueError(
                "Uncheckpointed GitHub capture exists; preserve output and start a fresh directory"
            )
        with Timer() as timer:
            cache = EvidenceCache(args.cache, offline=not args.online)
            discoverer = GitHubDiscoverer(
                config.repository,
                config.github,
                ledger=runner.ledger,
                cache=cache,
                credentials=GitHubCredentials.from_env(config.github),
            )
            discovery = discoverer.run()
        timings["github"] = timer.seconds
        state["discovery"] = discovery
        save_graph_capture(
            github_capture_path,
            identity=capture_identity,
            captured_at=datetime.now(UTC),
            payload={"discovery": discovery.model_dump(mode="json")},
        )
        print(
            f"github: {[i.number for i in discovery.work_items]} "
            f"(online={args.online}, gaps={[g.code for g in discovery.gaps]})",
            flush=True,
        )
        return (
            discovery.to_events(ids),
            discovery.gaps,
        )

    runner.run_stage("git", git_stage)
    runner.run_stage("github", github_stage)
    if "git" not in ran or "github" not in ran:
        # Resumed graph input is the frozen captured value, not today's branches/API.
        if "index" not in state:
            captured = load_graph_capture(git_capture_path, identity=capture_identity)
            state["index"] = GitIndex.model_validate(captured["payload"]["index"])
            state["selection"] = state["index"].selection
            state["git_captured_at"] = datetime.fromisoformat(captured["captured_at"])
        if "discovery" not in state:
            captured = load_graph_capture(github_capture_path, identity=capture_identity)
            state["discovery"] = GitHubDiscovery.model_validate(captured["payload"]["discovery"])
        notes.append("Resumed: completed stages skipped, no new budget spent.")
    snapshot_after = runner.journal.read()
    new_events = len(snapshot_after.events) - len(snapshot_before.events)
    print(f"journal: +{new_events} events ({runner.completed_stages} complete)", flush=True)

    selection, index, discovery = state["selection"], state["index"], state["discovery"]
    coordinator = TemporalCoordinator(config.repository)
    result = coordinator.collect(snapshot_after.events)

    with Timer() as timer:
        history = GitHistory.open(str(args.checkout), repository_url=config.repository.url)
        try:
            content = ContentExtractor.from_history(history).extract(index)
        finally:
            history.close()
    timings["content"] = timer.seconds
    print(f"content: {content.counters.get('parsed_contents', 0)} parsed", flush=True)

    def graph_stage():
        ran.add("graph-neutral-v2")
        graph_gaps = []
        with Timer() as timer:
            graph_path = str(EVAL_ROOT / "graph-neutral-v2")  # Never reinterpret a v1 store.
            graph_settings = config.graph.model_copy(update={"path": graph_path})
            sink = (
                GestaltGraphStore.open(
                    graph_settings,
                    run_id=RUN_ID,
                    node_indexes=NODE_INDEXES,
                    edge_indexes=EDGE_INDEXES,
                )
                if Path(graph_path).exists()
                else GestaltGraphStore.create(
                    graph_settings,
                    run_id=RUN_ID,
                    node_indexes=NODE_INDEXES,
                    edge_indexes=EDGE_INDEXES,
                )
            )
            try:
                mapper = RepositoryMapper(ids, approval=ApprovalStatus.APPROVED)
                # Trusted application policy admits explicit captured evidence, not model publication.
                policy = WritePolicy(
                    principal_id="evaluation:captured-evidence",
                    authorization_fingerprint=json_fingerprint("evaluation-capture-policy-v2"),
                    source_instances=tuple(mapper.source_instance(s) for s in ("git", "github")),
                    collection_ids=(mapper.collection_id,),
                    approvals=(ApprovalStatus.APPROVED,),
                )
                writer = sink.writer(profile=mapper.profile, policy=policy)
                context = mapper.context(run_id=RUN_ID, capture_id=capture_identity)
                known = mapper.entity_ids(index, discovery)

                def batches():
                    stream = chain(
                        mapper.git(index, captured_at=state["git_captured_at"]),
                        mapper.github(discovery, commit_ids=known),
                    )
                    return iter_write_batches(
                        stream,
                        context=context,
                        limits=writer.limits,
                        payload_size=writer.encoded_payload_bytes,
                    )

                entities = relationships = 0
                for value in batches():
                    if isinstance(value, GraphWriteBatch):
                        writer.write(value)
                        entities += len(value.entities)
                        relationships += len(value.relationships)
                    else:
                        graph_gaps.append(value)
                for value in batches():
                    if isinstance(value, GraphWriteBatch):
                        writer.write(value)  # Exact replay cannot add versions/rewind projections.
                state["graph_counts"] = (
                    entities,
                    relationships,
                    entities,
                    relationships,
                    sink.label_counts(NODE_LABELS),
                )
            finally:
                sink.close()
        timings["graph"] = timer.seconds
        written, rels, dup_e, dup_r, _ = state["graph_counts"]
        print(
            f"graph: {written}/{rels} intents acknowledged; {dup_e}/{dup_r} replayed safely",
            flush=True,
        )
        return (), tuple(graph_gaps)

    runner.run_stage("graph-neutral-v2", graph_stage)
    if "graph-neutral-v2" not in ran:
        state["graph_counts"] = (0, 0, 0, 0, {})
        print("graph: stage skipped (resume), 0 writes", flush=True)

    llm_usage = {"requests": 0, "input": 0, "output": 0}
    if args.llm:
        import os

        if not os.environ.get("OPENAI_API_KEY"):
            notes.append("LLM path skipped: OPENAI_API_KEY is not set.")
        else:

            def llm_stage():
                ran.add("llm")
                with Timer() as timer:
                    settings = LLMSettings(
                        enabled=True,
                        privacy_consent=True,
                        provider="openai",
                        model="gpt-4.1-mini",
                        temperature=0.0,
                        max_attempts=2,
                        prompt_version="v1",
                        cache_file=str(EVAL_ROOT / "llm-cache.json"),
                    )
                    model = build_chat_model(settings)
                    enricher = Enricher(
                        model,
                        settings,
                        ledger=runner.ledger,
                        cache=EnrichmentCache(settings.cache_file),
                        run_id=RUN_ID,
                    )
                    item = discovery.work_items[0]
                    outcome = enricher.enrich_summary(
                        subject_id=f"workitem:github:{item.number}",
                        title=item.title,
                        text=item.body or "",
                        info_horizon=datetime.now(UTC),
                    )
                timings["llm"] = timer.seconds
                state["llm_usage"] = {
                    "requests": 1,
                    "input": outcome.provenance.actual_input_tokens,
                    "output": outcome.provenance.actual_output_tokens,
                }
                state["llm_status"] = outcome.status.value
                return (), ()

            runner.run_stage("llm", llm_stage)
            if "llm" in ran:
                llm_usage = state["llm_usage"]
                notes.append(
                    f"LLM path exercised: summary {state['llm_status']} "
                    f"(actual {llm_usage['input']}/{llm_usage['output']} tokens)."
                )
                print(f"llm: {state['llm_status']} {llm_usage}", flush=True)
            else:
                notes.append("LLM stage resumed: cached proposal reused, no new spend.")
                print("llm: stage skipped (resume), 0 spend", flush=True)
    else:
        notes.append("LLM path not requested; pass --llm with OPENAI_API_KEY to exercise it.")

    finished_at = datetime.now(UTC)
    graph_gaps = [gap for gap in runner.journal.read().gaps if gap.source == "repository-mapping"]
    gaps = [*selection.gaps, *index.gaps, *discovery.gaps, *result.gaps, *graph_gaps]
    manifest_out = coordinator.build_manifest(
        run_id=RUN_ID,
        started_at=started_at,
        finished_at=finished_at,
        selection=selection,
        selected_work_items=tuple(item.number for item in discovery.work_items),
        result=result,
        ledger=runner.ledger,
        gaps=gaps,
        config_fingerprint=config_fingerprint(config),
    )
    here = args.output
    (here / "run-manifest.json").write_text(
        manifest_out.model_dump_json(indent=1), encoding="utf-8"
    )

    written, rels, dup_e, dup_r, _ = state["graph_counts"]
    report = EvaluationReport(
        run_id=RUN_ID,
        repository=config.repository.full_name,
        synthetic=False,
        seconds={**timings, "total": time.perf_counter() - overall_start},
        counts={
            "commits": len(selection.selected_commits) + len(selection.boundary_commits),
            "snapshots": len(index.snapshots),
            "work_items": len(discovery.work_items),
            "events": len(result.ordered),
            "effective_events": len(result.effective),
            "graph_duplicates": dup_e,
        },
        budgets=summarize_ledger(runner.ledger),
        storage={
            "graph": storage_bytes(EVAL_ROOT / "graph-neutral-v2"),
            "journal": storage_bytes(EVAL_ROOT / "events.jsonl"),
            "llm_cache": storage_bytes(EVAL_ROOT / "llm-cache.json"),
        },
        quality={},
        gaps=tuple(gaps),
        notes=(
            *notes,
            "Quality is unmeasured on the live slice: no accuracy is claimed.",
            f"Rerun resumes {runner.completed_stages}; completed stages spend nothing.",
        ),
    )
    (here / "evaluation.md").write_text(report.to_markdown(), encoding="utf-8")
    print(f"evaluation: {here / 'evaluation.md'}", flush=True)
    print(f"manifest: {here / 'run-manifest.json'}", flush=True)
    print(
        f"budgets: {summarize_ledger(runner.ledger)} limits: {config.budgets.model_dump()}",
        flush=True,
    )


if __name__ == "__main__":
    main()
