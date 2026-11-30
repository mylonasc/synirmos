"""Portable approved knowledge snapshots: N-Quads dataset plus JSON manifest.

Stage 5 part (a): export a complete approved selection (entities,
relationships, evidence) as deterministic N-Quads plus a manifest that
carries exact Synirmos semantics — visibility, timing, version identity,
spans, scope and ontology binding. Import re-verifies the dataset against
the manifest and rebuilds the exact records, rewritten to PROPOSED: import
never approves. Canonical export is N-Quads with sorted lines; TriG stays
accepted on import.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

from ..core.context import ContextResult, ResultStatus
from ..core.contracts import json_fingerprint
from ..core.graph import ApprovalStatus, EntityRecord, RelationshipRecord
from ..processing.ontology.context import ApprovedOntologyContext

__all__ = [
    "SNAPSHOT_FORMAT",
    "SnapshotExport",
    "SnapshotImport",
    "SnapshotLimits",
    "SnapshotReport",
    "export_snapshot",
    "import_snapshot",
    "snapshot_manifest_fingerprint",
]

SNAPSHOT_FORMAT = "synirmos-knowledge-snapshot/1"

KNOWLEDGE_BASE = "urn:synirmos:knowledge:"
RECORD_BASE = KNOWLEDGE_BASE + "record:"
STATEMENT_BASE = KNOWLEDGE_BASE + "statement:"
EVIDENCE_BASE = KNOWLEDGE_BASE + "evidence:"
PROPERTY_BASE = KNOWLEDGE_BASE + "property:"
PREDICATE_BASE = KNOWLEDGE_BASE + "predicate:"
ONTOLOGY_BASE = "urn:synirmos:ontology:"
DATA_GRAPH = KNOWLEDGE_BASE + "snapshot#data"
EVIDENCE_GRAPH = KNOWLEDGE_BASE + "snapshot#evidence"
LINKS_GRAPH = KNOWLEDGE_BASE + "snapshot#links"

LABEL_PREDICATE = KNOWLEDGE_BASE + "record#label"
LINK_EVIDENCE_PREDICATE = KNOWLEDGE_BASE + "link#evidence"
EVIDENCE_SOURCE_PREDICATE = KNOWLEDGE_BASE + "evidence#source"
EVIDENCE_REVISION_PREDICATE = KNOWLEDGE_BASE + "evidence#revision"
EVIDENCE_START_PREDICATE = KNOWLEDGE_BASE + "evidence#start"
EVIDENCE_END_PREDICATE = KNOWLEDGE_BASE + "evidence#end"
EVIDENCE_LENGTH_PREDICATE = KNOWLEDGE_BASE + "evidence#length"
VERSION_PREDICATE = KNOWLEDGE_BASE + "record#version"
VALID_START_PREDICATE = KNOWLEDGE_BASE + "timing#valid-start"
VALID_END_PREDICATE = KNOWLEDGE_BASE + "timing#valid-end"
OBSERVED_PREDICATE = KNOWLEDGE_BASE + "timing#observed-at"
HORIZON_PREDICATE = KNOWLEDGE_BASE + "timing#info-horizon"

_RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
_XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
_XSD_DOUBLE = "http://www.w3.org/2001/XMLSchema#double"
_XSD_BOOLEAN = "http://www.w3.org/2001/XMLSchema#boolean"
_XSD_DATETIME = "http://www.w3.org/2001/XMLSchema#dateTime"


@dataclass(frozen=True)
class SnapshotLimits:
    """Bounded offline interchange; snapshots are selections, not dumps."""

    max_bytes: int = 4 * 1024 * 1024
    max_quads: int = 100_000


@dataclass(frozen=True)
class SnapshotExport:
    document: bytes
    manifest: dict


@dataclass(frozen=True)
class SnapshotReport:
    original_approvals: tuple[str, ...] = ()
    skipped_rdf_keys: tuple[tuple[str, str], ...] = ()
    graphs: tuple[str, ...] = ()


@dataclass(frozen=True)
class SnapshotImport:
    entities: tuple[EntityRecord, ...]
    relationships: tuple[RelationshipRecord, ...]
    evidence: tuple = ()
    manifest: dict = field(default_factory=dict)
    report: SnapshotReport = field(default_factory=SnapshotReport)


def _iri(base: str, local: str) -> str:
    return base + quote(local, safe="")


def _predicate_iri(predicate_id: str) -> str:
    if predicate_id.startswith("onto:"):
        return ONTOLOGY_BASE + predicate_id[len("onto:") :]
    return _iri(PREDICATE_BASE, predicate_id)


def _literal(value):
    import rdflib

    if isinstance(value, bool):
        return rdflib.Literal("true" if value else "false", datatype=_XSD_BOOLEAN)
    if isinstance(value, int):
        return rdflib.Literal(str(value), datatype=_XSD_INTEGER)
    if isinstance(value, float):
        return rdflib.Literal(repr(value), datatype=_XSD_DOUBLE)
    if isinstance(value, datetime):
        return rdflib.Literal(value.isoformat(), datatype=_XSD_DATETIME)
    return rdflib.Literal(str(value))


def _quads_for(entities, relationships, evidence) -> list:
    """Deterministic quad list; the single builder behind export and verify."""

    import rdflib

    quads = []
    for entity in sorted(entities, key=lambda e: e.entity_id):
        subject = rdflib.URIRef(_iri(RECORD_BASE, entity.entity_id))
        for label in entity.labels:
            quads.append(
                (
                    rdflib.URIRef(DATA_GRAPH),
                    subject,
                    rdflib.URIRef(LABEL_PREDICATE),
                    rdflib.Literal(label),
                )
            )
        quads.append(
            (
                rdflib.URIRef(DATA_GRAPH),
                subject,
                rdflib.URIRef(VERSION_PREDICATE),
                rdflib.Literal(entity.version_id),
            )
        )
        quads.extend(_timing_quads(DATA_GRAPH, subject, entity.visibility.timing))
        for key in sorted(entity.properties.to_dict()):
            value = entity.properties.to_dict()[key]
            if isinstance(value, (bool, int, float, str)):
                quads.append(
                    (
                        rdflib.URIRef(DATA_GRAPH),
                        subject,
                        rdflib.URIRef(_iri(PROPERTY_BASE, key)),
                        _literal(value),
                    )
                )
        for evidence_id in entity.evidence_ids:
            quads.append(
                (
                    rdflib.URIRef(LINKS_GRAPH),
                    subject,
                    rdflib.URIRef(LINK_EVIDENCE_PREDICATE),
                    rdflib.URIRef(_iri(EVIDENCE_BASE, evidence_id)),
                )
            )
    for relationship in sorted(relationships, key=lambda r: r.relationship_id):
        statement = rdflib.URIRef(_iri(STATEMENT_BASE, relationship.relationship_id))
        quads.append(
            (
                rdflib.URIRef(DATA_GRAPH),
                rdflib.URIRef(_iri(RECORD_BASE, relationship.source_id)),
                rdflib.URIRef(_predicate_iri(relationship.predicate_id)),
                rdflib.URIRef(_iri(RECORD_BASE, relationship.target_id)),
            )
        )
        quads.append(
            (
                rdflib.URIRef(DATA_GRAPH),
                statement,
                rdflib.URIRef(VERSION_PREDICATE),
                rdflib.Literal(relationship.version_id),
            )
        )
        quads.extend(_timing_quads(DATA_GRAPH, statement, relationship.visibility.timing))
        for key in sorted(relationship.properties.to_dict()):
            value = relationship.properties.to_dict()[key]
            if isinstance(value, (bool, int, float, str)):
                quads.append(
                    (
                        rdflib.URIRef(DATA_GRAPH),
                        statement,
                        rdflib.URIRef(_iri(PROPERTY_BASE, key)),
                        _literal(value),
                    )
                )
        for evidence_id in relationship.evidence_ids:
            quads.append(
                (
                    rdflib.URIRef(LINKS_GRAPH),
                    statement,
                    rdflib.URIRef(LINK_EVIDENCE_PREDICATE),
                    rdflib.URIRef(_iri(EVIDENCE_BASE, evidence_id)),
                )
            )
    for record in sorted(evidence, key=lambda e: e.evidence_id):
        subject = rdflib.URIRef(_iri(EVIDENCE_BASE, record.evidence_id))
        quads.append(
            (
                rdflib.URIRef(EVIDENCE_GRAPH),
                subject,
                rdflib.URIRef(VERSION_PREDICATE),
                rdflib.Literal(record.version_id),
            )
        )
        quads.extend(_timing_quads(EVIDENCE_GRAPH, subject, record.visibility.timing))
        if record.span is not None:
            quads.append(
                (
                    rdflib.URIRef(EVIDENCE_GRAPH),
                    subject,
                    rdflib.URIRef(EVIDENCE_SOURCE_PREDICATE),
                    rdflib.Literal(record.span.content.digest),
                )
            )
            quads.append(
                (
                    rdflib.URIRef(EVIDENCE_GRAPH),
                    subject,
                    rdflib.URIRef(EVIDENCE_REVISION_PREDICATE),
                    rdflib.Literal(record.span.revision_id),
                )
            )
            for predicate, value in (
                (EVIDENCE_START_PREDICATE, record.span.start),
                (EVIDENCE_END_PREDICATE, record.span.end),
                (EVIDENCE_LENGTH_PREDICATE, record.span.content.byte_length),
            ):
                quads.append(
                    (
                        rdflib.URIRef(EVIDENCE_GRAPH),
                        subject,
                        rdflib.URIRef(predicate),
                        _literal(value),
                    )
                )
    return quads


def _timing_quads(graph: str, subject, timing) -> list:
    import rdflib

    graph_ref, subject_ref = rdflib.URIRef(graph), subject
    quads = [
        (
            graph_ref,
            subject_ref,
            rdflib.URIRef(VALID_START_PREDICATE),
            _literal(timing.valid.start),
        ),
        (graph_ref, subject_ref, rdflib.URIRef(OBSERVED_PREDICATE), _literal(timing.observed_at)),
        (graph_ref, subject_ref, rdflib.URIRef(HORIZON_PREDICATE), _literal(timing.info_horizon)),
    ]
    if timing.valid.end is not None:
        quads.append(
            (graph_ref, subject_ref, rdflib.URIRef(VALID_END_PREDICATE), _literal(timing.valid.end))
        )
    return quads


def _canonical_nquads(quads) -> bytes:
    import rdflib

    dataset = rdflib.Dataset()
    for graph_name, subject, predicate, obj in quads:
        dataset.get_context(rdflib.URIRef(graph_name)).add((subject, predicate, obj))
    return "\n".join(sorted(dataset.serialize(format="nquads").splitlines())).encode("utf-8")


def _skipped_keys(entities, relationships) -> tuple:
    skipped = []
    for record in (*entities, *relationships):
        for key in sorted(record.properties.to_dict()):
            if not isinstance(record.properties.to_dict()[key], (bool, int, float, str)):
                skipped.append(
                    (
                        record.entity_id
                        if hasattr(record, "entity_id")
                        else record.relationship_id,
                        key,
                    )
                )
    return tuple(skipped)


def export_snapshot(
    result: ContextResult, *, scope, policy: ApprovedOntologyContext
) -> SnapshotExport:
    """Export a complete approved selection as canonical N-Quads plus manifest.

    Refuses incomplete results, gapped selections and non-approved scopes.
    The manifest binds the info horizon and the exact ontology activation.
    """

    if result.status is not ResultStatus.COMPLETE:
        raise ValueError("snapshot export requires a complete selection")
    if result.gaps:
        raise ValueError("snapshot export refuses gapped selections")
    if tuple(scope.approvals) != (ApprovalStatus.APPROVED,):
        raise ValueError("snapshot export requires an approved-only scope")
    if result.request.scope != scope:
        raise ValueError("snapshot result was read under a different scope")
    if policy.context.request.scope != scope:
        raise ValueError("ontology policy was selected under a different scope")

    quads = _quads_for(result.entities, result.relationships, result.evidence)
    document = _canonical_nquads(quads)
    snapshot_id = "urn:synirmos:snapshot:" + hashlib.sha256(document).hexdigest()
    point = scope.snapshot.point
    manifest = {
        "format": SNAPSHOT_FORMAT,
        "snapshot_id": snapshot_id,
        "dataset_sha256": hashlib.sha256(document).hexdigest(),
        "created_at": point.valid_time.isoformat(),
        "scope": {
            "source_instances": list(scope.source_instances),
            "collection_ids": list(scope.collection_ids),
            "approvals": [approval.value for approval in scope.approvals],
            "valid_time": point.valid_time.isoformat(),
            "info_horizon": point.info_horizon.isoformat(),
        },
        "ontology": {
            "activation_id": policy.activation_id,
            "release_fingerprint": policy.release.fingerprint,
        },
        "records": {
            record.entity_id if isinstance(record, EntityRecord) else record.relationship_id: {
                "kind": "entity" if isinstance(record, EntityRecord) else "relationship",
                "record": record.model_dump(mode="json"),
            }
            for record in (*result.entities, *result.relationships)
        },
        "evidence": {
            record.evidence_id: record.model_dump(mode="json") for record in result.evidence
        },
        "skipped_rdf_keys": [
            {"record_id": record_id, "key": key}
            for record_id, key in _skipped_keys(result.entities, result.relationships)
        ],
    }
    manifest["snapshot_fingerprint"] = snapshot_manifest_fingerprint(manifest)
    return SnapshotExport(document=document, manifest=manifest)


def snapshot_manifest_fingerprint(manifest: dict) -> str:
    """Recompute the fingerprint a snapshot manifest claims."""

    return json_fingerprint(
        {key: value for key, value in manifest.items() if key != "snapshot_fingerprint"}
    )


def _parse_dataset(data: bytes, *, document_format: str, limits: SnapshotLimits):
    import rdflib

    if document_format not in ("nquads", "trig"):
        raise ValueError(f"unsupported snapshot format: {document_format!r}")
    if len(data) > limits.max_bytes:
        raise ValueError(f"snapshot document exceeds max_bytes={limits.max_bytes}")
    dataset = rdflib.Dataset()
    try:
        dataset.parse(data=data, format=document_format)
    except Exception as exc:
        raise ValueError(f"invalid snapshot document: {exc}") from exc
    if len(list(dataset.quads())) > limits.max_quads:
        raise ValueError(f"snapshot document exceeds max_quads={limits.max_quads}")
    return dataset


def import_snapshot(
    data: bytes,
    *,
    manifest: dict,
    document_format: str = "nquads",
    limits: SnapshotLimits | None = None,
) -> SnapshotImport:
    """Rebuild the exact records from a verified pair, rewritten to PROPOSED.

    Verifies the dataset hash, the manifest fingerprint, and dataset/manifest
    agreement by recomputing the canonical quads from the rebuilt records.
    Anything missing, mutated, unbound or contradictory raises. Import never
    approves: the report keeps the original approvals for audit.
    """

    from ..core.context import EvidenceRecord

    bounds = limits or SnapshotLimits()
    dataset = _parse_dataset(data, document_format=document_format, limits=bounds)
    canonical = "\n".join(sorted(dataset.serialize(format="nquads").splitlines())).encode("utf-8")
    if manifest.get("format") != SNAPSHOT_FORMAT:
        raise ValueError("unsupported knowledge snapshot format")
    if manifest.get("dataset_sha256") != hashlib.sha256(canonical).hexdigest():
        raise ValueError("snapshot manifest does not match this dataset")
    if manifest.get("snapshot_fingerprint") != snapshot_manifest_fingerprint(manifest):
        raise ValueError("snapshot manifest fingerprint does not match content")
    for required in ("scope", "ontology"):
        if not isinstance(manifest.get(required), dict):
            raise ValueError(f"snapshot manifest is missing {required!r} binding")
    point = manifest["scope"]
    for key in ("valid_time", "info_horizon"):
        if key not in point:
            raise ValueError(f"snapshot manifest scope is missing {key!r}")
    if (
        "activation_id" not in manifest["ontology"]
        or "release_fingerprint" not in manifest["ontology"]
    ):
        raise ValueError("snapshot manifest is missing its ontology binding")

    entities, relationships, evidence = [], [], []
    original_approvals = set()
    for record_id in sorted(manifest.get("records", {})):
        entry = manifest["records"][record_id]
        payload = dict(entry["record"])
        original_approvals.add(payload["visibility"]["approval"])
        payload["visibility"] = {**payload["visibility"], "approval": ApprovalStatus.PROPOSED.value}
        if entry["kind"] == "entity":
            entities.append(EntityRecord.model_validate(payload))
        elif entry["kind"] == "relationship":
            relationships.append(RelationshipRecord.model_validate(payload))
        else:
            raise ValueError(f"unsupported snapshot record kind for {record_id!r}")
    for evidence_id in sorted(manifest.get("evidence", {})):
        payload = dict(manifest["evidence"][evidence_id])
        original_approvals.add(payload["visibility"]["approval"])
        payload["visibility"] = {**payload["visibility"], "approval": ApprovalStatus.PROPOSED.value}
        evidence.append(EvidenceRecord.model_validate(payload))

    rebuilt = _canonical_nquads(_quads_for(tuple(entities), tuple(relationships), tuple(evidence)))
    if hashlib.sha256(rebuilt).hexdigest() != manifest["dataset_sha256"]:
        raise ValueError("snapshot dataset disagrees with its manifest records")
    member_ids = {entity.entity_id for entity in entities} | {
        relationship.relationship_id for relationship in relationships
    }
    if member_ids != set(manifest.get("records", {})):
        raise ValueError("snapshot dataset disagrees with its manifest members")

    return SnapshotImport(
        entities=tuple(entities),
        relationships=tuple(relationships),
        evidence=tuple(evidence),
        manifest=manifest,
        report=SnapshotReport(
            original_approvals=tuple(sorted(original_approvals)),
            skipped_rdf_keys=tuple(
                (item["record_id"], item["key"]) for item in manifest.get("skipped_rdf_keys", [])
            ),
            graphs=(DATA_GRAPH, EVIDENCE_GRAPH, LINKS_GRAPH),
        ),
    )
