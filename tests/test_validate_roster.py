import copy
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import validate_roster as vr  # noqa: E402

readers = vr.readers

# One-week horizon (Mon 2026-11-30 .. Sun 2026-12-06), DRB rules as in wfo_run_configuration 36.json
CONFIG = {
    "PlanningHorizonStart": "2026-11-30T00:00:00",
    "PlanningHorizonEnd": "2026-12-06T23:59:59",
    "resources": [{"resource": "DRB", "shift_configuration": {
        "shift_restrictions": {
            "shift_start_restrictions": [{"start_time": "23:30", "end_time": "05:30"}],
            "shift_end_restrictions": [{"start_time": "23:30", "end_time": "04:00"}]},
        "shift_policy": {
            "daily": {"shift_lengths": [9, 10]},
            "weekly": {"max_working_hours": 48, "min_days_off": 2, "max_days_off": 2,
                       "minimum_rest_between_consecutive_shifts": 12}},
        "consecutive_day_off": True}}],
}

TASKS = {"UniqueTasks": {
    "T1": {"unique_turn_id": 1, "task_id": 1, "turn_id": "A", "service": "DRB",
           "start_time": "07:00", "end_time": "08:00", "date": "2026-11-30", "demand": 1},
    "T2": {"unique_turn_id": 2, "task_id": 2, "turn_id": "B", "service": "DRB",  # exactly 5 min after T1
           "start_time": "08:05", "end_time": "09:00", "date": "2026-11-30", "demand": 1},
    "T3": {"unique_turn_id": 3, "task_id": 3, "turn_id": "C", "service": "DRB",  # exactly the Tue shift
           "start_time": "06:00", "end_time": "15:00", "date": "2026-12-01", "demand": 2},
    "T4": {"unique_turn_id": 4, "task_id": 4, "turn_id": "D", "service": "DRB",  # overlaps T1
           "start_time": "07:30", "end_time": "08:30", "date": "2026-11-30", "demand": 1},
    "T5": {"unique_turn_id": 5, "task_id": 5, "turn_id": "E", "service": "DRB",  # touches T1 (0 min gap)
           "start_time": "08:00", "end_time": "08:30", "date": "2026-11-30", "demand": 1},
    "T6": {"unique_turn_id": 6, "task_id": 6, "turn_id": "F", "service": "DRB",  # 4 min after T1
           "start_time": "08:04", "end_time": "08:30", "date": "2026-11-30", "demand": 1},
}}

DAYS = [("2026-11-30", "Mon"), ("2026-12-01", "Tue"), ("2026-12-02", "Wed"), ("2026-12-03", "Thu"),
        ("2026-12-04", "Fri"), ("2026-12-05", "Sat"), ("2026-12-06", "Sun")]


def _shift(start="06:00", end="15:00", hours=9):
    return {"start": start, "end": end, "shift_length_hours": hours}


def _roster(rid=1):
    """Mon-Fri 06:00-15:00 (9 h x 5 = 45 h), Sat+Sun off."""
    days = [{"date": d, "day": n, "shift": _shift() if i < 5 else "OFF", "tasks": []}
            for i, (d, n) in enumerate(DAYS)]
    days[0]["tasks"] = ["T1", "T2"]
    days[1]["tasks"] = ["T3"]
    return {"roster_id": rid, "days": days}


def run(rosters=None, config=CONFIG, tasks=TASKS):
    rosters = rosters if rosters is not None else [_roster()]
    return vr.validate(readers.read_unique_tasks(tasks), readers.read_run_config(config),
                       readers.read_rosters(rosters), "DRB")


def rules(rep):
    return {v.rule for v in rep.violations}


def test_baseline_valid():
    rep = run()
    assert rep.valid, rep.violations
    assert rep.warnings == []
    s = rep.stats
    # T1, T2 fully staffed; T3 needs 2 (1 given); T4-T6 unassigned
    assert s["tasks"] == {"total": 6, "assigned": 3, "unassigned": 3, "fully_staffed": 2,
                          "partially_staffed": 1, "fully_staffed_pct": 33.33}
    # demand 1+1+2+1+1+1 = 7; staffed 1+1+1 = 3
    assert s["resources"] == {"required": 7, "assigned": 3, "unassigned": 4, "over_assigned": 0,
                              "assigned_pct": 42.86}
    assert s["rosters"] == {"rosters": 1, "headcount": 1, "shifts": 5}
    # 1 person x 48 h x 1 week = 48 h available; tasks 1 h + 55 min + 9 h = 10.92 h; shifts 5 x 9 = 45 h
    u = s["utilization"]
    assert (u["available_hours"], u["rostered_shift_hours"], u["task_hours"]) == (48, 45, 10.92)
    assert (u["utilization_pct"], u["shift_utilization_pct"]) == (22.74, 24.26)


def _mutate(fn):
    r = [_roster()]
    fn(r[0]["days"], r)
    return run(r)


@pytest.mark.parametrize("name, fn, rule", [
    # restriction windows, bounds inclusive
    ("start on window end", lambda d, r: d[2].update(shift=_shift("05:30", "14:30")), "Shift start window"),
    ("start inside window", lambda d, r: d[2].update(shift=_shift("00:00", "09:00")), "Shift start window"),
    ("end on window end", lambda d, r: d[2].update(shift=_shift("19:00", "04:00")), "Shift end window"),
    ("end on window start", lambda d, r: d[2].update(shift=_shift("14:30", "23:30")), "Shift end window"),
    # shift length
    ("length not allowed", lambda d, r: d[2].update(shift=_shift("06:00", "14:00", 8)), "Shift length"),
    ("span != length", lambda d, r: d[2].update(shift=_shift("06:00", "16:00", 9)), "Shift length"),
    # weekly hours: 5 x 10 h = 50 > 48
    ("weekly hours", lambda d, r: [x.update(shift=_shift("06:00", "16:00", 10)) for x in d[:5]], "Weekly hours"),
    # days off
    ("too few days off", lambda d, r: d[5].update(shift=_shift()), "Days off"),
    ("too many days off", lambda d, r: d[4].update(shift="OFF"), "Days off"),
    ("days off not consecutive", lambda d, r: (d[2].update(shift="OFF"), d[5].update(shift=_shift())),
     "Consecutive days off"),
    # rest: Mon 20:00-05:00, Tue 06:00 -> 1 h
    ("minimum rest", lambda d, r: d[0].update(shift=_shift("20:00", "05:00"), tasks=[]), "Minimum rest"),
    # tasks
    ("tasks on day off", lambda d, r: d[5].update(tasks=["T4"]), "Tasks on day off"),
    ("unknown task", lambda d, r: d[2].update(tasks=["T99"]), "Unknown task"),
    ("duplicate task", lambda d, r: d[0].update(tasks=["T1", "T1"]), "Duplicate task"),
    ("task on wrong day", lambda d, r: d[2].update(tasks=["T1"]), "Task outside shift"),
    ("task past shift end", lambda d, r: d[1].update(shift=_shift("06:30", "15:30")), "Task outside shift"),
    ("task overlap", lambda d, r: d[0].update(tasks=["T1", "T4"]), "Task overlap"),
    ("tasks touching", lambda d, r: d[0].update(tasks=["T1", "T5"]), "Task gap"),
    ("task gap 4 min", lambda d, r: d[0].update(tasks=["T1", "T6"]), "Task gap"),
    # roster shape
    ("missing day", lambda d, r: d.pop(3), "Roster days"),
    ("wrong weekday", lambda d, r: d[3].update(day="Fri"), "Roster days"),
    ("duplicate roster id", lambda d, r: r.append(copy.deepcopy(r[0])), "Roster days"),
])
def test_rule_detected(name, fn, rule):
    assert rule in rules(_mutate(fn))


def test_inclusive_task_bounds_and_exact_task_gap_are_fine():
    # T3 fills the Tue shift exactly; T2 starts exactly 5 min after T1 ends
    rep = run()
    assert not {"Task outside shift", "Task overlap", "Task gap"} & rules(rep)


def test_task_gap_is_configurable():
    r = [_roster()]
    r[0]["days"][0]["tasks"] = ["T1", "T5"]  # back to back
    rep = vr.validate(readers.read_unique_tasks(TASKS), readers.read_run_config(CONFIG),
                      readers.read_rosters(r), "DRB", min_task_gap_minutes=0)
    assert rep.valid, rep.violations
    r[0]["days"][0]["tasks"] = ["T1", "T2"]  # 5 min apart
    rep = vr.validate(readers.read_unique_tasks(TASKS), readers.read_run_config(CONFIG),
                      readers.read_rosters(r), "DRB", min_task_gap_minutes=10)
    assert rules(rep) == {"Task gap"}


def test_rest_exactly_minimum_is_fine():
    r = [_roster()]
    r[0]["days"][0].update(shift=_shift("09:00", "18:00"), tasks=[])  # Mon ends 18:00 ...
    r[0]["days"][1].update(shift=_shift("06:00", "15:00"))            # ... Tue starts 06:00 = 12 h
    assert "Minimum rest" not in rules(run(r))


def test_consecutive_rule_off_when_disabled():
    cfg = copy.deepcopy(CONFIG)
    cfg["resources"][0]["shift_configuration"]["consecutive_day_off"] = False
    r = [_roster()]
    r[0]["days"][2]["shift"], r[0]["days"][5]["shift"] = "OFF", _shift()
    assert "Consecutive days off" not in rules(run(r, config=cfg))


def test_over_assignment_is_a_warning():
    r1, r2 = _roster(1), _roster(2)
    rep = run([r1, r2])
    assert rep.valid
    assert {w.task for w in rep.warnings if w.rule == "Task over-assigned"} == {"T1", "T2"}
    assert rep.stats["rosters"]["headcount"] == 2
    assert rep.stats["resources"]["over_assigned"] == 2


def test_resource_counts_follow_demand():
    # two tasks with demand 2 each: one staffed by 2 people, the other unassigned -> 4 needed, 2 given
    tasks = {"UniqueTasks": {
        "A": {"unique_turn_id": 1, "task_id": 1, "turn_id": "A", "service": "DRB",
              "start_time": "07:00", "end_time": "09:00", "date": "2026-11-30", "demand": 2},
        "B": {"unique_turn_id": 2, "task_id": 2, "turn_id": "B", "service": "DRB",
              "start_time": "10:00", "end_time": "12:00", "date": "2026-11-30", "demand": 2}}}
    r1, r2 = _roster(1), _roster(2)
    for r in (r1, r2):
        r["days"][0]["tasks"], r["days"][1]["tasks"] = ["A"], []
    s = run([r1, r2], tasks=tasks).stats
    assert (s["tasks"]["total"], s["tasks"]["assigned"], s["tasks"]["unassigned"]) == (2, 1, 1)
    assert (s["resources"]["required"], s["resources"]["assigned"], s["resources"]["unassigned"]) == (4, 2, 2)
    # 2 people x 48 h = 96 h available; 2 people x 2 h of task = 4 h
    assert (s["utilization"]["available_hours"], s["utilization"]["task_hours"]) == (96, 4)


def test_partial_week_skips_days_off_but_checks_hours():
    cfg = copy.deepcopy(CONFIG)
    cfg["PlanningHorizonEnd"] = "2026-12-03T23:59:59"  # 4-day horizon
    r = [_roster()]
    del r[0]["days"][4:]
    for x in r[0]["days"]:
        x["shift"] = _shift("06:00", "16:00", 10)
    rep = run(r, config=cfg)
    assert rep.valid  # 0 days off in a partial week is not checked; 40 h <= 48


def test_cli_exit_codes(tmp_path, capsys):
    paths = {}
    for name, data in (("tasks", TASKS), ("config", CONFIG), ("roster", [_roster()])):
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(data), encoding="utf-8")
    args = ["--tasks", str(paths["tasks"]), "--config", str(paths["config"]), "--roster", str(paths["roster"])]
    assert vr.main(args + ["--json", str(tmp_path / "rep.json")]) == 0
    report = json.loads((tmp_path / "rep.json").read_text(encoding="utf-8"))
    assert report["valid"] is True and report["stats"]["tasks"]["total"] == 6
    assert report["inputs"]["min_task_gap_minutes"] == 5

    bad = [_roster()]
    bad[0]["days"][5]["shift"] = _shift()
    paths["roster"].write_text(json.dumps(bad), encoding="utf-8")
    assert vr.main(args) == 1  # no --json: report goes next to the roster
    assert json.loads((tmp_path / "roster_validation_report.json").read_text(encoding="utf-8"))["valid"] is False
    assert "Days off" in capsys.readouterr().out

    assert vr.main(args[:4] + ["--roster", str(tmp_path / "missing.json")]) == 2


def test_real_roster_is_valid():
    files = [os.path.join(vr.DATA, f) for f in
             ("task_data_DRB_unique_tasks.json", "wfo_run_configuration 36.json", "output_roster.json")]
    if not all(os.path.isfile(f) for f in files):
        pytest.skip("real data files not present")
    rep = vr.validate(readers.read_unique_tasks(files[0]), readers.read_run_config(files[1]),
                      readers.read_rosters(files[2]), "DRB")
    assert rep.valid, rep.violations[:5]
    s = rep.stats
    assert (s["rosters"]["headcount"], s["tasks"]["fully_staffed"], s["tasks"]["unassigned"]) == (51, 788, 17)
    assert (s["resources"]["required"], s["resources"]["assigned"], s["resources"]["unassigned"]) == (1588, 1555, 33)
    assert s["utilization"]["available_hours"] == 51 * 48 * 3


def test_cli_reads_files_from_ini(tmp_path, capsys):
    (tmp_path / "data").mkdir()
    for name, data in (("tasks_unique_tasks", TASKS), ("run", CONFIG), ("roster", [_roster()])):
        (tmp_path / "data" / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    ini = tmp_path / "config.ini"
    ini.write_text("[data]\nfolder = data\n[input]\nfile = tasks.json\n[output]\nsuffix = _unique_tasks\n"
                   "[resource]\nrun_config_file = run.json\n[roster]\nfile = roster.json\n", encoding="utf-8")
    assert vr.main(["--ini", str(ini)]) == 0
    report = json.loads((tmp_path / "data" / "roster_validation_report.json").read_text(encoding="utf-8"))
    assert report["resource"] == "DRB" and report["valid"] is True

    # --roster overrides the ini; a missing [roster] section needs --roster
    bad = [_roster()]
    bad[0]["days"][5]["shift"] = _shift()
    (tmp_path / "bad.json").write_text(json.dumps(bad), encoding="utf-8")
    assert vr.main(["--ini", str(ini), "--roster", str(tmp_path / "bad.json")]) == 1
    ini.write_text(ini.read_text(encoding="utf-8").split("[roster]")[0], encoding="utf-8")
    assert vr.main(["--ini", str(ini)]) == 2
    assert "pass --roster" in capsys.readouterr().err



def test_rest_checked_across_week_boundary():
    # two-week horizon: week 1 ends Sun 2026-12-06, week 2 starts Mon 2026-12-07
    cfg = copy.deepcopy(CONFIG)
    cfg["PlanningHorizonEnd"] = "2026-12-13T23:59:59"
    dates = DAYS + [("2026-12-07", "Mon"), ("2026-12-08", "Tue"), ("2026-12-09", "Wed"), ("2026-12-10", "Thu"),
                    ("2026-12-11", "Fri"), ("2026-12-12", "Sat"), ("2026-12-13", "Sun")]
    # week 1: Mon+Tue off, Wed-Sat 06:00-15:00, Sun 14:00-23:00 (45 h)
    # week 2: Mon-Fri 06:00-15:00, Sat+Sun off (45 h) -> Sun 23:00 to Mon 06:00 is only 7 h
    shifts = ["OFF", "OFF", _shift(), _shift(), _shift(), _shift(), _shift("14:00", "23:00"),
              _shift(), _shift(), _shift(), _shift(), _shift(), "OFF", "OFF"]
    r = {"roster_id": 1, "days": [{"date": d, "day": n, "shift": sh, "tasks": []}
                                  for (d, n), sh in zip(dates, shifts)]}
    rep = run([r], config=cfg)
    assert [(v.rule, v.date) for v in rep.violations] == [("Minimum rest", "2026-12-07")], rep.violations
    assert rep.violations[0].message.startswith("7 h between shift ending 2026-12-06 23:00")

    r["days"][6]["shift"] = _shift("09:00", "18:00")  # Sun ends 18:00 -> Mon 06:00 = exactly 12 h
    assert run([r], config=cfg).valid
