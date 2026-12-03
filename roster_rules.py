"""Portal glue for ``validate_roster.py``: dataset loading, roster format check, scoring.

A dataset is two JSON files:

* ``tasks.json``  - unique tasks (``task_data_<RES>_unique_tasks.json`` from ``build_unique_tasks.py``)
* ``config.json`` - run configuration (``wfo_run_configuration <n>.json``) with exactly one resource

A submission is one roster JSON per dataset, in the ``output_roster.json`` format::

    [{"roster_id": 1, "days": [{"date": "2026-11-30", "day": "Mon",
                                "shift": {"start": "21:30", "end": "06:30", "shift_length_hours": 9},
                                "tasks": ["T2", "T157"]}, ...]}, ...]

``shift: "OFF"`` is a day off; ``tasks`` are keys of the unique-task file.

The rules are ``validate_roster.validate()``. ``Result`` carries the fields the portal stores
(``store.record_submission``) and ranks on (``leaderboard``):

* valid        - no violations
* coverage     - tasks fully staffed / all unique tasks
* headcount    - rosters with at least one shift
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import validate_roster
from validate_roster import readers

MAX_VIOLATIONS_STORED = 5000


class FormatError(ValueError):
    """The roster file can't be read at all. The portal rejects it without using the weekly slot."""


@dataclass
class Dataset:
    tasks: readers.UniqueTaskFile
    config: readers.RunConfig
    resource: str

    @property
    def n_tasks(self) -> int:
        return len(self.tasks.tasks)

    @property
    def n_days(self) -> int:
        return (self.config.horizon_end.date() - self.config.horizon_start.date()).days + 1


@dataclass
class Result:
    valid: bool
    coverage: float
    tasks_covered: int
    tasks_total: int
    headcount: int
    n_violations: int = 0          # all violations; ``violations`` keeps the first MAX_VIOLATIONS_STORED
    violations: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    by_resource: dict = field(default_factory=dict)  # {resource: {tasks_covered, tasks_total, headcount, stats}}


def load_dataset(tasks_source, config_source) -> Dataset:
    """Read and cross-check a dataset; ``ValueError`` with a readable message if it is unusable."""
    tasks = readers.read_unique_tasks(tasks_source)
    config = readers.read_run_config(config_source)
    if len(config.resources) != 1:
        raise ValueError(f"the run configuration must list exactly one resource "
                         f"(has: {', '.join(config.resources) or 'none'})")
    if not tasks.tasks:
        raise ValueError("the unique-task file has no tasks")
    return Dataset(tasks, config, next(iter(config.resources)))


def check_format(roster_bytes: bytes) -> list[readers.Roster]:
    """Parse the roster; ``FormatError`` if it isn't readable JSON in the roster format."""
    try:
        rosters = readers.read_rosters(roster_bytes)
    except ValueError as e:  # JSONDecodeError and UnicodeDecodeError are ValueErrors too
        raise FormatError(f"not a readable roster file: {str(e).replace('<bytes>: ', '')}") from None
    if not rosters:
        raise FormatError("the roster file has no rosters")
    return rosters


def evaluate(ds: Dataset, roster_source) -> Result:
    """Validate a roster (bytes, path, or already-parsed rosters) against the dataset."""
    rosters = roster_source if isinstance(roster_source, list) else check_format(
        roster_source if isinstance(roster_source, bytes) else open(roster_source, "rb").read())
    rep = validate_roster.validate(ds.tasks, ds.config, rosters, ds.resource)
    s = rep.stats
    covered, total, heads = s["tasks"]["fully_staffed"], s["tasks"]["total"], s["rosters"]["headcount"]
    return Result(
        valid=rep.valid,
        coverage=covered / total if total else 0.0,
        tasks_covered=covered,
        tasks_total=total,
        headcount=heads,
        n_violations=len(rep.violations),
        violations=[asdict(v) for v in rep.violations[:MAX_VIOLATIONS_STORED]],
        warnings=[f"{w.rule}: {w.message}" for w in rep.warnings],
        by_resource={ds.resource: {"tasks_covered": covered, "tasks_total": total, "headcount": heads,
                                   "stats": s}},
    )
