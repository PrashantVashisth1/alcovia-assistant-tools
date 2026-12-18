"""Application configuration and domain policy constants."""

from datetime import date, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
ACTIONS_LOG_PATH = BASE_DIR / "actions_log.jsonl"

# IST is permanently UTC+05:30; using a fixed offset avoids OS tzdata dependencies.
IST = timezone(timedelta(hours=5, minutes=30))

# Session policies from faqs.json (F016, F017).
MIN_RESCHEDULE_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3
WINTER_BREAK_START = date(2026, 12, 30)
WINTER_BREAK_END = date(2027, 1, 3)

# Sensible operating window for 1-on-1 teen mentor sessions (IST).
SESSION_EARLIEST_HOUR = 7
SESSION_LATEST_END_HOUR = 22
