"""The Prefab user interface for the watchlist.

build_dashboard() only draws. It gets the watchlist rows and the prices that the server
already fetched, so it needs no network and is easy to test.

Read it top to bottom and you can see the page: a title, four metric cards, a warning when
some prices are missing, a table, a bar chart of the gap to each target, and one price
chart per stock in tabs.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    H2,
    Alert,
    AlertDescription,
    AlertTitle,
    Badge,
    Card,
    CardContent,
    Column,
    DataTable,
    DataTableColumn,
    Grid,
    Metric,
    Muted,
    Row,
    Tab,
    Tabs,
    Text,
)
from prefab_ui.components.charts import BarChart, ChartSeries, LineChart

IST = ZoneInfo("Asia/Kolkata")


def gap_pct(price: float | None, target: float | None) -> float | None:
    """How far the target is above (+) or below (-) the price, in percent."""
    if not price or not target:
        return None
    return round((target - price) / price * 100, 2)


def status_of(price: float | None, target: float | None) -> str:
    if price is None:
        return "Price unavailable"
    if target is None:
        return "No target"
    return "Target reached" if price >= target else "Below target"


def make_rows(items: list[dict], market: dict[str, dict]) -> list[dict]:
    """One flat row per stock, for the table and for the text that the model reads."""
    rows = []
    for item in items:
        quote = market.get(item["ticker"]) or {}
        price = quote.get("price")
        previous = quote.get("previous_close")
        change = round((price - previous) / previous * 100, 2) if price and previous else None
        rows.append(
            {
                "ticker": item["ticker"],
                "name": item.get("name") or item["ticker"],
                "currency": quote.get("currency") or item.get("currency") or "",
                "price": price,
                "change_pct": change,
                "target_price": item.get("target_price"),
                "gap_to_target_pct": gap_pct(price, item.get("target_price")),
                "status": status_of(price, item.get("target_price")),
                "market": quote.get("market_state", "unknown"),
                "notes": item.get("notes") or "",
            }
        )
    return rows


def build_dashboard(
    title: str,
    items: list[dict],
    market: dict[str, dict],
    failed: dict[str, str] | None = None,
    period: str = "1mo",
) -> PrefabApp:
    failed = failed or {}
    rows = make_rows(items, market)
    priced = [r for r in rows if r["price"] is not None]
    with_target = [r for r in priced if r["gap_to_target_pct"] is not None]
    reached = [r for r in with_target if r["status"] == "Target reached"]
    closest = min(with_target, key=lambda r: abs(r["gap_to_target_pct"]), default=None)
    open_markets = sorted({r["market"] for r in priced})
    updated = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")

    with PrefabApp(title=title) as app:
        with Column(gap=4, css_class="p-6"):
            H2(title)
            Muted(f"Updated {updated}. Prices are daily closes for {period}; the latest one may be live.")

            if not items:
                with Alert(variant="info"):
                    AlertTitle("Your watchlist is empty")
                    AlertDescription("Ask the agent to add a stock, for example: add INFY.NS with a target 10% above today's price.")
                return app

            with Grid(columns=4, gap=4):
                for label, value, description in [
                    ("Stocks watched", len(rows), f"{len(priced)} with a price now"),
                    ("Target reached", f"{len(reached)} of {len(with_target)}", "price at or above target"),
                    (
                        "Closest to target",
                        closest["ticker"] if closest else "-",
                        f"{closest['gap_to_target_pct']:+.2f}% to go" if closest else "set a target to see this",
                    ),
                    ("Market", ", ".join(open_markets) or "unknown", "open or closed right now"),
                ]:
                    with Card():
                        with CardContent(css_class="p-4"):
                            Metric(label=label, value=value, description=description)

            if failed:
                with Alert(variant="warning"):
                    AlertTitle(f"No price for {len(failed)} stock(s)")
                    AlertDescription("; ".join(f"{t}: {why}" for t, why in sorted(failed.items())))

            DataTable(
                columns=[
                    DataTableColumn(key="ticker", header="Ticker", sortable=True),
                    DataTableColumn(key="name", header="Name", sortable=True),
                    DataTableColumn(key="currency", header="Cur."),
                    DataTableColumn(key="price", header="Price", sortable=True, format="number:2", align="right"),
                    DataTableColumn(key="change_pct", header="Day %", sortable=True, format="number:2", align="right"),
                    DataTableColumn(key="target_price", header="Target", sortable=True, format="number:2", align="right"),
                    DataTableColumn(key="gap_to_target_pct", header="Gap to target %", sortable=True, format="number:2", align="right"),
                    DataTableColumn(key="status", header="Status", sortable=True),
                    DataTableColumn(key="notes", header="Notes"),
                ],
                rows=rows,
                search=True,
            )

            if with_target:
                Text("Gap to target, in percent (above zero means the price still has to rise)")
                BarChart(
                    data=[{"ticker": r["ticker"], "gap": r["gap_to_target_pct"]} for r in with_target],
                    series=[ChartSeries(data_key="gap", label="Gap to target %")],
                    x_axis="ticker",
                    height=200,
                    animate=False,
                )

            charted = [i for i in items if market.get(i["ticker"], {}).get("history")]
            if charted:
                with Tabs(value=charted[0]["ticker"], variant="line"):
                    for item in charted:
                        quote = market[item["ticker"]]
                        target = item.get("target_price")
                        points = [
                            {"date": p["date"], "close": p["close"], **({"target": target} if target else {})}
                            for p in quote["history"]
                        ]
                        series = [ChartSeries(data_key="close", label=f"Close ({quote.get('currency', '')})")]
                        if target:
                            series.append(ChartSeries(data_key="target", label="Target"))
                        with Tab(title=item["ticker"], value=item["ticker"]):
                            with Row(gap=2, css_class="items-center"):
                                Text(quote.get("name", item["ticker"]))
                                Badge(label=status_of(quote.get("price"), target), variant=_badge(quote.get("price"), target))
                            LineChart(data=points, series=series, x_axis="date", height=260, show_dots=False, animate=False)
    return app


def _badge(price: float | None, target: float | None) -> str:
    status = status_of(price, target)
    return {"Target reached": "success", "Below target": "info", "No target": "secondary"}.get(status, "warning")
