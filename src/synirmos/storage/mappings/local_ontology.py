"""Content-addressed ontology definitions for local observations, not activations.

Small definitions (<= 256 KiB canonical JSON) persist in one inline
``LocalOntologyDefinition`` node (backward-compatible v1 shape). Large
definitions (e.g. 2,000+ term ontologies) split into content-addressed
``LocalOntologyDefinitionChunk`` records verified by a SHA-256 manifest chain
so every individual record stays below native payload budgets.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from ...core.contracts import canonical_json, contract_id
from ...core.graph import EntityWrite, Properties, VersionIntent
from ...core.temporal import RevisionTiming, ValidInterval
from ...processing.ontology.artifacts import validate_release
from ...processing.ontology.models import OntologyRelease
from ..errors import ReadIntegrityError
from .ontology_bundle import DEFAULT_MAX_CHUNK_BYTES, _split_utf8_chunks

LABEL = "LocalOntologyDefinition"
CHUNK_LABEL = "LocalOntologyDefinitionChunk"
CHUNKED_FORMAT = "local-ontology-chunked-v2"


def definition_id(fingerprint: str) -> str:
    return contract_id("local-ontology-definition", fingerprint)


def chunk_id(fingerprint: str, index: int) -> str:
    return contract_id("local-ontology-definition-chunk", fingerprint, str(index))


def definition_write(release: OntologyRelease, visibility) -> EntityWrite:
    """Emit a single inline ``LocalOntologyDefinition`` record (legacy/small shape)."""
    identifier = definition_id(release.fingerprint)
    # Local observations bind a definition at capture knowledge time. The
    # synthetic authoring timestamp within a definition is not availability.
    observed = visibility.timing.observed_at
    timing = RevisionTiming(
        valid=ValidInterval(start=observed), observed_at=observed, info_horizon=observed
    )
    return EntityWrite(
        entity_id=identifier,
        labels=(LABEL,),
        properties=Properties(
            {
                "definition": release.model_dump(mode="json"),
            }
        ),
        visibility=visibility.model_copy(update={"timing": timing}),
        intent=VersionIntent(
            version_key=contract_id("local-ontology", identifier, observed.isoformat())
        ),
    )


def definition_writes(
    release: OntologyRelease,
    visibility,
    *,
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES,
) -> tuple[EntityWrite, ...]:
    """Emit inline (<= ``max_chunk_bytes``) or chunked content-addressed writes."""
    if max_chunk_bytes < 4:
        raise ValueError("max_chunk_bytes must be at least 4 to hold any UTF-8 codepoint")
    raw = canonical_json(release.model_dump(mode="json")).encode("utf-8")
    if len(raw) <= max_chunk_bytes:
        return (definition_write(release, visibility),)

    identifier = definition_id(release.fingerprint)
    observed = visibility.timing.observed_at
    timing = RevisionTiming(
        valid=ValidInterval(start=observed), observed_at=observed, info_horizon=observed
    )
    bound_vis = visibility.model_copy(update={"timing": timing})
    parts = _split_utf8_chunks(raw, max_chunk_bytes)
    writes: list[EntityWrite] = []
    chunk_refs: list[dict[str, Any]] = []
    for index, part in enumerate(parts):
        cid = chunk_id(release.fingerprint, index)
        digest = hashlib.sha256(part).hexdigest()
        chunk_refs.append({"index": index, "chunk_id": cid, "sha256": digest})
        writes.append(
            EntityWrite(
                entity_id=cid,
                labels=(CHUNK_LABEL,),
                properties=Properties(
                    {
                        "format": CHUNKED_FORMAT,
                        "definition_id": identifier,
                        "index": index,
                        "sha256": digest,
                        "text": part.decode("utf-8"),
                    }
                ),
                visibility=bound_vis,
                intent=VersionIntent(
                    version_key=contract_id("local-ontology-chunk", cid, observed.isoformat())
                ),
            )
        )
    writes.append(
        EntityWrite(
            entity_id=identifier,
            labels=(LABEL,),
            properties=Properties(
                {
                    "format": CHUNKED_FORMAT,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "chunks": chunk_refs,
                }
            ),
            visibility=bound_vis,
            intent=VersionIntent(
                version_key=contract_id("local-ontology", identifier, observed.isoformat())
            ),
        )
    )
    return tuple(writes)


def chunk_ids_for(record) -> tuple[str, ...]:
    """Return ordered chunk entity IDs referenced by a chunked definition manifest."""
    if record is None:
        return ()
    props = record.properties.to_dict()
    if props.get("format") != CHUNKED_FORMAT:
        return ()
    chunks = props.get("chunks")
    if not isinstance(chunks, list):
        raise ReadIntegrityError("Malformed chunked ontology definition manifest")
    return tuple(str(ref["chunk_id"]) for ref in sorted(chunks, key=lambda c: c["index"]))


def read_definition(
    record,
    fingerprint: str,
    *,
    chunks: Mapping[str, Any] | None = None,
) -> OntologyRelease:
    """Verify and reconstruct an inline or chunked local ontology definition."""
    if (
        record is None
        or record.labels != (LABEL,)
        or record.entity_id != definition_id(fingerprint)
    ):
        raise ReadIntegrityError("The observation's ontology definition is missing at this pin")
    props = record.properties.to_dict()
    try:
        if props.get("format") == CHUNKED_FORMAT:
            if chunks is None:
                raise ReadIntegrityError("Chunked ontology definition requires its chunk records")
            parts: list[bytes] = []
            for ref in sorted(props["chunks"], key=lambda c: c["index"]):
                chunk_rec = chunks.get(ref["chunk_id"])
                if chunk_rec is None or chunk_rec.labels != (CHUNK_LABEL,):
                    raise ValueError("missing or mislabeled ontology definition chunk")
                part_bytes = chunk_rec.properties.to_dict()["text"].encode("utf-8")
                if hashlib.sha256(part_bytes).hexdigest() != ref["sha256"]:
                    raise ValueError("ontology definition chunk content mismatch")
                parts.append(part_bytes)
            raw = b"".join(parts)
            if hashlib.sha256(raw).hexdigest() != props["sha256"]:
                raise ValueError("reassembled ontology definition digest mismatch")
            payload = json.loads(raw.decode("utf-8"))
        else:
            payload = props["definition"]
        release = OntologyRelease.model_validate(payload)
        validate_release(release)
    except ReadIntegrityError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ReadIntegrityError("Invalid stored ontology definition") from exc
    if release.fingerprint != fingerprint:
        raise ReadIntegrityError("Stored ontology does not match the observation binding")
    return release
