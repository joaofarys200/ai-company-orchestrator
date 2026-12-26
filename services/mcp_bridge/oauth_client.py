"""OAuth 2.0 PKCE Discovery (RFC 8414 / RFC 9728 / RFC 7591) & Token Exchange for MCP.

Invoked strictly by Rust `McpOAuthState` after Rust has validated the MCP origin via
`validate_mcp_http_url` (SSRF + HTTPS enforcement). Never logs tokens or client secrets.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

_CURATED_OAUTH_FALLBACKS: dict[str, dict[str, str]] = {
    "github": {
        "authorization_endpoint": "https://github.com/login/oauth/authorize",
        "token_endpoint": "https://github.com/login/oauth/access_token",
        "scopes": "repo read:org read:user",
    },
    "google_workspace": {
        "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_endpoint": "https://oauth2.googleapis.com/token",
        "scopes": "https://www.googleapis.com/auth/drive.readonly https://www.googleapis.com/auth/calendar.readonly",
    },
    "figma": {
        "authorization_endpoint": "https://www.figma.com/oauth",
        "token_endpoint": "https://api.figma.com/v1/oauth/token",
        "scopes": "file_read",
    },
    "notion": {
        "authorization_endpoint": "https://api.notion.com/v1/oauth/authorize",
        "token_endpoint": "https://api.notion.com/v1/oauth/token",
        "scopes": "",
    },
    "canva": {
        "authorization_endpoint": "https://www.canva.com/api/oauth/authorize",
        "token_endpoint": "https://api.canva.com/rest/v1/oauth/token",
        "scopes": "design:content:read design:meta:read design:content:write asset:read",
    },
}


def _origin_of(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


async def _fetch_json_if_ok(client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        resp = await client.get(url, headers={"Accept": "application/json"})
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                return data
    except Exception:
        return None
    return None


async def discover_oauth_metadata(
    *,
    mcp_url: str,
    connector_id: str = "",
    preset_id: str | None = None,
    redirect_uri: str = "",
    client_name: str = "JARVIS OS Desktop",
    client_id: str | None = None,
    scopes: str | None = None,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Discovers OAuth 2.0 endpoints via RFC 9728 -> RFC 8414 -> optional RFC 7591 DCR."""
    origin = _origin_of(mcp_url)
    timeout = httpx.Timeout(max(3.0, min(float(timeout_seconds), 25.0)))

    auth_endpoint = ""
    token_endpoint = ""
    registration_endpoint = ""
    discovered_scopes = ""
    registered_client_id = (client_id or "").strip() or None
    registered_client_secret = None
    discovery_source = "none"

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        # 1. RFC 9728 Protected Resource Metadata -> points to Authorization Server(s)
        auth_server_origins: list[str] = []
        prm = await _fetch_json_if_ok(
            client, f"{origin}/.well-known/oauth-protected-resource"
        )
        if prm:
            servers = prm.get("authorization_servers")
            if isinstance(servers, list):
                for s in servers:
                    if isinstance(s, str) and s.startswith("https://"):
                        auth_server_origins.append(s.rstrip("/"))
            scopes_supported = prm.get("scopes_supported")
            if isinstance(scopes_supported, list) and scopes_supported:
                discovered_scopes = " ".join(
                    str(s).strip() for s in scopes_supported if str(s).strip()
                )

        if origin not in auth_server_origins:
            auth_server_origins.append(origin)

        # 2. RFC 8414 Authorization Server Metadata (or OIDC discovery fallback)
        as_meta: dict[str, Any] | None = None
        for base in auth_server_origins:
            for suffix in (
                "/.well-known/oauth-authorization-server",
                "/.well-known/openid-configuration",
            ):
                candidate = await _fetch_json_if_ok(client, f"{base}{suffix}")
                if candidate and candidate.get("authorization_endpoint") and candidate.get("token_endpoint"):
                    as_meta = candidate
                    discovery_source = "rfc8414"
                    break
            if as_meta:
                break

        if as_meta:
            auth_endpoint = str(as_meta.get("authorization_endpoint") or "").strip()
            token_endpoint = str(as_meta.get("token_endpoint") or "").strip()
            registration_endpoint = str(as_meta.get("registration_endpoint") or "").strip()
            if not discovered_scopes and isinstance(as_meta.get("scopes_supported"), list):
                discovered_scopes = " ".join(
                    str(s).strip() for s in as_meta["scopes_supported"][:10] if str(s).strip()
                )

        # 3. Curated fallback for known presets when server does not publish well-known metadata
        lookup_key = (preset_id or connector_id or "").strip().lower()
        if (not auth_endpoint or not token_endpoint) and lookup_key in _CURATED_OAUTH_FALLBACKS:
            fb = _CURATED_OAUTH_FALLBACKS[lookup_key]
            auth_endpoint = auth_endpoint or fb["authorization_endpoint"]
            token_endpoint = token_endpoint or fb["token_endpoint"]
            discovered_scopes = discovered_scopes or fb.get("scopes", "")
            discovery_source = "curated_preset"

        # 4. RFC 7591 Dynamic Client Registration (public PKCE native client) if no client_id supplied
        if (
            not registered_client_id
            and registration_endpoint.startswith("https://")
            and redirect_uri.startswith("http://127.0.0.1:")
        ):
            try:
                dcr_body = {
                    "client_name": client_name,
                    "redirect_uris": [redirect_uri],
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": "none",
                }
                dcr_resp = await client.post(
                    registration_endpoint,
                    json=dcr_body,
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                )
                if dcr_resp.status_code in (200, 201):
                    dcr_data = dcr_resp.json()
                    if isinstance(dcr_data, dict) and dcr_data.get("client_id"):
                        registered_client_id = str(dcr_data["client_id"]).strip()
                        if dcr_data.get("client_secret"):
                            registered_client_secret = str(dcr_data["client_secret"]).strip()
            except Exception:
                pass

    return {
        "authorization_endpoint": auth_endpoint,
        "token_endpoint": token_endpoint,
        "registration_endpoint": registration_endpoint or None,
        "client_id": registered_client_id,
        "client_secret": registered_client_secret,
        "scopes": (scopes or "").strip() or discovered_scopes or None,
        "discovery_source": discovery_source,
    }


async def exchange_oauth_code(
    *,
    token_endpoint: str,
    code: str,
    redirect_uri: str,
    client_id: str,
    code_verifier: str,
    client_secret: str | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Exchanges an OAuth 2.0 authorization code + PKCE verifier for an access token."""
    form_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }
    if client_secret and client_secret.strip():
        form_data["client_secret"] = client_secret.strip()

    timeout = httpx.Timeout(max(3.0, min(float(timeout_seconds), 30.0)))
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        resp = await client.post(
            token_endpoint,
            data=form_data,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"OAuth token endpoint respondeu HTTP {resp.status_code}: {resp.text[:220]}"
            )
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Resposta do endpoint OAuth não é um objeto JSON.")
        if payload.get("error"):
            err_msg = payload.get("error_description") or payload.get("error")
            raise RuntimeError(f"Erro OAuth no endpoint de token: {err_msg}")
        return {
            "access_token": str(payload.get("access_token") or "").strip(),
            "refresh_token": str(payload.get("refresh_token") or "").strip() or None,
            "token_type": str(payload.get("token_type") or "Bearer"),
            "expires_in": payload.get("expires_in"),
            "scope": payload.get("scope"),
        }
