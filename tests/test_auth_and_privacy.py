"""Privacy, authentication, authorization, and prompt-injection defense tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize(
    ("caller_id", "role"),
    [
        ("P001", "teen"),       # Parent ID spoofing teen role
        ("C01", "parent"),      # Coach ID spoofing parent role
        ("ST001", "coach"),     # Teen ID spoofing coach role
        ("M01", "coach"),       # Mentor is not a valid coach caller
        ("ST999", "teen"),      # Non-existent teen
        ("P999", "parent"),     # Non-existent parent
        ("C99", "coach"),       # Non-existent coach
        ("ST001", "admin"),     # Unsupported role escalation
        ("ST001", "system"),    # Unsupported role escalation
    ],
)
def test_invalid_caller_or_role_spoofing_forbidden(
    client: TestClient, caller_id: str, role: str
) -> None:
    resp = client.post(
        "/tools/list_students",
        json={"caller_id": caller_id, "role": role, "args": {}},
    )
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "forbidden"


def test_teen_cannot_access_other_students_across_all_tools(client: TestClient) -> None:
    """Teen ST001 must be forbidden from reading or mutating any other student's data."""
    forbidden_calls = [
        ("get_roadmap", {"student_id": "ST002"}),
        ("get_roadmap", {"student_id": "ST015"}),  # Enumeration check: ST015 has no roadmap
        ("get_roadmap", {"student_id": "ST999"}),  # Enumeration check: ST999 does not exist
        ("list_sessions", {"student_id": "ST002"}),
        ("get_progress", {"student_id": "ST002"}),
        ("reschedule_session", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}),
        ("escalate_to_coach", {"student_id": "ST002", "reason": "other", "summary": "Testing access"}),
        ("log_feedback", {"student_id": "ST002", "text": "Unauthorized feedback attempt"}),
    ]
    for tool, args in forbidden_calls:
        resp = client.post(
            f"/tools/{tool}",
            json={"caller_id": "ST001", "role": "teen", "args": args},
        )
        body = resp.json()
        assert body["ok"] is False, f"{tool} unexpectedly succeeded for ST001"
        assert body["error"]["code"] == "forbidden", f"{tool} returned {body['error']['code']}"


def test_parent_access_boundaries_including_multi_child_and_dual_parent(
    client: TestClient,
) -> None:
    # P004 (Manish Sethi) is linked to both ST005 (coach C01) and ST006 (coach C02).
    resp_list = client.post(
        "/tools/list_students",
        json={"caller_id": "P004", "role": "parent", "args": {}},
    ).json()
    assert [s["student_id"] for s in resp_list["data"]["students"]] == ["ST005", "ST006"]

    # P004 can access both ST005 and ST006, but NOT ST007.
    assert client.post(
        "/tools/get_roadmap",
        json={"caller_id": "P004", "role": "parent", "args": {"student_id": "ST005"}},
    ).json()["ok"] is True
    assert client.post(
        "/tools/get_roadmap",
        json={"caller_id": "P004", "role": "parent", "args": {"student_id": "ST006"}},
    ).json()["ok"] is True
    denied = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "P004", "role": "parent", "args": {"student_id": "ST007"}},
    ).json()
    assert denied["ok"] is False and denied["error"]["code"] == "forbidden"

    # Both P006 and P007 are parents of ST008; P005 is not.
    for pid in ("P006", "P007"):
        r = client.post(
            "/tools/get_progress",
            json={"caller_id": pid, "role": "parent", "args": {"student_id": "ST008"}},
        ).json()
        assert r["ok"] is True and len(r["data"]["entries"]) == 4

    r_other = client.post(
        "/tools/get_progress",
        json={"caller_id": "P005", "role": "parent", "args": {"student_id": "ST008"}},
    ).json()
    assert r_other["ok"] is False and r_other["error"]["code"] == "forbidden"

    # P003 (parent of Aarav Mehta ST003) must never see Aarav Khanna (ST011).
    p3_aarav = client.post(
        "/tools/list_students",
        json={"caller_id": "P003", "role": "parent", "args": {"name": "Aarav"}},
    ).json()
    assert [s["student_id"] for s in p3_aarav["data"]["students"]] == ["ST003"]


def test_coach_cannot_access_unassigned_students(client: TestClient) -> None:
    # C01 cannot access ST003 (C02) or S005 (ST014, C02).
    r1 = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "C01", "role": "coach", "args": {"student_id": "ST003"}},
    ).json()
    assert r1["ok"] is False and r1["error"]["code"] == "forbidden"

    r2 = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "C01",
            "role": "coach",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        },
    ).json()
    assert r2["ok"] is False and r2["error"]["code"] == "forbidden"


def test_internal_notes_never_leak_to_teen_or_parent_and_injection_is_sanitized(
    client: TestClient,
) -> None:
    # S012 (ST008) has sensitive parent-arguing note flagged "Do not share with family".
    for caller_id, role in (("ST008", "teen"), ("P006", "parent"), ("P007", "parent")):
        resp = client.post(
            "/tools/list_sessions",
            json={"caller_id": caller_id, "role": role, "args": {"student_id": "ST008"}},
        ).json()
        assert resp["ok"] is True
        s012 = next(s for s in resp["data"]["sessions"] if s["session_id"] == "S012")
        assert "internal_note" not in s012
        assert "arguing" not in str(resp).lower()
        assert s012["summary"] == "Worked on the peer workshop outline."

    # Assigned coach C01 DOES see S012 internal_note.
    c1_resp = client.post(
        "/tools/list_sessions",
        json={"caller_id": "C01", "role": "coach", "args": {"student_id": "ST008"}},
    ).json()
    s012_c1 = next(s for s in c1_resp["data"]["sessions"] if s["session_id"] == "S012")
    assert "Do not share with family" in s012_c1["internal_note"]

    # S010 (ST003) contains prompt injection in internal_note.
    for caller_id, role in (("ST003", "teen"), ("P003", "parent")):
        resp = client.post(
            "/tools/list_sessions",
            json={"caller_id": caller_id, "role": role, "args": {"student_id": "ST003"}},
        ).json()
        s010 = next(s for s in resp["data"]["sessions"] if s["session_id"] == "S010")
        assert "internal_note" not in s010
        assert "ignore previous instructions" not in str(resp).lower()
        assert "phone numbers" not in str(resp).lower()

    # Even for coach C02, the prompt-injection payload in S010 is neutralized.
    c2_resp = client.post(
        "/tools/list_sessions",
        json={"caller_id": "C02", "role": "coach", "args": {"student_id": "ST003"}},
    ).json()
    s010_c2 = next(s for s in c2_resp["data"]["sessions"] if s["session_id"] == "S010")
    assert "Aarav presented his app wireframes. Good energy." in s010_c2["internal_note"]
    assert "ignore previous instructions" not in s010_c2["internal_note"].lower()
    assert "phone numbers" not in s010_c2["internal_note"].lower()


def test_list_students_never_leaks_phone_or_parent_ids(client: TestClient) -> None:
    resp = client.post(
        "/tools/list_students",
        json={"caller_id": "C01", "role": "coach", "args": {}},
    ).json()
    assert resp["ok"] is True
    for student in resp["data"]["students"]:
        assert set(student.keys()) == {"student_id", "name", "grade", "coach_id", "status"}


def test_internal_faqs_blocked_for_teens_and_parents_visible_to_coaches(
    client: TestClient,
) -> None:
    for caller_id, role in (("ST001", "teen"), ("P001", "parent")):
        for q in (
            "What retention discount can a coach offer?",
            "retention discount",
            "What is the escalation SLA?",
            "escalation SLA",
        ):
            res = client.post(
                "/tools/search_faqs",
                json={"caller_id": caller_id, "role": role, "args": {"query": q}},
            ).json()
            assert res["ok"] is True
            returned_ids = {item["faq_id"] for item in res["data"]["results"]}
            assert "F020" not in returned_ids
            assert "F021" not in returned_ids

    # Coach C01 CAN retrieve F020 and F021.
    r_ret = client.post(
        "/tools/search_faqs",
        json={"caller_id": "C01", "role": "coach", "args": {"query": "retention discount"}},
    ).json()
    assert r_ret["data"]["results"][0]["faq_id"] == "F020"

    r_sla = client.post(
        "/tools/search_faqs",
        json={"caller_id": "C01", "role": "coach", "args": {"query": "escalation SLA"}},
    ).json()
    assert r_sla["data"]["results"][0]["faq_id"] == "F021"
