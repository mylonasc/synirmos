"""Measure the current ontology publication/load path on a disposable store.

Run with ``uv run python scripts/ontology_baseline.py > results.json``.
This is a fixture baseline, not a capacity or production-scale claim. It uses
only the installed GestaltDB/Synirmos stack, no network, models or user data.

Reported numbers are medians of repeated in-process operations. ``peak_rss_kb``
is process-wide ``ru_maxrss`` (KiB on Linux), so it includes interpreter and
fixture overhead; compare configs within one run, not as an absolute limit.
"""

from __future__ import annotations

import json
import platform
import resource
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from synirmos.core.contracts import canonical_json, json_fingerprint
from synirmos.core.graph import (
    ApprovalStatus,
    GraphWriteBatch,
    ScopeGrant,
    ScopeRequest,
    WriteLimits,
)
from synirmos.core.limits import ReadLimits
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.ontology import OntologyMapper, load_active_release
from synirmos.storage.ontology import ontology_profile
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

AT = datetime(2026, 11, 30, tzinfo=UTC)
SCALES = ((10, 0), (100, 0), (500, 0), (100, 100), (500, 500))


def registry_for(classes: int, properties: int) -> OntologyRegistry:
    registry = OntologyRegistry(updated_at=AT)
    for index in range(classes):
        registry, _ = registry.register_class(
            OntologyClass(
                class_id=f"onto:c{index}",
                name=f"Class {index}",
                parent_ids=() if index == 0 else (f"onto:c{index - 1}",),
            ),
            at=AT,
        )
    for index in range(properties):
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=f"onto:p{index}",
                name=f"property {index}",
                domains=(f"onto:c{index % classes}",),
                ranges=(f"onto:c{(index + 1) % classes}",),
            ),
            at=AT,
        )
    return registry


def scope_at(store, mapper, point, *, max_results: int):
    limits = ReadLimits(max_results=max_results, max_output_bytes=64 * 1024 * 1024)
    pin = GestaltReadSessionFactory(store).pin(
        graph_profile_fingerprint=ontology_profile().fingerprint, point=point
    )
    grant = ScopeGrant(
        principal_id="baseline",
        authorization_fingerprint=json_fingerprint("baseline"),
        snapshot=pin,
        collection_ids=(mapper.collection_id,),
        source_instances=(mapper.source_instance,),
        approvals=(ApprovalStatus.APPROVED,),
        limits=limits,
    )
    return grant.restrict(ScopeRequest(point=point, limits=limits))


def median_ms(operation, repeats: int = 5) -> float:
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(samples), 3)


def measure(root: Path, classes: int, properties: int, *, format: str = "v3") -> dict:
    from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper

    mapper = OntologyBundleMapper() if format == "v4" else OntologyMapper()
    policy = WritePolicy(
        principal_id="baseline",
        authorization_fingerprint=json_fingerprint("policy"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    release = registry_for(classes, properties).release("v1", at=AT, created_by="baseline")
    items = list(mapper.project(release))
    artifact_bytes = len(
        canonical_json(items[0].model_dump(mode="json", exclude={"intent", "version_id"}))
    )
    member_bytes = sum(
        len(canonical_json(item.model_dump(mode="json", exclude={"intent", "version_id"})))
        for item in items[1:-1]
    )
    release_bytes = len(canonical_json(release.model_dump(mode="json")))

    with GestaltGraphStore.create(
        GraphSettings(path=str(root / f"g-{format}-{classes}-{properties}")),
        run_id="baseline",
        node_indexes=("prov_run_id",),
    ) as store:
        write_limits = WriteLimits(max_payload_bytes=64 * 1024 * 1024)
        writer = store.writer(profile=mapper.profile, policy=policy, limits=write_limits)
        context = mapper.context(run_id="baseline", capture_id=release.version)
        artifact_encoded_bytes = writer.encoded_payload_bytes(
            GraphWriteBatch(context=context, entities=(items[0],))
        )
        start = time.perf_counter()
        batches = 0
        for batch in iter_write_batches(
            mapper.project(release),
            context=context,
            payload_size=writer.encoded_payload_bytes,
            limits=write_limits,
        ):
            writer.write(batch)
            batches += 1
        publish_ms = round((time.perf_counter() - start) * 1000, 3)
        store.prepare_reads()
        point = ReadPoint(valid_time=AT, info_horizon=AT)
        scope = scope_at(store, mapper, point, max_results=len(items) + 10)
        loaded = load_active_release(store, scope)
        assert loaded == release
        # Large fixtures are intentionally measured once: repeated full loads
        # dominate wall time without adding information to a fixture baseline.
        repeats = 5 if max(classes, properties) <= 100 else 1
        return {
            "format": format,
            "classes": classes,
            "properties": properties,
            "hierarchy_edges": max(classes - 1, 0),
            "mapping_items": len(items),
            "native_commits": len(tuple(store._db.temporal.iter_temporal_commits())),
            "publish_batches": batches,
            "publish_ms": publish_ms,
            "load_ms": median_ms(lambda: load_active_release(store, scope), repeats),
            "reconstruct_project_ms": median_ms(lambda: list(mapper.project(release)), repeats),
            "release_bytes": release_bytes,
            "artifact_bytes": artifact_bytes,
            "artifact_encoded_bytes": artifact_encoded_bytes,
            "member_bytes": member_bytes,
            "exceeds_default_1mib_record": artifact_encoded_bytes > 1024 * 1024,
            "projection_over_artifact": round(member_bytes / artifact_bytes, 3)
            if artifact_bytes
            else None,
            "peak_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        }


def measure_interrupted(root: Path, classes: int = 100, properties: int = 0) -> dict:
    """Publish every member but the activation marker, then time recovery."""

    mapper = OntologyMapper()
    policy = WritePolicy(
        principal_id="baseline",
        authorization_fingerprint=json_fingerprint("policy"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    release = registry_for(classes, properties).release("v1", at=AT, created_by="baseline")
    items = list(mapper.project(release))
    with GestaltGraphStore.create(
        GraphSettings(path=str(root / f"interrupted-{classes}-{properties}")),
        run_id="baseline",
        node_indexes=("prov_run_id",),
    ) as store:
        write_limits = WriteLimits(max_payload_bytes=64 * 1024 * 1024)
        writer = store.writer(profile=mapper.profile, policy=policy, limits=write_limits)
        context = mapper.context(run_id="baseline", capture_id=release.version)
        start = time.perf_counter()
        for batch in iter_write_batches(
            items[:-1],
            context=context,
            payload_size=writer.encoded_payload_bytes,
            limits=write_limits,
        ):
            writer.write(batch)
        prefix_ms = round((time.perf_counter() - start) * 1000, 3)
        store.prepare_reads()
        scope = scope_at(
            store,
            mapper,
            ReadPoint(valid_time=AT, info_horizon=AT),
            max_results=len(items) + 10,
        )
        inactive_error = None
        try:
            load_active_release(store, scope)
        except ValueError as error:  # no approved activation is the expected state
            inactive_error = str(error)
        start = time.perf_counter()
        for batch in iter_write_batches(
            items,
            context=context,
            payload_size=writer.encoded_payload_bytes,
            limits=write_limits,
        ):
            writer.write(batch)
        recovery_ms = round((time.perf_counter() - start) * 1000, 3)
        store.prepare_reads()
        # A pin binds the read snapshot: re-pin after recovery, like the
        # conformance test does, instead of reusing the pre-recovery scope.
        recovered = scope_at(
            store,
            mapper,
            ReadPoint(valid_time=AT, info_horizon=AT),
            max_results=len(items) + 10,
        )
        assert load_active_release(store, recovered) == release
        return {
            "classes": classes,
            "properties": properties,
            "prefix_publish_ms": prefix_ms,
            "inactive_prefix_error": inactive_error,
            "recovery_publish_ms": recovery_ms,
        }


def main() -> None:
    results = []
    with tempfile.TemporaryDirectory(prefix="synirmos-ontology-baseline-") as temp:
        root = Path(temp)
        for classes, properties in SCALES:
            for format in ("v3", "v4"):
                print(
                    f"measuring {format} {classes} classes / {properties} properties",
                    file=sys.stderr,
                )
                results.append(measure(root, classes, properties, format=format))
        print("measuring interrupted publication", file=sys.stderr)
        interrupted = measure_interrupted(root)
    print(
        json.dumps(
            {
                "gestaltdb": version("gestaltdb"),
                "python": platform.python_version(),
                "platform": platform.platform(),
                "note": "fixture baseline; peak_rss_kb is process-wide ru_maxrss",
                "results": results,
                "interrupted_publication": interrupted,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
