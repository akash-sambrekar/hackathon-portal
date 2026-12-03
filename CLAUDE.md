# CLAUDE.md

Streamlit portal for a rostering hackathon (minimum ground-staff headcount). Teams upload `shifts.csv` + `assignments.csv` per dataset; the portal validates them against the dataset's rules, stores the results, and shows per-dataset and overall leaderboards. Two people maintain this repo, so keep changes small, tested, and explained in commit messages.

## Commands

Always call tools through `python -m`: on the maintainers' Windows machines, Application Control blocks the venv's `.exe` launchers (`streamlit.exe`, `pytest.exe`).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest

.\.venv\Scripts\python.exe -m streamlit run app.py          # app at http://localhost:8501
.\.venv\Scripts\python.exe -m pytest -q tests               # run before every commit
.\.venv\Scripts\python.exe validator.py tasks.json config.json shifts.csv assignments.csv   # CLI validator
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
| `validator.py` | **The competition rules.** Pure Python, no Streamlit; also a standalone CLI shared with participants. `load_dataset()` → `Dataset`; `validate()` → `Result`. |
| `leaderboard.py` | Ranking (pandas). `per_dataset()` and `overall()`. |
| `store.py` | SQLite + files under `DATA_DIR` (teams, datasets, submissions, results, settings). |
| `tests/test_validator.py` | Pytest suite built on `sample_data/dataset_A` (standard) and `dataset_B` (CYCLIC). |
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

## Competition rules (`validator.py`)

- Each broken rule is a `Violation(rule, message, resource=, employee=, date=)`. The `rule` string (e.g. `"Shift length"`, `"Minimum rest"`, `"Weekly hours"`) is the label participants see and that tests assert on, so don't rename existing labels casually.
- A roster is **valid** only if it has zero violations. `FormatError` is only for files that can't be read at all (missing columns, empty, half a pair). The app rejects those *without* using up the team's weekly slot.
- Input columns are fixed: `SHIFT_COLUMNS` and `ASSIGN_COLUMNS` at the top of `validator.py`. Changing them breaks every participant's output, so treat that as a breaking change.
- Per-resource parameters (shift lengths, forbidden windows, weekly hours, days off, rest, …) come from the dataset's config JSON via `ResourceRules`, not from constants in the code.

**Adding or changing a rule:**
1. Edit `validate()` in `validator.py` and emit a `Violation` with a clear `rule` label.
2. Add a test in `tests/test_validator.py`: copy the pattern of mutating the baseline `shifts`/`assigns` fixtures, then `assert "<Rule label>" in rules(r)`. Also check `test_baseline_valid` and `test_cyclic_baseline_valid` still pass; if they don't, the sample roster in `tools/make_sample.py` needs updating too.
3. Update the "Rules checked" list in `README.md`.
4. After deploying, an organiser must click **Admin → Submissions → Rescore** so stored submissions are re-checked with the new rule.

## Scoring (`leaderboard.py`)

- Coverage = tasks fully staffed / tasks starting inside the horizon. Headcount = distinct employees.
- Per dataset: each team's best valid result, ranked by coverage desc, then headcount asc, then earlier submission.
- Overall: average coverage over **active** datasets (no valid result counts as 0%), then total headcount over the datasets the team qualified on, then the latest counted submission time.
- If you change scoring, update both the module docstring and the README "Scoring" section.

## Storage and config (`store.py`)

- `DATA_DIR` = `$PORTAL_DATA_DIR` or `./data`; it holds `portal.db`, `datasets/<name>/{tasks,config}.json`, and `submissions/team_<id>/sub_<id>/<dataset>/*.csv`.
- Schema is `CREATE TABLE IF NOT EXISTS` with no migrations. Adding a column needs an explicit `ALTER TABLE` path, or existing databases will break.
- Always use parameterised SQL (`?` placeholders).
- Weeks are ISO weeks (Mon 00:00 to Sun 23:59) in `$PORTAL_TZ` (default `Asia/Kolkata`). Settings: `weekly_limit` (default 1) and `open`.
- Team access codes are stored only as salted PBKDF2 hashes; the plain code is shown once.
- Admin password: `admin_password` in `.streamlit/secrets.toml`, falling back to the `PORTAL_ADMIN_PASSWORD` env var.

## Deployment

- Hosted on Streamlit Community Cloud from `main`; every push to `main` redeploys. Use a branch and a PR for anything not ready.
- Community Cloud storage is **ephemeral**: `data/` (teams, datasets, submissions) is wiped on restart, sleep, or redeploy. Don't rely on it for the real event without a persistent host or an external database.
- The deployed admin password is set in the Community Cloud app's **Secrets** settings, not in the repo.

## Don'ts

- Never commit `.streamlit/secrets.toml`, `.env`, `data/`, or any `*.db` (all git-ignored). Never put passwords or team codes in code, docs, or commit messages.
- Don't add Streamlit-specific code to `validator.py`: participants run it on its own.
- Don't add dependencies without adding them to `requirements.txt`.
