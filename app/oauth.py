"""GitLab OAuth — dynamic client registration (RFC 7591) with PKCE."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlencode

import httpx

from .config import Settings
from .token_store import (
    get_gitlab_refresh_token,
    get_gitlab_token,
    load_oauth_client,
    persistence_mode,
    save_oauth_client,
    set_gitlab_token,
)

logger = logging.getLogger(__name__)

PENDING_TTL_SECONDS = 600
_pending: dict[str, dict[str, Any]] = {}


@dataclass
class OAuthMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str
    scopes_supported: list[str]


@dataclass
class AuthorizationResult:
    access_token: str
    refresh_token: Optional[str]
    expires_in: Optional[int]
    token_type: str
    scope: str
    persisted: bool = False


class GitLabOAuthError(Exception):
    pass


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return verifier, challenge


def _cleanup_pending() -> None:
    now = time.time()
    expired = [
        state
        for state, payload in _pending.items()
        if now - payload["created_at"] > PENDING_TTL_SECONDS
    ]
    for state in expired:
        _pending.pop(state, None)


async def fetch_oauth_metadata(base_url: str, timeout: float) -> OAuthMetadata:
    url = f"{base_url.rstrip('/')}/.well-known/oauth-authorization-server"
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.get(url)
        response.raise_for_status()
        data = response.json()

    registration_endpoint = data.get("registration_endpoint")
    if not registration_endpoint:
        raise GitLabOAuthError(
            "GitLab instance does not expose registration_endpoint. "
            "OAuth Dynamic Client Registration may be disabled."
        )

    return OAuthMetadata(
        issuer=data["issuer"],
        authorization_endpoint=data["authorization_endpoint"],
        token_endpoint=data["token_endpoint"],
        registration_endpoint=registration_endpoint,
        scopes_supported=data.get("scopes_supported", []),
    )


async def register_client(
    metadata: OAuthMetadata,
    *,
    client_name: str,
    redirect_uri: str,
    timeout: float,
) -> dict[str, Any]:
    """POST /oauth/register to get a client_id for this redirect URI."""
    payload = {
        "client_name": client_name,
        "redirect_uris": [redirect_uri],
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            metadata.registration_endpoint,
            json=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )

    if response.status_code >= 400:
        raise GitLabOAuthError(
            f"Dynamic client registration failed ({response.status_code}): {response.text}"
        )

    registration = response.json()
    registration["redirect_uri"] = redirect_uri
    save_oauth_client(registration)
    return registration


async def ensure_client_registration(
    settings: Settings,
    metadata: OAuthMetadata,
) -> dict[str, Any]:
    existing = load_oauth_client()
    if existing.get("client_id"):
        redirect_uri = existing.get("redirect_uri") or settings.oauth_redirect_uri
        if redirect_uri == settings.oauth_redirect_uri:
            existing["redirect_uri"] = redirect_uri
            return existing
    return await register_client(
        metadata,
        client_name=settings.oauth_client_name,
        redirect_uri=settings.oauth_redirect_uri,
        timeout=settings.request_timeout,
    )


async def start_authorization(settings: Settings) -> str:
    """Build the GitLab authorize URL — user opens this in a browser."""
    _cleanup_pending()
    metadata = await fetch_oauth_metadata(settings.gitlab_base_url, settings.request_timeout)
    registration = await ensure_client_registration(settings, metadata)

    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = _pkce_pair()
    _pending[state] = {
        "code_verifier": code_verifier,
        "client_id": registration["client_id"],
        "created_at": time.time(),
    }

    params = {
        "client_id": registration["client_id"],
        "redirect_uri": settings.oauth_redirect_uri,
        "response_type": "code",
        "state": state,
        "scope": settings.oauth_scope,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{metadata.authorization_endpoint}?{urlencode(params)}"


def _registration_from_settings(settings: Settings) -> dict[str, Any]:
    registration = load_oauth_client()
    if settings.oauth_client_id:
        registration["client_id"] = settings.oauth_client_id
    if settings.oauth_client_secret:
        registration["client_secret"] = settings.oauth_client_secret
    return registration


async def _exchange_token(
    settings: Settings,
    metadata: OAuthMetadata,
    token_payload: dict[str, str],
) -> AuthorizationResult:
    registration = _registration_from_settings(settings)
    client_id = registration.get("client_id")
    if not client_id:
        raise GitLabOAuthError("OAuth client_id is not configured.")

    payload = {"client_id": client_id, **token_payload}
    client_secret = registration.get("client_secret")
    if client_secret:
        payload["client_secret"] = client_secret

    async with httpx.AsyncClient(timeout=settings.request_timeout) as client:
        response = await client.post(
            metadata.token_endpoint,
            data=payload,
            headers={"Accept": "application/json"},
        )

    if response.status_code >= 400:
        raise GitLabOAuthError(
            f"Token exchange failed ({response.status_code}): {response.text}"
        )

    data = response.json()
    access_token = data["access_token"]
    set_gitlab_token(access_token)

    registration.update(
        {
            "access_token": access_token,
            "refresh_token": data.get("refresh_token") or registration.get("refresh_token"),
            "expires_in": data.get("expires_in"),
            "scope": data.get("scope", settings.oauth_scope),
            "token_type": data.get("token_type", "Bearer"),
            "obtained_at": int(time.time()),
            "redirect_uri": settings.oauth_redirect_uri,
        }
    )
    persisted = save_oauth_client(registration)

    return AuthorizationResult(
        access_token=access_token,
        refresh_token=registration.get("refresh_token"),
        expires_in=data.get("expires_in"),
        token_type=data.get("token_type", "Bearer"),
        scope=data.get("scope", settings.oauth_scope),
        persisted=persisted,
    )


async def complete_authorization(
    settings: Settings,
    *,
    code: str,
    state: str,
) -> AuthorizationResult:
    pending = _pending.pop(state, None)
    if not pending:
        raise GitLabOAuthError("Invalid or expired OAuth state. Start login again.")

    metadata = await fetch_oauth_metadata(settings.gitlab_base_url, settings.request_timeout)
    registration = load_oauth_client()
    if not registration.get("client_id"):
        registration["client_id"] = pending["client_id"]

    return await _exchange_token(
        settings,
        metadata,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.oauth_redirect_uri,
            "code_verifier": pending["code_verifier"],
        },
    )


async def refresh_access_token(settings: Settings) -> AuthorizationResult:
    refresh_token = get_gitlab_refresh_token()
    if not refresh_token:
        raise GitLabOAuthError("No refresh token configured.")

    metadata = await fetch_oauth_metadata(settings.gitlab_base_url, settings.request_timeout)
    return await _exchange_token(
        settings,
        metadata,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
    )


async def ensure_authenticated(settings: Settings) -> Optional[str]:
    """Get a valid access token on startup — refresh from stored creds if needed."""
    from .secret_store import load_persisted_oauth

    load_persisted_oauth()

    token = get_gitlab_token() or settings.gitlab_token
    if token:
        set_gitlab_token(token)
        return token

    if not get_gitlab_refresh_token() and not settings.gitlab_refresh_token:
        return None

    if settings.gitlab_refresh_token and not get_gitlab_refresh_token():
        os.environ["GITLAB_REFRESH_TOKEN"] = settings.gitlab_refresh_token

    try:
        result = await refresh_access_token(settings)
    except GitLabOAuthError as exc:
        logger.warning("GitLab token refresh failed: %s", exc)
        return None

    logger.info("GitLab access token refreshed from GITLAB_REFRESH_TOKEN")
    return result.access_token


async def auth_status(settings: Settings) -> dict[str, Any]:
    token = get_gitlab_token() or settings.gitlab_token
    registration = load_oauth_client()
    mode = persistence_mode()
    return {
        "authenticated": bool(token),
        "cloud_deploy": mode != "disk",
        "persistence": mode,
        "gitlab_base_url": settings.gitlab_base_url,
        "oauth_redirect_uri": settings.oauth_redirect_uri,
        "oauth_scope": settings.oauth_scope,
        "client_registered": bool(registration.get("client_id") or settings.oauth_client_id),
        "client_id": registration.get("client_id") or settings.oauth_client_id or None,
        "has_refresh_token": bool(get_gitlab_refresh_token() or settings.gitlab_refresh_token),
        "token_obtained_at": registration.get("obtained_at"),
        "login_url": "/auth/gitlab",
    }


def render_oauth_success_message(*, persisted: bool, registration: dict[str, Any]) -> str:
    del registration  # signature kept stable for callers
    mode = persistence_mode()
    if mode == "disk":
        return (
            "<p>Your access token was saved to <code>.env</code> as "
            "<code>GITLAB_TOKEN</code>. MCP tools are ready to use.</p>"
        )
    if persisted:
        if mode == "secret_manager":
            return (
                "<p>OAuth credentials were saved automatically to Google Secret Manager. "
                "MCP tools are ready to use, and auth will survive restarts.</p>"
            )
        return "<p>OAuth login succeeded. MCP tools are ready to use.</p>"
    return render_persistence_failure_message(mode)


def render_persistence_failure_message(mode: str) -> str:
    if mode == "secret_manager":
        detail = (
            "OAuth login succeeded for this session, but credentials could not be saved "
            "to Google Secret Manager. MCP tools work until this instance restarts."
        )
        action = (
            "Grant the Cloud Run service account permission to manage secrets, for example "
            "<code>roles/secretmanager.admin</code>, then log in again at "
            "<code>/auth/gitlab</code>."
        )
    else:
        detail = (
            "OAuth login succeeded for this session, but credentials could not be saved "
            "for future restarts. MCP tools work until this instance restarts."
        )
        action = (
            "Configure cloud persistence (<code>GOOGLE_CLOUD_PROJECT</code> on Cloud Run, "
            "or local disk persistence) and log in again at <code>/auth/gitlab</code>."
        )

    return f"""
  <div style="margin-top:1rem;padding:1rem;border:1px solid #f5c2c7;background:#f8d7da;color:#842029;border-radius:6px;">
    <h2 style="margin-top:0;">Credential persistence failed</h2>
    <p>{detail}</p>
    <p>{action}</p>
    <p>Token values are never shown in the browser. Check Cloud Run logs for details.</p>
  </div>
"""
