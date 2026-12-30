"""Preview the job hunt dashboard as an MCP App, the same way as code9_ui_server.py.

server.py is the real server (mcp v2 MCPServer). It saves the dashboard as an HTML page
that the agent opens in a browser tab. This small file gives the same Prefab dashboard to
hosts that show MCP Apps inside the chat, and to the FastMCP preview:

    fastmcp dev apps ui_preview.py      -> preview the dashboard in a browser, no agent needed
    python ui_preview.py --html         -> save output/dashboard.html without an agent

It reads the same tracker file and the same resume as server.py.
"""

import sys
from pathlib import Path

from fastmcp import FastMCP
from prefab_ui.app import PrefabApp

from dashboard import build_dashboard
from server import collect, output_dir

mcp = FastMCP("job-tracker-ui")


def build(title: str) -> PrefabApp:
    jobs, is_sample = collect()
    return build_dashboard(title, jobs, resume_is_sample=is_sample)


@mcp.tool(app=True)
def show_job_hunt_dashboard(title: str = "My job hunt") -> PrefabApp:
    """Show the job hunt to the user as an interactive dashboard: jobs by stage, match scores and missing skills."""
    return build(title[:80] or "My job hunt")


if __name__ == "__main__":
    if "--html" in sys.argv:
        page = output_dir() / "dashboard.html"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(build("My job hunt").html(), encoding="utf-8")
        print("Saved", Path(page).resolve(), "- open it in a browser")
    else:
        mcp.run()  # stdio
