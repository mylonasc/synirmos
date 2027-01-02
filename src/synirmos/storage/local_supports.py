"""Union repeated supports and withdraw one observation without disturbing others."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.contracts import ArtifactSpec, contract_id, json_fingerprint
from ..core.graph import (
    EntityWrite,
    GraphProfile,
    GraphWriteBatch,
    Properties,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
    WriteLimits,
    WriteOperation,
)
from ..core.limits import ReadLimits
from ..core.temporal import RevisionTiming
from .errors import ReadIntegrityError
from .mappings.enrichment import OBSERVATION_LABEL, domain_identity, observation_id

_MAPPING = ArtifactSpec(
    implementation="synirmos.storage.local_supports",
    implementation_version="1",
    config_fingerprint=json_fingerprint("local-support-lifecycle-v1"),
)
_PAGE = 64
SUPPORT_READ_LIMITS = ReadLimits(max_results=4096, max_output_bytes=8 * 1024 * 1024)
_NODE_IDS = "MATCH (n) WHERE ANY(x IN n.prov_evidence_ids WHERE x IN $ids) RETURN n.id AS id"
_EDGE_ROWS = (
    "MATCH (a)-[r]->(b) WHERE ANY(x IN r.prov_evidence_ids WHERE x IN $ids) "
    "RETURN r.id AS id, startNode(r).id AS source_id, endNode(r).id AS target_id"
)


@dataclass(frozen=True)
class SupportStats:
    """One count per destination, so a caller sees reuse instead of duplication."""

    new: int = 0
    supported: int = 0
    recorded: int = 0


@dataclass(frozen=True)
class WithdrawalStats:
    supports: int
    rows_retired: int
    rows_reinforced: int


@dataclass(frozen=True)
class Rows:
    """Authenticated current versions at one pin, keyed by logical identity."""

    entities: dict
    relationships: dict


def _chunks(values: Sequence[str]) -> list[Sequence[str]]:
    ordered = sorted(set(values))
    return [ordered[start : start + _PAGE] for start in range(0, len(ordered), _PAGE)]


def current_rows(reader, node_ids: Sequence[str], edges: dict[str, Sequence[str]]) -> Rows:
    """Authenticate the current version of each destination at the caller's pin.

    A relationship is only returned when the reader can also return its endpoints,
    so each page requests an edge together with the nodes it connects. Requests
    stay paged, so discovery work and output have a ceiling. A row the reader
    cannot return completely is a failure, never a partial repair.
    """

    entities: dict = {}
    relationships: dict = {}

    def read_page(nodes: Sequence[str], edge_ids: Sequence[str]) -> None:
        result = reader.read(
            ContextRequest(
                scope=reader.scope,
                subject_id="supports:maintenance",
                query=KnowledgeQuery(entity_ids=tuple(nodes), relationship_ids=tuple(edge_ids)),
            )
        )
        if result.status is not ResultStatus.COMPLETE or result.gaps or result.continuation:
            raise ReadIntegrityError("Could not read the current supports for this change")
        requested_nodes, requested_edges = set(nodes), set(edge_ids)
        if any(record.entity_id not in requested_nodes for record in result.entities) or any(
            record.relationship_id not in requested_edges for record in result.relationships
        ):
            raise ReadIntegrityError("Support read returned an unexpected record")
        entities.update({record.entity_id: record for record in result.entities})
        relationships.update({record.relationship_id: record for record in result.relationships})

    # A complete edge page already authenticates its endpoints and their evidence
    # at this pin. Still include both endpoints on every page that needs them.
    ordered = sorted(edges)
    for start in range(0, len(ordered), _PAGE):
        page = ordered[start : start + _PAGE]
        endpoints: set[str] = set()
        for edge_id in page:
            endpoints.update(edges[edge_id])
        read_page(tuple(sorted(endpoints)), page)
    for nodes in _chunks([nid for nid in node_ids if nid not in entities]):
        read_page(nodes, ())
    return Rows(entities, relationships)


def _supports(*groups: Sequence[str]) -> tuple[str, ...]:
    joined: set[str] = set()
    for group in groups:
        joined.update(group)
    return tuple(sorted(joined))


def _available(visibility: Visibility, at: datetime) -> Visibility:
    """Stamp one maintenance change at the moment the workspace learned it."""

    return Visibility(
        source_instance=visibility.source_instance,
        collection_ids=visibility.collection_ids,
        approval=visibility.approval,
        timing=RevisionTiming(valid=visibility.timing.valid, observed_at=at, info_horizon=at),
    )


def merge_supports(
    reader,
    batch: GraphWriteBatch,
    *,
    at: datetime,
    candidate_node_ids: Sequence[str] | None = None,
    candidate_edge_ids: Sequence[str] | None = None,
) -> tuple[GraphWriteBatch, SupportStats]:
    """Add supports to a fact the graph already holds, or record it once when new.

    Only rows carrying evidence take part, so a repeated payload keeps one current
    version whose supports accumulate and an identical replay writes nothing. A
    different payload at the same identity stays a competing version, and no older
    version is rewritten. Read and stamp at the writer's destination pin: an
    as-of view keeps the supports that were known then, and a backdated
    observation cannot leak its supports into an earlier read.
    """

    all_nodes = [row.entity_id for row in batch.entities if row.evidence_ids]
    all_edges = {
        row.relationship_id: (row.source_id, row.target_id)
        for row in batch.relationships
        if row.evidence_ids
    }
    if candidate_node_ids is not None:
        allowed_nodes = set(candidate_node_ids)
        query_nodes = [nid for nid in all_nodes if nid in allowed_nodes]
    else:
        query_nodes = all_nodes
    if candidate_edge_ids is not None:
        allowed_edges = set(candidate_edge_ids)
        query_edges = {rid: pair for rid, pair in all_edges.items() if rid in allowed_edges}
    else:
        query_edges = all_edges

    if not query_nodes and not query_edges:
        rows = Rows({}, {})
    else:
        rows = current_rows(reader, query_nodes, query_edges)
    counts = {"new": 0, "supported": 0, "recorded": 0}

    def adjust(row):
        if not row.evidence_ids:
            return row
        identifier = getattr(row, "entity_id", None) or row.relationship_id
        current = rows.entities.get(identifier) or rows.relationships.get(identifier)
        if current is None or domain_identity(current) != domain_identity(row):
            counts["new"] += 1
            return row
        supports = _supports(current.evidence_ids, row.evidence_ids)
        if supports == current.evidence_ids:
            counts["recorded"] += 1
            return None
        counts["supported"] += 1
        return row.model_copy(
            update={
                "evidence_ids": supports,
                "visibility": _available(row.visibility, at),
                "intent": VersionIntent(
                    version_key=contract_id(
                        "enrichment-support",
                        batch.context.operation_id,
                        current.version_id,
                        json_fingerprint(list(supports)),
                    ),
                    operation=WriteOperation.CORRECT,
                    supersedes_version_id=current.version_id,
                ),
            }
        )

    kept = [adjust(row) for row in (*batch.entities, *batch.relationships)]
    return (
        batch.model_copy(
            update={
                "entities": tuple(row for row in kept if isinstance(row, EntityWrite)),
                "relationships": tuple(row for row in kept if isinstance(row, RelationshipWrite)),
            }
        ),
        SupportStats(**counts),
    )


def _supported_ids(
    graph, supports: Sequence[str], *, limit: int
) -> tuple[list[str], dict[str, tuple[str, str]]]:
    """Find rows citing any of these supports; the scoped read below re-checks each."""

    nodes: list[str] = []
    edges: dict[str, tuple[str, str]] = {}
    for start in range(0, len(supports), _PAGE):
        records = graph.query_local(
            f"{_NODE_IDS} LIMIT $limit",
            {"ids": list(supports[start : start + _PAGE]), "limit": limit + 1},
        ).records
        if len(records) > limit:
            raise ValueError("One observation supports more rows than the local limit")
        nodes.extend(str(record["id"]) for record in records)
    for start in range(0, len(supports), _PAGE):
        records = graph.query_local(
            f"{_EDGE_ROWS} LIMIT $limit",
            {"ids": list(supports[start : start + _PAGE]), "limit": limit + 1},
        ).records
        if len(records) > limit:
            raise ValueError("One observation supports more rows than the local limit")
        edges.update(
            {
                str(record["id"]): (str(record["source_id"]), str(record["target_id"]))
                for record in records
            }
        )
    return sorted(set(nodes)), edges


def _rewrite(
    row, visibility: Visibility, intent: VersionIntent, *, evidence_ids: Sequence[str] = ()
):
    """Rebuild one authenticated payload as a new version of the same destination."""

    payload = row.model_dump(
        mode="json", exclude={"version_id", "visibility", "evidence_ids", "intent"}
    )
    model = EntityWrite if "entity_id" in payload else RelationshipWrite
    return model(
        **payload,
        visibility=visibility,
        evidence_ids=tuple(evidence_ids),
        intent=intent,
    )


def withdrawal(
    graph,
    reader,
    *,
    source_instance: str,
    revision_id: str,
    visibility: Visibility,
    run_id: str,
    limits: WriteLimits,
) -> tuple[GraphProfile, GraphWriteBatch, WithdrawalStats] | None:
    """Retire one observation's supports, and only the facts that lose their last one.

    Nothing is rewritten: an earlier read still shows what the observation said, and
    a fact another observation still supports stays current with the rest of its
    supports.
    """

    scope = observation_id(source_instance, revision_id)
    recorded = current_rows(reader, (scope,), ()).entities.get(scope)
    if recorded is None:
        return None
    properties = recorded.properties.to_dict()
    if recorded.labels != (OBSERVATION_LABEL,) or (
        properties.get("source_instance"),
        properties.get("revision_id"),
    ) != (source_instance, revision_id):
        raise ReadIntegrityError("Stored structural observation does not match its identity")
    budget = limits.max_records - 2
    supports = _observation_supports(graph, scope, limit=budget)
    node_ids, edge_rows = _supported_ids(graph, supports, limit=budget)
    if len(node_ids) + len(edge_rows) + len(supports) > budget:
        raise ValueError("One observation writes more rows than the local limit")
    rows = current_rows(reader, (scope, *node_ids), edge_rows)
    unreadable = [
        edge_id
        for edge_id, (source_id, target_id) in edge_rows.items()
        if source_id not in rows.entities or target_id not in rows.entities
    ]
    if unreadable:
        raise ReadIntegrityError("A supported relationship lost an endpoint outside this change")
    cutoff = visibility.timing.observed_at
    if recorded.visibility.timing.observed_at > cutoff or any(
        record.visibility.timing.observed_at > cutoff
        for record in (*rows.entities.values(), *rows.relationships.values())
    ):
        raise ValueError("Cannot backdate a withdrawal before a recorded support")
    discovered = _evidence_nodes(graph, supports)

    entities: list[EntityWrite] = []
    relationships: list[RelationshipWrite] = []
    retired = reinforced = 0
    blocked = set(supports)
    for records, store in ((rows.entities, entities), (rows.relationships, relationships)):
        for identifier, record in records.items():
            if identifier == scope:
                continue
            remaining = tuple(value for value in record.evidence_ids if value not in blocked)
            if len(remaining) == len(record.evidence_ids):
                continue
            if remaining:
                reinforced += 1
                store.append(
                    _rewrite(
                        record,
                        _available(record.visibility, visibility.timing.observed_at),
                        VersionIntent(
                            version_key=contract_id(
                                "enrichment-support-withdraw",
                                scope,
                                identifier,
                                json_fingerprint(list(remaining)),
                            ),
                            operation=WriteOperation.CORRECT,
                            supersedes_version_id=record.version_id,
                        ),
                        evidence_ids=remaining,
                    )
                )
            else:
                retired += 1
                store.append(
                    _rewrite(
                        record,
                        visibility,
                        VersionIntent(
                            version_key=contract_id(
                                "enrichment-support-retract", scope, identifier
                            ),
                            operation=WriteOperation.RETRACT,
                        ),
                    )
                )
    for identifier in supports:
        entities.append(
            _rewrite(
                _evidence_payload(identifier, discovered[identifier], visibility),
                visibility,
                VersionIntent(
                    version_key=contract_id("enrichment-support-retire", scope, identifier),
                    operation=WriteOperation.RETRACT,
                ),
            )
        )
    entities.append(
        _rewrite(
            recorded,
            visibility,
            VersionIntent(
                version_key=contract_id("enrichment-observation-retire", scope),
                operation=WriteOperation.RETRACT,
            ),
        )
    )

    profile = GraphProfile(
        profile_id="enrichment-supports",
        version="1",
        identity_version="enrichment-v2",
        mapping=_MAPPING,
        labels=tuple(sorted({label for row in entities for label in row.labels})),
        predicates=tuple(sorted({row.predicate_id for row in relationships})),
    )
    batch = GraphWriteBatch(
        context=WriteContext(
            operation_id=contract_id("enrichment-support-withdraw", scope),
            run_id=run_id,
            mapping=_MAPPING,
            profile_fingerprint=profile.fingerprint,
        ),
        entities=tuple(entities),
        relationships=tuple(relationships),
        limits=limits,
    )
    return profile, batch, WithdrawalStats(len(supports), retired, reinforced)


def _observation_supports(graph, scope: str, *, limit: int) -> list[str]:
    """List the support nodes one observation published.

    The writer stamps every evidence node with the operation that published it,
    and the enrichment mapper names that operation after the observation scope,
    so supports are located without storing a mutable list in the observation.
    """

    records = graph.query_local(
        "MATCH (e:Evidence) WHERE e.prov_operation_id = $scope RETURN e.id AS id LIMIT $limit",
        {"scope": scope, "limit": limit + 1},
    ).records
    if len(records) > limit:
        raise ValueError("One observation published more supports than the local limit")
    return sorted(str(record["id"]) for record in records)


def _evidence_nodes(graph, identifiers: Sequence[str]) -> dict[str, dict]:
    """Read the stored payload of the observation's supports.

    The neutral reader loads evidence only through a citing record, so supports
    are located by ID; the writer still compares this payload with the
    authenticated destination history before closing each one.
    """

    found: dict[str, dict] = {}
    for start in range(0, len(identifiers), _PAGE):
        records = graph.query_local(
            "MATCH (e:Evidence) WHERE e.id IN $ids RETURN e.id AS id, labels(e) AS labels, "
            "e.evidence_properties AS properties, e.source_span AS span",
            {"ids": list(identifiers[start : start + _PAGE])},
        ).records
        found.update({str(record["id"]): record for record in records})
    if any(identifier not in found for identifier in identifiers):
        raise ReadIntegrityError("Observation support is not readable at this pin")
    return found


def _evidence_payload(identifier: str, row: dict, visibility: Visibility) -> EntityWrite:
    """Rebuild one evidence node shape; the retirement intent replaces the placeholder."""

    if tuple(row["labels"]) != ("Evidence",) or not isinstance(row["properties"], dict):
        raise ReadIntegrityError("Observation support does not use the local evidence shape")
    return EntityWrite(
        entity_id=identifier,
        labels=("Evidence",),
        visibility=visibility,
        properties=Properties(
            {"evidence_properties": row["properties"], "source_span": row["span"]}
        ),
        intent=VersionIntent(version_key=contract_id("evidence-placeholder", identifier)),
    )
