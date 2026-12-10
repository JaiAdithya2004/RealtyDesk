"""MCP client for our server: bearer token in, tool results out.

    python -m frontdesk.mcp_service.client --url http://localhost:8765/mcp --token T list
    python -m frontdesk.mcp_service.client --url ... --token T call search_units '{"bhk": 2}'

`connect` is what an agent or script uses; anything speaking MCP (Claude Desktop, Claude Code,
an IDE) can talk to the same server directly."""

import argparse
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


class McpToolError(Exception):
    pass


@asynccontextmanager
async def connect(
    url: str, token: str, *, http_client: httpx2.AsyncClient | None = None
) -> AsyncIterator["Toolbox"]:
    http = http_client or httpx2.AsyncClient(timeout=30)
    http.headers["Authorization"] = f"Bearer {token.strip()}"
    async with http, Client(streamable_http_client(url, http_client=http)) as c:
        yield Toolbox(c)


class Toolbox:
    def __init__(self, client: Client) -> None:
        self._c = client

    async def list_tools(self) -> list[dict[str, Any]]:
        res = await self._c.list_tools()
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in res.tools
        ]

    async def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        """Returns the tool's ToolResult JSON. Raises McpToolError on a tool-level error."""
        res = await self._c.call_tool(name, arguments)
        if res.is_error:
            raise McpToolError(" ".join(getattr(b, "text", "") for b in res.content).strip())
        if res.structured_content is not None:
            sc = res.structured_content
            return sc.get("result", sc) if isinstance(sc, dict) else sc
        return json.loads(res.content[0].text)


async def _main(args: argparse.Namespace) -> None:
    async with connect(args.url, args.token) as tb:
        if args.cmd == "list":
            for t in await tb.list_tools():
                print(f"- {t['name']}: {t['description'][:90]}")
        else:
            print(
                json.dumps(
                    await tb.call(args.tool, **json.loads(args.args)), indent=2, ensure_ascii=False
                )
            )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8765/mcp")
    ap.add_argument("--token", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("call")
    c.add_argument("tool")
    c.add_argument("args", nargs="?", default="{}")
    asyncio.run(_main(ap.parse_args()))


if __name__ == "__main__":
    main()
