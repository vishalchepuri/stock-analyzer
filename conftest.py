"""Every test gets its own empty watchlist file and the fake price source: no network, no LLM."""

import pytest

import price_source


@pytest.fixture(autouse=True)
def clean_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PRICE_SOURCE", "fake")
    monkeypatch.setenv("WATCHLIST_FILE", str(tmp_path / "watchlist.json"))
    monkeypatch.setenv("WATCHLIST_OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.delenv("WATCHLIST_SCOPES", raising=False)
    monkeypatch.setattr(price_source, "fail_next", 0)
    yield tmp_path
