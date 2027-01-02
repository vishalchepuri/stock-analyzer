"""The price source: the "company system" behind our MCP server.

It knows nothing about MCP or LLMs. It fetches prices and raises one of two errors,
like ticket_api.py in the course:

    PriceNotFound  - the source answered, and the answer is no (unknown or delisted ticker)
    PriceSourceDown - the source did not answer properly (network, timeout, rate limit)

Two sources:
    PRICE_SOURCE=yahoo  (default) live prices from Yahoo Finance through the yfinance library
    PRICE_SOURCE=fake   made-up but stable prices for tests and offline demos

PRICE_SOURCE_FAILS=N makes the next N calls fail with PriceSourceDown, so you can show a
failure in your video without unplugging the network.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

log = logging.getLogger("price_source")

PERIODS = ("5d", "1mo", "3mo", "6mo", "1y")
TIMEOUT_SECONDS = float(os.environ.get("PRICE_SOURCE_TIMEOUT", "15"))


class PriceNotFound(Exception):
    """The source answered: there is no price data for this ticker."""


class PriceSourceDown(Exception):
    """The source did not answer properly. We do not know the price."""


# Make the next N calls fail. Tests set this directly, like ticket_api.fail_next.
fail_next = int(os.environ.get("PRICE_SOURCE_FAILS", "0"))
_fail_lock = threading.Lock()


def _maybe_fail() -> None:
    global fail_next
    with _fail_lock:
        if fail_next > 0:
            fail_next -= 1
            raise PriceSourceDown("simulated outage (PRICE_SOURCE_FAILS)")


def source_name() -> str:
    return os.environ.get("PRICE_SOURCE", "yahoo").strip().lower() or "yahoo"


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------
def fetch(ticker: str, period: str = "5d") -> dict:
    """Return the latest price and the daily closes for one ticker.

    Result:
        {"ticker", "name", "currency", "exchange", "price", "previous_close",
         "market_state": "open" | "closed" | "unknown", "as_of" (ISO time),
         "history": [{"date": "2026-12-29", "close": 1890.5}, ...]}
    """
    if period not in PERIODS:
        raise ValueError(f"period must be one of {PERIODS}")
    _maybe_fail()
    if source_name() == "fake":
        return _fake_fetch(ticker, period)
    return _with_timeout(_yahoo_fetch, ticker, period)


def search(query: str, limit: int = 5) -> list[dict]:
    """Find tickers for a company name. Returns [{"ticker", "name", "exchange", "type"}]."""
    _maybe_fail()
    if source_name() == "fake":
        return _fake_search(query, limit)
    return _with_timeout(_yahoo_search, query, limit)


# ---------------------------------------------------------------------------
# Yahoo Finance through yfinance
# ---------------------------------------------------------------------------
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="price")


def _with_timeout(function, *args):
    """Run a blocking network call, but never wait longer than TIMEOUT_SECONDS."""
    future = _pool.submit(function, *args)
    try:
        return future.result(timeout=TIMEOUT_SECONDS)
    except FutureTimeout as e:
        raise PriceSourceDown(f"no answer within {TIMEOUT_SECONDS:.0f} seconds") from e


@contextlib.contextmanager
def _quiet_stdout():
    """yfinance sometimes prints. Over stdio, stdout belongs to MCP, so send it to stderr."""
    with contextlib.redirect_stdout(sys.stderr):
        yield


def _clean(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _yahoo_fetch(ticker: str, period: str) -> dict:
    import yfinance as yf
    from yfinance import exceptions as yfe

    yf.config.debug.hide_exceptions = False  # we want exceptions, not empty tables
    missing = (yfe.YFTickerMissingError, yfe.YFPricesMissingError, yfe.YFTzMissingError)
    try:
        with _quiet_stdout():
            stock = yf.Ticker(ticker)
            frame = stock.history(period=period, interval="1d", auto_adjust=False, timeout=10)
            meta = stock.get_history_metadata() or {}
    except missing as e:
        raise PriceNotFound(str(e)) from e
    except yfe.YFRateLimitError as e:
        raise PriceSourceDown("rate limited by Yahoo Finance") from e
    except Exception as e:  # network errors, Yahoo down, unexpected replies
        raise PriceSourceDown(f"{type(e).__name__}: {e}") from e

    history = []
    if frame is not None and not frame.empty and "Close" in frame:
        for stamp, close in frame["Close"].items():
            value = _clean(close)
            if value is not None:
                history.append({"date": stamp.strftime("%Y-%m-%d"), "close": round(value, 2)})
    if not history:
        raise PriceNotFound(f"no price data for {ticker}")

    price = _clean(meta.get("regularMarketPrice")) or history[-1]["close"]
    if len(history) >= 2:
        previous = history[-2]["close"]
    else:
        previous = _clean(meta.get("previousClose")) or _clean(meta.get("chartPreviousClose"))

    return {
        "ticker": ticker,
        "name": meta.get("longName") or meta.get("shortName") or ticker,
        "currency": meta.get("currency") or "",
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName") or "",
        "price": round(price, 2),
        "previous_close": round(previous, 2) if previous else None,
        "market_state": _market_state(meta),
        "as_of": _as_of(meta),
        "history": history,
    }


def _market_state(meta: dict) -> str:
    try:
        regular = meta["currentTradingPeriod"]["regular"]
        now = datetime.now(timezone.utc).timestamp()
        return "open" if regular["start"] <= now < regular["end"] else "closed"
    except (KeyError, TypeError):
        return "unknown"


def _as_of(meta: dict) -> str:
    stamp = meta.get("regularMarketTime")
    if isinstance(stamp, (int, float)):
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _yahoo_search(query: str, limit: int) -> list[dict]:
    import yfinance as yf

    try:
        with _quiet_stdout():
            found = yf.Search(query, max_results=limit, news_count=0, lists_count=0, timeout=10, raise_errors=True)
            quotes = found.quotes or []
    except Exception as e:
        raise PriceSourceDown(f"{type(e).__name__}: {e}") from e
    results = []
    for quote in quotes:
        symbol = quote.get("symbol")
        if not symbol:
            continue
        results.append(
            {
                "ticker": symbol,
                "name": quote.get("longname") or quote.get("shortname") or symbol,
                "exchange": quote.get("exchDisp") or quote.get("exchange") or "",
                "type": quote.get("quoteType") or "",
            }
        )
    return results[:limit]


# ---------------------------------------------------------------------------
# The fake source: stable made-up prices, no network
# ---------------------------------------------------------------------------
FAKE_STOCKS = {
    "RELIANCE.NS": ("Reliance Industries Limited", "INR", "NSE", 1450.0),
    "TCS.NS": ("Tata Consultancy Services Limited", "INR", "NSE", 3400.0),
    "INFY.NS": ("Infosys Limited", "INR", "NSE", 1600.0),
    "HDFCBANK.NS": ("HDFC Bank Limited", "INR", "NSE", 1750.0),
    "ICICIBANK.NS": ("ICICI Bank Limited", "INR", "NSE", 1300.0),
    "WIPRO.NS": ("Wipro Limited", "INR", "NSE", 260.0),
    "TATAMOTORS.NS": ("Tata Motors Limited", "INR", "NSE", 720.0),
    "INFY": ("Infosys Limited (ADR)", "USD", "NYSE", 19.0),
    "AAPL": ("Apple Inc.", "USD", "NASDAQ", 240.0),
    "MSFT": ("Microsoft Corporation", "USD", "NASDAQ", 450.0),
    "GOOGL": ("Alphabet Inc.", "USD", "NASDAQ", 190.0),
}
_PERIOD_DAYS = {"5d": 5, "1mo": 22, "3mo": 64, "6mo": 126, "1y": 250}


def _fake_series(ticker: str, base: float, days: int) -> list[float]:
    """A small random walk that is the same on every run for the same ticker."""
    seed = int(hashlib.sha256(ticker.encode()).hexdigest(), 16)
    price = base
    values = []
    for i in range(250):
        seed = (seed * 6364136223846793005 + 1442695040888963407) % (2**64)
        step = ((seed >> 33) / 2**31 - 0.5) * 0.03  # -1.5% .. +1.5% a day
        price = max(1.0, price * (1 + step))
        values.append(round(price, 2))
    return values[-days:]


def _fake_trading_days(count: int) -> list[str]:
    day = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    days = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    return list(reversed(days))


def _fake_fetch(ticker: str, period: str) -> dict:
    if ticker not in FAKE_STOCKS:
        raise PriceNotFound(f"no price data for {ticker}")
    name, currency, exchange, base = FAKE_STOCKS[ticker]
    closes = _fake_series(ticker, base, max(_PERIOD_DAYS[period], 2))
    dates = _fake_trading_days(len(closes))
    now_ist = datetime.now(ZoneInfo("Asia/Kolkata"))
    if exchange == "NSE":
        is_open = now_ist.weekday() < 5 and time(9, 15) <= now_ist.time() < time(15, 30)
    else:
        now_ny = datetime.now(ZoneInfo("America/New_York"))
        is_open = now_ny.weekday() < 5 and time(9, 30) <= now_ny.time() < time(16, 0)
    return {
        "ticker": ticker,
        "name": name,
        "currency": currency,
        "exchange": exchange,
        "price": closes[-1],
        "previous_close": closes[-2],
        "market_state": "open" if is_open else "closed",
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "history": [{"date": d, "close": c} for d, c in zip(dates, closes)],
    }


def _fake_search(query: str, limit: int) -> list[dict]:
    words = query.lower().split()
    results = []
    for ticker, (name, _currency, exchange, _base) in FAKE_STOCKS.items():
        text = f"{ticker} {name}".lower()
        if words and all(w in text for w in words):
            results.append({"ticker": ticker, "name": name, "exchange": exchange, "type": "EQUITY"})
    return results[:limit]
