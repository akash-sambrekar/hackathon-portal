import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "task_builder"))
import build_unique_tasks as but  # noqa: E402

DATA = {
    "PlanningHorizon": {"PlanningHorizonStart": "2026-11-30T00:00:00",
                        "PlanningHorizonEnd": "2026-12-20T23:59:59"},
    "Turnarounds": [
        {"UniqueTurnID": 1, "TurnID": "CX663/660", "DemandDate": "2026-11-30", "Tasks": [1],
         "ArrivalFlightNumber": "CX663", "ScheduledArrivalTime": "2026-11-30T00:15:00",
         "DepartureFlightNumber": "CX660", "ScheduledDepartureTime": "2026-11-30T02:00:00"},
        {"UniqueTurnID": 2, "TurnID": "QP1826/1135", "DemandDate": "2026-12-31", "Tasks": [2, 1],
         "ArrivalFlightNumber": "QP1826", "ScheduledArrivalTime": "2026-12-31T23:30:00",
         "DepartureFlightNumber": "QP1135", "ScheduledDepartureTime": "2027-01-01T01:00:00"},
    ],
    "Tasks": [
        {"Id": 1, "Service": "DRB", "DemandDateDelta": 0, "Start": "00:05", "End": "02:10", "NumResources": 2},
        {"Id": 2, "Service": "DRA", "DemandDateDelta": 1, "Start": "00:25", "End": "00:45", "NumResources": 1},
    ],
}


def test_one_unique_task_per_turn_task_pair():
    u = but.build_unique_tasks(DATA)
    assert list(u) == ["T1", "T2", "T3"]
    assert u["T1"] == {"unique_turn_id": 1, "task_id": 1, "turn_id": "CX663/660", "service": "DRB",
                       "start_time": "00:05", "end_time": "02:10", "date": "2026-11-30", "demand": 2}
    # DemandDateDelta shifts the date (across a year boundary here)
    assert u["T2"]["task_id"] == 2 and u["T2"]["date"] == "2027-01-01" and u["T2"]["demand"] == 1
    assert u["T3"]["task_id"] == 1 and u["T3"]["date"] == "2026-12-31"


def _turn(arr_num, arr_time, dep_time):
    return {"UniqueTurnID": 9, "TurnID": "X", "ArrivalFlightNumber": arr_num,
            "ScheduledArrivalTime": arr_time, "ScheduledDepartureTime": dep_time}


def test_reference_date_uses_arrival_when_there_is_an_arrival_flight():
    # Arrival date wins even when the departure is on a later day
    assert str(but.reference_date(_turn("QP1826", "2026-12-31T23:30:00", "2027-01-01T01:00:00"))) == "2026-12-31"


@pytest.mark.parametrize("arr_num", ["", None, "None", "  "])
def test_reference_date_uses_departure_without_arrival_flight(arr_num):
    assert str(but.reference_date(_turn(arr_num, "2026-12-31T23:30:00", "2027-01-01T01:00:00"))) == "2027-01-01"


def test_reference_date_falls_back_to_departure_when_arrival_time_blank():
    # e.g. ArrivalFlightNumber "BASE" with no ScheduledArrivalTime in task_data_DRB.json
    assert str(but.reference_date(_turn("BASE", "", "2026-11-30T01:00:00"))) == "2026-11-30"


def test_reference_date_without_any_time_raises():
    with pytest.raises(ValueError):
        but.reference_date(_turn("BASE", "", ""))


def test_unknown_task_id_raises():
    bad = {**DATA, "Turnarounds": [{**DATA["Turnarounds"][0], "Tasks": [99]}]}
    with pytest.raises(KeyError):
        but.build_unique_tasks(bad)


def test_output_name():
    assert but.output_name("task_data_DRB.json") == "task_data_DRB_unique_tasks.json"
    assert but.output_name("x/y/task_data_DRA.json", "_u") == "task_data_DRA_u.json"


def test_run_reads_config_and_writes_output(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "task_data_TEST.json").write_text(json.dumps(DATA), encoding="utf-8")
    cfg = tmp_path / "config.ini"
    cfg.write_text("[data]\nfolder = in\n[input]\nfile = task_data_TEST.json\n"
                   "[output]\nsuffix = _unique_tasks\n", encoding="utf-8")
    out = but.run(str(cfg))
    assert out == str(tmp_path / "in" / "task_data_TEST_unique_tasks.json")  # same folder as the input
    result = json.loads(open(out, encoding="utf-8").read())
    assert result["PlanningHorizon"] == DATA["PlanningHorizon"]
    assert len(result["UniqueTasks"]) == 3
    assert all("category" not in t for t in result["UniqueTasks"].values())



def _horizon_data(tasks, resource="DRB"):
    """One turnaround per (date, start, end) entry, each with its own template."""
    templates = [{"Id": i + 1, "Resource": resource, "Service": "DRB", "DemandDateDelta": 0,
                  "Start": s, "End": e, "NumResources": 2} for i, (_, s, e) in enumerate(tasks)]
    turns = [{"UniqueTurnID": i + 1, "TurnID": f"X{i + 1}", "ArrivalFlightNumber": "X",
              "ScheduledArrivalTime": f"{d}T12:00:00", "ScheduledDepartureTime": f"{d}T13:00:00", "Tasks": [i + 1]}
             for i, (d, _, _) in enumerate(tasks)]
    return {"PlanningHorizon": {"PlanningHorizonStart": "2026-11-30T00:00:00",
                                "PlanningHorizonEnd": "2026-12-20T23:59:59"},
            "Turnarounds": turns, "Tasks": templates}


def _rules(**kw):
    base = dict(name="DRB", start_windows=[(23 * 60 + 30, 5 * 60 + 30)], shift_lengths_h=[9, 10])
    base.update(kw)
    return but.ResourceRules(**base)


def test_cutoff_is_first_grid_slot_after_window_end():
    assert but.carryover_cutoff(_rules()) == 6 * 60  # 23:30-05:30 -> 06:00, not 05:30
    assert but.carryover_cutoff(_rules(start_windows=[(23 * 60 + 1, 5 * 60 + 59)])) == 6 * 60
    assert but.carryover_cutoff(_rules(start_windows=[])) is None


def test_soft_bound_latest_legal_start_plus_longest_work():
    assert but.soft_bound(_rules()) == 9 * 60                                  # 23:00 + 10 h
    assert but.soft_bound(_rules(shift_lengths_h=[8, 12])) == 11 * 60          # 23:00 + 12 h
    # 23:00 start can't finish legally (07:59-09:00 / 08:00 forbidden) -> 22:30 + 10 h
    assert but.soft_bound(_rules(end_windows=[(7 * 60 + 59, 9 * 60)])) == 8 * 60 + 30
    assert but.soft_bound(_rules(start_windows=[(12 * 60, 13 * 60)])) is None  # no wrapping window


EXTRA_DAY_CASES = [
    ("2026-11-29", "22:45", "01:35", None),      # before the horizon start
    ("2026-11-30", "00:05", "02:10", "normal"),
    ("2026-12-20", "23:00", "00:20", "normal"),  # crosses into the extra day, still a horizon-day task
    ("2026-12-21", "05:30", "07:50", "hard"),    # start <= 06:00 cutoff
    ("2026-12-21", "06:00", "07:00", "hard"),    # exactly the cutoff
    ("2026-12-21", "07:05", "08:05", "soft"),    # after cutoff, ends by 09:00
    ("2026-12-21", "08:00", "09:00", "soft"),    # ends exactly at the soft bound
    ("2026-12-21", "08:20", "10:35", None),      # ends after the soft bound
    ("2026-12-22", "00:05", "01:00", None),      # after the extra day
]


def test_classification_matches_task_creation_logic():
    data = _horizon_data([c[:3] for c in EXTRA_DAY_CASES])
    kept = but.build_unique_tasks(data, _rules(), with_category=True)
    got = {t["task_id"]: t["category"] for t in kept.values()}
    want = {i + 1: c[3] for i, c in enumerate(EXTRA_DAY_CASES) if c[3]}
    assert got == want
    assert list(kept) == [f"T{i}" for i in range(1, len(want) + 1)]  # renumbered without gaps
    assert len(but.build_unique_tasks(data)) == len(EXTRA_DAY_CASES)  # no rules -> everything


def test_include_soft_false_and_no_restrictions():
    data = _horizon_data([c[:3] for c in EXTRA_DAY_CASES])
    cats = lambda r: sorted(t["category"] for t in but.build_unique_tasks(data, r, with_category=True).values())  # noqa: E731
    assert cats(_rules(include_soft=False)) == ["hard", "hard", "normal", "normal"]
    assert cats(_rules(start_windows=[])) == ["normal", "normal"]  # extra day all ignored


def test_resource_filter_is_exact():
    data = _horizon_data([("2026-11-30", "00:05", "02:10")], resource="drb")
    assert but.build_unique_tasks(data, _rules()) == {}
    assert len(but.build_unique_tasks(data, _rules(name=""))) == 1


def test_partial_last_week_extends_normal_range():
    # 10-day horizon -> 2 planning weeks; days 11-14 are still "normal", day 15 is the extra day
    data = _horizon_data([("2026-12-13", "10:00", "11:00"), ("2026-12-14", "05:00", "06:00")])
    data["PlanningHorizon"]["PlanningHorizonEnd"] = "2026-12-09T23:59:59"
    assert [t["category"] for t in but.build_unique_tasks(data, _rules(), with_category=True).values()] == ["normal", "hard"]


def test_read_config_resource_section(tmp_path):
    cfg = tmp_path / "config.ini"
    cfg.write_text("[input]\nfile = a.json\n", encoding="utf-8")
    assert but.read_config(str(cfg))[2] is None
    (tmp_path / "run").mkdir()
    policy = {"daily": {"shift_lengths": [9, 10]}, "weekly": {"max_working_hours": 48}}
    (tmp_path / "run" / "run config.json").write_text(json.dumps({
        "PlanningHorizonStart": "2026-11-30T00:00:00", "PlanningHorizonEnd": "2026-12-20T23:59:59",
        "resources": [
            {"resource": "LDR", "shift_configuration": {"shift_policy": policy}},
            {"resource": "DRB", "shift_configuration": {
                "shift_restrictions": {
                    "shift_start_restrictions": [{"start_time": "23:30", "end_time": "05:30"},
                                                 {"start_time": "12:00", "end_time": "12:30"}],
                    "shift_end_restrictions": [{"start_time": "23:30", "end_time": "04:00"}]},
                "shift_policy": policy}},
        ]}), encoding="utf-8")
    cfg.write_text("[data]\nfolder = run\n[input]\nfile = a.json\n[resource]\nname = DRB\n"
                   "run_config_file = run config.json\ninclude_soft = false\n",
                   encoding="utf-8")
    r = but.read_config(str(cfg))[2]
    assert (r.name, r.start_windows, r.end_windows) == ("DRB", [(1410, 330), (720, 750)], [(1410, 240)])
    assert (r.shift_lengths_h, r.grid_minutes, r.include_soft) == ([9, 10], 30, False)
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("name = DRB", "name = drb"), encoding="utf-8")
    with pytest.raises(ValueError, match="not in"):
        but.read_config(str(cfg))
    # without a name the run config must list exactly one resource (this one lists LDR and DRB)
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("name = drb\n", ""), encoding="utf-8")
    with pytest.raises(ValueError, match=r"set \[resource\] name"):
        but.read_config(str(cfg))


def test_resource_name_taken_from_run_config(tmp_path):
    (tmp_path / "run.json").write_text(json.dumps({
        "PlanningHorizonStart": "2026-11-30T00:00:00", "PlanningHorizonEnd": "2026-12-20T23:59:59",
        "resources": [{"resource": "DRB", "shift_configuration": {"shift_policy": {
            "daily": {"shift_lengths": [9, 10]}, "weekly": {"max_working_hours": 48}}}}]}), encoding="utf-8")
    cfg = tmp_path / "config.ini"
    cfg.write_text("[input]\nfile = a.json\n[resource]\nrun_config_file = run.json\n", encoding="utf-8")
    assert but.read_config(str(cfg))[2].name == "DRB"
