"""MCP tool definitions and handlers — names match GitLab's official MCP server."""

import asyncio
import copy
import json
import logging
from typing import Any, Optional

import mcp.types as types
from mcp.server.lowlevel import Server

from .config import Settings
from .gitlab_client import GitLabClient, GitLabError
from .issue_recommender import recommend_contribution_issues
from .project_context import read_project_files
from .token_store import get_gitlab_token

logger = logging.getLogger(__name__)

# GitLab rotates refresh tokens on every use. Lock so parallel 401s don't all
# try to refresh and invalidate each other's token.
_refresh_lock = asyncio.Lock()

TOOL_DEFINITIONS: list[types.Tool] = [
    types.Tool(
        name="get_mcp_server_version",
        description="Returns the current version of the GitLab MCP server.",
        inputSchema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="get_issue",
        description="Retrieves detailed information about a specific GitLab issue.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Project ID or URL-encoded path.",
                },
                "issue_iid": {
                    "type": "integer",
                    "description": "Internal issue ID (IID).",
                },
            },
            "required": ["project_id", "issue_iid"],
        },
    ),
    types.Tool(
        name="create_issue",
        description="Creates a new issue in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "labels": {"type": "string", "description": "Comma-separated labels."},
            },
            "required": ["project_id", "title"],
        },
    ),
    types.Tool(
        name="get_merge_request",
        description="Retrieves detailed information about a specific GitLab merge request.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "merge_request_iid": {"type": "integer"},
            },
            "required": ["project_id", "merge_request_iid"],
        },
    ),
    types.Tool(
        name="create_merge_request",
        description="Creates a merge request in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "source_branch": {"type": "string"},
                "target_branch": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["project_id", "source_branch", "target_branch", "title"],
        },
    ),
    types.Tool(
        name="get_merge_request_commits",
        description="Retrieves the list of commits in a specific merge request.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "merge_request_iid": {"type": "integer"},
            },
            "required": ["project_id", "merge_request_iid"],
        },
    ),
    types.Tool(
        name="get_merge_request_diffs",
        description="Retrieves the diffs for a specific merge request.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "merge_request_iid": {"type": "integer"},
            },
            "required": ["project_id", "merge_request_iid"],
        },
    ),
    types.Tool(
        name="get_merge_request_pipelines",
        description="Retrieves the pipelines for a specific merge request.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "merge_request_iid": {"type": "integer"},
            },
            "required": ["project_id", "merge_request_iid"],
        },
    ),
    types.Tool(
        name="get_pipeline_jobs",
        description="Retrieves the jobs for a specific CI/CD pipeline.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "pipeline_id": {"type": "integer"},
            },
            "required": ["project_id", "pipeline_id"],
        },
    ),
    types.Tool(
        name="gitlab_search",
        description=(
            "Searches for a term across the GitLab instance. "
            "Scopes include issues, merge_requests, and projects."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "search": {"type": "string"},
                "group_id": {"type": "string"},
                "project_id": {"type": "string"},
                "state": {"type": "string"},
                "per_page": {"type": "integer", "default": 20},
                "page": {"type": "integer", "default": 1},
            },
            "required": ["scope", "search"],
        },
    ),
    types.Tool(
        name="semantic_code_search",
        description="Searches for relevant code snippets in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "search": {"type": "string"},
                "per_page": {"type": "integer", "default": 20},
                "page": {"type": "integer", "default": 1},
            },
            "required": ["project_id", "search"],
        },
    ),
    types.Tool(
        name="recommend_contribution_issues",
        description=(
            "Search GitLab for open issues and return the top 5 beginner-friendly "
            "contribution matches for the user's skills/query, ranked with BM25 scoring."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Free-text search query, e.g. contribution interests.",
                },
                "skills": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "User skills such as python, docker.",
                },
                "experience_level": {
                    "type": "string",
                    "enum": ["beginner", "intermediate", "advanced"],
                    "default": "beginner",
                },
                "group_id": {"type": "string"},
                "project_id": {"type": "string"},
                "top_k": {"type": "integer", "default": 5},
                "candidate_limit": {
                    "type": "integer",
                    "default": 30,
                    "description": "Max issues fetched from GitLab search before ranking.",
                },
            },
        },
    ),
    types.Tool(
        name="read_project_files",
        description=(
            "Read repository files from a public GitLab project using the REST API. "
            "Uses unauthenticated access for public repos (works with OAuth `mcp` scope). "
            "Private/internal projects require a PAT with read_repository or api scope."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Project ID or namespace/project path.",
                },
                "ref": {
                    "type": "string",
                    "description": "Branch, tag, or commit SHA. Defaults to default branch.",
                },
                "path_prefix": {
                    "type": "string",
                    "description": "Only list/fetch files under this directory.",
                },
                "max_files": {
                    "type": "integer",
                    "default": 40,
                    "description": "Maximum number of file contents to return.",
                },
                "max_file_bytes": {
                    "type": "integer",
                    "default": 51200,
                    "description": "Skip files larger than this many bytes.",
                },
                "max_total_bytes": {
                    "type": "integer",
                    "default": 512000,
                    "description": "Total content budget across all returned files.",
                },
            },
            "required": ["project_id"],
        },
    ),
]


# Gemini chokes on a bunch of JSON Schema keywords (default, additionalProperties, …).
# Vertex mostly ignores them; the Agent Builder UI hard-fails with 400 INVALID_ARGUMENT.
# Strip them from what we advertise — defaults still get applied in _dispatch_tool.
_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {"default", "additionalProperties", "$schema", "$id", "definitions", "examples"}
)


def _sanitize_schema_for_gemini(schema: Any) -> Any:
    """Drop schema keys that make Gemini's function-calling parser unhappy."""
    if isinstance(schema, dict):
        return {
            key: _sanitize_schema_for_gemini(value)
            for key, value in schema.items()
            if key not in _GEMINI_UNSUPPORTED_SCHEMA_KEYS
        }
    if isinstance(schema, list):
        return [_sanitize_schema_for_gemini(item) for item in schema]
    return schema


def _gemini_safe_tools() -> list[types.Tool]:
    """Tool list with Gemini-safe schemas — used when ADK registers the toolset."""
    safe: list[types.Tool] = []
    for tool in TOOL_DEFINITIONS:
        safe.append(
            types.Tool(
                name=tool.name,
                description=tool.description,
                inputSchema=_sanitize_schema_for_gemini(copy.deepcopy(tool.inputSchema)),
            )
        )
    return safe


def _text_result(payload: Any) -> list[types.TextContent]:
    return [
        types.TextContent(
            type="text",
            text=json.dumps(payload, indent=2, default=str),
        )
    ]


def _parse_project_id(value: str | int) -> str | int:
    if isinstance(value, int):
        return value
    text = str(value)
    if text.isdigit():
        return int(text)
    return text


async def _dispatch_tool(
    name: str,
    arguments: dict[str, Any],
    *,
    gitlab: GitLabClient,
    settings: Settings,
    gitlab_token_override: Optional[str] = None,
) -> list[types.TextContent]:
    token = gitlab_token_override or get_gitlab_token() or settings.gitlab_token
    if name != "get_mcp_server_version" and not token:
        raise ValueError(
            "GitLab is not authenticated. Visit /auth/gitlab to log in via OAuth "
            "(Dynamic Client Registration), or set GITLAB_TOKEN in .env."
        )

    if name == "get_mcp_server_version":
        return _text_result({"version": settings.mcp_server_version})

    if name == "get_issue":
        data = await gitlab.get_issue(
            _parse_project_id(arguments["project_id"]),
            int(arguments["issue_iid"]),
            token=token,
        )
        return _text_result(data)

    if name == "create_issue":
        data = await gitlab.create_issue(
            _parse_project_id(arguments["project_id"]),
            arguments["title"],
            description=arguments.get("description"),
            labels=arguments.get("labels"),
            token=token,
        )
        return _text_result(data)

    if name == "get_merge_request":
        data = await gitlab.get_merge_request(
            _parse_project_id(arguments["project_id"]),
            int(arguments["merge_request_iid"]),
            token=token,
        )
        return _text_result(data)

    if name == "create_merge_request":
        data = await gitlab.create_merge_request(
            _parse_project_id(arguments["project_id"]),
            arguments["source_branch"],
            arguments["target_branch"],
            arguments["title"],
            description=arguments.get("description"),
            token=token,
        )
        return _text_result(data)

    if name == "get_merge_request_commits":
        data = await gitlab.get_merge_request_commits(
            _parse_project_id(arguments["project_id"]),
            int(arguments["merge_request_iid"]),
            token=token,
        )
        return _text_result(data)

    if name == "get_merge_request_diffs":
        data = await gitlab.get_merge_request_diffs(
            _parse_project_id(arguments["project_id"]),
            int(arguments["merge_request_iid"]),
            token=token,
        )
        return _text_result(data)

    if name == "get_merge_request_pipelines":
        data = await gitlab.get_merge_request_pipelines(
            _parse_project_id(arguments["project_id"]),
            int(arguments["merge_request_iid"]),
            token=token,
        )
        return _text_result(data)

    if name == "get_pipeline_jobs":
        data = await gitlab.get_pipeline_jobs(
            _parse_project_id(arguments["project_id"]),
            int(arguments["pipeline_id"]),
            token=token,
        )
        return _text_result(data)

    if name == "gitlab_search":
        project_id = arguments.get("project_id")
        data = await gitlab.search(
            arguments["scope"],
            arguments["search"],
            group_id=arguments.get("group_id"),
            project_id=_parse_project_id(project_id) if project_id else None,
            state=arguments.get("state"),
            per_page=int(arguments.get("per_page", 20)),
            page=int(arguments.get("page", 1)),
            token=token,
        )
        return _text_result(data)

    if name == "semantic_code_search":
        data = await gitlab.semantic_code_search(
            _parse_project_id(arguments["project_id"]),
            arguments["search"],
            per_page=int(arguments.get("per_page", 20)),
            page=int(arguments.get("page", 1)),
            token=token,
        )
        return _text_result(data)

    if name == "recommend_contribution_issues":
        project_id = arguments.get("project_id")
        data = await recommend_contribution_issues(
            gitlab,
            token=token,
            query=arguments.get("query"),
            skills=arguments.get("skills"),
            experience_level=arguments.get("experience_level", "beginner"),
            group_id=arguments.get("group_id"),
            project_id=_parse_project_id(project_id) if project_id else None,
            top_k=int(arguments.get("top_k", 5)),
            candidate_limit=int(arguments.get("candidate_limit", 30)),
        )
        return _text_result(data)

    if name == "read_project_files":
        data = await read_project_files(
            gitlab,
            _parse_project_id(arguments["project_id"]),
            token=token,
            ref=arguments.get("ref"),
            path_prefix=arguments.get("path_prefix", ""),
            max_files=int(arguments.get("max_files", 40)),
            max_file_bytes=int(arguments.get("max_file_bytes", 51200)),
            max_total_bytes=int(arguments.get("max_total_bytes", 512000)),
        )
        return _text_result(data)

    raise ValueError(f"Unknown tool: {name}")


def create_gitlab_mcp_server(
    gitlab: GitLabClient,
    settings: Settings,
) -> Server:
    server = Server("gitlab-mcp-backend")

    gemini_safe_tools = _gemini_safe_tools()

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return gemini_safe_tools

    @server.call_tool()
    async def call_tool(
        name: str,
        arguments: dict[str, Any],
    ) -> list[types.TextContent]:
        gitlab_token_override = arguments.pop("_gitlab_token", None)
        try:
            return await _dispatch_tool(
                name,
                arguments,
                gitlab=gitlab,
                settings=settings,
                gitlab_token_override=gitlab_token_override,
            )
        except GitLabError as exc:
            # Access tokens expire after ~2h. If we get a 401 and the caller didn't
            # pass their own token, try a refresh + one retry before surfacing the error.
            if exc.status_code == 401 and not gitlab_token_override:
                refreshed = await _refresh_and_retry(name, arguments, gitlab, settings)
                if refreshed is not None:
                    return refreshed
            return _text_result({"error": exc.message, "status_code": exc.status_code})
        except (KeyError, TypeError, ValueError) as exc:
            return _text_result({"error": str(exc)})

    return server


async def _refresh_and_retry(
    name: str,
    arguments: dict[str, Any],
    gitlab: GitLabClient,
    settings: Settings,
) -> Optional[list[types.TextContent]]:
    """Refresh OAuth token and retry the tool once. Returns None if refresh isn't possible."""
    from .oauth import GitLabOAuthError, refresh_access_token

    async with _refresh_lock:
        # Someone else might've refreshed while we waited — try with whatever's current first.
        current = get_gitlab_token() or settings.gitlab_token
        if current:
            try:
                return await _dispatch_tool(
                    name, arguments, gitlab=gitlab, settings=settings,
                    gitlab_token_override=current,
                )
            except GitLabError as exc:
                if exc.status_code != 401:
                    return _text_result({"error": exc.message, "status_code": exc.status_code})

        try:
            result = await refresh_access_token(settings)
        except GitLabOAuthError as exc:
            logger.warning("GitLab token refresh failed: %s", exc)
            return _text_result(
                {
                    "error": (
                        "GitLab access token expired and automatic refresh failed "
                        f"({exc}). Re-authenticate at /auth/gitlab."
                    ),
                    "status_code": 401,
                }
            )

    gitlab.token = result.access_token
    logger.info("GitLab access token refreshed after 401; retrying tool %s", name)
    try:
        return await _dispatch_tool(
            name, arguments, gitlab=gitlab, settings=settings,
            gitlab_token_override=result.access_token,
        )
    except GitLabError as exc:
        return _text_result({"error": exc.message, "status_code": exc.status_code})
