"""Leaderboard keeps each team's best valid score; only a valid (zero-violation) result can replace it."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import leaderboard  # noqa: E402

_ids = iter(range(1, 1000))


def res(team, coverage, headcount, at, valid=True, dataset="D1"):
    return {"team": team, "dataset": dataset, "valid": int(valid), "coverage": coverage,
            "tasks_covered": round(coverage * 100), "tasks_total": 100, "headcount": headcount,
            "submitted_at": f"2026-12-03T{at}:00", "submission_id": next(_ids)}


def board(results, dataset="D1"):
    lb = leaderboard.per_dataset(results, dataset)
    return {row["Team"]: (row["Coverage %"], row["Headcount"]) for _, row in lb.iterrows()}


def test_later_worse_valid_result_does_not_replace_best():
    rs = [res("A", 0.90, 50, "10:00"), res("A", 0.80, 40, "11:00")]
    assert board(rs) == {"A": (90.0, 50)}


def test_invalid_result_is_ignored_even_if_better():
    rs = [res("A", 0.90, 50, "10:00"), res("A", 1.00, 30, "11:00", valid=False)]
    assert board(rs) == {"A": (90.0, 50)}


def test_later_better_valid_result_replaces_best():
    rs = [res("A", 0.90, 50, "10:00"), res("A", 0.95, 55, "11:00")]
    assert board(rs) == {"A": (95.0, 55)}


def test_same_coverage_lower_headcount_wins():
    rs = [res("A", 0.90, 50, "10:00"), res("A", 0.90, 45, "11:00")]
    assert board(rs) == {"A": (90.0, 45)}


def test_only_invalid_results_means_not_on_board():
    rs = [res("A", 0.90, 50, "10:00", valid=False), res("B", 0.50, 20, "10:00")]
    assert board(rs) == {"B": (50.0, 20)}


def test_best_is_kept_per_dataset():
    rs = [res("A", 0.90, 50, "10:00", dataset="D1"), res("A", 0.70, 30, "11:00", dataset="D2"),
          res("A", 0.60, 20, "12:00", dataset="D1")]
    assert board(rs, "D1") == {"A": (90.0, 50)}
    assert board(rs, "D2") == {"A": (70.0, 30)}
    overall = leaderboard.overall(rs, ["D1", "D2"]).iloc[0]
    assert (overall["Average coverage %"], overall["Total headcount"]) == (80.0, 80)
