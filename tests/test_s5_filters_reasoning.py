"""S5 tests: metadata SQL pushdown, seed vs global filters, support isolation, and ontology reasoning."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from gestaltdb.reasoning.engine import DatalogEngine
from gestaltdb.reasoning.model import Fact
from gestaltdb.reasoning.protocols import Evidence

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.reasoning import PointReasoningLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.enrichment import Enricher
from synirmos.parsing.python import enrich_python
from synirmos.parsing.structural import enrich_markdown
from synirmos.retrieval.filters import compile_filter
from synirmos.sources.text_document import capture_text
from synirmos.storage.hybrid import StaleIndexError
from synirmos.storage.reasoning_support import native_limits_for

T1 = datetime(2025, 2, 1, tzinfo=UTC)
T2 = datetime(2025, 6, 15, tzinfo=UTC)
T3 = datetime(2025, 11, 1, tzinfo=UTC)


def _reasoning_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": {
                    "SoftwareComponent": {},
                    "Service": {"parents": "SoftwareComponent"},
                    "AuthGateway": {"parents": "Service"},
                    "Protocol": {},
                },
                "relations": {
                    "DEPENDS_ON": {
                        "domain": "SoftwareComponent",
                        "range": "SoftwareComponent",
                        "transitive": True,
                        "inverse_of": "DEPENDED_ON_BY",
                    },
                    "DEPENDED_ON_BY": {
                        "domain": "SoftwareComponent",
                        "range": "SoftwareComponent",
                    },
                    "CALLS": {
                        "domain": "SoftwareComponent",
                        "range": "SoftwareComponent",
                        "parents": "DEPENDS_ON",
                    },
                    "PEERS_WITH": {
                        "domain": "SoftwareComponent",
                        "range": "SoftwareComponent",
                        "symmetric": True,
                    },
                    "USES_PROTOCOL": {
                        "domain": "SoftwareComponent",
                        "range": "Protocol",
                    },
                    "REACHES_PROTOCOL": {
                        "domain": "SoftwareComponent",
                        "range": "Protocol",
                        "chains": [["DEPENDS_ON", "USES_PROTOCOL"]],
                    },
                },
            }
        ),
    )


def test_filter_compiler_validation_and_sql_pushdown():
    compiled = compile_filter(
        {
            "project": "Apollo",
            "path": {"$prefix": "src/a_b/"},
            "date": {"$gte": "2025-01-01", "$lte": "2025-12-31"},
            "language": ["python", "markdown"],
            "author": {"$exists": True},
            "team": "platform",
        }
    )
    assert compiled.sql_predicate is not None
    assert "array_has(col_project, 'Apollo')" in compiled.sql_predicate
    assert "left(col_path, 8) = 'src/a_b/'" in compiled.sql_predicate
    assert "col_date >= '2025-01-01'" in compiled.sql_predicate
    assert "col_language IN ('python', 'markdown')" in compiled.sql_predicate
    assert "col_author IS NOT NULL" in compiled.sql_predicate
    # Extra field 'team' stays as explicit residual clause, never ignored!
    assert [c.field for c in compiled.residual_clauses] == ["team"]
    assert compiled.matches(
        {
            "project": ["Apollo", "Hermes"],
            "path": "src/a_b/gw.py",
            "date": "2025-06-15",
            "language": "python",
            "author": "Ada",
            "team": "platform",
        }
    )
    assert not compiled.matches(
        {
            "project": ["Apollo"],
            "path": "src/axb/gw.py",  # underscore is literal, not wildcard!
            "date": "2025-06-15",
            "language": "python",
            "author": "Ada",
            "team": "platform",
        }
    )

    # Reject invalid fields, operators, and operand types explicitly (fail closed).
    for bad in (
        {"project; DROP TABLE items": "Apollo"},
        {"": "Apollo"},
        {"project": {"$regex": ".*"}},
        {"project": {}},
        {"language": {"$in": []}},
        {"author": {"$exists": "yes"}},
        {"path": {"$prefix": ""}},
        {"path": {"$prefix": 123}},
        {"date": {"$gte": True}},
        {"project": object()},
    ):
        with pytest.raises(ValueError):
            compile_filter(bad)


def test_rank_before_filter_counterexample_and_pushdown_scans(tmp_path):
    """High-scoring forbidden Hermes docs must never crowd out Apollo at top_k=1."""
    embedder = HashEmbeddings(dimension=32)
    root = tmp_path / "kb"

    def parse_doc(payload: tuple[str, str, str, str, int], out: Enricher) -> None:
        key, project, path, text, priority = payload
        node = out.entity(
            "Service",
            key=key,
            evidence=f"ev:{key}",
            metadata={"name": key, "path": path, "author": "Ada", "priority": priority},
        )
        out.native_passage(
            text,
            owner=node,
            locator=f"loc:{key}",
            metadata={"path": path, "language": "markdown", "priority": priority},
        )

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        # 12 high-BM25 Hermes docs repeating the exact query phrase
        for idx in range(12):
            kb.ingest(
                (
                    f"hermes-{idx:02d}",
                    "Hermes",
                    f"hermes/doc_{idx:02d}.md",
                    "Gateway token validation Gateway token validation Gateway token validation.",
                    idx,
                ),
                parser=parse_doc,
                source_instance="repo:hermes",
                revision_id=f"h:{idx}",
                observed_at=T2,
                metadata={"project": "Hermes", "repository": "hermes-core", "team": "hermes"},
            )
        # 1 lower-term-frequency Apollo doc
        kb.ingest(
            (
                "apollo-gw",
                "Apollo",
                "apollo/auth_v1/gw.md",
                "Gateway performs token validation.",
                10,
            ),
            parser=parse_doc,
            source_instance="repo:apollo",
            revision_id="a:1",
            observed_at=T1,
            metadata={"project": "Apollo", "repository": "apollo-core", "team": "platform"},
        )
        kb.sync_index()

        # SQL pushdown on typed columns: works in lexical, vector, and hybrid with 0 Python scans!
        for mode in ("lexical", "vector", "hybrid"):
            ctx = kb.retrieve(
                "Gateway token validation",
                mode=mode,
                top_k=1,
                hops=0,
                seed_kinds=("chunk",),
                filters={
                    "project": "Apollo",
                    "path": {"$prefix": "apollo/auth_v1/"},
                    "date": {"$gte": "2025-01-01", "$lt": "2025-05-01"},
                },
            )
            assert ctx.status == "complete"
            assert len(ctx.passages) == 1
            assert "Gateway performs token validation." in ctx.passages[0].text
            assert ctx.diagnostics.metadata_scans == 0

        # Extra (non-typed) metadata filter ('team', 'priority') works with explicit scan count.
        extra = kb.retrieve(
            "Gateway token validation",
            mode="lexical",
            top_k=1,
            hops=0,
            seed_kinds=("chunk",),
            filters={"team": "platform", "priority": {"$gte": 10}},
        )
        assert extra.status == "complete"
        assert len(extra.passages) == 1
        assert extra.diagnostics.metadata_scans > 0


def test_seed_filters_cross_language_and_shared_entity_support_isolation(tmp_path):
    """Python seed reaches Apollo docs; shared Keycloak NEVER leaks Hermes citations or edges."""
    embedder = HashEmbeddings(dimension=32)
    ontology = _reasoning_ontology()
    root = tmp_path / "kb"

    def extract_facts(passage, schema, context=None):
        text = passage.text
        entities = []
        relations = []
        if "Gateway" in text and "Keycloak" in text:
            entities.extend(
                [
                    {
                        "key": "svc:gw",
                        "name": "Gateway",
                        "label": "AuthGateway",
                        "quote": "Gateway",
                    },
                    {
                        "key": "svc:kc",
                        "name": "Keycloak",
                        "label": "Service",
                        "quote": "Keycloak",
                    },
                ]
            )
            relations.append(
                {
                    "subject": "svc:gw",
                    "predicate": "DEPENDS_ON",
                    "object": "svc:kc",
                    "quote": "Gateway depends on Keycloak",
                }
            )
        if "Keycloak" in text and "OIDC" in text:
            entities.extend(
                [
                    {
                        "key": "svc:kc",
                        "name": "Keycloak",
                        "label": "Service",
                        "quote": "Keycloak",
                    },
                    {
                        "key": "proto:oidc",
                        "name": "OIDC",
                        "label": "Protocol",
                        "quote": "OIDC",
                    },
                ]
            )
            relations.append(
                {
                    "subject": "svc:kc",
                    "predicate": "USES_PROTOCOL",
                    "object": "proto:oidc",
                    "quote": "Keycloak uses OIDC",
                }
            )
        if "Keycloak" in text and "HermesSecretVault" in text:
            entities.extend(
                [
                    {
                        "key": "svc:kc",
                        "name": "Keycloak",
                        "label": "Service",
                        "quote": "Keycloak",
                    },
                    {
                        "key": "svc:hv",
                        "name": "HermesSecretVault",
                        "label": "Service",
                        "quote": "HermesSecretVault",
                    },
                ]
            )
            relations.append(
                {
                    "subject": "svc:kc",
                    "predicate": "DEPENDS_ON",
                    "object": "svc:hv",
                    "quote": "Keycloak depends on HermesSecretVault",
                }
            )
        return {"entities": entities, "relations": relations}

    py_doc = capture_text(
        'class Gateway:\n    """Gateway depends on Keycloak."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo:apollo", native_key="src/gw.py")),
        timing=RevisionTiming(valid=ValidInterval(start=T1), observed_at=T1, info_horizon=T1),
    )
    md_doc = capture_text(
        "# Auth\n\nKeycloak uses OIDC for federation.\n",
        document=TextDocument(
            key=SourceKey(source_instance="repo:apollo", native_key="docs/auth.md")
        ),
        timing=RevisionTiming(valid=ValidInterval(start=T1), observed_at=T1, info_horizon=T1),
        media_type="text/markdown",
    )
    hermes_doc = capture_text(
        'class SecretSync:\n    """Keycloak depends on HermesSecretVault."""\n',
        document=TextDocument(
            key=SourceKey(source_instance="repo:hermes", native_key="src/hermes.py")
        ),
        timing=RevisionTiming(valid=ValidInterval(start=T2), observed_at=T2, info_horizon=T2),
    )
    pipeline = Pipeline(extractor=extract_facts, context="structural")

    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        kb.ingest(py_doc, parser=enrich_python, pipeline=pipeline, metadata={"project": "Apollo"})
        kb.ingest(md_doc, parser=enrich_markdown, pipeline=pipeline, metadata={"project": "Apollo"})
        kb.ingest(
            hermes_doc, parser=enrich_python, pipeline=pipeline, metadata={"project": "Hermes"}
        )
        kb.sync_index()

        # Python seed in Apollo traverses to Apollo's Markdown-sourced OIDC & derives REACHES_PROTOCOL,
        # while NEVER reaching HermesSecretVault or leaking Hermes citations on shared Keycloak!
        ctx = kb.retrieve(
            "Gateway Keycloak",
            mode="hybrid",
            top_k=3,
            hops=2,
            filters={"project": "Apollo"},
            seed_filters={"language": "python"},
            reasoning=True,
        )
        assert ctx.status == "complete"
        # Seed passages are ONLY python (not markdown!).
        assert ctx.passages
        assert all(p.metadata.get("language") == "python" for p in ctx.passages)
        entity_names = {e.name for e in ctx.entities}
        assert {"Gateway", "Keycloak", "OIDC"}.issubset(entity_names)
        assert "HermesSecretVault" not in entity_names
        # Shared entity Keycloak has ONLY Apollo citations, NEVER Hermes!
        assert all("HermesSecretVault" not in (c.quote or "") for c in ctx.citations)
        assert all("hermes" not in (c.locator or "").casefold() for c in ctx.citations)
        # Scoped inference: REACHES_PROTOCOL(Gateway, OIDC) IS derived,
        # while transitive DEPENDS_ON(Gateway, HermesSecretVault) is NEVER derived!
        assert any(
            inf.derivation == "property_chain" and inf.predicate == "REACHES_PROTOCOL"
            for inf in ctx.inferences
        )
        assert not any(
            "HermesSecretVault" in (e.name for e in ctx.entities if e.id == inf.target_id)
            for inf in ctx.inferences
        )

        # Subclass entity_types expansion: SoftwareComponent includes Service and AuthGateway!
        sub_on = kb.retrieve(
            "Gateway Keycloak",
            mode="hybrid",
            filters={"project": "Apollo"},
            entity_types=["SoftwareComponent"],
            include_subclasses=True,
            relations=["DEPENDS_ON"],
            hops=1,
        )
        assert {"Gateway", "Keycloak"}.issubset({e.name for e in sub_on.entities})
        assert all(r.predicate == "DEPENDS_ON" for r in sub_on.relations)

        sub_off = kb.retrieve(
            "Gateway Keycloak",
            mode="hybrid",
            filters={"project": "Apollo"},
            entity_types=["SoftwareComponent"],
            include_subclasses=False,
            hops=0,
            seed_kinds=("entity",),
        )
        assert sub_off.entities == ()


def test_ontology_reasoning_rules_cycles_limits_withdrawal_and_native_parity(tmp_path):
    """Test subproperty, inverse, symmetric, transitive, chains, cycles, limits, and withdrawal."""
    embedder = HashEmbeddings(dimension=32)
    ontology = _reasoning_ontology()
    root = tmp_path / "kb"

    def parse_core(_: None, out: Enricher) -> None:
        gw = out.entity("AuthGateway", key="gw", evidence="ev:gw", metadata={"name": "Gateway"})
        kc = out.entity("Service", key="kc", evidence="ev:kc", metadata={"name": "Keycloak"})
        oidc = out.entity("Protocol", key="oidc", evidence="ev:oidc", metadata={"name": "OIDC"})
        peer = out.entity("Service", key="peer", evidence="ev:peer", metadata={"name": "EdgeProxy"})
        out.relate(gw, "CALLS", kc, evidence="ev:gw-calls-kc")
        out.relate(gw, "DEPENDS_ON", kc, evidence="ev:gw-dep-kc")
        out.relate(kc, "USES_PROTOCOL", oidc, evidence="ev:kc-oidc")
        out.relate(gw, "PEERS_WITH", peer, evidence="ev:gw-peer")
        out.native_passage("Gateway calls Keycloak.", owner=gw, locator="doc:core")

    def parse_vault(_: None, out: Enricher) -> None:
        kc = out.entity("Service", key="kc", evidence="ev:kc-2", metadata={"name": "Keycloak"})
        vault = out.entity("Service", key="vault", evidence="ev:vault", metadata={"name": "Vault"})
        out.relate(kc, "DEPENDS_ON", vault, evidence="ev:kc-vault")

    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        kb.ingest(None, parser=parse_core, source_instance="arch", revision_id="r1", observed_at=T1)
        kb.ingest(
            None, parser=parse_vault, source_instance="arch", revision_id="r2", observed_at=T2
        )
        kb.sync_index()

        # Compare reasoning OFF vs ON on S0 competency question
        off = kb.retrieve("Gateway Keycloak", mode="hybrid", hops=2, reasoning=False)
        on = kb.retrieve("Gateway Keycloak", mode="hybrid", hops=2, reasoning=True)
        assert off.inferences == ()
        derivations = {inf.derivation for inf in on.inferences}
        # Inverse (DEPENDED_ON_BY), symmetric (PEERS_WITH), transitive (Gateway->Vault), chain (Gateway->OIDC)
        assert {"inverse", "symmetric", "transitive", "property_chain"}.issubset(derivations)
        # Observed DEPENDS_ON(gw, kc) is NOT duplicated as a subproperty inference!
        obs_pairs = {(r.source_id, r.predicate, r.target_id) for r in on.relations}
        for inf in on.inferences:
            assert (inf.source_id, inf.predicate, inf.target_id) not in obs_pairs
            assert inf.base_relationship_ids
            assert inf.citation_ids
        assert "## Inferences" in on.to_markdown()

        # Ordinary Cypher does NOT see inferred edges (never persisted as independent evidence).
        cypher_inferred = kb.cypher("MATCH ()-[r:REACHES_PROTOCOL]->() RETURN r").records
        assert cypher_inferred == []

        # Soundness parity against native GestaltDB DatalogEngine!
        native_preds = ontology.native_predicates()
        rev_pred = {v: k for k, v in native_preds.items()}
        facts = tuple(
            Evidence(Fact(r.source_id, rev_pred[r.predicate], r.target_id), r.id)
            for r in on.relations
            if r.predicate in rev_pred
        )
        native_result = DatalogEngine().evaluate(
            ontology.compiled.native.program,
            facts,
            limits=native_limits_for(PointReasoningLimits()),
        )
        native_triples = {(f.subject, f.predicate, f.object) for f in native_result.facts}
        for inf in on.inferences:
            assert (inf.source_id, rev_pred[inf.predicate], inf.target_id) in native_triples

        # Inverse lookup: searching from Vault with relations=["DEPENDED_ON_BY"] finds Keycloak!
        inv_ctx = kb.retrieve(
            "Vault",
            mode="hybrid",
            relations=["DEPENDED_ON_BY"],
            reasoning=True,
            hops=1,
        )
        assert any(
            inf.derivation == "inverse" and inf.predicate == "DEPENDED_ON_BY"
            for inf in inv_ctx.inferences
        )

        # Work-limit truncation -> explicit gap and status='partial'!
        capped = kb.retrieve(
            "Gateway Keycloak",
            mode="hybrid",
            hops=2,
            reasoning=True,
            max_inferences=1,
        )
        assert len(capped.inferences) == 1
        assert capped.status == "partial"
        assert any("reasoning work limit" in gap for gap in capped.diagnostics.gaps)

        # Withdrawal of last support removes both base edge AND transitive inference!
        kb.withdraw_observation("arch", "r2")
        kb.sync_index()
        after_withdraw = kb.retrieve("Gateway Keycloak", mode="hybrid", hops=2, reasoning=True)
        assert not any(inf.derivation == "transitive" for inf in after_withdraw.inferences)

    # Stale ontology fails closed even with reasoning=True.
    alt_ontology = Ontology.from_dict({"entities": ["Service"]})
    with KnowledgeBase.open(root, ontology=alt_ontology, embeddings=embedder) as kb_alt:
        with pytest.raises(StaleIndexError, match="Ontology changed"):
            kb_alt.retrieve("Gateway", mode="hybrid", reasoning=True)


def test_transitive_cycles_and_subproperty_in_graph_mode(tmp_path):
    """Cycles terminate deterministically; subproperty & reasoning work in zero-embed graph mode."""
    ontology = _reasoning_ontology()
    root = tmp_path / "kb"

    def parse_cycle(_: None, out: Enricher) -> None:
        a = out.entity("Service", key="a", evidence="ev:a", metadata={"name": "SvcA"})
        b = out.entity("Service", key="b", evidence="ev:b", metadata={"name": "SvcB"})
        c = out.entity("Service", key="c", evidence="ev:c", metadata={"name": "SvcC"})
        d = out.entity("Service", key="d", evidence="ev:d", metadata={"name": "SvcD"})
        out.relate(a, "DEPENDS_ON", b, evidence="ev:ab")
        out.relate(b, "DEPENDS_ON", c, evidence="ev:bc")
        out.relate(c, "DEPENDS_ON", a, evidence="ev:ca")  # cycle!
        out.relate(c, "CALLS", d, evidence="ev:cd")  # subproperty of DEPENDS_ON!

    with KnowledgeBase.open(root, ontology=ontology) as kb:
        kb.ingest(None, parser=parse_cycle, source_instance="cyc", revision_id="r1", observed_at=T1)
        ctx = kb.retrieve(
            "SvcA",
            mode="graph",
            relations=["DEPENDS_ON"],
            reasoning=True,
            hops=3,
        )
        assert ctx.status == "complete"
        assert ctx.diagnostics.embed_calls == 0
        # Subproperty CALLS(c, d) derives DEPENDS_ON(c, d)!
        assert any(
            inf.derivation == "subproperty" and inf.predicate == "DEPENDS_ON"
            for inf in ctx.inferences
        )
        # Transitive DEPENDS_ON(a, c) derived without infinite loop!
        assert any(
            inf.derivation == "transitive" and inf.predicate == "DEPENDS_ON"
            for inf in ctx.inferences
        )

    # Validation guards for S5 arguments
    with KnowledgeBase.open(root) as kb_no_onto:
        with pytest.raises(ValueError, match="requires an Ontology"):
            kb_no_onto.retrieve("SvcA", mode="graph", reasoning=True)
        with pytest.raises(ValueError, match="either relations or predicates"):
            kb_no_onto.retrieve(
                "SvcA", mode="graph", relations=["DEPENDS_ON"], predicates=["CALLS"]
            )
