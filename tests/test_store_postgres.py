"""store.py against a real Postgres (e.g. Neon). Skipped unless PORTAL_TEST_DATABASE_URL is set.

Runs inside a new, randomly named schema that is dropped afterwards, so it never touches the
app's own tables, even when pointed at the production database:

    $env:PORTAL_TEST_DATABASE_URL = "postgresql://..."; python -m pytest -q tests/test_store_postgres.py
"""

import importlib
import json
import os
import secrets
import sys
from urllib.parse import quote

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import roster_rules as rr  # noqa: E402
from test_validate_roster import CONFIG, TASKS, _roster  # noqa: E402

URL = os.environ.get("PORTAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="PORTAL_TEST_DATABASE_URL not set")


@pytest.fixture
def pg_store():
    import sqlalchemy as sa
    import store
    store = importlib.reload(store)
    base = store.normalize_url(URL)
    schema = f"portal_test_{secrets.token_hex(4)}"
    admin = sa.create_engine(base)
    with admin.begin() as c:
        c.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    sep = "&" if "?" in base else "?"
    store.init(f"{base}{sep}options={quote(f'-csearch_path={schema}')}")
    try:
        yield store
    finally:
        store._engine.dispose()
        with admin.begin() as c:
            c.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
        importlib.reload(store)


def _bytes(obj) -> bytes:
    return json.dumps(obj).encode()


def test_postgres_round_trip(pg_store):
    store = pg_store
    store.set_setting("daily_limit", "3")
    store.set_setting("daily_limit", "4")
    assert store.get_setting("daily_limit", "10") == "4"
    code = store.add_team("A")
    assert store.check_team("A", code)["name"] == "A"
    store.add_dataset("D1", _bytes(TASKS), _bytes(CONFIG), 600)
    store.add_dataset("D1", _bytes(TASKS), _bytes(CONFIG), 300)  # replace
    (ds_row,) = store.list_datasets(active_only=True)
    assert ds_row["time_limit_s"] == 300
    team = store.list_teams()[0]
    res = rr.evaluate(rr.load_dataset(*store.dataset_data("D1")), _bytes([_roster()]))
    sid = store.record_submission(team["id"], "first", [(ds_row, res)])
    row = store.all_results()[0]
    assert (row["valid"], row["tasks_covered"], row["tasks_total"], row["headcount"]) == (1, 2, 6, 1)
    sub = store.list_submissions()[0]
    assert (sub["id"], sub["team"], sub["n_datasets"], sub["n_valid"]) == (sid, "A", 1, 1)
    assert store.submissions_on_day(team["id"], store.day_key(store.now())) == 1
    store.delete_submission(sid)
    assert store.all_results() == []
    store.delete_team(team["id"])
    assert store.list_teams() == []
