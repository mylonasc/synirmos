"""Persist neutral evidence records through the ordinary temporal writer."""

from ...core.context import EvidenceRecord
from ...core.contracts import contract_id
from ...core.graph import EntityRecord, EntityWrite, Properties, VersionIntent, WriteContext
from ..errors import ReadIntegrityError
from ..evidence import evidence_profile


class EvidenceMapper:
    """Caller-supplied, already verified evidence; no hidden acquisition/approval."""

    @property
    def profile(self):
        return evidence_profile()

    def context(
        self,
        *,
        run_id: str,
        operation_id: str | None = None,
        capture_id: str | None = None,
    ) -> WriteContext:
        if (operation_id is None) == (capture_id is None):
            raise ValueError("provide exactly one of operation_id or capture_id")
        return WriteContext(
            run_id=run_id,
            operation_id=operation_id if operation_id is not None else capture_id,
            profile_fingerprint=self.profile.fingerprint,
            mapping=self.profile.mapping,
        )

    def project(self, record: EvidenceRecord) -> EntityWrite:
        return EntityWrite(
            entity_id=record.evidence_id,
            labels=("Evidence",),
            visibility=record.visibility,
            properties=Properties(
                {
                    "evidence_properties": record.properties.to_dict(),
                    "source_span": None
                    if record.span is None
                    else record.span.model_dump(mode="json"),
                }
            ),
            intent=VersionIntent(
                version_key=contract_id("evidence-write", record.evidence_id, record.version_id)
            ),
        )


def evidence_from_entity(record: EntityRecord) -> EvidenceRecord:
    """Decode only the explicit evidence mapping, preserving native version identity."""
    properties = record.properties.to_dict()
    if record.labels != ("Evidence",) or set(properties) != {"evidence_properties", "source_span"}:
        raise ReadIntegrityError("referenced record does not use the neutral evidence mapping")
    try:
        return EvidenceRecord(
            evidence_id=record.entity_id,
            version_id=record.version_id,
            visibility=record.visibility,
            properties=Properties(properties["evidence_properties"]),
            span=properties["source_span"],
        )
    except ValueError as exc:
        raise ReadIntegrityError("invalid neutral evidence payload") from exc
