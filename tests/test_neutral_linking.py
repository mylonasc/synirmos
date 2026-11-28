"""General link values have no repository identity, vocabulary or adapter dependency."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.processing.linking import AbstainedLink, LinkRecord, score_links


def test_document_links_roundtrip_arbitrary_predicates_and_preserve_analysis():
    link = LinkRecord(
        link_id="link:1",
        source_id="document:1",
        target_id="entity:2",
        relation="https://example.test/ontology/supports",
        info_horizon=datetime.now(UTC),
    )
    assert LinkRecord.model_validate_json(link.model_dump_json()) == link
    assert link.to_result().value["relation"] == link.relation
    assert link.to_result().subject_id == "document:1"
    abstained = AbstainedLink(
        source_id=link.source_id,
        target_id=link.target_id,
        relation=link.relation,
        score=0.1,
        reason="insufficient support",
    )
    assert AbstainedLink.model_validate_json(abstained.model_dump_json()) == abstained
    triples = [(link.source_id, link.relation, link.target_id)]
    assert score_links(triples, triples)["f1"] == 1.0
    assert score_links([("document:1", "other:predicate", "entity:2")], triples)["f1"] == 0.0


@pytest.mark.parametrize(
    "changes", [{"relation": " "}, {"confidence": 1.1}, {"info_horizon": datetime(2026, 1, 1)}]
)
def test_link_values_reject_invalid_fields(changes):
    fields = dict(
        link_id="link:1",
        source_id="document:1",
        target_id="entity:2",
        relation="ontology:supports",
        info_horizon=datetime.now(UTC),
    )
    with pytest.raises(ValueError):
        LinkRecord(**(fields | changes))


def test_neutral_linking_import_does_not_load_repository_or_storage_adapters():
    code = """
import sys
from synirmos.processing.linking import LinkRecord, score_links
for name in sys.modules:
    assert not name.startswith(("synirmos.sources", "synirmos.storage", "synirmos.processing.repository", "synirmos.processing.labeling", "pygit2", "gestaltdb")), name
"""
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(root / "src"))
    subprocess.run([sys.executable, "-c", code], cwd=root, env=env, check=True)
