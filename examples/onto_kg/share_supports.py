"""Two observations share one fact; withdrawal keeps the support that remains."""

from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase
from synirmos.enrichment import Enricher

WHEN = datetime.now(UTC) - timedelta(days=2)
DAY = timedelta(days=1)


def _observation(origin: str):
    def build(payload, out: Enricher) -> None:
        service = out.entity("Service", key="gateway", evidence=f"{origin}:service")
        person = out.entity("Person", key="ada", evidence=f"{origin}:person")
        out.relate(person, "WORKS_FOR", service, evidence=f"{origin}:assignment")

    return build


def _supports(kb):
    (row,) = kb.cypher("MATCH (a)-[r:WORKS_FOR]->(b) RETURN size(r.prov_evidence_ids) AS n").records
    return row["n"]


def run(path):
    with KnowledgeBase.open(path) as kb:
        kb.ingest(
            "team A note",
            parser=_observation("team-a"),
            source_instance="people",
            revision_id="team-a-note",
            observed_at=WHEN,
        )
        second = kb.ingest(
            "team B note",
            parser=_observation("team-b"),
            source_instance="people",
            revision_id="team-b-note",
            observed_at=WHEN + DAY,
        )
        shared = _supports(kb)
        kb.withdraw_observation("people", "team-a-note")
        reinforced = _supports(kb)
        kb.withdraw_observation("people", "team-b-note")
        retired = len(kb.cypher("MATCH ()-[r:WORKS_FOR]->() RETURN r.id").records)
        return second.supports.supported, shared, reinforced, retired


if __name__ == "__main__":
    with TemporaryDirectory() as path:
        supported, shared, reinforced, retired = run(path)
        print(f"reused rows: {supported}, shared supports: {shared}")
        print(f"after first withdrawal: {reinforced}, edges left: {retired}")
