"""Contract tests for the stock watchlist MCP server.

No LLM and no network: the client talks to the server object in memory, and the price
source is the fake one (see conftest.py). Run:  python -m pytest -q

The groups follow the course: 1. names and schemas, 2. results, 3. errors that tell the
model what to do next, 4. permissions, 5. the file stays safe, 6. the dashboard, 7. the
agent's approval step.
"""

import asyncio
import json
import os
import threading

import pytest

import price_source
import server
import watchlist_store as store
from mcp import Client


def call(name, **args):
    async def go():
        async with Client(server.mcp) as client:  # in memory: no process, no port
            return await client.call_tool(name, args)

    return asyncio.run(go())


def tools():
    async def go():
        async with Client(server.mcp) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    return asyncio.run(go())


def text(result):
    return result.content[0].text


def saved():
    return [item["ticker"] for item in store.list_items()]


# ---------------------------------------------------------------- 1. the contract itself
def test_tool_names_and_schemas_do_not_change():
    found = tools()
    assert set(found) == {
        "find_ticker", "get_quote", "get_price_history",
        "list_watchlist", "add_to_watchlist", "update_watchlist_item", "remove_from_watchlist", "clear_watchlist",
        "show_dashboard",
    }
    add = found["add_to_watchlist"].input_schema
    assert add["required"] == ["ticker"]
    assert set(add["properties"]) == {"ticker", "target_price", "target_change_pct", "notes"}
    assert found["get_price_history"].input_schema["properties"]["period"]["enum"] == ["5d", "1mo", "3mo", "6mo", "1y"]
    assert found["show_dashboard"].output_schema is not None


def test_read_only_and_destructive_hints():
    found = tools()
    for name in ("find_ticker", "get_quote", "get_price_history", "list_watchlist", "show_dashboard"):
        assert found[name].annotations.read_only_hint is True, name
    for name in ("add_to_watchlist", "update_watchlist_item"):
        assert found[name].annotations.read_only_hint is False and not found[name].annotations.destructive_hint
    for name in ("remove_from_watchlist", "clear_watchlist"):
        assert found[name].annotations.read_only_hint is False and found[name].annotations.destructive_hint is True


# ---------------------------------------------------------------- 2. results
def test_add_with_percent_target_uses_todays_price():
    quote = call("get_quote", ticker="INFY.NS").structured_content
    item = call("add_to_watchlist", ticker="INFY.NS", target_change_pct=10, notes="IT bellwether").structured_content
    assert item["target_price"] == round(quote["price"] * 1.10, 2)
    assert item["name"] == "Infosys Limited" and item["currency"] == "INR"
    assert saved() == ["INFY.NS"]


def test_ticker_is_cleaned_before_use():
    assert call("add_to_watchlist", ticker="  tcs.ns ").structured_content["ticker"] == "TCS.NS"
    assert saved() == ["TCS.NS"]


def test_find_ticker_turns_a_name_into_a_symbol():
    matches = call("find_ticker", query="Infosys").structured_content["result"]
    assert "INFY.NS" in [m["ticker"] for m in matches]


def test_closed_market_is_a_note_not_an_error(monkeypatch):
    real = price_source._fake_fetch
    monkeypatch.setattr(price_source, "_fake_fetch", lambda t, p: {**real(t, p), "market_state": "closed"})
    result = call("get_quote", ticker="RELIANCE.NS")
    assert not result.is_error
    assert result.structured_content["market_state"] == "closed" and "last close" in result.structured_content["note"]


def test_update_and_remove():
    call("add_to_watchlist", ticker="TCS.NS", target_price=4000)
    updated = call("update_watchlist_item", ticker="tcs.ns", notes="wait for results", clear_target=True).structured_content
    assert updated["target_price"] is None and updated["notes"] == "wait for results"
    assert call("remove_from_watchlist", ticker="TCS.NS").structured_content == {"removed": ["TCS.NS"], "remaining": 0}


# ---------------------------------------------------------------- 3. errors tell the model what to do next
def test_unknown_ticker_points_to_find_ticker_and_saves_nothing():
    result = call("add_to_watchlist", ticker="NOTREAL.NS")
    assert result.is_error and "find_ticker" in text(result)
    assert saved() == []


@pytest.mark.parametrize("bad", ["INFY NS", "INFY;DROP", "", "   ", "../etc", "A" * 21, "ИНФИ"])
def test_malformed_tickers_are_refused(bad):
    result = call("get_quote", ticker=bad)
    assert result.is_error
    assert saved() == []


def test_duplicate_points_to_update():
    call("add_to_watchlist", ticker="INFY.NS")
    result = call("add_to_watchlist", ticker="infy.ns", target_price=2000)
    assert result.is_error and "update_watchlist_item" in text(result)
    assert saved() == ["INFY.NS"]


def test_missing_stock_points_to_list_watchlist():
    for name, args in [("update_watchlist_item", {"ticker": "TCS.NS", "notes": "x"}), ("remove_from_watchlist", {"ticker": "TCS.NS"})]:
        result = call(name, **args)
        assert result.is_error and "list_watchlist" in text(result), name


@pytest.mark.parametrize(
    "args",
    [
        {"ticker": "INFY.NS", "target_price": 0},
        {"ticker": "INFY.NS", "target_price": -10},
        {"ticker": "INFY.NS", "target_price": 1e12},
        {"ticker": "INFY.NS", "target_change_pct": -95},
        {"ticker": "INFY.NS", "target_price": 1800, "target_change_pct": 10},
        {"ticker": "INFY.NS", "notes": "x" * 501},
        {"ticker": "INFY.NS", "target_price": "a lot"},
    ],
)
def test_bad_arguments_are_refused(args):
    result = call("add_to_watchlist", **args)
    assert result.is_error
    assert saved() == []


def test_update_needs_something_to_change():
    call("add_to_watchlist", ticker="INFY.NS", target_price=1800)
    assert "Nothing to change" in text(call("update_watchlist_item", ticker="INFY.NS"))
    assert call("update_watchlist_item", ticker="INFY.NS", target_price=1900, clear_target=True).is_error


def test_read_is_retried_when_the_source_hiccups(monkeypatch):
    monkeypatch.setattr(price_source, "fail_next", 2)  # two failures, then it answers
    assert not call("get_quote", ticker="INFY.NS").is_error


def test_source_down_on_read_says_try_later(monkeypatch):
    monkeypatch.setattr(price_source, "fail_next", 10)
    result = call("get_quote", ticker="INFY.NS")
    assert result.is_error and "try again" in text(result)
    assert price_source.fail_next == 7  # exactly 3 attempts


def test_source_down_during_add_adds_nothing(monkeypatch):
    monkeypatch.setattr(price_source, "fail_next", 10)
    result = call("add_to_watchlist", ticker="INFY.NS", target_change_pct=10)
    assert result.is_error and "nothing was added" in text(result)
    assert saved() == []


def test_slow_source_times_out(monkeypatch):
    monkeypatch.setenv("PRICE_SOURCE", "yahoo")
    monkeypatch.setattr(price_source, "TIMEOUT_SECONDS", 0.2)
    slow = threading.Event()
    monkeypatch.setattr(price_source, "_yahoo_fetch", lambda t, p: slow.wait(2))
    result = call("get_quote", ticker="INFY.NS")
    slow.set()
    assert result.is_error and "not answering" in text(result)


def test_find_ticker_with_no_match():
    result = call("find_ticker", query="no such company zzz")
    assert result.is_error and "symbol" in text(result)


# ---------------------------------------------------------------- 4. permissions
def test_read_only_caller_cannot_change_anything(monkeypatch):
    call("add_to_watchlist", ticker="INFY.NS")
    monkeypatch.setenv("WATCHLIST_SCOPES", "watchlist:read")
    for name, args in [
        ("add_to_watchlist", {"ticker": "TCS.NS"}),
        ("update_watchlist_item", {"ticker": "INFY.NS", "notes": "changed"}),
        ("remove_from_watchlist", {"ticker": "INFY.NS"}),
        ("clear_watchlist", {}),
    ]:
        result = call(name, **args)
        assert result.is_error and "Permission denied" in text(result), name
    assert saved() == ["INFY.NS"]
    assert store.get_item("INFY.NS")["notes"] == ""
    assert not call("list_watchlist").is_error  # reading still works


def test_editor_can_add_but_not_delete(monkeypatch):
    monkeypatch.setenv("WATCHLIST_SCOPES", "watchlist:read watchlist:write")
    assert not call("add_to_watchlist", ticker="INFY.NS").is_error
    assert "Permission denied" in text(call("remove_from_watchlist", ticker="INFY.NS"))
    assert "Permission denied" in text(call("clear_watchlist"))
    assert saved() == ["INFY.NS"]


def test_no_scopes_means_no_access(monkeypatch):
    monkeypatch.setenv("WATCHLIST_SCOPES", "")
    assert "Permission denied" in text(call("list_watchlist"))


# ---------------------------------------------------------------- 5. the file stays safe
def test_damaged_file_is_never_overwritten(clean_setup):
    file = clean_setup / "watchlist.json"
    file.write_text('{"version": 1, "items": [ broken', encoding="utf-8")
    before = file.read_bytes()
    for name, args in [("list_watchlist", {}), ("add_to_watchlist", {"ticker": "INFY.NS"}), ("clear_watchlist", {})]:
        result = call(name, **args)
        assert result.is_error and "damaged" in text(result), name
    assert file.read_bytes() == before


def test_file_with_wrong_shape_counts_as_damaged(clean_setup):
    (clean_setup / "watchlist.json").write_text('["INFY.NS"]', encoding="utf-8")
    assert "damaged" in text(call("list_watchlist"))


def test_failed_save_changes_nothing(monkeypatch):
    call("add_to_watchlist", ticker="INFY.NS")

    def no_disk(*_):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "replace", no_disk)
        result = call("add_to_watchlist", ticker="TCS.NS")
    assert result.is_error and "nothing changed" in text(result)
    assert saved() == ["INFY.NS"]
    leftovers = [f for f in os.listdir(store.path().parent) if f.endswith(".tmp")]
    assert leftovers == []


def test_watchlist_has_a_limit(monkeypatch):
    monkeypatch.setattr(store, "MAX_ITEMS", 2)
    call("add_to_watchlist", ticker="INFY.NS")
    call("add_to_watchlist", ticker="TCS.NS")
    result = call("add_to_watchlist", ticker="AAPL")
    assert result.is_error and "remove" in text(result)


def test_parallel_adds_lose_nothing():
    tickers = list(price_source.FAKE_STOCKS)[:8]
    threads = [threading.Thread(target=store.add_item, args=(t, t, "INR", "NSE", 1.0, None, "")) for t in tickers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(saved()) == sorted(tickers)


def test_notes_with_quotes_and_unicode_survive():
    note = 'He said "buy" — ₹ target, <b>bold</b>'
    call("add_to_watchlist", ticker="INFY.NS", notes=note)
    assert store.get_item("INFY.NS")["notes"] == note
    json.loads(store.path().read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 6. the dashboard
def test_dashboard_with_an_empty_watchlist():
    result = call("show_dashboard")
    assert not result.is_error and result.structured_content["stocks"] == 0
    assert os.path.exists(result.structured_content["dashboard_path"])


def test_dashboard_survives_one_bad_stock():
    call("add_to_watchlist", ticker="INFY.NS", target_change_pct=-5)  # target below price: reached
    store.add_item("GONE.NS", "Delisted Ltd", "INR", "NSE", 10.0, 12.0, "")  # no longer has prices
    result = call("show_dashboard", title="Test board", period="3mo").structured_content
    assert result["stocks"] == 2
    assert result["prices_missing"] == {"GONE.NS": "not found at the price source"}
    assert result["targets_reached"] == ["INFY.NS"]
    html = open(result["dashboard_path"], encoding="utf-8").read()
    assert "Test board" in html and "GONE.NS" in html


def test_dashboard_when_the_source_is_down(monkeypatch):
    call("add_to_watchlist", ticker="INFY.NS")
    monkeypatch.setattr(price_source, "fail_next", 100)
    result = call("show_dashboard")
    assert not result.is_error
    assert result.structured_content["prices_missing"] == {"INFY.NS": "price source not answering"}


def test_dashboard_cannot_be_broken_by_notes():
    call("add_to_watchlist", ticker="INFY.NS", notes="</script><script>alert(1)</script>")
    html = open(call("show_dashboard").structured_content["dashboard_path"], encoding="utf-8").read()
    assert "</script><script>alert(1)" not in html


# ---------------------------------------------------------------- 7. the agent asks before it changes data
def test_agent_asks_before_delete_and_respects_no(monkeypatch, tmp_path):
    """The agent loop with a scripted LLM: it asks to remove a stock, the person says no."""
    pytest.importorskip("google.genai")
    import agent
    from google.genai import types

    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "agent.log")
    monkeypatch.setattr(agent.genai, "Client", lambda: None)
    call("add_to_watchlist", ticker="TCS.NS")

    replies = iter(
        [
            types.Part(function_call=types.FunctionCall(name="remove_from_watchlist", args={"ticker": "TCS.NS"}, id="1")),
            types.Part(text="You declined, so TCS.NS stays."),
        ]
    )

    async def scripted_llm(llm, contents, config):
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[next(replies)]))])

    monkeypatch.setattr(agent, "ask_llm", scripted_llm)
    asked = []

    async def go():
        async with Client(server.mcp) as client:
            return await agent.run_agent(client, "Remove TCS", approve=lambda n, a, d: asked.append((n, d)) or False)

    answer = asyncio.run(go())
    assert asked == [("remove_from_watchlist", True)]
    assert saved() == ["TCS.NS"]
    assert "declined" in answer
