"""Minimal ADK agent wired to the GitLab MCP backend — good for Agent Engine demos."""

import os

from google.adk.agents import Agent
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams

from .mcp_config import MCP_AUTH_TOKEN, MCP_BACKEND_URL, build_mcp_headers, validate_mcp_config

validate_mcp_config()

root_agent = Agent(
    model=os.getenv("ADK_MODEL", "gemini-2.5-flash"),
    name="gitlab_mcp_agent",
    instruction=(
        "You are a GitLab assistant. Use the GitLab MCP tools to search issues, "
        "read merge requests, inspect pipelines, and create issues when asked."
    ),
    tools=[
        McpToolset(
            connection_params=StreamableHTTPConnectionParams(
                url=MCP_BACKEND_URL,
                headers=build_mcp_headers(),
            ),
            timeout=60,
        )
    ],
)
