"""Offline: reopen a local observation with the ontology it used."""

from datetime import UTC, datetime
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase, Ontology
from synirmos.parsing.structural import enrich_paths


def main(path):
    at = datetime(2026, 1, 1, tzinfo=UTC)
    ontology = Ontology.from_dict({"entities": ["Service"]})
    with KnowledgeBase.open(path, ontology=ontology) as kb:
        kb.ingest(
            ["src/auth.py"],
            parser=enrich_paths,
            source_instance="repo:apollo",
            revision_id="tree:42",
            observed_at=at,
        )
    with KnowledgeBase.open(path) as kb:
        observation = kb.observation("repo:apollo", "tree:42", at=at)
        assert observation.ontology.fingerprint == ontology.fingerprint
        print(
            observation.parser_artifact.implementation, observation.ontology.schema.allowed_classes
        )


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        main(directory)
