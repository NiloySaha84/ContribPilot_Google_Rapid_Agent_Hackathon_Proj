"""Fetch repo files from GitLab so the agent has README/CONTRIBUTING context."""

from __future__ import annotations

import fnmatch
from typing import Any, Optional

from .gitlab_client import GitLabClient, GitLabError, ProjectRef

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg",
    ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",
    ".pdf", ".exe", ".dll", ".so", ".dylib",
    ".woff", ".woff2", ".ttf", ".eot",
    ".mp3", ".mp4", ".wav", ".avi", ".mov",
    ".bin", ".pyc", ".class", ".o", ".a",
}

PRIORITY_PATTERNS = [
    "README*",
    "CONTRIBUTING*",
    "CODE_OF_CONDUCT*",
    "LICENSE*",
    "SECURITY*",
    "docs/**/*.md",
    "doc/**/*.md",
    ".gitlab/issue_templates/**",
    ".github/CONTRIBUTING*",
    ".github/PULL_REQUEST_TEMPLATE*",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements*.txt",
    "Pipfile",
    "package.json",
    "Makefile",
    "Dockerfile",
    "docker-compose*.yml",
    "docker-compose*.yaml",
    "tox.ini",
    "pytest.ini",
    "AGENTS.md",
    "CLAUDE.md",
]


def _matches_pattern(path: str, pattern: str) -> bool:
    if "**" in pattern:
        return fnmatch.fnmatch(path, pattern)
    name = path.rsplit("/", 1)[-1]
    return fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(path, pattern)


def _priority_rank(path: str) -> tuple[int, str]:
    for index, pattern in enumerate(PRIORITY_PATTERNS):
        if _matches_pattern(path, pattern):
            return index, path
    return len(PRIORITY_PATTERNS), path


def _is_binary_path(path: str) -> bool:
    lower = path.lower()
    for ext in BINARY_EXTENSIONS:
        if lower.endswith(ext):
            return True
    return False


def _sort_file_paths(paths: list[str]) -> list[str]:
    return sorted(paths, key=_priority_rank)


async def _load_project_for_repo_read(
    gitlab: GitLabClient,
    project_id: ProjectRef,
    token: str,
) -> tuple[dict[str, Any], str]:
    """Figure out project visibility and which token to use for repo reads.

    Public repos work without auth. OAuth tokens with only `mcp` scope get 403 on
    repository endpoints, so for public projects we drop the token entirely.
    """
    project: dict[str, Any] | None = None

    try:
        project = await gitlab.get_project(project_id, token=token)
    except GitLabError as exc:
        if exc.status_code != 403:
            raise

    if project is None:
        project = await gitlab.get_project(project_id, token="")

    visibility = project.get("visibility")
    if visibility != "public":
        raise GitLabError(
            "Only public projects can be read with the current OAuth `mcp` token. "
            "Private or internal projects require a PAT with `read_repository` or `api` scope.",
            status_code=403,
        )

    return project, ""


async def read_project_files(
    gitlab: GitLabClient,
    project_id: ProjectRef,
    *,
    token: str,
    ref: Optional[str] = None,
    path_prefix: str = "",
    max_files: int = 40,
    max_file_bytes: int = 51_200,
    max_total_bytes: int = 512_000,
) -> dict[str, Any]:
    project, repo_token = await _load_project_for_repo_read(gitlab, project_id, token)
    branch = ref or project.get("default_branch") or "main"

    tree_entries = await gitlab.list_repository_tree(
        project_id,
        branch,
        path=path_prefix,
        recursive=True,
        token=repo_token,
    )

    all_paths = [
        entry["path"]
        for entry in tree_entries
        if entry.get("type") == "blob" and isinstance(entry.get("path"), str)
    ]
    sorted_paths = _sort_file_paths(all_paths)

    files: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    total_bytes = 0

    for path in sorted_paths:
        if len(files) >= max_files:
            skipped.append({"path": path, "reason": "max_files limit reached"})
            continue
        if _is_binary_path(path):
            skipped.append({"path": path, "reason": "binary extension skipped"})
            continue

        try:
            content = await gitlab.get_repository_file_raw(
                project_id,
                path,
                branch,
                token=repo_token,
            )
        except GitLabError as exc:
            skipped.append({"path": path, "reason": exc.message})
            continue

        encoded_size = len(content.encode("utf-8"))
        if encoded_size > max_file_bytes:
            skipped.append(
                {
                    "path": path,
                    "reason": f"file exceeds max_file_bytes ({max_file_bytes})",
                }
            )
            continue
        if total_bytes + encoded_size > max_total_bytes:
            skipped.append(
                {
                    "path": path,
                    "reason": f"max_total_bytes limit reached ({max_total_bytes})",
                }
            )
            continue

        total_bytes += encoded_size
        files.append(
            {
                "path": path,
                "size_bytes": encoded_size,
                "content": content,
            }
        )

    return {
        "project_id": project.get("id", project_id),
        "project_path": project.get("path_with_namespace"),
        "project_name": project.get("name"),
        "visibility": project.get("visibility"),
        "access_mode": "public_unauthenticated",
        "web_url": project.get("web_url"),
        "default_branch": branch,
        "repository_tree_count": len(all_paths),
        "files_returned": len(files),
        "bytes_returned": total_bytes,
        "files": files,
        "skipped": skipped,
        "all_paths": all_paths[:500],
        "all_paths_truncated": len(all_paths) > 500,
    }
