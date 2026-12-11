"""Læringssiden: viser browseren, hvad MCP-serveren gør.

Browseren taler kun med denne tjeneste. Nøglerne til MCP-serveren og Claude
bliver her og sendes aldrig til browseren.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anthropic
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from web.chat import Chat
from web.demos import DEMOS, PICKS
from web.mcp_client import McpClient, McpUnavailable

STATIC = Path(__file__).with_name("static")
ROLES = ("support", "finance", "analyst")
MAX_BODY = 50_000


class BadInput(Exception):
    pass


async def body(request: Request) -> dict[str, Any]:
    # Kravet om application/json betyder, at en fremmed hjemmeside ikke kan
    # sende kald hertil: browseren spørger først om lov (CORS) og får nej.
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise BadInput("Brug content-type application/json.")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise BadInput("Beskeden er for lang.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise BadInput("Beskeden er ikke gyldig JSON.") from None
    if not isinstance(data, dict) or data.get("role") not in ROLES:
        raise BadInput(f"role skal være en af {', '.join(ROLES)}.")
    return data


async def status(request: Request) -> Response:
    chat: Chat | None = request.app.state.chat
    return JSONResponse({"chat": chat is not None, "model": chat.model if chat else None})


async def demos(request: Request) -> Response:
    return JSONResponse(DEMOS)


async def tool(request: Request) -> Response:
    data = await body(request)
    if not isinstance(data.get("tool"), str) or not isinstance(data.get("arguments"), dict):
        raise BadInput("tool skal være tekst, og arguments skal være et objekt.")
    if not data["tool"].isascii() or not data["tool"].isprintable():
        raise BadInput("Værktøjets navn har ugyldige tegn.")
    return JSONResponse(await request.app.state.mcp.call(data["role"], data["tool"], data["arguments"]))


async def orders(request: Request) -> Response:
    """Fem ordrer, både som de står i tabellerne, og som serveren oversætter dem."""
    state = request.app.state
    if state.orders is None:
        mcp: McpClient = state.mcp

        async def rows(tool_name: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
            out = await mcp.call("analyst", tool_name, arguments)
            if not out["ok"]:
                raise McpUnavailable(out["text"])
            return out["data"]["rows"]

        picks = {kind: (await rows("run_sql", {"sql": sql}))[0]["onr"] for kind, sql in PICKS.items()}
        ids = ", ".join(str(int(n)) for n in picks.values())
        raw = await rows("run_sql", {"sql": f"SELECT onr, knr, odat, ldat, stat_kd, totbel, slgkd FROM ord_hdr WHERE onr IN ({ids})"})
        lines = await rows("run_sql", {"sql": f"SELECT onr, linnr, vnr, ant, stk_pris, rab_pct FROM ord_lin WHERE onr IN ({ids}) ORDER BY onr, linnr"})
        clean = await rows("query_entity", {
            "name": "ordre",
            "fields": ["ordrenummer", "kunde.navn", "ordredato", "leveringsdato", "status", "er_aaben", "beloeb_ex_moms"],
            "filters": [{"field": "ordrenummer", "op": "in", "value": list(picks.values())}],
        })
        state.orders = [
            {
                "kind": kind,
                "raw": next(r for r in raw if r["onr"] == onr),
                "lines": [r for r in lines if r["onr"] == onr],
                "clean": next(r for r in clean if r["ordrenummer"] == onr),
            }
            for kind, onr in picks.items()
        ]
    return JSONResponse(state.orders)


async def audit(request: Request) -> Response:
    """De nyeste linjer i serverens revisionslog, kun fra læringssidens egne nøgler."""
    path = Path(request.app.state.audit_path)
    entries: list[dict[str, Any]] = []
    if path.exists():
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 200_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # Første linje kan være klippet over.
            if str(entry.get("subject", "")).startswith("apikey:demo-"):
                entries.append(entry)
            if len(entries) == 15:
                break
    return JSONResponse(entries)


async def chat(request: Request) -> Response:
    data = await body(request)
    service: Chat | None = request.app.state.chat
    if service is None:
        return JSONResponse({"error": "Chatten er slukket, fordi ANTHROPIC_API_KEY mangler i .env."}, 503)
    text = data.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        raise BadInput("Skriv et spørgsmål på højst 2.000 tegn.")
    conversation = data.get("conversation")
    if conversation is not None and not isinstance(conversation, str):
        raise BadInput("conversation skal være tekst.")

    async def events():
        # Én JSON-linje pr. hændelse, så siden kan vise hvert trin med det samme.
        async for event in service.ask(conversation, data["role"], text.strip()):
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


async def on_bad_input(request: Request, exc: Exception) -> Response:
    return JSONResponse({"error": str(exc)}, 400)


async def on_unavailable(request: Request, exc: Exception) -> Response:
    return JSONResponse({"error": "MCP-serveren svarer ikke. Tjek, at den kører: docker compose ps"}, 502)


class SecurityHeaders:
    """Siden må kun hente ting fra sig selv og må ikke vises inde i andre sider."""

    HEADERS = [
        (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"cache-control", b"no-cache"),
    ]

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message["headers"]}
                message["headers"] = [*message["headers"], *(h for h in self.HEADERS if h[0] not in present)]
            await send(message)

        await self.app(scope, receive, with_headers)


def create_app(mcp: McpClient | None = None, claude: Any = None, audit_path: str | None = None) -> Starlette:
    mcp = mcp or McpClient(os.environ.get("MCP_URL", "http://127.0.0.1:8765/mcp"), os.environ.get("MCP_KEYS_FILE", "keys.json"))
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if claude is None and key:
        claude = anthropic.AsyncAnthropic(api_key=key)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        yield
        await mcp.aclose()

    app = Starlette(
        routes=[
            Route("/api/status", status),
            Route("/api/demos", demos),
            Route("/api/orders", orders),
            Route("/api/audit", audit),
            Route("/api/tool", tool, methods=["POST"]),
            Route("/api/chat", chat, methods=["POST"]),
            Mount("/", StaticFiles(directory=STATIC, html=True)),
        ],
        middleware=[
            # Kun lokale navne. Stopper DNS-rebinding fra fremmede sider.
            Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"]),
            Middleware(SecurityHeaders),
        ],
        exception_handlers={BadInput: on_bad_input, McpUnavailable: on_unavailable},
        lifespan=lifespan,
    )
    app.state.mcp = mcp
    app.state.chat = Chat(mcp, claude, os.environ.get("CHAT_MODEL", "claude-opus-5-5")) if claude else None
    app.state.audit_path = audit_path or os.environ.get("AUDIT_LOG", "audit/audit.jsonl")
    app.state.orders = None
    return app


app = create_app()
