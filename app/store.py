"""Indexed, thread-safe in-memory data store and JSONL action logger."""

from __future__ import annotations

import copy
import json
import threading
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app.config import ACTIONS_LOG_PATH, DATA_DIR, IST


PENDING_INDICATORS = (
    "still pending",
    "not submitted",
    "not yet",
    "not done",
    "incomplete",
    "pending",
)


def normalize_id(raw: str) -> str:
    """Canonicalize an entity identifier for lookups."""
    return raw.strip().upper()


def normalize_student_name(raw_name: str) -> str:
    """Trim extraneous whitespace and fix all-lowercase/uppercase names."""
    collapsed = " ".join(raw_name.split())
    if not collapsed:
        return collapsed
    if collapsed == collapsed.lower() or collapsed == collapsed.upper():
        return " ".join(
            word[0].upper() + word[1:].lower() if len(word) > 1 else word.upper()
            for word in collapsed.split(" ")
        )
    return collapsed


def parse_ist_datetime(raw: str) -> datetime:
    """Parse an ISO-8601 datetime string and convert it to IST (+05:30)."""
    dt = datetime.fromisoformat(raw.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def parse_flexible_date(raw: str) -> str:
    """Normalize YYYY-MM-DD or DD/MM/YYYY date strings into ISO YYYY-MM-DD."""
    cleaned = raw.strip()
    if "/" in cleaned:
        parsed = datetime.strptime(cleaned, "%d/%m/%Y").date()
        return parsed.isoformat()
    parsed = date.fromisoformat(cleaned)
    return parsed.isoformat()


class DataStore:
    """Thread-safe store holding cleaned domain indexes and runtime action state."""

    def __init__(
        self,
        data_dir: Path = DATA_DIR,
        actions_log_path: Path = ACTIONS_LOG_PATH,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.actions_log_path = Path(actions_log_path)
        self.lock = threading.RLock()

        self.now: datetime
        self.students_by_id: dict[str, dict[str, Any]] = {}
        self.authorized_students: dict[tuple[str, str], set[str]] = {}

        self.roadmaps_by_student: dict[str, dict[str, Any]] = {}
        self.sessions_by_id: dict[str, dict[str, Any]] = {}
        self.sessions_by_student: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.sessions_by_mentor: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.logs_by_student: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.active_faqs: list[dict[str, Any]] = []

        self.reschedule_counts: dict[tuple[str, tuple[int, int]], int] = defaultdict(int)
        self.task_counter = 0
        self.feedback_counter = 0

        self.load()
        # The log is the only mutable file. Replay it before serving any requests.
        if self.actions_log_path.exists():
            with self.actions_log_path.open(encoding="utf-8") as log:
                for line in log:
                    if line.strip():
                        self._apply_action(json.loads(line))

    def _read_json(self, filename: str) -> Any:
        return json.loads((self.data_dir / filename).read_text(encoding="utf-8"))

    def load(self) -> None:
        """Rebuild indexes from the original JSON files."""
        with self.lock:
            meta = self._read_json("meta.json")
            self.now = parse_ist_datetime(meta["now"])

            students_raw = self._read_json("students.json")
            parents_raw = self._read_json("parents.json")
            coaches_raw = self._read_json("coaches.json")
            roadmaps_raw = self._read_json("roadmaps.json")
            sessions_raw = self._read_json("sessions.json")
            logs_raw = self._read_json("progress_logs.json")
            faqs_raw = self._read_json("faqs.json")

            self._index_identities(students_raw, parents_raw, coaches_raw)
            self._index_logs(logs_raw)
            self._index_roadmaps(roadmaps_raw)
            self._index_sessions(sessions_raw)
            self._index_faqs(faqs_raw)

            self.reschedule_counts.clear()
            self.task_counter = 0
            self.feedback_counter = 0

    def reset(self) -> None:
        """Restore pristine dataset state and clear actions_log.jsonl."""
        with self.lock:
            self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
            self.actions_log_path.write_text("", encoding="utf-8")
            self.load()

    def _index_identities(
        self,
        students_raw: list[dict[str, Any]],
        parents_raw: list[dict[str, Any]],
        coaches_raw: list[dict[str, Any]],
    ) -> None:
        self.students_by_id = {}
        self.authorized_students = {}

        # Build the reverse links once. Never retain contact details in memory.
        links: dict[tuple[str, str], set[str]] = defaultdict(set)
        for row in students_raw:
            sid = normalize_id(row["student_id"])
            coach_id = normalize_id(row["coach_id"])
            self.students_by_id[sid] = {
                "student_id": sid,
                "name": normalize_student_name(row["name"]),
                "grade": row["grade"],
                "coach_id": coach_id,
                "status": row["status"].strip().lower(),
            }
            self.authorized_students[("teen", sid)] = {sid}
            links["coach", coach_id].add(sid)
            for parent_id in row["parent_ids"]:
                links["parent", normalize_id(parent_id)].add(sid)

        # Grant access only when both records agree. An empty set is a valid caller.
        for role, rows in (("parent", parents_raw), ("coach", coaches_raw)):
            for row in rows:
                key = (role, normalize_id(row[f"{role}_id"]))
                listed = {normalize_id(sid) for sid in row["student_ids"]}
                self.authorized_students[key] = listed & links[key]

    def _index_logs(self, logs_raw: list[dict[str, Any]]) -> None:
        self.logs_by_student = defaultdict(list)
        seen_ids: set[str] = set()
        for row in logs_raw:
            lid = normalize_id(row["log_id"])
            if lid in seen_ids:
                continue
            seen_ids.add(lid)
            sid = normalize_id(row["student_id"])
            entry = {
                "log_id": lid,
                "student_id": sid,
                "date": parse_flexible_date(row["date"]),
                "text": row["text"].strip(),
                "logged_by": normalize_id(row["logged_by"]),
            }
            self.logs_by_student[sid].append(entry)

        for entries in self.logs_by_student.values():
            entries.sort(key=lambda item: (item["date"], item["log_id"]))

    def _index_roadmaps(self, roadmaps_raw: list[dict[str, Any]]) -> None:
        self.roadmaps_by_student = {}
        for row in roadmaps_raw:
            sid = normalize_id(row["student_id"])
            roadmap = copy.deepcopy(row)
            roadmap["student_id"] = sid
            roadmap_updated = roadmap["updated_at"]
            student_logs = self.logs_by_student.get(sid, [])

            warnings: list[str] = []
            for goal in roadmap.get("goals", []):
                for milestone in goal.get("milestones", []):
                    if milestone.get("status") != "done":
                        continue
                    title_lower = milestone["title"].strip().lower()
                    for log in reversed(student_logs):
                        if log["date"] < roadmap_updated:
                            continue
                        text_lower = log["text"].lower()
                        if title_lower in text_lower and any(
                            phrase in text_lower for phrase in PENDING_INDICATORS
                        ):
                            milestone["status"] = "in_progress"
                            note = (
                                f"Conflict detected: roadmap (updated {roadmap_updated}) "
                                f"marked '{milestone['title']}' as 'done', but progress log "
                                f"{log['log_id']} ({log['date']}) states: {log['text']} "
                                "The in_progress status is provisional. Confirm with the coach."
                            )
                            milestone["status_note"] = note
                            warnings.append(note)
                            break

            if warnings:
                roadmap["warnings"] = warnings
            self.roadmaps_by_student[sid] = roadmap

    def _index_sessions(self, sessions_raw: list[dict[str, Any]]) -> None:
        self.sessions_by_id = {}
        self.sessions_by_student = defaultdict(list)
        self.sessions_by_mentor = defaultdict(list)

        for row in sessions_raw:
            sess_id = normalize_id(row["session_id"])
            if sess_id in self.sessions_by_id:
                # Deduplicate repeated rows (e.g. S057 appearing twice).
                continue

            start_dt = parse_ist_datetime(row["start"])
            raw_status = row["status"].strip().lower()
            internal_note = (row.get("internal_note") or "").strip()
            summary_for_family = (row.get("summary_for_family") or "").strip()

            reconciled_status = raw_status
            if start_dt < self.now and raw_status == "scheduled":
                note_lower = internal_note.lower()
                if "session happened" in note_lower:
                    reconciled_status = "completed"

            cleaned = {
                "session_id": sess_id,
                "student_id": normalize_id(row["student_id"]),
                "mentor_id": normalize_id(row["mentor_id"]),
                "mentor_name": row["mentor_name"].strip(),
                "type": row["type"].strip(),
                "start": start_dt.isoformat(),
                "start_dt": start_dt,
                "duration_min": int(row["duration_min"]),
                "status": reconciled_status,
                "internal_note": internal_note or None,
                "summary_for_family": summary_for_family or None,
            }
            self.sessions_by_id[sess_id] = cleaned
            self.sessions_by_student[cleaned["student_id"]].append(cleaned)
            self.sessions_by_mentor[cleaned["mentor_id"]].append(cleaned)

    def _index_faqs(self, faqs_raw: list[dict[str, Any]]) -> None:
        # Keep only the most recently updated entry for each normalized question.
        latest_by_question: dict[str, dict[str, Any]] = {}
        for row in faqs_raw:
            norm_q = " ".join(row["question"].strip().lower().rstrip("?.,!").split())
            existing = latest_by_question.get(norm_q)
            candidate = {
                "faq_id": normalize_id(row["faq_id"]),
                "question": row["question"].strip(),
                "answer": row["answer"].strip(),
                "category": row["category"].strip().lower(),
                "updated_at": row["updated_at"].strip(),
                "audience": row["audience"].strip().lower(),
            }
            if existing is None or (
                candidate["updated_at"],
                candidate["faq_id"],
            ) > (existing["updated_at"], existing["faq_id"]):
                latest_by_question[norm_q] = candidate

        self.active_faqs = sorted(
            latest_by_question.values(), key=lambda item: item["faq_id"]
        )

    def _apply_action(self, record: dict[str, Any]) -> None:
        """Apply the same state change on commit and when restarting the service."""
        match record["tool"]:
            case "reschedule_session":
                session = self.sessions_by_id[record["session_id"]]
                session["start"] = record["new_start"]
                session["start_dt"] = parse_ist_datetime(record["new_start"])
                when = parse_ist_datetime(record["timestamp"])
                key = (session["student_id"], (when.year, when.month))
                self.reschedule_counts[key] += 1
            case "escalate_to_coach":
                self.task_counter += 1
            case "log_feedback":
                self.feedback_counter += 1
            case _:
                raise ValueError("Unrecognized action in log")

    def record_action(self, entry: dict[str, Any]) -> None:
        """Call while holding the store lock, after validation and conflict checks."""
        record = {"timestamp": self.now.isoformat(), **entry}
        self.append_action_log(record)
        self._apply_action(record)

    def append_action_log(self, record: dict[str, Any]) -> None:
        """Write before changing state. Restore the prior file length on a short write."""
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.actions_log_path.open("ab", buffering=0) as log:
            start = log.tell()
            try:
                if log.write(line) != len(line):
                    raise OSError("Incomplete action log write")
            except OSError:
                log.truncate(start)
                raise
