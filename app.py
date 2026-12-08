"""Hackathon submission portal: minimum ground-staff headcount.

Run:  streamlit run app.py
Admin password: PORTAL_ADMIN_PASSWORD env var, or admin_password in .streamlit/secrets.toml
Database: database_url in .streamlit/secrets.toml, or PORTAL_DATABASE_URL; local SQLite if neither is set
"""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pandas as pd
import streamlit as st

import leaderboard
import roster_rules
import store

st.set_page_config(page_title="Rostering Hackathon", page_icon="🛫", layout="wide")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def secret(key: str) -> str | None:
    try:
        return st.secrets.get(key)
    except Exception:  # no secrets.toml
        return None


def admin_password() -> str | None:
    return secret("admin_password") or os.environ.get("PORTAL_ADMIN_PASSWORD")


try:
    store.init(secret("database_url"))
except Exception as e:
    st.error(f"Can't connect to the database ({type(e).__name__}). Check `database_url` in the app's secrets.")
    st.stop()


@st.cache_resource(show_spinner="Loading dataset…", max_entries=20)
def load_ds(name: str, version: str | None):
    return roster_rules.load_dataset(*store.dataset_data(name))


def get_ds(name: str):
    """Parsed dataset; reloaded when its files are replaced (``updated_at`` changes)."""
    version = next((d["updated_at"] for d in store.list_datasets() if d["name"] == name), None)
    return load_ds(name, version)


DEFAULT_DAILY_LIMIT = 10


def daily_limit() -> int:
    return int(store.get_setting("daily_limit", str(DEFAULT_DAILY_LIMIT)))


def submissions_open() -> bool:
    return store.get_setting("open", "1") == "1"


def day_reset_text() -> str:
    nxt = store.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return f"{nxt:%a %d %b %Y, %H:%M} ({store.TZ.key})"


VIOLATION_COLUMNS = ["rule", "roster_id", "date", "task", "message"]


def violations_df(rows: list[dict]) -> pd.DataFrame:
    """Broken rules as a table; known columns first, then any others the rows carry."""
    if not rows:
        return pd.DataFrame(columns=VIOLATION_COLUMNS)
    df = pd.DataFrame(rows)
    first = [c for c in VIOLATION_COLUMNS if c in df.columns]
    return df[first + [c for c in df.columns if c not in first]]


def show_stats(stats: dict) -> None:
    """Summary from validate_roster (tasks, staff, utilization)."""
    t, r, u = stats["tasks"], stats["resources"], stats["utilization"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Tasks fully staffed", f"{t['fully_staffed']} / {t['total']}",
              help=f"{t['partially_staffed']} partially staffed, {t['unassigned']} unassigned")
    c2.metric("Staff assigned", f"{r['assigned']} / {r['required']}",
              help="Required = sum of task demand; staff beyond a task's demand isn't counted"
                   + (f" ({r['over_assigned']} over-assigned)" if r["over_assigned"] else ""))
    c3.metric("Utilization", f"{u['utilization_pct']}%",
              help=f"{u['task_hours']} task h / {u['available_hours']} available h "
                   f"(headcount x {u['max_working_hours_per_week']} h x {u['weeks']} weeks)")
    c4.metric("Shift utilization", f"{u['shift_utilization_pct']}%",
              help=f"{u['task_hours']} task h / {u['rostered_shift_hours']} rostered shift h")


def show_result(ds_name: str, r: dict, key: str) -> None:
    status = "✅ Valid" if r["valid"] else f"❌ Invalid — {r['n_violations']} broken rule(s)"
    with st.expander(f"**{ds_name}** · {status} · coverage {r['coverage'] * 100:.2f}% "
                     f"({r['tasks_covered']}/{r['tasks_total']}) · headcount {r['headcount']}",
                     expanded=not r["valid"]):
        by_res = json.loads(r["by_resource_json"]) if isinstance(r.get("by_resource_json"), str) else r.get("by_resource", {})
        stats = [v["stats"] for v in by_res.values() if isinstance(v, dict) and "stats" in v]
        if stats:
            show_stats(stats[0])
        elif by_res:
            st.dataframe(pd.DataFrame([{"Resource": k, "Tasks covered": v["tasks_covered"],
                                        "Tasks total": v["tasks_total"], "Headcount": v["headcount"]}
                                       for k, v in sorted(by_res.items())]),
                         hide_index=True, width="stretch")
        for w in json.loads(r["warnings_json"]) if isinstance(r.get("warnings_json"), str) else []:
            st.warning(w)
        vs = json.loads(r["violations_json"]) if isinstance(r.get("violations_json"), str) else []
        if vs:
            df = violations_df(vs)
            st.write("Broken rules by type:")
            st.dataframe(df["rule"].value_counts().rename_axis("Rule").reset_index(name="Count"),
                         hide_index=True)
            st.dataframe(df.head(500), hide_index=True, width="stretch")
            if len(df) > 500:
                st.caption(f"Showing 500 of {len(df)}. Download the full list below.")
            st.download_button("Download broken rules (CSV)", df.to_csv(index=False).encode(),
                               file_name=f"{ds_name}_violations.csv", key=f"dl_{key}")


ROSTER_EXAMPLE = """[
  {
    "roster_id": 1,
    "days": [
      {"date": "2026-11-30", "day": "Mon",
       "shift": {"start": "21:30", "end": "06:30", "shift_length_hours": 9},
       "tasks": ["T2", "T157", "T313"]},
      {"date": "2026-12-05", "day": "Sat", "shift": "OFF", "tasks": []}
    ]
  }
]"""


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
def page_leaderboards():
    st.title("🏆 Leaderboards")
    datasets = store.list_datasets(active_only=True)
    if not datasets:
        st.info("No datasets published yet.")
        return
    results = store.all_results()
    names = [d["name"] for d in datasets]
    st.caption("Ranked by coverage (higher wins), then headcount (lower wins), then submission time "
               "(earlier wins). Each team's best valid result counts. The leaderboard doesn't decide the winners: "
               "finalists' code is tested on further datasets.")
    tabs = st.tabs(["Overall"] + names)
    with tabs[0]:
        st.caption("Average coverage over all datasets (a dataset with no valid result counts as 0%), "
                   "then total headcount over the datasets qualified on.")
        st.dataframe(leaderboard.overall(results, names), hide_index=True, width="stretch")
    for tab, d in zip(tabs[1:], datasets):
        with tab:
            lb = leaderboard.per_dataset(results, d["name"])
            c1, c2, c3 = st.columns(3)
            c1.metric("Teams on board", len(lb))
            c2.metric("Best coverage", f"{lb['Coverage %'].max():.2f}%" if len(lb) else "—")
            c3.metric("Time limit", f"{d['time_limit_s']} s" if d["time_limit_s"] else "—")
            st.dataframe(lb, hide_index=True, width="stretch")


def login_box() -> dict | None:
    team = st.session_state.get("team")
    if team:
        c1, c2 = st.columns([4, 1])
        c1.success(f"Signed in as **{team['name']}**")
        if c2.button("Sign out"):
            st.session_state.pop("team")
            st.rerun()
        return team
    with st.form("login"):
        teams = [t["name"] for t in store.list_teams()]
        name = st.selectbox("Team", teams, index=None, placeholder="Choose your team")
        code = st.text_input("Access code", type="password")
        if st.form_submit_button("Sign in"):
            t = store.check_team(name or "", code)
            if t:
                st.session_state["team"] = {"id": t["id"], "name": t["name"]}
                st.rerun()
            st.error("Team or access code is wrong.")
    return None


def page_submit():
    st.title("📤 Submit a roster")
    team = login_box()
    if not team:
        return
    datasets = store.list_datasets(active_only=True)
    if not datasets:
        st.info("No datasets published yet.")
        return

    if "last_results" in st.session_state:
        sid, rs = st.session_state.pop("last_results")
        st.success(f"Submission #{sid} recorded. Results:")
        for name, r in rs:
            show_result(name, r, key=f"new_{sid}_{name}")
        st.divider()

    day = store.day_key(store.now())
    used = store.submissions_on_day(team["id"], day)
    limit = daily_limit()
    left = max(0, limit - used)
    st.info(f"Evaluated submissions today: **{used} / {limit}**. The count resets {day_reset_text()}. "
            "Files that can't be read (not JSON, not in the roster format, empty) are rejected without "
            "counting towards the limit.")

    with st.expander("Download dataset files"):
        st.caption("Each dataset has a unique-task file (tasks keyed `T1`, `T2`, …) and a run configuration "
                   "(planning horizon and shift rules).")
        for d in datasets:
            tasks, config = store.dataset_data(d["name"])
            c1, c2, c3 = st.columns([2, 2, 2])
            c1.write(f"**{d['name']}**" + (f" · time limit {d['time_limit_s']} s" if d["time_limit_s"] else ""))
            c2.download_button("Unique tasks JSON", tasks,
                               file_name=f"{d['name']}_unique_tasks.json", key=f"t_{d['id']}")
            c3.download_button("Run configuration JSON", config,
                               file_name=f"{d['name']}_run_configuration.json", key=f"c_{d['id']}")

    if not submissions_open():
        st.warning("Submissions are closed.")
        return
    if left == 0:
        st.warning("You have used today's submissions. You can submit again after the reset.")
        return

    st.write("Upload one roster JSON for each dataset you want scored. "
             "Datasets you leave empty keep your earlier best result.")
    with st.expander("Roster file format"):
        st.markdown("A list with one entry per employee. Each entry lists every day of the planning horizon "
                    'once; `"shift": "OFF"` is a day off, and `tasks` holds keys of the dataset\'s unique-task '
                    "file. A shift or task whose end is at or before its start ends the next day.")
        st.code(ROSTER_EXAMPLE, language="json")
    with st.form("submit", clear_on_submit=False):
        uploads = {}
        for d in datasets:
            uploads[d["name"]] = st.file_uploader(f"{d['name']} roster", type=["json"], key=f"r_{d['id']}")
        note = st.text_input("Note (optional)", placeholder="e.g. CP-SAT + local search v3")
        sent = st.form_submit_button("Submit for evaluation", type="primary")

    if not sent:
        return

    # 1. pre-check: rosters readable (does not use one of the day's submissions)
    chosen, errors = [], []
    for d in datasets:
        up = uploads[d["name"]]
        if not up:
            continue
        rb = up.getvalue()
        try:
            rosters = roster_rules.check_format(rb)
        except roster_rules.FormatError as e:
            errors.append(f"{d['name']}: {e}")
            continue
        chosen.append((d, rb, rosters))
    if errors:
        for e in errors:
            st.error(e)
        st.info("Nothing was recorded; this didn't count towards today's submissions.")
        return
    if not chosen:
        st.error("Upload files for at least one dataset.")
        return
    # re-check the limit at submit time (two tabs open, etc.)
    if store.submissions_on_day(team["id"], day) >= limit:
        st.warning("Today's submissions have already been used.")
        return

    # 2. validate and record
    results = []
    with st.spinner("Validating…"):
        for d, rb, rosters in chosen:
            res = roster_rules.evaluate(get_ds(d["name"]), rosters)
            results.append((d, res))  # the roster itself is not stored
    sid = store.record_submission(team["id"], note, results)
    st.session_state["last_results"] = (sid, [(d["name"], {
        "valid": res.valid, "n_violations": res.n_violations, "coverage": res.coverage,
        "tasks_covered": res.tasks_covered, "tasks_total": res.tasks_total, "headcount": res.headcount,
        "by_resource_json": json.dumps(res.by_resource), "warnings_json": json.dumps(res.warnings),
        "violations_json": json.dumps(res.violations),
    }) for d, res in results])
    st.rerun()


def page_my_submissions():
    st.title("🗂️ My submissions")
    team = login_box()
    if not team:
        return
    rows = store.team_results(team["id"])
    if not rows:
        st.info("No submissions yet.")
        return
    by_sub: dict[int, list[dict]] = {}
    for r in rows:
        by_sub.setdefault(r["submission_id"], []).append(r)
    for sid, rs in by_sub.items():
        st.subheader(f"Submission #{sid} · {rs[0]['submitted_at'][:16].replace('T', ' ')}"
                     + (f" · {rs[0]['note']}" if rs[0]["note"] else ""))
        for r in rs:
            show_result(r["dataset"], r, key=f"mine_{r['id']}")


def page_admin():
    st.title("🔧 Admin")
    pw = admin_password()
    if not pw:
        st.error("Set PORTAL_ADMIN_PASSWORD (or admin_password in .streamlit/secrets.toml) to enable admin.")
        return
    if not st.session_state.get("admin"):
        with st.form("admin_login"):
            p = st.text_input("Admin password", type="password")
            if st.form_submit_button("Sign in"):
                if p == pw:
                    st.session_state["admin"] = True
                    st.rerun()
                st.error("Wrong password.")
        return

    t_teams, t_ds, t_subs, t_set = st.tabs(["Teams", "Datasets", "Submissions", "Settings"])

    with t_teams:
        with st.form("add_team", clear_on_submit=True):
            name = st.text_input("New team name")
            if st.form_submit_button("Add team") and name.strip():
                try:
                    code = store.add_team(name)
                    st.session_state["new_code"] = (name.strip(), code)
                except Exception as e:  # unique name
                    st.error(f"Could not add team: {e}")
        if "new_code" in st.session_state:
            n, c = st.session_state["new_code"]
            st.success(f"Access code for **{n}** (shown once, send it to the team):")
            st.code(c)
        for t in store.list_teams():
            c1, c2, c3 = st.columns([3, 1, 1])
            c1.write(f"**{t['name']}** · added {t['created_at'][:10]}")
            if c2.button("New code", key=f"rc_{t['id']}"):
                st.session_state["new_code"] = (t["name"], store.reset_code(t["id"]))
                st.rerun()
            if c3.button("Delete", key=f"dt_{t['id']}"):
                store.delete_team(t["id"])
                st.session_state.pop("new_code", None)
                st.rerun()

    with t_ds:
        with st.form("add_ds", clear_on_submit=True):
            st.write("Add or replace a dataset (same name replaces its files; results already recorded "
                     "keep their scores).")
            name = st.text_input("Dataset name", placeholder="D1")
            c1, c2 = st.columns(2)
            tf = c1.file_uploader("Unique tasks JSON (task_data_<RES>_unique_tasks.json)", type=["json"])
            cf = c2.file_uploader("Run configuration JSON (wfo_run_configuration <n>.json)", type=["json"])
            c3, c4 = st.columns(2)
            tl = c3.number_input("Time limit (seconds)", min_value=0, value=600, step=60)
            order = c4.number_input("Display order", min_value=0, value=len(store.list_datasets()), step=1)
            if st.form_submit_button("Save dataset"):
                if not (name.strip() and tf and cf):
                    st.error("Give a name and both files.")
                else:
                    try:
                        ds = roster_rules.load_dataset(tf.getvalue(), cf.getvalue())
                        store.add_dataset(name.strip(), tf.getvalue(), cf.getvalue(), int(tl) or None, int(order))
                        st.success(f"Saved {name}: {ds.n_tasks} unique tasks, resource {ds.resource}, "
                                   f"{ds.n_days}-day horizon.")
                    except Exception as e:
                        st.error(f"Could not read the dataset: {e}")
        for d in store.list_datasets():
            c1, c2 = st.columns([4, 1])
            try:
                info = get_ds(d["name"])
                desc = (f"{info.n_tasks} tasks · {info.resource} · {info.config.horizon_start:%Y-%m-%d} to "
                        f"{info.config.horizon_end:%Y-%m-%d}")
            except Exception as e:
                desc = f"error: {e}"
            c1.write(f"**{d['name']}** · {desc} · limit {d['time_limit_s'] or '—'} s · "
                     f"{'live' if d['active'] else 'hidden'}")
            if c2.button("Hide" if d["active"] else "Publish", key=f"act_{d['id']}"):
                store.set_dataset_active(d["id"], not d["active"])
                st.rerun()

    with t_subs:
        subs = store.list_submissions()
        if not subs:
            st.info("No submissions yet.")
        else:
            df = pd.DataFrame(subs)[["id", "team", "submitted_at", "week_key", "n_datasets", "n_valid", "note"]]
            st.dataframe(df, hide_index=True, width="stretch")
            c1, c2 = st.columns([2, 1])
            sid = c1.selectbox("Submission", [s["id"] for s in subs],
                               format_func=lambda i: f"#{i} · " + next(s["team"] for s in subs if s["id"] == i))
            if c2.button("Delete submission (frees one of the team's submissions for that day)"):
                store.delete_submission(sid)
                st.rerun()
            for r in [r for r in store.all_results() if r["submission_id"] == sid]:
                show_result(r["dataset"], r, key=f"adm_{r['id']}")
        st.caption("Uploaded rosters aren't stored, only their scores, so results can't be re-checked "
                   "after a rule or dataset change; teams would need to resubmit.")

    with t_set:
        with st.form("settings"):
            lim = st.number_input("Evaluated submissions per team per day", min_value=1, value=daily_limit())
            op = st.toggle("Submissions open", value=submissions_open())
            if st.form_submit_button("Save"):
                store.set_setting("daily_limit", str(int(lim)))
                store.set_setting("open", "1" if op else "0")
                st.success("Saved.")
        st.caption(f"Days run 00:00 to 23:59 in {store.TZ.key} (set PORTAL_TZ to change).")
        if st.button("Sign out of admin"):
            st.session_state.pop("admin")
            st.rerun()


PAGES = {
    "Leaderboards": page_leaderboards,
    "Submit": page_submit,
    "My submissions": page_my_submissions,
    "Admin": page_admin,
}

with st.sidebar:
    st.header("Rostering Hackathon")
    choice = st.radio("Go to", list(PAGES), label_visibility="collapsed")
    st.caption("Minimum ground-staff headcount")

PAGES[choice]()
