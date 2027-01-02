"""Preview the watchlist dashboard as an MCP App, the same way as code9_ui_server.py.

server.py is the real server (mcp v2 MCPServer). It saves the dashboard as an HTML page
that the agent opens in a browser tab. This small file gives the same Prefab dashboard to
hosts that show MCP Apps inside the chat, and to the FastMCP preview:

    fastmcp dev apps ui_preview.py      -> preview the dashboard in a browser, no agent needed
    python ui_preview.py --html         -> save output/dashboard.html without an agent

It reads the same watchlist file and the same price source as server.py.
"""

import sys
from pathlib import Path

from fastmcp import FastMCP
from prefab_ui.app import PrefabApp

from dashboard import build_dashboard
from server import collect, output_dir

mcp = FastMCP("stock-watchlist-ui")


def build(title: str, period: str) -> PrefabApp:
    items, market, failed = collect(period)
    return build_dashboard(title, items, market, failed, period)


@mcp.tool(app=True)
def show_watchlist_dashboard(title: str = "My stock watchlist", period: str = "1mo") -> PrefabApp:
    """Show the stock watchlist to the user as an interactive dashboard with cards, a table and price charts."""
    if period not in ("5d", "1mo", "3mo", "6mo", "1y"):
        period = "1mo"
    return build(title[:80] or "My stock watchlist", period)


if __name__ == "__main__":
    if "--html" in sys.argv:
        page = output_dir() / "dashboard.html"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(build("My stock watchlist", "1mo").html(), encoding="utf-8")
        print("Saved", Path(page).resolve(), "- open it in a browser")
    else:
        mcp.run()  # stdio
