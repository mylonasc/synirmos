"""Map a bounded parser result to evidence, nodes and edges in one native batch."""

from collections.abc import Sequence

from ...core.context import EvidenceRecord
from ...core.contracts import ArtifactSpec, canonical_json, contract_id, json_fingerprint
from ...core.documents import SourceSpan
from ...core.graph import (
    EntityWrite,
    GraphProfile,
    GraphWriteBatch,
    Properties,
    RelationshipWrite,
    VersionIntent,
    WriteContext,
)
from ...parsing.enrichment import NativePassage
from .evidence import EvidenceMapper
from .local_ontology import CHUNK_LABEL as DEFINITION_CHUNK_LABEL
from .local_ontology import LABEL as DEFINITION_LABEL

_MAPPING = ArtifactSpec(
    implementation="synirmos.storage.mappings.enrichment",
    implementation_version="2",
    config_fingerprint=json_fingerprint("structural-enrichment-v2"),
)
OBSERVATION_LABEL = "EnrichmentObservation"
_LABELS = {"Evidence", "Chunk", OBSERVATION_LABEL, DEFINITION_LABEL, DEFINITION_CHUNK_LABEL}


def observation_id(source_instance: str, revision_id: str) -> str:
    return contract_id("enrichment-observation", source_instance, revision_id)


def relation_id(
    source_instance: str,
    source_id: str,
    predicate: str,
    target_id: str,
    qualifier: str | None = None,
) -> str:
    """Name a relationship by its fact (plus optional qualifier) so supports accumulate."""
    if qualifier is None:
        return contract_id("relation", source_instance, source_id, predicate, target_id)
    return contract_id("relation", source_instance, source_id, predicate, target_id, qualifier)


def domain_identity(row) -> str:
    """Compare one payload version's meaning, ignoring its supports, timing and retry key."""
    if getattr(row, "entity_id", None) is not None:
        return canonical_json(["node", row.entity_id, sorted(row.labels), row.properties.to_dict()])
    return canonical_json(
        [
            "edge",
            row.relationship_id,
            row.predicate_id,
            row.source_id,
            row.target_id,
            row.properties.to_dict(),
        ]
    )


def _properties(metadata, **reserved):
    data = metadata.to_dict()
    if reserved.keys() & data.keys() or "type" in data:
        raise ValueError("Enrichment metadata overrides a reserved field")
    return Properties({**data, **reserved})


_EVIDENCE_RESERVED: frozenset[str] = frozenset(
    {"source_instance", "revision_id", "quote", "locator", "text_origin", "encoding"}
)
_EVIDENCE_ITEM_KEYS: tuple[str, ...] = (
    "project",
    "repository",
    "path",
    "language",
    "author",
    "source_kind",
    "kind",
    "date",
)


def map_enrichment(
    batch,
    *,
    capture,
    visibility,
    run_id,
    limits,
    ontology_fingerprint: str | None = None,
    definition: EntityWrite | Sequence[EntityWrite] | None = None,
    observation_metadata: dict | None = None,
):
    """Validate and pack one observation. Refuse oversized input before any commit."""
    n_items = len(batch.entities) + len(batch.relations) + 2 * len(batch.passages) + 1
    if n_items > limits.max_records:
        raise ValueError(
            "Enrichment exceeds the native write record limit; use a smaller observation"
        )
    ids = {e.id for e in batch.entities}
    if len(ids) != len(batch.entities) or _LABELS.intersection(e.label for e in batch.entities):
        raise ValueError("Enrichment contains duplicate entities or reserved labels")
    if any(e.source not in ids or e.target not in ids for e in batch.relations):
        raise ValueError("Enrichment relationship endpoint is missing")
    if any(p.owner not in ids for p in batch.passages):
        raise ValueError("Enrichment passage owner is missing")

    scope = observation_id(batch.source_instance, batch.revision_id)
    evidence = {}

    obs_meta: dict[str, object] = {}
    if observation_metadata:
        for k, v in observation_metadata.items():
            if not isinstance(k, str) or k in _EVIDENCE_RESERVED:
                raise ValueError(f"Invalid or reserved observation metadata key: {k!r}")
            obs_meta[k] = v

    def intent(identifier):
        return VersionIntent(version_key=contract_id("enrichment-write", scope, identifier))

    def support(location, *, rendered=None, item_meta: dict | None = None):
        span = location if isinstance(location, SourceSpan) else None
        encoded = span.model_dump(mode="json") if span is not None else location
        support_id = contract_id(
            "enrichment-evidence", scope, json_fingerprint([encoded, rendered])
        )
        if support_id in evidence:
            return support_id
        props: dict[str, object] = {
            **obs_meta,
            "source_instance": batch.source_instance,
            "revision_id": batch.revision_id,
        }
        if item_meta:
            for key in _EVIDENCE_ITEM_KEYS:
                if key not in props and key in item_meta and item_meta[key] is not None:
                    props[key] = item_meta[key]
        if span is not None:
            if capture is None or span.revision_id != capture.revision.revision_id:
                raise ValueError("Byte evidence requires the original capture for this observation")
            if span.content != capture.revision.content or not 0 <= span.start < span.end <= len(
                capture.data
            ):
                raise ValueError("Byte evidence does not bind the captured bytes")
            props["quote"] = capture.data[span.start : span.end].decode(capture.revision.encoding)
        else:
            props["locator"] = location
            if rendered is not None:
                props["quote"] = rendered
                props["text_origin"] = "parser-rendered"
        evidence[support_id] = EvidenceMapper().project(
            EvidenceRecord(
                evidence_id=support_id,
                version_id=scope,
                visibility=visibility,
                properties=Properties(props),
                span=span,
            )
        )
        return support_id

    nodes = [
        EntityWrite(
            entity_id=e.id,
            labels=(e.label,),
            visibility=visibility,
            properties=_properties(e.metadata, source_key=e.key),
            evidence_ids=(support(e.evidence, item_meta=e.metadata.to_dict()),),
            intent=intent(e.id),
        )
        for e in batch.entities
    ]
    edges: dict[str, RelationshipWrite] = {}

    def add_edge(write: RelationshipWrite) -> None:
        previous = edges.get(write.relationship_id)
        if previous is None:
            edges[write.relationship_id] = write
            return
        if domain_identity(previous) != domain_identity(write):
            raise ValueError("One observation gives one relationship two payloads")
        edges[write.relationship_id] = previous.model_copy(
            update={
                "evidence_ids": tuple(sorted(set(previous.evidence_ids) | set(write.evidence_ids)))
            }
        )

    for r in batch.relations:
        identifier = relation_id(batch.source_instance, r.source, r.predicate, r.target, r.key)
        add_edge(
            RelationshipWrite(
                relationship_id=identifier,
                source_id=r.source,
                target_id=r.target,
                predicate_id=r.predicate,
                visibility=visibility,
                properties=_properties(r.metadata),
                evidence_ids=(support(r.evidence, item_meta=r.metadata.to_dict()),),
                intent=intent(identifier),
            )
        )
    for passage in batch.passages:
        native = isinstance(passage, NativePassage)
        location = passage.locator if native else passage.span
        eid = support(
            location,
            rendered=passage.text if native else None,
            item_meta=passage.metadata.to_dict(),
        )
        ev = evidence[eid].properties.to_dict()["evidence_properties"]
        nodes.append(
            EntityWrite(
                entity_id=passage.id,
                labels=("Chunk",),
                visibility=visibility,
                properties=_properties(passage.metadata, text=ev["quote"], owner=passage.owner),
                evidence_ids=(eid,),
                intent=intent(passage.id),
            )
        )
        rid = contract_id("enriched-passage-owner", passage.id, passage.owner)
        add_edge(
            RelationshipWrite(
                relationship_id=rid,
                source_id=passage.id,
                target_id=passage.owner,
                predicate_id="PART_OF",
                visibility=visibility,
                evidence_ids=(eid,),
                intent=intent(rid),
            )
        )
    fingerprint = json_fingerprint(
        [
            sorted(
                n.intent.version_key + json_fingerprint(n.model_dump(mode="json"))
                for n in (*nodes, *edges.values())
            ),
            list(batch.diagnostics),
        ]
    )
    nodes.append(
        EntityWrite(
            entity_id=scope,
            labels=(OBSERVATION_LABEL,),
            visibility=visibility,
            intent=intent(scope),
            properties=Properties(
                {
                    "source_instance": batch.source_instance,
                    "revision_id": batch.revision_id,
                    "fingerprint": fingerprint,
                    "diagnostics": list(batch.diagnostics),
                    **(
                        {"parser_artifact": batch.parser_artifact.model_dump(mode="json")}
                        if batch.parser_artifact is not None
                        else {}
                    ),
                    **(
                        {"ontology_fingerprint": ontology_fingerprint}
                        if ontology_fingerprint is not None
                        else {}
                    ),
                }
            ),
        )
    )
    if definition is None:
        def_writes: tuple[EntityWrite, ...] = ()
    elif isinstance(definition, EntityWrite):
        def_writes = (definition,)
    else:
        def_writes = tuple(definition)
    total_writes = len(evidence) + len(nodes) + len(edges) + len(def_writes)
    if total_writes > limits.max_records:
        raise ValueError(
            "Enrichment exceeds the native write record limit; use a smaller observation"
        )
    has_def_chunks = any(DEFINITION_CHUNK_LABEL in item.labels for item in def_writes)
    profile = GraphProfile(
        profile_id="enrichment",
        version="1",
        identity_version="enrichment-v2",
        mapping=_MAPPING,
        labels=(
            "Evidence",
            *(n.labels[0] for n in nodes),
            *((DEFINITION_LABEL,) if ontology_fingerprint is not None else ()),
            *((DEFINITION_CHUNK_LABEL,) if has_def_chunks else ()),
        ),
        predicates=tuple(e.predicate_id for e in edges.values()),
    )
    context = WriteContext(
        operation_id=scope, run_id=run_id, mapping=_MAPPING, profile_fingerprint=profile.fingerprint
    )
    return profile, GraphWriteBatch(
        context=context,
        entities=(*evidence.values(), *nodes, *def_writes),
        relationships=tuple(edges.values()),
        limits=limits,
    )
