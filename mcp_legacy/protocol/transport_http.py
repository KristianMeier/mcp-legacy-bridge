"""Streamable HTTP for begge protokolgenerationer, bygget på Starlette.

Moderne (2026-07-28), basic/transports/streamable-http.md:
  - Én besked pr. POST. Ingen sessioner. "HTTP GET or DELETE to the MCP
    endpoint: respond with 405 Method Not Allowed."
  - MCP-Protocol-Version, Mcp-Method og (for tools/call, resources/read og
    prompts/get) Mcp-Name skal findes og matche kroppen, ellers 400 med
    HeaderMismatch (-32020).
  - Ukendt metode: 404 med -32601. Notifikation: 202 uden krop.
  - "Closing the SSE response stream MUST be treated by the server as
    cancellation." Vi svarer med JSON, men behandler en afbrudt forbindelse
    på samme måde og stopper arbejdet.

Ældre (2025-03-26 til 2025-11-25), legacy streamable-http.md:
  - initialize opretter en session med MCP-Session-Id (synlige ASCII-tegn).
  - "Servers that require a session ID SHOULD respond to requests without an
    MCP-Session-Id header (other than initialization) with HTTP 400."
  - Ukendt eller udløbet session: 404. DELETE afslutter sessionen.
  - GET: "return text/event-stream ... or else return HTTP 405". Vi sender
    aldrig beskeder på eget initiativ, så vi svarer 405.
  - Mangler MCP-Protocol-Version, bruges den forhandlede version. Ugyldig
    version giver 400.

Fælles: Origin valideres ("If the Origin header is present and invalid,
servers MUST respond with HTTP 403 Forbidden"), og der bindes til 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import binascii
import ipaddress
import logging
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import Request as HttpRequest
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from mcp_legacy.protocol.jsonrpc import (
    HEADER_MISMATCH,
    INVALID_REQUEST,
    Batch,
    JsonRpcError,
    Notification,
    Request,
    Response as RpcResponse,
    decode,
    encode,
    error_response,
)
from mcp_legacy.protocol.lifecycle import (
    HANDSHAKE_VERSIONS,
    MODERN_VERSIONS,
    SUPPORTED_VERSIONS,
    ConnectionState,
    unsupported_version_error,
)
from mcp_legacy.security.auth import Authenticator, AuthError, build_authenticator
from mcp_legacy.security.roles import Principal

if TYPE_CHECKING:
    from mcp_legacy.app import App

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 1_000_000
SESSION_TTL_SECONDS = 3600
MAX_SESSIONS = 1000
NAME_HEADER_METHODS = {"tools/call": "name", "resources/read": "uri", "prompts/get": "name"}
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


@dataclass(slots=True)
class Session:
    conn: ConnectionState
    subject: str
    last_seen: float = field(default_factory=time.monotonic)


class ClientDisconnected(Exception):
    pass


def _json(message: dict[str, Any] | list[dict[str, Any]], status: int, headers: dict[str, str] | None = None) -> Response:
    return Response(encode(message), status_code=status, media_type="application/json", headers=headers)


def _rpc_error(status: int, code: int, message: str, request_id: Any = None, headers: dict[str, str] | None = None) -> Response:
    return _json(error_response(request_id, JsonRpcError(code, message)), status, headers)


def decode_header_value(value: str) -> str:
    """Base64-sentinel fra specifikationen: ``=?base64?...?=``."""
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise JsonRpcError(HEADER_MISMATCH, "Header mismatch: invalid Base64 header value") from None
    return value


def _valid_header_chars(value: str) -> bool:
    return all(0x20 <= ord(c) <= 0x7E for c in value)


class HttpTransport:
    def __init__(self, app: App, authenticator: Authenticator | None = None) -> None:
        self.app = app
        self.settings = app.settings
        self.auth = authenticator or build_authenticator(app.settings)
        self.sessions: dict[str, Session] = {}
        self.allowed_origins = {o.rstrip("/") for o in self.settings.allowed_origins}
        routes = [
            Route("/mcp", self.endpoint, methods=["POST", "GET", "DELETE"]),
            Route("/.well-known/oauth-protected-resource", self.resource_metadata, methods=["GET"]),
            Route("/.well-known/oauth-protected-resource/mcp", self.resource_metadata, methods=["GET"]),
            Route("/healthz", self.health, methods=["GET"]),
        ]
        self.asgi = Starlette(routes=routes, lifespan=self._lifespan)

    @contextlib.asynccontextmanager
    async def _lifespan(self, _asgi: Starlette) -> AsyncIterator[None]:
        yield
        await self.app.db.close()

    # Hjælpere -------------------------------------------------------------
    def origin_allowed(self, origin: str | None) -> bool:
        if origin is None:
            return True  # Ikke en browser. DNS-rebinding kræver en browser.
        origin = origin.rstrip("/")
        if origin in self.allowed_origins:
            return True
        if self.allowed_origins:
            return False
        # Uden konfiguration: kun lokale oprindelser.
        try:
            host = urlsplit(origin).hostname
        except ValueError:
            return False
        if host is None:
            return False
        if host in LOOPBACK_HOSTS:
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    async def authenticate(self, request: HttpRequest) -> Principal | Response:
        try:
            return await self.auth.authenticate(request.headers.get("authorization"))
        except AuthError as exc:
            body = error_response(None, JsonRpcError(INVALID_REQUEST, exc.message))
            return _json(body, exc.status, {"WWW-Authenticate": exc.www_authenticate})

    def _session(self, session_id: str, principal: Principal) -> Session | None:
        self._expire_sessions()
        session = self.sessions.get(session_id)
        # En session er bundet til den, der oprettede den. Andre får 404, så
        # en stjålet session-id ikke kan bruges med en andens nøgle.
        if session is None or not secrets.compare_digest(session.subject, principal.subject):
            return None
        session.last_seen = time.monotonic()
        return session

    def _expire_sessions(self) -> None:
        cutoff = time.monotonic() - SESSION_TTL_SECONDS
        for sid in [sid for sid, s in self.sessions.items() if s.last_seen < cutoff]:
            del self.sessions[sid]

    async def _run(self, request: HttpRequest, coro: Any) -> Any:
        """Kør behandlingen, men annullér den, hvis klienten lukker forbindelsen."""
        task = asyncio.ensure_future(coro)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.25)
                if done:
                    return task.result()
                if await request.is_disconnected():
                    task.cancel()
                    raise ClientDisconnected
        except asyncio.CancelledError:
            task.cancel()
            raise

    # Endpoints ------------------------------------------------------------
    async def health(self, request: HttpRequest) -> Response:
        return JSONResponse({"status": "ok"})

    async def resource_metadata(self, request: HttpRequest) -> Response:
        metadata = self.auth.protected_resource_metadata()
        if metadata is None:
            return Response(status_code=404)
        return JSONResponse(metadata)

    async def endpoint(self, request: HttpRequest) -> Response:
        if not self.origin_allowed(request.headers.get("origin")):
            return _rpc_error(403, INVALID_REQUEST, "Forbidden: invalid Origin")
        principal = await self.authenticate(request)
        if isinstance(principal, Response):
            return principal
        if request.method == "POST":
            try:
                return await self.post(request, principal)
            except ClientDisconnected:
                log.info("Klienten afbrød forbindelsen. Forespørgslen er annulleret.")
                return Response(status_code=499)
        if request.method == "DELETE":
            return self.delete(request, principal)
        return Response(status_code=405, headers={"Allow": "POST" if not request.headers.get("mcp-session-id") else "POST, DELETE"})

    def delete(self, request: HttpRequest, principal: Principal) -> Response:
        sid = request.headers.get("mcp-session-id")
        if not sid:
            return Response(status_code=405, headers={"Allow": "POST"})
        if self._session(sid, principal) is None:
            return Response(status_code=404)
        del self.sessions[sid]
        return Response(status_code=204)

    async def post(self, request: HttpRequest, principal: Principal) -> Response:
        content_type = request.headers.get("content-type", "")
        if content_type.split(";")[0].strip().lower() != "application/json":
            return _rpc_error(415, INVALID_REQUEST, "Unsupported Media Type: use application/json")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return _rpc_error(413, INVALID_REQUEST, "Request body too large")
        try:
            message = decode(body)
        except JsonRpcError as exc:
            return _json(error_response(None, exc), 400)

        version_header = request.headers.get("mcp-protocol-version")
        session_id = request.headers.get("mcp-session-id")

        if isinstance(message, Request) and message.method == "initialize":
            return await self.legacy_initialize(request, message, principal)
        if version_header in MODERN_VERSIONS:
            return await self.modern(request, message, principal, version_header)
        if version_header is not None and version_header not in SUPPORTED_VERSIONS:
            return _json(error_response(getattr(message, "id", None), unsupported_version_error(version_header)), 400)
        return await self.legacy(request, message, principal, version_header, session_id)

    # Moderne --------------------------------------------------------------
    def validate_modern_headers(self, request: HttpRequest, message: Request | Notification, version: str) -> None:
        method_header = request.headers.get("mcp-method")
        if method_header is None:
            raise JsonRpcError(HEADER_MISMATCH, "Header mismatch: missing Mcp-Method header", http_status=400)
        if method_header != message.method:
            raise JsonRpcError(HEADER_MISMATCH, f"Header mismatch: Mcp-Method header value '{method_header}' does not match body value '{message.method}'", http_status=400)
        params = message.params or {}
        meta = params.get("_meta") if isinstance(params, dict) else None
        if isinstance(meta, dict):
            body_version = meta.get("io.modelcontextprotocol/protocolVersion")
            if body_version is not None and body_version != version:
                raise JsonRpcError(HEADER_MISMATCH, f"Header mismatch: MCP-Protocol-Version header value '{version}' does not match body value '{body_version}'", http_status=400)
        field_name = NAME_HEADER_METHODS.get(message.method)
        if field_name is not None:
            raw = request.headers.get("mcp-name")
            if raw is None:
                raise JsonRpcError(HEADER_MISMATCH, "Header mismatch: missing Mcp-Name header", http_status=400)
            if not _valid_header_chars(raw):
                raise JsonRpcError(HEADER_MISMATCH, "Header mismatch: Mcp-Name contains invalid characters", http_status=400)
            try:
                name = decode_header_value(raw)
            except JsonRpcError as exc:
                exc.http_status = 400
                raise
            body_value = params.get(field_name) if isinstance(params, dict) else None
            if name != body_value:
                raise JsonRpcError(HEADER_MISMATCH, f"Header mismatch: Mcp-Name header value '{name}' does not match body value '{body_value}'", http_status=400)

    async def modern(self, request: HttpRequest, message: Any, principal: Principal, version: str) -> Response:
        if isinstance(message, Batch):
            return _rpc_error(400, INVALID_REQUEST, "Invalid Request: the body must be a single JSON-RPC message")
        if isinstance(message, RpcResponse):
            return _rpc_error(400, INVALID_REQUEST, "Invalid Request: clients must not send responses")
        if isinstance(message, (Request, Notification)):
            try:
                self.validate_modern_headers(request, message, version)
            except JsonRpcError as exc:
                return _json(error_response(getattr(message, "id", None), exc), exc.http_status or 400)
        # "An Mcp-Session-Id header on a request: ignore it" (moderne). Hver
        # forespørgsel får sin egen tilstandsløse forbindelse.
        conn = ConnectionState(transport="http")
        response, status = await self._run(request, self.app.dispatcher.handle_with_status(message, conn, principal))
        if response is None:
            return Response(status_code=202)
        return _json(response, status)

    # Ældre ----------------------------------------------------------------
    async def legacy_initialize(self, request: HttpRequest, message: Request, principal: Principal) -> Response:
        self._expire_sessions()
        if len(self.sessions) >= MAX_SESSIONS:
            return _rpc_error(503, INVALID_REQUEST, "Too many sessions", message.id)
        sid = secrets.token_urlsafe(24)  # kun synlige ASCII-tegn
        conn = ConnectionState(transport="http", session_id=sid)
        response, _ = await self._run(request, self.app.dispatcher.handle_with_status(message, conn, principal))
        if response is None or "error" in response:
            return _json(response or {}, 200)
        self.sessions[sid] = Session(conn=conn, subject=principal.subject)
        return _json(response, 200, {"MCP-Session-Id": sid})

    async def legacy(
        self, request: HttpRequest, message: Any, principal: Principal, version_header: str | None, session_id: str | None
    ) -> Response:
        request_id = getattr(message, "id", None)
        if not session_id:
            return _rpc_error(400, INVALID_REQUEST, "Bad Request: missing MCP-Session-Id header (send initialize first, "
                              f"or use protocol version {MODERN_VERSIONS[0]} with per-request _meta)", request_id)
        session = self._session(session_id, principal)
        if session is None:
            return _rpc_error(404, INVALID_REQUEST, "Session not found", request_id)
        negotiated = session.conn.legacy_version
        if version_header is not None and version_header != negotiated and version_header in HANDSHAKE_VERSIONS:
            return _rpc_error(400, INVALID_REQUEST, f"Bad Request: MCP-Protocol-Version {version_header} does not match negotiated {negotiated}", request_id)
        if isinstance(message, Batch):
            responses = await self._run(request, self.app.dispatcher.handle(message, session.conn, principal))
            if responses is None:
                return Response(status_code=202)
            return _json(responses, 400 if isinstance(responses, dict) else 200)
        response, _ = await self._run(request, self.app.dispatcher.handle_with_status(message, session.conn, principal))
        if response is None:
            return Response(status_code=202)
        # Ældre klienter tolker 404 som "sessionen er væk", så JSON-RPC-fejl
        # sendes altid med 200 her.
        return _json(response, 200)


def build_asgi(app: App, authenticator: Authenticator | None = None) -> Starlette:
    return HttpTransport(app, authenticator).asgi


def serve(app: App) -> None:
    import uvicorn

    settings = app.settings
    loopback = settings.http_host in LOOPBACK_HOSTS
    if not loopback:
        if settings.auth_mode == "none":
            raise SystemExit("MCP_LEGACY_AUTH_MODE=none er kun tilladt på 127.0.0.1")
        log.warning("Lytter på %s. Specifikationen anbefaler kun localhost ved lokal kørsel.", settings.http_host)
    asgi = build_asgi(app)
    log.info("MCP-endpoint: %s/mcp (auth: %s)", settings.public_url, settings.auth_mode)
    uvicorn.run(asgi, host=settings.http_host, port=settings.http_port, log_level="warning", proxy_headers=False)
