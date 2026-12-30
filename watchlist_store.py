"""The watchlist file: create, read, update and delete stocks in a local JSON file.

It knows nothing about MCP. The server turns its errors into messages for the model.

File format (data/watchlist.json by default, or the path in WATCHLIST_FILE):
    {"version": 1, "items": [{"ticker": "INFY.NS", "name": "...", "target_price": 1800.0, ...}]}

Safety:
- A missing file is an empty watchlist. It is created on the first write.
- A broken file is never overwritten. Every call raises StoreCorrupt until a person fixes it.
- Every write goes to a temporary file first and then replaces the real file in one step,
  so a crash in the middle never leaves half a file behind.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
MAX_ITEMS = 25
_lock = threading.RLock()


class StoreError(Exception):
    """Something is wrong with the request (duplicate, missing, full)."""


class StoreCorrupt(Exception):
    """The file exists but cannot be read as a watchlist."""


class StoreWriteFailed(Exception):
    """The file could not be saved. Nothing changed."""


def path() -> Path:
    return Path(os.environ.get("WATCHLIST_FILE", HERE / "data" / "watchlist.json"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> list[dict]:
    file = path()
    if not file.exists():
        return []
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise StoreCorrupt(f"{file} is not a valid watchlist file ({e})") from e
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("ticker"), str) for i in items):
        raise StoreCorrupt(f"{file} does not have the expected format {{'version': 1, 'items': [...]}}")
    return items


def _save(items: list[dict]) -> None:
    file = path()
    temp = None
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".watchlist-", suffix=".tmp", dir=file.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump({"version": 1, "items": items}, out, indent=2, ensure_ascii=False)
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


def _find(items: list[dict], ticker: str) -> dict | None:
    return next((item for item in items if item["ticker"] == ticker), None)


# --- Read ---
def list_items() -> list[dict]:
    with _lock:
        return _load()


def get_item(ticker: str) -> dict:
    with _lock:
        item = _find(_load(), ticker)
    if item is None:
        raise StoreError(f"{ticker} is not in the watchlist")
    return item


# --- Create ---
def add_item(ticker: str, name: str, currency: str, exchange: str, price: float, target_price: float | None, notes: str) -> dict:
    with _lock:
        items = _load()
        if _find(items, ticker):
            raise StoreError(f"{ticker} is already in the watchlist")
        if len(items) >= MAX_ITEMS:
            raise StoreError(f"the watchlist is full ({MAX_ITEMS} stocks)")
        now = _now()
        item = {
            "ticker": ticker,
            "name": name,
            "currency": currency,
            "exchange": exchange,
            "price_when_added": price,
            "target_price": target_price,
            "notes": notes,
            "added_at": now,
            "updated_at": now,
        }
        _save(items + [item])
        return item


# --- Update ---
def update_item(ticker: str, changes: dict) -> dict:
    allowed = {"target_price", "notes"}
    if not changes or set(changes) - allowed:
        raise StoreError(f"only {sorted(allowed)} can be changed")
    with _lock:
        items = _load()
        item = _find(items, ticker)
        if item is None:
            raise StoreError(f"{ticker} is not in the watchlist")
        item.update(changes)
        item["updated_at"] = _now()
        _save(items)
        return item


# --- Delete ---
def remove_item(ticker: str) -> dict:
    with _lock:
        items = _load()
        item = _find(items, ticker)
        if item is None:
            raise StoreError(f"{ticker} is not in the watchlist")
        _save([i for i in items if i["ticker"] != ticker])
        return item


def clear() -> int:
    with _lock:
        items = _load()
        if items:
            _save([])
        return len(items)
