"""Fase 5: streamable HTTP med sessioner og auth. Rollen kommer fra nøglen eller tokenet."""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from mcp_legacy.config import Settings
from mcp_legacy.security.auth import AuthError, OAuthAuthenticator, OAuthConfig, create_api_key
from tests.helpers import LEGACY, MODERN, ROOT, assert_valid, modern_meta

pytestmark = pytest.mark.db

BASE = "http://127.0.0.1:8765"


@pytest.fixture(scope="module")
def keys(tmp_path_factory) -> tuple[Path, dict[str, str]]:
    path = tmp_path_factory.mktemp("keys") / "api_keys.json"
    issued = {role: create_api_key(path, f"{role}-bruger", role) for role in ("support", "finance", "analyst")}
    return path, issued


@pytest.fixture(scope="module")
async def http_app(database_url, keys, tmp_path_factory):
    from mcp_legacy.app import build_app
    from mcp_legacy.protocol.transport_http import HttpTransport

    settings = Settings.from_env()
    settings.database_url = database_url
    settings.auth_mode = "apikey"
    settings.api_keys_file = str(keys[0])
    settings.allowed_origins = []
    settings.audit_log_path = str(tmp_path_factory.mktemp("audit") / "audit.jsonl")
    app = build_app(settings)
    transport = HttpTransport(app)
    yield transport
    await app.db.close()


@pytest.fixture
async def client(http_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=http_app.asgi), base_url=BASE) as c:
        yield c


def headers(key: str | None, method: str | None = None, name: str | None = None, version: str | None = MODERN, **extra: str) -> dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    if version:
        h["MCP-Protocol-Version"] = version
    if method:
        h["Mcp-Method"] = method
    if name is not None:
        h["Mcp-Name"] = name
    h.update(extra)
    return h


def modern_body(method: str, params: dict | None = None, rid: int | str = 1) -> dict:
    p = dict(params or {})
    p["_meta"] = modern_meta()
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": p}


async def modern(client, key, method, params=None, name=None, **kw):
    return await client.post("/mcp", json=modern_body(method, params), headers=headers(key, method, name, **kw))


# Auth og Origin ------------------------------------------------------------------

async def test_missing_key_is_401_with_challenge(client):
    r = await client.post("/mcp", json=modern_body("server/discover"), headers=headers(None, "server/discover"))
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")


async def test_invalid_key_is_401(client):
    r = await modern(client, "mlb_forkert", "server/discover")
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]


@pytest.mark.parametrize("origin", ["http://evil.example", "http://127.0.0.1.evil.example", "null"])
async def test_foreign_origin_is_403(client, keys, origin):
    r = await modern(client, keys[1]["support"], "server/discover", Origin=origin)
    assert r.status_code == 403
    assert "id" not in r.json()  # "a JSON-RPC error response that has no id"


@pytest.mark.parametrize("origin", ["http://localhost:6274", "http://127.0.0.1:3000"])
async def test_local_origin_is_allowed(client, keys, origin):
    r = await modern(client, keys[1]["support"], "server/discover", Origin=origin)
    assert r.status_code == 200


async def test_role_comes_from_key(client, keys):
    for role, key in keys[1].items():
        r = await modern(client, key, "tools/call", {"name": "list_business_entities", "arguments": {}}, name="list_business_entities")
        assert r.status_code == 200
        assert r.json()["result"]["structuredContent"]["role"] == role
        tools = (await modern(client, key, "tools/list")).json()["result"]["tools"]
        assert ("run_sql" in {t["name"] for t in tools}) is (role == "analyst")


async def test_audit_records_http_subject(client, keys, http_app):
    await modern(client, keys[1]["finance"], "tools/call", {"name": "describe_entity", "arguments": {"name": "faktura"}}, name="describe_entity")
    entry = http_app.app.audit.recent[-1]
    assert entry["subject"] == "apikey:finance-bruger" and entry["role"] == "finance" and entry["transport"] == "http"


# Moderne (2026-07-28) --------------------------------------------------------------

async def test_modern_discover_and_schema(client, keys):
    r = await modern(client, keys[1]["support"], "server/discover")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["result"]["resultType"] == "complete"
    assert_valid(MODERN, "DiscoverResult", body["result"])
    assert "mcp-session-id" not in r.headers  # ingen sessioner i den moderne generation


async def test_modern_tool_call_answers_headline_question(client, keys):
    from tests.test_business import TOP5_ARGS

    r = await modern(client, keys[1]["support"], "tools/call", {"name": "query_entity", "arguments": TOP5_ARGS}, name="query_entity")
    assert r.status_code == 200
    rows = r.json()["result"]["structuredContent"]["rows"]
    assert [row["kundenummer"] for row in rows] == [16568, 14279, 14950, 10814, 17192]


async def test_modern_resource_read_with_base64_name(client, keys):
    uri = "legacy://koder"
    encoded = "=?base64?" + base64.b64encode(uri.encode()).decode() + "?="
    r = await modern(client, keys[1]["support"], "resources/read", {"uri": uri}, name=encoded)
    assert r.status_code == 200, r.text
    assert "På hold" in r.json()["result"]["contents"][0]["text"]


@pytest.mark.parametrize(
    ("case", "kwargs"),
    [
        ("missing Mcp-Method", {"method": None}),
        ("wrong Mcp-Method", {"method": "tools/list"}),
        ("missing Mcp-Name", {"name": None}),
        ("wrong Mcp-Name", {"name": "run_sql"}),
        ("invalid base64", {"name": "=?base64?***?="}),
        ("version mismatch", {"version": "2026-07-28", "meta_version": "2025-11-25"}),
    ],
)
async def test_modern_header_validation(client, keys, case, kwargs):
    body = modern_body("tools/call", {"name": "list_business_entities", "arguments": {}})
    if "meta_version" in kwargs:
        body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] = kwargs["meta_version"]
    h = headers(keys[1]["support"], kwargs.get("method", "tools/call"), kwargs.get("name", "list_business_entities"))
    r = await client.post("/mcp", json=body, headers=h)
    assert r.status_code == 400, case
    assert r.json()["error"]["code"] == -32020


async def test_unsupported_version_is_400_with_supported_list(client, keys):
    r = await client.post("/mcp", json=modern_body("server/discover"), headers=headers(keys[1]["support"], "server/discover", version="2099-01-01"))
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == -32022 and MODERN in err["data"]["supported"]


async def test_missing_client_capabilities_is_400(client, keys):
    body = modern_body("server/discover")
    del body["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
    r = await client.post("/mcp", json=body, headers=headers(keys[1]["support"], "server/discover"))
    assert r.status_code == 400 and r.json()["error"]["code"] == -32602


async def test_unknown_method_is_404(client, keys):
    r = await modern(client, keys[1]["support"], "foo/bar")
    assert r.status_code == 404 and r.json()["error"]["code"] == -32601


async def test_modern_rejects_batch(client, keys):
    body = [modern_body("server/discover", rid=1), modern_body("tools/list", rid=2)]
    r = await client.post("/mcp", json=body, headers=headers(keys[1]["support"], "server/discover"))
    assert r.status_code == 400


async def test_modern_notification_is_202(client, keys):
    body = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1, "_meta": modern_meta()}}
    r = await client.post("/mcp", json=body, headers=headers(keys[1]["support"], "notifications/cancelled"))
    assert r.status_code == 202 and r.content == b""


@pytest.mark.parametrize("method", ["GET", "DELETE"])
async def test_modern_get_and_delete_are_405(client, keys, method):
    r = await client.request(method, "/mcp", headers=headers(keys[1]["support"]))
    assert r.status_code == 405


async def test_wrong_content_type_and_parse_error(client, keys):
    h = headers(keys[1]["support"], "server/discover")
    r = await client.post("/mcp", content=b"{}", headers={**h, "Content-Type": "text/plain"})
    assert r.status_code == 415
    r = await client.post("/mcp", content=b"{not json", headers=h)
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700


# Ældre (2025-11-25 og 2025-03-26) med sessioner ---------------------------------------

async def legacy_init(client, key, version=LEGACY):
    body = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
    r = await client.post("/mcp", json=body, headers=headers(key, version=None))
    assert r.status_code == 200, r.text
    sid = r.headers["mcp-session-id"]
    assert sid and all(0x21 <= ord(c) <= 0x7E for c in sid)
    r2 = await client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                           headers=headers(key, version=version, **{"MCP-Session-Id": sid}))
    assert r2.status_code == 202
    return sid, r.json()["result"]


async def test_legacy_session_lifecycle(client, keys):
    key = keys[1]["support"]
    sid, init = await legacy_init(client, key)
    assert init["protocolVersion"] == LEGACY
    h = headers(key, version=LEGACY, **{"MCP-Session-Id": sid})
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=h)
    assert r.status_code == 200 and "query_entity" in {t["name"] for t in r.json()["result"]["tools"]}
    assert "resultType" not in r.json()["result"]
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "ping"}, headers=h)
    assert r.json()["result"] == {}
    assert (await client.get("/mcp", headers=h)).status_code == 405  # ingen standalone SSE
    assert (await client.delete("/mcp", headers=h)).status_code == 204
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, headers=h)
    assert r.status_code == 404


async def test_legacy_request_without_session_is_400(client, keys):
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          headers=headers(keys[1]["support"], version=LEGACY))
    assert r.status_code == 400


async def test_legacy_unknown_session_is_404(client, keys):
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          headers=headers(keys[1]["support"], version=LEGACY, **{"MCP-Session-Id": "findes-ikke"}))
    assert r.status_code == 404


async def test_session_is_bound_to_its_owner(client, keys):
    sid, _ = await legacy_init(client, keys[1]["support"])
    # En anden nøgle kan ikke overtage sessionen, heller ikke en med flere rettigheder.
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          headers=headers(keys[1]["analyst"], version=LEGACY, **{"MCP-Session-Id": sid}))
    assert r.status_code == 404
    assert (await client.delete("/mcp", headers=headers(keys[1]["analyst"], **{"MCP-Session-Id": sid}))).status_code == 404


async def test_legacy_version_header_must_match_session(client, keys):
    key = keys[1]["support"]
    sid, _ = await legacy_init(client, key)
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          headers=headers(key, version="2025-06-18", **{"MCP-Session-Id": sid}))
    assert r.status_code == 400


async def test_legacy_2025_03_26_batch(client, keys):
    key = keys[1]["support"]
    sid, init = await legacy_init(client, key, version="2025-03-26")
    assert init["protocolVersion"] == "2025-03-26"
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}]
    # Uden MCP-Protocol-Version-header (den fandtes ikke i 2025-03-26).
    r = await client.post("/mcp", json=batch, headers=headers(key, version=None, **{"MCP-Session-Id": sid}))
    assert r.status_code == 200
    assert sorted(m["id"] for m in r.json()) == [1, 2]


# OAuth 2.1 -------------------------------------------------------------------------------

AUDIENCE = "http://127.0.0.1:8765/mcp"
ISSUER = "http://127.0.0.1:8180/realms/mcp"


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def oauth(signing_key):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
    jwks = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk]}))
    config = OAuthConfig(issuer=ISSUER, jwks_url=f"{ISSUER}/certs", audience=AUDIENCE,
                         resource_metadata_url="http://127.0.0.1:8765/.well-known/oauth-protected-resource/mcp")
    return OAuthAuthenticator(config, http=httpx.AsyncClient(transport=jwks))


def token(signing_key, **overrides) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "u-123", "iat": now, "exp": now + 300,
              "scope": "openid mcp:tools", "mcp_role": "finance"}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "k1"})


async def test_oauth_valid_token_gives_role(oauth, signing_key):
    p = await oauth.authenticate(f"Bearer {token(signing_key)}")
    assert p.role.name == "finance" and p.subject == "oauth:u-123"


@pytest.mark.parametrize(
    ("overrides", "status", "fragment"),
    [
        ({"aud": "http://andet-api/"}, 401, "wrong audience"),  # RFC 8707: ingen videresendte tokens
        ({"iss": "http://falsk-idp/"}, 401, "invalid_token"),
        ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}, 401, "token expired"),
        ({"scope": "openid"}, 403, "insufficient_scope"),
        ({"mcp_role": None}, 403, "insufficient_scope"),
        ({"mcp_role": "admin"}, 403, "insufficient_scope"),
    ],
)
async def test_oauth_rejections(oauth, signing_key, overrides, status, fragment):
    with pytest.raises(AuthError) as exc:
        await oauth.authenticate(f"Bearer {token(signing_key, **overrides)}")
    assert exc.value.status == status
    assert fragment in exc.value.www_authenticate
    assert 'resource_metadata="http://127.0.0.1:8765/.well-known/oauth-protected-resource/mcp"' in exc.value.www_authenticate


async def test_oauth_rejects_unsigned_and_foreign_keys(oauth):
    unsigned = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "mcp_role": "analyst"}, None, algorithm="none")
    with pytest.raises(AuthError) as exc:
        await oauth.authenticate(f"Bearer {unsigned}")
    assert exc.value.status == 401
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(AuthError):
        await oauth.authenticate(f"Bearer {token(other)}")


async def test_protected_resource_metadata(database_url, oauth):
    from mcp_legacy.app import build_app
    from mcp_legacy.protocol.transport_http import HttpTransport

    settings = Settings.from_env()
    settings.database_url = database_url
    transport = HttpTransport(build_app(settings), authenticator=oauth)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=transport.asgi), base_url=BASE) as c:
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            meta = (await c.get(path)).json()
            assert meta["resource"] == AUDIENCE and meta["authorization_servers"] == [ISSUER]
        r = await c.post("/mcp", json=modern_body("server/discover"), headers=headers(None, "server/discover"))
        assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]
    await transport.app.db.close()


# Det officielle SDK over en rigtig HTTP-server ------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def http_server(keys, tmp_path_factory):
    port = _free_port()
    env = dict(os.environ)
    env.update({
        "MCP_LEGACY_AUTH_MODE": "apikey",
        "MCP_LEGACY_API_KEYS_FILE": str(keys[0]),
        "MCP_LEGACY_AUDIT_LOG": str(tmp_path_factory.mktemp("audit") / "a.jsonl"),
        "MCP_LEGACY_DEBUG_TOOLS": "0",
        "PYTHONIOENCODING": "utf-8",
    })
    proc = subprocess.Popen([sys.executable, "-m", "mcp_legacy", "http", "--port", str(port), "--log-level", "WARNING"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{url}/healthz", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail(proc.stderr.read().decode(errors="replace"))
    yield f"{url}/mcp"
    proc.terminate()
    proc.wait(timeout=10)


@pytest.mark.parametrize(("mode", "expected"), [("auto", MODERN), ("legacy", LEGACY)])
async def test_sdk_over_http(http_server, keys, mode, expected):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from tests.test_business import TOP5_ARGS

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {keys[1]['support']}"}, timeout=30) as http:
        async with Client(streamable_http_client(http_server, http_client=http), mode=mode) as client:
            assert client.protocol_version == expected
            names = {t.name for t in (await client.list_tools()).tools}
            assert "query_entity" in names and "run_sql" not in names
            result = await client.call_tool("query_entity", TOP5_ARGS)
            assert result.is_error is False
            assert [r["kundenummer"] for r in result.structured_content["rows"]] == [16568, 14279, 14950, 10814, 17192]


async def test_sdk_over_http_without_key_fails(http_server):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(timeout=10) as http:
        with pytest.raises(Exception):
            async with Client(streamable_http_client(http_server, http_client=http), mode=MODERN) as client:
                await client.list_tools()
