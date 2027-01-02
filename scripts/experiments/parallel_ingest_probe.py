"""Run `python -m scripts.experiments.parallel_ingest_probe` for offline worker scaling."""

import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter, sleep

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.sources.text_document import capture_text


def run(overlap: bool, slow_first: bool):
    at = datetime(2026, 1, 1, tzinfo=UTC)
    docs = [
        capture_text(
            f"Note {i}",
            document=TextDocument(key=SourceKey(source_instance="probe", native_key=f"{i}.txt")),
            timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
        )
        for i in range(16)
    ]

    def parse(source, out):
        text = source.data.decode()
        owner = out.entity("Note", key="shared" if overlap else text, evidence=text)
        out.native_passage(text, owner=owner, locator=text)

    lock = Lock()

    def extract(passage, schema, context=None):
        nonlocal calls, active, peak
        with lock:
            active += 1
            calls += 1
            peak = max(peak, active)
        sleep(0.1 if slow_first and passage.text == "Note 0" else 0.025)
        with lock:
            active -= 1
        return {"entities": [], "relations": []}

    reference = None
    ontology = Ontology.structural()
    results = {workers: [] for workers in (1, 2, 4, 8)}
    peaks = dict.fromkeys(results, 0)
    for order in (results, reversed(results), results):
        for workers in order:
            active = calls = peak = 0
            with (
                TemporaryDirectory() as tmp,
                KnowledgeBase.open(Path(tmp), ontology=ontology) as kb,
            ):
                start = perf_counter()
                report = kb.ingest_many(
                    docs,
                    fallback=parse,
                    pipeline=Pipeline(extractor=extract),
                    workers=workers,
                    parallel_callbacks=True,
                )
                results[workers].append(perf_counter() - start)
                peaks[workers] = max(peaks[workers], peak)
                if calls != len(docs) or report.observations != len(docs):
                    raise RuntimeError("Request count mismatch")
                result = (report, kb.cypher("MATCH (n:Note) RETURN count(n) AS n").records)
                if reference is None:
                    reference = result
                elif result != reference:
                    raise RuntimeError("Ingestion diverged from the sequential baseline")
    for workers, times in results.items():
        print(
            json.dumps(
                dict(
                    overlap=overlap,
                    slow_first=slow_first,
                    workers=workers,
                    requests=calls,
                    peak=peaks[workers],
                    median_s=median(times),
                    range_s=[min(times), max(times)],
                )
            )
        )


if __name__ == "__main__":
    run(False, False)
    run(True, True)
