"""BM25 ranking sanity checks."""

from app.issue_ranking import IssueCandidate, build_search_query, rank_issues


def test_build_search_query_adds_beginner_terms():
    query = build_search_query(skills=["python", "docker"], experience_level="beginner")
    assert "python" in query
    assert "docker" in query
    assert "good first issue" in query


def test_rank_issues_returns_top_k_with_breakdown():
    candidates = [
        IssueCandidate(
            project_id=1,
            issue_id=1001,
            issue_iid=1,
            title="Good first issue: fix python docker docs",
            description="Beginner friendly documentation update for python and docker setup.",
            labels="good first issue beginner python docker",
            comments="Happy to mentor newcomers.",
            web_url="https://gitlab.example/1",
            state="opened",
            updated_at="2026-06-01T00:00:00Z",
        ),
        IssueCandidate(
            project_id=1,
            issue_id=1002,
            issue_iid=2,
            title="Rewrite core scheduler",
            description="Large refactor of internal architecture.",
            labels="hardcore refactor",
            comments="Needs senior maintainer.",
            web_url="https://gitlab.example/2",
            state="opened",
            updated_at="2024-01-01T00:00:00Z",
        ),
    ]

    ranked = rank_issues(
        candidates,
        build_search_query(skills=["python", "docker"], experience_level="beginner"),
        top_k=1,
    )

    assert len(ranked) == 1
    assert ranked[0].issue_iid == 1
    assert ranked[0].score_breakdown["title"] >= 0.0
    assert ranked[0].score_breakdown["freshness_bonus"] >= 0.0
