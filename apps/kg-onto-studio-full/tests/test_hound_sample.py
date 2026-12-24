"""The pinned Baskerville sample captures as 15 byte-verified chapter sources."""

import hashlib

from kg_onto_studio_full import demo
from kg_onto_studio_full.main import create_app
from kg_onto_studio_full.workspace import CATALOG_LIMITS, TEXT_LIMIT

from synirmos.core.extraction import ExtractionSubject

EXPECTED_CHUNKS = {
    1: 16,
    2: 33,
    3: 20,
    4: 29,
    5: 22,
    6: 25,
    7: 35,
    8: 23,
    9: 47,
    10: 23,
    11: 35,
    12: 32,
    13: 22,
    14: 33,
    15: 35,
}


def client(root):
    from fastapi.testclient import TestClient

    return TestClient(create_app(root, env={}), base_url="http://localhost")


def post(c, path, body=None):
    response = c.post(path, json={} if body is None else body)
    assert response.status_code in (200, 201), response.text
    return response.json()


def test_novel_asset_is_pinned_and_splits_into_15_markdown_chapters():
    raw = demo.HOUND.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == demo.HOUND_SHA256
    chapters = demo.hound_chapters()
    assert [key for key, _, _ in chapters] == [f"hound-{n}" for n in range(1, 16)]
    assert all(len(text.encode("utf-8")) <= TEXT_LIMIT for _, _, text in chapters)
    assert chapters[0][1].endswith("Chapter 1: Mr. Sherlock Holmes")
    assert max(len(text.encode("utf-8")) for _, _, text in chapters) < 40_000


def test_digest_guard_rejects_a_swapped_asset(tmp_path, monkeypatch):
    copied = tmp_path / "hound.txt"
    copied.write_bytes(demo.HOUND.read_bytes().replace(b"Holmes", b"Home"))
    monkeypatch.setattr(demo, "HOUND", copied)
    try:
        demo.hound_chapters()
    except ValueError as error:
        assert "SHA-256" in str(error)
    else:  # pragma: no cover - the guard must fire
        raise AssertionError("expected a digest mismatch")


def test_hound_sample_captures_all_chapters_once(tmp_path):
    with client(tmp_path) as c:
        result = post(c, "/api/samples/hound")
        chapters = result["chapters"]
        assert result["title"] == demo.HOUND_TITLE
        assert len(chapters) == 15
        assert sum(chapter["chunk_count"] for chapter in chapters) == 430
        assert len(c.post("/api/samples/hound", json={}).content) < 10_000
        for chapter, (_, title, text) in zip(chapters, demo.hound_chapters(), strict=True):
            number = int(chapter["title"].split("Chapter ")[1].split(":")[0])
            assert chapter == {
                "id": chapter["id"],
                "title": title,
                "chunk_count": EXPECTED_CHUNKS[number],
            }
            response = c.get(f"/api/sources/{chapter['id']}")
            assert response.status_code == 200, response.text
            chapter = response.json()
            assert chapter["text"] == text
            assert len(chapter["chunks"]) == EXPECTED_CHUNKS[number]
            assert chapter["media_type"] == "text/markdown"
            assert chapter["sample"] == f"hound-{number}"
            for chunk in chapter["chunks"]:
                ExtractionSubject.model_validate(chunk).verify(text.encode("utf-8"))
        replay = post(c, "/api/samples/hound")
        assert [chapter["id"] for chapter in replay["chapters"]] == [
            chapter["id"] for chapter in chapters
        ]
        assert len(c.get("/api/state").json()["sources"]) == 15
        post(c, "/api/ontology", c.get("/api/state").json()["template"])
        refused = c.post("/api/proposals", json={"source_id": chapters[0]["id"], "engine": "jere"})
        assert refused.status_code == 400
        assert "fictional demo samples" in refused.json()["detail"]


def test_proposal_budget_covers_full_novel_staging():
    assert CATALOG_LIMITS["proposal"] >= 430
