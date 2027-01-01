"""Finite event-time projection over one borrowed authenticated MVCC reader."""

from dataclasses import dataclass
from itertools import chain, pairwise

from ..core.context import ContextRequest, EvidenceRecord, _payload_bytes
from ..core.graph import EntityRecord, RelationshipRecord
from ..core.limits import ReadUsage
from ..core.models import CoverageGap
from ..core.paging import with_visible_evidence
from ..core.reasoning import ReasoningLimitExceeded
from ..core.temporal import ValidInterval
from .readers import GestaltScopedReader, _materialize, _winner_key

_NO_USAGE = ReadUsage()


@dataclass(frozen=True)
class RangeSegment:
    valid: ValidInterval
    entities: tuple[EntityRecord, ...]
    relationships: tuple[RelationshipRecord, ...]
    evidence: tuple[EvidenceRecord, ...]
    gaps: tuple[CoverageGap, ...]
    usage: ReadUsage


def _history(reader, window, max_versions, max_segments):
    start, end = window.start, window.end
    rows = []
    event_ids = set()
    for count, version in enumerate(
        chain(reader._view.iter_node_versions(), reader._view.iter_edge_versions()), 1
    ):
        if count > max_versions:
            raise ReasoningLimitExceeded("range admission exceeded max_versions")
        # An out-of-range version cannot change a winner anywhere in the request.
        # Other history is audited before looking at neutral eligibility.
        audit = reader._audit(version)
        visibility = audit.write.visibility
        if not reader.scope.admits_during(visibility, window):
            continue
        if "Evidence" not in getattr(audit.write, "labels", ()):
            event_ids.add((audit.kind, audit.logical_id))
        rows.append((audit, version.version_id, _winner_key(visibility.timing, version)))
    # Evidence-only IDs cannot change event winners. Keep mixed histories so a
    # newer label change cannot accidentally resurrect an older event record.
    rows = [row for row in rows if (row[0].kind, row[0].logical_id) in event_ids]
    cuts = {start, end}
    for audit, _, _ in rows:
        valid = audit.write.visibility.timing.valid
        cuts.add(max(start, valid.start))
        cuts.add(end if valid.end is None else min(end, valid.end))
        if len(cuts) - 1 > max_segments:
            raise ReasoningLimitExceeded("range admission exceeded max_segments")
    return rows, sorted(cuts)


def _records_at(rows, start):
    winners = {}
    for audit, version_id, rank in rows:
        if not audit.write.visibility.timing.valid.contains(start):
            continue
        key = (audit.kind, audit.logical_id)
        previous = winners.get(key)
        if previous is None or rank > previous[0]:
            winners[key] = (rank, audit, version_id)
    entities, edges = [], []
    for key in sorted(winners):
        _, audit, version_id = winners[key]
        record = _materialize(audit, version_id)
        if isinstance(record, EntityRecord) and "Evidence" not in record.labels:
            entities.append(record)
        elif isinstance(record, RelationshipRecord):
            edges.append(record)
    ids = {record.entity_id for record in entities}
    return entities, [e for e in edges if e.source_id in ids and e.target_id in ids]


def range_segments(
    reader: GestaltScopedReader,
    window: ValidInterval,
    *,
    max_versions: int,
    max_segments: int,
    max_membership_checks: int,
    initial_usage: ReadUsage = _NO_USAGE,
):
    """Yield exact scoped winner sets per half-open segment, never a broadened point reader."""
    scope = reader.scope
    request = ContextRequest(subject_id="reasoning:range", scope=scope)
    reader._ensure(request)
    scope.require_event_window(window)
    if scope.is_empty:
        return
    rows, cuts = _history(reader, window, max_versions, max_segments)
    if len(rows) * (len(cuts) - 1) > max_membership_checks:
        raise ReasoningLimitExceeded("range admission exceeded max_membership_checks")
    usage = initial_usage
    evidence_cache = {}
    for start, end in pairwise(cuts):
        reader._ensure(request)
        nodes, edges = _records_at(rows, start)
        needed = {item for record in chain(nodes, edges) for item in record.evidence_ids}
        missing_ev = sorted(needed - evidence_cache.keys())
        if missing_ev:
            evidence_cache.update(reader._evidence_batch_at_cutoff(missing_ev))
        nodes, edges, evidence, gaps = with_visible_evidence(
            nodes,
            edges,
            (evidence_cache[id_] for id_ in sorted(needed) if evidence_cache[id_] is not None),
            scope,
        )
        cost = ReadUsage(
            results=len(nodes) + len(edges) + len(evidence),
            output_bytes=_payload_bytes(nodes, edges, evidence),
        )
        usage = usage.add(cost)
        usage.check(scope.limits)
        yield RangeSegment(
            ValidInterval(start=start, end=end),
            tuple(nodes),
            tuple(edges),
            tuple(evidence),
            gaps,
            cost,
        )
