"""The job tracker file: create, read, update and delete saved jobs in a local JSON file.

It knows nothing about MCP. The server turns its errors into messages for the model.

File (data/jobs.json by default, or the path in JOBS_FILE):
    {"version": 1, "next_id": 104, "jobs": [{"id": "J-101", "title": "...", "status": "applied", ...}]}

Safety, the same as the stock watchlist:
- A missing file is an empty tracker. It is created on the first write.
- A broken file is never overwritten. Every call raises StoreCorrupt until a person fixes it.
- Every write goes to a temporary file first and then replaces the real file in one step.
- Ids are never reused, so "J-104" always means the same job, even after a delete.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
MAX_JOBS = 200
STATUSES = ("saved", "applied", "interview", "offer", "rejected", "withdrawn")
_lock = threading.RLock()


class StoreError(Exception):
    """Something is wrong with the request (duplicate, missing, full)."""


class StoreCorrupt(Exception):
    """The file exists but cannot be read as a job tracker."""


class StoreWriteFailed(Exception):
    """The file could not be saved. Nothing changed."""


def path() -> Path:
    return Path(os.environ.get("JOBS_FILE", HERE / "data" / "jobs.json"))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> dict:
    file = path()
    if not file.exists():
        return {"version": 1, "next_id": 101, "jobs": []}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise StoreCorrupt(f"{file} is not a valid job tracker file ({e})") from e
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(j, dict) and isinstance(j.get("id"), str) for j in jobs):
        raise StoreCorrupt(f"{file} does not have the expected format {{'version': 1, 'jobs': [...]}}")
    highest = max((int(j["id"][2:]) for j in jobs if j["id"][2:].isdigit()), default=100)
    data["next_id"] = max(int(data.get("next_id") or 0), highest + 1)
    return data


def _save(data: dict) -> None:
    file = path()
    temp = None
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".jobs-", suffix=".tmp", dir=file.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, file)
    except OSError as e:
        if temp and os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass
        raise StoreWriteFailed(f"could not save {file}: {e}") from e


def _find(jobs: list[dict], job_id: str) -> dict | None:
    return next((j for j in jobs if j["id"] == job_id), None)


# --- Read ---
def list_jobs(status: str | None = None) -> list[dict]:
    with _lock:
        jobs = _load()["jobs"]
    return [j for j in jobs if status is None or j.get("status") == status]


def get_job(job_id: str) -> dict:
    with _lock:
        job = _find(_load()["jobs"], job_id)
    if job is None:
        raise StoreError(f"there is no job {job_id}")
    return job


def find_duplicate(url_key: str | None, title: str, company: str) -> dict | None:
    with _lock:
        for job in _load()["jobs"]:
            if url_key and job.get("url_key") == url_key:
                return job
            if job.get("title", "").lower() == title.lower() and job.get("company", "").lower() == company.lower():
                return job
    return None


# --- Create ---
def add_job(fields: dict) -> dict:
    with _lock:
        data = _load()
        jobs = data["jobs"]
        if len(jobs) >= MAX_JOBS:
            raise StoreError(f"the tracker is full ({MAX_JOBS} jobs)")
        duplicate = next(
            (j for j in jobs if (fields.get("url_key") and j.get("url_key") == fields["url_key"])
             or (j.get("title", "").lower() == fields["title"].lower() and j.get("company", "").lower() == fields["company"].lower())),
            None,
        )
        if duplicate:
            raise StoreError(f"this job is already saved as {duplicate['id']}")
        stamp = now()
        job = {
            "id": f"J-{data['next_id']}",
            **fields,
            "added_at": stamp,
            "updated_at": stamp,
            "history": [{"status": fields.get("status", "saved"), "at": stamp}],
        }
        data["next_id"] += 1
        data["jobs"] = jobs + [job]
        _save(data)
        return job


# --- Update ---
EDITABLE = {"status", "notes", "match", "title", "company", "location", "applied_on", "next_step", "next_step_on"}


def update_job(job_id: str, changes: dict) -> dict:
    if not changes or set(changes) - EDITABLE:
        raise StoreError(f"only {sorted(EDITABLE)} can be changed")
    with _lock:
        data = _load()
        job = _find(data["jobs"], job_id)
        if job is None:
            raise StoreError(f"there is no job {job_id}")
        stamp = now()
        if "status" in changes and changes["status"] != job.get("status"):
            job.setdefault("history", []).append({"status": changes["status"], "at": stamp})
        job.update(changes)
        job["updated_at"] = stamp
        _save(data)
        return job


# --- Delete ---
def delete_job(job_id: str) -> dict:
    with _lock:
        data = _load()
        job = _find(data["jobs"], job_id)
        if job is None:
            raise StoreError(f"there is no job {job_id}")
        data["jobs"] = [j for j in data["jobs"] if j["id"] != job_id]
        _save(data)
        return job


def clear() -> list[str]:
    with _lock:
        data = _load()
        ids = [j["id"] for j in data["jobs"]]
        if ids:
            data["jobs"] = []
            _save(data)
        return ids
