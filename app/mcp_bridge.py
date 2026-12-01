"""Line-oriented bridge from Pi custom tools to the Docker MCP stdio server."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_ALLOWED_TOOLS = {"list_containers", "get_container_logs", "get_container_stats", "get_container_health"}


async def _serve() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        env={"PYTHONPATH": sys.path[0], "PYTHONUNBUFFERED": "1"},
        cwd=Path.cwd(),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            tool_names = {tool.name for tool in tools.tools}
            if tool_names != _ALLOWED_TOOLS:
                raise RuntimeError("Unexpected MCP tool allowlist.")
            while True:
                line = await asyncio.to_thread(sys.stdin.readline)
                if not line:
                    return
                try:
                    request = json.loads(line)
                    request_id = str(request["id"])
                    name = request["name"]
                    arguments = request.get("arguments", {})
                    if name == "__list_tools__":
                        response = {"id": request_id, "tools": sorted(tool_names)}
                    elif name in _ALLOWED_TOOLS and isinstance(arguments, dict):
                        result = await session.call_tool(name, arguments)
                        response = {
                            "id": request_id,
                            "result": result.model_dump(mode="json", exclude_none=True),
                        }
                    else:
                        response = {"id": request_id, "error": "Unsupported read-only MCP request."}
                except (KeyError, TypeError, json.JSONDecodeError):
                    response = {"id": "invalid", "error": "Invalid MCP bridge request."}
                except Exception:
                    response = {"id": str(request.get("id", "unknown")), "error": "MCP read failed."}
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    try:
        asyncio.run(_serve())
    except Exception:
        sys.stderr.write("Unable to start the read-only Docker MCP bridge.\n")
        raise SystemExit(1)
