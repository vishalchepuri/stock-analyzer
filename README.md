# Stock Watchlist MCP Server

EAG V4, Session 4 assignment: my own MCP server, connected to my Session 3 style Gemini agent.

The server keeps a personal stock watchlist. It gets live prices from the internet, keeps the
watchlist in a local JSON file, and shows everything on a Prefab dashboard in a browser tab.

**The one prompt that uses all three kinds of tool:**

> Add Infosys and TCS to my watchlist with a target of 10% above today's price, then show me the dashboard.

The agent calls `find_ticker` (internet) to turn the names into `INFY.NS` and `TCS.NS`, asks me to
approve `add_to_watchlist` twice (file CRUD, the server fetches today's price and works out the
target), then calls `show_dashboard` (Prefab UI), which opens in the browser.

## Tools

| Tool | Kind | Changes data? | What it does |
|---|---|---|---|
| `find_ticker` | internet | no | Company name to ticker symbol (Yahoo Finance search) |
| `get_quote` | internet | no | Latest price, change since the previous close, market open or closed |
| `get_price_history` | internet | no | Daily closes for 5d, 1mo, 3mo, 6mo or 1y, with low, high and change |
| `list_watchlist` | file: read | no | Every stock in `data/watchlist.json` with its target and notes |
| `add_to_watchlist` | file: create | yes | Adds a stock after checking the symbol with the price source. Target as a price, or as a percent from today's price |
| `update_watchlist_item` | file: update | yes | Changes the target or the notes, or clears the target |
| `remove_from_watchlist` | file: delete | yes, destructive | Removes one stock |
| `clear_watchlist` | file: delete | yes, destructive | Removes every stock |
| `show_dashboard` | Prefab UI | no | Builds the dashboard: metric cards, a sortable and searchable table, a gap-to-target bar chart, and one price chart per stock in tabs. Saves `output/dashboard.html`; the agent opens it in a browser tab |

There is also one prompt, `review_watchlist`, for hosts that show a prompt menu.

## How it is kept safe

**Permission (server side).** Every tool checks a scope before it runs:
`watchlist:read` for reads and the dashboard, `watchlist:write` for add and update,
`watchlist:delete` for remove and clear. A read-only caller gets
`Permission denied: ... Do not try again. Tell the user.` and the file does not change.

- stdio: `WATCHLIST_SCOPES` (default: all three), or `python agent.py --read-only`
- HTTP: `viewer-token` (read), `editor-token` (read, write), `owner-token` (everything)

**Approval (agent side).** The agent runs tools marked `read_only_hint` straight away. For every
other tool it asks `APPROVE ...? [y/N]`, and for remove and clear it asks `DELETE ...? This cannot be
undone. [y/N]`. The question is in code, not in the prompt, so the model cannot skip it.

**Errors tell the model what to do next.**

| What happened | Retry? | What the model reads |
|---|---|---|
| Symbol has a space, a symbol that cannot exist, too long | No | "...is not a valid ticker symbol. Use a symbol like INFY.NS ... call find_ticker first." |
| Symbol not found or delisted | No | "No price data for X ... Call find_ticker with the company name ... Do not guess a symbol." |
| Price source down, slow (15 s timeout) or rate limited, while reading | Yes, 3 tries | "The price source is not answering right now. Tell the user to try again in a few minutes." |
| Price source down while adding | Read part only | "Could not check X ... so nothing was added." |
| Stock already in the list | No | "...Use update_watchlist_item to change its target or notes." |
| Stock not in the list | No | "...Call list_watchlist to see which stocks are there." |
| Watchlist full (25 stocks) | No | "...Ask the user which stock to remove before you add another." |
| Watchlist file damaged | No | "...nothing was read or changed. Tell the user to fix or delete the file. Do not try to write to it." |
| File cannot be saved | No | "...nothing changed. Tell the user to check that the file is not open in another program..." |
| Market closed | Not an error | The quote says `market_state: closed` and "price is the last close" |
| Some stocks have no price on the dashboard | Not an error | The dashboard still opens, with a warning box listing them |

**The file.** A missing file is an empty list. Every save goes to a temporary file first and then
replaces the real one in one step, so a crash never leaves half a file. A damaged file is never
overwritten. Notes are limited to 500 characters and cannot break the dashboard page.

**Secrets.** The Gemini key stays in the agent; the agent starts the server without it. `.env` is
in `.gitignore`. The price source needs no key.

## Files

| File | What it is |
|---|---|
| `server.py` | The MCP server (mcp v2 `MCPServer`), stdio or `--http` |
| `price_source.py` | Yahoo Finance through yfinance, plus a fake source for tests and offline demos |
| `watchlist_store.py` | Create, read, update and delete in the JSON file |
| `dashboard.py` | The Prefab dashboard |
| `agent.py` | The Gemini agent loop from Session 3 / code5, with approval, logs and the browser tab |
| `ui_preview.py` | The same dashboard as an MCP App for `fastmcp dev apps`, like code9 |
| `http_client.py` | Tries the HTTP server with no token and the three tokens, like code7 |
| `test_watchlist_server.py` | 44 contract tests, no LLM and no network |
| `docs/test_output.txt` | Output of the last test run |
| `logs/` | One log per agent run: every LLM step, tool call, approval and result |

## Setup (Windows)

You need Python 3.11 or newer.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -c "from importlib.metadata import version; print('mcp', version('mcp'))"
copy .env.example .env
```

The version check must print `mcp 2.4` or newer. Then open `.env` and put your Gemini key in it.
(macOS or Linux: `source .venv/bin/activate` and `cp .env.example .env`.)

## Run it

```
python -m pytest -q                                  # the contract tests
python agent.py                                      # the example prompt, live prices
python agent.py "Remove TCS from my watchlist"       # approval: answer y or n
python agent.py --read-only "Clear my watchlist"     # the server refuses
python agent.py --fail-prices 3 "Show my dashboard"  # the price source fails, the agent explains
python agent.py --fake-prices                        # made-up prices if Yahoo is blocked or slow
npx @modelcontextprotocol/inspector python server.py # test the server without an LLM
fastmcp dev apps ui_preview.py                       # preview the dashboard as an MCP App
```

HTTP with tokens, in two terminals:

```
python server.py --http
python http_client.py
```

### Use it in Claude Desktop

Add this to `claude_desktop_config.json` with your own full paths, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "stock-watchlist": {
      "command": "C:\\full\\path\\to\\.venv\\Scripts\\python.exe",
      "args": ["C:\\full\\path\\to\\server.py"],
      "env": { "WATCHLIST_SCOPES": "watchlist:read" }
    }
  }
}
```

With read-only scopes, Claude can answer questions, and every change is refused by the server.

## Notes

- Prices come from Yahoo Finance through yfinance. They can be delayed, and Yahoo sometimes limits
  how often you can ask. Indian stocks need `.NS` (NSE) or `.BO` (BSE).
- The dashboard page loads the Prefab renderer from cdn.jsdelivr.net, so the browser needs internet.
- This is a class project, not investment advice.
