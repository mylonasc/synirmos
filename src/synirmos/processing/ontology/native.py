"""Selected GestaltDB logical compilation, separate from extraction admissibility."""

from dataclasses import dataclass

from gestaltdb.ontology import (
    CompiledOntology,
    CompiledSchemaCache,
    Domain,
    InverseOf,
    Ontology,
    Range,
    SubClassOf,
    SubPropertyOf,
    Symmetric,
    Transitive,
)

from ...core.contracts import ArtifactSpec, json_fingerprint
from ...extraction.schema import ExtractionSchema
from .compiler import compile_schema
from .models import CompilationBinding, OntologyRelease, OntologyStatus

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
HORN_MAPPING = ArtifactSpec(
    implementation=NATIVE_MAPPING.implementation,
    implementation_version="2",
    config_fingerprint=json_fingerprint(
        {"base": NATIVE_MAPPING.config_fingerprint, "horn": ["inverse", "symmetric", "transitive"]}
    ),
)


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
        native_mapping = NATIVE_MAPPING
        for cls in release.classes:
            if cls.status == OntologyStatus.ACTIVE:
                axioms.extend(SubClassOf(cls.class_id, p) for p in cls.parent_ids)
                for key in cls.keys:
                    # HasKey groups feed candidate resolution only; native
                    # equality/identity resolution is invoked at read time.
                    extraction_only.append(f"key:{cls.class_id}:{','.join(sorted(key.properties))}")
        for prop in release.properties:
            if prop.status != OntologyStatus.ACTIVE:
                continue
            if prop.datatype is not None:
                extraction_only.append(f"datatype:{prop.property_id}")
                continue
            if prop.identity is not None:
                # Identity signals are review-candidate inputs for native
                # `resolve`, not compiled entailment; no native axiom is emitted.
                if prop.identity.functional:
                    extraction_only.append(f"identity:functional:{prop.property_id}")
                if prop.identity.inverse_functional:
                    extraction_only.append(f"identity:inverse-functional:{prop.property_id}")
            axioms.extend(SubPropertyOf(prop.property_id, p) for p in prop.parent_ids)
            if prop.entailment is not None:
                native_mapping = HORN_MAPPING
                if prop.entailment.transitive:
                    axioms.append(Transitive(prop.property_id))
                if prop.entailment.symmetric:
                    axioms.append(Symmetric(prop.property_id))
                if prop.entailment.inverse_of is not None:
                    axioms.append(InverseOf(prop.property_id, prop.entailment.inverse_of))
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
            mapping=native_mapping,
            extraction_only_constraints=tuple(sorted(extraction_only)),
        )
        return CompiledRelease(binding=binding, schema=schema, native=native)
