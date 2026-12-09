"""Rå protokoltests over stdio. Hvert svar valideres mod den officielle schema.json."""

from __future__ import annotations

import pytest

from tests.helpers import LEGACY, MODERN, RawStdioServer, assert_valid, modern_request


@pytest.fixture
def server():
    with RawStdioServer() as s:
        yield s


# --- Moderne generation (2026-07-28) -------------------------------------------


def test_discover(server):
    resp = server.request(modern_request(1, "server/discover"))
    assert_valid(MODERN, "DiscoverResultResponse", resp)
    result = resp["result"]
    assert MODERN in result["supportedVersions"] and LEGACY in result["supportedVersions"]
    assert result["resultType"] == "complete"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "mcp-legacy-bridge"


def test_modern_tools_list_and_call(server):
    resp = server.request(modern_request(1, "tools/list"))
    assert_valid(MODERN, "ListToolsResultResponse", resp)
    assert "echo" in [t["name"] for t in resp["result"]["tools"]]
    assert resp["result"]["cacheScope"] == "private"  # afhænger af rollen

    resp = server.request(modern_request(2, "tools/call", {"name": "echo", "arguments": {"message": "hej"}}))
    assert_valid(MODERN, "CallToolResultResponse", resp)
    assert resp["result"]["isError"] is False
    assert resp["result"]["structuredContent"]["message"] == "hej"


def test_modern_resources(server):
    resp = server.request(modern_request(1, "resources/list"))
    assert_valid(MODERN, "ListResourcesResultResponse", resp)
    uri = resp["result"]["resources"][0]["uri"]
    resp = server.request(modern_request(2, "resources/read", {"uri": uri}))
    assert_valid(MODERN, "ReadResourceResultResponse", resp)
    assert resp["result"]["contents"][0]["text"]


def test_unsupported_version(server):
    resp = server.request(modern_request(1, "tools/list", version="1900-01-01"))
    assert_valid(MODERN, "UnsupportedProtocolVersionError", resp)
    assert resp["error"]["code"] == -32022
    assert resp["error"]["data"]["requested"] == "1900-01-01"
    assert MODERN in resp["error"]["data"]["supported"]


def test_missing_client_capabilities(server):
    req = modern_request(1, "tools/list")
    del req["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
    resp = server.request(req)
    assert_valid(MODERN, "JSONRPCErrorResponse", resp)
    assert resp["error"]["code"] == -32602


def test_request_without_meta_and_without_initialize(server):
    resp = server.request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert resp["error"]["code"] == -32602


def test_ping_removed_in_modern(server):
    resp = server.request(modern_request(1, "ping"))
    assert resp["error"]["code"] == -32601


def test_unknown_method(server):
    resp = server.request(modern_request(1, "does/not/exist"))
    assert_valid(MODERN, "JSONRPCErrorResponse", resp)
    assert resp["error"]["code"] == -32601


def test_unknown_tool_is_protocol_error(server):
    resp = server.request(modern_request(1, "tools/call", {"name": "nope", "arguments": {}}))
    assert resp["error"]["code"] == -32602


def test_invalid_tool_arguments_is_tool_error(server):
    # schema.ts: "Invalid tool arguments are instead reported as tool execution errors"
    resp = server.request(modern_request(1, "tools/call", {"name": "echo", "arguments": {"message": 42}}))
    assert_valid(MODERN, "CallToolResultResponse", resp)
    assert resp["result"]["isError"] is True


def test_resource_not_found_uses_32602(server):
    resp = server.request(modern_request(1, "resources/read", {"uri": "legacy://findes/ikke"}))
    assert resp["error"]["code"] == -32602
    assert resp["error"]["data"] == {"uri": "legacy://findes/ikke"}


def test_invalid_cursor(server):
    resp = server.request(modern_request(1, "tools/list", {"cursor": "ikke-en-cursor"}))
    assert resp["error"]["code"] == -32602


# --- JSON-RPC-fejl -----------------------------------------------------------------


def test_parse_error(server):
    server.send_raw("{ikke json")
    resp = server.recv()
    assert_valid(MODERN, "JSONRPCErrorResponse", resp)
    assert resp["error"]["code"] == -32700
    assert "id" not in resp


def test_invalid_request_null_id(server):
    resp = server.request({"jsonrpc": "2.0", "id": None, "method": "tools/list"})
    assert resp["error"]["code"] == -32600


def test_notification_gets_no_response(server):
    server.send({"jsonrpc": "2.0", "method": "notifications/ukendt"})
    server.expect_silence()
    # Serveren svarer stadig bagefter
    assert server.request(modern_request(1, "server/discover"))["id"] == 1


def test_batch_rejected_outside_2025_03_26(server):
    server.initialize(LEGACY)
    server.send([{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
    resp = server.recv()
    assert isinstance(resp, dict) and resp["error"]["code"] == -32600


def test_batch_allowed_in_2025_03_26():
    with RawStdioServer() as server:
        init = server.initialize("2025-03-26")
        assert init["result"]["protocolVersion"] == "2025-03-26"
        server.send(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                {"jsonrpc": "2.0", "method": "notifications/ukendt"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "findes/ikke"},
            ]
        )
        resp = server.recv()
        assert isinstance(resp, list)
        by_id = {r["id"]: r for r in resp}
        assert set(by_id) == {1, 2, 3}  # notifikationen giver intet svar
        assert by_id[1]["result"] == {}
        assert "tools" in by_id[2]["result"]
        assert by_id[3]["error"]["code"] == -32601


# --- Ældre generation (initialize-handshake) -------------------------------------


def test_initialize_negotiation(server):
    resp = server.initialize(LEGACY)
    assert_valid(LEGACY, "JSONRPCResultResponse", resp)
    assert_valid(LEGACY, "InitializeResult", resp["result"])
    assert resp["result"]["protocolVersion"] == LEGACY
    assert "tools" in resp["result"]["capabilities"]


def test_initialize_unknown_version_counter_offers_latest(server):
    resp = server.initialize("2099-01-01")
    assert resp["result"]["protocolVersion"] == LEGACY


def test_initialize_twice_is_rejected(server):
    server.initialize(LEGACY)
    resp = server.request({"jsonrpc": "2.0", "id": 9, "method": "initialize", "params": {"protocolVersion": LEGACY, "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}})
    assert resp["error"]["code"] == -32600


def test_legacy_ping_and_tools(server):
    # ping er tilladt før initialize i den ældre generation
    assert server.request({"jsonrpc": "2.0", "id": 1, "method": "ping"})["result"] == {}
    server.initialize(LEGACY)
    resp = server.request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert_valid(LEGACY, "ListToolsResult", resp["result"])
    assert "resultType" not in resp["result"]  # kun i 2026-07-28
    resp = server.request({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo", "arguments": {"message": "x"}}})
    assert_valid(LEGACY, "CallToolResult", resp["result"])
    assert resp["result"]["structuredContent"]["protocolVersion"] == LEGACY


def test_modern_request_on_legacy_connection_is_served_statelessly(server):
    server.initialize(LEGACY)
    resp = server.request(modern_request(1, "tools/call", {"name": "echo", "arguments": {"message": "x"}}))
    assert resp["result"]["structuredContent"]["protocolVersion"] == MODERN


# --- Livscyklus -------------------------------------------------------------------


def test_cancellation_suppresses_response(server):
    server.send(modern_request("slow", "tools/call", {"name": "sleep", "arguments": {"seconds": 3}}))
    server.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "slow", "reason": "test"}})
    # cancellation: serveren "MUST NOT send further messages for that request"
    resp = server.request(modern_request("after", "server/discover"))
    assert resp["id"] == "after"
    server.expect_silence(timeout=3.5)


def test_requests_run_concurrently(server):
    # Varm serveren op først, så opstartstiden ikke tæller med i tidsgrænsen.
    server.request(modern_request("warmup", "server/discover"))
    server.send(modern_request("slow", "tools/call", {"name": "sleep", "arguments": {"seconds": 2}}))
    fast = server.request(modern_request("fast", "server/discover"), timeout=1.5)
    assert fast["id"] == "fast"
    assert server.recv(timeout=5)["id"] == "slow"


def test_exits_when_stdin_closes():
    server = RawStdioServer()
    server.request(modern_request(1, "server/discover"))
    assert server.close() == 0


def test_stdout_contains_only_mcp_messages():
    server = RawStdioServer()
    server.send(modern_request(1, "server/discover"))
    server.send_raw("{forkert")
    server.close()
    # Alt på stdout er allerede læst som JSON af RawStdioServer.recv; her
    # tjekker vi, at der ikke kom andet end de to svar.
    lines = []
    while True:
        try:
            lines.append(server.recv(timeout=2))
        except EOFError:
            break
    assert len(lines) == 2
