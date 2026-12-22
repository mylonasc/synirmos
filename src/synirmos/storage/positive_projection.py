"""Observed positive world inputs shared by point inference and identity review."""

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.model import Fact
from gestaltdb.reasoning.protocols import Evidence

from ..core.context import ContextResult
from ..core.contracts import contract_id
from ..core.extraction import ClaimPolarity
from ..processing.ontology.models import OntologyRelease, OntologyStatus


def project_positive(context: ContextResult, release: OntologyRelease):
    classes = {c.class_id for c in release.classes if c.status == OntologyStatus.ACTIVE}
    predicates = {
        p.property_id
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE and p.datatype is None
    }
    leaves, missing_time = {}, False
    entity_ids = set()
    for record in context.entities:
        fields = record.properties.to_dict()
        class_id = fields.get("class_id")
        if (
            "Entity" not in record.labels
            or not isinstance(class_id, str)
            or class_id not in classes
        ):
            continue
        if "review_decision_id" in fields and record.visibility.reviewed_at is None:
            missing_time = True
            continue
        entity_ids.add(record.entity_id)
        evidence = Evidence(
            Fact(record.entity_id, TYPE_PREDICATE, class_id),
            contract_id("proof-leaf", "node", record.entity_id, record.version_id),
        )
        leaves[evidence.reference_id] = (evidence, record, record.entity_id)
    for edge in context.relationships:
        if edge.predicate_id not in predicates:
            continue
        fields = edge.properties.to_dict()
        if (
            fields.get("polarity", ClaimPolarity.POSITIVE) != ClaimPolarity.POSITIVE
            or fields.get("epistemic_world", "world") != "world"
            or fields.get("holder_agent_id") is not None
        ):
            continue
        if "review_decision_id" in fields and edge.visibility.reviewed_at is None:
            missing_time = True
            continue
        if edge.source_id not in entity_ids or edge.target_id not in entity_ids:
            continue
        evidence = Evidence(
            Fact(edge.source_id, edge.predicate_id, edge.target_id),
            contract_id("proof-leaf", "edge", edge.relationship_id, edge.version_id),
        )
        leaves[evidence.reference_id] = (evidence, edge, edge.relationship_id)
    return leaves, missing_time
