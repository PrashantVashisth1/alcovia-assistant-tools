"""Shared pytest fixtures providing isolated DataStore and FastAPI TestClient instances."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import DATA_DIR
from app.main import create_app
from app.store import DataStore


@pytest.fixture()
def isolated_store(tmp_path: Path) -> DataStore:
    """Create a fresh DataStore using real seed data and an isolated actions_log.jsonl."""
    log_path = tmp_path / "actions_log.jsonl"
    return DataStore(data_dir=DATA_DIR, actions_log_path=log_path)


@pytest.fixture()
def client(isolated_store: DataStore) -> Iterator[TestClient]:
    """Return a FastAPI TestClient with clean state per test."""
    app = create_app(store=isolated_store)
    with TestClient(app) as test_client:
        yield test_client
