# Rostering Hackathon Portal

Streamlit app where teams upload rosters, get them validated against each dataset, and see per-dataset and overall leaderboards.

## Run

```bash
pip install -r requirements.txt
export PORTAL_ADMIN_PASSWORD='choose-one'   # or .streamlit/secrets.toml (see the .example)
streamlit run app.py
```

Data is kept in one SQL database. Locally that is SQLite at `./data/portal.db`; for a hosted copy set `database_url` (e.g. a Neon Postgres connection string) in `.streamlit/secrets.toml` or the host's secrets, or the `PORTAL_DATABASE_URL` env var. On Streamlit Community Cloud this is required: its disk is wiped on every restart.

Optional env vars: `PORTAL_DATA_DIR` (default `./data`, local SQLite only), `PORTAL_TZ` (default `Asia/Kolkata`; the daily submission count resets at 00:00 in this zone).

## Organiser setup (Admin page)

1. **Datasets**: give a name (e.g. D1), upload the unique-task JSON (`task_data_<RES>_unique_tasks.json`) and the run configuration (`wfo_run_configuration <n>.json`, exactly one resource), set the time limit. Datasets can be hidden or published; saving the same name replaces its files.
2. **Teams**: add each team and send it the access code (shown once; "New code" resets it).
3. **Settings**: submissions per team per day (default 10) and an open/closed switch.

## Participant flow

Sign in with team + code, download each dataset's unique-task and run-configuration JSON, then upload one roster JSON per dataset you want scored, in this format:

```json
[
  {"roster_id": 1, "days": [
    {"date": "2026-11-30", "day": "Mon",
     "shift": {"start": "21:30", "end": "06:30", "shift_length_hours": 9},
     "tasks": ["T2", "T157", "T313"]},
    {"date": "2026-12-05", "day": "Sat", "shift": "OFF", "tasks": []}
  ]}
]
```

One entry per employee; every horizon date once; `"shift": "OFF"` is a day off; `tasks` are keys of the unique-task file. Unreadable files (not JSON, wrong shape, missing fields, empty list) are rejected **without** counting towards the day's submissions. Everything else is validated, recorded and shown with each broken rule (downloadable as CSV). "My submissions" keeps the history.

## Scoring

- Valid = no broken rule. Coverage = tasks fully staffed / all tasks in the unique-task file. Headcount = rosters with at least one shift.
- Per dataset: each team's best valid result; coverage ↓, headcount ↑, then earlier submission wins (run time isn't measured because only output files are uploaded).
- Overall: average coverage over all published datasets (none valid = 0%), then total headcount over datasets qualified on.

## Rules checked (`validate_roster.py`)

Every horizon date once per roster with the right weekday, unique roster ids; shift start/end outside the restricted windows (inclusive, cross midnight); allowed shift length matching the start–end span; minimum rest between shifts; weekly hours per 7-day week from the horizon start; days-off range and consecutive days off (full weeks); no tasks on a day off, unknown or duplicate tasks; each task fully inside its shift; no overlapping tasks and at least 5 minutes between tasks in a shift. Over-assigned tasks are a warning only.

Same validator from the command line:

```bash
python validate_roster.py --tasks unique_tasks.json --config run_configuration.json --roster roster.json
```

Uploaded rosters are validated in memory and **not stored**; only the scores and broken rules are saved. So results can't be rescored after a rule or dataset change (teams resubmit). Admin → Submissions has **Delete** to give a team back one submission for that day.

## Tests and sample data

```bash
python tools/make_sample.py sample_data/dataset_A            # synthetic dataset + naive valid roster
python tools/make_sample.py sample_data/dataset_B --cyclic --seed 11
python -m pytest -q tests
```

## Notes

- SQLite is fine for local use; the hosted app uses Postgres (`database_url`). `python -m pytest -q tests/test_store_postgres.py` with `PORTAL_TEST_DATABASE_URL` set checks a Postgres database without touching the app's tables.
- The quality bar against the best-known solution isn't implemented yet.
