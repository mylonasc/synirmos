"""Multi-language, version-addressed repo indexing and unified structural ontology tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pygit2
import pytest
from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.engine import DatalogEngine, ReasoningLimits
from gestaltdb.reasoning.model import Fact

from synirmos import KnowledgeBase, Ontology
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import DocumentLimitError, DocumentLimits, TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import Enricher, LanguageEnricher, ParserRegistry, parse_enriched
from synirmos.parsing.git import enrich_git_changes
from synirmos.parsing.ontology import (
    class_id_for_native,
    emit_file_version,
    git_blob_oid,
    native_class_label,
    native_predicate_label,
    predicate_id_for_native,
)
from synirmos.parsing.typescript import enrich_typescript
from synirmos.sources.git import GitHistory
from synirmos.sources.text_document import capture_bytes, capture_text

AT = datetime(2026, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def _capture(
    text: str,
    path: str,
    *,
    source_instance: str = "repo:apollo",
    media_type: str = "text/plain",
    native_revision: str | None = None,
    at: datetime = AT,
):
    return capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance=source_instance, native_key=path)),
        media_type=media_type,
        native_revision=native_revision,
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )


# ---------------------------------------------------------------------------
# 1. Unified structural ontology & canonical native label mapping
# ---------------------------------------------------------------------------


def test_structural_ontology_composes_with_domain_and_unifies_onto_ids():
    combined = Ontology.compose(
        Ontology.structural("document"),
        Ontology.structural("code"),
        Ontology.structural("git"),
    )
    assert combined.fingerprint == Ontology.structural().fingerprint

    domain = Ontology.from_dict(
        {
            "entities": {"Service": {}, "Team": {}},
            "relations": {"OWNED_BY": {"domain": "Service", "range": "Team"}},
        }
    )
    full = Ontology.compose(Ontology.structural(), domain)
    labels = full.native_labels()
    predicates = full.native_predicates()
    assert labels["onto:file_version"] == "FileVersion"
    assert labels["onto:code_symbol"] == "CodeSymbol"
    assert labels["onto:service"] == "Service"
    assert predicates["onto:defines"] == "DEFINES"
    assert predicates["onto:owned_by"] == "OWNED_BY"
    assert class_id_for_native("FileVersion") == "onto:file_version"
    assert class_id_for_native("onto:file_version") == "onto:file_version"
    assert predicate_id_for_native("OF_FILE") == "onto:of_file"
    assert predicate_id_for_native("onto:of_file") == "onto:of_file"

    # Enricher accepts both native names and canonical onto: IDs with identical entity/edge IDs.
    def emit_native(_src, out: Enricher) -> None:
        svc = out.entity("Service", key="gw", evidence="ev:1")
        team = out.entity("Team", key="core", evidence="ev:2")
        out.relate(svc, "OWNED_BY", team, evidence="ev:3")

    def emit_onto(_src, out: Enricher) -> None:
        svc = out.entity("onto:service", key="gw", evidence="ev:1")
        team = out.entity("onto:team", key="core", evidence="ev:2")
        out.relate(svc, "onto:owned_by", team, evidence="ev:3")

    assert parse_enriched("x", emit_native, source_instance="s", revision_id="r") == parse_enriched(
        "x", emit_onto, source_instance="s", revision_id="r"
    )

    with pytest.raises(ValueError, match="Unknown structural"):
        Ontology.structural("unknown")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Conflicting"):
        Ontology.compose(
            Ontology.from_dict({"entities": {"Service": {"definition": "A"}}}),
            Ontology.from_dict({"entities": {"Service": {"definition": "B"}}}),
        )
    with pytest.raises(ValueError, match="at least one"):
        Ontology.compose()
    with pytest.raises(TypeError, match="Ontology instances"):
        Ontology.compose(domain, {})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        native_class_label("NotOnto")
    with pytest.raises(ValueError):
        native_predicate_label("NotOnto")


# ---------------------------------------------------------------------------
# 2. TypeScript / JavaScript enricher contract
# ---------------------------------------------------------------------------


TS_SAMPLE = (
    "\ufeffimport DefaultClient, { AuthToken, AuthToken as TokenAlias } from './tokens';\r\n"
    "import * as crypto from 'node:crypto';\r\n"
    "import type { Claims } from './claims';\r\n"
    "/** Token validation contract for π gateway. */\r\n"
    "export interface TokenValidator {\r\n"
    "    /** Verify signed token. */\r\n"
    "    verify(token: AuthToken): boolean;\r\n"
    "}\r\n"
    "export type AuthResult = { ok: boolean; claims: Claims };\r\n"
    "/** Edge gateway client. */\r\n"
    "export class GatewayClient {\r\n"
    "    /** Authenticate caller against Keycloak. */\r\n"
    "    public async authenticate(raw: string): Promise<AuthResult> {\r\n"
    '        if (raw === "{ignored}") { return { ok: false, claims: {} as Claims }; }\r\n'
    "        return { ok: true, claims: {} as Claims };\r\n"
    "    }\r\n"
    "}\r\n"
    "export async function createClient(): Promise<GatewayClient> {\r\n"
    "    return new GatewayClient();\r\n"
    "}\r\n"
    'throw new Error("Indexed TypeScript must never execute!");\r\n'
)


def test_typescript_enricher_emits_versioned_symbols_jsdocs_and_qualified_imports():
    source = _capture(TS_SAMPLE, "web/client.ts", media_type="text/typescript")
    batch = parse_enriched(source, enrich_typescript)
    assert not batch.diagnostics
    nodes = {e.id: e for e in batch.entities}

    # FileVersion -> OF_FILE -> File with exact git blob OID
    versions = [e for e in batch.entities if e.label == "FileVersion"]
    assert len(versions) == 1
    assert versions[0].metadata.to_dict() == {
        "path": "web/client.ts",
        "blob_oid": git_blob_oid(source.data),
    }

    defined = [
        (nodes[r.source].label, nodes[r.target].label, nodes[r.target].metadata.to_dict()["name"])
        for r in batch.relations
        if r.predicate == "DEFINES"
    ]
    assert defined == [
        ("FileVersion", "Interface", "TokenValidator"),
        ("Interface", "Method", "verify"),
        ("FileVersion", "TypeAlias", "AuthResult"),
        ("FileVersion", "Class", "GatewayClient"),
        ("Class", "Method", "authenticate"),
        ("FileVersion", "Function", "createClient"),
    ]
    assert all(
        nodes[r.target].metadata.to_dict()["language"] == "typescript"
        for r in batch.relations
        if r.predicate == "DEFINES"
    )

    # Exact UTF-8 byte spans for JSDoc passages (preserving BOM + CRLF + π)
    quotes = {
        nodes[p.owner].metadata.to_dict()["qualname"]: p.span.extract(source.data).decode("utf-8")
        for p in batch.passages
    }
    assert quotes["TokenValidator"] == "/** Token validation contract for π gateway. */"
    assert quotes["TokenValidator.verify"] == "/** Verify signed token. */"
    assert quotes["GatewayClient.authenticate"] == "/** Authenticate caller against Keycloak. */"

    # Multi-alias import (`AuthToken` and `AuthToken as TokenAlias`) stays distinct via edge key!
    imports = [r for r in batch.relations if r.predicate == "IMPORTS"]
    assert len(imports) == 5
    token_imports = [
        r for r in imports if nodes[r.target].metadata.to_dict()["name"] == "AuthToken"
    ]
    assert len(token_imports) == 2
    assert {r.metadata.to_dict()["alias"] for r in token_imports} == {None, "TokenAlias"}
    assert token_imports[0].key != token_imports[1].key

    # JavaScript language detection on .js files
    js_src = _capture("export function ping() { return 1; }\n", "web/ping.js")
    js_batch = parse_enriched(js_src, enrich_typescript)
    fn = next(e for e in js_batch.entities if e.label == "Function")
    assert fn.metadata.to_dict()["language"] == "javascript"

    # Syntax error produces explicit diagnostic without crashing
    bad = parse_enriched(_capture("class Broken {", "web/broken.ts"), enrich_typescript)
    assert bad.diagnostics == ("typescript-syntax",)
    assert [r.predicate for r in bad.relations] == ["OF_FILE"]

    # Oversized source rejected explicitly by enrich_typescript even if capture allows >2 MiB
    huge = capture_bytes(
        b"a" * (2 * 1024 * 1024 + 1),
        document=TextDocument(key=SourceKey(source_instance="repo", native_key="big.ts")),
        limits=DocumentLimits(max_content_bytes=3 * 1024 * 1024),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    with pytest.raises(DocumentLimitError):
        parse_enriched(huge, enrich_typescript)


# ---------------------------------------------------------------------------
# 3. Language- & source-agnostic ParserRegistry extensibility
# ---------------------------------------------------------------------------


def test_parser_registry_dispatches_and_accepts_custom_language_plugins():
    registry = ParserRegistry.default()
    assert registry.resolve(_capture("x = 1", "a.py")).name == "python"
    assert registry.resolve(_capture("export type X = number;", "a.ts")).name == "typescript"
    assert registry.resolve(_capture("export function f() {}", "a.js")).name == "javascript"
    assert (
        registry.resolve(_capture("# Hi\n", "a.md", media_type="text/markdown")).name == "markdown"
    )
    assert registry.resolve(_capture("binary", "logo.bin")) is None

    # Register a new language (.sql) with zero changes to storage, Git, or core!
    def enrich_sql(source, out: Enricher) -> None:
        path = source.revision.document.key.native_key
        _, version = emit_file_version(out, path, git_blob_oid(source.data))
        table = out.entity(
            "Class",
            key=f"{path}:users",
            evidence="sql:users",
            metadata={"language": "sql", "name": "users", "qualname": "users"},
        )
        out.relate(version, "DEFINES", table, evidence="sql:users")

    extended = registry.register(
        LanguageEnricher(
            name="sql",
            language="sql",
            parser=enrich_sql,
            extensions=(".sql",),
            ontology_pack="code",
        )
    )
    sql_cap = _capture("CREATE TABLE users (id INT);", "db/schema.sql")
    assert registry.parse(sql_cap) is None
    sql_batch = extended.parse(sql_cap)
    assert sql_batch is not None
    assert any(e.metadata.to_dict().get("language") == "sql" for e in sql_batch.entities)

    with pytest.raises(ValueError, match="already registered"):
        registry.register(
            LanguageEnricher(name="py2", language="python", parser=enrich_sql, extensions=(".py",))
        )


# ---------------------------------------------------------------------------
# 4. Multi-language, version-addressed repo-level indexing proof
# ---------------------------------------------------------------------------


def _build_multilang_repo(repo_dir: Path) -> dict:
    repo = pygit2.init_repository(str(repo_dir), bare=True)
    py_v1 = (
        "class OldGateway:\n"
        '    """Legacy gateway before OIDC migration."""\n'
        "    def check(self):\n"
        "        return True\n"
    )
    py_v2 = (
        "import os as os_a, os as os_b\n"
        "class Gateway:\n"
        '    """Gateway validates OIDC tokens via Keycloak."""\n'
        "    async def authenticate(self):\n"
        "        return os_a is os_b\n"
    )
    ts_v1 = (
        "import { Token, Token as LocalToken } from './auth';\n"
        "/** Client contract for Gateway. */\n"
        "export interface GatewayApi {\n"
        "    call(t: Token): Promise<boolean>;\n"
        "}\n"
        "export class GatewayClient {\n"
        "    async send(t: LocalToken) { return Boolean(t); }\n"
        "}\n"
    )
    md_doc = "# Architecture\n\nGateway integrates with [Keycloak](keycloak.md).\n"

    def commit(msg: str, files: dict[str, bytes], parents: list[pygit2.Oid], offset_s: int):
        index = pygit2.Index()
        for path, content in files.items():
            blob = repo.create_blob(content)
            index.add(pygit2.IndexEntry(path, blob, pygit2.enums.FileMode.BLOB))
        sig = pygit2.Signature("Ada", "ada@example.test", int(AT.timestamp()) + offset_s, 0)
        return repo.create_commit(None, sig, sig, msg, index.write_tree(repo), parents)

    c1 = commit(
        "initial multi-language repo",
        {
            "src/auth/login.py": py_v1.encode(),
            "web/client.ts": ts_v1.encode(),
            "docs/guide.md": md_doc.encode(),
            "assets/logo.bin": b"\x89PNG\r\n",
        },
        [],
        0,
    )
    # Commit 2 renames login.py -> gateway.py without changing bytes.
    c2 = commit(
        "rename login to gateway",
        {
            "src/auth/gateway.py": py_v1.encode(),
            "web/client.ts": ts_v1.encode(),
            "docs/guide.md": md_doc.encode(),
            "assets/logo.bin": b"\x89PNG\r\n",
        },
        [c1],
        60,
    )
    # Commit 3 edits gateway.py (OldGateway -> Gateway), leaves guide.md untouched.
    c3 = commit(
        "upgrade gateway to OIDC",
        {
            "src/auth/gateway.py": py_v2.encode(),
            "web/client.ts": ts_v1.encode(),
            "docs/guide.md": md_doc.encode(),
            "assets/logo.bin": b"\x89PNG\r\n",
        },
        [c2],
        120,
    )
    with GitHistory(repo, "https://github.com/example/apollo") as git:
        return {
            "repo": repo,
            "c1": str(c1),
            "c2": str(c2),
            "c3": str(c3),
            "changes_c2": list(git.changes(str(c2), parent_sha=str(c1))),
            "changes_c3": list(git.changes(str(c3), parent_sha=str(c2))),
            "blobs": {
                "c2": {
                    "src/auth/gateway.py": py_v1.encode(),
                    "web/client.ts": ts_v1.encode(),
                    "docs/guide.md": md_doc.encode(),
                    "assets/logo.bin": b"\x89PNG\r\n",
                },
                "c3": {
                    "src/auth/gateway.py": py_v2.encode(),
                    "web/client.ts": ts_v1.encode(),
                    "docs/guide.md": md_doc.encode(),
                    "assets/logo.bin": b"\x89PNG\r\n",
                },
            },
        }


def _captures_for_commit(source_instance: str, sha: str, blobs: dict[str, bytes], at: datetime):
    for path, raw in blobs.items():
        media_type = "text/markdown" if path.endswith(".md") else "text/plain"
        yield capture_bytes(
            raw,
            document=TextDocument(key=SourceKey(source_instance=source_instance, native_key=path)),
            media_type=media_type,
            native_revision=sha,
            timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
        )


def test_multilang_version_addressed_repo_indexing_and_ontology_reasoning(tmp_path):
    fixture = _build_multilang_repo(tmp_path / "repo")
    source_id = "repo:github.com/example/apollo"
    ontology = Ontology.structural()

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        # Ingest Commit 2 diff + multi-language snapshot
        kb.ingest(
            fixture["changes_c2"],
            parser=enrich_git_changes,
            source_instance=source_id,
            revision_id=f"git:{fixture['c2']}",
            observed_at=AT,
        )
        rep_c2 = kb.ingest_many(
            _captures_for_commit(source_id, fixture["c2"], fixture["blobs"]["c2"], AT)
        )
        assert rep_c2.observations == 3  # .py, .ts, .md matched
        assert rep_c2.skipped == 1  # assets/logo.bin cleanly skipped

        # Ingest Commit 3 diff + multi-language snapshot
        kb.ingest(
            fixture["changes_c3"],
            parser=enrich_git_changes,
            source_instance=source_id,
            revision_id=f"git:{fixture['c3']}",
            observed_at=AT + DAY,
        )
        rep_c3 = kb.ingest_many(
            _captures_for_commit(source_id, fixture["c3"], fixture["blobs"]["c3"], AT + DAY)
        )
        assert rep_c3.observations == 3
        assert rep_c3.skipped == 1
        # Unchanged files (web/client.ts, docs/guide.md) reuse their FileVersion + symbol rows!
        assert rep_c3.supports.supported > 0

        # 1. Version isolation across commits: c2 sees OldGateway, c3 sees Gateway!
        def commit_symbols(sha: str):
            return kb.cypher(
                "MATCH (c:Commit)-[:HAS_CHANGE]->(d:Change)-[:NEW_VERSION]->(v:FileVersion)"
                "-[:OF_FILE]->(f:File) "
                "MATCH (v)-[:DEFINES]->(s) "
                "WHERE c.sha = $sha "
                "RETURN f.path AS path, s.name AS name, s.language AS lang",
                params={"sha": sha},
            ).records

        assert commit_symbols(fixture["c2"]) == [
            {"path": "src/auth/gateway.py", "name": "OldGateway", "lang": "python"}
        ]
        assert commit_symbols(fixture["c3"]) == [
            {"path": "src/auth/gateway.py", "name": "Gateway", "lang": "python"}
        ]

        # 2. Markdown joins the exact same FileVersion -> File model (1 Section across c2 & c3)!
        md_sections = kb.cypher(
            "MATCH (v:FileVersion)-[:OF_FILE]->(f:File) "
            "MATCH (v)-[:CONTAINS]->(s:Section) "
            "WHERE f.path = 'docs/guide.md' "
            "RETURN s.heading AS heading, s.language AS lang"
        ).records
        assert md_sections == [{"heading": "Architecture", "lang": "markdown"}]
        md_chunks = kb.cypher(
            "MATCH (v:FileVersion)-[:CONTAINS]->(s:Section) "
            "MATCH (p:Chunk)-[:PART_OF]->(s) "
            "WHERE v.path = 'docs/guide.md' "
            "RETURN p.text AS text"
        ).records
        # Distinct observation passages preserve per-commit occurrence provenance while sharing 1 Section.
        assert len(md_chunks) == 2
        assert all("Gateway integrates with" in row["text"] for row in md_chunks)

        # 3. Unchanged TypeScript file has ONE FileVersion across c2 and c3 (deduplicated!).
        ts_versions = kb.cypher(
            "MATCH (v:FileVersion)-[:OF_FILE]->(f:File) WHERE f.path = 'web/client.ts' RETURN v.id"
        ).records
        assert len(ts_versions) == 1

        # 4. Unified ontology Datalog reasoning classifies Python + TypeScript symbols under CodeSymbol!
        symbol_rows = kb.cypher(
            "MATCH (v:FileVersion)-[:DEFINES]->(s) "
            "RETURN s.id AS id, labels(s) AS labels, s.name AS name, s.language AS lang"
        ).records
        facts = [
            Fact(row["id"], TYPE_PREDICATE, class_id_for_native(row["labels"][0]))
            for row in symbol_rows
        ]
        inferred = DatalogEngine().evaluate(
            ontology.compiled.native.program, facts, limits=ReasoningLimits()
        )
        code_symbols = {
            fact.subject
            for fact in inferred.facts
            if fact.predicate == TYPE_PREDICATE and fact.object == "onto:code_symbol"
        }
        assert code_symbols == {row["id"] for row in symbol_rows}
        assert {row["lang"] for row in symbol_rows} == {"python", "typescript"}

        # 5. Bounded max_observations guard refuses excessive streams cleanly.
        with pytest.raises(ValueError, match="max_observations"):
            kb.ingest_many(
                _captures_for_commit(source_id, fixture["c3"], fixture["blobs"]["c3"], AT + DAY),
                max_observations=2,
            )
