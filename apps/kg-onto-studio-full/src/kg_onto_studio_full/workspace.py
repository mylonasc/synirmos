"""Host authority, immutable source bytes, and a small catalog for UI handles.

Synirmos owns the graph, history and review ledger. The catalog only indexes
source inputs, artifact exports, and saved read handles; it is not a graph store.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from synirmos.core.extraction import ExtractionSubject
from synirmos.core.graph import ApprovalStatus, ReadView
from synirmos.core.limits import ReadLimits
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.staging import PublishedRelease
from synirmos.staging.workflow import make_published_release
from synirmos.storage.composition import open_graph_store, open_read_session
from synirmos.storage.document_ingest import ingest_document
from synirmos.storage.errors import GraphError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.ontology_bundle import (
    OntologyBundleMapper,
    publish_bundle_release,
)
from synirmos.storage.ontology import ontology_bundle_profile
from synirmos.storage.readers import GestaltReadSessionFactory

from .structure import captured_sections

SOURCE = "documents:onto-studio"
RESOLVED = "resolution:canonical"
ONTOLOGY = "ontology:releases"
ACTOR = "local-reviewer"
RUN = "kg-onto-studio-full"
APPROVED = ApprovalStatus.APPROVED
TEXT_LIMIT = 48_000
CATALOG_LIMIT = 256
# Full-novel staging (the 15-chapter Baskerville sample) needs 430 chunk slots.
CATALOG_LIMITS = {"proposal": 1024}
PROFILE_FINGERPRINT = ontology_bundle_profile().fingerprint
READ_LIMITS = ReadLimits(max_results=4096, max_output_bytes=8_388_608)


def now() -> datetime:
    return datetime.now(UTC)


def point(at: datetime | None = None) -> ReadPoint:
    at = at or now()
    return ReadPoint(valid_time=at, info_horizon=at)


class Missing(ValueError):
    """Unknown workspace handle."""


class Workspace:
    def __init__(self, root: Path, *, env: Mapping[str, str] | None = None) -> None:
        self.root = root
        self._env = env

    def reset(self) -> dict[str, object]:
        """Delete all graph data, staged proposals, caches, pins, indexes, and sources.

        Preserves configured LLM providers, saved API keys, and model settings
        so the user can start fresh without re-entering credentials.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "workspace.lock").open("a") as lock:
            try:
                flock(lock, LOCK_EX | LOCK_NB)
            except BlockingIOError as exc:
                raise GraphError(
                    "Workspace is busy; retry after the other request finishes"
                ) from exc
            for folder in ("graph", "index", "artifacts", "simple_kb"):
                target = self.root / folder
                if target.exists():
                    shutil.rmtree(target)
            for filename in (
                "staging.jsonl",
                "agent-cache.json",
                "simple_kb_meta.json",
                "simple-agent-cache.json",
            ):
                (self.root / filename).unlink(missing_ok=True)
            with closing(
                sqlite3.connect(self.root / "catalog.sqlite3", check_same_thread=False)
            ) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS catalog ("
                    "kind TEXT, id TEXT, data TEXT, PRIMARY KEY (kind, id))"
                )
                with db:
                    db.execute(
                        "DELETE FROM catalog WHERE kind NOT IN (?, ?, ?)",
                        ("settings", "provider", "provider_secret"),
                    )
            with open_graph_store(
                self.root / "graph", profile=ontology_bundle_profile(), run_id=RUN, reopen=True
            ):
                pass
        return {"reset": True, "preserved": ["settings", "providers"]}

    @contextmanager
    def transaction(self, *, lock_timeout: float = 0) -> Iterator[Workbench]:
        """Serialize graph/ledger access, optionally waiting briefly for the lock."""
        self.root.mkdir(parents=True, exist_ok=True)
        deadline = monotonic() + lock_timeout
        with (self.root / "workspace.lock").open("a") as lock:
            while True:
                try:
                    flock(lock, LOCK_EX | LOCK_NB)
                    break
                except BlockingIOError as exc:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise GraphError(
                            "Workspace is busy; retry after the other request finishes"
                        ) from exc
                    sleep(min(remaining, 0.05))
            with closing(
                sqlite3.connect(self.root / "catalog.sqlite3", check_same_thread=False)
            ) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS catalog ("
                    "kind TEXT, id TEXT, data TEXT, PRIMARY KEY (kind, id))"
                )
                with open_graph_store(
                    self.root / "graph", profile=ontology_bundle_profile(), run_id=RUN, reopen=True
                ) as store:
                    yield Workbench(self.root, db, store, env=self._env)


class Workbench:
    def __init__(self, root, db, store, *, env: Mapping[str, str] | None = None) -> None:
        self.root: Path = root
        self.db: sqlite3.Connection = db
        self.store = store
        self._env = env

    @property
    def env(self) -> Mapping[str, str]:
        """Return the process environment (or injected test environment)."""
        return os.environ if self._env is None else self._env

    def rows(self, kind: str) -> list[dict]:
        return [
            json.loads(data)
            for (data,) in self.db.execute(
                "SELECT data FROM catalog WHERE kind = ? ORDER BY rowid DESC", (kind,)
            )
        ]

    def get(self, kind: str, handle: str) -> dict:
        row = self.db.execute(
            "SELECT data FROM catalog WHERE kind = ? AND id = ?", (kind, handle)
        ).fetchone()
        if row is None:
            raise Missing(f"Unknown {kind}: {handle}")
        return json.loads(row[0])

    def put(self, kind: str, handle: str, data: dict) -> dict:
        with self.db:
            self.db.execute(
                "INSERT INTO catalog VALUES (?, ?, ?) ON CONFLICT(kind, id) DO UPDATE "
                "SET data = excluded.data",
                (kind, handle, json.dumps(data)),
            )
        return data

    def require_capacity(self, kind: str, needed: int = 1) -> None:
        """Fail closed when the bounded local catalog has no capacity for kind."""
        (count,) = self.db.execute(
            "SELECT count(*) FROM catalog WHERE kind = ?", (kind,)
        ).fetchone()
        limit = CATALOG_LIMITS.get(kind, CATALOG_LIMIT)
        if count + needed > limit:
            raise ValueError(f"Local demo limit reached for {kind} ({limit})")

    def publish_artifact(self, artifact: OntologyDocument, at: datetime) -> dict:
        self.require_capacity("release")
        if any(row["version"] == artifact.version for row in self.rows("release")):
            raise ValueError("Choose a new immutable ontology version")
        handle = uuid4().hex
        target = self.root / "artifacts" / handle
        artifact.write(target, "ontology")
        checked = OntologyDocument.read(target, "ontology", base_iri=artifact.base_iri)
        mapper = OntologyBundleMapper()
        release_obj = checked.release(at=at, created_by=ACTOR)
        publish_bundle_release(
            self.store,
            release_obj,
            mapper=mapper,
            run_id=RUN,
            document=checked,
        )
        release = make_published_release(release_obj, mapper.release_id(release_obj.version))
        self.store.prepare_reads()
        return self.put(
            "release",
            release.activation_id,
            {
                "id": release.activation_id,
                "version": release.release.version,
                "fingerprint": release.release.fingerprint,
                "artifact": handle,
                "base_iri": checked.base_iri,
                "published_at": at.isoformat(),
                "supersedes": release.release.supersedes,
            },
        )

    def author(self, version, classes, properties, supersedes=None) -> dict:
        at = now()
        previous = self.get("release", supersedes)["version"] if supersedes else None
        registry = OntologyRegistry(updated_at=at)
        for item in classes:
            registry, _ = registry.register_class(OntologyClass.model_validate(item), at=at)
        for item in properties:
            registry, _ = registry.register_property(OntologyProperty.model_validate(item), at=at)
        return self.publish_artifact(
            OntologyDocument.from_registry(registry, version=version, supersedes=previous), at
        )

    def capture(self, *, title: str, text: str, media_type: str, sample: str | None = None) -> dict:
        data = text.encode("utf-8")
        if not text.strip() or len(data) > TEXT_LIMIT:
            raise ValueError(f"Capture requires nonblank text of at most {TEXT_LIMIT} UTF-8 bytes")
        for existing in self.rows("source"):
            if (
                existing["title"] == title
                and existing["media_type"] == media_type
                and existing["text"] == text
            ):
                return existing
        self.require_capacity("source")
        at = now()
        parser = TextParser()
        chunker = (
            LangChainChunker(
                ChunkingSettings(max_input_bytes=TEXT_LIMIT, max_chunks=65), section_parser=parser
            )
            if media_type == "text/markdown"
            else None
        )
        added = ingest_document(
            self.store,
            uuid4().hex,
            title,
            data,
            source_instance=SOURCE,
            timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
            run_id=RUN,
            approval=APPROVED,
            media_type=media_type,
            parser=parser,
            chunker=chunker,
        )
        revision_id = added.revision.revision_id
        return self.put(
            "source",
            revision_id,
            {
                "id": revision_id,
                "title": title,
                "text": text,
                "sample": sample,
                "media_type": media_type,
                "document_id": added.document_id,
                "sections": captured_sections(added),
                "chunks": [added.subject(chunk).model_dump(mode="json") for chunk in added.chunks],
            },
        )

    def subject(self, source: dict, chunk: int) -> tuple[ExtractionSubject, bytes]:
        if not 0 <= chunk < len(source["chunks"]):
            raise ValueError("Choose an existing source chunk")
        subject = ExtractionSubject.model_validate(source["chunks"][chunk])
        raw = source["text"].encode("utf-8")
        subject.verify(raw)
        return subject, raw

    def release(self, activation: str | None, *, at: ReadPoint) -> PublishedRelease:
        provider = GraphOntologyContextProvider()
        with open_read_session(
            self.store,
            point=at,
            graph_profile_fingerprint=PROFILE_FINGERPRINT,
            limits=READ_LIMITS,
            ontology_release=activation,
        ) as session:
            policy = (
                provider.select(reader=session.reader)
                if activation is None
                else provider.select_pinned(reader=session.reader)
            )
        return make_published_release(policy.release, policy.activation_id)

    @contextmanager
    def session(self, activation: str | None, *, at: ReadPoint | None = None, rule_pack_id=None):
        at = at or point()
        release = self.release(activation, at=at)
        with open_read_session(
            self.store,
            point=at,
            graph_profile_fingerprint=PROFILE_FINGERPRINT,
            limits=READ_LIMITS,
            ontology_release=release.activation_id,
            rule_pack_id=rule_pack_id,
        ) as session:
            yield session, release

    def save_pin(self, label: str, activation: str | None) -> dict:
        self.require_capacity("pin")
        handle = uuid4().hex
        with self.session(activation) as (session, _):
            return self.put(
                "pin",
                handle,
                {"id": handle, "label": label, "scope": session.scope.model_dump(mode="json")},
            )

    @contextmanager
    def replay(self, handle: str, *, rule_pack_id: str | None = None):
        saved = self.get("pin", handle)
        scope = ReadView.model_validate(saved["scope"])
        with self.replay_scope(scope, rule_pack_id=rule_pack_id) as replayed:
            yield replayed

    @contextmanager
    def replay_scope(self, scope: ReadView, *, rule_pack_id: str | None = None):
        """Open an exact host-persisted scope without falling back to current graph state."""
        factory = GestaltReadSessionFactory(self.store)
        if rule_pack_id is not None:
            snapshot = scope.snapshot
            # Authenticate the saved handle before deriving a pack-bound pin
            # over the same history prefix, clocks and ontology activation.
            with factory.open(scope):
                derived = factory.pin(
                    point=snapshot.point,
                    through_commit=snapshot.commit_horizon,
                    ontology_release=snapshot.ontology_release,
                    graph_profile_fingerprint=snapshot.graph_profile_fingerprint,
                    rule_pack_id=rule_pack_id,
                    event_end=snapshot.event_end,
                )
            scope = scope.model_copy(update={"snapshot": derived})
        with factory.open(scope) as inner:
            pinned = GraphOntologyContextProvider().select_pinned(reader=inner.reader)
            release = make_published_release(pinned.release, pinned.activation_id)
            yield inner, release
