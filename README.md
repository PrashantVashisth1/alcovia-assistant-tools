# Alcovia assistant tools

A FastAPI service for the eight tools in [the brief](ASSIGNMENT.md). Use Python 3.12 in a virtual environment. From the repository root, install dependencies once with `python -m pip install -r requirements.txt`.

```sh
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run `python -m pytest -q` for the tests. `GET /tools` lists descriptions and argument schemas. Send [example requests](data/sample_calls.json) to `POST /tools/{name}`. Check `ok` on each response. `POST /reset` restores the seed data and clears the log.

## Access and data quality

- The calling app authenticates the exact caller ID and role. Run locally with one worker. Teens see themselves. Family and coach links must agree in both files. Unknown and inaccessible IDs both return `forbidden`. Only assigned coaches see internal notes. Only coaches see internal FAQs.
- C02 has two Aaravs, one with inconsistent casing and whitespace. Name searches return all permitted matches. Actions require IDs. ST015 has no roadmap (`not_found`) or progress (empty list).
- All times use `meta.json` and IST. Progress dates include day-first slash dates and a lowercase student ID. Bounds are inclusive. L057 contradicts a completed milestone, so ST002 gets a warning and a provisional `in_progress` status.
- Exact FAQ questions and topic phrases select the latest matching policy. F017 and F018 supersede F002 and F003. Unrecognized topics return an empty list. New topics may need matching phrases in `app/search.py`.

## Scheduling and actions

- S057 appears twice. S006 already happened. Upcoming excludes cancellations and past starts. S068 conflicts with the winter break, so it remains visible with a warning.
- Only active students' future bookings can move. I apply F017's 12-hour notice to both slots and count three moves per student in the request month. I assume 07:00–22:00 IST operating hours and IST for timestamps without offsets. Moves cannot overlap the student or mentor's bookings or enter the Dec 30–Jan 3 break.
- One lock covers checking, appending to `actions_log.jsonl` and applying each action. Startup replays this local log. Tests use separate temporary logs. No messages are sent.
