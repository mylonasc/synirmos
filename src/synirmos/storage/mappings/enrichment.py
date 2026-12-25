"""Map a bounded parser result to evidence, nodes and edges in one native batch."""

from ...core.context import EvidenceRecord
from ...core.contracts import ArtifactSpec, contract_id, json_fingerprint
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
from .local_ontology import LABEL as DEFINITION_LABEL

_MAPPING = ArtifactSpec(
    implementation="synirmos.storage.mappings.enrichment",
    implementation_version="1",
    config_fingerprint=json_fingerprint("structural-enrichment-v1"),
)
OBSERVATION_LABEL = "EnrichmentObservation"
_LABELS = {"Evidence", "Chunk", OBSERVATION_LABEL, DEFINITION_LABEL}


def observation_id(source_instance: str, revision_id: str) -> str:
    return contract_id("enrichment-observation", source_instance, revision_id)


def _properties(metadata, **reserved):
    data = metadata.to_dict()
    if reserved.keys() & data.keys() or "type" in data:
        raise ValueError("Enrichment metadata overrides a reserved field")
    return Properties({**data, **reserved})


def map_enrichment(
    batch,
    *,
    capture,
    visibility,
    run_id,
    limits,
    ontology_fingerprint: str | None = None,
    definition: EntityWrite | None = None,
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

    def intent(identifier):
        return VersionIntent(version_key=contract_id("enrichment-write", scope, identifier))

    def support(location, *, rendered=None):
        span = location if isinstance(location, SourceSpan) else None
        encoded = span.model_dump(mode="json") if span is not None else location
        support_id = contract_id(
            "enrichment-evidence", scope, json_fingerprint([encoded, rendered])
        )
        if support_id in evidence:
            return support_id
        props = {"source_instance": batch.source_instance, "revision_id": batch.revision_id}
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
            evidence_ids=(support(e.evidence),),
            intent=intent(e.id),
        )
        for e in batch.entities
    ]
    edges = [
        RelationshipWrite(
            relationship_id=r.id,
            source_id=r.source,
            target_id=r.target,
            predicate_id=r.predicate,
            visibility=visibility,
            properties=_properties(r.metadata),
            evidence_ids=(support(r.evidence),),
            intent=intent(r.id),
        )
        for r in batch.relations
    ]
    for passage in batch.passages:
        native = isinstance(passage, NativePassage)
        location = passage.locator if native else passage.span
        eid = support(location, rendered=passage.text if native else None)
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
        edges.append(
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
                for n in (*nodes, *edges)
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
    profile = GraphProfile(
        profile_id="enrichment",
        version="1",
        identity_version="enrichment-v1",
        mapping=_MAPPING,
        labels=(
            "Evidence",
            *(n.labels[0] for n in nodes),
            *((DEFINITION_LABEL,) if ontology_fingerprint is not None else ()),
        ),
        predicates=tuple(e.predicate_id for e in edges),
    )
    context = WriteContext(
        operation_id=scope, run_id=run_id, mapping=_MAPPING, profile_fingerprint=profile.fingerprint
    )
    return profile, GraphWriteBatch(
        context=context,
        entities=(*evidence.values(), *nodes, *((definition,) if definition is not None else ())),
        relationships=tuple(edges),
        limits=limits,
    )
