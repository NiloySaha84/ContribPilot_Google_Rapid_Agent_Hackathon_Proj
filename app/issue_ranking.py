"""BM25 scoring to pick beginner-friendly contribution issues."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

BM25_K1 = 1.5
BM25_B = 0.75

TITLE_WEIGHT = 1.5
DESCRIPTION_WEIGHT = 1.0
LABELS_WEIGHT = 0.8
COMMENTS_WEIGHT = 0.5

BEGINNER_TERMS = (
    "good first issue beginner friendly help wanted easy starter documentation typo"
)


@dataclass
class IssueCandidate:
    project_id: int | str
    issue_id: int
    issue_iid: int
    title: str
    description: str
    labels: str
    comments: str
    web_url: str
    state: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class RankedIssue:
    rank: int
    score: float
    score_breakdown: dict[str, float]
    project_id: int | str
    issue_id: int
    issue_iid: int
    title: str
    web_url: str
    labels: list[str]
    state: str
    description_preview: str


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def build_search_query(
    *,
    query: Optional[str] = None,
    skills: Optional[list[str]] = None,
    experience_level: str = "beginner",
) -> str:
    parts: list[str] = []
    if query:
        parts.append(query.strip())
    if skills:
        parts.extend(skill.strip() for skill in skills if skill.strip())
    if experience_level.lower() == "beginner":
        parts.append(BEGINNER_TERMS)
    return " ".join(parts).strip()


def build_gitlab_search_queries(
    *,
    query: Optional[str] = None,
    skills: Optional[list[str]] = None,
    experience_level: str = "beginner",
) -> list[str]:
    """Short queries for GitLab's search API — full BM25 query is build_search_query()."""
    queries: list[str] = []
    skill_text = " ".join(skill.strip() for skill in (skills or []) if skill.strip())

    if skill_text:
        queries.append(skill_text)
        if experience_level.lower() == "beginner":
            queries.append(f"{skill_text} good first issue")
    if query and query.strip():
        queries.append(query.strip())
    if experience_level.lower() == "beginner":
        queries.append("good first issue")

    seen: set[str] = set()
    unique: list[str] = []
    for item in queries:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def freshness_bonus(updated_at: Optional[str], created_at: Optional[str]) -> float:
    """0–1 score; newer issues rank higher (~90 day half-life)."""
    reference = _parse_timestamp(updated_at) or _parse_timestamp(created_at)
    if not reference:
        return 0.0
    age_days = max(
        0.0,
        (datetime.now(timezone.utc) - reference.astimezone(timezone.utc)).total_seconds()
        / 86400.0,
    )
    # ~90 day half-life: brand new ≈ 1.0, year-old ≈ 0.02
    return math.exp(-age_days / 90.0)


def _document_frequency(corpus_tokens: list[list[str]]) -> dict[str, int]:
    df: dict[str, int] = {}
    for doc in corpus_tokens:
        for term in set(doc):
            df[term] = df.get(term, 0) + 1
    return df


def _bm25_raw_score(
    query_tokens: list[str],
    doc_tokens: list[str],
    *,
    corpus_tokens: list[list[str]],
) -> float:
    if not query_tokens or not doc_tokens:
        return 0.0

    doc_len = len(doc_tokens)
    avgdl = sum(len(doc) for doc in corpus_tokens) / max(len(corpus_tokens), 1)
    term_freq: dict[str, int] = {}
    for term in doc_tokens:
        term_freq[term] = term_freq.get(term, 0) + 1

    df = _document_frequency(corpus_tokens)
    n_docs = len(corpus_tokens)
    score = 0.0

    for term in set(query_tokens):
        if term not in term_freq:
            continue
        tf = term_freq[term]
        doc_freq = df.get(term, 0)
        idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
        numerator = tf * (BM25_K1 + 1.0)
        denominator = tf + BM25_K1 * (1.0 - BM25_B + BM25_B * doc_len / max(avgdl, 1.0))
        score += idf * (numerator / denominator)

    return score


def _normalize_scores(raw_scores: list[float]) -> list[float]:
    if not raw_scores:
        return []
    minimum = min(raw_scores)
    maximum = max(raw_scores)
    if math.isclose(minimum, maximum):
        return [1.0 if maximum > 0 else 0.0 for _ in raw_scores]
    span = maximum - minimum
    return [(value - minimum) / span for value in raw_scores]


def _field_text(candidate: IssueCandidate, field: str) -> str:
    if field == "title":
        return candidate.title
    if field == "description":
        return candidate.description
    if field == "labels":
        return candidate.labels
    if field == "comments":
        return candidate.comments
    raise ValueError(f"Unknown field: {field}")


def rank_issues(
    candidates: list[IssueCandidate],
    query: str,
    *,
    top_k: int = 5,
) -> list[RankedIssue]:
    if not candidates:
        return []

    query_tokens = tokenize(query)
    fields = ("title", "description", "labels", "comments")
    normalized_by_field: dict[str, list[float]] = {}

    for field in fields:
        corpus_tokens = [tokenize(_field_text(candidate, field)) for candidate in candidates]
        raw_scores = [
            _bm25_raw_score(query_tokens, doc_tokens, corpus_tokens=corpus_tokens)
            for doc_tokens in corpus_tokens
        ]
        normalized_by_field[field] = _normalize_scores(raw_scores)

    raw_freshness = [
        freshness_bonus(candidate.updated_at, candidate.created_at)
        for candidate in candidates
    ]
    normalized_freshness = _normalize_scores(raw_freshness)

    combined: list[tuple[float, int]] = []
    for index, candidate in enumerate(candidates):
        breakdown = {
            field: normalized_by_field[field][index]
            for field in fields
        }
        breakdown["freshness_bonus"] = normalized_freshness[index]
        total = (
            TITLE_WEIGHT * breakdown["title"]
            + DESCRIPTION_WEIGHT * breakdown["description"]
            + LABELS_WEIGHT * breakdown["labels"]
            + COMMENTS_WEIGHT * breakdown["comments"]
            + breakdown["freshness_bonus"]
        )
        combined.append((total, index))

    combined.sort(key=lambda item: item[0], reverse=True)
    results: list[RankedIssue] = []

    for rank, (total, index) in enumerate(combined[:top_k], start=1):
        candidate = candidates[index]
        breakdown = {
            field: round(normalized_by_field[field][index], 4)
            for field in fields
        }
        breakdown["freshness_bonus"] = round(normalized_freshness[index], 4)
        labels = [
            label.strip()
            for label in candidate.labels.replace(",", " ").split()
            if label.strip()
        ]
        preview = candidate.description.strip().replace("\n", " ")
        if len(preview) > 240:
            preview = preview[:237] + "..."

        results.append(
            RankedIssue(
                rank=rank,
                score=round(total, 4),
                score_breakdown=breakdown,
                project_id=candidate.project_id,
                issue_id=candidate.issue_id,
                issue_iid=candidate.issue_iid,
                title=candidate.title,
                web_url=candidate.web_url,
                labels=labels,
                state=candidate.state,
                description_preview=preview,
            )
        )

    return results


def ranked_issues_to_dict(ranked: list[RankedIssue]) -> list[dict[str, Any]]:
    return [
        {
            "rank": issue.rank,
            "score": issue.score,
            "score_breakdown": issue.score_breakdown,
            "project_id": issue.project_id,
            "issue_id": issue.issue_id,
            "issue_iid": issue.issue_iid,
            "get_issue_args": {
                "project_id": issue.project_id,
                "issue_iid": issue.issue_iid,
            },
            "title": issue.title,
            "web_url": issue.web_url,
            "labels": issue.labels,
            "state": issue.state,
            "description_preview": issue.description_preview,
        }
        for issue in ranked
    ]
