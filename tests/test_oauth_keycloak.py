"""Fase 5 ende til ende: rigtige tokens fra Keycloak (docker compose --profile auth).

Springes over, hvis Keycloak ikke kører. Rollen kommer fra tokenets
``mcp_role``-claim, som Keycloak udfylder fra klientrollerne på
``mcp-legacy-bridge``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import httpx
import pytest

from tests.helpers import MODERN, ROOT
from tests.test_http import _free_port

pytestmark = pytest.mark.db

ISSUER = os.environ.get("OAUTH_ISSUER", "http://127.0.0.1:8180/realms/mcp")


@pytest.fixture(scope="module")
def keycloak_token() -> str:
    secret = os.environ.get("MCP_KEYCLOAK_TEST_SECRET")
    if not secret:
        pytest.skip("MCP_KEYCLOAK_TEST_SECRET er ikke sat")
    try:
        r = httpx.post(f"{ISSUER}/protocol/openid-connect/token", timeout=30,
                       data={"grant_type": "client_credentials", "client_id": "mcp-test", "client_secret": secret})
    except httpx.HTTPError:
        pytest.skip("Keycloak kører ikke (docker compose --profile auth up -d keycloak)")
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def oauth_server(keycloak_token, tmp_path_factory):
    port = _free_port()
    env = dict(os.environ)
    env.update({
        "MCP_LEGACY_AUTH_MODE": "oauth",
        "MCP_LEGACY_HTTP_PORT": str(port),
        "MCP_LEGACY_PUBLIC_URL": f"http://127.0.0.1:{port}",
        # Tokenets audience er den kanoniske URI fra realm-konfigurationen.
        "OAUTH_AUDIENCE": "http://127.0.0.1:8765/mcp",
        "MCP_LEGACY_AUDIT_LOG": str(tmp_path_factory.mktemp("audit") / "a.jsonl"),
        "PYTHONIOENCODING": "utf-8",
    })
    proc = subprocess.Popen([sys.executable, "-m", "mcp_legacy", "http", "--log-level", "WARNING"],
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
    yield url
    proc.terminate()
    proc.wait(timeout=10)


def test_protected_resource_metadata_points_to_keycloak(oauth_server):
    meta = httpx.get(f"{oauth_server}/.well-known/oauth-protected-resource/mcp").json()
    assert meta["authorization_servers"] == [ISSUER]
    assert meta["scopes_supported"] == ["mcp:tools"]
    # Klienten kan finde autorisationsserverens metadata ud fra PRM.
    assert httpx.get(f"{ISSUER}/.well-known/openid-configuration").json()["issuer"] == ISSUER


def test_unauthenticated_request_gets_discovery_challenge(oauth_server):
    r = httpx.post(f"{oauth_server}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "server/discover"},
                   headers={"MCP-Protocol-Version": MODERN, "Mcp-Method": "server/discover"})
    assert r.status_code == 401
    challenge = r.headers["www-authenticate"]
    assert f'resource_metadata="{oauth_server}/.well-known/oauth-protected-resource/mcp"' in challenge
    assert 'scope="mcp:tools"' in challenge


def test_token_from_other_realm_is_rejected(oauth_server):
    # Et token fra master-realm har forkert issuer og audience og skal give 401
    # ("MCP servers MUST NOT accept or transit any other tokens").
    admin_pw = os.environ.get("KEYCLOAK_ADMIN_PASSWORD")
    if not admin_pw:
        pytest.skip("KEYCLOAK_ADMIN_PASSWORD er ikke sat")
    base = ISSUER.rsplit("/realms/", 1)[0]
    r = httpx.post(f"{base}/realms/master/protocol/openid-connect/token",
                   data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": admin_pw})
    assert r.status_code == 200
    foreign = r.json()["access_token"]
    resp = httpx.post(f"{oauth_server}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "server/discover"},
                      headers={"Authorization": f"Bearer {foreign}", "MCP-Protocol-Version": MODERN, "Mcp-Method": "server/discover"})
    assert resp.status_code == 401


async def test_sdk_with_keycloak_token_gets_role_from_token(oauth_server, keycloak_token):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {keycloak_token}"}, timeout=30) as http:
        async with Client(streamable_http_client(f"{oauth_server}/mcp", http_client=http), mode="auto") as client:
            entities = await client.call_tool("list_business_entities", {})
            assert entities.structured_content["role"] == "analyst"  # fra mcp_role i tokenet
            names = {t.name for t in (await client.list_tools()).tools}
            assert "run_sql" in names
            result = await client.call_tool("run_sql", {"sql": "SELECT count(*) AS n FROM fakt_x"})
            assert result.is_error is False and result.structured_content["rows"][0]["n"] > 0
