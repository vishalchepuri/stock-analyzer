"""The job tracker over Streamable HTTP, with tokens (follows code7_http_client.py).

Terminal 1:  set JOB_SOURCE=fake   (Windows; macOS/Linux: export JOB_SOURCE=fake)
             python server.py --http
Terminal 2:  python http_client.py

You will see four callers:
    no token       -> HTTP 401, the request never reaches a tool
    viewer-token   -> may read; save and delete are refused
    editor-token   -> may read and save; delete is refused
    owner-token    -> may do everything
"""

import asyncio

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

URL = "http://127.0.0.1:8000/mcp"
JOB = "https://jobs.example.com/genai-engineer-remote"  # a sample job (works with JOB_SOURCE=fake)


async def try_as(token: str):
    print(f"\n=== {token} ===")
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
        async with Client(streamable_http_client(URL, http_client=http)) as client:
            listed = await client.call_tool("list_jobs", {})
            print("list_jobs ->", "error" if listed.is_error else f"{len(listed.structured_content['result'])} jobs")
            saved = await client.call_tool("save_job", {"url": JOB, "notes": f"saved by {token}"})
            print("save_job ->", saved.content[0].text[:110])
            listed = await client.call_tool("list_jobs", {})
            jobs = (listed.structured_content or {}).get("result") or [{"id": "J-999"}]
            job_id = (saved.structured_content or {}).get("id") or jobs[0]["id"]
            deleted = await client.call_tool("delete_job", {"job_id": job_id})
            print("delete_job ->", deleted.content[0].text[:110])


async def main():
    async with httpx2.AsyncClient() as http:
        reply = await http.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        print("no token -> HTTP", reply.status_code, reply.headers.get("www-authenticate", "")[:90])
    for token in ("viewer-token", "editor-token", "owner-token"):
        await try_as(token)


if __name__ == "__main__":
    asyncio.run(main())
