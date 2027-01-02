"""Stock watchlist MCP server (EAG V4, session 4 assignment).

Three kinds of tools, as the assignment asks:
    internet  find_ticker, get_quote, get_price_history      (Yahoo Finance through yfinance)
    file CRUD list_watchlist, add_to_watchlist, update_watchlist_item,
              remove_from_watchlist, clear_watchlist           (data/watchlist.json)
    UI        show_dashboard                                   (a Prefab page in your browser)

Run it:
    python server.py            -> stdio (the agent starts it for you)
    python server.py --http     -> Streamable HTTP on http://127.0.0.1:8000/mcp, with tokens
    npx @modelcontextprotocol/inspector python server.py

Permissions (who may do what):
    watchlist:read    every read tool and the dashboard
    watchlist:write   add and update
    watchlist:delete  remove and clear
    stdio: set WATCHLIST_SCOPES, for example WATCHLIST_SCOPES="watchlist:read" for a read-only caller.
    HTTP:  viewer-token (read), editor-token (read, write), owner-token (read, write, delete).
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

import price_source
import watchlist_store as store
from dashboard import build_dashboard, make_rows

# Over stdio, stdout belongs to the protocol. Log to stderr. Never use print() here.
logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("watchlist")

HERE = Path(__file__).parent
ALL_SCOPES = "watchlist:read watchlist:write watchlist:delete"
Period = Literal["5d", "1mo", "3mo", "6mo", "1y"]
TICKER_PATTERN = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=&]{0,19}$")

TickerArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=20,
        description="Yahoo Finance symbol, for example INFY.NS (NSE), 500209.BO (BSE) or AAPL (US). Use find_ticker if unsure.",
    ),
]
TargetPrice = Annotated[
    float | None,
    Field(gt=0, le=10_000_000, description="Target price in the stock's own currency. Leave empty for none."),
]
TargetChange = Annotated[
    float | None,
    Field(
        ge=-90,
        le=1000,
        description="Set the target this many percent from today's price, for example 10 for 10% above. Use instead of target_price.",
    ),
]
Notes = Annotated[str, Field(max_length=500, description="Your own notes about the stock, up to 500 characters")]


# --- What the tools return. A typed result gives the tool an output schema. ---
class Quote(BaseModel):
    ticker: str
    name: str
    currency: str
    exchange: str
    price: float
    previous_close: float | None
    change_pct: float | None = Field(description="Change from the previous close, in percent")
    market_state: Literal["open", "closed", "unknown"]
    as_of: str
    note: str = ""


class PricePoint(BaseModel):
    date: str
    close: float


class PriceHistory(BaseModel):
    ticker: str
    currency: str
    period: str
    points: list[PricePoint]
    lowest: float
    highest: float
    change_pct: float = Field(description="Change from the first to the last close, in percent")


class TickerMatch(BaseModel):
    ticker: str
    name: str
    exchange: str
    type: str


class WatchItem(BaseModel):
    ticker: str
    name: str
    currency: str
    exchange: str
    price_when_added: float | None = None
    target_price: float | None = None
    notes: str = ""
    added_at: str
    updated_at: str


class Removed(BaseModel):
    removed: list[str]
    remaining: int


class DashboardResult(BaseModel):
    shown: bool
    dashboard_path: str = Field(description="The HTML file the agent opens in a browser tab")
    stocks: int
    targets_reached: list[str]
    prices_missing: dict[str, str]
    rows: list[dict]


# --- Who is calling? (HTTP only) ---
# Fake tokens for class. In production an authorization server (OAuth 2.1) issues them.
CALLERS = {
    "viewer-token": AccessToken(token="viewer-token", client_id="viewer", scopes=["watchlist:read"]),
    "editor-token": AccessToken(token="editor-token", client_id="editor", scopes=["watchlist:read", "watchlist:write"]),
    "owner-token": AccessToken(token="owner-token", client_id="owner", scopes=ALL_SCOPES.split()),
}


class DemoVerifier:
    async def verify_token(self, token: str) -> AccessToken | None:
        return CALLERS.get(token)


HTTP = "--http" in sys.argv
auth = {}
if HTTP:
    auth = {
        "token_verifier": DemoVerifier(),
        "auth": AuthSettings(
            issuer_url="https://auth.example.com",
            resource_server_url="http://127.0.0.1:8000/mcp",
            required_scopes=["watchlist:read"],
            validate_token_resource=False,
        ),
    }

mcp = MCPServer(
    "stock-watchlist",
    version="1.0.0",
    instructions=(
        "Tools for a personal stock watchlist. Use find_ticker when you only know a company name. "
        "Call list_watchlist before you change or remove a stock. Prices come from Yahoo Finance and can be delayed."
    ),
    **auth,
)


# --- The helpers that every tool uses ---
def require(scope: str) -> None:
    """Stop the call if this caller does not have the permission."""
    caller = get_access_token()  # set for HTTP, None for stdio
    scopes = caller.scopes if caller else os.environ.get("WATCHLIST_SCOPES", ALL_SCOPES).split()
    if scope not in scopes:
        raise ToolError(f"Permission denied: this connection does not have {scope}. Do not try again. Tell the user.")


def clean_ticker(raw: str) -> str:
    """'  infy.ns ' -> 'INFY.NS'. Refuse anything that cannot be a symbol."""
    ticker = raw.strip().upper()
    if not TICKER_PATTERN.match(ticker):
        raise ToolError(
            f"'{raw.strip()[:30]}' is not a valid ticker symbol. Use a symbol like INFY.NS (NSE), 500209.BO (BSE) "
            "or AAPL (US), with no spaces. If you only know the company name, call find_ticker first."
        )
    return ticker


def fetch_prices(ticker: str, period: str = "5d") -> dict:
    """Read from the price source. Reads are safe to repeat, so try up to 3 times."""
    for attempt in range(1, 4):
        try:
            return price_source.fetch(ticker, period)
        except price_source.PriceNotFound as e:
            raise ToolError(
                f"No price data for {ticker}. The symbol may be wrong or delisted. Call find_ticker with the company "
                "name to get the right symbol (NSE symbols end in .NS, BSE in .BO). Do not guess a symbol."
            ) from e
        except price_source.PriceSourceDown as e:
            log.warning("price source down for %s, attempt %s: %s", ticker, attempt, e)
            if attempt < 3:
                time.sleep(0.3 * attempt)
    raise ToolError("The price source is not answering right now. Tell the user to try again in a few minutes. Do not retry right away.")


def store_call(function, *args):
    """Call the watchlist file and turn its failures into messages the model can act on."""
    try:
        return function(*args)
    except store.StoreCorrupt as e:
        raise ToolError(
            f"The watchlist file is damaged, so nothing was read or changed ({e}). "
            "Tell the user to fix or delete the file. Do not try to write to it."
        ) from e
    except store.StoreWriteFailed as e:
        raise ToolError(
            f"The watchlist file could not be saved, so nothing changed ({e}). Tell the user to check that the "
            "file is not open in another program and that the folder can be written. Do not retry."
        ) from e
    except store.StoreError as e:
        message = str(e)
        if "already in the watchlist" in message:
            raise ToolError(f"{message}. Use update_watchlist_item to change its target or notes.") from e
        if "not in the watchlist" in message:
            raise ToolError(f"{message}. Call list_watchlist to see which stocks are there.") from e
        if "full" in message:
            raise ToolError(f"{message}. Ask the user which stock to remove before you add another.") from e
        raise ToolError(message) from e


def pick_target(price: float, target_price: float | None, target_change_pct: float | None) -> float | None:
    if target_price is not None and target_change_pct is not None:
        raise ToolError("Give target_price or target_change_pct, not both.")
    if target_change_pct is not None:
        return round(price * (1 + target_change_pct / 100), 2)
    return round(target_price, 2) if target_price is not None else None


def to_quote(data: dict) -> Quote:
    previous = data.get("previous_close")
    change = round((data["price"] - previous) / previous * 100, 2) if previous else None
    note = "The market is closed, so price is the last close." if data["market_state"] == "closed" else ""
    return Quote(**{k: v for k, v in data.items() if k != "history"}, change_pct=change, note=note)


# --- Internet tools (read only) ---
@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def find_ticker(
    query: Annotated[str, Field(min_length=2, max_length=60, description="Company name, for example Infosys or Tata Consultancy")],
) -> list[TickerMatch]:
    """Find the ticker symbol for a company name. Use this before get_quote or add_to_watchlist when you only know the name."""
    require("watchlist:read")
    for attempt in range(1, 4):
        try:
            matches = price_source.search(query.strip(), limit=6)
            break
        except price_source.PriceSourceDown as e:
            log.warning("search down, attempt %s: %s", attempt, e)
            if attempt == 3:
                raise ToolError("The ticker search is not answering right now. Tell the user to try again in a few minutes.") from e
            time.sleep(0.3 * attempt)
    if not matches:
        raise ToolError(f"No ticker found for '{query.strip()}'. Try the full company name, or ask the user for the symbol.")
    return [TickerMatch(**m) for m in matches]


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def get_quote(ticker: TickerArg) -> Quote:
    """Get the latest price of a stock, the change since the previous close, and whether its market is open."""
    require("watchlist:read")
    return to_quote(fetch_prices(clean_ticker(ticker), "5d"))


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def get_price_history(ticker: TickerArg, period: Period = "1mo") -> PriceHistory:
    """Get the daily closing prices of a stock for a period, with the lowest, highest and total change."""
    require("watchlist:read")
    data = fetch_prices(clean_ticker(ticker), period)
    closes = [p["close"] for p in data["history"]]
    return PriceHistory(
        ticker=data["ticker"],
        currency=data["currency"],
        period=period,
        points=[PricePoint(**p) for p in data["history"]],
        lowest=min(closes),
        highest=max(closes),
        change_pct=round((closes[-1] - closes[0]) / closes[0] * 100, 2),
    )


# --- File tools: read ---
@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_watchlist() -> list[WatchItem]:
    """List every stock in the watchlist with its target price and notes. It does not fetch prices."""
    require("watchlist:read")
    return [WatchItem(**item) for item in store_call(store.list_items)]


# --- File tools: create and update ---
@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False))
def add_to_watchlist(
    ticker: TickerArg,
    target_price: TargetPrice = None,
    target_change_pct: TargetChange = None,
    notes: Notes = "",
) -> WatchItem:
    """Add a stock to the watchlist. The server checks the symbol with the price source first, so a wrong symbol is never saved.

    Give a target as target_price, or as target_change_pct from today's price (10 means 10% above), not both.
    """
    require("watchlist:write")
    symbol = clean_ticker(ticker)
    if target_price is not None and target_change_pct is not None:
        raise ToolError("Give target_price or target_change_pct, not both.")
    # Check the symbol first. This read is safe to repeat; the write below happens once.
    try:
        data = fetch_prices(symbol, "5d")
    except ToolError as e:
        if "not answering" in str(e):
            raise ToolError(
                f"Could not check {symbol} because the price source is not answering, so nothing was added. "
                "Tell the user to try again in a few minutes."
            ) from e
        raise
    target = pick_target(data["price"], target_price, target_change_pct)
    item = store_call(
        store.add_item, symbol, data["name"], data["currency"], data["exchange"], data["price"], target, notes.strip()
    )
    return WatchItem(**item)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True))
def update_watchlist_item(
    ticker: TickerArg,
    target_price: TargetPrice = None,
    target_change_pct: TargetChange = None,
    notes: Annotated[str | None, Field(max_length=500, description="New notes. They replace the old notes.")] = None,
    clear_target: Annotated[bool, Field(description="True removes the target price")] = False,
) -> WatchItem:
    """Change the target price or the notes of a stock that is already in the watchlist."""
    require("watchlist:write")
    symbol = clean_ticker(ticker)
    store_call(store.get_item, symbol)  # a clear "not in the watchlist" before any network call
    if clear_target and (target_price is not None or target_change_pct is not None):
        raise ToolError("Use clear_target alone, or give a new target, not both.")
    changes: dict = {}
    if clear_target:
        changes["target_price"] = None
    elif target_change_pct is not None or target_price is not None:
        price = fetch_prices(symbol, "5d")["price"] if target_change_pct is not None else 0.0
        changes["target_price"] = pick_target(price, target_price, target_change_pct)
    if notes is not None:
        changes["notes"] = notes.strip()
    if not changes:
        raise ToolError("Nothing to change. Give target_price, target_change_pct, notes or clear_target.")
    return WatchItem(**store_call(store.update_item, symbol, changes))


# --- File tools: delete (the agent asks the person first; a read-only caller is refused here) ---
@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True))
def remove_from_watchlist(ticker: TickerArg) -> Removed:
    """Remove one stock and its notes from the watchlist. This cannot be undone."""
    require("watchlist:delete")
    symbol = clean_ticker(ticker)
    store_call(store.remove_item, symbol)
    return Removed(removed=[symbol], remaining=len(store_call(store.list_items)))


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True))
def clear_watchlist() -> Removed:
    """Remove every stock from the watchlist. This cannot be undone. Only use it when the user asks for it in words."""
    require("watchlist:delete")
    before = [item["ticker"] for item in store_call(store.list_items)]
    store_call(store.clear)
    return Removed(removed=before, remaining=0)


# --- UI tool ---
def output_dir() -> Path:
    return Path(os.environ.get("WATCHLIST_OUTPUT_DIR", HERE / "output"))


def collect(period: str) -> tuple[list[dict], dict[str, dict], dict[str, str]]:
    """Read the watchlist and fetch prices for every stock at the same time.

    One bad stock must not break the whole dashboard, so failures are collected, not raised.
    """
    items = store_call(store.list_items)
    market: dict[str, dict] = {}
    failed: dict[str, str] = {}

    def one(item):
        try:
            return item["ticker"], fetch_prices(item["ticker"], period), None
        except ToolError as e:
            reason = "not found at the price source" if "No price data" in str(e) else "price source not answering"
            return item["ticker"], None, reason

    with ThreadPoolExecutor(max_workers=6) as pool:
        for ticker, data, reason in pool.map(one, items):
            if data:
                market[ticker] = data
            else:
                failed[ticker] = reason
    return items, market, failed


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def show_dashboard(
    title: Annotated[str, Field(min_length=1, max_length=80)] = "My stock watchlist",
    period: Period = "1mo",
) -> DashboardResult:
    """Show the watchlist to the user as an interactive Prefab dashboard: price cards, a sortable table,
    a gap-to-target chart and one price chart per stock. The agent opens it in a browser tab.
    Call this after you change the watchlist, so the user sees the result."""
    require("watchlist:read")
    items, market, failed = collect(period)
    app = build_dashboard(title.strip(), items, market, failed, period)
    target = output_dir() / "dashboard.html"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(app.html(), encoding="utf-8")
    except OSError as e:
        raise ToolError(f"Could not save the dashboard page ({e}). Tell the user that the output folder cannot be written.") from e
    rows = make_rows(items, market)
    return DashboardResult(
        shown=True,
        dashboard_path=str(target.resolve()),
        stocks=len(items),
        targets_reached=[r["ticker"] for r in rows if r["status"] == "Target reached"],
        prices_missing=failed,
        rows=rows,
    )


# --- A prompt the person can pick from a menu ---
@mcp.prompt()
def review_watchlist(focus: str = "stocks closest to their target") -> str:
    """A ready-made request: review the watchlist and show the dashboard."""
    return f"Review my stock watchlist with a focus on {focus}. Use the tools for every number, then show me the dashboard."


if __name__ == "__main__":
    if HTTP:
        mcp.run(transport="streamable-http", host="127.0.0.1", port=8000)
    else:
        mcp.run(transport="stdio")
