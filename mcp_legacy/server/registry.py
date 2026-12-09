"""Register over tools, resources og prompts samt handlere for list/call/read/get.

Handlerne returnerer "kerne"-resultater. ``lifecycle.finalize_result`` tilføjer
bagefter de felter, der afhænger af protokolgenerationen (resultType, ttlMs,
cacheScope og _meta).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from mcp_legacy.protocol.jsonrpc import INVALID_PARAMS, JsonRpcError
from mcp_legacy.protocol.lifecycle import RequestContext
from mcp_legacy.security.audit import AuditLog

log = logging.getLogger(__name__)


class ToolError(Exception):
    """En fejl, modellen skal se og kunne rette. Bliver til ``isError: true``.

    tools.md (2026-07-28): "Any errors that originate from the tool SHOULD be
    reported inside the result object, with isError set to true, not as an
    MCP protocol-level error response. Otherwise, the LLM would not be able to
    see that an error occurred and self-correct."
    """

    def __init__(self, message: str, *, sql: str | None = None, denied: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.sql = sql
        self.denied = denied


@dataclass(slots=True)
class ToolOutput:
    text: str
    structured: Any = None
    # Til revisionsloggen
    sql: str | None = None
    row_count: int | None = None


ToolHandler = Callable[[dict[str, Any], RequestContext], Awaitable[ToolOutput]]


@dataclass(slots=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    output_schema: dict[str, Any] | None = None
    read_only: bool = True
    # None: alle roller. Ellers afgøres adgangen af rollens tool-liste.
    always_visible: bool = False
    _validator: Draft202012Validator | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        Draft202012Validator.check_schema(self.input_schema)
        self._validator = Draft202012Validator(self.input_schema)

    def visible_to(self, ctx: RequestContext) -> bool:
        return self.always_visible or ctx.principal.role.can_use_tool(self.name)

    def definition(self, protocol_version: str) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        }
        if self.output_schema is not None:
            d["outputSchema"] = self.output_schema
        if protocol_version == "2025-03-26":
            # title og outputSchema kom først i 2025-06-18.
            d.pop("title")
            d.pop("outputSchema", None)
        return d

    def validation_errors(self, arguments: dict[str, Any]) -> list[str]:
        assert self._validator is not None
        errors = sorted(self._validator.iter_errors(arguments), key=lambda e: list(e.absolute_path))
        out = []
        for err in errors:
            path = "/".join(str(p) for p in err.absolute_path)
            out.append(f"{path}: {err.message}" if path else err.message)
        return out


ResourceReader = Callable[[RequestContext], Awaitable[str]]


@dataclass(slots=True)
class ResourceSpec:
    uri: str
    name: str
    title: str
    description: str
    mime_type: str
    reader: ResourceReader
    required_entity: str | None = None  # skjules for roller uden adgang til begrebet

    def visible_to(self, ctx: RequestContext) -> bool:
        return self.required_entity is None or ctx.principal.role.can_see_entity(self.required_entity)

    def definition(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "mimeType": self.mime_type,
        }


@dataclass(slots=True)
class PromptArgument:
    name: str
    description: str
    required: bool = True


PromptRenderer = Callable[[dict[str, str], RequestContext], list[dict[str, Any]]]


@dataclass(slots=True)
class PromptSpec:
    name: str
    title: str
    description: str
    arguments: list[PromptArgument]
    render: PromptRenderer

    def definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "arguments": [
                {"name": a.name, "description": a.description, "required": a.required} for a in self.arguments
            ],
        }


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset}).encode()).decode()


def _decode_cursor(cursor: Any) -> int:
    """pagination.md: invalid cursor SHOULD give -32602 (Invalid params)."""
    if cursor is None:
        return 0
    try:
        obj = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        offset = obj["o"]
        if not isinstance(offset, int) or offset < 0:
            raise ValueError
        return offset
    except (AttributeError, ValueError, KeyError, TypeError, binascii.Error, UnicodeDecodeError):
        raise JsonRpcError(INVALID_PARAMS, "Invalid params: invalid cursor") from None


def _paginate(items: list[dict[str, Any]], params: dict[str, Any] | None, key: str, page_size: int) -> dict[str, Any]:
    offset = _decode_cursor((params or {}).get("cursor"))
    page = items[offset : offset + page_size]
    result: dict[str, Any] = {key: page}
    if offset + page_size < len(items):
        result["nextCursor"] = _encode_cursor(offset + page_size)
    return result


class Registry:
    def __init__(self, audit: AuditLog | None = None, page_size: int = 50) -> None:
        self.tools: dict[str, ToolSpec] = {}
        self.resources: dict[str, ResourceSpec] = {}
        self.prompts: dict[str, PromptSpec] = {}
        self.audit = audit
        self.page_size = page_size

    # Registrering -----------------------------------------------------
    def add_tool(self, spec: ToolSpec) -> None:
        if spec.name in self.tools:
            raise ValueError(f"Værktøjet {spec.name} er allerede registreret")
        self.tools[spec.name] = spec

    def add_resource(self, spec: ResourceSpec) -> None:
        self.resources[spec.uri] = spec

    def add_prompt(self, spec: PromptSpec) -> None:
        self.prompts[spec.name] = spec

    # Tools --------------------------------------------------------------
    async def list_tools(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        # Deterministisk rækkefølge (tools.md: "SHOULD return tools ... in a deterministic order").
        items = [t.definition(ctx.protocol_version) for t in sorted(self.tools.values(), key=lambda t: t.name) if t.visible_to(ctx)]
        return _paginate(items, params, "tools", self.page_size)

    async def call_tool(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        params = params or {}
        name = params.get("name")
        if not isinstance(name, str):
            raise JsonRpcError(INVALID_PARAMS, "Invalid params: tools/call requires a string name")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            # Opfylder ikke CallToolRequest-skemaet, så det er en protokolfejl.
            raise JsonRpcError(INVALID_PARAMS, "Invalid params: arguments must be an object")

        spec = self.tools.get(name)
        if spec is None or not spec.visible_to(ctx):
            # Værktøjer, rollen ikke må bruge, findes ikke for den. Vi afslører
            # ikke, at de eksisterer, men logger forsøget.
            self._audit(ctx, name, arguments, outcome="denied" if spec else "unknown_tool")
            raise JsonRpcError(INVALID_PARAMS, f"Unknown tool: {name}")

        errors = spec.validation_errors(arguments)
        if errors:
            # schema.ts: "Invalid tool arguments are instead reported as tool
            # execution errors, with isError set to true".
            self._audit(ctx, name, arguments, outcome="invalid_arguments", error="; ".join(errors))
            return _error_result("Ugyldige argumenter: " + "; ".join(errors))

        started = time.perf_counter()
        try:
            out = await spec.handler(arguments, ctx)
        except ToolError as exc:
            self._audit(
                ctx, name, arguments,
                outcome="denied" if exc.denied else "tool_error",
                sql=exc.sql, error=exc.message, duration_ms=_ms(started),
            )
            return _error_result(exc.message)
        except Exception:
            # Ingen interne detaljer til klienten. Detaljerne går til stderr.
            log.exception("Uventet fejl i værktøjet %s", name)
            self._audit(ctx, name, arguments, outcome="internal_error", duration_ms=_ms(started))
            return _error_result("Der opstod en intern fejl i værktøjet. Prøv igen, eller forenkl forespørgslen.")

        self._audit(ctx, name, arguments, outcome="ok", sql=out.sql, row_count=out.row_count, duration_ms=_ms(started))
        result: dict[str, Any] = {"content": [{"type": "text", "text": out.text}], "isError": False}
        if out.structured is not None and ctx.protocol_version != "2025-03-26":
            # tools.md: "a tool that returns structured content SHOULD also
            # return the serialized JSON in a TextContent block" for bagudkompatibilitet.
            result["structuredContent"] = out.structured
        return result

    def _audit(self, ctx: RequestContext, tool: str, arguments: dict[str, Any], **fields: Any) -> None:
        if self.audit is not None:
            self.audit.record(ctx=ctx, tool=tool, arguments=arguments, **fields)

    # Resources ----------------------------------------------------------
    async def list_resources(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        items = [r.definition() for r in sorted(self.resources.values(), key=lambda r: r.uri) if r.visible_to(ctx)]
        return _paginate(items, params, "resources", self.page_size)

    async def list_resource_templates(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        return _paginate([], params, "resourceTemplates", self.page_size)

    async def read_resource(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        uri = (params or {}).get("uri")
        if not isinstance(uri, str):
            raise JsonRpcError(INVALID_PARAMS, "Invalid params: resources/read requires a string uri")
        spec = self.resources.get(uri)
        if spec is None or not spec.visible_to(ctx):
            # resources.md (2026-07-28): ikke fundet giver -32602, og servere
            # "MUST NOT" sende et tomt contents-array. -32002 er den ældre kode,
            # som moderne servere ikke må sende ("MUST NOT emit -32002").
            raise JsonRpcError(INVALID_PARAMS, "Resource not found", {"uri": uri})
        text = await spec.reader(ctx)
        return {"contents": [{"uri": spec.uri, "mimeType": spec.mime_type, "text": text}]}

    # Prompts ------------------------------------------------------------
    async def list_prompts(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        items = [p.definition() for p in sorted(self.prompts.values(), key=lambda p: p.name)]
        return _paginate(items, params, "prompts", self.page_size)

    async def get_prompt(self, params: dict[str, Any] | None, ctx: RequestContext) -> dict[str, Any]:
        params = params or {}
        name = params.get("name")
        spec = self.prompts.get(name) if isinstance(name, str) else None
        if spec is None:
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: unknown prompt: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict) or not all(isinstance(v, str) for v in args.values()):
            raise JsonRpcError(INVALID_PARAMS, "Invalid params: prompt arguments must be strings")
        missing = [a.name for a in spec.arguments if a.required and a.name not in args]
        if missing:
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: missing required arguments: {', '.join(missing)}")
        return {"description": spec.description, "messages": spec.render(args, ctx)}


def _error_result(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
