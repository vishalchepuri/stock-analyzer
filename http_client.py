"""The watchlist server over Streamable HTTP, with tokens (follows code7_http_client.py).

Terminal 1:  python server.py --http
Terminal 2:  python http_client.py

You will see four callers:
    no token       -> HTTP 401, the request never reaches a tool
    viewer-token   -> may read; add and remove are refused
    editor-token   -> may read and add; remove is refused
    owner-token    -> may do everything
"""

import asyncio

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

URL = "http://127.0.0.1:8000/mcp"


async def try_as(token: str):
    print(f"\n=== {token} ===")
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
        async with Client(streamable_http_client(URL, http_client=http)) as client:
            listed = await client.call_tool("list_watchlist", {})
            print("list_watchlist ->", "error" if listed.is_error else f"{len(listed.structured_content['result'])} stocks")
            added = await client.call_tool("add_to_watchlist", {"ticker": "WIPRO.NS", "notes": f"added by {token}"})
            print("add_to_watchlist ->", added.content[0].text[:110])
            removed = await client.call_tool("remove_from_watchlist", {"ticker": "WIPRO.NS"})
            print("remove_from_watchlist ->", removed.content[0].text[:110])


async def main():
    async with httpx2.AsyncClient() as http:
        reply = await http.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        print("no token -> HTTP", reply.status_code, reply.headers.get("www-authenticate", "")[:90])
    for token in ("viewer-token", "editor-token", "owner-token"):
        await try_as(token)


if __name__ == "__main__":
    asyncio.run(main())
