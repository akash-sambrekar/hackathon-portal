# CLAUDE.md

Streamlit portal for a rostering hackathon (minimum ground-staff headcount). Each dataset is a unique-task JSON + a run-configuration JSON; teams upload one roster JSON per dataset (the `output_roster.json` format); the portal validates it with `validate_roster.py`, stores the results, and shows per-dataset and overall leaderboards. Two people maintain this repo, so keep changes small, tested, and explained in commit messages.

## Commands

Always call tools through `python -m`: on the maintainers' Windows machines, Application Control blocks the venv's `.exe` launchers (`streamlit.exe`, `pytest.exe`).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest

.\.venv\Scripts\python.exe -m streamlit run app.py          # app at http://localhost:8501
.\.venv\Scripts\python.exe -m pytest -q tests               # run before every commit
.\.venv\Scripts\python.exe validator.py tasks.json config.json shifts.csv assignments.csv   # old CSV validator (no longer used by the app)
.\.venv\Scripts\python.exe tools/make_sample.py sample_data/dataset_A                       # regenerate sample data
.\.venv\Scripts\python.exe tools/make_sample.py sample_data/dataset_B --cyclic --seed 11
.\.venv\Scripts\python.exe task_builder/build_unique_tasks.py                         # turnarounds -> unique tasks JSON (reads task_builder/config.ini)
.\.venv\Scripts\python.exe validate_roster.py                                      # validate the [roster] named in task_builder/config.ini; writes <roster>_validation_report.json
.\.venv\Scripts\python.exe validate_roster.py --roster R.json --json report.json    # other roster; report to the path given
```

## Layout

| File | Role |
|---|---|
| `app.py` | Streamlit UI. Sidebar radio over `PAGES`: Leaderboards, Submit, My submissions, Admin (tabs: Teams, Datasets, Submissions, Settings). |
| `roster_rules.py` | **What the app calls to validate.** Glue around `validate_roster.py`: `load_dataset(tasks, config)` → `Dataset` (run config must list exactly one resource), `check_format(bytes)` (raises `FormatError`), `evaluate(ds, roster)` → `Result` with the fields `store.py` and `leaderboard.py` use. |
| `validator.py` | The old CSV rules (`shifts.csv` + `assignments.csv`). No longer used by the app; kept with its tests and `sample_data/`. |
| `leaderboard.py` | Ranking (pandas). `per_dataset()` and `overall()`. |
| `store.py` | SQLAlchemy storage for teams, datasets (including their JSON files), submissions, results, settings: Postgres (Neon) when deployed, SQLite under `DATA_DIR` locally. |
| `tests/test_roster_rules.py` | Tests for `roster_rules.py` (inline data from `test_validate_roster.py`), a store round trip (checks nothing but the database is written), dataset replace, upgrading an old file-based SQLite database, URL handling, the daily limit, and the real DRB roster (skipped if absent). |
| `tests/test_store_postgres.py` | `store.py` against real Postgres, in a throwaway schema it drops afterwards. Skipped unless `PORTAL_TEST_DATABASE_URL` is set. |
| `tests/test_validator.py` | Tests for the old CSV `validator.py`, on `sample_data/dataset_A` (standard) and `dataset_B` (CYCLIC). |
| `tools/make_sample.py` | Generates a synthetic dataset plus a naive valid roster. |
| `validate_roster.py` | Validates an optimiser roster (`output_roster.json`) against the run configuration and the unique-task file. See "Roster validator" below. Not the portal's `validator.py`. |
| `tests/test_validate_roster.py` | One test per roster rule (inline data); the last test checks the real roster and is skipped if the files are absent. |
| `task_builder/build_unique_tasks.py` | Standalone: expands a task-data JSON (e.g. `task_data_DRB.json`) into one unique task per (turnaround, task) pair. See below. |
| `task_builder/readers.py` | Typed readers that ignore unknown fields: `read_run_config()` → `RunConfig`, `read_unique_tasks()` → `UniqueTaskFile`, `read_rosters()` → `list[Roster]`. `build_unique_tasks.py` reads the run configuration through it. |
| `tests/test_readers.py` | Tests for the readers. The last test loads the real `task_builder/data/` files and is skipped if they're absent. |
| `task_builder/config.ini` | One `[data] folder` (all inputs read from it, all outputs written to it), then input file, output suffix, `[resource]` (run-configuration file, grid, `include_soft`; `name` only if the run config lists several resources) for `build_unique_tasks.py`, plus `[roster]` (folder/file) for `validate_roster.py`, which takes all its inputs from here. |
| `task_builder/data/` | Input and reference files. Not the git-ignored top-level `data/`, which is the portal's runtime `DATA_DIR`. |
| `task_builder/data/task_data_DRB.json` | Turnwise task input for DRB. |
| `task_builder/data/wfo_run_configuration 36.json` | DRB run configuration (DRB's shift rules). |
| `task_builder/data/RUH/` | RUH inputs (`task_data_RUH.json`, `wfo_run_configuration 38.json`) and the builder output `task_data_RUH_unique_tasks.json` (2164 tasks). |
| `task_builder/data/CLN/` | CLN inputs (`task_data 64.json`, `wfo_run_configuration 44.json`) and builder output `task_data 64_unique_tasks.json` (1578 tasks). `config.ini` currently points here; no CLN roster yet. |
| `task_builder/data/task_data_DRB_unique_tasks.json` | DRB builder output; with `output_roster.json` it is the DRB input for `validate_roster.py`. |
| `task_builder/data/output_roster_validation_report.json` | Report written by `validate_roster.py` (regenerated on every run). |
| `task_builder/data/output_roster.json` | Optimiser roster to validate. Task ids are keys of `task_data_DRB_unique_tasks.json`. |
| `task_builder/data/output_rosters_old.json` | The same roster with the UI's own task ids (keys of `Shift_Task_View.json` `tasks_details`). |
| `task_builder/data/Shift_Task_View.json` | UI output for DRB (`tasks_details`, `rosters`), the reference for checking the builder. |
| `tests/test_build_unique_tasks.py` | Tests for the unique-task builder (inline data, no files needed). |

## Unique task builder (`task_builder/`)

- Input: a JSON with `PlanningHorizon`, `Turnarounds` (each lists template ids in `Tasks`) and `Tasks` (templates: `Resource`, `Service`, `Start`, `End`, `DemandDateDelta`, `NumResources`).
- Output: `{"PlanningHorizon": ..., "UniqueTasks": {"T1": {...}, ...}}`, keyed `T1..Tn` in turnaround order, then the turnaround's task order. Fields: `unique_turn_id`, `task_id`, `turn_id`, `service`, `start_time`, `end_time`, `date` (= reference date + `DemandDateDelta`, the start date; reference date is the date of `ScheduledArrivalTime` if the turn has an arrival flight, else of `ScheduledDepartureTime`, and also falls back to departure when the arrival time is blank, e.g. `BASE` turns), `demand` (= `NumResources`) (no `category` field; categories below are internal). If `end_time <= start_time` the task ends the next day.
- `config.ini` has a single `[data] folder` (relative to the config file's folder) holding the input, run configuration and roster; the unique-task output (`<input stem><suffix>.json`) and the validation report are written there too. Use `--config other.ini` for another dataset.
- Filtering follows the UI's task-creation logic (the `TASK_CREATION_LOGIC.md` it was built from is no longer in the repo) and runs only when `config.ini` has a `[resource]` section (no section = every occurrence):
  - Shift config (start/end restriction windows, shift lengths) comes from the run-configuration JSON in `[resource] run_config_file`, under `resources[]`. The resource is the run config's only one (or `[resource] name` when it lists several; unknown name = error).
  - Only templates whose `Resource` equals that resource name exactly.
  - Planning weeks = ceil(horizon days / 7) from the horizon start date. Earlier dates are dropped; dates inside the weeks are `normal`.
  - The extra day (first day after the last week) uses the shift config. Start at or before the carryover cutoff = `hard`. After the cutoff and ending by the soft bound = `soft`. Anything else, and every extra-day task when there are no start restrictions, is dropped. Later dates are dropped.
  - Carryover cutoff = first grid slot after the earliest start-restriction window (window ends inclusive). Soft bound = latest legal start before a midnight-wrapping window + the longest shift length.
  - The UI reports soft tasks only when it covered them; `include_soft = false` leaves them out.
- DRB check: from `wfo_run_configuration 36.json` (start restriction 23:30-05:30, end restriction 23:30-04:00, shifts 9/10 h, no overtime policy), the cutoff is 06:00 and the soft bound is 09:00. Output is then 805 tasks (787 normal, 17 hard, 1 soft), identical to `Shift_Task_View.json` `tasks_details`. Numbering differs, so compare on `unique_turn_id` + `task_id` + `date`.
- Readers (`readers.py`) take a path, JSON text, bytes or parsed data. They keep only the fields they model, so extra fields (full UI run config, UI `coverage`/`status`, roster `employee_code`/`ot_hours`) are ignored. A missing required field raises `ValueError` naming the file and field. Run config requires the horizon, `resources[].resource`, `shift_policy.daily.shift_lengths` and `shift_policy.weekly.max_working_hours`; restrictions, days off, rest and `consecutive_day_off` default to none/0/7/0/false. Rosters: `"shift": "OFF"` is a day off (null or absent still read as off for older files; any other text is an error). Tasks on a day off and duplicate `roster_id`s are kept as given, so `validate_roster.py` can report them.
- An unknown task id, or a turnaround with neither arrival nor departure time, is an error (no output written).

## Roster validator (`validate_roster.py`)

- Inputs: unique tasks, run configuration, roster, all read with `task_builder/readers.py`. Paths come from `task_builder/config.ini` via `build_unique_tasks.read_paths()`: tasks = builder output (`[output]`), run config = `[resource]`, roster = `[roster]`, resource = `[resource] name` or the run config's only resource. `--ini` picks another config; `--tasks/--config/--roster/--resource` override single entries.
- Violations, each a `Violation(rule, message, roster_id, date, task)` (the `rule` labels are what tests assert on):
  - Roster shape: `Roster days` (each horizon date exactly once, weekday matches, unique `roster_id`).
  - Per shift: `Shift start window` and `Shift end window` (inside a restriction window, bounds inclusive); `Shift length` (not an allowed length, or start-to-end span differs from `shift_length_hours`); `Minimum rest` (end of one shift to start of the next, across the whole horizon, so week boundaries are checked too).
  - Per 7-day week from the horizon start: `Weekly hours` (every week); `Days off` and `Consecutive days off` (full weeks only; the second only when `consecutive_day_off` is true).
  - Tasks: `Tasks on day off`, `Unknown task`, `Duplicate task`, `Task outside shift` (bounds inclusive), `Task overlap` (same shift), `Task gap` (less than `--min-task-gap` minutes, default 5, between one task's end and the next task's start in the same shift; exactly 5 is fine).
- Warnings, which don't make the roster invalid: `Task over-assigned` (more staff than `demand`) and `Horizon mismatch`. Under-staffed and unassigned tasks only appear in the summary.
- Summary (`Report.stats`; printed and in the JSON report):
  - `tasks`: total, assigned (at least one person), unassigned, fully/partially staffed.
  - `resources`: required = sum of `demand`; assigned = staff given, capped at each task's demand; unassigned = required - assigned; over_assigned = extra staff.
  - `rosters`: rosters, headcount (rosters with a shift), shifts.
  - `utilization`: available hours = headcount x `max_working_hours` x horizon days / 7; task hours = task durations summed over every assignment; `utilization_pct` = task / available hours; `shift_utilization_pct` = task / rostered shift hours.
- JSON report: `<roster stem>_validation_report.json` next to the roster, or `--json PATH`. It holds `inputs` (paths relative to the repo, `min_task_gap_minutes`), `resource`, `valid`, `stats`, `violations`, `warnings`.
- A shift or task ends the next day when its end is at or before its start. Exit codes: 0 valid, 1 violations, 2 unreadable input.
- Current DRB roster: VALID, headcount 51, 788/805 tasks fully staffed, 17 unassigned (the UI's `UNASSIGNED`); resources 1555/1588 (33 unassigned); utilization 40.5% (2974.58 task h of 7344 h = 51 x 48 x 3). It sits exactly on the limits for rest (12 h), weekly hours (48 h), task-at-shift-boundary and the 5-minute task gap (34 pairs), so inclusive bounds matter.
- Adding a rule: emit a `Violation` in `validate()`, add a mutation case to `test_rule_detected`, and update the module docstring and this list.

## Competition rules (`roster_rules.py` + `validate_roster.py`)

- Dataset (Admin → Datasets): a unique-task JSON (`task_data_<RES>_unique_tasks.json`) and a run configuration (`wfo_run_configuration <n>.json`) listing exactly one resource. Both files are stored as uploaded in the `datasets` table (`tasks_json`, `config_json`); `updated_at` changes when they are replaced, which reloads the app's cached copy.
- Submission: one roster JSON per dataset. It is validated in memory and **never written to disk** (to avoid data pile-up); only the result row is stored. Changing the roster format breaks every participant's output, so treat it as a breaking change.
- A roster is **valid** only if `validate_roster.validate()` reports zero violations. `roster_rules.FormatError` is only for files that can't be read at all (not JSON, wrong shape, missing required field, empty list). The app rejects those *without* counting them towards the team's daily limit.
- Stored violations are `validate_roster.Violation` dicts (`rule, message, roster_id, date, task`); the first 5000 are kept, `n_violations` is the full count. The `validate_roster` summary (`stats`) is stored inside `by_resource_json` under the resource name and shown as metrics.
- There is no Rescore: with no stored rosters, results keep the score they got at submission time. Datasets in the old format show an error in Admin → Datasets.

**Adding or changing a rule:** follow "Adding a rule" under the roster validator above. Results already recorded are not re-checked; tell teams to resubmit if scores should reflect the new rule.

## Scoring (`leaderboard.py`)

- Coverage = tasks fully staffed / all tasks in the unique-task file (including the extra-day hard/soft tasks). Headcount = rosters with at least one shift. Both come from `validate_roster`'s summary via `roster_rules.evaluate()`.
- Per dataset: each team's best valid result, ranked by coverage desc, then headcount asc, then earlier submission.
- Overall: average coverage over **active** datasets (no valid result counts as 0%), then total headcount over the datasets the team qualified on, then the latest counted submission time.
- If you change scoring, update both the module docstring and the README "Scoring" section.

## Storage and config (`store.py`)

- Database: `database_url` in `.streamlit/secrets.toml` (passed to `store.init()` by `app.py`), else `$PORTAL_DATABASE_URL`, else SQLite at `DATA_DIR/portal.db` (`DATA_DIR` = `$PORTAL_DATA_DIR` or `./data`). `postgres://`/`postgresql://` URLs are switched to the psycopg 3 driver (`store.normalize_url`).
- The app writes nothing to disk except that local SQLite file: dataset files live in the database and uploaded rosters are not stored. `init()` upgrades older SQLite databases (adds the dataset-file columns and loads files from `DATA_DIR/datasets/<name>/`). A `submissions/` folder only exists from older versions; deleting a submission or team removes its files.
- All SQL must run on **both SQLite and Postgres**: named `:params` via `sa.text`, list every non-aggregated column in `GROUP BY`, no SQLite-only functions. Run `tests/test_store_postgres.py` against a Postgres URL after changing SQL.
- Schema is the SQLAlchemy `metadata` in `store.py`; `create_all` only creates missing tables. Adding a column needs an `ALTER TABLE` step in `store._upgrade()`, or existing databases (local and Neon) will break.
- Always use parameterised SQL (`?` placeholders).
- Submission limit is per team per calendar day (00:00 to 23:59) in `$PORTAL_TZ` (default `Asia/Kolkata`), counted on the date part of `submitted_at` (`store.submissions_on_day`). Settings: `daily_limit` (default 10) and `open`. The old `weekly_limit` setting is ignored; `week_key` is still written to `submissions` and shown in Admin.
- Team access codes are stored only as salted PBKDF2 hashes; the plain code is shown once.
- Admin password: `admin_password` in `.streamlit/secrets.toml`, falling back to the `PORTAL_ADMIN_PASSWORD` env var.

## Deployment

- Hosted on Streamlit Community Cloud from `main`; every push to `main` redeploys. Use a branch and a PR for anything not ready.
- Community Cloud's disk is **wiped** on restart, sleep, or redeploy, so the deployed app keeps all data in **Neon Postgres**. Without `database_url` it would silently fall back to SQLite on that disk and lose everything again.
- The deployed `admin_password` and `database_url` are set in the Community Cloud app's **Secrets** settings, not in the repo.

## Don'ts

- Never commit `.streamlit/secrets.toml`, `.env`, `data/`, a database URL, or any `*.db` (all git-ignored). Never put passwords or team codes in code, docs, or commit messages.
- Don't add Streamlit-specific code to `validate_roster.py`, `roster_rules.py` or `validator.py`: they must run without Streamlit.
- Don't add dependencies without adding them to `requirements.txt`.
