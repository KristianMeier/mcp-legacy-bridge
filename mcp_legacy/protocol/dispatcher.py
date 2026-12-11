"""Router JSON-RPC-beskeder til de rigtige handlere for begge protokolgenerationer.

Dispatcheren er fælles for stdio og HTTP. Transporterne står for framing,
headere og forbindelser. Dispatcheren står for protokolreglerne.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from mcp_legacy.protocol import lifecycle
from mcp_legacy.protocol.jsonrpc import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    Batch,
    InvalidMessage,
    JsonRpcError,
    Message,
    Notification,
    Request,
    Response,
    error_response,
    result_response,
)
from mcp_legacy.protocol.lifecycle import ConnectionState, RequestContext
from mcp_legacy.security.roles import Principal
from mcp_legacy.server.registry import Registry

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any] | None, RequestContext], Awaitable[dict[str, Any]]]

# Metoder, der findes i begge generationer.
_SHARED_METHODS = (
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/read",
    "resources/templates/list",
    "prompts/list",
    "prompts/get",
)


class Dispatcher:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        shared: dict[str, Handler] = {
            "tools/list": registry.list_tools,
            "tools/call": registry.call_tool,
            "resources/list": registry.list_resources,
            "resources/read": registry.read_resource,
            "resources/templates/list": registry.list_resource_templates,
            "prompts/list": registry.list_prompts,
            "prompts/get": registry.get_prompt,
        }
        assert set(shared) == set(_SHARED_METHODS)
        self.modern_methods: dict[str, Handler] = {**shared, "server/discover": self._discover}
        # ping er fjernet i 2026-07-28, men findes i de ældre versioner.
        self.legacy_methods: dict[str, Handler] = {**shared, "ping": self._ping}

    async def _discover(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        return lifecycle.discover_result()

    async def _ping(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        # 2025-11-25 basic/utilities/ping: "The receiver MUST respond promptly with an empty response."
        return {}

    def is_known_method(self, method: str) -> bool:
        return method in self.modern_methods or method in self.legacy_methods or method == "initialize"

    # Indgang ---------------------------------------------------------------
    async def handle(
        self, message: Message | Batch, conn: ConnectionState, principal: Principal
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Behandl én besked eller batch. Returnerer svaret eller ``None``,
        hvis der ikke skal svares (notifikationer og svar fra klienten)."""
        if isinstance(message, Batch):
            return await self._handle_batch(message, conn, principal)
        return await self.handle_one(message, conn, principal)

    async def _handle_batch(
        self, batch: Batch, conn: ConnectionState, principal: Principal
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        if not conn.batch_allowed:
            # Batch blev fjernet i 2025-06-18 og findes ikke i 2026-07-28. Vi
            # tillader dem kun på forbindelser, der har forhandlet 2025-03-26.
            return error_response(
                None,
                JsonRpcError(
                    INVALID_REQUEST,
                    "Invalid Request: JSON-RPC batches are only supported for protocol version 2025-03-26",
                    http_status=400,
                ),
            )
        # JSON-RPC 2.0: elementer i en batch må behandles i vilkårlig rækkefølge.
        results = await asyncio.gather(*(self.handle_one(m, conn, principal) for m in batch.messages))
        responses = [r for r in results if r is not None]
        # "If there are no Response objects contained within the Response
        # array as it is to be sent to the client, the server MUST NOT return
        # an empty Array and should return nothing at all."
        return responses or None

    async def handle_one(self, message: Message, conn: ConnectionState, principal: Principal) -> dict[str, Any] | None:
        if isinstance(message, InvalidMessage):
            return error_response(message.id, message.error)
        if isinstance(message, Response):
            return None  # Serveren sender ingen forespørgsler, så svar ignoreres.
        if isinstance(message, Notification):
            self.handle_notification(message, conn)
            return None
        try:
            result = await self.handle_request(message, conn, principal)
            return result_response(message.id, result)
        except JsonRpcError as exc:
            return error_response(message.id, exc)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Intern fejl ved %s", message.method)
            return error_response(message.id, JsonRpcError(INTERNAL_ERROR, "Internal error"))

    async def handle_with_status(
        self, message: Message, conn: ConnectionState, principal: Principal
    ) -> tuple[dict[str, Any] | None, int]:
        """Som ``handle_one``, men returnerer også den HTTP-status, svaret skal have.

        Specifikationen binder nogle fejl til en HTTP-status (f.eks. 400 for
        UnsupportedProtocolVersion og 404 for en ukendt metode). Andre
        JSON-RPC-fejl sendes med 200, fordi HTTP-udvekslingen lykkedes.
        """
        if isinstance(message, InvalidMessage):
            return error_response(message.id, message.error), message.error.http_status or 400
        if isinstance(message, Response):
            return None, 202
        if isinstance(message, Notification):
            self.handle_notification(message, conn)
            return None, 202
        try:
            result = await self.handle_request(message, conn, principal)
            return result_response(message.id, result), 200
        except JsonRpcError as exc:
            return error_response(message.id, exc), exc.http_status or 200
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Intern fejl ved %s", message.method)
            return error_response(message.id, JsonRpcError(INTERNAL_ERROR, "Internal error")), 500

    def handle_notification(self, note: Notification, conn: ConnectionState) -> None:
        if note.method == "notifications/initialized":
            if conn.legacy_version is not None:
                conn.legacy_initialized = True
        # notifications/cancelled håndteres af transporten, som ejer de
        # kørende opgaver. Ukendte notifikationer ignoreres (JSON-RPC: ingen svar).

    def context_for(self, request: Request, conn: ConnectionState, principal: Principal) -> tuple[str, RequestContext]:
        """Find generationen for en forespørgsel og byg konteksten.

        Returnerer ("modern" | "legacy", kontekst). Kaster JsonRpcError, hvis
        forespørgslen hverken er gyldig moderne eller tilhører en initialiseret
        ældre forbindelse.
        """
        meta = lifecycle.modern_meta(request.params)
        if meta is not None:
            ctx = lifecycle.modern_context(meta, principal, conn.transport)
        elif conn.legacy_version is not None:
            raw_meta = (request.params or {}).get("_meta")
            ctx = RequestContext(
                era="legacy",
                protocol_version=conn.legacy_version,
                principal=principal,
                transport=conn.transport,
                client_info=conn.legacy_client_info,
                client_capabilities=conn.legacy_client_capabilities,
                meta=raw_meta if isinstance(raw_meta, dict) else {},
            )
        else:
            raise lifecycle.missing_meta_error()
        ctx.request_id = request.id
        return ctx.era, ctx

    async def handle_request(self, request: Request, conn: ConnectionState, principal: Principal) -> dict[str, Any]:
        method = request.method

        if method == "initialize":
            return lifecycle.handle_initialize(conn, request.params)

        if method == "ping" and lifecycle.modern_meta(request.params) is None:
            # 2025-11-25 lifecycle: klienten "SHOULD NOT send requests other
            # than pings before the server has responded to the initialize
            # request", så ping er tilladt før initialize.
            return {}

        era, ctx = self.context_for(request, conn, principal)
        table = self.modern_methods if era == "modern" else self.legacy_methods
        handler = table.get(method)
        if handler is None:
            # streamable-http (2026-07-28): ukendt metode giver 404 og -32601.
            raise JsonRpcError(METHOD_NOT_FOUND, f"Method not found: {method}", http_status=404)
        result = await handler(request.params, ctx)
        return lifecycle.finalize_result(method, result, ctx)
