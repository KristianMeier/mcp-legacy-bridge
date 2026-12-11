"""En lille MCP-klient, der viser præcis, hvad der sendes og modtages.

Det officielle SDK ville skjule beskederne. Her er de pointen: læringssiden
viser dem. Vi bruger den moderne protokol (2026-07-28), hvor hver forespørgsel
står alene, og hvor der ikke er nogen session.
"""

from __future__ import annotations

import itertools
import json
import time
from pathlib import Path
from typing import Any

import httpx

PROTOCOL = "2026-07-28"


class McpUnavailable(Exception):
    """MCP-serveren svarer ikke."""


class McpClient:
    def __init__(self, url: str, keys_file: str | Path, http: httpx.AsyncClient | None = None) -> None:
        self.url = url
        self.keys_file = Path(keys_file)
        self.http = http or httpx.AsyncClient(timeout=20)
        self._ids = itertools.count(1)

    def key(self, role: str) -> str:
        return json.loads(self.keys_file.read_text(encoding="utf-8"))[role]

    async def request(self, role: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send én JSON-RPC-besked, og returnér både besked, svar og svartid."""
        message = {
            "jsonrpc": "2.0",
            "id": next(self._ids),
            "method": method,
            "params": {
                **(params or {}),
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
                    "io.modelcontextprotocol/clientInfo": {"name": "laeringsside", "version": "1.0"},
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        }
        headers = {
            "Authorization": f"Bearer {self.key(role)}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
            "Mcp-Method": method,
        }
        if method == "tools/call":
            headers["Mcp-Name"] = message["params"]["name"]
        started = time.perf_counter()
        try:
            reply = await self.http.post(self.url, json=message, headers=headers)
            body = reply.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise McpUnavailable(type(exc).__name__) from exc
        return {
            "request": message,
            "http_status": reply.status_code,
            "response": body,
            "ms": round((time.perf_counter() - started) * 1000),
        }

    async def call(self, role: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Kald et værktøj. ``ok`` og ``text`` gør svaret nemt at vise."""
        out = await self.request(role, "tools/call", {"name": tool, "arguments": arguments})
        body = out["response"]
        if "error" in body:
            return {**out, "ok": False, "text": body["error"]["message"], "data": None}
        result = body["result"]
        text = "\n".join(c["text"] for c in result["content"] if c["type"] == "text")
        return {**out, "ok": not result.get("isError", False), "text": text, "data": result.get("structuredContent")}

    async def aclose(self) -> None:
        await self.http.aclose()
