"""A small web page for the job tracker: chat with the agent, see the dashboard, approve with buttons.

    python web_app.py                 -> http://127.0.0.1:8080 (opens in your browser)
    python web_app.py --offline       -> sample job posts, no internet for job pages
    python web_app.py --read-only     -> the server refuses every change
    python web_app.py --port 9000     -> another port

It is the same agent as agent.py (the same Gemini loop, the same MCP server started over stdio).
Only two things change:
  * the terminal's y/n question becomes Approve / Reject buttons. A rejection reaches the agent
    as "The user declined this action", exactly like typing n. No answer in 5 minutes counts as Reject.
  * every step (LLM call, tool call, result) is shown on the page as it happens, and the dashboard
    beside the chat reloads after every change.

Safety for a local web page: it listens on 127.0.0.1 only, so other computers cannot reach it, and
it refuses changes that come from another web site (Origin check, JSON only), so a page you visit
cannot press Approve for you.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import threading
import uuid
import webbrowser
from pathlib import Path

from mcp import Client
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import agent

HERE = Path(__file__).parent
WEB = HERE / "web"
APPROVAL_TIMEOUT = float(os.environ.get("APPROVAL_TIMEOUT", "300"))
MAX_MESSAGE = 4000


class AgentSession:
    """One person, one conversation, one MCP server process, one run at a time."""

    def __init__(self, make_client, read_only: bool = False, offline: bool = False):
        self.make_client = make_client
        self.read_only = read_only
        self.offline = offline
        self.client: Client | None = None
        self.history: list = []
        self.runs: dict[str, dict] = {}
        self.pending: dict[str, dict] = {}
        self.lock = asyncio.Lock()
        self.dashboard_path: Path | None = None
        self.stack = contextlib.AsyncExitStack()

    async def start(self) -> None:
        self.client = await self.stack.enter_async_context(self.make_client())

    async def stop(self) -> None:
        for item in self.pending.values():
            if not item["future"].done():
                item["future"].set_result(False)
        await self.stack.aclose()

    # --- the agent run ---
    def busy(self) -> bool:
        return self.lock.locked()

    async def start_run(self, message: str) -> str:
        run_id = uuid.uuid4().hex[:12]
        run = {"events": [], "done": False}
        self.runs[run_id] = run
        for old in list(self.runs)[:-20]:  # keep the last 20 runs only
            self.runs.pop(old, None)
        await self.lock.acquire()
        asyncio.get_running_loop().create_task(self._run(run, message))
        return run_id

    async def _run(self, run: dict, message: str) -> None:
        async def emit(kind: str, data: dict) -> None:
            run["events"].append({"n": len(run["events"]), "kind": kind, **data})

        async def approve(name: str, args: dict, destructive: bool) -> bool:
            approval_id = uuid.uuid4().hex[:12]
            future = asyncio.get_running_loop().create_future()
            self.pending[approval_id] = {"future": future, "tool": name, "args": args}
            await emit("approval_needed", {"id": approval_id, "tool": name, "args": args, "destructive": destructive,
                                           "text": f"Approve {name}?"})
            try:
                return await asyncio.wait_for(future, APPROVAL_TIMEOUT)
            except asyncio.TimeoutError:
                await emit("note", {"text": f"No answer in {APPROVAL_TIMEOUT:.0f} seconds, so {name} was rejected."})
                return False
            finally:
                self.pending.pop(approval_id, None)

        def on_dashboard(result) -> None:
            path = (result.structured_content or {}).get("dashboard_path")
            if path:
                self.dashboard_path = Path(path)

        before = len(self.history)
        try:
            await agent.run_agent(self.client, message, approve=approve, emit=emit, history=self.history,
                                  on_dashboard=on_dashboard)
        except Exception as e:  # the page must always hear how the run ended
            del self.history[before:]  # drop a half-finished turn so the next message starts clean
            agent.log(f"  run failed: {type(e).__name__}: {e}")
            await emit("error", {"text": f"The agent stopped: {type(e).__name__}: {str(e)[:300]}"})
        finally:
            run["done"] = True
            self.lock.release()

    def answer(self, approval_id: str, allowed: bool) -> bool:
        item = self.pending.get(approval_id)
        if not item or item["future"].done():
            return False
        item["future"].set_result(allowed)
        return True

    # --- the dashboard, without the LLM ---
    async def refresh_dashboard(self) -> dict:
        result = await self.client.call_tool("show_dashboard", {})
        if result.is_error:
            return {"ok": False, "error": result.content[0].text}
        data = result.structured_content or {}
        self.dashboard_path = Path(data["dashboard_path"])
        return {"ok": True, **{k: data.get(k) for k in ("jobs", "by_status", "follow_up", "top_missing_skills", "resume_is_sample")}}


# --- the web page and its API ---
class SameOriginOnly:
    """Refuse POSTs from other web sites, so a page you visit cannot chat or approve for you."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            origin, host = headers.get("origin"), headers.get("host", "")
            if origin and origin not in (f"http://{host}", f"https://{host}"):
                await JSONResponse({"error": "Requests from other web sites are not allowed."}, 403)(scope, receive, send)
                return
            if not headers.get("content-type", "").startswith("application/json"):
                await JSONResponse({"error": "Send JSON."}, 415)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(make_client, read_only: bool = False, offline: bool = False) -> Starlette:
    session = AgentSession(make_client, read_only=read_only, offline=offline)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await session.start()
        yield
        await session.stop()

    async def index(request: Request):
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    async def status(request: Request):
        return JSONResponse({
            "read_only": session.read_only,
            "offline": session.offline,
            "model": agent.MODEL,
            "has_key": bool(os.environ.get("GEMINI_API_KEY")),
            "busy": session.busy(),
            "pending": [{"id": k, "tool": v["tool"], "args": v["args"]} for k, v in session.pending.items()],
        })

    async def chat(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Send JSON like {\"message\": \"...\"}."}, 400)
        message = (body.get("message") or "").strip() if isinstance(body, dict) else ""
        if not message:
            return JSONResponse({"error": "Type a message first."}, 400)
        if len(message) > MAX_MESSAGE:
            return JSONResponse({"error": f"Keep the message under {MAX_MESSAGE} characters."}, 400)
        if not os.environ.get("GEMINI_API_KEY"):
            return JSONResponse({"error": "GEMINI_API_KEY is missing. Put it in the .env file and start the page again."}, 503)
        if session.busy():
            return JSONResponse({"error": "The agent is still working on your last message. Wait for it to finish."}, 409)
        return JSONResponse({"run_id": await session.start_run(message)})

    async def events(request: Request):
        run = session.runs.get(request.path_params["run_id"])
        if run is None:
            return JSONResponse({"error": "Unknown run."}, 404)
        try:
            after = int(request.query_params.get("after", "-1"))
        except ValueError:
            after = -1
        return JSONResponse({"events": [e for e in run["events"] if e["n"] > after], "done": run["done"]})

    async def approval(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("approve"), bool):
            return JSONResponse({"error": "Send {\"approve\": true} or {\"approve\": false}."}, 400)
        if not session.answer(request.path_params["approval_id"], body["approve"]):
            return JSONResponse({"error": "This question was already answered or has expired."}, 404)
        return JSONResponse({"ok": True, "approved": body["approve"]})

    async def reset(request: Request):
        if session.busy():
            return JSONResponse({"error": "Wait for the agent to finish first."}, 409)
        session.history.clear()
        return JSONResponse({"ok": True})

    async def refresh(request: Request):
        return JSONResponse(await session.refresh_dashboard())

    async def dashboard(request: Request):
        path = session.dashboard_path
        if path is None or not path.exists():
            result = await session.refresh_dashboard()
            if not result["ok"]:
                return HTMLResponse(f"<p style='font-family:sans-serif'>{_escape(result['error'])}</p>", 500)
            path = session.dashboard_path
        return Response(path.read_bytes(), media_type="text/html", headers={"Cache-Control": "no-store"})

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/status", status),
            Route("/api/chat", chat, methods=["POST"]),
            Route("/api/runs/{run_id}/events", events),
            Route("/api/approvals/{approval_id}", approval, methods=["POST"]),
            Route("/api/reset", reset, methods=["POST"]),
            Route("/api/dashboard", refresh, methods=["POST"]),
            Route("/dashboard", dashboard),
            Mount("/static", StaticFiles(directory=WEB), name="static"),
        ],
        middleware=[Middleware(SameOriginOnly)],
        lifespan=lifespan,
    )
    app.state.session = session
    return app


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Web page for the job tracker agent")
    parser.add_argument("--read-only", action="store_true", help="the server refuses every change")
    parser.add_argument("--offline", action="store_true", help="sample job posts, no internet for job pages")
    parser.add_argument("--fail-web", type=int, default=0, help="the job site fails this many times")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args()

    params = agent.server_params(args.read_only, args.fail_web, args.offline)
    app = create_app(lambda: Client(params), read_only=args.read_only, offline=args.offline)
    url = f"http://127.0.0.1:{args.port}"
    agent.log(f"Web page: {url}   read-only: {args.read_only}   offline: {args.offline}   log: logs/{agent.LOG_FILE.name}")
    if not os.environ.get("GEMINI_API_KEY"):
        agent.log("GEMINI_API_KEY is missing: the dashboard works, but the chat needs the key in .env.")
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()  # once the server is up
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
