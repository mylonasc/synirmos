"""Replace a local note without erasing provenance or treating re-ingest as approval."""

from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase

from .reference_workloads import ALIAS, CORRECTION


def run(path):
    with KnowledgeBase.open(path) as kb:
        original = kb.ingest_text(ALIAS, key="guide").document
        replacement = kb.replace_text(CORRECTION, key="guide", replacing=original.revision_id)
    with KnowledgeBase.open(path) as kb:
        assert kb.document("guide", at=original.observed_at) == original
        assert (
            kb.replace_text(CORRECTION, key="guide", replacing=original.revision_id) == replacement
        )
        return [row["text"] for row in kb.cypher("MATCH (p:Chunk) RETURN p.text AS text").records]


if __name__ == "__main__":
    with TemporaryDirectory() as path:
        print(*run(path), sep="\n")
