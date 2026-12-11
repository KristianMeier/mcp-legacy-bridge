"""Autentificering på HTTP: API-nøgler eller OAuth 2.1-adgangstokens.

Rollen kommer altid fra nøglen eller tokenet og aldrig fra klientens egne
oplysninger. På stdio bruges miljøet i stedet (se ``Principal.from_env``).

authorization.md (2026-07-28):
  "MCP servers MUST validate that access tokens were issued specifically for
  them as the intended audience, according to RFC 8707 Section 2."
  "Invalid or expired tokens MUST receive an HTTP 401 response."
  "MCP servers MUST NOT accept or transit any other tokens."
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
import jwt

from mcp_legacy.config import Settings
from mcp_legacy.security.roles import ROLES, Principal, UnknownRoleError, get_role

log = logging.getLogger(__name__)

API_KEY_PREFIX = "mlb_"


class AuthError(Exception):
    """Afvist adgang. ``status`` er 401 (ingen eller ugyldige legitimationsoplysninger) eller 403."""

    def __init__(self, status: int, message: str, www_authenticate: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.www_authenticate = www_authenticate


class Authenticator(Protocol):
    mode: str

    async def authenticate(self, authorization: str | None) -> Principal: ...

    def protected_resource_metadata(self) -> dict[str, Any] | None: ...


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


# API-nøgler ------------------------------------------------------------------

def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create_api_key(path: Path, subject: str, role: str) -> str:
    """Opret en nøgle, gem kun dens SHA-256 og returnér nøglen (vises én gang)."""
    get_role(role)  # validér
    key = API_KEY_PREFIX + secrets.token_urlsafe(32)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"keys": []}
    data["keys"].append({"subject": subject, "role": role, "sha256": hash_key(key), "created": int(time.time())})
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return key


def ensure_demo_keys(keys_file: Path, out: Path) -> bool:
    """Én nøgle pr. rolle til læringssiden. Returnerer False, hvis de allerede virker.

    ``keys_file`` (serverens) får kun hashværdier. ``out`` (klientens) får selve
    nøglerne. Passer de to filer ikke sammen, laves demonøglerne om.
    """
    stored = json.loads(keys_file.read_text(encoding="utf-8"))["keys"] if keys_file.exists() else []
    if out.exists():
        known = {(k["role"], k["sha256"]) for k in stored}
        current = json.loads(out.read_text(encoding="utf-8"))
        if set(current) == set(ROLES) and all((role, hash_key(key)) in known for role, key in current.items()):
            return False
    subjects = {f"demo-{role}" for role in ROLES}
    keep = [k for k in stored if k["subject"] not in subjects]
    keys_file.write_text(json.dumps({"keys": keep}), encoding="utf-8")
    created = {role: create_api_key(keys_file, f"demo-{role}", role) for role in ROLES}
    out.touch(mode=0o600)
    out.write_text(json.dumps(created), encoding="utf-8")
    return True


class ApiKeyAuthenticator:
    """Nøgler i ``api_keys.json`` (gitignoreret). Filen indeholder kun hashværdier."""

    mode = "apikey"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._mtime: float | None = None
        self._keys: list[dict[str, Any]] = []

    def _load(self) -> list[dict[str, Any]]:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return []
        if mtime != self._mtime:
            self._keys = json.loads(self.path.read_text(encoding="utf-8")).get("keys", [])
            self._mtime = mtime
        return self._keys

    def _challenge(self, error: str | None = None) -> str:
        return 'Bearer realm="mcp-legacy-bridge"' + (f', error="{error}"' if error else "")

    async def authenticate(self, authorization: str | None) -> Principal:
        key = _bearer(authorization)
        if key is None:
            raise AuthError(401, "Mangler API-nøgle (Authorization: Bearer ...)", self._challenge())
        digest = hash_key(key)
        match = None
        for entry in self._load():
            # Konstant tid pr. sammenligning, og vi gennemløber alle nøgler.
            if hmac.compare_digest(entry.get("sha256", ""), digest):
                match = entry
        if match is None:
            raise AuthError(401, "Ugyldig API-nøgle", self._challenge("invalid_token"))
        try:
            role = get_role(match["role"])
        except (KeyError, UnknownRoleError):
            raise AuthError(403, "Nøglen har ingen gyldig rolle", self._challenge("insufficient_scope")) from None
        return Principal(subject=f"apikey:{match['subject']}", role=role)

    def protected_resource_metadata(self) -> dict[str, Any] | None:
        return None


# OAuth 2.1 ---------------------------------------------------------------------

@dataclass(slots=True)
class OAuthConfig:
    issuer: str
    jwks_url: str
    audience: str  # MCP-serverens kanoniske URI (RFC 8707)
    resource_metadata_url: str
    role_claim: str = "mcp_role"
    required_scope: str = "mcp:tools"


class OAuthAuthenticator:
    """Validerer JWT-adgangstokens fra en OAuth 2.1-autorisationsserver (Keycloak)."""

    mode = "oauth"
    ALGORITHMS = ["RS256", "ES256", "PS256"]

    def __init__(self, config: OAuthConfig, http: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._http = http
        self._jwks: dict[str, Any] = {}
        self._jwks_fetched = 0.0

    def _challenge(self, error: str | None = None, description: str | None = None) -> str:
        parts = [f'resource_metadata="{self.config.resource_metadata_url}"', f'scope="{self.config.required_scope}"']
        if error:
            parts.insert(0, f'error="{error}"')
        if description:
            parts.append(f'error_description="{description}"')
        return "Bearer " + ", ".join(parts)

    async def _key_for(self, kid: str | None) -> Any:
        # Hent JWKS igen, hvis nøglen er ukendt (nøglerotation), højst hvert 30. sekund.
        if kid not in self._jwks and time.monotonic() - self._jwks_fetched > 30:
            client = self._http or httpx.AsyncClient(timeout=5)
            try:
                resp = await client.get(self.config.jwks_url)
                resp.raise_for_status()
                keys = resp.json().get("keys", [])
            finally:
                if self._http is None:
                    await client.aclose()
            self._jwks = {k.get("kid"): jwt.PyJWK(k).key for k in keys if k.get("use", "sig") == "sig"}
            self._jwks_fetched = time.monotonic()
        key = self._jwks.get(kid)
        if key is None:
            raise AuthError(401, "Tokenet er signeret med en ukendt nøgle", self._challenge("invalid_token"))
        return key

    async def authenticate(self, authorization: str | None) -> Principal:
        token = _bearer(authorization)
        if token is None:
            raise AuthError(401, "Mangler adgangstoken", self._challenge())
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError(401, "Ugyldigt token", self._challenge("invalid_token")) from None
        if header.get("alg") not in self.ALGORITHMS:
            raise AuthError(401, "Tokenets algoritme er ikke tilladt", self._challenge("invalid_token"))
        try:
            key = await self._key_for(header.get("kid"))
        except httpx.HTTPError:
            log.exception("Kunne ikke hente JWKS")
            raise AuthError(401, "Tokenet kunne ikke valideres", self._challenge("invalid_token")) from None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=self.ALGORITHMS,
                audience=self.config.audience,  # RFC 8707: tokenet skal være udstedt til denne server
                issuer=self.config.issuer,
                options={"require": ["exp", "iat", "aud", "iss", "sub"]},
                leeway=30,
            )
        except jwt.ExpiredSignatureError:
            raise AuthError(401, "Tokenet er udløbet", self._challenge("invalid_token", "token expired")) from None
        except jwt.InvalidAudienceError:
            raise AuthError(401, "Tokenet er ikke udstedt til denne server", self._challenge("invalid_token", "wrong audience")) from None
        except jwt.PyJWTError as exc:
            raise AuthError(401, f"Ugyldigt token: {exc.__class__.__name__}", self._challenge("invalid_token")) from None

        scopes = set(str(claims.get("scope", "")).split())
        if self.config.required_scope not in scopes:
            raise AuthError(403, "Tokenet mangler det nødvendige scope", self._challenge("insufficient_scope"))
        role_value = claims.get(self.config.role_claim)
        if isinstance(role_value, list):
            role_value = role_value[0] if len(role_value) == 1 else None
        try:
            role = get_role(str(role_value)) if role_value else None
        except UnknownRoleError:
            role = None
        if role is None:
            raise AuthError(403, "Tokenet har ingen gyldig rolle", self._challenge("insufficient_scope"))
        return Principal(subject=f"oauth:{claims['sub']}", role=role)

    def protected_resource_metadata(self) -> dict[str, Any]:
        """RFC 9728. authorization.md: "MCP servers MUST implement OAuth 2.0
        Protected Resource Metadata"."""
        return {
            "resource": self.config.audience,
            "authorization_servers": [self.config.issuer],
            "scopes_supported": [self.config.required_scope],
            "bearer_methods_supported": ["header"],
            "resource_name": "mcp-legacy-bridge (ORDRE2004)",
        }


class NoAuthenticator:
    """Kun til lokale tests: rollen kommer fra miljøet. Nægter at køre på andet end loopback."""

    mode = "none"

    async def authenticate(self, authorization: str | None) -> Principal:
        principal = Principal.from_env()
        return Principal(subject=f"local:{principal.role.name}", role=principal.role)

    def protected_resource_metadata(self) -> dict[str, Any] | None:
        return None


def build_authenticator(settings: Settings) -> Authenticator:
    if settings.auth_mode == "apikey":
        return ApiKeyAuthenticator(settings.api_keys_file)
    if settings.auth_mode == "oauth":
        missing = [n for n, v in {"OAUTH_ISSUER": settings.oauth_issuer, "OAUTH_JWKS_URL": settings.oauth_jwks_url,
                                  "OAUTH_AUDIENCE": settings.oauth_audience}.items() if not v]
        if missing:
            raise SystemExit(f"OAuth kræver {', '.join(missing)}")
        return OAuthAuthenticator(OAuthConfig(
            issuer=settings.oauth_issuer,  # type: ignore[arg-type]
            jwks_url=settings.oauth_jwks_url,  # type: ignore[arg-type]
            audience=settings.oauth_audience,  # type: ignore[arg-type]
            resource_metadata_url=f"{settings.public_url}/.well-known/oauth-protected-resource/mcp",
            role_claim=settings.oauth_role_claim,
        ))
    if settings.auth_mode == "none":
        return NoAuthenticator()
    raise SystemExit(f"Ukendt MCP_LEGACY_AUTH_MODE: {settings.auth_mode}")
