"""Offline S7 walkthrough: incremental GestaltDB/LanceDB sync and reopen without a job queue."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase
from synirmos.embeddings.hash import HashEmbeddings


def main(root: Path) -> dict:
    kb_path = root / "knowledge"
    embedder = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(kb_path, embeddings=embedder) as kb:
        for idx in range(5):
            kb.ingest_text(f"Service {idx} handles telemetry stream {idx}.", key=f"svc-{idx}")
        kb.sync_index()
        initial_sync = kb.last_sync

        doc0 = kb.document("svc-0")
        assert doc0 is not None
        report = kb.replace_text(
            "Service 0 now validates OIDC tokens via Keycloak.",
            key="svc-0",
            replacing=doc0.revision_id,
        )
        if not report.index_ready:
            kb.sync_index()
        incremental_sync = kb.last_sync

    with KnowledgeBase.open(kb_path, embeddings=embedder) as reopened:
        ctx = reopened.retrieve("OIDC tokens Keycloak", mode="hybrid", top_k=2, hops=0)
        return {
            "initial_mode": initial_sync.mode if initial_sync else None,
            "initial_embedded": initial_sync.embedded_items if initial_sync else 0,
            "incremental_mode": incremental_sync.mode if incremental_sync else None,
            "incremental_reused": incremental_sync.reused_vectors if incremental_sync else 0,
            "incremental_embedded": incremental_sync.embedded_items if incremental_sync else 0,
            "reopened_ready": reopened.index_ready,
            "top_passage": ctx.passages[0].text if ctx.passages else "",
        }


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp)))
