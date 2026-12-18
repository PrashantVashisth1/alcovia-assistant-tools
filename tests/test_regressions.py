"""Requests that must fail safely, and sequences spanning more than one caller."""

import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.store import DataStore


def post(client, tool, args, caller="P014", role="parent"):
    return client.post(
        f"/tools/{tool}", json={"caller_id": caller, "role": role, "args": args}
    )


def move(client, when, session="S005", caller="P014", role="parent"):
    return post(client, "reschedule_session", {
        "session_id": session, "new_datetime": when,
    }, caller, role)


def upcoming(client, student="ST014"):
    response = post(client, "list_sessions", {
        "student_id": student, "status": "upcoming",
    }, student, "teen")
    return response.json()["data"]


@pytest.mark.parametrize(("caller", "role"), [
    ("P001", "parent"), ("ST001", "teen"), ("C01", "coach"),
])
def test_unknown_and_out_of_scope_ids_are_indistinguishable(client, caller, role):
    # ST003 belongs to P003 and C02. S024 is that student's upcoming session.
    for tool in ("get_roadmap", "get_progress", "list_sessions"):
        denied = post(client, tool, {"student_id": "ST003"}, caller, role).json()
        assert denied["error"]["code"] == "forbidden"
        assert post(client, tool, {"student_id": "ST999"}, caller, role).json() == denied

    target = "2026-12-28T17:00+05:30"
    denied = move(client, target, "S024", caller, role).json()
    assert denied["error"]["code"] == "forbidden"
    assert move(client, target, "S999", caller, role).json() == denied


def test_mentor_conflict_never_identifies_the_other_booking(client, isolated_store):
    before = upcoming(client, "ST010")
    response = move(client, "2026-12-26T16:30+05:30", "S052", "ST010", "teen")
    assert response.json()["error"]["code"] == "invalid_request"
    for private in ("S002", "ST005", "Kabir", "Sethi"):
        assert private not in response.text
    assert upcoming(client, "ST010") == before
    assert not isolated_store.actions_log_path.exists()


@pytest.mark.parametrize("when", [
    "2026-12-28T17:30+05:75", "2026-12-28T17:30-0060", "2026-12-28T24:00",
    "2026-02-30T18:00", "9999-12-31T23:59Z", "9999-12-31T23:50+05:30",
])
def test_bad_target_cannot_move_session_or_consume_quota(client, isolated_store, when):
    before = upcoming(client)
    response = move(client, when)
    assert response.status_code == 200
    assert response.json()["error"]["code"] == "invalid_request"
    assert upcoming(client) == before
    assert not isolated_store.reschedule_counts
    assert not isolated_store.actions_log_path.exists()


def test_log_failure_preserves_schedule_and_quota(client, isolated_store, monkeypatch):
    def fail_write(record):
        raise OSError("private storage path")

    before = upcoming(client)
    monkeypatch.setattr(isolated_store, "append_action_log", fail_write)
    response = move(client, "2026-12-28T17:30+05:30")
    assert response.status_code == 500 and not response.json()["ok"]
    assert "private storage path" not in response.text
    assert upcoming(client) == before
    assert not isolated_store.reschedule_counts
    assert not isolated_store.actions_log_path.exists()


def test_pause_alone_blocks_an_otherwise_valid_move(client, isolated_store):
    isolated_store.students_by_id["ST014"]["status"] = "paused"
    response = move(client, "2026-12-28T17:30+05:30")
    assert response.json()["error"]["code"] == "invalid_request"
    assert "paused" in response.text


def test_holiday_conflict_is_visible_until_resolved(client):
    data = upcoming(client, "ST015")
    assert data["sessions"][0]["session_id"] == "S068"
    assert "S068" in data["warnings"][0] and "winter break" in data["warnings"][0]
    assert move(client, "2027-01-04T14:00", "S068", "P015").json()["ok"]
    assert "warnings" not in upcoming(client, "ST015")


def test_log_replay_skips_blank_lines_between_valid_actions(client, isolated_store):
    log = isolated_store.actions_log_path
    args = {"student_id": "ST014", "text": "Great workshop"}
    assert post(client, "log_feedback", args).json()["ok"]
    assert move(client, "2026-12-28T17:30+05:30").json()["ok"]
    first, second = log.read_text(encoding="utf-8").splitlines()
    log.write_text(f"\n{first}\n \t \n{second}\n\n", encoding="utf-8")

    with TestClient(create_app(DataStore(actions_log_path=log))) as restarted:
        assert upcoming(restarted) == upcoming(client)
        result = post(restarted, "log_feedback", args).json()
        assert result["data"]["feedback"]["feedback_id"] == "FB-0002"


def test_log_replay_does_not_silently_discard_corrupt_actions(tmp_path):
    log = tmp_path / "actions_log.jsonl"
    log.write_text('{"tool":', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        DataStore(actions_log_path=log)


@pytest.mark.parametrize("caller", ["p001", " P001 "])
def test_authenticated_caller_id_must_match_exactly(client, caller):
    result = post(client, "list_students", {}, caller).json()
    assert result["error"]["code"] == "forbidden"


def test_log_replay_restores_time_quota_and_unique_ids(client, isolated_store):
    log = isolated_store.actions_log_path
    task = {"student_id": "ST014", "reason": "mentor_change", "summary": "Request a new mentor"}
    feedback = {"student_id": "ST014", "text": 'Too fast.\n{"tool": "fake"}'}
    assert post(client, "escalate_to_coach", task).json()["ok"]
    assert post(client, "log_feedback", feedback).json()["ok"]
    for day in (23, 24, 25):
        assert move(client, f"2026-12-{day}T12:00Z").json()["ok"]

    with TestClient(create_app(DataStore(actions_log_path=log))) as reboot:
        assert upcoming(reboot) == upcoming(client)
        assert upcoming(reboot)["sessions"][0]["start"] == "2026-12-25T17:30:00+05:30"
        # Quota belongs to the student across sessions and roles.
        refused = move(reboot, "2026-12-28T17:00", "S067", "ST014", "teen").json()
        assert "limit" in refused["error"]["message"]
        assert post(reboot, "escalate_to_coach", task).json()["ok"]
        assert post(reboot, "log_feedback", feedback).json()["ok"]
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert len(rows) == 7
        assert rows[0]["task_id"] != rows[5]["task_id"]
        assert rows[1]["feedback_id"] != rows[6]["feedback_id"]
        assert rows[1]["text"] == feedback["text"]
        assert all(row["timestamp"] == "2026-12-21T10:00:00+05:30" for row in rows)
        assert reboot.post("/reset").json()["ok"]
    with TestClient(create_app(DataStore(actions_log_path=log))) as clean:
        assert log.read_bytes() == b""
        assert upcoming(clean)["sessions"][-1]["start"] == "2026-12-29T16:30:00+05:30"
        assert move(clean, "2026-12-28T17:00").json()["ok"]


@pytest.mark.parametrize(("tool", "args"), [
    ("list_students", None),
    ("list_students", {"name": None}),
    ("list_sessions", {"student_id": "ST014", "status": None}),
    ("list_sessions", {"student_id": "ST014", "status": "cancelled"}),
    ("get_progress", {"student_id": "ST014", "to": None}),
    ("log_feedback", {"student_id": "ST014", "text": "  "}),
    ("escalate_to_coach", {"student_id": "ST014", "reason": "x", "summary": []}),
    ("reschedule_session", {"session_id": "S005", "new_datetime": "2026-12-28T17:30", "force": True}),
    ("get_roadmap", {"student_id": "ST014", "role": "coach"}),
])
def test_schema_violations_do_not_write_actions(client, isolated_store, tool, args):
    assert post(client, tool, args).json()["error"]["code"] == "invalid_request"
    assert not isolated_store.actions_log_path.exists()


def test_duplicate_identity_or_target_is_not_a_valid_action(client, isolated_store):
    for raw in (
        '{"caller_id":"P001","caller_id":"P014","role":"parent",'
        '"args":{"student_id":"ST014","text":"Hello"}}',
        '{"caller_id":"P014","role":"parent","args":'
        '{"student_id":"ST001","student_id":"ST014","text":"Hello"}}',
    ):
        result = client.post("/tools/log_feedback", content=raw)
        assert result.json()["error"]["code"] == "invalid_request"
    assert not isolated_store.actions_log_path.exists()


def test_one_sided_family_and_coach_links_do_not_grant_access(client, isolated_store):
    # A stale parent directory claims an extra child. An outdated student row
    # mentions a coach whose roster does not include the student.
    students = isolated_store._read_json("students.json")
    parents = isolated_store._read_json("parents.json")
    coaches = isolated_store._read_json("coaches.json")
    next(p for p in parents if p["parent_id"] == "P001")["student_ids"].append("ST003")
    next(s for s in students if s["student_id"] == "ST003")["coach_id"] = "C01"
    isolated_store._index_identities(students, parents, coaches)
    for caller, role in [("P001", "parent"), ("C01", "coach"), ("C02", "coach")]:
        result = post(client, "get_progress", {"student_id": "ST003"}, caller, role)
        assert result.json()["error"]["code"] == "forbidden"

    # The legitimate parent can still read, but a task has no safe recipient.
    task = {"student_id": "ST003", "reason": "pause", "summary": "Exams next week"}
    assert post(client, "escalate_to_coach", task, "P003").json()["error"]["code"] == "not_found"
    assert not isolated_store.actions_log_path.exists()


def test_coach_routing_cannot_be_overridden_by_parent(client, isolated_store):
    args = {"student_id": "ST006", "reason": "pause", "summary": "Exams next week"}
    override = post(client, "escalate_to_coach", {**args, "coach_id": "C01"}, "P004")
    assert override.json()["error"]["code"] == "invalid_request"
    assert not isolated_store.actions_log_path.exists()
    for sid, coach in [("ST005", "C01"), ("ST006", "C02")]:
        result = post(client, "escalate_to_coach", {**args, "student_id": sid}, "P004")
        assert result.json()["data"]["task"]["coach_id"] == coach


def test_reschedule_releases_old_slot_and_reserves_new_slot(client):
    # Both bookings use M01. The second family must see exactly one free slot.
    assert move(client, "2026-12-28T13:00Z", "S001", "P001").json()["ok"]
    clash = move(client, "2026-12-28T18:45", "S002", "P004")
    assert clash.json()["error"]["code"] == "invalid_request"
    assert move(client, "2026-12-22T18:00", "S002", "P004").json()["ok"]
