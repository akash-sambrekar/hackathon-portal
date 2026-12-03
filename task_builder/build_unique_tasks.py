"""Expand turnarounds and their task templates into one record per unique task.

Follows the UI's task-creation logic (``TASK_CREATION_LOGIC.md`` in this
folder). The input JSON (e.g. ``task_data_DRB.json``) has:

* ``PlanningHorizon``: start and end date-time.
* ``Turnarounds``: one entry per turn on a given date, listing the template
  task ids it needs in ``Tasks``.
* ``Tasks``: task *templates* (resource, service, start/end clock time,
  ``DemandDateDelta``, ``NumResources``), shared across dates.

Every (turnaround, task id) pair is one dated task occurrence; its identity is
unique turn id + task id + date. Kept occurrences are keyed ``T1``, ``T2``, ...
in turnaround order, then in the order the turnaround lists its tasks::

    "T1": {
        "unique_turn_id": 1,
        "task_id": 1,
        "turn_id": "CX663/660",
        "service": "DRB",
        "start_time": "00:05",
        "end_time": "02:10",
        "date": "2026-11-30",
        "demand": 2
    }

``date`` = the turnaround's demand date + the template's ``DemandDateDelta``
(the date the task *starts*). The demand date is the date of
``ScheduledArrivalTime`` when the turn has an arrival flight, else of
``ScheduledDepartureTime`` (see ``reference_date``). An ``end_time`` at or
before ``start_time`` means the task ends the next day. ``demand`` is the
template's ``NumResources``.

Which occurrences are kept (only when config.ini has a ``[resource]`` section;
without it every occurrence is written). Each kept task falls in one of these
categories; the category is used for filtering and the run summary only and
is not written to the output:

* The resource and its shift configuration (start/end restriction windows,
  shift lengths) are read from the run-configuration JSON named in
  ``[resource]`` (e.g. ``wfo_run_configuration 36.json``). The resource is the
  run configuration's only one; ``[resource] name`` is needed only when it
  lists several.
* Only templates whose ``Resource`` exactly equals that resource name.
* Planning weeks are 7-day blocks from the horizon start date; there are
  ceil(horizon days / 7) of them.
* Before the horizon start: ignored.
* Inside the planning weeks: ``normal``.
* The *extra day* (first day after the last planning week, i.e. the day after
  the horizon end when the horizon is whole weeks) is split using the
  resource's shift configuration:

  - ``hard``: starts at or before the carryover cutoff (earliest legal shift
    start after the earliest start-restriction window, e.g. 06:00).
  - ``soft``: starts after the cutoff and ends by the soft bound (latest legal
    shift start before a midnight-wrapping restriction window + longest
    shift length, e.g. 23:00 + 10 h = 09:00). The UI only reports soft tasks
    it managed to cover with spare capacity; set ``include_soft = false`` to
    leave them out.
  - anything else is ignored, as is every extra-day task when the resource
    has no shift-start restrictions.
* Later dates: ignored.

Inner week-boundary carryover (IRREGULAR runs) only moves tasks between weeks
for solving; it does not add or remove tasks, so it does not change this list.

``config.ini`` names one data folder (``[data] folder``) and the files in it:
input file, output suffix and the resource settings. The output is written to
the same folder as ``<input stem><suffix>.json``.

Usage::

    python task_builder/build_unique_tasks.py                 # uses task_builder/config.ini
    python task_builder/build_unique_tasks.py --config other.ini
"""

from __future__ import annotations

import argparse
import configparser
import json
import math
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from readers import read_run_config

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "config.ini")
DAY = 24 * 60


# --------------------------------------------------------------------------- config

@dataclass
class ResourceRules:
    """Shift configuration of the resource being planned (times in minutes of the day)."""

    name: str = ""
    start_windows: list[tuple[int, int]] = field(default_factory=list)  # forbidden shift starts, inclusive
    end_windows: list[tuple[int, int]] = field(default_factory=list)    # forbidden shift ends, inclusive
    shift_lengths_h: list[float] = field(default_factory=list)
    grid_minutes: int = 30
    include_soft: bool = True


def _hhmm(text: str) -> int:
    h, m = text.strip().split(":")
    return int(h) * 60 + int(m)


@dataclass
class ConfigPaths:
    """File locations from config.ini (absolute). ``validate_roster.py`` reads these too."""

    input: str                      # task-data JSON
    output: str                     # unique-task JSON written by the builder
    run_config: str | None = None   # [resource] run-configuration JSON
    resource: str | None = None     # [resource] name, if given
    roster: str | None = None       # [roster] roster JSON to validate


def _parser(config_path: str) -> tuple[configparser.ConfigParser, str]:
    if not os.path.isfile(config_path):
        raise FileNotFoundError(f"Config file not found: {config_path}")
    cfg = configparser.ConfigParser()
    cfg.read(config_path, encoding="utf-8")
    return cfg, os.path.dirname(os.path.abspath(config_path))


def read_paths(config_path: str = DEFAULT_CONFIG) -> ConfigPaths:
    """Resolve every file named in config.ini. All files live in ``[data] folder``
    (relative to config.ini's own folder; default: that folder)."""
    cfg, base = _parser(config_path)
    folder = os.path.join(base, cfg.get("data", "folder", fallback=".").strip() or ".")

    def path(file):
        return os.path.normpath(os.path.join(folder, file))

    in_file = cfg.get("input", "file")
    paths = ConfigPaths(
        input=path(in_file),
        output=path(output_name(in_file, cfg.get("output", "suffix", fallback="_unique_tasks"))),
    )
    if cfg.has_section("resource"):
        run_file = cfg.get("resource", "run_config_file", fallback="").strip()
        if not run_file:
            raise ValueError("[resource] run_config_file is required")
        paths.run_config = path(run_file)
        paths.resource = cfg.get("resource", "name", fallback="").strip() or None
    roster_file = cfg.get("roster", "file", fallback="").strip()
    if roster_file:
        paths.roster = path(roster_file)
    return paths


def read_config(config_path: str) -> tuple[str, str, ResourceRules | None]:
    """Return (input_path, output_path, rules); rules is None without a ``[resource]`` section."""
    paths = read_paths(config_path)
    cfg, _ = _parser(config_path)
    rules = None
    if paths.run_config:
        rules = load_resource_rules(
            paths.run_config,
            paths.resource,
            grid_minutes=cfg.getint("resource", "grid_minutes", fallback=30),
            include_soft=cfg.getboolean("resource", "include_soft", fallback=True),
        )
    return paths.input, paths.output, rules


def load_resource_rules(run_config_path: str, name: str | None = None, **overrides) -> ResourceRules:
    """Build ``ResourceRules`` from a run-configuration JSON (read with
    ``readers.read_run_config``, which ignores fields it doesn't need). Without
    ``name`` the run configuration must list exactly one resource, which is used."""
    run_config = read_run_config(run_config_path)
    if name is None:
        if len(run_config.resources) != 1:
            raise ValueError(f"{run_config_path}: run configuration lists resources "
                             f"{', '.join(run_config.resources)}; set [resource] name")
        name = next(iter(run_config.resources))
    rc = run_config.resource(name)
    return ResourceRules(
        name=name,
        start_windows=[(w.start_minutes, w.end_minutes) for w in rc.shift_start_restrictions],
        end_windows=[(w.start_minutes, w.end_minutes) for w in rc.shift_end_restrictions],
        shift_lengths_h=list(rc.shift_lengths_hours),
        **overrides,
    )


def output_name(input_file: str, suffix: str = "_unique_tasks") -> str:
    """``task_data_DRB.json`` -> ``task_data_DRB_unique_tasks.json``."""
    stem = os.path.splitext(os.path.basename(input_file))[0]
    return f"{stem}{suffix}.json"


# --------------------------------------------------------------------------- shift rules

def _in_window(t: int, window: tuple[int, int]) -> bool:
    """Inclusive window membership; a window with start > end wraps past midnight."""
    a, b = window
    t %= DAY
    return a <= t <= b if a <= b else (t >= a or t <= b)


def _legal_start(t: int, rules: ResourceRules) -> bool:
    return not any(_in_window(t, w) for w in rules.start_windows)


def _has_legal_finish(t: int, rules: ResourceRules) -> bool:
    return any(not any(_in_window(t + round(h * 60), w) for w in rules.end_windows)
               for h in rules.shift_lengths_h)


def carryover_cutoff(rules: ResourceRules) -> int | None:
    """Earliest time of day a new shift may start: the first grid slot after the
    earliest-starting start-restriction window that is in no window (window ends
    are inclusive, so 23:30-05:30 on a 30-min grid gives 06:00). None if no windows."""
    if not rules.start_windows:
        return None
    g = rules.grid_minutes
    _, end = min(rules.start_windows)
    t = (end // g + 1) * g
    for _ in range(DAY // g):
        if _legal_start(t, rules):
            return t % DAY
        t += g
    raise ValueError(f"Resource {rules.name!r}: shift-start restrictions leave no legal start")


def soft_bound(rules: ResourceRules) -> int | None:
    """Latest time on the extra day an overnight shift can reach: the latest legal
    start (with at least one legal finish) before a midnight-wrapping start
    restriction, plus the longest working time. None if no window wraps."""
    work_h = max(rules.shift_lengths_h, default=0)
    if not work_h:
        raise ValueError(f"Resource {rules.name!r}: run configuration has no shift_lengths")
    g = rules.grid_minutes
    best = None
    for a, b in rules.start_windows:
        if a <= b:
            continue  # only windows that wrap past midnight
        t = ((a - 1) // g) * g  # last grid slot strictly before the window
        for _ in range(DAY // g):
            if _legal_start(t, rules) and _has_legal_finish(t, rules):
                bound = t + round(work_h * 60) - DAY
                best = bound if best is None else max(best, bound)
                break
            t -= g
    return best


# --------------------------------------------------------------------------- tasks

def _parse_date(value) -> date | None:
    """Date part of an ISO date/datetime string such as ``2026-11-30T00:15:00``; None if blank/invalid."""
    text = str(value or "").strip()
    if not text or text == "None":
        return None
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def reference_date(turn: dict) -> date:
    """The turnaround's demand date (before ``DemandDateDelta``).

    The date of ``ScheduledArrivalTime`` if the turn has an arrival flight,
    otherwise the date of ``ScheduledDepartureTime``. Falls back to the
    departure time when the arrival flight number is set but its time is blank
    (e.g. ``ArrivalFlightNumber = "BASE"``), so such turns are not dropped.
    """
    arr_num = str(turn.get("ArrivalFlightNumber") or "").strip()
    ref = None
    if arr_num and arr_num != "None":
        ref = _parse_date(turn.get("ScheduledArrivalTime"))
    if ref is None:
        ref = _parse_date(turn.get("ScheduledDepartureTime"))
    if ref is None:
        raise ValueError(
            f"Turnaround {turn.get('UniqueTurnID')} ({turn.get('TurnID')}) has no usable "
            "ScheduledArrivalTime or ScheduledDepartureTime"
        )
    return ref


def _horizon_dates(data: dict) -> tuple[date, date]:
    """(horizon start date, extra day) where extra day = first day after the last planning week."""
    ph = data.get("PlanningHorizon") or {}
    try:
        hs = datetime.fromisoformat(str(ph["PlanningHorizonStart"])).date()
        he = datetime.fromisoformat(str(ph["PlanningHorizonEnd"])).date()
    except KeyError as exc:
        raise ValueError(f"Input needs PlanningHorizon.{exc.args[0]}") from None
    n_weeks = math.ceil(((he - hs).days + 1) / 7)
    return hs, hs + timedelta(days=7 * n_weeks)


def classify(task_date: date, start_min: int, end_min: int, hs: date, extra_day: date,
             cutoff: int | None, bound: int | None) -> str | None:
    """``normal`` / ``hard`` / ``soft``, or None if the occurrence is ignored."""
    if task_date < hs or task_date > extra_day:
        return None
    if task_date < extra_day:
        return "normal"
    if cutoff is None:  # no shift-start restrictions: extra-day tasks all ignored
        return None
    if start_min <= cutoff:
        return "hard"
    end = end_min if end_min > start_min else end_min + DAY  # ends next day if it crosses midnight
    if bound is not None and end <= bound:
        return "soft"
    return None


def build_unique_tasks(data: dict, rules: ResourceRules | None = None,
                       with_category: bool = False) -> dict[str, dict]:
    """Combine each turnaround with each of its tasks into a unique task.

    With ``rules``, apply the resource filter and horizon/extra-day logic from
    the module docstring. ``with_category=True`` adds each task's ``category``
    (``normal``/``hard``/``soft``); it is not part of the written output.
    Kept tasks are numbered T1..Tn.
    """
    if rules is not None:
        hs, extra_day = _horizon_dates(data)
        cutoff = carryover_cutoff(rules)
        bound = soft_bound(rules) if cutoff is not None else None

    templates = {t["Id"]: t for t in data.get("Tasks", [])}
    unique: dict[str, dict] = {}
    n = 0
    for turn in data.get("Turnarounds", []):
        ref_date = reference_date(turn)
        for task_id in turn.get("Tasks", []):
            if task_id not in templates:
                raise KeyError(
                    f"Turnaround {turn.get('UniqueTurnID')} ({turn.get('TurnID')}) "
                    f"references unknown task id {task_id}"
                )
            task = templates[task_id]
            task_date = ref_date + timedelta(days=int(task.get("DemandDateDelta") or 0))
            record = {
                "unique_turn_id": turn["UniqueTurnID"],
                "task_id": task_id,
                "turn_id": turn["TurnID"],
                "service": task["Service"],
                "start_time": task["Start"],
                "end_time": task["End"],
                "date": task_date.isoformat(),
                "demand": task["NumResources"],
            }
            if rules is not None:
                if rules.name and task.get("Resource") != rules.name:
                    continue
                category = classify(task_date, _hhmm(task["Start"]), _hhmm(task["End"]),
                                    hs, extra_day, cutoff, bound)
                if category is None or (category == "soft" and not rules.include_soft):
                    continue
                if with_category:
                    record["category"] = category
            n += 1
            unique[f"T{n}"] = record
    return unique


def run(config_path: str = DEFAULT_CONFIG) -> str:
    """Read the configured input, write the unique tasks, return the output path."""
    input_path, output_path, rules = read_config(config_path)
    with open(input_path, encoding="utf-8") as f:
        data = json.load(f)

    result = {
        "PlanningHorizon": data.get("PlanningHorizon"),
        "UniqueTasks": build_unique_tasks(data, rules, with_category=rules is not None),
    }
    categories = [t.pop("category", None) for t in result["UniqueTasks"].values()]

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    summary = ""
    if rules is not None:
        counts = {c: categories.count(c) for c in ("normal", "hard", "soft")}
        cutoff, bound = carryover_cutoff(rules), None
        if cutoff is not None:
            bound = soft_bound(rules)
        fmt = lambda m: "-" if m is None else f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
        summary = (f" ({', '.join(f'{k} {v}' for k, v in counts.items())}; "
                   f"cutoff {fmt(cutoff)}, soft bound {fmt(bound)})")
    print(f"{len(data.get('Turnarounds', []))} turnarounds -> {len(result['UniqueTasks'])} unique tasks"
          f"{summary} written to {output_path}")
    return output_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="path to config.ini")
    args = parser.parse_args(argv)
    try:
        run(args.config)
    except (OSError, KeyError, ValueError, configparser.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
