"""Værktøjer. Fase 1 indeholder kun fejlsøgningsværktøjer til protokoltests."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp_legacy.protocol.lifecycle import RequestContext
from mcp_legacy.server.registry import Registry, ToolOutput, ToolSpec


async def _echo(args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
    payload = {"message": args["message"], "role": ctx.principal.role.name, "protocolVersion": ctx.protocol_version}
    return ToolOutput(text=json.dumps(payload, ensure_ascii=False), structured=payload)


async def _sleep(args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
    await asyncio.sleep(args["seconds"])
    return ToolOutput(text=f"Sov i {args['seconds']} sekunder")


def register_debug_tools(registry: Registry) -> None:
    registry.add_tool(
        ToolSpec(
            name="sleep",
            title="Vent",
            description="Venter et antal sekunder. Kun til test af annullering.",
            input_schema={
                "type": "object",
                "properties": {"seconds": {"type": "number", "minimum": 0, "maximum": 10}},
                "required": ["seconds"],
                "additionalProperties": False,
            },
            handler=_sleep,
            always_visible=True,
        )
    )
    registry.add_tool(
        ToolSpec(
            name="echo",
            title="Ekko",
            description="Returnerer beskeden uændret sammen med rollen og protokolversionen. Kun til fejlsøgning.",
            input_schema={
                "type": "object",
                "properties": {"message": {"type": "string", "description": "Teksten, der skal sendes tilbage"}},
                "required": ["message"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "role": {"type": "string"},
                    "protocolVersion": {"type": "string"},
                },
                "required": ["message", "role", "protocolVersion"],
            },
            handler=_echo,
            always_visible=True,
        )
    )
