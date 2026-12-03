"""Portal glue around validate_roster: dataset loading, roster format check, scoring, storage."""

import copy
import importlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import roster_rules as rr  # noqa: E402
from test_validate_roster import CONFIG, TASKS, _roster  # noqa: E402

DATA = os.path.join(ROOT, "task_builder", "data")


def _bytes(obj) -> bytes:
    return json.dumps(obj).encode()


def _ds():
    return rr.load_dataset(_bytes(TASKS), _bytes(CONFIG))


def test_load_dataset():
    ds = _ds()
    assert (ds.resource, ds.n_tasks, ds.n_days) == ("DRB", 6, 7)


def test_load_dataset_needs_one_resource():
    cfg = copy.deepcopy(CONFIG)
    cfg["resources"].append({**copy.deepcopy(cfg["resources"][0]), "resource": "RUH"})
    with pytest.raises(ValueError, match="exactly one resource"):
        rr.load_dataset(_bytes(TASKS), _bytes(cfg))


def test_load_dataset_needs_tasks():
    with pytest.raises(ValueError, match="no tasks"):
        rr.load_dataset(_bytes({"UniqueTasks": {}}), _bytes(CONFIG))


@pytest.mark.parametrize("data", [b"", b"not json", b"{}", b"[]", b'[{"days": []}]', b"\xff\xfe\x00"])
def test_check_format_rejects(data):
    with pytest.raises(rr.FormatError):
        rr.check_format(data)


def test_evaluate_valid():
    r = rr.evaluate(_ds(), _bytes([_roster()]))
    assert r.valid and r.n_violations == 0 and r.violations == []
    # T1, T2 fully staffed of 6 tasks; one roster with shifts
    assert (r.tasks_covered, r.tasks_total, r.headcount) == (2, 6, 1)
    assert r.coverage == pytest.approx(2 / 6)
    assert r.by_resource["DRB"]["stats"]["tasks"]["fully_staffed"] == 2


def test_evaluate_invalid_keeps_violations():
    roster = _roster()
    roster["days"][0]["tasks"].append("T99")
    r = rr.evaluate(_ds(), _bytes([roster]))
    assert not r.valid and r.n_violations == 1
    assert r.violations[0]["rule"] == "Unknown task" and r.violations[0]["roster_id"] == 1
    json.dumps(r.violations)  # stored as JSON


def test_store_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("PORTAL_DATA_DIR", str(tmp_path))
    import store
    store = importlib.reload(store)
    store.init()
    store.add_team("A")
    store.add_dataset("D1", _bytes(TASKS), _bytes(CONFIG), None)
    team = store.list_teams()[0]
    ds_row = store.list_datasets()[0]
    rb = _bytes([_roster()])
    res = rr.evaluate(rr.load_dataset(*store.dataset_files("D1")), rb)
    store.record_submission(team["id"], "", [(ds_row, res)])
    row = store.all_results()[0]
    assert (row["valid"], row["tasks_covered"], row["tasks_total"], row["headcount"]) == (1, 2, 6, 1)
    # the uploaded roster is not written anywhere: only the database and the dataset files exist
    assert not (tmp_path / "submissions").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["datasets", "portal.db"]
    monkeypatch.delenv("PORTAL_DATA_DIR")
    importlib.reload(store)


def test_daily_submission_count(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setenv("PORTAL_DATA_DIR", str(tmp_path))
    import store
    store = importlib.reload(store)
    store.init()
    store.add_team("A")
    store.add_team("B")
    a, b = (t["id"] for t in store.list_teams())
    # 23:59 and 00:01 local time fall on different days
    times = iter([datetime(2026, 12, 3, 23, 59, tzinfo=store.TZ), datetime(2026, 12, 4, 0, 1, tzinfo=store.TZ),
                  datetime(2026, 12, 4, 12, 0, tzinfo=store.TZ), datetime(2026, 12, 4, 13, 0, tzinfo=store.TZ)])
    monkeypatch.setattr(store, "now", lambda: next(times))
    for team in (a, a, a, b):
        store.record_submission(team, "", [])
    assert store.submissions_on_day(a, "2026-12-03") == 1
    assert store.submissions_on_day(a, "2026-12-04") == 2
    assert store.submissions_on_day(b, "2026-12-04") == 1
    # a UTC time is counted on its local (TZ) date
    local = datetime(2026, 12, 3, 23, 0, tzinfo=store.TZ)
    assert store.day_key(local.astimezone(timezone.utc)) == "2026-12-03"
    assert store.day_key(local + timedelta(hours=2)) == "2026-12-04"
    monkeypatch.delenv("PORTAL_DATA_DIR")
    importlib.reload(store)


def test_real_drb_roster():
    paths = [os.path.join(DATA, f) for f in
             ("task_data_DRB_unique_tasks.json", "wfo_run_configuration 36.json", "output_roster.json")]
    if not all(os.path.exists(p) for p in paths):
        pytest.skip("DRB files not present")
    r = rr.evaluate(rr.load_dataset(paths[0], paths[1]), paths[2])
    assert r.valid
    assert (r.tasks_covered, r.tasks_total, r.headcount) == (788, 805, 51)
