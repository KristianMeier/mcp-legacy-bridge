"""Det officielle MCP Python SDK som klient mod serveren over stdio.

Fase 1 er færdig, når SDK'et kan forbinde og kalde ekko-værktøjet. Vi tester
alle tre måder, SDK'et kan forbinde på:

- ``auto``: prober med server/discover og bliver moderne (2026-07-28)
- ``legacy``: initialize-handshake (2025-11-25)
- ``2026-07-28``: moderne uden probe
"""

from __future__ import annotations

import sys

import pytest
from mcp import Client, StdioServerParameters

from tests.helpers import LEGACY, MODERN, ROOT, server_env


def params(role: str = "analyst") -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_legacy", "stdio", "--log-level", "WARNING"],
        env=server_env(role),
        cwd=str(ROOT),
    )


@pytest.mark.parametrize(
    "mode,expected_version",
    [("auto", MODERN), ("legacy", LEGACY), (MODERN, MODERN)],
)
async def test_sdk_connects_and_calls_echo(mode, expected_version):
    async with Client(params(), mode=mode) as client:
        assert client.protocol_version == expected_version
        if mode != MODERN:
            # Med en fast version springer SDK'et proben over og kender ikke serverInfo.
            assert client.server_info is not None and client.server_info.name == "mcp-legacy-bridge"

        tools = await client.list_tools()
        names = {t.name for t in tools.tools}
        assert "echo" in names

        result = await client.call_tool("echo", {"message": "hej fra SDK'et"})
        assert result.is_error is False
        assert result.structured_content == {
            "message": "hej fra SDK'et",
            "role": "analyst",
            "protocolVersion": expected_version,
        }
        assert "hej fra SDK'et" in result.content[0].text


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_sdk_reads_resource(mode):
    async with Client(params(), mode=mode) as client:
        resources = await client.list_resources()
        uris = [str(r.uri) for r in resources.resources]
        assert "legacy://server/om" in uris
        read = await client.read_resource("legacy://server/om")
        assert "mcp-legacy-bridge" in read.contents[0].text


async def test_sdk_tool_error_is_visible_to_model():
    async with Client(params(), mode="auto") as client:
        result = await client.call_tool("echo", {})
        assert result.is_error is True
        assert "message" in result.content[0].text


async def test_sdk_legacy_ping():
    async with Client(params(), mode="legacy") as client:
        await client.send_ping()
