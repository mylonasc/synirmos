"""Capture, reopen and inspect a local note without approving it or running a model."""

from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase


def main(path):
    with KnowledgeBase.open(path) as kb:
        report = kb.ingest_text("Gateway depends on Keycloak.", key="guide")
    with KnowledgeBase.open(path) as kb:
        assert kb.document("guide") == report.document
    print(report.document.approval.value, report.chunks, report.document.revision_id)


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        main(root)
