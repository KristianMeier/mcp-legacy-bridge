"""Resources: dokumentation, der kan læses direkte af klienten."""

from __future__ import annotations

from mcp_legacy import __version__
from mcp_legacy.protocol.lifecycle import RequestContext, SUPPORTED_VERSIONS
from mcp_legacy.server.registry import Registry, ResourceSpec


async def _about(ctx: RequestContext) -> str:
    return (
        "# mcp-legacy-bridge\n\n"
        f"Version {__version__}. Protokolversioner: {', '.join(SUPPORTED_VERSIONS)}.\n\n"
        f"Du er forbundet som rollen **{ctx.principal.role.name}** via {ctx.transport}, "
        f"protokolversion {ctx.protocol_version}.\n"
    )


def register_resources(registry: Registry) -> None:
    registry.add_resource(
        ResourceSpec(
            uri="legacy://server/om",
            name="om-serveren",
            title="Om serveren",
            description="Kort beskrivelse af serveren, protokolversioner og din rolle.",
            mime_type="text/markdown",
            reader=_about,
        )
    )
