"""MCP URL + auth token for the standalone ADK agent."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# .cloud-deploy.env first (post-deploy values), then local .env.
load_dotenv(PROJECT_ROOT / ".cloud-deploy.env")
load_dotenv(PROJECT_ROOT / ".env")

MCP_BACKEND_URL = os.getenv(
    "MCP_BACKEND_URL",
    "https://gitlab-mcp-backend-1054578230448.us-central1.run.app/mcp",
)
MCP_AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "")


def build_mcp_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if MCP_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {MCP_AUTH_TOKEN}"
    return headers


def validate_mcp_config() -> None:
    if not MCP_BACKEND_URL.startswith(("http://", "https://")):
        raise RuntimeError(f"Invalid MCP_BACKEND_URL: {MCP_BACKEND_URL!r}")

    if MCP_BACKEND_URL.startswith("https://") and not MCP_AUTH_TOKEN:
        raise RuntimeError(
            "MCP_AUTH_TOKEN is required for the deployed Cloud Run MCP backend. "
            "Set it in .cloud-deploy.env, .env, or your Agent Engine environment variables."
        )

    if MCP_BACKEND_URL.endswith("/mcp/"):
        raise RuntimeError(
            "MCP_BACKEND_URL should end with /mcp (no trailing slash)."
        )
