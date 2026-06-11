"""Search GitLab for open issues and rank them with BM25."""

from __future__ import annotations

from typing import Any, Optional

from .gitlab_client import GitLabClient, GitLabError
from .issue_ranking import (
    IssueCandidate,
    build_gitlab_search_queries,
    build_search_query,
    rank_issues,
    ranked_issues_to_dict,
)


def _labels_text(labels: Any) -> str:
    if isinstance(labels, list):
        return " ".join(str(label) for label in labels)
    return str(labels or "")


def _issue_key(project_id: Any, issue_iid: Any) -> tuple[Any, int]:
    return project_id, int(issue_iid)


async def recommend_contribution_issues(
    gitlab: GitLabClient,
    *,
    token: str,
    query: Optional[str] = None,
    skills: Optional[list[str]] = None,
    experience_level: str = "beginner",
    group_id: Optional[str] = None,
    project_id: Optional[int | str] = None,
    top_k: int = 5,
    candidate_limit: int = 30,
) -> dict[str, Any]:
    ranking_query = build_search_query(
        query=query,
        skills=skills,
        experience_level=experience_level,
    )
    if not ranking_query:
        raise ValueError("Provide query and/or skills to build a search.")

    search_queries = build_gitlab_search_queries(
        query=query,
        skills=skills,
        experience_level=experience_level,
    )

    unique_hits: dict[tuple[Any, int], dict[str, Any]] = {}
    for search_term in search_queries:
        if len(unique_hits) >= candidate_limit:
            break
        search_hits = await gitlab.search(
            "issues",
            search_term,
            group_id=group_id,
            project_id=project_id,
            state="opened",
            per_page=min(candidate_limit, 100),
            page=1,
            token=token,
        )
        for hit in search_hits:
            project_ref = hit.get("project_id")
            issue_iid = hit.get("iid")
            if project_ref is None or issue_iid is None:
                continue
            unique_hits[_issue_key(project_ref, issue_iid)] = hit
            if len(unique_hits) >= candidate_limit:
                break

    candidates: list[IssueCandidate] = []
    for (project_ref, issue_iid), hit in unique_hits.items():
        issue = await gitlab.get_issue(project_ref, issue_iid, token=token)
        comments = ""
        try:
            notes = await gitlab.get_issue_notes(project_ref, issue_iid, token=token)
            comments = " ".join(
                str(note.get("body", "")).strip()
                for note in notes
                if str(note.get("body", "")).strip()
            )
        except GitLabError as exc:
            if exc.status_code not in {403, 404}:
                raise

        candidates.append(
            IssueCandidate(
                project_id=issue.get("project_id", project_ref),
                issue_id=int(issue.get("id", hit.get("id", 0))),
                issue_iid=int(issue.get("iid", issue_iid)),
                title=str(issue.get("title") or hit.get("title") or ""),
                description=str(issue.get("description") or ""),
                labels=_labels_text(issue.get("labels") or hit.get("labels")),
                comments=comments,
                web_url=str(issue.get("web_url") or hit.get("web_url") or ""),
                state=str(issue.get("state") or "opened"),
                created_at=issue.get("created_at"),
                updated_at=issue.get("updated_at"),
            )
        )

        if len(candidates) >= candidate_limit:
            break

    ranked = rank_issues(candidates, ranking_query, top_k=top_k)

    return {
        "query_used": ranking_query,
        "search_queries": search_queries,
        "experience_level": experience_level,
        "skills": skills or [],
        "candidates_scored": len(candidates),
        "top_issues": ranked_issues_to_dict(ranked),
    }
