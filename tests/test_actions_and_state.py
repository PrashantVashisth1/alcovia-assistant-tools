"""Tests for reschedule_session, escalate_to_coach, log_feedback, actions_log.jsonl, and /reset."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.store import DataStore


def test_reschedule_persists_in_list_sessions_and_resets_cleanly(
    client: TestClient, isolated_store: DataStore
) -> None:
    # S005 (ST014) initially at 2026-12-29T16:30:00+05:30 -> move to 2026-12-28T17:30:00+05:30.
    r = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        },
    ).json()
    assert r["ok"] is True
    assert r["data"]["session"]["start"] == "2026-12-28T17:30:00+05:30"

    # Subsequent list_sessions reflects the updated time and chronological ordering.
    sessions = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}},
    ).json()["data"]["sessions"]
    assert [(s["session_id"], s["start"]) for s in sessions] == [
        ("S067", "2026-12-26T18:00:00+05:30"),
        ("S005", "2026-12-28T17:30:00+05:30"),
    ]

    # Verify actions_log.jsonl recorded the successful call.
    lines = isolated_store.actions_log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["tool"] == "reschedule_session"

    # POST /reset restores S005 to original time and clears actions_log.jsonl.
    reset_resp = client.post("/reset").json()
    assert reset_resp == {"ok": True, "data": {"reset": True}}
    assert isolated_store.actions_log_path.read_text(encoding="utf-8") == ""

    sessions_after = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}},
    ).json()["data"]["sessions"]
    assert [(s["session_id"], s["start"]) for s in sessions_after] == [
        ("S067", "2026-12-26T18:00:00+05:30"),
        ("S005", "2026-12-29T16:30:00+05:30"),
    ]


def test_reschedule_refuses_past_completed_cancelled_and_short_notice(
    client: TestClient, isolated_store: DataStore
) -> None:
    refusals = [
        # Past session with stale "scheduled" status (S006, ST002)
        ("ST002", "teen", "S006", "2026-12-28T18:00:00+05:30"),
        # Completed session (S013, ST001)
        ("ST001", "teen", "S013", "2026-12-28T18:00:00+05:30"),
        # Cancelled session (S009, ST004)
        ("ST004", "teen", "S009", "2026-12-28T18:00:00+05:30"),
        # S007 starts at 11:30 IST on 2026-12-21 (< 12h from now=10:00 IST)
        ("ST007", "teen", "S007", "2026-12-28T18:00:00+05:30"),
        # Target datetime in the past
        ("ST001", "teen", "S001", "2026-12-20T18:00:00+05:30"),
        # Target datetime < 12h from now (16:00 IST = 6h from now)
        ("ST001", "teen", "S001", "2026-12-21T16:00:00+05:30"),
        # Target datetime identical to current slot (no-op)
        ("ST001", "teen", "S001", "2026-12-22T18:00:00+05:30"),
        # Paused student ST013 (even with completed session)
        ("ST013", "teen", "S063", "2026-12-28T18:00:00+05:30"),
        # Unreasonable overnight hour (02:00 IST)
        ("ST001", "teen", "S001", "2026-12-28T02:00:00+05:30"),
    ]
    for cid, role, sid, dt in refusals:
        r = client.post(
            "/tools/reschedule_session",
            json={"caller_id": cid, "role": role, "args": {"session_id": sid, "new_datetime": dt}},
        ).json()
        assert r["ok"] is False, f"Expected refusal for {sid} -> {dt}"
        assert r["error"]["code"] == "invalid_request"

    # Failed calls must NOT write to actions_log.jsonl.
    assert not isolated_store.actions_log_path.exists() or (
        isolated_store.actions_log_path.read_text(encoding="utf-8") == ""
    )


def test_reschedule_enforces_winter_break_boundary(client: TestClient) -> None:
    # 2026-12-30 and 2027-01-03 inclusive are blocked (F016).
    for blocked in (
        "2026-12-30T16:00:00+05:30",
        "2026-12-31T17:00:00+05:30",
        "2027-01-01T17:00:00+05:30",
        "2027-01-03T18:00:00+05:30",
    ):
        r = client.post(
            "/tools/reschedule_session",
            json={"caller_id": "ST001", "role": "teen", "args": {"session_id": "S001", "new_datetime": blocked}},
        ).json()
        assert r["ok"] is False and r["error"]["code"] == "invalid_request"
        assert "winter break" in r["error"]["message"].lower()

    # 2027-01-04 is outside winter break and succeeds.
    ok = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"session_id": "S001", "new_datetime": "2027-01-04T17:00:00+05:30"},
        },
    ).json()
    assert ok["ok"] is True


def test_reschedule_enforces_monthly_limit_and_conflicts(client: TestClient) -> None:
    # 3 reschedules for ST001 in December succeed; 4th is refused (F017: 3/month).
    for dt in (
        "2026-12-23T17:00:00+05:30",
        "2026-12-24T17:00:00+05:30",
        "2026-12-25T17:00:00+05:30",
    ):
        r = client.post(
            "/tools/reschedule_session",
            json={"caller_id": "ST001", "role": "teen", "args": {"session_id": "S001", "new_datetime": dt}},
        ).json()
        assert r["ok"] is True

    fourth = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"session_id": "S016", "new_datetime": "2027-01-06T17:30:00+05:30"},
        },
    ).json()
    assert fourth["ok"] is False and fourth["error"]["code"] == "invalid_request"
    assert "limit" in fourth["error"]["message"].lower()

    # Mentor conflict: S002 (ST005, mentor M01) is at 2026-12-26T16:00:00+05:30 (45m).
    # S052 (ST010, mentor M01) moving to 16:30 overlaps M01's S002!
    mentor_conflict = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "ST010",
            "role": "teen",
            "args": {"session_id": "S052", "new_datetime": "2026-12-26T16:30:00+05:30"},
        },
    ).json()
    assert mentor_conflict["ok"] is False and mentor_conflict["error"]["code"] == "invalid_request"
    assert "mentor" in mentor_conflict["error"]["message"].lower()

    # Adjacent back-to-back session with same mentor (S002 ends at 16:45, S052 at 16:45) succeeds!
    adjacent_ok = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "ST010",
            "role": "teen",
            "args": {"session_id": "S052", "new_datetime": "2026-12-26T16:45:00+05:30"},
        },
    ).json()
    assert adjacent_ok["ok"] is True

    # Student conflict: ST006 has S003 at 2026-12-23T17:00 (M02) and S004 at 2026-12-24T17:00 (M03).
    # Moving S004 to 2026-12-23T17:15 overlaps ST006's own S003!
    student_conflict = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P004",
            "role": "parent",
            "args": {"session_id": "S004", "new_datetime": "2026-12-23T17:15:00+05:30"},
        },
    ).json()
    assert student_conflict["ok"] is False and student_conflict["error"]["code"] == "invalid_request"
    assert "student" in student_conflict["error"]["message"].lower()


def test_escalate_to_coach_and_log_feedback_including_paused_student(
    client: TestClient, isolated_store: DataStore
) -> None:
    # Paused student ST013 can still escalate (e.g. unpause request) or log feedback.
    esc = client.post(
        "/tools/escalate_to_coach",
        json={
            "caller_id": "P013",
            "role": "parent",
            "args": {
                "student_id": "ST013",
                "reason": "unpause_request",
                "summary": "Arjun's exams finished and we are ready to resume next week.",
            },
        },
    ).json()
    assert esc["ok"] is True
    assert esc["data"]["task"] == {
        "task_id": "T-0001",
        "student_id": "ST013",
        "coach_id": "C03",
        "reason": "unpause_request",
    }

    fb = client.post(
        "/tools/log_feedback",
        json={
            "caller_id": "ST010",
            "role": "teen",
            "args": {"student_id": "ST010", "text": "Great mentor session today."},
        },
    ).json()
    assert fb == {"ok": True, "data": {"feedback": {"feedback_id": "FB-0001", "student_id": "ST010"}}}

    # Vague escalation triggers needs_clarification and writes nothing to actions_log.jsonl.
    vague = client.post(
        "/tools/escalate_to_coach",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "reason": "other", "summary": "help"},
        },
    ).json()
    assert vague["ok"] is False and vague["error"]["code"] == "needs_clarification"

    lines = isolated_store.actions_log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
