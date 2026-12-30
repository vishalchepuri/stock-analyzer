"""Tests for the web page: its API, the Approve / Reject buttons and the safety checks.

No LLM and no network: a scripted LLM stands in for Gemini, and the page talks to the MCP
server in memory. The approval tests drive the same path as a person pressing the buttons.
"""

import json
import time

import pytest
from google.genai import types
from mcp import Client
from starlette.testclient import TestClient

import agent
import job_store as store
import server
import web_app

AWS_JOB = "https://jobs.example.com/aws-developer-bengaluru"


@pytest.fixture
def scripted(monkeypatch, tmp_path):
    """Replace Gemini with a list of answers. Each answer is a list of parts (tool calls or text)."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "agent.log")
    monkeypatch.setattr(agent.genai, "Client", lambda: None)
    script = {"answers": [], "seen": []}

    async def fake_llm(llm, contents, config):
        script["seen"].append(len(contents))
        answer = script["answers"].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=answer))])

    monkeypatch.setattr(agent, "ask_llm", fake_llm)
    return script


def tool(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args, id=f"{name}-1"))


def say(text):
    return [types.Part(text=text)]


@pytest.fixture
def page():
    app = web_app.create_app(lambda: Client(server.mcp))
    with TestClient(app) as client:
        yield client


def post(page, path, body):
    return page.post(path, content=json.dumps(body), headers={"Content-Type": "application/json"})


def wait_for(page, run_id, kind=None, timeout=10):
    """Poll the run like the page does, until an event of this kind arrives, or until the run is done."""
    end = time.time() + timeout
    while time.time() < end:
        data = page.get(f"/api/runs/{run_id}/events").json()
        if kind and any(e["kind"] == kind for e in data["events"]):
            return data
        if kind is None and data["done"]:
            return data
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {kind or 'the end of the run'}")


def kinds(data):
    return [e["kind"] for e in data["events"]]


def event(data, kind):
    return next(e for e in data["events"] if e["kind"] == kind)


def saved_ids():
    return [j["id"] for j in store.list_jobs()]


# ---------------------------------------------------------------- the page and its status
def test_page_and_static_files_are_served(page):
    assert "Job hunt agent" in page.get("/").text
    assert "approvalCard" in page.get("/static/app.js").text
    status = page.get("/api/status").json()
    assert status["read_only"] is False and status["busy"] is False and status["pending"] == []


def test_dashboard_works_without_the_llm(page):
    assert post(page, "/api/dashboard", {}).json()["ok"] is True
    html = page.get("/dashboard")
    assert html.status_code == 200 and "My job hunt" in html.text


# ---------------------------------------------------------------- the buttons
def test_reject_reaches_the_agent_as_a_refusal(page, scripted):
    store.add_job({"title": "AWS Developer", "company": "Example", "url_key": None, "status": "saved"})
    scripted["answers"] = [[tool("delete_job", job_id="J-101")], say("OK, I did not delete J-101.")]
    run = post(page, "/api/chat", {"message": "Delete J-101"}).json()["run_id"]

    question = event(wait_for(page, run, "approval_needed"), "approval_needed")
    assert question["tool"] == "delete_job" and question["destructive"] is True and question["args"] == {"job_id": "J-101"}
    assert page.get("/api/status").json()["pending"][0]["tool"] == "delete_job"

    assert post(page, f"/api/approvals/{question['id']}", {"approve": False}).json() == {"ok": True, "approved": False}
    done = wait_for(page, run)
    result = event(done, "tool_result")
    assert result["ok"] is False and "declined" in result["result"]
    assert event(done, "answer")["answer"] == "OK, I did not delete J-101."
    assert saved_ids() == ["J-101"]  # nothing was deleted


def test_approve_runs_the_tool_and_refreshes(page, scripted):
    store.add_job({"title": "AWS Developer", "company": "Example", "url_key": None, "status": "saved"})
    scripted["answers"] = [[tool("delete_job", job_id="J-101")], say("Deleted J-101.")]
    run = post(page, "/api/chat", {"message": "Delete J-101"}).json()["run_id"]
    question = event(wait_for(page, run, "approval_needed"), "approval_needed")
    post(page, f"/api/approvals/{question['id']}", {"approve": True})
    result = event(wait_for(page, run), "tool_result")
    assert result["ok"] is True and result["changed"] is True  # the page reloads the dashboard on this
    assert saved_ids() == []


def test_read_tools_do_not_ask(page, scripted):
    scripted["answers"] = [[tool("list_jobs"), tool("get_resume")], say("You have no jobs yet.")]
    done = wait_for(page, post(page, "/api/chat", {"message": "What do I have?"}).json()["run_id"])
    assert "approval_needed" not in kinds(done)
    assert [e["tool"] for e in done["events"] if e["kind"] == "tool_result"] == ["list_jobs", "get_resume"]


def test_save_asks_too_and_works_end_to_end(page, scripted):
    scripted["answers"] = [[tool("fetch_job_post", url=AWS_JOB)], [tool("save_job", url=AWS_JOB)], [tool("show_dashboard")], say("Saved.")]
    run = post(page, "/api/chat", {"message": f"Save {AWS_JOB}"}).json()["run_id"]
    question = event(wait_for(page, run, "approval_needed"), "approval_needed")
    assert question["tool"] == "save_job" and question["destructive"] is False
    post(page, f"/api/approvals/{question['id']}", {"approve": True})
    done = wait_for(page, run)
    assert saved_ids() == ["J-101"]
    assert "J-101" in page.get("/dashboard").text  # the page shows the dashboard the agent just made


def test_an_answer_counts_once(page, scripted):
    scripted["answers"] = [[tool("clear_jobs")], say("Cleared.")]
    run = post(page, "/api/chat", {"message": "Clear everything"}).json()["run_id"]
    question = event(wait_for(page, run, "approval_needed"), "approval_needed")
    assert post(page, f"/api/approvals/{question['id']}", {"approve": False}).status_code == 200
    assert post(page, f"/api/approvals/{question['id']}", {"approve": True}).status_code == 404
    assert post(page, "/api/approvals/not-a-real-id", {"approve": True}).status_code == 404
    wait_for(page, run)


@pytest.mark.parametrize("body", [{}, {"approve": "yes"}, {"approve": 1}, ["approve"]])
def test_approval_must_be_true_or_false(page, scripted, body):
    scripted["answers"] = [[tool("clear_jobs")], say("Not cleared.")]
    run = post(page, "/api/chat", {"message": "Clear everything"}).json()["run_id"]
    question = event(wait_for(page, run, "approval_needed"), "approval_needed")
    assert post(page, f"/api/approvals/{question['id']}", body).status_code == 400
    post(page, f"/api/approvals/{question['id']}", {"approve": False})
    wait_for(page, run)


def test_no_answer_counts_as_reject(page, scripted, monkeypatch):
    monkeypatch.setattr(web_app, "APPROVAL_TIMEOUT", 0.3)
    store.add_job({"title": "AWS Developer", "company": "Example", "url_key": None, "status": "saved"})
    scripted["answers"] = [[tool("delete_job", job_id="J-101")], say("Not deleted.")]
    done = wait_for(page, post(page, "/api/chat", {"message": "Delete J-101"}).json()["run_id"])
    assert "rejected" in event(done, "note")["text"]
    assert saved_ids() == ["J-101"]


def test_one_run_at_a_time(page, scripted):
    scripted["answers"] = [[tool("clear_jobs")], say("Not cleared.")]
    run = post(page, "/api/chat", {"message": "Clear everything"}).json()["run_id"]
    question = event(wait_for(page, run, "approval_needed"), "approval_needed")
    assert post(page, "/api/chat", {"message": "And another thing"}).status_code == 409
    assert post(page, "/api/reset", {}).status_code == 409
    post(page, f"/api/approvals/{question['id']}", {"approve": False})
    wait_for(page, run)
    assert page.get("/api/status").json()["busy"] is False


# ---------------------------------------------------------------- the conversation
def test_conversation_is_kept_and_can_be_reset(page, scripted):
    scripted["answers"] = [say("Hello."), say("Still here.")]
    wait_for(page, post(page, "/api/chat", {"message": "Hi"}).json()["run_id"])
    wait_for(page, post(page, "/api/chat", {"message": "Again"}).json()["run_id"])
    assert scripted["seen"] == [1, 3]  # the second call sees: hi, hello, again
    assert post(page, "/api/reset", {}).json() == {"ok": True}
    scripted["answers"] = [say("Fresh start.")]
    wait_for(page, post(page, "/api/chat", {"message": "Hi"}).json()["run_id"])
    assert scripted["seen"][-1] == 1


def test_an_llm_failure_is_shown_and_the_page_recovers(page, scripted):
    scripted["answers"] = [[tool("list_jobs")], RuntimeError("quota exceeded"), say("Back again.")]
    done = wait_for(page, post(page, "/api/chat", {"message": "List my jobs"}).json()["run_id"])
    assert "quota exceeded" in event(done, "error")["text"]
    done = wait_for(page, post(page, "/api/chat", {"message": "Try again"}).json()["run_id"])
    assert event(done, "answer")["answer"] == "Back again."
    assert scripted["seen"][-1] == 1  # the broken turn was dropped from the conversation


def test_unknown_tool_from_the_llm_is_answered_not_run(page, scripted):
    scripted["answers"] = [[tool("format_hard_disk")], say("Sorry.")]
    done = wait_for(page, post(page, "/api/chat", {"message": "Do something odd"}).json()["run_id"])
    assert "no tool called format_hard_disk" in event(done, "tool_result")["result"]
    assert "approval_needed" not in kinds(done)


# ---------------------------------------------------------------- safety of the page itself
def test_requests_from_other_sites_are_refused(page, scripted):
    evil = {"Content-Type": "application/json", "Origin": "https://evil.example"}
    assert page.post("/api/chat", content=json.dumps({"message": "Clear my jobs"}), headers=evil).status_code == 403
    assert page.post("/api/approvals/x", content=json.dumps({"approve": True}), headers=evil).status_code == 403
    same = {"Content-Type": "application/json", "Origin": "http://testserver"}
    scripted["answers"] = [say("Hi.")]
    response = page.post("/api/chat", content=json.dumps({"message": "Hi"}), headers=same)
    assert response.status_code == 200
    wait_for(page, response.json()["run_id"])


def test_form_posts_are_refused(page):
    # a hidden form on another site can only send form data, never JSON
    assert page.post("/api/chat", data={"message": "Clear my jobs"}).status_code == 415


@pytest.mark.parametrize("body, code", [({"message": ""}, 400), ({"message": "   "}, 400), ({"message": "x" * 4001}, 400), ({}, 400), (["hi"], 400)])
def test_bad_messages_are_refused(page, scripted, body, code):
    assert post(page, "/api/chat", body).status_code == code


def test_chat_needs_the_gemini_key(page, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    response = post(page, "/api/chat", {"message": "Hi"})
    assert response.status_code == 503 and ".env" in response.json()["error"]


def test_unknown_run_is_404(page):
    assert page.get("/api/runs/nope/events").status_code == 404


def test_read_only_page_refuses_changes_even_when_approved(scripted, monkeypatch):
    monkeypatch.setenv("JOBS_SCOPES", "jobs:read")
    app = web_app.create_app(lambda: Client(server.mcp), read_only=True)
    with TestClient(app) as page:
        assert page.get("/api/status").json()["read_only"] is True
        scripted["answers"] = [[tool("save_job", url=AWS_JOB)], say("I could not save it.")]
        run = post(page, "/api/chat", {"message": f"Save {AWS_JOB}"}).json()["run_id"]
        question = event(wait_for(page, run, "approval_needed"), "approval_needed")
        post(page, f"/api/approvals/{question['id']}", {"approve": True})
        result = event(wait_for(page, run), "tool_result")
        assert result["ok"] is False and "Permission denied" in result["result"]
    assert saved_ids() == []
