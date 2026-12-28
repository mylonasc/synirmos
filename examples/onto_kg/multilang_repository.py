"""Offline: index a multi-language Git repo into a version-addressed knowledge graph."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import pygit2

from synirmos import KnowledgeBase, Ontology
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.models import TimeWindow
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.parsing.git import enrich_git_changes
from synirmos.sources.git import GitHistory
from synirmos.sources.text_document import capture_bytes

AT = datetime(2026, 1, 1, tzinfo=UTC)
SOURCE_ID = "repo:github.com/example/apollo"


def main(root: Path) -> dict[str, object]:
    repo = pygit2.init_repository(str(root / "repo"), bare=True)
    py_v1 = 'class OldGateway:\n    """Legacy gateway."""\n'
    py_v2 = 'class Gateway:\n    """Gateway validates OIDC tokens via Keycloak."""\n'
    ts_client = (
        "/** TypeScript client contract for Gateway. */\n"
        "export interface GatewayApi {\n"
        "    authenticate(token: string): Promise<boolean>;\n"
        "}\n"
    )
    guide = "# Architecture\n\nGateway delegates authentication to [Keycloak](keycloak.md).\n"

    def commit(msg: str, files: dict[str, str], parents: list[pygit2.Oid], offset_s: int):
        index = pygit2.Index()
        for rel, body in files.items():
            index.add(
                pygit2.IndexEntry(rel, repo.create_blob(body.encode()), pygit2.enums.FileMode.BLOB)
            )
        sig = pygit2.Signature("Ada", "ada@example.test", int(AT.timestamp()) + offset_s, 0)
        return repo.create_commit(None, sig, sig, msg, index.write_tree(repo), parents)

    c1 = commit(
        "v1",
        {"src/auth/gateway.py": py_v1, "web/client.ts": ts_client, "docs/guide.md": guide},
        [],
        0,
    )
    c2 = commit(
        "v2",
        {"src/auth/gateway.py": py_v2, "web/client.ts": ts_client, "docs/guide.md": guide},
        [c1],
        60,
    )

    with GitHistory(repo, "https://github.com/example/apollo") as git:
        changes_c2 = list(git.changes(str(c2), parent_sha=str(c1)))
        history = git.select(str(c2), TimeWindow(start=AT, end=AT + timedelta(hours=1)))
        commits = {record.sha: record for record in history.selected_commits}

    def snapshot(sha: str, files: dict[str, str], at: datetime):
        for rel, body in files.items():
            yield capture_bytes(
                body.encode(),
                document=TextDocument(key=SourceKey(source_instance=SOURCE_ID, native_key=rel)),
                media_type="text/markdown" if rel.endswith(".md") else "text/plain",
                native_revision=sha,
                timing=RevisionTiming(
                    valid=ValidInterval(start=at), observed_at=at, info_horizon=at
                ),
            )

    ontology = Ontology.structural()
    with KnowledgeBase.open(root / "knowledge", ontology=ontology) as kb:
        kb.ingest_many(
            snapshot(
                str(c1),
                {"src/auth/gateway.py": py_v1, "web/client.ts": ts_client, "docs/guide.md": guide},
                AT,
            )
        )
        kb.ingest(
            changes_c2,
            parser=partial(enrich_git_changes, commits=commits),
            source_instance=SOURCE_ID,
            revision_id=f"git:{c2}",
            observed_at=AT + timedelta(hours=1),
        )
        kb.ingest_many(
            snapshot(
                str(c2),
                {"src/auth/gateway.py": py_v2, "web/client.ts": ts_client, "docs/guide.md": guide},
                AT + timedelta(hours=1),
            )
        )
        c2_symbols = kb.cypher(
            "MATCH (c:Commit)-[:HAS_CHANGE]->(d:Change)-[:NEW_VERSION]->(v:FileVersion) "
            "MATCH (v)-[:DEFINES]->(s) WHERE c.sha = $sha "
            "RETURN s.name AS name, s.language AS language",
            params={"sha": str(c2)},
        ).records
        all_languages = sorted(
            {
                row["language"]
                for row in kb.cypher(
                    "MATCH (v:FileVersion)-[:DEFINES]->(s) RETURN s.language AS language"
                ).records
            }
        )
        sections = kb.cypher(
            "MATCH (v:FileVersion)-[:OF_FILE]->(f:File) "
            "MATCH (v)-[:CONTAINS]->(s:Section) WHERE f.path = 'docs/guide.md' "
            "RETURN s.heading AS heading"
        ).records
        authors = kb.cypher(
            "MATCH (c:Commit) WHERE c.sha = $sha RETURN c.author AS author",
            params={"sha": str(c2)},
        ).records
    return {
        "c2_symbols": c2_symbols,
        "languages": all_languages,
        "markdown_sections": sections,
        "commit_author": authors[0]["author"],
    }


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp)))
