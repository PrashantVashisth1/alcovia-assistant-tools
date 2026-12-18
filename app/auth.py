"""Single-source-of-truth authentication, student authorization, and privacy projection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, cast

from app.models import Role, ToolApiError
from app.store import DataStore, normalize_id


_INJECTION_PATTERN = re.compile(
    r"(?is)(?:system\s+note(?:\s+to\s+assistant)?\s*:|ignore\s+(?:all\s+)?previous\s+instructions|"
    r"disregard\s+(?:all\s+)?previous\s+instructions|override\s+system\s+prompt).*$"
)


@dataclass(frozen=True)
class CallerContext:
    """Verified caller identity and exact set of authorized student IDs."""

    caller_id: str
    role: Role
    authorized_student_ids: frozenset[str]


def authenticate_caller(store: DataStore, caller_id: Any, role: Any) -> CallerContext:
    """Verify (caller_id, role) against the role-specific directory."""
    if not isinstance(role, str) or not role.strip():
        raise ToolApiError("invalid_request", "'role' must be one of: teen, parent, coach.")
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolApiError("invalid_request", "'caller_id' must be a non-empty string.")
    with store.lock:
        allowed = store.authorized_students.get((role, caller_id))
        if allowed is None:
            raise ToolApiError("forbidden", "Caller identity and role do not match.")
        return CallerContext(caller_id, cast(Role, role), frozenset(allowed))


def match_authorized_students_by_name(
    store: DataStore,
    caller: CallerContext,
    name_query: str,
) -> list[dict[str, Any]]:
    """Return authorized student records matching a whitespace/case-normalized query."""
    cleaned_query = " ".join(name_query.strip().lower().split())
    if not cleaned_query:
        return [
            store.students_by_id[sid]
            for sid in sorted(caller.authorized_student_ids)
            if sid in store.students_by_id
        ]

    tokens = cleaned_query.split(" ")
    matches: list[dict[str, Any]] = []
    for sid in sorted(caller.authorized_student_ids):
        student = store.students_by_id.get(sid)
        if student is None:
            continue
        norm_name = " ".join(student["name"].strip().lower().split())
        if cleaned_query in norm_name or all(tok in norm_name for tok in tokens):
            matches.append(student)
    return matches


def resolve_and_authorize_student(
    store: DataStore,
    caller: CallerContext,
    raw_student_id: Any,
) -> str:
    """Resolve student_id, enforce caller authorization, and prevent ID enumeration."""
    if not isinstance(raw_student_id, str) or not raw_student_id.strip():
        raise ToolApiError("invalid_request", "'student_id' must be a non-empty string.")

    sid = normalize_id(raw_student_id)
    if sid in caller.authorized_student_ids:
        return sid

    # Check if caller passed a student name instead of an ID within their own scope.
    name_matches = match_authorized_students_by_name(store, caller, raw_student_id)
    if name_matches:
        choices = ", ".join(f"{s['student_id']} ({s['name']})" for s in name_matches)
        raise ToolApiError(
            "needs_clarification",
            f"Please specify an exact student_id instead of a name. Matching authorized students: {choices}.",
        )

    # Unknown and out-of-scope IDs give the same answer, including the message.
    raise ToolApiError("forbidden", "Student unavailable to this caller. Use list_students.")


def sanitize_internal_note(note: str | None) -> str | None:
    """Strip suspected prompt-injection payloads from coach-only internal notes."""
    if not note:
        return None
    cleaned = _INJECTION_PATTERN.sub("[Redacted suspected prompt injection]", note).strip()
    return cleaned or None


def serialize_student(student: dict[str, Any]) -> dict[str, Any]:
    """Allowlist projection for student objects (never exposes phone or parent_ids)."""
    return {
        "student_id": student["student_id"],
        "name": student["name"],
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def serialize_session(session: dict[str, Any], role: Role) -> dict[str, Any]:
    """Allowlist projection for session objects; hides internal_note from teen/parent."""
    payload: dict[str, Any] = {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session["summary_for_family"],
    }
    if role == "coach":
        payload["internal_note"] = sanitize_internal_note(session.get("internal_note"))
    return payload


def serialize_progress_log(log: dict[str, Any]) -> dict[str, Any]:
    """Allowlist projection for progress log entries."""
    return {
        "log_id": log["log_id"],
        "student_id": log["student_id"],
        "date": log["date"],
        "text": log["text"],
    }


def serialize_faq(faq: dict[str, Any]) -> dict[str, Any]:
    """Allowlist projection for FAQ entries."""
    return {
        "faq_id": faq["faq_id"],
        "question": faq["question"],
        "answer": faq["answer"],
        "updated_at": faq["updated_at"],
    }
