"""Storage for teams, datasets, submissions, results and settings.

Everything, including the dataset JSON files, lives in one SQL database, so the
app keeps no state on the server's disk:

* Deployed: Postgres (e.g. Neon), from ``init(url)`` or ``$PORTAL_DATABASE_URL``.
  Streamlit Community Cloud wipes the app's disk on every restart, sleep and
  redeploy, so the deployed app must use this.
* Local default: SQLite at ``$PORTAL_DATA_DIR/portal.db`` (``./data/portal.db``).

SQL here must run on both SQLite and Postgres. Older SQLite databases that kept
dataset files under ``DATA_DIR/datasets/<name>/`` are upgraded by ``init()``.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa

DATA_DIR = os.environ.get("PORTAL_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB_PATH = os.path.join(DATA_DIR, "portal.db")
TZ = ZoneInfo(os.environ.get("PORTAL_TZ", "Asia/Kolkata"))

metadata = sa.MetaData()
sa.Table("teams", metadata,
         sa.Column("id", sa.Integer, primary_key=True),
         sa.Column("name", sa.Text, unique=True, nullable=False),
         sa.Column("code_salt", sa.Text, nullable=False),
         sa.Column("code_hash", sa.Text, nullable=False),
         sa.Column("created_at", sa.Text, nullable=False))
sa.Table("datasets", metadata,
         sa.Column("id", sa.Integer, primary_key=True),
         sa.Column("name", sa.Text, unique=True, nullable=False),
         sa.Column("time_limit_s", sa.Integer),
         sa.Column("active", sa.Integer, nullable=False, server_default="1"),
         sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
         sa.Column("created_at", sa.Text, nullable=False),
         sa.Column("tasks_json", sa.LargeBinary),   # unique-task file, as uploaded
         sa.Column("config_json", sa.LargeBinary),  # run configuration, as uploaded
         sa.Column("updated_at", sa.Text))          # changes whenever the files are replaced
submissions = sa.Table("submissions", metadata,
                       sa.Column("id", sa.Integer, primary_key=True),
                       sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id"), nullable=False),
                       sa.Column("submitted_at", sa.Text, nullable=False),
                       sa.Column("week_key", sa.Text, nullable=False),
                       sa.Column("note", sa.Text))
sa.Table("results", metadata,
         sa.Column("id", sa.Integer, primary_key=True),
         sa.Column("submission_id", sa.Integer, sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
         sa.Column("dataset_id", sa.Integer, sa.ForeignKey("datasets.id"), nullable=False),
         sa.Column("valid", sa.Integer, nullable=False),
         sa.Column("coverage", sa.Float, nullable=False),
         sa.Column("tasks_covered", sa.Integer, nullable=False),
         sa.Column("tasks_total", sa.Integer, nullable=False),
         sa.Column("headcount", sa.Integer, nullable=False),
         sa.Column("n_violations", sa.Integer, nullable=False),
         sa.Column("violations_json", sa.Text, nullable=False),
         sa.Column("warnings_json", sa.Text, nullable=False),
         sa.Column("by_resource_json", sa.Text, nullable=False))
sa.Table("settings", metadata,
         sa.Column("key", sa.Text, primary_key=True),
         sa.Column("value", sa.Text, nullable=False))

_engine: sa.Engine | None = None
_engine_url: str | None = None


def now() -> datetime:
    return datetime.now(TZ)


def week_key(dt: datetime) -> str:
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def day_key(dt: datetime) -> str:
    """Calendar date in TZ, e.g. 2026-12-03; matches the date part of ``submitted_at``."""
    return dt.astimezone(TZ).date().isoformat()


# ---- connection ------------------------------------------------------------ #
def normalize_url(url: str) -> str:
    """Use the psycopg 3 driver for Postgres URLs as Neon/Supabase print them (``postgres://``, ``postgresql://``)."""
    url = url.strip()
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def _make_engine(url: str) -> sa.Engine:
    if url.startswith("sqlite"):
        if url.startswith("sqlite:///") and url != "sqlite:///:memory:":
            os.makedirs(os.path.dirname(os.path.abspath(url[len("sqlite:///"):])), exist_ok=True)
        engine = sa.create_engine(url)

        @sa.event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):
            dbapi_conn.execute("PRAGMA foreign_keys = ON")
        return engine
    # Hosted Postgres closes idle connections (Neon also suspends when idle): check before use, recycle often.
    return sa.create_engine(url, pool_pre_ping=True, pool_recycle=300, pool_size=5, max_overflow=5)


def init(url: str | None = None) -> None:
    """Connect (once per process and URL), create missing tables, upgrade older SQLite databases.

    ``url``: SQLAlchemy/Postgres URL; else ``$PORTAL_DATABASE_URL``; else SQLite under ``DATA_DIR``.
    """
    global _engine, _engine_url
    url = normalize_url(url or os.environ.get("PORTAL_DATABASE_URL") or f"sqlite:///{DB_PATH}")
    if _engine is not None and url == _engine_url:
        return
    if _engine is not None:
        _engine.dispose()
    engine = _make_engine(url)
    metadata.create_all(engine)
    _upgrade(engine)
    _engine, _engine_url = engine, url


def _upgrade(engine: sa.Engine) -> None:
    """Add the dataset-file columns to databases made by older versions, and load their files from disk."""
    have = {c["name"] for c in sa.inspect(engine).get_columns("datasets")}
    with engine.begin() as c:
        for col, typ in (("tasks_json", "BLOB" if engine.dialect.name == "sqlite" else "BYTEA"),
                         ("config_json", "BLOB" if engine.dialect.name == "sqlite" else "BYTEA"),
                         ("updated_at", "TEXT")):
            if col not in have:
                c.execute(sa.text(f"ALTER TABLE datasets ADD COLUMN {col} {typ}"))
        for r in c.execute(sa.text("SELECT id, name, created_at FROM datasets WHERE tasks_json IS NULL")).mappings():
            d = os.path.join(DATA_DIR, "datasets", r["name"])
            try:
                with open(os.path.join(d, "tasks.json"), "rb") as f:
                    tasks = f.read()
                with open(os.path.join(d, "config.json"), "rb") as f:
                    config = f.read()
            except OSError:
                continue  # files gone: the dataset shows an error in Admin until it is uploaded again
            c.execute(sa.text("UPDATE datasets SET tasks_json=:t, config_json=:c, updated_at=:u WHERE id=:id"),
                      {"t": tasks, "c": config, "u": r["created_at"], "id": r["id"]})


@contextmanager
def conn():
    """A connection in a transaction (committed on success). Calls ``init()`` first if needed."""
    if _engine is None:
        init()
    with _engine.begin() as c:
        yield c


def _rows(c, sql: str, **params) -> list[dict]:
    return [dict(r) for r in c.execute(sa.text(sql), params).mappings()]


def _row(c, sql: str, **params) -> dict | None:
    r = c.execute(sa.text(sql), params).mappings().first()
    return dict(r) if r else None


# ---- settings -------------------------------------------------------------- #
def get_setting(key: str, default: str) -> str:
    with conn() as c:
        r = _row(c, "SELECT value FROM settings WHERE key=:k", k=key)
    return r["value"] if r else default


def set_setting(key: str, value: str) -> None:
    with conn() as c:
        c.execute(sa.text("INSERT INTO settings(key, value) VALUES(:k, :v) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value"), {"k": key, "v": value})


# ---- teams ----------------------------------------------------------------- #
def _hash(code: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", code.encode(), salt.encode(), 100_000).hex()


def add_team(name: str) -> str:
    """Create a team and return its access code (shown once)."""
    code = secrets.token_urlsafe(9)
    salt = secrets.token_hex(8)
    with conn() as c:
        c.execute(sa.text("INSERT INTO teams(name, code_salt, code_hash, created_at) VALUES(:n, :s, :h, :t)"),
                  {"n": name.strip(), "s": salt, "h": _hash(code, salt), "t": now().isoformat()})
    return code


def reset_code(team_id: int) -> str:
    code = secrets.token_urlsafe(9)
    salt = secrets.token_hex(8)
    with conn() as c:
        c.execute(sa.text("UPDATE teams SET code_salt=:s, code_hash=:h WHERE id=:id"),
                  {"s": salt, "h": _hash(code, salt), "id": team_id})
    return code


def check_team(name: str, code: str):
    with conn() as c:
        r = _row(c, "SELECT * FROM teams WHERE name=:n", n=name.strip())
    if r and secrets.compare_digest(_hash(code.strip(), r["code_salt"]), r["code_hash"]):
        return r
    return None


def list_teams() -> list[dict]:
    with conn() as c:
        return _rows(c, "SELECT id, name, created_at FROM teams ORDER BY name")


def delete_team(team_id: int) -> None:
    with conn() as c:
        c.execute(sa.text("DELETE FROM results WHERE submission_id IN "
                          "(SELECT id FROM submissions WHERE team_id=:id)"), {"id": team_id})
        c.execute(sa.text("DELETE FROM submissions WHERE team_id=:id"), {"id": team_id})
        c.execute(sa.text("DELETE FROM teams WHERE id=:id"), {"id": team_id})
    # files left by older versions that stored uploads
    shutil.rmtree(os.path.join(DATA_DIR, "submissions", f"team_{team_id}"), ignore_errors=True)


# ---- datasets -------------------------------------------------------------- #
_DATASET_COLS = "id, name, time_limit_s, active, sort_order, created_at, updated_at"


def add_dataset(name: str, tasks_bytes: bytes, config_bytes: bytes, time_limit_s: int | None, sort_order: int = 0):
    """Add a dataset, or replace the files and settings of the one with this name."""
    ts = now().isoformat()
    with conn() as c:
        c.execute(sa.text("""
            INSERT INTO datasets(name, time_limit_s, sort_order, created_at, tasks_json, config_json, updated_at)
            VALUES(:n, :tl, :so, :ts, :t, :c, :ts)
            ON CONFLICT(name) DO UPDATE SET time_limit_s=excluded.time_limit_s, sort_order=excluded.sort_order,
                tasks_json=excluded.tasks_json, config_json=excluded.config_json, updated_at=excluded.updated_at"""),
                  {"n": name, "tl": time_limit_s, "so": sort_order, "ts": ts, "t": tasks_bytes, "c": config_bytes})


def list_datasets(active_only: bool = False) -> list[dict]:
    """Dataset rows without the file contents (see ``dataset_data``)."""
    q = f"SELECT {_DATASET_COLS} FROM datasets" + (" WHERE active=1" if active_only else "") + " ORDER BY sort_order, name"
    with conn() as c:
        return _rows(c, q)


def set_dataset_active(ds_id: int, active: bool) -> None:
    with conn() as c:
        c.execute(sa.text("UPDATE datasets SET active=:a WHERE id=:id"), {"a": 1 if active else 0, "id": ds_id})


def dataset_data(name: str) -> tuple[bytes, bytes]:
    """(unique-task JSON, run-configuration JSON) as uploaded; ``ValueError`` if missing."""
    with conn() as c:
        r = _row(c, "SELECT tasks_json, config_json FROM datasets WHERE name=:n", n=name)
    if not r or r["tasks_json"] is None or r["config_json"] is None:
        raise ValueError(f"dataset {name!r} has no files; upload them again in Admin → Datasets")
    return bytes(r["tasks_json"]), bytes(r["config_json"])


# ---- submissions ----------------------------------------------------------- #
def _result_values(res) -> dict:
    """Result columns from a roster_rules.Result."""
    return {"valid": int(res.valid), "coverage": res.coverage, "tasks_covered": res.tasks_covered,
            "tasks_total": res.tasks_total, "headcount": res.headcount, "n_violations": res.n_violations,
            "violations_json": json.dumps(res.violations[:5000]), "warnings_json": json.dumps(res.warnings),
            "by_resource_json": json.dumps(res.by_resource)}


def submissions_on_day(team_id: int, day: str) -> int:
    """Submissions on a calendar day (``day_key``); ``submitted_at`` is stored in TZ."""
    with conn() as c:
        return c.execute(sa.text("SELECT COUNT(*) FROM submissions WHERE team_id=:id AND substr(submitted_at, 1, 10)=:d"),
                         {"id": team_id, "d": day}).scalar_one()


def record_submission(team_id: int, note: str, results: list[tuple[dict, object]]) -> int:
    """results: list of (dataset_row, roster_rules.Result). Only scores are stored, never the uploaded files."""
    ts = now()
    with conn() as c:
        sid = c.execute(sa.insert(submissions).values(team_id=team_id, submitted_at=ts.isoformat(),
                                                      week_key=week_key(ts), note=note)).inserted_primary_key[0]
        for ds, res in results:
            c.execute(sa.text("""
                INSERT INTO results(submission_id, dataset_id, valid, coverage, tasks_covered, tasks_total, headcount,
                                    n_violations, violations_json, warnings_json, by_resource_json)
                VALUES(:sid, :did, :valid, :coverage, :tasks_covered, :tasks_total, :headcount,
                       :n_violations, :violations_json, :warnings_json, :by_resource_json)"""),
                      {"sid": sid, "did": ds["id"], **_result_values(res)})
    return sid


def delete_submission(sid: int) -> None:
    with conn() as c:
        r = _row(c, "SELECT team_id FROM submissions WHERE id=:id", id=sid)
        c.execute(sa.text("DELETE FROM results WHERE submission_id=:id"), {"id": sid})
        c.execute(sa.text("DELETE FROM submissions WHERE id=:id"), {"id": sid})
    if r:  # files left by older versions that stored uploads
        shutil.rmtree(os.path.join(DATA_DIR, "submissions", f"team_{r['team_id']}", f"sub_{sid}"), ignore_errors=True)


def all_results() -> list[dict]:
    with conn() as c:
        return _rows(c, """
            SELECT r.*, s.team_id, s.submitted_at, s.week_key, s.note, t.name AS team, d.name AS dataset
            FROM results r JOIN submissions s ON s.id = r.submission_id
            JOIN teams t ON t.id = s.team_id JOIN datasets d ON d.id = r.dataset_id
            ORDER BY s.submitted_at DESC""")


def team_results(team_id: int) -> list[dict]:
    return [r for r in all_results() if r["team_id"] == team_id]


def list_submissions() -> list[dict]:
    with conn() as c:
        return _rows(c, """
            SELECT s.id, s.team_id, s.submitted_at, s.week_key, s.note, t.name AS team,
                   COUNT(r.id) AS n_datasets, COALESCE(SUM(r.valid), 0) AS n_valid
            FROM submissions s JOIN teams t ON t.id = s.team_id LEFT JOIN results r ON r.submission_id = s.id
            GROUP BY s.id, s.team_id, s.submitted_at, s.week_key, s.note, t.name
            ORDER BY s.submitted_at DESC""")
