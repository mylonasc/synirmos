"""Bounded reasoning sessions, RulePacks, modal accessibility, and audited amendments."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..core.graph import WriteLimits
from ..core.limits import ReadLimits
from ..core.temporal import RevisionTiming, ValidInterval

if TYPE_CHECKING:
    from .kb import KnowledgeBase


def open_reasoning(
    kb: KnowledgeBase, session, *, frozen_reads: Mapping[str, bytes] | None = None, limits=None
):
    """Open a bounded ``GestaltPointReasoningSession`` over a pinned read session."""
    del kb
    from ..storage.mappings.ontology import GraphOntologyContextProvider
    from ..storage.point_reasoning import GestaltPointReasoningSession

    return GestaltPointReasoningSession(
        session.reader,
        GraphOntologyContextProvider(),
        frozen_reads=dict(frozen_reads or {}),
        limits=limits,
    )


def publish_rule_pack(
    kb: KnowledgeBase,
    pack,
    *,
    source_instance: str = "reasoning:rule-packs",
    limits: WriteLimits | None = None,
) -> str:
    """Persist a versioned reasoning ``RulePack`` into the workspace graph."""
    from ..storage.composition import publish_items
    from ..storage.mappings.rule_pack import RulePackMapper

    mapper = RulePackMapper(source_instance=source_instance)
    with kb._write_lock:
        publish_items(
            kb._graph,
            (mapper.project(pack),),
            mapper=mapper,
            run_id=kb._graph.run_id,
            capture_id=pack.fingerprint,
            limits=limits,
        )
    return mapper.identifier(pack)


def publish_world_accessibility(
    kb: KnowledgeBase,
    accessibility,
    *,
    timing: RevisionTiming | None = None,
    source_instance: str = "reasoning:world-access",
    limits: WriteLimits | None = None,
) -> str:
    """Persist a modal ``WorldAccessibility`` link into the workspace graph."""
    from ..storage.composition import publish_items
    from ..storage.mappings.accessibility import WorldAccessMapper

    active_timing = timing
    if active_timing is None:
        now = datetime.now(UTC)
        active_timing = RevisionTiming(
            valid=ValidInterval(start=now), observed_at=now, info_horizon=now
        )
    mapper = WorldAccessMapper(source_instance=source_instance)
    item = mapper.project(accessibility, active_timing)
    with kb._write_lock:
        publish_items(
            kb._graph,
            (item,),
            mapper=mapper,
            run_id=kb._graph.run_id,
            capture_id=item.entity_id,
            limits=limits,
        )
    return item.entity_id


def merge_entities(
    kb: KnowledgeBase,
    decision,
    *,
    ontology_release: str,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    source_instance: str = "resolution:equality",
    limits: WriteLimits | None = None,
    read_limits: ReadLimits | None = None,
):
    """Record a reversible entity equivalence merge at the current commit head."""
    from ..runtime.equality import merge_reviewed_equality
    from ..storage.mappings.equality import EqualityMapper
    from ..storage.mappings.ontology import GraphOntologyContextProvider

    mapper = EqualityMapper(source_instance=source_instance)
    provider = GraphOntologyContextProvider()
    decided_at = decision.review.decided_at
    with kb._write_lock:
        with kb.read_view(
            valid_time=valid_time or decided_at,
            info_horizon=info_horizon or decided_at,
            ontology_release=ontology_release,
            limits=read_limits,
        ) as session:
            ont = provider.select_pinned(reader=session.reader)
            writer = kb._graph.writer(profile=mapper.profile, limits=limits)
            receipt = merge_reviewed_equality(
                decision,
                reader=session.reader,
                ontology=ont,
                mapper=mapper,
                writer=writer,
                run_id=kb._graph.run_id,
            )
        kb._graph.prepare_reads()
    return receipt


def unmerge_entities(
    kb: KnowledgeBase,
    decision,
    *,
    ontology_release: str,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    source_instance: str = "resolution:equality",
    limits: WriteLimits | None = None,
    read_limits: ReadLimits | None = None,
):
    """Reverse a previously recorded entity equivalence merge."""
    from ..runtime.equality import unmerge_reviewed_equality
    from ..storage.mappings.equality import EqualityMapper
    from ..storage.mappings.ontology import GraphOntologyContextProvider

    mapper = EqualityMapper(source_instance=source_instance)
    provider = GraphOntologyContextProvider()
    decided_at = decision.review.decided_at
    with kb._write_lock:
        with kb.read_view(
            valid_time=valid_time or decided_at,
            info_horizon=info_horizon or decided_at,
            ontology_release=ontology_release,
            limits=read_limits,
        ) as session:
            ont = provider.select_pinned(reader=session.reader)
            writer = kb._graph.writer(profile=mapper.profile, limits=limits)
            receipt = unmerge_reviewed_equality(
                decision,
                reader=session.reader,
                ontology=ont,
                mapper=mapper,
                writer=writer,
                run_id=kb._graph.run_id,
            )
        kb._graph.prepare_reads()
    return receipt


def record_synthesis(
    kb: KnowledgeBase,
    decision,
    *,
    ontology_release: str,
    revisions: Mapping[str, bytes],
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    source_instance: str = "synthesis:reviewed",
    limits: WriteLimits | None = None,
    read_limits: ReadLimits | None = None,
):
    """Record a cross-passage synthesis claim grounded in multiple evidence passages."""
    from ..runtime.synthesis import record_reviewed_synthesis
    from ..storage.mappings.ontology import GraphOntologyContextProvider
    from ..storage.mappings.synthesis import SynthesisMapper

    provider = GraphOntologyContextProvider()
    mapper = SynthesisMapper(source_instance=source_instance)
    decided_at = decision.review.decided_at
    with kb._write_lock:
        with kb.read_view(
            valid_time=valid_time or decided_at,
            info_horizon=info_horizon or decided_at,
            ontology_release=ontology_release,
            limits=read_limits,
        ) as session:
            ont = provider.select_pinned(reader=session.reader)
            writer = kb._graph.writer(profile=mapper.profile, limits=limits)
            receipt = record_reviewed_synthesis(
                decision,
                reader=session.reader,
                ontology=ont,
                revisions=dict(revisions),
                mapper=mapper,
                writer=writer,
                run_id=kb._graph.run_id,
            )
        kb._graph.prepare_reads()
    return receipt


def retract_synthesis(
    kb: KnowledgeBase,
    retraction,
    *,
    ontology_release: str,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    source_instance: str = "synthesis:reviewed",
    limits: WriteLimits | None = None,
    read_limits: ReadLimits | None = None,
):
    """Retract a previously recorded cross-passage synthesis claim."""
    from ..runtime.synthesis import retract_reviewed_synthesis
    from ..storage.mappings.ontology import GraphOntologyContextProvider
    from ..storage.mappings.synthesis import SynthesisMapper

    provider = GraphOntologyContextProvider()
    mapper = SynthesisMapper(source_instance=source_instance)
    decided_at = retraction.review.decided_at
    with kb._write_lock:
        with kb.read_view(
            valid_time=valid_time or decided_at,
            info_horizon=info_horizon or decided_at,
            ontology_release=ontology_release,
            limits=read_limits,
        ) as session:
            ont = provider.select_pinned(reader=session.reader)
            writer = kb._graph.writer(profile=mapper.profile, limits=limits)
            receipt = retract_reviewed_synthesis(
                retraction,
                reader=session.reader,
                ontology=ont,
                mapper=mapper,
                writer=writer,
                run_id=kb._graph.run_id,
            )
        kb._graph.prepare_reads()
    return receipt


def revise_support(
    kb: KnowledgeBase,
    change,
    *,
    ontology_release: str,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    domain_predicates: tuple[str, ...] | None = None,
    source_instance: str = "resolution:canonical",
    frozen_reads: Mapping[str, bytes] | None = None,
    limits: WriteLimits | None = None,
    read_limits: ReadLimits | None = None,
):
    """Revise or retract one published support edge."""
    from ..runtime.supports import revise_published_support
    from ..storage.mappings.ontology import GraphOntologyContextProvider
    from ..storage.mappings.resolved import ResolvedMapper

    provider = GraphOntologyContextProvider()
    decided_at = change.review.decided_at
    with kb._write_lock:
        with kb.read_view(
            valid_time=valid_time or decided_at,
            info_horizon=info_horizon or decided_at,
            ontology_release=ontology_release,
            limits=read_limits,
        ) as session:
            ont = provider.select_pinned(reader=session.reader)
            predicates = (
                domain_predicates
                if domain_predicates is not None
                else tuple(sorted(p.property_id for p in ont.release.properties))
            )
            mapper = ResolvedMapper(source_instance=source_instance, domain_predicates=predicates)
            writer = kb._graph.writer(profile=mapper.profile, limits=limits)
            receipt = revise_published_support(
                change,
                reader=session.reader,
                ontology=ont,
                mapper=mapper,
                writer=writer,
                run_id=kb._graph.run_id,
                frozen_reads=frozen_reads,
            )
        kb._graph.prepare_reads()
    return receipt
