"""Contract tests replaying every example in data/sample_calls.json."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from app.config import DATA_DIR


def test_sample_calls_match_expected_responses(client: TestClient) -> None:
    """Every example call in sample_calls.json must match the expected response shape & values."""
    samples: list[dict[str, Any]] = json.loads(
        (DATA_DIR / "sample_calls.json").read_text(encoding="utf-8")
    )

    for sample in samples:
        tool = sample["tool"]
        resp = client.post(f"/tools/{tool}", json=sample["request"])
        assert resp.status_code == 200, f"{tool} returned HTTP {resp.status_code}"
        body = resp.json()

        if tool == "search_faqs":
            # Assignment note: top entry must match expected first entry.
            assert body["ok"] is True
            assert body["data"]["results"][0] == sample["response"]["data"]["results"][0]
        else:
            assert body == sample["response"], f"Mismatch for {tool}: {body}"
