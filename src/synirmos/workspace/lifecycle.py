"""Opt-in ontology release publishing, staged induction, and KG staging workflows."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.graph import WriteLimits
from ..core.limits import ReadLimits
from ..core.primitives import ensure_utc
from ..ontology import Ontology

if TYPE_CHECKING:
    from .kb import KnowledgeBase


def publish_ontology(
    kb: KnowledgeBase,
    ontology_or_document,
    *,
    version: str | None = None,
    at: datetime | None = None,
    created_by: str = "local",
    supersedes: str | None = None,
    base_iri: str | None = None,
    limits: WriteLimits | None = None,
):
    """Persist one immutable ontology release into the workspace graph."""
    from ..processing.ontology.document import OntologyDocument
    from ..processing.ontology.rdf import DEFAULT_BASE_IRI
    from ..processing.ontology.registry import OntologyRegistry
    from ..staging.workflow import make_published_release
    from ..storage.mappings.ontology_bundle import (
        OntologyBundleMapper,
        publish_bundle_release,
    )

    active_at = ensure_utc(at) if at is not None else datetime.now(UTC)
    if isinstance(ontology_or_document, OntologyDocument):
        doc = ontology_or_document
        release = doc.release(at=active_at, created_by=created_by)
    elif isinstance(ontology_or_document, Ontology):
        base_release = ontology_or_document._release
        reg = OntologyRegistry(
            classes=base_release.classes,
            properties=base_release.properties,
            updated_at=active_at,
        )
        doc = OntologyDocument.from_registry(
            reg,
            version=version or base_release.version,
            supersedes=supersedes,
            base_iri=base_iri or DEFAULT_BASE_IRI,
        )
        release = doc.release(at=active_at, created_by=created_by)
    elif isinstance(ontology_or_document, OntologyRegistry):
        if not version:
            raise ValueError("version is required when publishing an OntologyRegistry")
        doc = OntologyDocument.from_registry(
            ontology_or_document,
            version=version,
            supersedes=supersedes,
            base_iri=base_iri or DEFAULT_BASE_IRI,
        )
        release = doc.release(at=active_at, created_by=created_by)
    else:
        raise TypeError(
            "ontology_or_document must be an Ontology, OntologyDocument, or OntologyRegistry"
        )
    mapper = OntologyBundleMapper()
    with kb._write_lock:
        publish_bundle_release(
            kb._graph,
            release,
            mapper=mapper,
            run_id=kb._graph.run_id,
            limits=limits,
            document=doc,
        )
    kb._ontology = Ontology(release)
    return make_published_release(release, mapper.release_id(release.version))


def select_ontology(
    kb: KnowledgeBase,
    *,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    activation_id: str | None = None,
    limits: ReadLimits | None = None,
):
    """Load the active or pinned ontology release from the workspace graph."""
    from ..staging.workflow import make_published_release
    from ..storage.mappings.ontology import GraphOntologyContextProvider

    provider = GraphOntologyContextProvider()
    with kb.read_view(
        as_of=as_of,
        valid_time=valid_time,
        info_horizon=info_horizon,
        ontology_release=activation_id,
        limits=limits,
    ) as session:
        policy = (
            provider.select(reader=session.reader)
            if activation_id is None
            else provider.select_pinned(reader=session.reader)
        )
    return make_published_release(policy.release, policy.activation_id)


def stage_ontology_induction(
    kb: KnowledgeBase,
    sample,
    *,
    at: datetime | None = None,
    ontology_release: str | None = None,
    model,
    prompt,
    propose,
    limits=None,
    brief: str = "",
    query=None,
    read_limits: ReadLimits | None = None,
):
    """Run bounded ontology induction and stage proposals without mutating the graph."""
    from ..processing.ontology.induction import run_induction
    from ..processing.ontology.induction_review import stage_induction
    from ..storage.mappings.ontology import GraphOntologyContextProvider

    provider = GraphOntologyContextProvider()
    active_at = ensure_utc(at) if at is not None else datetime.now(UTC)
    with kb.read_view(
        as_of=active_at,
        ontology_release=ontology_release,
        limits=read_limits,
    ) as session:
        policy = (
            provider.select(reader=session.reader)
            if ontology_release is None
            else provider.select_pinned(reader=session.reader)
        )
        if session.scope.snapshot.ontology_release != policy.activation_id:
            with kb.read_view(
                as_of=active_at,
                ontology_release=policy.activation_id,
                limits=read_limits,
            ) as pinned:
                run = run_induction(
                    sample,
                    scope=pinned.scope,
                    release=policy.release,
                    release_id=policy.activation_id,
                    model=model,
                    prompt=prompt,
                    propose=propose,
                    limits=limits,
                    brief=brief,
                    reader=pinned.reader if query is not None else None,
                    query=query,
                )
        else:
            run = run_induction(
                sample,
                scope=session.scope,
                release=policy.release,
                release_id=policy.activation_id,
                model=model,
                prompt=prompt,
                propose=propose,
                limits=limits,
                brief=brief,
                reader=session.reader if query is not None else None,
                query=query,
            )
    staged = (
        stage_induction(run, base=policy.release, activation_id=policy.activation_id)
        if run.abstention is None and run.proposals
        else None
    )
    return run, staged


def apply_ontology_induction(
    kb: KnowledgeBase,
    stage,
    review,
    *,
    version: str,
    at: datetime,
    audit_path: str | Path,
    base_iri: str | None = None,
):
    """Apply a reviewed staged ontology induction atomically as a new immutable release."""
    from ..storage.mappings.induced_release import publish_induced_release
    from ..storage.mappings.ontology_bundle import OntologyBundleMapper

    active_at = ensure_utc(at)
    mapper = OntologyBundleMapper()
    with kb._write_lock:
        with kb.read_view(
            as_of=active_at,
            graph_profile_fingerprint=mapper.profile.fingerprint,
        ) as session:
            reviewed = publish_induced_release(
                kb._graph,
                stage,
                review,
                current_scope=session.scope,
                mapper=mapper,
                version=version,
                at=active_at,
                audit_path=Path(audit_path),
                run_id=kb._graph.run_id,
                base_iri=base_iri,
            )
    kb._ontology = Ontology(reviewed.release)
    return reviewed


def open_staging(
    kb: KnowledgeBase,
    staging_path: str | Path,
    *,
    ontology: Ontology | None = None,
    release=None,
    source_instance: str = "resolution:canonical",
    resolution=None,
    limits: WriteLimits | None = None,
):
    """Open an opt-in ``KnowledgeStaging`` workflow for proposing, reviewing, and applying KG changes."""
    from ..staging.workflow import KnowledgeStaging, PublishedRelease

    if release is not None:
        if not isinstance(release, PublishedRelease):
            raise TypeError("release must be a PublishedRelease")
        schema = release.schema
        release_id: str | None = release.activation_id
    else:
        active = ontology if ontology is not None else kb._ontology
        if active is None:
            raise ValueError("staging requires an ontology or published release")
        schema = active.schema
        release_id = None
    return KnowledgeStaging(
        kb._graph,
        staging_path=staging_path,
        schema=schema,
        ontology_release_id=release_id,
        run_id=kb._graph.run_id,
        source_instance=source_instance,
        resolution=resolution,
        limits=limits,
    )
