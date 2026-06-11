"""FastAPI entrypoint: OAuth routes, health check, and the /mcp streamable handler."""

import contextlib
import logging
import os
from collections.abc import AsyncIterator
from typing import Optional
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send

from .config import get_settings
from .gitlab_client import GitLabClient
from .mcp_server import create_gitlab_mcp_server
from .oauth import (
    GitLabOAuthError,
    auth_status,
    complete_authorization,
    ensure_authenticated,
    render_oauth_success_message,
    start_authorization,
)
from .token_store import get_gitlab_token, load_oauth_client, persistence_mode
from .secret_store import secret_manager_enabled

logger = logging.getLogger(__name__)
settings = get_settings()
gitlab_client = GitLabClient(
    base_url=settings.gitlab_base_url,
    token=get_gitlab_token() or settings.gitlab_token,
    timeout=settings.request_timeout,
)
mcp_server = create_gitlab_mcp_server(gitlab_client, settings)
session_manager = StreamableHTTPSessionManager(
    app=mcp_server,
    event_store=None,
    json_response=False,
    stateless=True,
)


def _extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _extract_mcp_auth_token(scope: Scope, authorization: Optional[str]) -> Optional[str]:
    header_token = _extract_bearer_token(authorization)
    if header_token:
        return header_token

    query = scope.get("query_string", b"").decode()
    if not query:
        return None
    params = parse_qs(query)
    for key in ("token", "mcp_auth_token"):
        values = params.get(key)
        if values and values[0]:
            return values[0]
    return None


async def _authorize_mcp_request(scope: Scope) -> Optional[str]:
    """None = allowed. Otherwise return the error string we send back as 401."""
    if not settings.mcp_auth_token:
        return None

    headers = dict(scope.get("headers", []))
    auth_header = headers.get(b"authorization", b"").decode()
    token = _extract_mcp_auth_token(scope, auth_header)
    if token != settings.mcp_auth_token:
        return (
            "Unauthorized MCP request. Provide Authorization: Bearer <MCP_AUTH_TOKEN> "
            "or append ?token=<MCP_AUTH_TOKEN> to the MCP URL."
        )
    return None


async def handle_streamable_http(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] != "http":
        await session_manager.handle_request(scope, receive, send)
        return

    auth_error = await _authorize_mcp_request(scope)
    if auth_error:
        response = JSONResponse({"error": auth_error}, status_code=401)
        await response(scope, receive, send)
        return

    await session_manager.handle_request(scope, receive, send)


@contextlib.asynccontextmanager
async def lifespan(_: Starlette) -> AsyncIterator[None]:
    token = await ensure_authenticated(settings)
    if token:
        gitlab_client.token = token
        logger.info("GitLab authenticated")
    elif not get_gitlab_token() and not settings.gitlab_token:
        logger.warning(
            "GitLab not authenticated. Visit /auth/gitlab to log in (redirect: %s).",
            settings.oauth_redirect_uri,
        )

    async with session_manager.run():
        logger.info("GitLab MCP backend started at /mcp")
        yield
    logger.info("GitLab MCP backend stopped")


api = FastAPI(
    title="GitLab MCP Backend",
    description="GitLab MCP over streamable HTTP — built for ADK agents on Vertex.",
    version=settings.mcp_server_version,
)

api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@api.get("/")
def read_root() -> dict[str, str]:
    return {
        "message": "GitLab MCP backend",
        "mcp_endpoint": "/mcp",
        "health": "/health",
        "auth": "/auth/gitlab",
        "auth_status": "/auth/status",
    }


@api.get("/auth/status")
async def gitlab_auth_status() -> dict:
    return await auth_status(settings)


@api.get("/auth/gitlab", response_class=HTMLResponse)
async def gitlab_auth_start() -> HTMLResponse:
    try:
        authorization_url = await start_authorization(settings)
    except GitLabOAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    persistence_note = (
        "OAuth credentials are saved automatically to Google Secret Manager."
        if secret_manager_enabled()
        else (
            "OAuth credentials are kept for this running instance."
            if persistence_mode() != "disk"
            else "The access token is saved locally to <code>.env</code> as <code>GITLAB_TOKEN</code>."
        )
    )
    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>GitLab Login</title></head>
<body style="font-family: sans-serif; max-width: 640px; margin: 3rem auto;">
  <h1>Connect GitLab</h1>
  <p>This uses OAuth 2.0 Dynamic Client Registration (RFC 7591):</p>
  <ol>
    <li>Register this backend as an OAuth client with GitLab (<code>/oauth/register</code>)</li>
    <li>Redirect you to GitLab to approve access</li>
    <li>{persistence_note}</li>
  </ol>
  <p>Redirect URI: <code>{settings.oauth_redirect_uri}</code></p>
  <p><a href="{authorization_url}" style="display:inline-block;padding:0.75rem 1.25rem;background:#fc6d26;color:#fff;text-decoration:none;border-radius:6px;">Log in with GitLab</a></p>
  <p>Scope requested: <code>{settings.oauth_scope}</code></p>
</body>
</html>"""
    return HTMLResponse(html)


@api.get("/auth/gitlab/callback", response_class=HTMLResponse)
async def gitlab_auth_callback(
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
    error_description: str = Query(default=""),
) -> HTMLResponse:
    if error:
        detail = error_description or error
        raise HTTPException(status_code=400, detail=f"GitLab OAuth error: {detail}")

    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth code or state.")

    try:
        result = await complete_authorization(settings, code=code, state=state)
    except GitLabOAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    gitlab_client.token = result.access_token
    registration = load_oauth_client()
    success_message = render_oauth_success_message(
        persisted=result.persisted,
        registration=registration,
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>GitLab Connected</title></head>
<body style="font-family: sans-serif; max-width: 840px; margin: 3rem auto;">
  <h1>GitLab connected</h1>
  <p>OAuth login succeeded.</p>
  <ul>
    <li>Scope: <code>{result.scope}</code></li>
    <li>Token type: <code>{result.token_type}</code></li>
  </ul>
  {success_message}
  <p>You can use the MCP backend at <code>/mcp</code>.</p>
  <p><a href="/auth/status">View auth status</a></p>
</body>
</html>"""
    return HTMLResponse(html)


@api.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


class NormalizeMcpPath:
    """ADK hits /mcp but Starlette's Mount only matches /mcp/ — fix that here."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = {**scope, "path": "/mcp/"}
        await self.asgi_app(scope, receive, send)


starlette_app = Starlette(
    routes=[
        Mount("/mcp", app=handle_streamable_http),
        Mount("/", app=api),
    ],
    lifespan=lifespan,
)

app = NormalizeMcpPath(starlette_app)


def run() -> None:
    import uvicorn

    port = int(os.getenv("PORT", settings.port))
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        reload=False,
        factory=False,
    )
