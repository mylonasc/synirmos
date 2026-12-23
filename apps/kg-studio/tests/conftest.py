"""Shared fixtures for the studio's focused backend tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from kg_studio.extractor_configs import ExtractorConfigStore
from kg_studio.main import create_app
from kg_studio.store import StudioStore

DOCUMENT_TEXT = """# Alice and Acme

Alice Johnson works for Acme Corporation in Berlin. Alice Johnson leads the Atlas
project. Acme Corporation is based in Berlin and employs Bob Smith. Bob Smith
works for Acme Corporation. The Atlas project is a product measured by Revenue.
"""


@pytest.fixture()
def store() -> Iterator[StudioStore]:
    studio_store = StudioStore(max_documents=5, max_runs=5, max_workers=1)
    try:
        yield studio_store
    finally:
        studio_store.shutdown()


@pytest.fixture()
def extractor_configs(tmp_path: Path) -> ExtractorConfigStore:
    return ExtractorConfigStore(tmp_path / "extractor_configs.json")


@pytest.fixture()
def client(store: StudioStore, extractor_configs: ExtractorConfigStore) -> Iterator[TestClient]:
    app = create_app(store=store, frontend_dist=None, extractor_configs=extractor_configs)
    with TestClient(app) as test_client:
        yield test_client


def generic_config() -> dict:
    """A small explicit schema so tests do not depend on a preset's contents."""

    return {
        "ner_strategy": "heuristic",
        "resolution_strategy": "normalized",
        "classes": [
            {"id": "onto:person", "name": "Person"},
            {"id": "onto:organization", "name": "Organisation"},
            {"id": "onto:location", "name": "Location"},
            {"id": "onto:product", "name": "Product"},
            {"id": "onto:metric", "name": "Metric"},
        ],
        "predicates": [
            {
                "id": "onto:works_for",
                "name": "works for",
                "subject_classes": ["onto:person"],
                "object_classes": ["onto:organization"],
            },
            {
                "id": "onto:located_in",
                "name": "located in",
                "subject_classes": ["onto:organization"],
                "object_classes": ["onto:location"],
            },
            {
                "id": "onto:leads",
                "name": "leads",
                "subject_classes": ["onto:person"],
                "object_classes": ["onto:product"],
            },
            {
                "id": "onto:measured_by",
                "name": "measured by",
                "subject_classes": ["onto:product"],
                "object_classes": ["onto:metric"],
            },
        ],
    }
