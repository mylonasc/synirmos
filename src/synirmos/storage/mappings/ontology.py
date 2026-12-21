"""Immutable exact ontology artifacts/members, activated only after publication."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from ...core.context import ContextRequest, ContextResult, KnowledgeQuery, ResultStatus
from ...core.contracts import contract_id, json_fingerprint
from ...core.graph import (
    ApprovalStatus,
    EntityValue,
    EntityWrite,
    GraphProfile,
    Properties,
    RelationshipValue,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
)
from ...core.limits import ReadLimitError
from ...core.temporal import RevisionTiming, ValidInterval
from ...processing.ontology.artifacts import validate_release
from ...processing.ontology.context import ApprovedOntologyContext
from ...processing.ontology.models import OntologyRelease
from ...processing.ontology.native import NativeOntologyCompiler
from ..batches import MappingItem
from ..errors import ReadIntegrityError
from ..ontology import SUBCLASS_OF, SUBPROPERTY_OF, ontology_profile
from .ontology_bundle import FORMAT_V4, load_bundle_release

FORMAT = "synirmos-ontology-release-v3"


def _record_fingerprint(record) -> str:
    return json_fingerprint(record.model_dump(mode="json", exclude={"intent", "version_id"}))


@dataclass(frozen=True)
class OntologyMapper:
    source_instance: str = "ontology:releases"
    approval: ApprovalStatus = ApprovalStatus.APPROVED
    profile: GraphProfile = field(default_factory=ontology_profile)
    compiler: NativeOntologyCompiler = field(
        default_factory=NativeOntologyCompiler, repr=False, compare=False
    )

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, "ontology")

    def release_id(self, version: str) -> str:
        """Qualified immutable activation identity, also used by explicit release pins."""
        return contract_id("ontology-release-v3", self.source_instance, version)

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", self.source_instance, self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def project(self, release: OntologyRelease) -> Iterator[MappingItem]:
        """Reserve an exact artifact first; publish all members; activate last.

        Fixed per-record retry keys reject divergent reuse of a source/version.
        Release-qualified members/hierarchies never mutate an older release.
        The bounded writer may use several native transactions: incomplete
        publication has no activation and therefore cannot become active.
        """
        validate_release(release)
        compilation = self.compiler.compile(release)
        timing = RevisionTiming(
            valid=ValidInterval(start=release.created_at),
            observed_at=release.created_at,
            info_horizon=release.created_at,
        )
        visibility = Visibility(
            source_instance=self.source_instance,
            collection_ids=(self.collection_id,),
            approval=self.approval,
            timing=timing,
        )
        members = [
            {
                "record_id": _identity(v),
                "kind": "entity" if isinstance(v, EntityValue) else "relationship",
                "fingerprint": _record_fingerprint(v),
            }
            for v in self._members(release, visibility)
        ]
        artifact = EntityValue(
            entity_id=contract_id("ontology-artifact-v3", self.source_instance, release.version),
            labels=("OntologyArtifact",),
            visibility=visibility,
            properties=Properties(
                {
                    "format": FORMAT,
                    "release": release.model_dump(mode="json"),
                    "members": members,
                    "compilation": compilation.binding.model_dump(mode="json"),
                }
            ),
        )
        yield self._write(artifact)
        for member in self._members(release, visibility):
            yield self._write(member)
        yield self._write(
            EntityValue(
                entity_id=self.release_id(release.version),
                labels=("OntologyRelease",),
                visibility=visibility,
                properties=Properties(
                    {
                        "format": FORMAT,
                        "version": release.version,
                        "created_at": release.created_at.isoformat(),
                        "artifact_id": artifact.entity_id,
                        "artifact_fingerprint": _record_fingerprint(artifact),
                    }
                ),
            )
        )

    def _member_id(self, version: str, kind: str, key: str) -> str:
        return contract_id("ontology-member-v3", self.source_instance, version, kind, key)

    def _members(self, release, visibility):
        common = {
            "release_id": self.release_id(release.version),
            "release_fingerprint": release.fingerprint,
        }
        for cls in release.classes:
            yield EntityValue(
                entity_id=self._member_id(release.version, "class", cls.class_id),
                labels=("OntologyClass",),
                visibility=visibility,
                properties=Properties({**cls.model_dump(mode="json"), **common}),
            )
        for prop in release.properties:
            yield EntityValue(
                entity_id=self._member_id(release.version, "property", prop.property_id),
                labels=("OntologyProperty",),
                visibility=visibility,
                properties=Properties({**prop.model_dump(mode="json"), **common}),
            )
        # Endpoints are emitted before any edges, including parents appearing
        # later in the release's class/property order.
        for cls in release.classes:
            for parent in cls.parent_ids:
                yield self._edge(
                    self._member_id(release.version, "class", cls.class_id),
                    SUBCLASS_OF,
                    self._member_id(release.version, "class", parent),
                    visibility,
                    common,
                )
        for prop in release.properties:
            for parent in prop.parent_ids:
                yield self._edge(
                    self._member_id(release.version, "property", prop.property_id),
                    SUBPROPERTY_OF,
                    self._member_id(release.version, "property", parent),
                    visibility,
                    common,
                )

    def _write(self, value) -> EntityWrite | RelationshipWrite:
        intent = VersionIntent(
            version_key=contract_id("intent", FORMAT, self.profile.fingerprint, _identity(value))
        )
        model = EntityWrite if isinstance(value, EntityValue) else RelationshipWrite
        return model.model_validate(value.model_dump(mode="json") | {"intent": intent})

    def _edge(self, source, predicate, target, visibility, properties):
        return RelationshipValue(
            relationship_id=contract_id("edge", source, predicate, target),
            predicate_id=predicate,
            source_id=source,
            target_id=target,
            properties=Properties(properties),
            visibility=visibility,
        )


def _identity(record) -> str:
    return record.entity_id if isinstance(record, EntityValue) else record.relationship_id


def load_active_release(store, scope) -> OntologyRelease:
    """Load a complete exact approved release under the supplied native pin.

    Incomplete output is an explicit error, never an older/mixed fallback. An
    explicit ``snapshot.ontology_release`` selects a qualified activation ID.
    """
    from ..readers import GestaltReadSessionFactory

    with GestaltReadSessionFactory(store).open(scope) as session:
        return GraphOntologyContextProvider().select(reader=session.reader).release


class GraphOntologyContextProvider:
    """Verify exact persisted compilation/policy through a borrowed scoped reader."""

    def __init__(self, *, expected_release: OntologyRelease | None = None):
        self._compiler = NativeOntologyCompiler()
        self._expected_release = expected_release

    def select(self, *, reader) -> ApprovedOntologyContext:
        result = reader.read(ContextRequest(subject_id="ontology:releases", scope=reader.scope))
        return self._verify(result)

    def select_pinned(self, *, reader) -> ApprovedOntologyContext:
        """Load only the exact activation and its persisted policy dependencies.

        The borrowed reader owns one immutable MVCC snapshot, so a policy
        verified against this session's pin may be reused for the session's
        lifetime. The memo lives on the reader and is keyed by that pin's
        activation ID; it cannot cross a scope, pin or session.
        """
        scope = reader.scope
        activation = scope.snapshot.ontology_release
        if activation is None:
            raise ValueError("exact ontology policy requires an ontology activation pin")

        memo = getattr(reader, "ontology_policy_memo", None)
        if memo is not None and (cached := memo.get(activation)) is not None:
            if self._expected_release is not None and cached.release != self._expected_release:
                raise ReadIntegrityError(
                    "selected ontology differs from the expected exact release"
                )
            return cached

        def read(nodes, edges=()):
            return reader.read(
                ContextRequest(
                    subject_id="ontology:exact-release",
                    scope=scope,
                    query=KnowledgeQuery(entity_ids=nodes, relationship_ids=edges),
                    ontology_policy=True,
                )
            )

        marker = _select_activations(read((activation,)))[0]
        props = marker.properties.to_dict()
        if props.get("format") == FORMAT_V4:
            result = read((activation, props["bundle_id"]))
            bundle = next((e for e in result.entities if e.entity_id == props["bundle_id"]), None)
            if bundle is None or _record_fingerprint(bundle) != props["bundle_fingerprint"]:
                raise ReadIntegrityError("ontology activation/bundle mismatch")
            chunks = bundle.properties.to_dict().get("chunks", ())
            if chunks:
                result = read((activation, bundle.entity_id, *(c["chunk_id"] for c in chunks)))
            return self._retain(memo, activation, self._verify(result))
        if props.get("format") != FORMAT:
            raise ReadIntegrityError("unsupported pinned ontology storage format")
        artifact_id = props["artifact_id"]
        artifact = read((artifact_id,))
        if artifact.status != ResultStatus.COMPLETE or len(artifact.entities) != 1:
            raise ReadIntegrityError("missing exact ontology artifact")
        if _record_fingerprint(artifact.entities[0]) != props["artifact_fingerprint"]:
            raise ReadIntegrityError("ontology activation/artifact mismatch")
        members = artifact.entities[0].properties.to_dict()["members"]
        nodes = tuple(m["record_id"] for m in members if m["kind"] == "entity")
        edges = tuple(m["record_id"] for m in members if m["kind"] == "relationship")
        return self._retain(
            memo, activation, self._verify(read((activation, artifact_id, *nodes), edges))
        )

    @staticmethod
    def _retain(memo, activation: str, policy: ApprovedOntologyContext):
        if memo is not None:
            memo[activation] = policy
        return policy

    def _verify(self, result: ContextResult) -> ApprovedOntologyContext:
        markers = _select_activations(result)
        marker, release, records = _load_coincident(markers, result)
        if self._expected_release is not None and release != self._expected_release:
            raise ReadIntegrityError("selected ontology differs from the expected exact release")
        compilation = self._compiler.compile(release)
        for candidate in markers:
            _verify_compilation(candidate, records, compilation.binding)
        return ApprovedOntologyContext(
            context=result,
            release=release,
            compilation=compilation.binding,
            activation_id=marker.entity_id,
        )


def _select_activations(result):
    scope = result.request.scope
    if result.status != ResultStatus.COMPLETE:
        raise ReadLimitError(
            "ontology loading requires a complete scoped selection", usage=result.usage
        )
    releases = [
        r
        for r in result.entities
        if "OntologyRelease" in r.labels and r.visibility.approval == ApprovalStatus.APPROVED
    ]
    if scope.snapshot.ontology_release is not None:
        releases = [r for r in releases if r.entity_id == scope.snapshot.ontology_release]
    if not releases:
        raise ValueError("no approved ontology release visible in scope")
    latest_time = max(r.visibility.timing.valid.start for r in releases)
    newest = [r for r in releases if r.visibility.timing.valid.start == latest_time]
    if scope.snapshot.ontology_release is not None and len(newest) != 1:
        raise ValueError("ambiguous active ontology release; pin an exact activation ID")
    sources = {r.visibility.source_instance for r in newest}
    if len(sources) != 1:
        # Different authorities claiming the same horizon need an explicit pin;
        # this is never resolved by format preference.
        raise ValueError("ambiguous active ontology release; pin an exact activation ID")
    return newest


def _load_coincident(markers, result) -> tuple:
    """Load every coincident same-authority marker and agree on one release.

    A v3 activation superseded in place by its v4 bundle resolves to the
    bundle only when both verify to the identical release — metadata
    included, since fingerprints do not cover creator or supersession.
    Genuinely divergent content fails closed instead of shadowing either
    format.
    """

    records = {_identity(r): r for r in (*result.entities, *result.relationships)}
    loaded = []
    for marker in markers:
        marker_format = marker.properties.to_dict().get("format")
        if marker_format == FORMAT_V4:
            loaded.append((marker, load_bundle_release(marker, records)))
        elif marker_format == FORMAT:
            loaded.append((marker, _load_exact_v3(marker, records)))
        else:
            raise ReadIntegrityError(f"unsupported ontology storage format: {marker_format!r}")
    releases = [release for _, release in loaded]
    if any(release != releases[0] for release in releases[1:]):
        raise ReadIntegrityError(
            "conflicting coincident ontology activations; pin an exact activation ID"
        )
    ordered = sorted(
        loaded, key=lambda item: item[0].properties.to_dict().get("format") != FORMAT_V4
    )
    marker, release = ordered[0]
    return marker, release, records


def _verify_compilation(marker, records, binding) -> None:
    """Fail closed unless the persisted compilation matches fresh compilation.

    Publication stores the compiler identity with the bundle; selection
    recompiles deterministically. Any drift — native revision, profile,
    schema, extraction-only constraints, mapping or release — is an
    integrity error, not a silent policy change.
    """

    from ...processing.ontology.models import CompilationBinding

    try:
        props = marker.properties.to_dict()
        if props.get("format") == FORMAT_V4:
            body = records[props["bundle_id"]].properties.to_dict()
            # Stage 3/4 v4 persisted the native/schema projection as flat fields.
            # Stage 5 added the full binding without changing the format tag.
            # Authenticate every legacy field against the freshly verified release;
            # for expanded records also require the full artifact binding to match.
            flat = {
                "compiler_mapping": binding.mapping.model_dump(mode="json"),
                "native_revision": binding.native_revision,
                "native_profile": binding.native_profile,
                "extraction_schema_fingerprint": binding.extraction_schema_fingerprint,
                "extraction_only_constraints": list(binding.extraction_only_constraints),
            }
            if any(body[key] != value for key, value in flat.items()):
                raise ValueError(
                    "persisted v4 compilation projection differs from fresh compilation"
                )
            if "compilation" not in body:
                return
            stored = body["compilation"]
        elif props.get("format") == FORMAT:
            stored = records[props["artifact_id"]].properties.to_dict()["compilation"]
        else:
            raise ValueError(f"unsupported ontology storage format: {props.get('format')!r}")
        if CompilationBinding.model_validate(stored) != binding:
            raise ValueError("persisted compilation binding differs from fresh compilation")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ReadIntegrityError(f"incomplete or inconsistent ontology compilation: {exc}") from exc


def _load_exact_v3(marker, records) -> OntologyRelease:
    props = marker.properties.to_dict()
    try:
        if props["format"] != FORMAT:
            raise ValueError("unsupported ontology storage format")
        artifact = records[props["artifact_id"]]
        if (
            artifact.labels != ("OntologyArtifact",)
            or _record_fingerprint(artifact) != props["artifact_fingerprint"]
        ):
            raise ValueError("ontology activation/artifact mismatch")
        body = artifact.properties.to_dict()
        if body["format"] != FORMAT:
            raise ValueError("unsupported ontology artifact format")
        release = OntologyRelease.model_validate(body["release"])
        validate_release(release)
        mapper = OntologyMapper(source_instance=marker.visibility.source_instance)
        expected = list(mapper.project(release))
        # Reconstruct every exact immutable payload, including the manifest and
        # activation. Unrelated/orphan/newer members cannot enter this release.
        if marker.entity_id != mapper.release_id(release.version):
            raise ValueError("ontology release identity mismatch")
        for value in expected:
            if _record_fingerprint(records[_identity(value)]) != _record_fingerprint(value):
                raise ValueError("ontology release member/manifest mismatch")
        return release
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ReadIntegrityError(
            f"incomplete or inconsistent exact ontology release: {exc}"
        ) from exc
