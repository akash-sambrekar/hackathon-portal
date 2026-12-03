"""Readers for the task-builder JSON files.

* ``read_run_config``   - run configuration, e.g. ``wfo_run_configuration 36.json``
* ``read_unique_tasks`` - unique-task file written by ``build_unique_tasks.py``
* ``read_rosters``      - roster file, e.g. ``output_rosters.json``

Each reader picks out only the fields it knows and ignores any others, so
files carrying extra fields (for example a full run configuration with
``utilization_type`` or ``briefing_policy``, or UI task records with
``coverage``/``status``) still load. A missing required field, or a value of
the wrong shape, raises ``ValueError`` naming the file and the field.

Each reader takes a path, a JSON string, bytes, or already-parsed data.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

_MISSING = object()


# --------------------------------------------------------------------------- helpers

def _load(source: Any) -> tuple[Any, str]:
    """(parsed JSON, label for error messages) from a path, JSON text, bytes or parsed data."""
    if isinstance(source, (bytes, bytearray)):
        return json.loads(source.decode("utf-8-sig")), "<bytes>"
    if isinstance(source, (str, os.PathLike)):
        text = os.fspath(source)
        if not text.lstrip().startswith(("{", "[")) and os.path.isfile(text):
            with open(text, encoding="utf-8-sig") as f:
                return json.load(f), text
        try:
            return json.loads(text), "<json text>"
        except json.JSONDecodeError:
            raise FileNotFoundError(f"File not found: {text}") from None
    return source, "<data>"


def _get(obj: Any, key: str, where: str, default: Any = _MISSING) -> Any:
    """``obj[key]``; ``default`` if absent or null; ValueError if absent and required."""
    if not isinstance(obj, dict):
        raise ValueError(f"{where}: expected an object, got {type(obj).__name__}")
    value = obj.get(key)
    if value is None:
        if default is _MISSING:
            raise ValueError(f"{where}: missing required field '{key}'")
        return default
    return value


def _list(value: Any, where: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{where}: expected a list, got {type(value).__name__}")
    return value


def _hhmm(value: Any, where: str) -> str:
    """Validate an ``HH:MM`` time of day and return it normalised (e.g. ``6:00`` -> ``06:00``)."""
    try:
        t = datetime.strptime(str(value).strip(), "%H:%M")
    except ValueError:
        raise ValueError(f"{where}: expected a time HH:MM, got {value!r}") from None
    return t.strftime("%H:%M")


def _date(value: Any, where: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ValueError(f"{where}: expected a date YYYY-MM-DD, got {value!r}") from None


def _datetime(value: Any, where: str) -> datetime:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f"{where}: expected a date-time YYYY-MM-DDTHH:MM:SS, got {value!r}") from None


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{where}: expected a number, got {value!r}")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{where}: expected a number, got {value!r}") from None


def _int(value: Any, where: str) -> int:
    n = _number(value, where)
    if n != int(n):
        raise ValueError(f"{where}: expected a whole number, got {value!r}")
    return int(n)


def _bool(value: Any, where: str) -> bool:
    if isinstance(value, bool):
        return value
    if str(value).strip().lower() in ("true", "1", "yes"):
        return True
    if str(value).strip().lower() in ("false", "0", "no"):
        return False
    raise ValueError(f"{where}: expected true/false, got {value!r}")


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


# --------------------------------------------------------------------------- run configuration

@dataclass(frozen=True)
class TimeWindow:
    """An inclusive time-of-day window; ``start > end`` means it wraps past midnight."""

    start: str  # "HH:MM"
    end: str    # "HH:MM"

    @property
    def start_minutes(self) -> int:
        return _minutes(self.start)

    @property
    def end_minutes(self) -> int:
        return _minutes(self.end)

    @property
    def wraps_midnight(self) -> bool:
        return self.start_minutes > self.end_minutes


@dataclass
class ResourceConfig:
    resource: str
    shift_lengths_hours: list[float]
    max_working_hours: float  # per week
    shift_start_restrictions: list[TimeWindow] = field(default_factory=list)
    shift_end_restrictions: list[TimeWindow] = field(default_factory=list)
    min_days_off: int = 0
    max_days_off: int = 7
    min_rest_hours: float = 0.0  # minimum_rest_between_consecutive_shifts
    consecutive_day_off: bool = False


@dataclass
class RunConfig:
    horizon_start: datetime
    horizon_end: datetime
    resources: dict[str, ResourceConfig]  # keyed by resource name

    def resource(self, name: str) -> ResourceConfig:
        if name not in self.resources:
            raise ValueError(f"Resource {name!r} not in run configuration (has: {', '.join(self.resources)})")
        return self.resources[name]


def _windows(value: Any, where: str) -> list[TimeWindow]:
    return [TimeWindow(_hhmm(_get(w, "start_time", f"{where}[{i}]"), f"{where}[{i}].start_time"),
                       _hhmm(_get(w, "end_time", f"{where}[{i}]"), f"{where}[{i}].end_time"))
            for i, w in enumerate(_list(value, where))]


def read_run_config(source: Any) -> RunConfig:
    """Read a run configuration. Required: ``PlanningHorizonStart``, ``PlanningHorizonEnd``,
    ``resources[].resource``, ``...shift_policy.daily.shift_lengths`` and
    ``...shift_policy.weekly.max_working_hours``. Everything else is optional; unknown
    fields are ignored."""
    data, src = _load(source)
    hs = _datetime(_get(data, "PlanningHorizonStart", src), f"{src}: PlanningHorizonStart")
    he = _datetime(_get(data, "PlanningHorizonEnd", src), f"{src}: PlanningHorizonEnd")
    if he < hs:
        raise ValueError(f"{src}: PlanningHorizonEnd is before PlanningHorizonStart")

    resources: dict[str, ResourceConfig] = {}
    for i, r in enumerate(_list(_get(data, "resources", src), f"{src}: resources")):
        w = f"{src}: resources[{i}]"
        name = str(_get(r, "resource", w))
        w = f"{src}: resources[{i}] ({name})"
        if name in resources:
            raise ValueError(f"{w}: resource listed twice")
        sc = _get(r, "shift_configuration", w)
        restr = _get(sc, "shift_restrictions", f"{w}.shift_configuration", {})
        policy = _get(sc, "shift_policy", f"{w}.shift_configuration")
        daily = _get(policy, "daily", f"{w}.shift_policy")
        weekly = _get(policy, "weekly", f"{w}.shift_policy")
        lengths = [_number(h, f"{w}.shift_lengths[{j}]")
                   for j, h in enumerate(_list(_get(daily, "shift_lengths", f"{w}.daily"), f"{w}.shift_lengths"))]
        if not lengths:
            raise ValueError(f"{w}.shift_lengths: needs at least one shift length")
        resources[name] = ResourceConfig(
            resource=name,
            shift_lengths_hours=lengths,
            max_working_hours=_number(_get(weekly, "max_working_hours", f"{w}.weekly"), f"{w}.max_working_hours"),
            shift_start_restrictions=_windows(
                _get(restr, "shift_start_restrictions", f"{w}.shift_restrictions", []),
                f"{w}.shift_start_restrictions"),
            shift_end_restrictions=_windows(
                _get(restr, "shift_end_restrictions", f"{w}.shift_restrictions", []),
                f"{w}.shift_end_restrictions"),
            min_days_off=_int(_get(weekly, "min_days_off", f"{w}.weekly", 0), f"{w}.min_days_off"),
            max_days_off=_int(_get(weekly, "max_days_off", f"{w}.weekly", 7), f"{w}.max_days_off"),
            min_rest_hours=_number(_get(weekly, "minimum_rest_between_consecutive_shifts", f"{w}.weekly", 0),
                                   f"{w}.minimum_rest_between_consecutive_shifts"),
            consecutive_day_off=_bool(_get(sc, "consecutive_day_off", f"{w}.shift_configuration", False),
                                      f"{w}.consecutive_day_off"),
        )
    return RunConfig(hs, he, resources)


# --------------------------------------------------------------------------- unique tasks

@dataclass
class UniqueTask:
    key: str              # "T1", "T2", ...
    unique_turn_id: int
    task_id: int
    turn_id: str
    service: str
    start_time: str       # "HH:MM"
    end_time: str         # "HH:MM"; at or before start_time = ends the next day
    date: date            # date the task starts
    demand: int


@dataclass
class UniqueTaskFile:
    horizon_start: datetime | None
    horizon_end: datetime | None
    tasks: dict[str, UniqueTask]  # keyed "T1", "T2", ... in file order


def read_unique_tasks(source: Any) -> UniqueTaskFile:
    """Read the unique-task file (``{"PlanningHorizon": ..., "UniqueTasks": {"T1": {...}}}``).
    A bare ``{"T1": {...}}`` mapping is accepted too (no horizon). Extra fields on the
    file or on a task (e.g. ``coverage``, ``status``) are ignored."""
    data, src = _load(source)
    if not isinstance(data, dict):
        raise ValueError(f"{src}: expected an object")
    hs = he = None
    if "UniqueTasks" in data:
        ph = data.get("PlanningHorizon") or {}
        if ph:
            hs = _datetime(_get(ph, "PlanningHorizonStart", f"{src}: PlanningHorizon"), f"{src}: PlanningHorizonStart")
            he = _datetime(_get(ph, "PlanningHorizonEnd", f"{src}: PlanningHorizon"), f"{src}: PlanningHorizonEnd")
        records = _get(data, "UniqueTasks", src)
    else:
        records = data
    if not isinstance(records, dict):
        raise ValueError(f"{src}: UniqueTasks must be an object keyed by task id")

    tasks: dict[str, UniqueTask] = {}
    for key, t in records.items():
        w = f"{src}: {key}"
        tasks[key] = UniqueTask(
            key=key,
            unique_turn_id=_int(_get(t, "unique_turn_id", w), f"{w}.unique_turn_id"),
            task_id=_int(_get(t, "task_id", w), f"{w}.task_id"),
            turn_id=str(_get(t, "turn_id", w)),
            service=str(_get(t, "service", w)),
            start_time=_hhmm(_get(t, "start_time", w), f"{w}.start_time"),
            end_time=_hhmm(_get(t, "end_time", w), f"{w}.end_time"),
            date=_date(_get(t, "date", w), f"{w}.date"),
            demand=_int(_get(t, "demand", w), f"{w}.demand"),
        )
    return UniqueTaskFile(hs, he, tasks)


# --------------------------------------------------------------------------- rosters

@dataclass
class Shift:
    start: str  # "HH:MM"
    end: str    # "HH:MM"; at or before start = ends the next day
    shift_length_hours: float


@dataclass
class RosterDay:
    date: date
    day: str
    shift: Shift | None  # None = day off ("OFF" in the file)
    tasks: list[str]     # unique-task keys, e.g. ["T2", "T3"]

    @property
    def is_off(self) -> bool:
        return self.shift is None


@dataclass
class Roster:
    roster_id: int
    days: list[RosterDay]


DAY_OFF = "OFF"


def read_rosters(source: Any) -> list[Roster]:
    """Read a roster file: a list of ``{"roster_id", "days": [{"date", "day", "shift", "tasks"}]}``.
    ``shift: "OFF"`` is a day off (``RosterDay.shift`` is then None); for older files null or a
    missing ``shift`` is read the same way. Any other text is an error. Tasks on a day off are kept as given (the
    roster validator reports them, as it does duplicate ``roster_id``s). Extra fields (e.g. ``employee_code``, ``ot_hours``)
    are ignored."""
    data, src = _load(source)
    rosters: list[Roster] = []
    for i, r in enumerate(_list(data, src)):
        rid = _int(_get(r, "roster_id", f"{src}: [{i}]"), f"{src}: [{i}].roster_id")
        w = f"{src}: roster {rid}"
        days: list[RosterDay] = []
        for j, d in enumerate(_list(_get(r, "days", w), f"{w}.days")):
            dw = f"{w}.days[{j}]"
            s = _get(d, "shift", dw, None)
            shift = None
            if isinstance(s, str):
                if s.strip().upper() != DAY_OFF:
                    raise ValueError(f"{dw}.shift: expected a shift object or {DAY_OFF!r}, got {s!r}")
            elif s is not None:
                shift = Shift(
                    start=_hhmm(_get(s, "start", f"{dw}.shift"), f"{dw}.shift.start"),
                    end=_hhmm(_get(s, "end", f"{dw}.shift"), f"{dw}.shift.end"),
                    shift_length_hours=_number(_get(s, "shift_length_hours", f"{dw}.shift"),
                                               f"{dw}.shift.shift_length_hours"),
                )
            tasks = [str(t) for t in _list(_get(d, "tasks", dw, []), f"{dw}.tasks")]
            days.append(RosterDay(_date(_get(d, "date", dw), f"{dw}.date"), str(_get(d, "day", dw, "")), shift, tasks))
        rosters.append(Roster(rid, days))
    return rosters
