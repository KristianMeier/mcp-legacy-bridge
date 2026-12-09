"""Livscyklus, versionsforhandling og capabilities for begge MCP-generationer.

Serveren er "dual-era" i specifikationens forstand (basic/versioning, 2026-07-28):

    "A server that wishes to support both legacy clients (which expect an
    `initialize` handshake) and modern clients (which use per-request
    metadata) MAY implement both behaviors."

    "A request carrying modern per-request `_meta` is served statelessly
    according to this revision."
    "An `initialize` request selects legacy semantics, scoped to the stdio
    process (stdio) or the session (HTTP)."

Moderne (2026-07-28): ingen handshake. Hver forespørgsel bærer version,
klientinfo og capabilities i ``params._meta``. ``server/discover`` er
obligatorisk, ``ping`` er fjernet.

Ældre (2025-03-26, 2025-06-18, 2025-11-25): ``initialize`` med
versionsforhandling, derefter ``notifications/initialized``. ``ping`` er
tilladt når som helst.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from mcp_legacy import __version__
from mcp_legacy.protocol.jsonrpc import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    UNSUPPORTED_PROTOCOL_VERSION,
    JsonRpcError,
)
from mcp_legacy.security.roles import Principal

MODERN_VERSIONS: tuple[str, ...] = ("2026-07-28",)
# Nyeste først: ved forhandling svarer vi med den nyeste, vi understøtter.
HANDSHAKE_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS: tuple[str, ...] = MODERN_VERSIONS + HANDSHAKE_VERSIONS
LATEST_HANDSHAKE_VERSION = HANDSHAKE_VERSIONS[0]
# 2025-03-26 er den eneste understøttede version, der tillader JSON-RPC-batch.
# 2025-06-18 fjernede dem ("Remove support for JSON-RPC batching").
BATCH_VERSIONS: frozenset[str] = frozenset({"2025-03-26"})

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_LOG_LEVEL = "io.modelcontextprotocol/logLevel"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

SERVER_INFO: dict[str, Any] = {
    "name": "mcp-legacy-bridge",
    "title": "Legacy ordre- og kundesystem",
    "version": __version__,
    "description": "Sikker læseadgang til et ordre- og kundesystem fra 2004 via et semantisk lag.",
}

INSTRUCTIONS = (
    "Serveren giver læseadgang til et gammelt ordre- og kundesystem. Start med "
    "list_business_entities og describe_entity for at se forretningsbegreber og "
    "statuskoder. Brug query_entity til strukturerede opslag. Brug explain_business_rule, "
    "når du er i tvivl om, hvad en kode eller regel betyder. Beløb er i danske kroner."
)

Era = Literal["modern", "legacy"]


def server_capabilities() -> dict[str, Any]:
    """Serverens capabilities. Ens for alle forbindelser.

    tools.md (2026-07-28): servere, der erklærer en capability, "MUST return
    the same set to any connection". Lister og ressourcer er statiske, så vi
    lover ingen listChanged- eller subscribe-notifikationer.
    """
    return {
        "tools": {"listChanged": False},
        "resources": {"subscribe": False, "listChanged": False},
        "prompts": {"listChanged": False},
    }


@dataclass(slots=True)
class ConnectionState:
    """Tilstand for én stdio-proces eller én HTTP-session.

    Kun den ældre generation har tilstand. Moderne forespørgsler læser
    aldrig herfra: "Servers MUST NOT infer capabilities from prior requests."
    """

    transport: Literal["stdio", "http"]
    legacy_version: str | None = None
    legacy_initialized: bool = False
    legacy_client_info: dict[str, Any] | None = None
    legacy_client_capabilities: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None

    @property
    def batch_allowed(self) -> bool:
        return self.legacy_version in BATCH_VERSIONS


@dataclass(slots=True)
class RequestContext:
    """Alt, en metodehandler skal vide om den aktuelle forespørgsel."""

    era: Era
    protocol_version: str
    principal: Principal
    transport: Literal["stdio", "http"]
    request_id: Any = None
    client_info: dict[str, Any] | None = None
    client_capabilities: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


def unsupported_version_error(requested: Any) -> JsonRpcError:
    """schema.ts: UnsupportedProtocolVersionError, HTTP-status 400."""
    return JsonRpcError(
        UNSUPPORTED_PROTOCOL_VERSION,
        "Unsupported protocol version",
        {"supported": list(SUPPORTED_VERSIONS), "requested": requested if isinstance(requested, str) else str(requested)},
        http_status=400,
    )


def modern_meta(params: dict[str, Any] | None) -> dict[str, Any] | None:
    """Returnér ``_meta``, hvis forespørgslen er moderne, ellers ``None``.

    En forespørgsel er moderne, når den bærer protokolversionen i ``_meta``.
    """
    if not isinstance(params, dict):
        return None
    meta = params.get("_meta")
    if isinstance(meta, dict) and META_PROTOCOL_VERSION in meta:
        return meta
    return None


def modern_context(meta: dict[str, Any], principal: Principal, transport: Literal["stdio", "http"]) -> RequestContext:
    """Validér de påkrævede ``_meta``-felter for en moderne forespørgsel.

    basic/versioning og schema.ts (RequestMetaObject):
      - protocolVersion: "Required." Ukendt version giver UnsupportedProtocolVersionError.
      - clientCapabilities: "Required."
      - Mangler et påkrævet felt: "the server MUST reject it with JSON-RPC
        error code -32602 (Invalid params). On HTTP, the response status MUST
        be 400 Bad Request."
    """
    version = meta.get(META_PROTOCOL_VERSION)
    if not isinstance(version, str):
        raise JsonRpcError(INVALID_PARAMS, f"Invalid params: _meta['{META_PROTOCOL_VERSION}'] must be a string", http_status=400)
    if version not in MODERN_VERSIONS:
        raise unsupported_version_error(version)

    caps = meta.get(META_CLIENT_CAPABILITIES)
    if not isinstance(caps, dict):
        raise JsonRpcError(
            INVALID_PARAMS,
            f"Invalid params: missing required _meta field '{META_CLIENT_CAPABILITIES}'",
            http_status=400,
        )
    client_info = meta.get(META_CLIENT_INFO)
    return RequestContext(
        era="modern",
        protocol_version=version,
        principal=principal,
        transport=transport,
        client_info=client_info if isinstance(client_info, dict) else None,
        client_capabilities=caps,
        meta=meta,
    )


def missing_meta_error() -> JsonRpcError:
    """Forespørgsel uden moderne ``_meta`` og uden forudgående ``initialize``."""
    return JsonRpcError(
        INVALID_PARAMS,
        f"Invalid params: missing required _meta field '{META_PROTOCOL_VERSION}'. "
        "Send per-request _meta (2026-07-28) or call initialize first (2025-11-25 and earlier).",
        {"supported": list(SUPPORTED_VERSIONS)},
        http_status=400,
    )


def handle_initialize(conn: ConnectionState, params: dict[str, Any] | None) -> dict[str, Any]:
    """Den ældre handshake (2025-11-25, basic/lifecycle):

        "If the server supports the requested protocol version, it MUST
        respond with the same version. Otherwise, the server MUST respond with
        another protocol version it supports. This SHOULD be the latest
        version supported by the server."
    """
    if conn.legacy_version is not None:
        raise JsonRpcError(INVALID_REQUEST, "Invalid Request: connection is already initialized")
    if not isinstance(params, dict) or not isinstance(params.get("protocolVersion"), str):
        raise JsonRpcError(INVALID_PARAMS, "Invalid params: initialize requires protocolVersion")

    requested = params["protocolVersion"]
    version = requested if requested in HANDSHAKE_VERSIONS else LATEST_HANDSHAKE_VERSION
    conn.legacy_version = version
    caps = params.get("capabilities")
    conn.legacy_client_capabilities = caps if isinstance(caps, dict) else {}
    info = params.get("clientInfo")
    conn.legacy_client_info = info if isinstance(info, dict) else None

    server_info = dict(SERVER_INFO)
    if version == "2025-03-26":
        # Implementation havde kun name og version i 2025-03-26.
        server_info = {"name": SERVER_INFO["name"], "version": SERVER_INFO["version"]}
    return {
        "protocolVersion": version,
        "capabilities": server_capabilities(),
        "serverInfo": server_info,
        "instructions": INSTRUCTIONS,
    }


def discover_result() -> dict[str, Any]:
    """server/discover (2026-07-28): "Servers MUST implement it."

    ``supportedVersions`` lister også de ældre versioner. SDK'ernes probe
    behandler en liste uden moderne versioner som en ældre server, men vores
    liste indeholder 2026-07-28, så moderne klienter bliver moderne.
    """
    return {
        "supportedVersions": list(SUPPORTED_VERSIONS),
        "capabilities": server_capabilities(),
        "instructions": INSTRUCTIONS,
    }


# Metoder, hvis resultat er et CacheableResult i 2026-07-28 (ttlMs og cacheScope er påkrævet).
# Værdierne er serverens egne valg. tools/list og resources/list afhænger af
# rollen i tokenet, så de må kun caches inden for samme autorisation ("private").
CACHE_HINTS: dict[str, tuple[int, str]] = {
    "server/discover": (3_600_000, "public"),
    "tools/list": (300_000, "private"),
    "resources/list": (300_000, "private"),
    "resources/templates/list": (300_000, "private"),
    "prompts/list": (600_000, "public"),
    "resources/read": (60_000, "private"),
}

# Felter, der kun findes i 2026-07-28. De fjernes fra svar til ældre klienter.
_MODERN_ONLY_RESULT_KEYS = ("resultType", "ttlMs", "cacheScope")


def finalize_result(method: str, result: dict[str, Any], ctx: RequestContext) -> dict[str, Any]:
    """Tilpas et resultat til den generation, forespørgslen kom fra."""
    out = dict(result)
    if ctx.era == "modern":
        # schema.ts: "Servers implementing this protocol version MUST include this field."
        out.setdefault("resultType", "complete")
        if method in CACHE_HINTS:
            ttl, scope = CACHE_HINTS[method]
            out.setdefault("ttlMs", ttl)
            out.setdefault("cacheScope", scope)
        meta = dict(out.get("_meta") or {})
        # ResultMetaObject: "Servers SHOULD include this field on every response".
        meta.setdefault(META_SERVER_INFO, SERVER_INFO)
        out["_meta"] = meta
    else:
        for key in _MODERN_ONLY_RESULT_KEYS:
            out.pop(key, None)
    return out
