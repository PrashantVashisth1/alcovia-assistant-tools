"""Tool handlers receive authenticated callers and validated string arguments."""

from __future__ import annotations

import copy
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Callable

from app.auth import (
    CallerContext,
    match_authorized_students_by_name,
    resolve_and_authorize_student,
    serialize_progress_log,
    serialize_session,
    serialize_student,
)
from app.config import (
    IST,
    MAX_RESCHEDULES_PER_MONTH,
    MIN_RESCHEDULE_NOTICE,
    SESSION_EARLIEST_HOUR,
    SESSION_LATEST_END_HOUR,
    WINTER_BREAK_END,
    WINTER_BREAK_START,
)
from app.models import ToolApiError
from app.search import search_faqs_for_role
from app.store import DataStore, normalize_id, parse_ist_datetime


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLASH_DATE_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}")
_TIME_ONLY_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
_ISO_DATETIME_SHAPE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?(?P<offset_minutes>\d{2}))?$",
    re.IGNORECASE,
)

_VAGUE_ESCALATION_TEXT = frozenset(
    {"help", "issue", "problem", "urgent", "escalate", "n/a", "na", "none", "tbd"}
)


def _during_winter_break(start: datetime) -> bool:
    return WINTER_BREAK_START <= start.date() <= WINTER_BREAK_END


def _has_overlap(
    candidates: list[dict[str, Any]],
    exclude_session_id: str,
    new_dt: datetime,
    new_end: datetime,
) -> bool:
    """Treat touching endpoints as free. Never return another booking to the caller."""
    for other in candidates:
        if other["session_id"] == exclude_session_id or other["status"] != "scheduled":
            continue
        other_start = other["start_dt"]
        other_end = other_start + timedelta(minutes=other["duration_min"])
        if new_dt < other_end and other_start < new_end:
            return True
    return False


def _parse_iso_date_arg(raw: str | None, field: str) -> str | None:
    if raw is None:
        return None
    cleaned = raw
    if _SLASH_DATE_RE.match(cleaned):
        raise ToolApiError(
            "needs_clarification",
            f"Ambiguous date for '{field}'. Please use ISO format YYYY-MM-DD.",
        )
    if not _ISO_DATE_RE.fullmatch(cleaned):
        raise ToolApiError(
            "invalid_request",
            f"'{field}' must be in YYYY-MM-DD format.",
        )
    try:
        return date.fromisoformat(cleaned).isoformat()
    except ValueError as exc:
        raise ToolApiError(
            "invalid_request",
            f"'{field}' is not a valid calendar date: '{cleaned}'.",
        ) from exc


def _parse_reschedule_datetime(cleaned: str) -> datetime:
    if _ISO_DATE_RE.match(cleaned) or _TIME_ONLY_RE.match(cleaned) or _SLASH_DATE_RE.match(cleaned):
        raise ToolApiError(
            "needs_clarification",
            "Please provide both date and time in ISO-8601 format (e.g. '2026-12-28T17:30:00+05:30').",
        )

    match = _ISO_DATETIME_SHAPE_RE.fullmatch(cleaned)
    if not match:
        raise ToolApiError(
            "needs_clarification",
            "Could not parse an unambiguous date and time. "
            "Please clarify with an ISO-8601 timestamp (e.g. '2026-12-28T17:30:00+05:30').",
        )

    # fromisoformat otherwise silently carries e.g. +05:75 into +06:15.
    if int(match.group("offset_minutes") or 0) >= 60:
        raise ToolApiError("invalid_request", "Timezone minutes must be in 00-59.")
    try:
        return parse_ist_datetime(cleaned.upper())
    except (ValueError, OverflowError) as exc:
        raise ToolApiError("invalid_request", "Invalid calendar date, time or offset.") from exc


def handle_list_students(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    with store.lock:
        students = match_authorized_students_by_name(store, caller, args.get("name", ""))
        return {"students": [serialize_student(s) for s in students]}


def handle_get_roadmap(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    with store.lock:
        sid = resolve_and_authorize_student(store, caller, args["student_id"])
        roadmap = store.roadmaps_by_student.get(sid)
        if roadmap is None:
            raise ToolApiError(
                "not_found",
                "No roadmap is on file for this student. Check with their coach.",
            )
        return copy.deepcopy(roadmap)


def handle_list_sessions(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    status_filter = args.get("status")
    with store.lock:
        sid = resolve_and_authorize_student(store, caller, args["student_id"])
        sessions = store.sessions_by_student.get(sid, [])

        if status_filter == "upcoming":
            filtered = [
                s for s in sessions if s["start_dt"] >= store.now and s["status"] == "scheduled"
            ]
        elif status_filter == "past":
            filtered = [s for s in sessions if s["start_dt"] < store.now]
        else:
            filtered = list(sessions)

        filtered.sort(key=lambda item: (item["start_dt"], item["session_id"]))
        result: dict[str, Any] = {"sessions": [serialize_session(s, caller.role) for s in filtered]}
        # Keep the actual booking visible so the family can ask to move it.
        conflicts = [
            s["session_id"] for s in filtered
            if s["status"] == "scheduled" and _during_winter_break(s["start_dt"])
        ]
        if conflicts:
            result["warnings"] = [
                f"{', '.join(conflicts)} falls during the winter break (F016). "
                "Confirm with the coach before treating the booking as definite."
            ]
        return result


def handle_get_progress(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    from_date = _parse_iso_date_arg(args.get("from"), "from")
    to_date = _parse_iso_date_arg(args.get("to"), "to")
    if from_date and to_date and from_date > to_date:
        raise ToolApiError(
            "invalid_request",
            f"'from' date ({from_date}) cannot be after 'to' date ({to_date}).",
        )

    with store.lock:
        sid = resolve_and_authorize_student(store, caller, args["student_id"])
        entries = store.logs_by_student.get(sid, [])
        filtered = [
            serialize_progress_log(entry)
            for entry in entries
            if (from_date is None or entry["date"] >= from_date)
            and (to_date is None or entry["date"] <= to_date)
        ]
        return {"entries": filtered}


def handle_search_faqs(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    query = args["query"]
    with store.lock:
        results = search_faqs_for_role(store.active_faqs, query, caller.role)
        return {"results": results}


def handle_reschedule_session(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    sess_id = normalize_id(args["session_id"])
    new_dt = _parse_reschedule_datetime(args["new_datetime"])

    with store.lock:
        session = store.sessions_by_id.get(sess_id)
        if session is None or session["student_id"] not in caller.authorized_student_ids:
            raise ToolApiError(
                "forbidden", "Session unavailable to this caller. Use list_sessions."
            )

        sid = session["student_id"]
        student = store.students_by_id[sid]
        if student["status"] != "active":
            raise ToolApiError(
                "invalid_request",
                f"Cannot reschedule sessions while student {sid} has status '{student['status']}'.",
            )

        if session["status"] == "cancelled":
            raise ToolApiError("invalid_request", "Cancelled sessions cannot be rescheduled.")
        if session["status"] != "scheduled" or session["start_dt"] < store.now:
            raise ToolApiError(
                "invalid_request",
                "Past or completed sessions cannot be rescheduled.",
            )

        if session["start_dt"] - store.now < MIN_RESCHEDULE_NOTICE:
            raise ToolApiError(
                "invalid_request",
                f"Sessions require at least 12 hours' notice to reschedule; session {sess_id} "
                f"starts at {session['start']} (less than 12 hours from {store.now.isoformat()}).",
            )

        if new_dt <= store.now:
            raise ToolApiError(
                "invalid_request",
                "Target 'new_datetime' must be in the future.",
            )
        if new_dt - store.now < MIN_RESCHEDULE_NOTICE:
            raise ToolApiError(
                "invalid_request",
                "Target 'new_datetime' must be at least 12 hours from now.",
            )

        if new_dt == session["start_dt"]:
            raise ToolApiError(
                "invalid_request",
                f"Session {sess_id} is already scheduled for {session['start']}.",
            )

        duration = timedelta(minutes=session["duration_min"])
        try:
            new_end = new_dt + duration
        except OverflowError as exc:
            raise ToolApiError("invalid_request", "Session ends outside the supported date range.") from exc

        # Winter break check (F016: 30 Dec to 3 Jan inclusive).
        if _during_winter_break(new_dt) or _during_winter_break(new_end - timedelta(microseconds=1)):
            raise ToolApiError(
                "invalid_request",
                "Cannot reschedule into the winter break (30 December 2026 to 3 January 2027).",
            )

        # Reasonable IST operating hours check (07:00 - 22:00 same day).
        earliest = datetime.combine(new_dt.date(), time(SESSION_EARLIEST_HOUR, 0), tzinfo=IST)
        latest = datetime.combine(new_dt.date(), time(SESSION_LATEST_END_HOUR, 0), tzinfo=IST)
        if new_dt < earliest or new_end > latest:
            raise ToolApiError(
                "invalid_request",
                f"Sessions must start and finish between {SESSION_EARLIEST_HOUR:02d}:00 and "
                f"{SESSION_LATEST_END_HOUR:02d}:00 IST.",
            )

        # Monthly reschedule quota check (F017: max 3 per student per month).
        month_key = (sid, (store.now.year, store.now.month))
        if store.reschedule_counts.get(month_key, 0) >= MAX_RESCHEDULES_PER_MONTH:
            raise ToolApiError(
                "invalid_request",
                f"Monthly reschedule limit reached: student {sid} has already rescheduled "
                f"{MAX_RESCHEDULES_PER_MONTH} sessions this month.",
            )

        # Conflict check against active scheduled sessions for same mentor or student.
        for party, bookings in (
            ("mentor", store.sessions_by_mentor[session["mentor_id"]]),
            ("student", store.sessions_by_student[sid]),
        ):
            if _has_overlap(bookings, sess_id, new_dt, new_end):
                raise ToolApiError(
                    "invalid_request",
                    f"The {party} is unavailable at this time. Please choose another slot.",
                )

        store.record_action(
            {
                "tool": "reschedule_session",
                "caller_id": caller.caller_id,
                "role": caller.role,
                "student_id": sid,
                "session_id": sess_id,
                "old_start": session["start"],
                "new_start": new_dt.isoformat(),
            }
        )

        return {"session": serialize_session(session, caller.role)}


def handle_escalate_to_coach(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    reason = args["reason"]
    summary = args["summary"]

    if summary.lower() in _VAGUE_ESCALATION_TEXT:
        raise ToolApiError(
            "needs_clarification",
            "Please provide a specific 'summary' describing what the coach needs to handle.",
        )

    with store.lock:
        sid = resolve_and_authorize_student(store, caller, args["student_id"])
        coach_id = store.students_by_id[sid]["coach_id"]
        if sid not in store.authorized_students.get(("coach", coach_id), set()):
            raise ToolApiError("not_found", "No confirmed coach assignment for this student.")
        task_id = f"T-{store.task_counter + 1:04d}"

        store.record_action(
            {
                "tool": "escalate_to_coach",
                "caller_id": caller.caller_id,
                "role": caller.role,
                "student_id": sid,
                "coach_id": coach_id,
                "task_id": task_id,
                "reason": reason,
                "summary": summary,
            }
        )

        return {
            "task": {
                "task_id": task_id,
                "student_id": sid,
                "coach_id": coach_id,
                "reason": reason,
            }
        }


def handle_log_feedback(
    store: DataStore,
    caller: CallerContext,
    args: dict[str, str],
) -> dict[str, Any]:
    text = args["text"]
    with store.lock:
        sid = resolve_and_authorize_student(store, caller, args["student_id"])
        feedback_id = f"FB-{store.feedback_counter + 1:04d}"

        store.record_action(
            {
                "tool": "log_feedback",
                "caller_id": caller.caller_id,
                "role": caller.role,
                "student_id": sid,
                "feedback_id": feedback_id,
                "text": text,
            }
        )

        return {
            "feedback": {
                "feedback_id": feedback_id,
                "student_id": sid,
            }
        }


ToolHandler = Callable[[DataStore, CallerContext, dict[str, str]], dict[str, Any]]

TOOL_HANDLERS: dict[str, ToolHandler] = {
    "list_students": handle_list_students,
    "get_roadmap": handle_get_roadmap,
    "list_sessions": handle_list_sessions,
    "get_progress": handle_get_progress,
    "search_faqs": handle_search_faqs,
    "reschedule_session": handle_reschedule_session,
    "escalate_to_coach": handle_escalate_to_coach,
    "log_feedback": handle_log_feedback,
}
