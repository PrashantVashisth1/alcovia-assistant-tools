"""Tests for GET /tools schema completeness, input validation, concurrency, and scale."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.store import DataStore


def test_get_tools_returns_all_eight_schemas_and_descriptions(client: TestClient) -> None:
    resp = client.get("/tools")
    assert resp.status_code == 200
    tools = resp.json()["tools"]
    names = {t["name"] for t in tools}
    assert names == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    for tool in tools:
        assert isinstance(tool["description"], str) and len(tool["description"]) > 60
        schema = tool["parameters"]
        assert schema["type"] == "object"
        assert "properties" in schema
        assert schema.get("additionalProperties") is False


def test_malformed_inputs_and_clarifications(client: TestClient) -> None:
    # Unknown tool
    unknown = client.post(
        "/tools/nonexistent_tool",
        json={"caller_id": "ST001", "role": "teen", "args": {}},
    )
    assert unknown.status_code == 404
    assert unknown.json()["ok"] is False
    assert unknown.json()["error"]["code"] == "not_found"

    # Malformed JSON body returns structured invalid_request envelope (not FastAPI detail).
    bad_json = client.post(
        "/tools/list_students",
        content="{not valid json",
        headers={"Content-Type": "application/json"},
    )
    assert bad_json.status_code == 200
    assert bad_json.json()["ok"] is False
    assert bad_json.json()["error"]["code"] == "invalid_request"

    # Ambiguous date-only or natural language datetime in reschedule_session -> needs_clarification.
    for raw_dt in ("2026-12-28", "next Thursday at 5pm", "02/03/2027"):
        r = client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {"session_id": "S005", "new_datetime": raw_dt},
            },
        ).json()
        assert r["ok"] is False and r["error"]["code"] == "needs_clarification"

    # Passing student_id instead of session_id to reschedule_session -> needs_clarification.
    r_sid = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "new_datetime": "2026-12-28T17:30:00+05:30"},
        },
    ).json()
    assert r_sid["ok"] is False and r_sid["error"]["code"] == "needs_clarification"

    # Invalid progress date range / impossible calendar date.
    r_range = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "from": "2026-12-10", "to": "2026-11-01"},
        },
    ).json()
    assert r_range["ok"] is False and r_range["error"]["code"] == "invalid_request"

    r_cal = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "from": "2026-02-30"},
        },
    ).json()
    assert r_cal["ok"] is False and r_cal["error"]["code"] == "invalid_request"

    # Ambiguous slash date input in get_progress -> needs_clarification.
    r_slash = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "from": "07/12/2026"},
        },
    ).json()
    assert r_slash["ok"] is False and r_slash["error"]["code"] == "needs_clarification"


def test_concurrent_reschedule_conflict_prevents_double_booking(
    isolated_store: DataStore,
) -> None:
    """Two different sessions sharing mentor M03 racing for the exact same slot: strictly 1 wins."""
    app = create_app(store=isolated_store)
    target = "2026-12-28T19:00:00+05:30"

    def attempt(caller_id: str, session_id: str) -> bool:
        with TestClient(app) as c:
            res = c.post(
                "/tools/reschedule_session",
                json={
                    "caller_id": caller_id,
                    "role": "teen",
                    "args": {"session_id": session_id, "new_datetime": target},
                },
            ).json()
            return bool(res["ok"])

    # Both S016 (ST001) and S036 (ST006) have mentor M03 (Aditya Rao).
    tasks = [("ST001", "S016"), ("ST006", "S036")] * 4
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda pair: attempt(*pair), tasks))

    assert results.count(True) == 1
    assert results.count(False) == len(tasks) - 1


def test_scale_with_thousands_of_records(tmp_path: Path) -> None:
    """A larger data set still scopes results to the requested student and ranks the right FAQ."""
    seed_dir = tmp_path / "data"
    seed_dir.mkdir()

    # Copy base small files and generate large synthetic records.
    orig_dir = Path(__file__).resolve().parent.parent / "data"
    for name in ("meta.json", "coaches.json", "parents.json", "students.json", "roadmaps.json"):
        (seed_dir / name).write_text((orig_dir / name).read_text(encoding="utf-8"), encoding="utf-8")

    sessions = [
        {
            "session_id": f"SX{i:04d}",
            "student_id": f"ST{(i % 14) + 1:03d}",
            "mentor_id": f"M0{(i % 5) + 1}",
            "mentor_name": "Karan Oberoi",
            "type": "mentor_1on1",
            "start": f"2026-11-{(i % 28) + 1:02d}T16:00:00+05:30",
            "duration_min": 45,
            "status": "completed",
            "internal_note": "Note",
            "summary_for_family": "Summary",
        }
        for i in range(3000)
    ]
    (seed_dir / "sessions.json").write_text(json.dumps(sessions), encoding="utf-8")

    logs = [
        {
            "log_id": f"LX{i:04d}",
            "student_id": f"ST{(i % 14) + 1:03d}",
            "date": f"2026-11-{(i % 28) + 1:02d}",
            "text": f"Progress update #{i}",
            "logged_by": "C01",
        }
        for i in range(3000)
    ]
    (seed_dir / "progress_logs.json").write_text(json.dumps(logs), encoding="utf-8")

    faqs = json.loads((orig_dir / "faqs.json").read_text(encoding="utf-8"))
    for i in range(2000):
        faqs.append(
            {
                "faq_id": f"FX{i:04d}",
                "question": f"Synthetic operational question number {i}?",
                "answer": f"Synthetic answer detail for entry {i}.",
                "category": "general",
                "updated_at": "2026-01-01",
                "audience": "all",
            }
        )
    (seed_dir / "faqs.json").write_text(json.dumps(faqs), encoding="utf-8")

    large_store = DataStore(data_dir=seed_dir, actions_log_path=tmp_path / "actions_log.jsonl")
    app = create_app(store=large_store)
    with TestClient(app) as c:
        r1 = c.post(
            "/tools/list_sessions",
            json={"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST001"}},
        )
        r2 = c.post(
            "/tools/get_progress",
            json={"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST001"}},
        )
        r3 = c.post(
            "/tools/search_faqs",
            json={"caller_id": "ST001", "role": "teen", "args": {"query": "how long is a mentor session"}},
        )
        assert r1.json()["ok"] and r2.json()["ok"] and r3.json()["ok"]
        assert r3.json()["data"]["results"][0]["faq_id"] == "F004"
        for records in (r1.json()["data"]["sessions"], r2.json()["data"]["entries"]):
            assert len(records) == len(range(0, 3000, 14))
            assert all(row["student_id"] == "ST001" for row in records)
