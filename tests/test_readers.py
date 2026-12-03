import copy
import json
import os
import sys
from datetime import date, datetime

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TB = os.path.join(ROOT, "task_builder")
sys.path.insert(0, TB)
import readers  # noqa: E402

RUN_CONFIG = {
    "PlanningHorizonStart": "2026-11-30T00:00:00",
    "PlanningHorizonEnd": "2026-12-20T23:59:59",
    "resources": [{
        "resource": "DRB",
        "shift_configuration": {
            "shift_restrictions": {
                "shift_start_restrictions": [{"start_time": "23:30", "end_time": "05:30"}],
                "shift_end_restrictions": [{"start_time": "23:30", "end_time": "04:00"}],
            },
            "shift_policy": {
                "daily": {"shift_lengths": [9, 10]},
                "weekly": {"max_working_hours": 48, "min_days_off": 2, "max_days_off": 2,
                           "minimum_rest_between_consecutive_shifts": 12},
            },
            "consecutive_day_off": True,
        },
    }],
}


def _with_extras(cfg):
    """The full UI run configuration: same data plus fields the reader doesn't use."""
    full = copy.deepcopy(cfg)
    full.update(utilization_type="NONE", schedule_type="IRREGULAR", annual_leave_accrual="24",
                absenteeism_percentage=0.0)
    r = full["resources"][0]
    r.update(resource_tag="DYNAMIC", rostering_mode="FREE")
    sc = r["shift_configuration"]
    sc["shift_policy"]["daily"]["include_30_min_increments"] = False
    sc["briefing_policy"] = {"briefing_time_minutes": 0, "debriefing_time_minutes": 0}
    sc["enable_calendar_day_off"] = False
    sc["shift_restrictions"]["shift_start_restrictions"][0]["note"] = "extra"
    return full


# --------------------------------------------------------------------------- run configuration

def test_read_run_config():
    rc = readers.read_run_config(RUN_CONFIG)
    assert (rc.horizon_start, rc.horizon_end) == (datetime(2026, 11, 30), datetime(2026, 12, 20, 23, 59, 59))
    drb = rc.resource("DRB")
    assert drb.shift_start_restrictions == [readers.TimeWindow("23:30", "05:30")]
    assert drb.shift_end_restrictions == [readers.TimeWindow("23:30", "04:00")]
    assert drb.shift_start_restrictions[0].wraps_midnight
    assert (drb.shift_start_restrictions[0].start_minutes, drb.shift_start_restrictions[0].end_minutes) == (1410, 330)
    assert drb.shift_lengths_hours == [9, 10]
    assert (drb.max_working_hours, drb.min_days_off, drb.max_days_off, drb.min_rest_hours) == (48, 2, 2, 12)
    assert drb.consecutive_day_off is True


def test_read_run_config_ignores_extra_fields():
    assert readers.read_run_config(_with_extras(RUN_CONFIG)) == readers.read_run_config(RUN_CONFIG)


def test_read_run_config_optional_fields_default():
    cfg = copy.deepcopy(RUN_CONFIG)
    sc = cfg["resources"][0]["shift_configuration"]
    del sc["shift_restrictions"], sc["consecutive_day_off"]
    sc["shift_policy"]["weekly"] = {"max_working_hours": 40}
    drb = readers.read_run_config(cfg).resource("DRB")
    assert (drb.shift_start_restrictions, drb.shift_end_restrictions) == ([], [])
    assert (drb.min_days_off, drb.max_days_off, drb.min_rest_hours, drb.consecutive_day_off) == (0, 7, 0, False)


@pytest.mark.parametrize("mutate, message", [
    (lambda c: c.pop("PlanningHorizonStart"), "PlanningHorizonStart"),
    (lambda c: c["resources"][0]["shift_configuration"]["shift_policy"]["daily"].pop("shift_lengths"),
     "shift_lengths"),
    (lambda c: c["resources"][0]["shift_configuration"]["shift_policy"]["weekly"].pop("max_working_hours"),
     "max_working_hours"),
    (lambda c: c["resources"][0]["shift_configuration"]["shift_restrictions"]["shift_start_restrictions"][0]
     .update(start_time="25:00"), "HH:MM"),
    (lambda c: c["resources"].append(copy.deepcopy(c["resources"][0])), "listed twice"),
])
def test_read_run_config_errors(mutate, message):
    cfg = copy.deepcopy(RUN_CONFIG)
    mutate(cfg)
    with pytest.raises(ValueError, match=message):
        readers.read_run_config(cfg)


def test_unknown_resource():
    with pytest.raises(ValueError, match="not in run configuration"):
        readers.read_run_config(RUN_CONFIG).resource("drb")


def test_reads_path_and_json_text(tmp_path):
    p = tmp_path / "run config.json"
    p.write_text(json.dumps(RUN_CONFIG), encoding="utf-8")
    expected = readers.read_run_config(RUN_CONFIG)
    assert readers.read_run_config(str(p)) == expected
    assert readers.read_run_config(p) == expected
    assert readers.read_run_config(json.dumps(RUN_CONFIG)) == expected
    with pytest.raises(FileNotFoundError):
        readers.read_run_config(str(tmp_path / "missing.json"))


# --------------------------------------------------------------------------- unique tasks

TASKS = {
    "PlanningHorizon": {"PlanningHorizonStart": "2026-11-30T00:00:00", "PlanningHorizonEnd": "2026-12-20T23:59:59"},
    "UniqueTasks": {
        "T1": {"unique_turn_id": 1, "task_id": 1, "turn_id": "CX663/660", "service": "DRB",
               "start_time": "00:05", "end_time": "02:10", "date": "2026-11-30", "demand": 2},
        "T2": {"unique_turn_id": 667, "task_id": 48, "turn_id": "LX154/155", "service": "DRB",
               "start_time": "22:45", "end_time": "01:35", "date": "2026-11-30", "demand": 1,
               "coverage": 1, "status": "COMPLETE"},  # extra fields, as in the UI's tasks_details
    },
}


def test_read_unique_tasks():
    f = readers.read_unique_tasks(TASKS)
    assert (f.horizon_start, f.horizon_end) == (datetime(2026, 11, 30), datetime(2026, 12, 20, 23, 59, 59))
    assert list(f.tasks) == ["T1", "T2"]
    assert f.tasks["T1"] == readers.UniqueTask("T1", 1, 1, "CX663/660", "DRB", "00:05", "02:10",
                                               date(2026, 11, 30), 2)
    assert f.tasks["T2"].demand == 1 and not hasattr(f.tasks["T2"], "status")


def test_read_unique_tasks_bare_mapping():
    f = readers.read_unique_tasks(TASKS["UniqueTasks"])
    assert f.horizon_start is None and len(f.tasks) == 2


def test_read_unique_tasks_missing_field():
    bad = copy.deepcopy(TASKS)
    del bad["UniqueTasks"]["T2"]["demand"]
    with pytest.raises(ValueError, match="T2: missing required field 'demand'"):
        readers.read_unique_tasks(bad)


# --------------------------------------------------------------------------- rosters

ROSTERS = [
    {"roster_id": 1, "employee_code": None, "days": [
        {"date": "2026-11-30", "day": "Mon", "shift": {"start": "21:30", "end": "06:30", "shift_length_hours": 9},
         "tasks": ["T2", "T3"], "ot_hours": 0},
        {"date": "2026-12-01", "day": "Tue", "shift": "OFF", "tasks": []},
        {"date": "2026-12-02", "day": "Wed"},  # no shift / tasks keys = day off (older files)
        {"date": "2026-12-03", "day": "Thu", "shift": None},  # null = day off (older files)
    ]},
]


def test_read_rosters():
    (r,) = readers.read_rosters(ROSTERS)
    assert r.roster_id == 1 and len(r.days) == 4
    d0, d1, d2, d3 = r.days
    assert (d0.date, d0.day, d0.tasks, d0.is_off) == (date(2026, 11, 30), "Mon", ["T2", "T3"], False)
    assert d0.shift == readers.Shift("21:30", "06:30", 9)
    assert d1.is_off and d1.shift is None and d1.tasks == [] and d2.is_off and d3.is_off


def test_read_rosters_keeps_tasks_on_day_off():
    data = copy.deepcopy(ROSTERS)
    data[0]["days"][1]["tasks"] = ["T9"]
    assert readers.read_rosters(data)[0].days[1].tasks == ["T9"]  # reported by validate_roster, not here


@pytest.mark.parametrize("mutate, message", [
    (lambda r: r[0]["days"][0]["shift"].pop("end"), "missing required field 'end'"),
    (lambda r: r[0]["days"][0].update(date="30-11-2026"), "YYYY-MM-DD"),
    (lambda r: r[0]["days"][1].update(shift="LEAVE"), "expected a shift object or 'OFF'"),
])
def test_read_rosters_errors(mutate, message):
    data = copy.deepcopy(ROSTERS)
    mutate(data)
    with pytest.raises(ValueError, match=message):
        readers.read_rosters(data)


# --------------------------------------------------------------------------- real files (skipped if absent)

def _real(name):
    p = os.path.join(TB, name)
    if not os.path.isfile(p):
        pytest.skip(f"{name} not present")
    return p


def test_real_files_load_and_agree():
    rc = readers.read_run_config(_real("data/wfo_run_configuration 36.json"))
    view = json.load(open(_real("data/Shift_Task_View.json"), encoding="utf-8"))
    ui_tasks = readers.read_unique_tasks(view["tasks_details"])  # UI records carry coverage/status too
    rosters = readers.read_rosters(_real("data/output_rosters_old.json"))  # UI ids
    assert set(rc.resources) == {"DRB"}
    assert len(ui_tasks.tasks) == 805 and len(rosters) == 51
    days = (rc.horizon_end.date() - rc.horizon_start.date()).days + 1
    assert all(len(r.days) == days for r in rosters)
    # every rostered task id exists in the UI's task list
    assert {t for r in rosters for d in r.days for t in d.tasks} <= set(ui_tasks.tasks)
