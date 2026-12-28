"""Plan one reviewed support revision using an approved, pinned knowledge reader."""

from collections.abc import Mapping

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.contracts import contract_id
from ..core.extraction import ClaimFrame, ClaimPolarity, EvidenceSpan
from ..core.graph import (
    ApprovalStatus,
    GraphScope,
    GraphWriteBatch,
    Properties,
    RelationshipWrite,
    VersionIntent,
)
from ..core.supports import ReviewedSupportChange
from ..processing.ontology.compiler import compile_schema
from .publication import PublicationError


def _support(reader, target):
    request = ContextRequest(
        subject_id="publication:reviewed-support",
        scope=reader.scope,
        query=KnowledgeQuery(
            entity_ids=(target.source_id, target.target_id),
            relationship_ids=(target.relationship_id,),
        ),
    )
    result = reader.read(request)
    if (
        result.request != request
        or result.status != ResultStatus.COMPLETE
        or result.gaps
        or len(result.relationships) != 1
    ):
        raise PublicationError(
            "exact published support and evidence are not visible at the review pin"
        )
    (edge,) = result.relationships
    if (edge.relationship_id, edge.source_id, edge.target_id, edge.version_id) != (
        target.relationship_id,
        target.source_id,
        target.target_id,
        target.version_id,
    ):
        raise PublicationError("review target differs from the published support at the pin")
    return edge, result


def _correct(change, edge, result, schema, frozen_reads):
    correction, fields = change.correction, edge.properties.to_dict()
    if correction is None:
        return edge.properties
    if not edge.evidence_ids:
        raise PublicationError("a correction requires original byte-verified evidence")
    by_id = {record.evidence_id: record for record in result.evidence}
    try:
        for key in edge.evidence_ids:
            evidence = by_id[key]
            quote = evidence.properties.to_dict()
            span = EvidenceSpan(
                span=evidence.span,
                quote=quote.get("quote"),
                encoding=quote.get("encoding", "utf-8"),
            )
            span.verify(frozen_reads[span.span.revision_id])
        classes = {
            node.entity_id: node.properties.to_dict().get("class_id") for node in result.entities
        }
        schema.check_predicate(edge.predicate_id, classes[edge.source_id], classes[edge.target_id])
        original_polarity = ClaimPolarity(fields["polarity"])
        polarity = correction.polarity or original_polarity
        original_attributes = Properties(fields.get("attributes", {}))
        attributes = original_attributes if correction.attributes is None else correction.attributes
        schema.check_attributes(attributes, owner=edge.predicate_id, relation=True)
        frame = ClaimFrame(
            epistemic_world=fields.get("epistemic_world", "world"),
            holder_agent_id=fields.get("holder_agent_id"),
        )
        if polarity == original_polarity and attributes == original_attributes:
            raise ValueError("correction does not change polarity or attributes")
        if attributes.to_dict():
            fields["attributes"] = attributes.to_dict()
        else:
            fields.pop("attributes", None)
        fields["polarity"] = polarity.value
        fields["statement_id"] = frame.statement_id(
            edge.source_id, edge.predicate_id, edge.target_id, polarity
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise PublicationError("reviewed correction failed evidence or schema admission") from exc
    return Properties(fields)


def revise_published_support(
    change: ReviewedSupportChange,
    *,
    reader,
    ontology,
    mapper,
    writer,
    run_id: str,
    frozen_reads: Mapping[str, bytes] | None = None,
):
    """Apply a host-approved review; the writer atomically rechecks the exact target."""
    change = ReviewedSupportChange.model_validate(change.model_dump(mode="json"))
    scope = reader.scope
    if (
        not isinstance(scope, GraphScope)
        or scope.approvals != (ApprovalStatus.APPROVED,)
        or ontology.activation_id != scope.snapshot.ontology_release
        or ontology.context.request.scope != scope
    ):
        raise PublicationError(
            "support revision requires same-pin approved ontology and read grant"
        )
    edge, result = _support(reader, change.target)
    ontology.context.usage.add(result.usage).check(scope.limits)
    fields = edge.properties.to_dict()
    support = fields.get("assertion_id")
    if (
        not isinstance(support, str)
        or edge.relationship_id != contract_id("edge", support)
        or "statement_id" not in fields
        or edge.predicate_id not in mapper.domain_predicates
        or edge.visibility.source_instance != mapper.source_instance
        or edge.visibility.collection_ids != (mapper.collection_id,)
    ):
        raise PublicationError("the destination is not a published domain support in this mapper")
    if not edge.visibility.timing.valid.covers(change.valid) or change.review.decided_at < max(
        edge.visibility.available_at, scope.snapshot.point.info_horizon
    ):
        raise PublicationError(
            "review cannot widen support validity or predate its availability or review pin"
        )
    schema = compile_schema(ontology.release)
    properties = _correct(change, edge, result, schema, frozen_reads or {})
    visibility = edge.visibility.model_copy(
        update={
            "reviewed_at": change.review.decided_at,
            "timing": edge.visibility.timing.model_copy(update={"valid": change.valid}),
        }
    )
    intent = VersionIntent(
        version_key=change.version_key,
        operation=change.operation,
        supersedes_version_id=edge.version_id,
        review=change.review,
    )
    write = RelationshipWrite.model_validate(
        edge.model_dump(exclude={"version_id"})
        | {
            "properties": properties,
            "visibility": visibility,
            "intent": intent,
        }
    )
    context = mapper.context(run_id=run_id, capture_id=change.version_key).model_copy(
        update={"ontology_release": ontology.activation_id}
    )
    return writer.write(GraphWriteBatch(context=context, relationships=(write,)))
