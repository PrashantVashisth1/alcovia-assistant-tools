"""Tests covering every dirty-data quirk and cross-file contradiction in data/."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_dirty_student_name_and_aarav_disambiguation(client: TestClient) -> None:
    # ST011 has leading whitespace & lowercase (" aarav khanna") in students.json;
    # coach C02 owns BOTH ST003 (Aarav Mehta) and ST011 (Aarav Khanna).
    resp = client.post(
        "/tools/list_students",
        json={"caller_id": "C02", "role": "coach", "args": {"name": "aarav"}},
    ).json()
    assert resp["ok"] is True
    students = resp["data"]["students"]
    assert [s["student_id"] for s in students] == ["ST003", "ST011"]
    assert students[1]["name"] == "Aarav Khanna"

    # Passing ambiguous name "Aarav" instead of student_id triggers needs_clarification.
    clarify = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "C02", "role": "coach", "args": {"student_id": "Aarav"}},
    ).json()
    assert clarify["ok"] is False
    assert clarify["error"]["code"] == "needs_clarification"
    assert "ST003" in clarify["error"]["message"]
    assert "ST011" in clarify["error"]["message"]


def test_new_student_st015_missing_roadmap_and_empty_progress(client: TestClient) -> None:
    # ST015 joined 2026-12-14: no roadmap exists, so get_roadmap returns not_found (never guesses).
    roadmap = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "ST015", "role": "teen", "args": {"student_id": "ST015"}},
    ).json()
    assert roadmap["ok"] is False
    assert roadmap["error"]["code"] == "not_found"

    progress = client.post(
        "/tools/get_progress",
        json={"caller_id": "P015", "role": "parent", "args": {"student_id": "ST015"}},
    ).json()
    assert progress == {"ok": True, "data": {"entries": []}}


def test_st002_roadmap_contradiction_with_l057_is_reconciled(client: TestClient) -> None:
    # ST002-G1-M2 ("Build the first prototype") says "done" (updated 2026-12-01),
    # contradicted by L057 on 2026-12-18 ("still pending; not submitted yet").
    resp = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "P002", "role": "parent", "args": {"student_id": "ST002"}},
    ).json()
    assert resp["ok"] is True
    data = resp["data"]
    assert "warnings" in data
    assert any("L057" in w and "pending" in w.lower() for w in data["warnings"])

    g1_m2 = data["goals"][0]["milestones"][1]
    assert g1_m2["milestone_id"] == "ST002-G1-M2"
    assert g1_m2["status"] == "in_progress"
    assert "L057" in g1_m2["status_note"]


def test_duplicate_session_s057_is_deduplicated(client: TestClient) -> None:
    resp = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST012", "role": "teen", "args": {"student_id": "ST012"}},
    ).json()
    assert resp["ok"] is True
    ids = [s["session_id"] for s in resp["data"]["sessions"]]
    assert ids.count("S057") == 1


def test_stale_past_session_s006_and_utc_z_timestamps(client: TestClient) -> None:
    # S006 (ST002) is 2026-12-15 with raw status="scheduled", note="Session happened; status not updated in sheet."
    st002_up = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST002", "role": "teen", "args": {"student_id": "ST002", "status": "upcoming"}},
    ).json()
    up_ids = [s["session_id"] for s in st002_up["data"]["sessions"]]
    assert "S006" not in up_ids
    assert up_ids == ["S020"]

    st002_past = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST002", "role": "teen", "args": {"student_id": "ST002", "status": "past"}},
    ).json()
    s006 = next(s for s in st002_past["data"]["sessions"] if s["session_id"] == "S006")
    assert s006["status"] == "completed"

    # S007 (ST007) has UTC "2026-12-21T06:00:00Z" = "2026-12-21T11:30:00+05:30" (1.5h AFTER now).
    st007_up = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST007", "role": "teen", "args": {"student_id": "ST007", "status": "upcoming"}},
    ).json()
    s007 = next(s for s in st007_up["data"]["sessions"] if s["session_id"] == "S007")
    assert s007["start"] == "2026-12-21T11:30:00+05:30"

    # S008 (ST010) has UTC "2026-12-20T12:30:00Z" = "2026-12-20T18:00:00+05:30" (past).
    st010_past = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST010", "status": "past"}},
    ).json()
    s008 = next(s for s in st010_past["data"]["sessions"] if s["session_id"] == "S008")
    assert s008["start"] == "2026-12-20T18:00:00+05:30"


def test_cancelled_session_s009_filtered_from_upcoming(client: TestClient) -> None:
    st004_up = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST004", "role": "teen", "args": {"student_id": "ST004", "status": "upcoming"}},
    ).json()
    assert [s["session_id"] for s in st004_up["data"]["sessions"]] == ["S028"]

    # Omitted status includes S009 with status="cancelled".
    st004_all = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST004", "role": "teen", "args": {"student_id": "ST004"}},
    ).json()
    s009 = next(s for s in st004_all["data"]["sessions"] if s["session_id"] == "S009")
    assert s009["status"] == "cancelled"


def test_progress_logs_mixed_dates_and_lowercase_student_id(client: TestClient) -> None:
    # L010 has "st003" in progress_logs.json.
    st003_logs = client.post(
        "/tools/get_progress",
        json={"caller_id": "ST003", "role": "teen", "args": {"student_id": "ST003"}},
    ).json()
    ids = [e["log_id"] for e in st003_logs["data"]["entries"]]
    assert "L010" in ids
    assert ids == ["L010", "L009", "L011", "L012"]

    # L006 ("17/12/2026") for ST002 must normalize to 2026-12-17 and sort before L057 (2026-12-18).
    st002_dec = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST002",
            "role": "teen",
            "args": {"student_id": "ST002", "from": "2026-12-07", "to": "2026-12-18"},
        },
    ).json()
    entries = st002_dec["data"]["entries"]
    assert [(e["log_id"], e["date"]) for e in entries] == [
        ("L005", "2026-12-07"),
        ("L006", "2026-12-17"),
        ("L057", "2026-12-18"),
    ]

    # L023 ("07/12/2026") for ST006 is 7 Dec 2026 (DD/MM/YYYY), NOT 12 July 2026.
    st006_dec = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST006",
            "role": "teen",
            "args": {"student_id": "ST006", "from": "2026-12-01", "to": "2026-12-31"},
        },
    ).json()
    assert [(e["log_id"], e["date"]) for e in st006_dec["data"]["entries"]] == [
        ("L023", "2026-12-07")
    ]


def test_superseded_faqs_excluded_and_unrelated_query_returns_empty(
    client: TestClient,
) -> None:
    # F002 (24h/2mo, 2025) superseded by F017 (12h/3mo, 2026).
    r_resched = client.post(
        "/tools/search_faqs",
        json={"caller_id": "ST001", "role": "teen", "args": {"query": "How do I reschedule a session?"}},
    ).json()
    ids_resched = [item["faq_id"] for item in r_resched["data"]["results"]]
    assert ids_resched[0] == "F017"
    assert "F002" not in ids_resched

    # F003 (30d refund, 2025) superseded by F018 (14d pro-rata, 2026).
    r_refund = client.post(
        "/tools/search_faqs",
        json={"caller_id": "P001", "role": "parent", "args": {"query": "What is the refund policy?"}},
    ).json()
    ids_refund = [item["faq_id"] for item in r_refund["data"]["results"]]
    assert ids_refund[0] == "F018"
    assert "F003" not in ids_refund

    # US vs UK spelling ("program" vs "programme") matches F001 first.
    r_prog = client.post(
        "/tools/search_faqs",
        json={"caller_id": "P001", "role": "parent", "args": {"query": "what is alcovia program"}},
    ).json()
    assert r_prog["data"]["results"][0]["faq_id"] == "F001"

    # Non-matching query returns empty list rather than guessing nearest FAQ.
    r_none = client.post(
        "/tools/search_faqs",
        json={"caller_id": "ST001", "role": "teen", "args": {"query": "quantum physics homework"}},
    ).json()
    assert r_none == {"ok": True, "data": {"results": []}}
