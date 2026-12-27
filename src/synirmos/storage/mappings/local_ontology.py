"""Content-addressed ontology definitions for local observations, not activations."""

from ...core.contracts import contract_id
from ...core.graph import EntityWrite, Properties, VersionIntent
from ...core.temporal import RevisionTiming, ValidInterval
from ...processing.ontology.artifacts import validate_release
from ...processing.ontology.models import OntologyRelease
from ..errors import ReadIntegrityError

LABEL = "LocalOntologyDefinition"


def definition_id(fingerprint: str) -> str:
    return contract_id("local-ontology-definition", fingerprint)


def definition_write(release, visibility):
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


def read_definition(record, fingerprint: str) -> OntologyRelease:
    if (
        record is None
        or record.labels != (LABEL,)
        or record.entity_id != definition_id(fingerprint)
    ):
        raise ReadIntegrityError("The observation's ontology definition is missing at this pin")
    try:
        release = OntologyRelease.model_validate(record.properties.to_dict()["definition"])
        validate_release(release)
    except (KeyError, ValueError) as exc:
        raise ReadIntegrityError("Invalid stored ontology definition") from exc
    if release.fingerprint != fingerprint:
        raise ReadIntegrityError("Stored ontology does not match the observation binding")
    return release
