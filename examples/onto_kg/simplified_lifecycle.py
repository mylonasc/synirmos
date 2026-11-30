"""Simplified ontology lifecycle through the Stage 4 composition helpers.

Offline end-to-end: author a tiny ontology, freeze the canonical pair,
publish the bundle, reload it through a scoped session and compile both
projections — three helper calls instead of hand-assembled contexts,
batches, pins, grants and sessions. No models, no network, no user data.
"""

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ScopeGrant, ScopeRequest
from synirmos.core.temporal import ReadPoint
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.storage.composition import open_graph_store, publish_items, scoped_session
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

AT = datetime(2026, 11, 30, tzinfo=UTC)


def author_example() -> OntologyDocument:
    """Build a two-class ontology and freeze the canonical pair."""

    registry = OntologyRegistry(updated_at=AT)
    registry, _ = registry.register_class(
        OntologyClass(
            class_id="onto:artifact",
            name="Artifact",
            definition="A preserved item under review.",
        ),
        at=AT,
    )
    registry, _ = registry.register_class(
        OntologyClass(
            class_id="onto:archive",
            name="Archive",
            definition="A collection that holds artifacts.",
        ),
        at=AT,
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:holds",
            name="HOLDS",
            definition="Links an archive to an artifact it holds.",
            domains=("onto:archive",),
            ranges=("onto:artifact",),
        ),
        at=AT,
    )
    return OntologyDocument.from_registry(registry, version="v1")


def main(path: str | Path) -> dict:
    """Run the lifecycle against a store at `path`; return the verified outcome."""

    mapper = OntologyBundleMapper()
    policy = WritePolicy(
        principal_id="demo",
        authorization_fingerprint=json_fingerprint("demo"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(mapper.approval,),
    )
    document = author_example()
    with open_graph_store(path, profile=mapper.profile, run_id="demo") as store:
        release = document.release(at=AT, created_by="demo")
        publish_items(
            store,
            mapper.project(release, document=document),
            mapper=mapper,
            policy=policy,
            run_id="demo",
            capture_id=release.version,
        )
        point = ReadPoint(valid_time=AT, info_horizon=AT)
        # The host issues the grant; a request can only narrow it.
        grant = ScopeGrant(
            snapshot=GestaltReadSessionFactory(store).pin(
                point=point, graph_profile_fingerprint=mapper.profile.fingerprint
            ),
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            principal_id="demo",
            authorization_fingerprint=policy.authorization_fingerprint,
        )
        with scoped_session(store, grant=grant, request=ScopeRequest(point=point)) as session:
            selected = GraphOntologyContextProvider().select(reader=session.reader)
            compiled = selected.compilation
    assert selected.release == release
    assert selected.activation_id == mapper.release_id("v1")
    return {
        "release_fingerprint": release.fingerprint,
        "pair_fingerprint": document.fingerprint,
        "schema_fingerprint": compiled.extraction_schema_fingerprint,
        "native_revision": compiled.native_revision,
    }


if __name__ == "__main__":
    with TemporaryDirectory(prefix="synirmos-simplified-lifecycle-") as tmp:
        outcome = main(tmp)
    for key, value in outcome.items():
        print(f"{key}: {value}")
