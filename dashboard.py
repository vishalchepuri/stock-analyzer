"""The Prefab user interface for the job hunt.

build_dashboard() only draws. It gets the saved jobs (already scored against the resume by
the server), so it needs no network and is easy to test.

Read it top to bottom and you can see the page: a title, four metric cards, a box of
follow-ups that are due, the pipeline by stage, the skills most often missing, and a
searchable table, then one tab per stage.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo

from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    H2,
    Alert,
    AlertDescription,
    AlertTitle,
    Card,
    CardContent,
    Column,
    DataTable,
    DataTableColumn,
    Grid,
    Metric,
    Muted,
    Tab,
    Tabs,
    Text,
)
from prefab_ui.components.charts import BarChart, ChartSeries

IST = ZoneInfo("Asia/Kolkata")
STAGES = ["saved", "applied", "interview", "offer", "rejected", "withdrawn"]
ACTIVE = {"saved", "applied", "interview"}
FOLLOW_UP_DAYS = 7


def _days_since(day: str | None) -> int | None:
    if not day:
        return None
    try:
        return (date.today() - date.fromisoformat(day[:10])).days
    except ValueError:
        return None


def follow_up_reason(job: dict) -> str | None:
    """Why this job needs the person now, or None."""
    status = job.get("status")
    due = job.get("next_step_on")
    if due and status in ACTIVE | {"offer"}:
        late = _days_since(due)
        if late is not None and late >= 0:
            step = job.get("next_step") or "next step"
            return f"{step} was due {'today' if late == 0 else f'{late} day(s) ago'}"
    if status == "applied":
        waited = _days_since(job.get("updated_at"))
        if waited is not None and waited >= FOLLOW_UP_DAYS:
            return f"no change for {waited} days since applying; send a follow-up"
    if status == "saved" and job.get("expired"):
        return "the posting has closed; apply only if the site still takes applications"
    return None


def make_rows(jobs: list[dict]) -> dict:
    rows = []
    for job in jobs:
        match = job.get("match") or {}
        missing = match.get("missing_required", []) + match.get("missing_nice", [])
        rows.append(
            {
                "id": job["id"],
                "title": job.get("title", ""),
                "company": job.get("company", ""),
                "location": job.get("location", ""),
                "status": job.get("status", "saved"),
                "score": match.get("score"),
                "missing": ", ".join(missing[:6]),
                "applied_on": job.get("applied_on") or "",
                "next_step": " ".join(x for x in [job.get("next_step") or "", job.get("next_step_on") or ""] if x),
                "follow_up": follow_up_reason(job),
            }
        )
    by_status = {s: sum(r["status"] == s for r in rows) for s in STAGES}
    skills = Counter()
    for job in jobs:
        if job.get("status") in ACTIVE:
            match = job.get("match") or {}
            skills.update(match.get("missing_required", []))
            skills.update(match.get("missing_nice", []))
    return {
        "rows": rows,
        "by_status": by_status,
        "follow_up": [r for r in rows if r["follow_up"]],
        "missing_skills": skills.most_common(8),
    }


def build_dashboard(title: str, jobs: list[dict], resume_is_sample: bool = False) -> PrefabApp:
    summary = make_rows(jobs)
    rows, by_status = summary["rows"], summary["by_status"]
    scored = [r for r in rows if r["score"] is not None]
    active = [r for r in rows if r["status"] in ACTIVE]
    best_open = max((r for r in scored if r["status"] == "saved"), key=lambda r: r["score"], default=None)
    applied_total = sum(by_status[s] for s in ("applied", "interview", "offer", "rejected"))
    replied = sum(by_status[s] for s in ("interview", "offer"))
    updated = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")

    with PrefabApp(title=title) as app:
        with Column(gap=4, css_class="p-6"):
            H2(title)
            Muted(f"Updated {updated}. Match scores compare each job with your resume; they guide, they do not decide.")

            if resume_is_sample:
                with Alert(variant="warning"):
                    AlertTitle("Scores use the SAMPLE resume")
                    AlertDescription("Save your own resume as data/resume.md to see your real match scores.")

            if not jobs:
                with Alert(variant="info"):
                    AlertTitle("No jobs saved yet")
                    AlertDescription("Ask the agent to save a job from its link, for example: save this job post and check my match.")
                return app

            with Grid(columns=4, gap=4):
                for label, value, description in [
                    ("Active", len(active), "saved, applied or interviewing"),
                    ("Applied", applied_total, f"{replied} got an interview or offer"),
                    ("Average match", f"{round(sum(r['score'] for r in scored) / len(scored))}%" if scored else "-", "across all saved jobs"),
                    ("Best not applied", f"{best_open['score']}%" if best_open else "-", best_open["title"][:40] if best_open else "nothing saved"),
                ]:
                    with Card():
                        with CardContent(css_class="p-4"):
                            Metric(label=label, value=value, description=description)

            if summary["follow_up"]:
                with Alert(variant="warning"):
                    AlertTitle(f"{len(summary['follow_up'])} job(s) need you")
                    AlertDescription("; ".join(f"{r['id']} {r['company']}: {r['follow_up']}" for r in summary["follow_up"]))

            with Grid(columns=2, gap=4):
                with Column(gap=2):
                    Text("Applications by stage")
                    BarChart(
                        data=[{"stage": s, "jobs": n} for s, n in by_status.items() if n or s in ACTIVE],
                        series=[ChartSeries(data_key="jobs", label="Jobs")],
                        x_axis="stage",
                        height=220,
                        animate=False,
                    )
                with Column(gap=2):
                    Text("Skills most often missing (active jobs): learn or add these")
                    if summary["missing_skills"]:
                        BarChart(
                            data=[{"skill": s, "jobs": n} for s, n in summary["missing_skills"]],
                            series=[ChartSeries(data_key="jobs", label="Jobs asking for it")],
                            x_axis="skill",
                            height=220,
                            horizontal=True,
                            animate=False,
                        )
                    else:
                        Muted("No missing skills in the active jobs.")

            if scored:
                Text("Match score per job")
                BarChart(
                    data=[{"job": f"{r['id']} {r['company'][:18]}", "score": r["score"]} for r in sorted(scored, key=lambda r: -r["score"])],
                    series=[ChartSeries(data_key="score", label="Match %")],
                    x_axis="job",
                    height=220,
                    animate=False,
                )

            columns = [
                DataTableColumn(key="id", header="Id", sortable=True),
                DataTableColumn(key="title", header="Role", sortable=True),
                DataTableColumn(key="company", header="Company", sortable=True),
                DataTableColumn(key="location", header="Location"),
                DataTableColumn(key="status", header="Status", sortable=True),
                DataTableColumn(key="score", header="Match %", sortable=True, format="number", align="right"),
                DataTableColumn(key="missing", header="Missing skills"),
                DataTableColumn(key="applied_on", header="Applied", sortable=True),
                DataTableColumn(key="next_step", header="Next step"),
            ]
            table_rows = [{k: v for k, v in r.items() if k != "follow_up"} for r in rows]
            with Tabs(value="all", variant="line"):
                with Tab(title=f"All ({len(rows)})", value="all"):
                    DataTable(columns=columns, rows=table_rows, search=True)
                for stage in STAGES:
                    stage_rows = [r for r in table_rows if r["status"] == stage]
                    if stage_rows:
                        with Tab(title=f"{stage.capitalize()} ({len(stage_rows)})", value=stage):
                            DataTable(columns=columns, rows=stage_rows, search=True)
    return app
