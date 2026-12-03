"""Validate an optimiser roster against the run configuration and the unique tasks.

Inputs (read with ``task_builder/readers.py``, which ignores unknown fields):

* unique tasks  - ``task_data_<RES>_unique_tasks.json`` from ``task_builder/build_unique_tasks.py``
* run config    - e.g. ``wfo_run_configuration 36.json`` (horizon + per-resource shift rules)
* roster        - optimiser output: ``[{"roster_id", "days": [{"date", "day", "shift", "tasks"}]}]``;
  ``shift: "OFF"`` is a day off, ``tasks`` are unique-task keys (``T1``...)

Checks (each broken rule is one ``Violation``; the ``rule`` text is the label shown):

Roster shape
  ``Roster days``        every horizon date exactly once per roster, weekday name matches the date
Per shift (resource settings from the run config)
  ``Shift start window`` shift start time inside a shift-start restriction window (bounds inclusive)
  ``Shift end window``   shift end time inside a shift-end restriction window (bounds inclusive)
  ``Shift length``       length not in ``shift_lengths``, or start->end span differs from the length
  ``Minimum rest``       less than ``minimum_rest_between_consecutive_shifts`` between a shift's end
                         and the next shift's start, over the whole horizon (so across week
                         boundaries too, e.g. Sun -> Mon; overlapping shifts included)
Per planning week (7-day blocks from the horizon start)
  ``Weekly hours``       total shift hours above ``max_working_hours`` (every week, partial too)
  ``Days off``           days off outside ``min_days_off``..``max_days_off`` (full weeks only)
  ``Consecutive days off`` with ``consecutive_day_off`` true, the week's days off are not one
                         unbroken block (full weeks only)
Tasks
  ``Tasks on day off``   a day off lists tasks
  ``Unknown task``       task key not in the unique-task file
  ``Duplicate task``     same task listed twice in one shift
  ``Task outside shift`` task does not lie fully inside the shift (bounds inclusive)
  ``Task overlap``       two tasks in the same shift overlap in time
  ``Task gap``           less than ``--min-task-gap`` minutes (default 5) between one task's end and the
                         next task's start in the same shift (an exact 5-minute gap is fine)

Warnings (reported, roster still valid): ``Task over-assigned`` (more staff than ``demand``) and a
horizon mismatch between the run config and the unique-task file. Under-staffed and unassigned
tasks are shown in the summary, not as violations.

Summary (``Report.stats``, also in the JSON report):

* ``tasks``       total, assigned (at least one person), unassigned, fully / partially staffed
* ``resources``   people needed = sum of ``demand``; assigned = staff given, capped at each task's
                  demand; unassigned = needed - assigned; plus over-assigned extra staff
* ``rosters``     rosters, headcount (rosters with at least one shift), shifts
* ``utilization`` available hours = headcount x ``max_working_hours`` x horizon days / 7;
                  task hours = sum of task durations over every assignment;
                  utilization = task hours / available hours (also shown against rostered shift hours)

Times: a shift or task whose end is at or before its start ends the next day.

Input files come from ``task_builder/config.ini`` (the same file the builder uses):

all files are in ``[data] folder``:

* unique tasks = the builder's output, ``<[input] file stem><[output] suffix>.json``
* run config   = ``[resource] run_config_file``
* roster       = ``[roster] file``
* resource     = ``[resource] name`` if set, else the run configuration's only resource

``--ini`` picks another config file; ``--tasks``, ``--config``, ``--roster``, ``--resource``
override single entries.

Usage::

    python validate_roster.py                                   # files named in task_builder/config.ini
    python validate_roster.py --ini other.ini
    python validate_roster.py --roster other.json --json report.json
    python validate_roster.py --tasks T.json --config C.json --roster R.json --resource DRB
    python validate_roster.py --min-task-gap 0                  # allow back-to-back tasks

The JSON report is written to ``<roster stem>_validation_report.json`` next to the roster unless
``--json`` names another path.

Exit code: 0 valid, 1 violations found, 2 an input could not be read.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "task_builder"))
import readers  # noqa: E402
from build_unique_tasks import read_paths  # noqa: E402

DATA = os.path.join(ROOT, "task_builder", "data")
DEFAULT_INI = os.path.join(ROOT, "task_builder", "config.ini")
DAY_MIN = 24 * 60
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MIN_TASK_GAP_MINUTES = 5  # travel/hand-over time between two tasks in the same shift


@dataclass
class Violation:
    rule: str
    message: str
    roster_id: int | None = None
    date: str | None = None
    task: str | None = None


@dataclass
class Report:
    resource: str
    violations: list[Violation] = field(default_factory=list)
    warnings: list[Violation] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict:
        return {"resource": self.resource, "valid": self.valid, "stats": self.stats,
                "violations": [asdict(v) for v in self.violations],
                "warnings": [asdict(v) for v in self.warnings]}


# --------------------------------------------------------------------------- helpers

def _min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _window(day: date, start: str, end: str) -> tuple[datetime, datetime]:
    """Start/end datetimes; an end at or before the start is on the next day."""
    s = datetime.combine(day, datetime.min.time()) + timedelta(minutes=_min(start))
    e = datetime.combine(day, datetime.min.time()) + timedelta(minutes=_min(end))
    if e <= s:
        e += timedelta(days=1)
    return s, e


def _in_window(t: int, w: readers.TimeWindow) -> bool:
    """Inclusive; a window whose start is after its end wraps past midnight."""
    a, b = w.start_minutes, w.end_minutes
    return a <= t <= b if a <= b else (t >= a or t <= b)


def _hours(x: float) -> str:
    return f"{x:g}"


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


# --------------------------------------------------------------------------- validation

def validate(tasks_file: readers.UniqueTaskFile, config: readers.RunConfig,
             rosters: list[readers.Roster], resource: str,
             min_task_gap_minutes: int = MIN_TASK_GAP_MINUTES) -> Report:
    rc = config.resource(resource)
    tasks = tasks_file.tasks
    rep = Report(resource)
    gap = timedelta(minutes=min_task_gap_minutes)

    def bad(rule, msg, roster=None, day=None, task=None):
        rep.violations.append(Violation(rule, msg, roster, day.isoformat() if day else None, task))

    def warn(rule, msg, roster=None, day=None, task=None):
        rep.warnings.append(Violation(rule, msg, roster, day.isoformat() if day else None, task))

    hs, he = config.horizon_start.date(), config.horizon_end.date()
    horizon = [hs + timedelta(days=i) for i in range((he - hs).days + 1)]
    n_weeks = math.ceil(len(horizon) / 7)
    if tasks_file.horizon_start and (tasks_file.horizon_start, tasks_file.horizon_end) != (
            config.horizon_start, config.horizon_end):
        warn("Horizon mismatch", f"unique-task file horizon {tasks_file.horizon_start} - {tasks_file.horizon_end} "
                                 f"differs from run config {config.horizon_start} - {config.horizon_end}")

    seen_ids = Counter(r.roster_id for r in rosters)
    assigned: Counter[str] = Counter()
    n_shifts = 0
    shift_hours = 0.0
    task_hours = 0.0

    for rid, c in seen_ids.items():
        if c > 1:
            bad("Roster days", f"roster_id {rid} appears {c} times", rid)

    for roster in rosters:
        rid = roster.roster_id

        # ---- roster shape
        dates = Counter(d.date for d in roster.days)
        for d in horizon:
            if dates[d] == 0:
                bad("Roster days", f"no entry for {d}", rid, d)
        for d, c in dates.items():
            if c > 1:
                bad("Roster days", f"{d} listed {c} times", rid, d)
            if not hs <= d <= he:
                bad("Roster days", f"{d} is outside the horizon {hs} - {he}", rid, d)
        for d in roster.days:
            if d.day and d.day[:3].title() != WEEKDAYS[d.date.weekday()]:
                bad("Roster days", f"{d.date} is a {WEEKDAYS[d.date.weekday()]}, roster says {d.day!r}", rid, d.date)

        # ---- per shift
        shifts = []  # (start, end, day)
        for d in sorted(roster.days, key=lambda x: x.date):
            if d.shift is None:
                if d.tasks:
                    bad("Tasks on day off", f"day off lists tasks {', '.join(d.tasks)}", rid, d.date)
                continue
            n_shifts += 1
            sh = d.shift
            shift_hours += sh.shift_length_hours
            s_dt, e_dt = _window(d.date, sh.start, sh.end)
            shifts.append((s_dt, e_dt, d))
            label = f"shift {sh.start}-{sh.end}"

            for w in rc.shift_start_restrictions:
                if _in_window(_min(sh.start), w):
                    bad("Shift start window", f"{label} starts inside the restricted start window "
                                              f"{w.start}-{w.end}", rid, d.date)
            for w in rc.shift_end_restrictions:
                if _in_window(_min(sh.end), w):
                    bad("Shift end window", f"{label} ends inside the restricted end window "
                                            f"{w.start}-{w.end}", rid, d.date)
            if sh.shift_length_hours not in rc.shift_lengths_hours:
                bad("Shift length", f"{label} is {_hours(sh.shift_length_hours)} h; allowed "
                                    f"{', '.join(_hours(h) for h in rc.shift_lengths_hours)} h", rid, d.date)
            span_h = (e_dt - s_dt).total_seconds() / 3600
            if abs(span_h - sh.shift_length_hours) > 1e-9:
                bad("Shift length", f"{label} spans {_hours(span_h)} h but shift_length_hours is "
                                    f"{_hours(sh.shift_length_hours)}", rid, d.date)

            # ---- tasks in this shift
            windows = []
            for key, c in Counter(d.tasks).items():
                if c > 1:
                    bad("Duplicate task", f"{key} listed {c} times in {label}", rid, d.date, key)
            for key in dict.fromkeys(d.tasks):
                t = tasks.get(key)
                if t is None:
                    bad("Unknown task", f"{key} is not in the unique-task file", rid, d.date, key)
                    continue
                assigned[key] += 1
                t_s, t_e = _window(t.date, t.start_time, t.end_time)
                windows.append((t_s, t_e, key))
                task_hours += (t_e - t_s).total_seconds() / 3600
                if t_s < s_dt or t_e > e_dt:
                    bad("Task outside shift", f"{key} ({_fmt(t_s)} - {_fmt(t_e)}) is not inside {label} "
                                              f"({_fmt(s_dt)} - {_fmt(e_dt)})", rid, d.date, key)
            windows.sort()
            for i, (a_s, a_e, a) in enumerate(windows):
                for b_s, b_e, b in windows[i + 1:]:
                    if b_s >= a_e + gap:
                        break  # sorted by start: later tasks start even later
                    pair = f"{a} ({a_s:%H:%M}-{a_e:%H:%M}) and {b} ({b_s:%H:%M}-{b_e:%H:%M})"
                    if b_s < a_e:
                        bad("Task overlap", f"{pair} overlap in {label}", rid, d.date, f"{a},{b}")
                    else:
                        mins = int((b_s - a_e).total_seconds() // 60)
                        bad("Task gap", f"{pair} are {mins} min apart in {label}; minimum "
                                        f"{min_task_gap_minutes} min", rid, d.date, f"{a},{b}")

        # ---- rest between consecutive shifts
        shifts.sort(key=lambda x: x[0])
        for (p_s, p_e, p_d), (n_s, n_e, n_d) in zip(shifts, shifts[1:]):
            rest_h = (n_s - p_e).total_seconds() / 3600
            if rest_h < rc.min_rest_hours:
                bad("Minimum rest", f"{_hours(rest_h)} h between shift ending {_fmt(p_e)} and shift starting "
                                    f"{_fmt(n_s)}; minimum {_hours(rc.min_rest_hours)} h", rid, n_d.date)

        # ---- per planning week
        by_date = {d.date: d for d in roster.days}
        for w in range(n_weeks):
            week = [d for d in horizon[7 * w:7 * w + 7]]
            hours = sum(by_date[d].shift.shift_length_hours for d in week if d in by_date and by_date[d].shift)
            if hours > rc.max_working_hours + 1e-9:
                bad("Weekly hours", f"week {w + 1} ({week[0]} - {week[-1]}): {_hours(hours)} h > "
                                    f"{_hours(rc.max_working_hours)} h", rid, week[0])
            if len(week) < 7:
                continue  # days-off rules only on full weeks
            off = [i for i, d in enumerate(week) if d in by_date and by_date[d].shift is None]
            if not rc.min_days_off <= len(off) <= rc.max_days_off:
                bad("Days off", f"week {w + 1} ({week[0]} - {week[-1]}): {len(off)} days off; allowed "
                                f"{rc.min_days_off}-{rc.max_days_off}", rid, week[0])
            if rc.consecutive_day_off and off and off[-1] - off[0] + 1 != len(off):
                names = ", ".join(f"{WEEKDAYS[week[i].weekday()]} {week[i]}" for i in off)
                bad("Consecutive days off", f"week {w + 1}: days off are not consecutive ({names})", rid, week[0])

    # ---- summary
    for key, c in assigned.items():
        if c > tasks[key].demand:
            warn("Task over-assigned", f"{key} has {c} staff, demand {tasks[key].demand}", task=key)
    full = sum(1 for k, t in tasks.items() if assigned[k] >= t.demand)
    partial = sum(1 for k, t in tasks.items() if 0 < assigned[k] < t.demand)
    demand = sum(t.demand for t in tasks.values())
    staffed = sum(min(assigned[k], t.demand) for k, t in tasks.items())
    extra = sum(max(assigned[k] - t.demand, 0) for k, t in tasks.items())
    headcount = sum(1 for r in rosters if any(d.shift for d in r.days))
    weeks = len(horizon) / 7
    available = headcount * rc.max_working_hours * weeks

    def pct(a, b):
        return round(100 * a / b, 2) if b else 0.0

    rep.stats = {
        "tasks": {
            "total": len(tasks),
            "assigned": full + partial,
            "unassigned": len(tasks) - full - partial,
            "fully_staffed": full,
            "partially_staffed": partial,
            "fully_staffed_pct": pct(full, len(tasks)),
        },
        "resources": {
            "required": demand,
            "assigned": staffed,
            "unassigned": demand - staffed,
            "over_assigned": extra,
            "assigned_pct": pct(staffed, demand),
        },
        "rosters": {
            "rosters": len(rosters),
            "headcount": headcount,
            "shifts": n_shifts,
        },
        "utilization": {
            "horizon_days": len(horizon),
            "weeks": round(weeks, 4),
            "max_working_hours_per_week": rc.max_working_hours,
            "available_hours": round(available, 2),
            "rostered_shift_hours": round(shift_hours, 2),
            "task_hours": round(task_hours, 2),
            "utilization_pct": pct(task_hours, available),
            "shift_utilization_pct": pct(task_hours, shift_hours),
        },
        "violations_by_rule": dict(Counter(v.rule for v in rep.violations)),
    }
    return rep


# --------------------------------------------------------------------------- CLI

def print_report(rep: Report, max_show: int) -> None:
    s = rep.stats
    t, r, ro, u = s["tasks"], s["resources"], s["rosters"], s["utilization"]
    print(f"Resource {rep.resource}: {ro['rosters']} rosters, headcount {ro['headcount']}, {ro['shifts']} shifts")
    print(f"Tasks:       {t['total']} total, {t['assigned']} assigned, {t['unassigned']} unassigned "
          f"({t['fully_staffed']} fully staffed = {t['fully_staffed_pct']}%, {t['partially_staffed']} partial)")
    print(f"Resources:   {r['required']} required, {r['assigned']} assigned, {r['unassigned']} unassigned "
          f"({r['assigned_pct']}%)" + (f", {r['over_assigned']} over-assigned" if r["over_assigned"] else ""))
    print(f"Utilization: {_hours(u['task_hours'])} task h / {_hours(u['available_hours'])} available h "
          f"({ro['headcount']} x {_hours(u['max_working_hours_per_week'])} h x {_hours(u['weeks'])} weeks) "
          f"= {u['utilization_pct']}%; {u['shift_utilization_pct']}% of {_hours(u['rostered_shift_hours'])} "
          f"rostered shift h")
    print()
    print("Result:", "VALID" if rep.valid else f"INVALID - {len(rep.violations)} violation(s)")
    for title, items in (("Violations", rep.violations), ("Warnings", rep.warnings)):
        if not items:
            continue
        print(f"\n{title}:")
        by_rule = defaultdict(list)
        for v in items:
            by_rule[v.rule].append(v)
        for rule, vs in by_rule.items():
            print(f"  {rule} ({len(vs)})")
            for v in vs[:max_show]:
                where = " ".join(x for x in (f"roster {v.roster_id}" if v.roster_id is not None else "", v.date or "") if x)
                print(f"    - {where + ': ' if where else ''}{v.message}")
            if len(vs) > max_show:
                print(f"    ... {len(vs) - max_show} more")


def _rel(path: str) -> str:
    """Path relative to the repo when it is inside it, else absolute."""
    full = os.path.abspath(path)
    try:
        rel = os.path.relpath(full, ROOT)
    except ValueError:  # other drive on Windows
        return full
    return full if rel.startswith("..") else rel.replace(os.sep, "/")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--ini", default=DEFAULT_INI, help="config.ini naming the files (default: %(default)s)")
    p.add_argument("--tasks", help="unique-task JSON (default: the builder output named in --ini)")
    p.add_argument("--config", help="run-configuration JSON (default: [resource] in --ini)")
    p.add_argument("--roster", help="roster JSON to validate (default: [roster] in --ini)")
    p.add_argument("--resource", help="resource in the run config (default: [resource] name in --ini, "
                                      "else the run config's only resource)")
    p.add_argument("--json", metavar="PATH",
                   help="JSON report path (default: <roster stem>_validation_report.json next to the roster)")
    p.add_argument("--min-task-gap", type=int, default=MIN_TASK_GAP_MINUTES, metavar="MIN",
                   help="minimum minutes between consecutive tasks in a shift (default: %(default)s)")
    p.add_argument("--max-show", type=int, default=10, help="violations printed per rule (default: %(default)s)")
    a = p.parse_args(argv)
    try:
        if not (a.tasks and a.config and a.roster):
            paths = read_paths(a.ini)
            a.tasks = a.tasks or paths.output
            a.config = a.config or paths.run_config
            a.roster = a.roster or paths.roster
            a.resource = a.resource or paths.resource
            if not a.config:
                raise ValueError(f"{a.ini} has no [resource] run_config_file; pass --config")
            if not a.roster:
                raise ValueError(f"{a.ini} has no [roster] file; pass --roster")
        tasks = readers.read_unique_tasks(a.tasks)
        config = readers.read_run_config(a.config)
        rosters = readers.read_rosters(a.roster)
        resource = a.resource
        if resource is None:
            if len(config.resources) != 1:
                raise ValueError(f"run config has resources {', '.join(config.resources)}; pass --resource")
            resource = next(iter(config.resources))
        config.resource(resource)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    rep = validate(tasks, config, rosters, resource, a.min_task_gap)
    print_report(rep, a.max_show)
    out = a.json or os.path.splitext(a.roster)[0] + "_validation_report.json"
    report = {"inputs": {"tasks": _rel(a.tasks), "config": _rel(a.config), "roster": _rel(a.roster),
                         "min_task_gap_minutes": a.min_task_gap},
              **rep.to_dict()}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"\nReport written to {out}")
    return 0 if rep.valid else 1


if __name__ == "__main__":
    sys.exit(main())
