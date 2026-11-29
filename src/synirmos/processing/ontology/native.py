"""Selected GestaltDB logical compilation, separate from extraction admissibility."""

from dataclasses import dataclass

from gestaltdb.ontology import (
    CompiledOntology,
    CompiledSchemaCache,
    Domain,
    Ontology,
    Range,
    SubClassOf,
    SubPropertyOf,
)

from ...core.contracts import SHA256, ArtifactSpec, ContractModel, NonBlank, json_fingerprint
from ...extraction.schema import ExtractionSchema
from .compiler import compile_schema
from .models import OntologyRelease, OntologyStatus

NATIVE_MAPPING = ArtifactSpec(
    implementation="synirmos.processing.ontology.native:NativeOntologyCompiler",
    implementation_version="1",
    config_fingerprint=json_fingerprint(
        {
            "profile": "gestalt-core-v1",
            "domain_range": "singletons-only",
            "alternatives": "explicit-extraction-only",
        }
    ),
)


class CompilationBinding(ContractModel):
    """Serializable exact application/native linkage, with explicit omitted semantics."""

    release_fingerprint: NonBlank
    release_artifact_fingerprint: SHA256
    extraction_schema_fingerprint: SHA256
    native_revision: SHA256
    native_profile: NonBlank
    mapping: ArtifactSpec
    extraction_only_constraints: tuple[NonBlank, ...] = ()


@dataclass(frozen=True)
class CompiledRelease:
    binding: CompilationBinding
    schema: ExtractionSchema
    native: CompiledOntology


class NativeOntologyCompiler:
    """Bounded native plan cache; no DB, model, fact evaluation or global activation."""

    def __init__(self, *, cache_size: int = 64):
        self._cache = CompiledSchemaCache(maxsize=cache_size)

    def compile(self, release: OntologyRelease) -> CompiledRelease:
        schema = compile_schema(release)  # validates the exact release first
        axioms, extraction_only = [], []
        for cls in release.classes:
            if cls.status == OntologyStatus.ACTIVE:
                axioms.extend(SubClassOf(cls.class_id, p) for p in cls.parent_ids)
        for prop in release.properties:
            if prop.status != OntologyStatus.ACTIVE:
                continue
            axioms.extend(SubPropertyOf(prop.property_id, p) for p in prop.parent_ids)
            for side, factory in (("domains", Domain), ("ranges", Range)):
                choices = getattr(prop, side)
                if len(choices) == 1:
                    axioms.append(factory(prop.property_id, choices[0]))
                elif choices:
                    # Multiple allowed types are alternatives. Emitting several
                    # native axioms would incorrectly entail every class.
                    extraction_only.append(f"{side}:{prop.property_id}")
        native = self._cache.compile(Ontology("synirmos:ontology-logical-v1", axioms))
        binding = CompilationBinding(
            release_fingerprint=release.fingerprint,
            release_artifact_fingerprint=json_fingerprint(release.model_dump(mode="json")),
            extraction_schema_fingerprint=schema.fingerprint,
            native_revision=native.revision_id,
            native_profile=native.profile,
            mapping=NATIVE_MAPPING,
            extraction_only_constraints=tuple(sorted(extraction_only)),
        )
        return CompiledRelease(binding=binding, schema=schema, native=native)
