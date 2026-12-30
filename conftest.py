"""Every test gets its own empty tracker file, its own resume file and the fake job source: no network, no LLM."""

import shutil
from pathlib import Path

import pytest

import job_web

HERE = Path(__file__).parent


@pytest.fixture(autouse=True)
def clean_setup(tmp_path, monkeypatch):
    resume = tmp_path / "resume.md"
    shutil.copy(HERE / "data" / "resume.sample.md", resume)
    monkeypatch.setenv("JOB_SOURCE", "fake")
    monkeypatch.setenv("JOBS_FILE", str(tmp_path / "jobs.json"))
    monkeypatch.setenv("RESUME_FILE", str(resume))
    monkeypatch.setenv("JOBS_OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.delenv("JOBS_SCOPES", raising=False)
    monkeypatch.setattr(job_web, "fail_next", 0)
    monkeypatch.setattr(job_web, "transport", None)
    yield tmp_path
