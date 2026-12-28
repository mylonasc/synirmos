"""Compose explicit induction review with the existing ontology bundle writer."""

from ...processing.ontology.document import OntologyDocument
from ...processing.ontology.induction_review import (
    InductionReview,
    StagedInduction,
    prepare_induced_release,
    write_induction_artifact,
)
from ...processing.ontology.registry import OntologyRegistry
from ..readers import GestaltReadSessionFactory
from .ontology import load_active_release
from .ontology_bundle import publish_bundle_release


def publish_induced_release(
    store,
    stage: StagedInduction,
    review: InductionReview,
    *,
    current_scope,
    mapper,
    version,
    at,
    audit_path,
    run_id,
    base_iri=None,
):
    """Publish under the serialized ontology writer and fresh head view.

    An exact historical ontology selection is not a current-head check. The caller
    must pin the current graph commit and hold its writer lock across this call.
    All pure validation (including ``base_iri``) runs first; the audit artifact
    is written only afterwards and records intent, not proof of activation
    (Refs #119).
    """
    if current_scope.snapshot.ontology_release is not None:
        raise ValueError("publication requires a fresh view without a release override")
    point = current_scope.snapshot.point
    if point.valid_time != at or point.info_horizon != at:
        raise ValueError("publication view must use the release time on both clocks")
    head = GestaltReadSessionFactory(store).pin(
        point=point, graph_profile_fingerprint=mapper.profile.fingerprint
    )
    if head != current_scope.snapshot:
        raise ValueError("publication requires the current graph pin")
    current = load_active_release(store, current_scope)
    reviewed = prepare_induced_release(
        stage,
        review,
        current=current,
        activation_id=mapper.release_id(current.version),
        version=version,
        at=at,
    )
    document = None
    if base_iri is not None:
        release = reviewed.release
        registry = OntologyRegistry(
            classes=release.classes, properties=release.properties, updated_at=at
        )
        document = OntologyDocument.from_registry(
            registry,
            version=version,
            supersedes=release.supersedes,
            base_iri=base_iri,
        )
    write_induction_artifact(reviewed, audit_path)
    publish_bundle_release(
        store,
        reviewed.release,
        mapper=mapper,
        run_id=run_id,
        document=document,
    )
    return reviewed
