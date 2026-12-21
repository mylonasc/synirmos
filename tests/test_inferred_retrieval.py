"""T5-1 (#84): opt-in declared-step inference in reference and indexed retrieval.

Derived traversal edges are labeled, cite their observed base edges, never
appear as observed records, stay a subset of the pinned release's native
entailment (conformance-checked against point reasoning), and never ground on
negative or unapproved claims. Default-off traversal is unchanged behavior.
"""

from datetime import UTC, datetime

from synirmos.core.context import EvidenceRecord
from synirmos.core.contracts import contract_id, json_fingerprint
from synirmos.core.documents import ContentReference, SourceSpan
from synirmos.core.extraction import ClaimPolarity
from synirmos.core.graph import ApprovalStatus, GraphWriteBatch, Properties, Visibility
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    PropertyEntailment,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)

WORKS = "onto:works_for"
EMPLOYS = "onto:employs"
RELATES = "onto:relates_to"
PREFERS = "onto:prefers"
COLLEAGUE = "onto:colleague_of"

EV_SOURCE = "evidence:test"
EV_COLLECTION = "evidence:test:col"


def edge_id(assertion_id: str) -> str:
    """The relationship ID the resolved mapper will assign (contract_id("edge", ...))."""
    return contract_id("edge", assertion_id)


def _release():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:person", name="Person"), at=NOW
    )
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:organization", name="Organization"), at=NOW
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=WORKS,
            name="worksFor",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
            entailment=PropertyEntailment(inverse_of=EMPLOYS),
        ),
        at=NOW,
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id=EMPLOYS, name="employs"), at=NOW
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id=RELATES, name="relatesTo", contextualizing=True), at=NOW
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id=PREFERS, name="prefers", parent_ids=(RELATES,)), at=NOW
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=COLLEAGUE,
            name="colleagueOf",
            contextualizing=True,
            entailment=PropertyEntailment(symmetric=True),
        ),
        at=NOW,
    )
    return registry.release("v1", at=NOW, created_by="test")


def corpus(tmp_path, *, name: str = "g", with_observed_inverse=False, with_proposed=False):
    """One release covering inverse/subproperty/symmetric; cited resolved writes."""
    ontology = OntologyMapper()
    resolved = ResolvedMapper(domain_predicates=(WORKS, EMPLOYS, PREFERS, COLLEAGUE))
    evidence_mapper = EvidenceMapper()
    store = GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / name)), run_id="t", node_indexes=("prov_run_id",)
    )
    o_writer = store.writer(
        profile=ontology.profile,
        policy=WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(ontology.source_instance,),
            collection_ids=(ontology.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    for batch in iter_write_batches(
        ontology.project(_release()),
        context=ontology.context(run_id="t", capture_id="v1"),
        payload_size=o_writer.encoded_payload_bytes,
    ):
        o_writer.write(batch)
    r_writer = store.writer(
        profile=resolved.profile,
        policy=WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(resolved.source_instance,),
            collection_ids=(resolved.collection_id,),
            approvals=(ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED),
        ),
    )
    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)

    def vis(approval: ApprovalStatus = ApprovalStatus.APPROVED) -> Visibility:
        return Visibility(
            source_instance=resolved.source_instance,
            collection_ids=(resolved.collection_id,),
            approval=approval,
            timing=timing,
        )

    def entity(entity_id: str, class_id: str, name: str):
        return resolved.entity(
            entity_id,
            class_id,
            name,
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis(),
            assertion_id=f"assert:{entity_id}",
        )

    def chunk(chunk_id: str, text: str):
        node = resolved.chunk_node(chunk_id, visibility=vis())
        return node.model_copy(update={"properties": Properties({"text": text})})

    def mention(chunk_id: str, entity_id: str):
        return resolved.mention(
            chunk_id,
            entity_id,
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis(),
            assertion_id=f"assert:mention:{entity_id}",
        )

    def relation(
        assertion_id: str,
        subject: str,
        predicate: str,
        obj: str,
        *,
        polarity: ClaimPolarity = ClaimPolarity.POSITIVE,
        approval: ApprovalStatus = ApprovalStatus.APPROVED,
    ):
        return resolved.domain_relationship(
            subject,
            predicate,
            obj,
            polarity=polarity,
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis(approval),
            assertion_id=assertion_id,
            statement_id=f"statement:{assertion_id}",
            evidence_ids=("ev:inferred",),
        )

    body = b"Ada works at Acme; Grace prefers tea; Grace is Ada's colleague"
    evidence = EvidenceRecord(
        evidence_id="ev:inferred",
        version_id="revision:inferred",
        visibility=Visibility(
            source_instance=EV_SOURCE,
            collection_ids=(EV_COLLECTION,),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        ),
        span=SourceSpan(
            revision_id="revision:inferred",
            content=ContentReference.from_bytes(body),
            start=0,
            end=len(body),
        ),
        properties=Properties({"quote": body.decode()}),
    )
    ev_writer = store.writer(
        profile=evidence_mapper.profile,
        policy=WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(EV_SOURCE,),
            collection_ids=(EV_COLLECTION,),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    ev_writer.write(
        GraphWriteBatch(
            context=evidence_mapper.context(run_id=store.run_id, operation_id="rev:inferred"),
            entities=(evidence_mapper.project(evidence),),
        )
    )

    writes = [
        chunk("chunk:ada", "Ada works at Acme"),
        chunk("chunk:acme", "Acme records payroll"),
        chunk("chunk:grace", "Grace prefers tea"),
        entity("entity:ada", "onto:person", "Ada"),
        entity("entity:acme", "onto:organization", "Acme"),
        entity("entity:grace", "onto:person", "Grace"),
        entity("entity:secret", "onto:organization", "Secret"),
        entity("entity:ghost", "onto:organization", "Ghost"),
        mention("chunk:ada", "entity:ada"),
        mention("chunk:acme", "entity:acme"),
        mention("chunk:grace", "entity:grace"),
        relation("assert:works", "entity:ada", WORKS, "entity:acme"),
        relation("assert:prefers", "entity:ada", PREFERS, "entity:grace"),
        relation("assert:colleague", "entity:ada", COLLEAGUE, "entity:grace"),
        relation(
            "assert:denied-works",
            "entity:ada",
            WORKS,
            "entity:secret",
            polarity=ClaimPolarity.NEGATIVE,
        ),
    ]
    if with_observed_inverse:
        writes.append(relation("assert:observed-employs", "entity:acme", EMPLOYS, "entity:ada"))
    if with_proposed:
        writes.append(
            relation(
                "assert:proposed-works",
                "entity:ada",
                WORKS,
                "entity:ghost",
                approval=ApprovalStatus.PROPOSED,
            )
        )
    for batch in iter_write_batches(
        writes,
        context=resolved.context(run_id="t", capture_id="data"),
        payload_size=r_writer.encoded_payload_bytes,
    ):
        r_writer.write(batch)
    store.prepare_reads()
    return store, resolved, ontology, evidence_mapper


def _scope(store, resolved, ontology, evidence_mapper):
    from synirmos.core.graph import ScopeGrant, ScopeRequest

    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = GestaltReadSessionFactory(store).pin(
        graph_profile_fingerprint=resolved.profile.fingerprint, point=point
    )
    grant = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(
            resolved.collection_id,
            ontology.collection_id,
            EV_COLLECTION,
        ),
        source_instances=(
            resolved.source_instance,
            ontology.source_instance,
            EV_SOURCE,
        ),
        approvals=(ApprovalStatus.APPROVED,),
    )
    return grant.restrict(ScopeRequest(point=point))


_RUN_NAMES = iter(range(1_000_000))


def run(
    tmp_path,
    query: str,
    *,
    include_inferred: bool = False,
    max_hops: int = 2,
    name: str | None = None,
    **corpus_kwargs,
) -> dict:
    store, resolved, ontology, evidence_mapper = corpus(
        tmp_path, name=name or f"g{next(_RUN_NAMES)}", **corpus_kwargs
    )
    try:
        with GestaltReadSessionFactory(store).open(
            _scope(store, resolved, ontology, evidence_mapper)
        ) as session:
            return retrieve(
                query,
                session.scope,
                reader=session.reader,
                ontology=GraphOntologyContextProvider(),
                include_inferred=include_inferred,
                max_hops=max_hops,
            )
    finally:
        store.close()


def triples(result) -> set:
    return {(s, p, o) for s, p, o in result["traversed"]}


def derived_set(result) -> set:
    return {
        (d["derivation"], d["source_id"], d["predicate_id"], d["target_id"])
        for d in result["derived"]
    }


def derived_sides(result) -> set:
    return {side for d in result["derived"] for side in (d["source_id"], d["target_id"])}


def test_inverse_step_is_opt_in_cited_and_reaches_forward_unreachable_targets(tmp_path):
    off = run(tmp_path, "Acme")
    assert off["derived"] == []
    assert EMPLOYS not in {p for _, p, _ in off["traversed"]}
    assert off["inference"] == {
        "enabled": False,
        "mode": "off",
        "declarations": {},
        "note": "traversal is observed-only",
    }
    on = run(tmp_path, "Acme", include_inferred=True, max_hops=1)
    assert ("inverse", "entity:acme", EMPLOYS, "entity:ada") in derived_set(on)
    (entry,) = [d for d in on["derived"] if d["derivation"] == "inverse"]
    assert entry["base_relationship_ids"] == [edge_id("assert:works")]
    # The base edge is reported and cited as an observed support; the derived
    # edge itself never appears as an observed record.
    assert ("entity:ada", WORKS, "entity:acme") in triples(on)
    assert ("entity:acme", EMPLOYS, "entity:ada") not in triples(on)
    assert on["citations"], "the observed support must carry cited source evidence"
    assert on["metrics"]["derived_edges"] >= 1


def test_subproperty_child_base_derives_the_allowed_parent_step(tmp_path):
    off = run(tmp_path, "Ada")
    assert ("entity:ada", WORKS, "entity:acme") in triples(off)
    assert PREFERS not in {p for _, p, _ in off["traversed"]}
    assert off["derived"] == []
    on = run(tmp_path, "Ada", include_inferred=True)
    assert ("subproperty", "entity:ada", RELATES, "entity:grace") in derived_set(on)
    (prefers_entry,) = [d for d in on["derived"] if d["derivation"] == "subproperty"]
    assert prefers_entry["base_relationship_ids"] == [edge_id("assert:prefers")]
    assert ("entity:ada", PREFERS, "entity:grace") in triples(on)


def test_symmetric_step_flips_from_the_target_side(tmp_path):
    off = run(tmp_path, "Grace")
    assert off["traversed"] == [] and off["derived"] == []
    on = run(tmp_path, "Grace", include_inferred=True, max_hops=1)
    assert derived_set(on) == {("symmetric", "entity:grace", COLLEAGUE, "entity:ada")}
    (entry,) = on["derived"]
    assert entry["base_relationship_ids"] == [edge_id("assert:colleague")]


def test_negative_claims_never_traverse_or_derive(tmp_path):
    on = run(tmp_path, "Ada", include_inferred=True)
    assert ("entity:ada", WORKS, "entity:secret") not in triples(on)
    assert "entity:secret" not in derived_sides(on)


def test_unapproved_history_is_never_a_derivation_source(tmp_path):
    on = run(tmp_path, "Ada", include_inferred=True, with_proposed=True)
    assert ("entity:ada", WORKS, "entity:ghost") not in triples(on)
    assert "entity:ghost" not in derived_sides(on)
    # Inference itself ran; only the staged edge is missing.
    assert on["inference"]["enabled"] and on["derived"]


def test_observed_duplicate_suppresses_the_derived_edge(tmp_path):
    on = run(tmp_path, "Acme", include_inferred=True, with_observed_inverse=True)
    # (acme employs ada) is stored observed under a non-contextualizing
    # predicate: not traversed directly, and the inverse step does not
    # re-present it as derived.
    assert [d for d in on["derived"] if d["predicate_id"] == EMPLOYS] == []
    assert EMPLOYS not in {p for _, p, _ in triples(on)}


def test_inference_summary_counts_pinned_declarations(tmp_path):
    on = run(tmp_path, "Ada", include_inferred=True)
    assert on["inference"]["enabled"] is True
    assert on["inference"]["mode"] == "declared-single-step"
    assert on["inference"]["declarations"] == {
        "inverse_of": 1,
        "symmetric": 1,
        "subproperty": 1,
    }
    assert "native entailment" in on["inference"]["note"]


def test_default_off_output_matches_explicit_off_on_one_session(tmp_path):
    store, resolved, ontology, evidence_mapper = corpus(tmp_path)
    try:
        with GestaltReadSessionFactory(store).open(
            _scope(store, resolved, ontology, evidence_mapper)
        ) as session:
            a = retrieve(
                "Ada", session.scope, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            b = retrieve(
                "Ada",
                session.scope,
                reader=session.reader,
                ontology=GraphOntologyContextProvider(),
                include_inferred=False,
            )
    finally:
        store.close()
    assert a == b


# --- conformance with native point entailment on the shared publication corpus ---

import pytest  # noqa: E402

from tests.test_point_reasoning import REVIEW  # noqa: E402
from tests.test_publication import NOW as PUB_NOW  # noqa: E402
from tests.test_publication import _scope as publication_scope  # noqa: E402
from tests.test_publication import publish_corpus  # noqa: E402


@pytest.fixture
def pub_world(tmp_path):
    for store, _receipt, *_, captured, _writers, mappers in publish_corpus(
        tmp_path, review_at=REVIEW, with_inverse=True
    ):
        yield store, captured, mappers


def test_traversal_derivations_match_native_point_entailment_at_the_same_pin(pub_world):
    from synirmos.storage.point_reasoning import GestaltPointReasoningSession

    store, captured, mappers = pub_world
    scope = publication_scope(
        store,
        mappers,
        point=ReadPoint(valid_time=PUB_NOW, info_horizon=REVIEW),
        ontology_release=mappers[1].release_id("v1"),
    )
    data = {captured.revision.revision_id: captured.data}
    with GestaltReadSessionFactory(store).open(scope) as session:
        reasoning = GestaltPointReasoningSession(
            session.reader, GraphOntologyContextProvider(), frozen_reads=data
        ).evaluate(predicate=EMPLOYS)
        native = {(f.fact.subject, f.fact.predicate, f.fact.object) for f in reasoning.inferred}
        assert native
        assert all(predicate == EMPLOYS for _, predicate, _ in native)
        result = retrieve(
            "Acme",
            scope,
            reader=session.reader,
            ontology=GraphOntologyContextProvider(),
            include_inferred=True,
        )
        # Every derived traversal fact is a native inferred fact, and on this
        # corpus the single-step inverse covers the whole native inferred set.
        assert derived_set(result) == {
            ("inverse", subject, predicate, obj) for subject, predicate, obj in native
        }
        leaf_evidence = {
            citation.evidence_id
            for fact in reasoning.inferred
            for leaf in fact.leaves
            for citation in leaf.citations
        }
        assert leaf_evidence
        cited = {citation["evidence_id"] for citation in result["citations"]}
        # The traversal cites the same leaf evidence the native proof used.
        assert leaf_evidence <= cited


# --- indexed retrieval parity over the candidate session's incoming fanout ---

from synirmos.core.budgets import BudgetLedger  # noqa: E402
from synirmos.core.models import Budgets  # noqa: E402
from synirmos.retrieval.indexed import retrieve_indexed  # noqa: E402
from synirmos.storage.hybrid import HybridVectorGraphStore  # noqa: E402
from tests.test_graph_hybrid import HashModel, _indexer  # noqa: E402
from tests.test_graph_hybrid import graph_store as graph_store_fixture  # noqa: E402
from tests.test_retrieval_policy import curated_graph, write  # noqa: E402

graph_store = graph_store_fixture


def _pin(graph, scope, activation):
    return scope.model_copy(
        update={
            "snapshot": GestaltReadSessionFactory(graph).pin(
                point=scope.snapshot.point,
                graph_profile_fingerprint=scope.snapshot.graph_profile_fingerprint,
                ontology_release=activation,
            )
        }
    )


def test_indexed_inverse_traversal_uses_incoming_fanout_and_cites_base(
    graph_store, tmp_path, monkeypatch
):
    pytest.importorskip("lancedb")
    release, mapper, unpinned = curated_graph(graph_store, with_denials=True)
    from synirmos.processing.ontology.registry import OntologyRegistry

    entailment_registry = OntologyRegistry(
        classes=release.classes,
        properties=tuple(
            prop.model_copy(update={"entailment": PropertyEntailment(inverse_of=EMPLOYS)})
            if prop.property_id == WORKS
            else prop
            for prop in release.properties
        )
        + (OntologyProperty(property_id=EMPLOYS, name="employs"),),
        updated_at=release.created_at,
    )
    entailed = entailment_registry.release(
        "v-entail", at=release.created_at, created_by="test", supersedes=release.version
    )
    write(graph_store, entailed, mapper)
    scope = _pin(graph_store, unpinned, mapper.release_id("v-entail"))
    owner = HybridVectorGraphStore(graph_store, tmp_path, _indexer(HashModel()))
    key = owner.build(scope, BudgetLedger(Budgets())).generation_id

    with owner.open_candidates(scope, key, ledger=BudgetLedger(Budgets())) as candidates:
        calls = []
        original_incoming = candidates.incoming

        def counting(target_ids, predicates, *, fanout):
            calls.append((target_ids, predicates))
            return original_incoming(target_ids, predicates, fanout=fanout)

        monkeypatch.setattr(candidates, "incoming", counting)

        off = retrieve_indexed(
            "Ada works Acme", candidates=candidates, ontology=GraphOntologyContextProvider()
        )
        assert off["derived"] == [] and off["inference"]["enabled"] is False
        assert calls == [], "default-off traversal must not open the incoming fanout"
        assert ("ada", WORKS, "acme") in {tuple(t) for t in off["traversed"]}

        on = retrieve_indexed(
            "Ada works Acme",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            include_inferred=True,
        )
        assert calls, "the inverse step must consult the incoming fanout"
        assert ("inverse", "acme", EMPLOYS, "ada") in derived_set(on)
        (entry,) = [d for d in on["derived"] if d["derivation"] == "inverse"]
        assert entry["base_relationship_ids"] == ["works"]
        assert ("ada", WORKS, "acme") in {tuple(t) for t in on["traversed"]}
        # Denied (negative) supports never ground a derived edge.
        assert "hidden" not in derived_sides(on)
        assert ("ada", WORKS, "hidden") not in {tuple(t) for t in on["traversed"]}
        assert on["inference"]["declarations"] == {
            "inverse_of": 1,
            "symmetric": 0,
            "subproperty": 0,
        }
        assert on["citations"], "the observed base edge must be cited"
