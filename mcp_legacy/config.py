"""Indstillinger fra miljøet og en valgfri ``.env``-fil.

Hemmeligheder (databaseadgangskode, API-nøgler, OAuth-klienthemmeligheder)
kommer kun herfra og står aldrig i koden. Se ``.env.example``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env-læser. Variabler, der allerede er sat i miljøet, vinder."""
    path = path or PROJECT_ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "ja", "on"}


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


@dataclass(slots=True)
class Settings:
    database_url: str | None = None
    audit_log_path: str = str(PROJECT_ROOT / "audit" / "audit.jsonl")
    debug_tools: bool = False
    default_limit: int = 50
    max_rows: int = 200
    statement_timeout_ms: int = 5000
    # HTTP
    http_host: str = "127.0.0.1"
    http_port: int = 8765
    public_url: str = "http://127.0.0.1:8765"
    allowed_origins: list[str] = field(default_factory=list)
    auth_mode: str = "apikey"  # "apikey", "oauth" eller "none" (kun til lokale tests)
    api_keys_file: str = str(PROJECT_ROOT / "api_keys.json")
    oauth_issuer: str | None = None
    oauth_jwks_url: str | None = None
    oauth_audience: str | None = None
    oauth_role_claim: str = "mcp_role"

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        port = _int("MCP_LEGACY_HTTP_PORT", 8765)
        host = os.environ.get("MCP_LEGACY_HTTP_HOST", "127.0.0.1")
        origins = [o.strip() for o in os.environ.get("MCP_LEGACY_ALLOWED_ORIGINS", "").split(",") if o.strip()]
        return cls(
            database_url=os.environ.get("DATABASE_URL") or None,
            audit_log_path=os.environ.get("MCP_LEGACY_AUDIT_LOG", str(PROJECT_ROOT / "audit" / "audit.jsonl")),
            debug_tools=_bool("MCP_LEGACY_DEBUG_TOOLS"),
            default_limit=_int("MCP_LEGACY_DEFAULT_LIMIT", 50),
            max_rows=_int("MCP_LEGACY_MAX_ROWS", 200),
            statement_timeout_ms=_int("MCP_LEGACY_STATEMENT_TIMEOUT_MS", 5000),
            http_host=host,
            http_port=port,
            public_url=os.environ.get("MCP_LEGACY_PUBLIC_URL", f"http://{host}:{port}").rstrip("/"),
            allowed_origins=origins,
            auth_mode=os.environ.get("MCP_LEGACY_AUTH_MODE", "apikey"),
            api_keys_file=os.environ.get("MCP_LEGACY_API_KEYS_FILE", str(PROJECT_ROOT / "api_keys.json")),
            oauth_issuer=os.environ.get("OAUTH_ISSUER") or None,
            oauth_jwks_url=os.environ.get("OAUTH_JWKS_URL") or None,
            oauth_audience=os.environ.get("OAUTH_AUDIENCE") or None,
            oauth_role_claim=os.environ.get("OAUTH_ROLE_CLAIM", "mcp_role"),
        )
