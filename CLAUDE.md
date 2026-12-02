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
