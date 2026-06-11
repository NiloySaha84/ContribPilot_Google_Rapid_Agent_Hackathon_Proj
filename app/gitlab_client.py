"""Async GitLab REST v4 client — used by all the MCP tool handlers."""

import base64
from typing import Any, Optional, Union
from urllib.parse import quote

import httpx

ProjectRef = Union[int, str]


class GitLabError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class GitLabClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _headers(self, token: Optional[str] | str = None) -> dict[str, str]:
        if token is None:
            auth = self.token
        else:
            auth = token
        if not auth:
            return {"Accept": "application/json"}
        headers = {"Accept": "application/json"}
        if auth.startswith("glpat-"):
            headers["PRIVATE-TOKEN"] = auth
        else:
            headers["Authorization"] = f"Bearer {auth}"
        return headers

    def _project_path(self, project_id: ProjectRef) -> str:
        if isinstance(project_id, int):
            return str(project_id)
        return quote(str(project_id), safe="")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json: Optional[dict[str, Any]] = None,
        token: Optional[str] = None,
    ) -> Any:
        url = f"{self.base_url}/api/v4{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.request(
                method,
                url,
                headers=self._headers(token),
                params=params,
                json=json,
            )

        if response.status_code >= 400:
            detail = response.text.strip() or response.reason_phrase
            raise GitLabError(
                f"GitLab API error ({response.status_code}): {detail}",
                status_code=response.status_code,
            )

        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    async def _request_text(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        token: Optional[str] = None,
    ) -> str:
        url = f"{self.base_url}/api/v4{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.request(
                method,
                url,
                headers=self._headers(token),
                params=params,
            )

        if response.status_code >= 400:
            detail = response.text.strip() or response.reason_phrase
            raise GitLabError(
                f"GitLab API error ({response.status_code}): {detail}",
                status_code=response.status_code,
            )

        return response.text

    async def get_project(
        self,
        project_id: ProjectRef,
        *,
        token: Optional[str] = None,
    ) -> dict[str, Any]:
        project = self._project_path(project_id)
        return await self._request("GET", f"/projects/{project}", token=token)

    async def list_repository_tree(
        self,
        project_id: ProjectRef,
        ref: str,
        *,
        path: str = "",
        recursive: bool = True,
        per_page: int = 100,
        max_pages: int = 10,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        project = self._project_path(project_id)
        page = 1
        entries: list[dict[str, Any]] = []

        while page <= max_pages:
            params: dict[str, Any] = {
                "ref": ref,
                "recursive": str(recursive).lower(),
                "per_page": per_page,
                "page": page,
            }
            if path:
                params["path"] = path

            batch = await self._request(
                "GET",
                f"/projects/{project}/repository/tree",
                params=params,
                token=token,
            )
            if not isinstance(batch, list) or not batch:
                break
            entries.extend(batch)
            if len(batch) < per_page:
                break
            page += 1

        return entries

    async def get_repository_file_raw(
        self,
        project_id: ProjectRef,
        file_path: str,
        ref: str,
        *,
        token: Optional[str] = None,
    ) -> str:
        project = self._project_path(project_id)
        encoded_path = quote(file_path, safe="")
        try:
            return await self._request_text(
                "GET",
                f"/projects/{project}/repository/files/{encoded_path}/raw",
                params={"ref": ref},
                token=token,
            )
        except GitLabError as exc:
            if exc.status_code not in {403, 404}:
                raise

        metadata = await self._request(
            "GET",
            f"/projects/{project}/repository/files/{encoded_path}",
            params={"ref": ref},
            token=token,
        )
        encoded_content = metadata.get("content", "")
        if not encoded_content:
            return ""
        return base64.b64decode(encoded_content).decode("utf-8", errors="replace")

    async def get_issue(
        self,
        project_id: ProjectRef,
        issue_iid: int,
        *,
        token: Optional[str] = None,
    ) -> dict[str, Any]:
        project = self._project_path(project_id)
        return await self._request(
            "GET",
            f"/projects/{project}/issues/{issue_iid}",
            token=token,
        )

    async def get_issue_notes(
        self,
        project_id: ProjectRef,
        issue_iid: int,
        *,
        per_page: int = 20,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        project = self._project_path(project_id)
        result = await self._request(
            "GET",
            f"/projects/{project}/issues/{issue_iid}/notes",
            params={"per_page": per_page, "sort": "asc"},
            token=token,
        )
        return result if isinstance(result, list) else []

    async def create_issue(
        self,
        project_id: ProjectRef,
        title: str,
        *,
        description: Optional[str] = None,
        labels: Optional[str] = None,
        token: Optional[str] = None,
    ) -> dict[str, Any]:
        project = self._project_path(project_id)
        body: dict[str, Any] = {"title": title}
        if description:
            body["description"] = description
        if labels:
            body["labels"] = labels
        return await self._request(
            "POST",
            f"/projects/{project}/issues",
            json=body,
            token=token,
        )

    async def get_merge_request(
        self,
        project_id: ProjectRef,
        merge_request_iid: int,
        *,
        token: Optional[str] = None,
    ) -> dict[str, Any]:
        project = self._project_path(project_id)
        return await self._request(
            "GET",
            f"/projects/{project}/merge_requests/{merge_request_iid}",
            token=token,
        )

    async def create_merge_request(
        self,
        project_id: ProjectRef,
        source_branch: str,
        target_branch: str,
        title: str,
        *,
        description: Optional[str] = None,
        token: Optional[str] = None,
    ) -> dict[str, Any]:
        project = self._project_path(project_id)
        body: dict[str, Any] = {
            "source_branch": source_branch,
            "target_branch": target_branch,
            "title": title,
        }
        if description:
            body["description"] = description
        return await self._request(
            "POST",
            f"/projects/{project}/merge_requests",
            json=body,
            token=token,
        )

    async def get_merge_request_commits(
        self,
        project_id: ProjectRef,
        merge_request_iid: int,
        *,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        project = self._project_path(project_id)
        result = await self._request(
            "GET",
            f"/projects/{project}/merge_requests/{merge_request_iid}/commits",
            token=token,
        )
        return result if isinstance(result, list) else []

    async def get_merge_request_diffs(
        self,
        project_id: ProjectRef,
        merge_request_iid: int,
        *,
        token: Optional[str] = None,
    ) -> dict[str, Any]:
        project = self._project_path(project_id)
        return await self._request(
            "GET",
            f"/projects/{project}/merge_requests/{merge_request_iid}/changes",
            token=token,
        )

    async def get_merge_request_pipelines(
        self,
        project_id: ProjectRef,
        merge_request_iid: int,
        *,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        project = self._project_path(project_id)
        result = await self._request(
            "GET",
            f"/projects/{project}/merge_requests/{merge_request_iid}/pipelines",
            token=token,
        )
        return result if isinstance(result, list) else []

    async def get_pipeline_jobs(
        self,
        project_id: ProjectRef,
        pipeline_id: int,
        *,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        project = self._project_path(project_id)
        result = await self._request(
            "GET",
            f"/projects/{project}/pipelines/{pipeline_id}/jobs",
            token=token,
        )
        return result if isinstance(result, list) else []

    async def search(
        self,
        scope: str,
        search: str,
        *,
        group_id: Optional[str] = None,
        project_id: Optional[ProjectRef] = None,
        state: Optional[str] = None,
        per_page: int = 20,
        page: int = 1,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "scope": scope,
            "search": search,
            "per_page": per_page,
            "page": page,
        }
        if group_id:
            params["group_id"] = group_id
        if project_id is not None:
            params["project_id"] = project_id
        if state:
            params["state"] = state

        result = await self._request("GET", "/search", params=params, token=token)
        return result if isinstance(result, list) else []

    async def semantic_code_search(
        self,
        project_id: ProjectRef,
        search: str,
        *,
        per_page: int = 20,
        page: int = 1,
        token: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Blob search fallback — real semantic search needs GitLab Premium/Ultimate."""
        project = self._project_path(project_id)
        params = {
            "scope": "blobs",
            "search": search,
            "per_page": per_page,
            "page": page,
        }
        try:
            result = await self._request(
                "GET",
                f"/projects/{project}/search",
                params=params,
                token=token,
            )
            return result if isinstance(result, list) else []
        except GitLabError as exc:
            if exc.status_code in {403, 404}:
                result = await self.search(
                    "blobs",
                    search,
                    project_id=project_id,
                    per_page=per_page,
                    page=page,
                    token=token,
                )
                return result
            raise
