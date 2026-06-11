"""ContribPilot web server — chat UI at /, SSE streaming at /api/chat."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from .agent import root_agent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("contrib_pilot")

APP_NAME = "contrib_pilot"
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_MCP_BACKEND_URL = (
    "https://gitlab-mcp-backend-1054578230448.us-central1.run.app/mcp"
)

session_service = InMemorySessionService()
runner = Runner(agent=root_agent, app_name=APP_NAME, session_service=session_service)

api = FastAPI(title="ContribPilot", description="AI Open Source Contribution Coach")


def _mcp_backend_base_url() -> str:
    mcp_url = os.getenv("MCP_BACKEND_URL", DEFAULT_MCP_BACKEND_URL).rstrip("/")
    if mcp_url.endswith("/mcp"):
        return mcp_url[: -len("/mcp")]
    parsed = urlparse(mcp_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _gitlab_oauth_login_url() -> str:
    return f"{_mcp_backend_base_url()}/auth/gitlab"


class ChatRequest(BaseModel):
    message: str
    session_id: str
    user_id: str = "web-user"


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def _ensure_session(user_id: str, session_id: str) -> None:
    existing = await session_service.get_session(
        app_name=APP_NAME, user_id=user_id, session_id=session_id
    )
    if existing is None:
        await session_service.create_session(
            app_name=APP_NAME, user_id=user_id, session_id=session_id
        )


async def _event_stream(req: ChatRequest) -> AsyncIterator[str]:
    await _ensure_session(req.user_id, req.session_id)
    message = types.Content(role="user", parts=[types.Part(text=req.message)])
    run_config = RunConfig(streaming_mode=StreamingMode.SSE)
    streamed_text = False

    try:
        async for event in runner.run_async(
            user_id=req.user_id,
            session_id=req.session_id,
            new_message=message,
            run_config=run_config,
        ):
            content = event.content
            if not content or not content.parts:
                continue
            for part in content.parts:
                if part.function_call:
                    yield _sse({"type": "tool", "name": part.function_call.name})
                elif part.function_response:
                    yield _sse(
                        {"type": "tool_done", "name": part.function_response.name}
                    )
                elif part.text:
                    if event.partial:
                        streamed_text = True
                        yield _sse({"type": "text", "delta": part.text})
                    elif not streamed_text:
                        # Model didn't stream partials — dump the full reply in one chunk.
                        yield _sse({"type": "text", "delta": part.text})
        yield _sse({"type": "done"})
    except Exception as exc:  # don't leave the browser hanging on a dead SSE stream
        logger.exception("Agent run failed")
        yield _sse({"type": "error", "message": str(exc)})
        yield _sse({"type": "done"})


@api.post("/api/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    return StreamingResponse(
        _event_stream(req),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "model": os.getenv("ADK_MODEL", "gemini-2.5-flash")}


@api.get("/api/config")
def app_config() -> dict[str, str]:
    return {
        "oauth_login_url": _gitlab_oauth_login_url(),
        "mcp_backend_url": os.getenv("MCP_BACKEND_URL", DEFAULT_MCP_BACKEND_URL),
    }


@api.get("/api/gitlab-auth/status")
async def gitlab_auth_status() -> dict[str, Any]:
    """Proxy /auth/status from the MCP backend so the browser doesn't hit CORS."""
    status_url = f"{_mcp_backend_base_url()}/auth/status"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(status_url)
            response.raise_for_status()
            data = response.json()
            data["login_url"] = _gitlab_oauth_login_url()
            return data
    except httpx.HTTPError as exc:
        logger.warning("Failed to fetch GitLab auth status: %s", exc)
        return {
            "authenticated": False,
            "error": str(exc),
            "login_url": _gitlab_oauth_login_url(),
        }


api.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


def run() -> None:
    import uvicorn

    port = int(os.getenv("PORT", "8080"))
    uvicorn.run("contrib_pilot.server:api", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    run()
