"""Offline unit tests for github_client.py using httpx.MockTransport."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

import github_client
from github_client import (
    CloseIssueInput,
    CreateIssueInput,
    GitHubAPIError,
    GitHubClient,
    GitHubConfigError,
    GitHubRateLimitError,
    GitHubValidationError,
    RepoIssuesInput,
    UpdateIssueInput,
    load_github_token,
)


def _issue_payload(
    number: int,
    title: str = "Sample issue",
    *,
    state: str = "open",
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
    is_pr: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "number": number,
        "title": title,
        "state": state,
        "html_url": f"https://github.com/octocat/demo/issues/{number}",
        "user": {"login": "octocat"},
        "labels": [{"name": lbl} for lbl in (labels or [])],
        "assignees": [{"login": u} for u in (assignees or [])],
        "comments": 0,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
        "body": "Issue details",
    }
    if is_pr:
        data["pull_request"] = {"url": f"https://api.github.com/repos/octocat/demo/pulls/{number}"}
    return data


def test_load_github_token_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_client, "ENV_PATH", tmp_path / ".env")

    with pytest.raises(GitHubConfigError, match="GITHUB_TOKEN is not set"):
        load_github_token()


def test_load_github_token_placeholder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("GITHUB_TOKEN=ghp_your_personal_access_token_here\n", encoding="utf-8")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_client, "ENV_PATH", env_file)

    with pytest.raises(GitHubConfigError, match="example placeholder"):
        load_github_token()


def test_load_github_token_valid_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "  ghp_real_test_token_123  ")
    monkeypatch.setattr(github_client, "ENV_PATH", tmp_path / ".env")

    assert load_github_token() == "ghp_real_test_token_123"


@pytest.mark.parametrize("bad_repo", ["", "onlyowner", "owner/repo/extra", "owner /repo"])
def test_repo_validation_rejects_invalid_slugs(bad_repo: str) -> None:
    with pytest.raises(ValidationError):
        RepoIssuesInput(repo=bad_repo)


def test_create_issue_input_rejects_blank_title() -> None:
    with pytest.raises(ValidationError):
        CreateIssueInput(repo="octocat/demo", title="   ")


def test_update_issue_input_validation_rules() -> None:
    with pytest.raises(ValidationError, match="either 'labels'"):
        UpdateIssueInput(
            repo="octocat/demo",
            issue_number=1,
            labels=["bug"],
            add_labels=["urgent"],
        )

    with pytest.raises(ValidationError, match="at least one field"):
        UpdateIssueInput(repo="octocat/demo", issue_number=1)

    # Clearing labels explicitly with [] should be valid.
    valid_clear = UpdateIssueInput(repo="octocat/demo", issue_number=1, labels=[])
    assert valid_clear.labels == []


async def test_verify_auth_returns_user_and_scopes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/user"
        assert request.headers["Authorization"] == "Bearer test-token"
        return httpx.Response(
            200,
            headers={
                "X-OAuth-Scopes": "repo, read:user",
                "X-RateLimit-Remaining": "4998",
            },
            json={
                "login": "octocat",
                "name": "The Octocat",
                "html_url": "https://github.com/octocat",
                "public_repos": 8,
                "owned_private_repos": 2,
            },
        )

    async with GitHubClient(token="test-token", transport=httpx.MockTransport(handler)) as client:
        info = await client.verify_auth()

    assert info["authenticated"] is True
    assert info["login"] == "octocat"
    assert info["owned_private_repos"] == 2
    assert info["token_scopes"] == ["repo", "read:user"]
    assert info["rate_limit_remaining"] == "4998"


async def test_list_repo_issues_filters_pull_requests_and_paginates() -> None:
    page1 = [_issue_payload(i, f"PR {i}", is_pr=True) for i in range(1, 100)] + [
        _issue_payload(100, "Real issue 1", labels=["bug"])
    ]
    page2 = [
        _issue_payload(101, "Real issue 2"),
        _issue_payload(102, "PR 102", is_pr=True),
        _issue_payload(103, "Real issue 3"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/octocat/demo/issues"
        page = request.url.params.get("page")
        if page == "1":
            return httpx.Response(200, json=page1)
        if page == "2":
            return httpx.Response(200, json=page2)
        return httpx.Response(200, json=[])

    async with GitHubClient(token="test-token", transport=httpx.MockTransport(handler)) as client:
        issues = await client.list_repo_issues(
            RepoIssuesInput(repo="octocat/demo", state="open", limit=2)
        )

    assert len(issues) == 2
    assert [item["number"] for item in issues] == [100, 101]


async def test_get_all_open_issues_across_repos_groups_and_skips_pr_only_repos() -> None:
    repos_payload = [
        {
            "full_name": "octocat/private-app",
            "private": True,
            "html_url": "https://github.com/octocat/private-app",
            "has_issues": True,
            "open_issues_count": 2,
            "fork": False,
            "archived": False,
        },
        {
            "full_name": "octocat/pr-only-repo",
            "private": False,
            "html_url": "https://github.com/octocat/pr-only-repo",
            "has_issues": True,
            "open_issues_count": 1,
            "fork": False,
            "archived": False,
        },
        {
            "full_name": "octocat/empty-repo",
            "private": False,
            "html_url": "https://github.com/octocat/empty-repo",
            "has_issues": True,
            "open_issues_count": 0,
            "fork": False,
            "archived": False,
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user/repos":
            return httpx.Response(200, json=repos_payload)
        if request.url.path == "/repos/octocat/private-app/issues":
            return httpx.Response(
                200,
                json=[
                    _issue_payload(11, "Fix auth"),
                    _issue_payload(12, "Add tests"),
                ],
            )
        if request.url.path == "/repos/octocat/pr-only-repo/issues":
            return httpx.Response(200, json=[_issue_payload(5, "PR only", is_pr=True)])
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    async with GitHubClient(token="test-token", transport=httpx.MockTransport(handler)) as client:
        summary = await client.get_all_open_issues_across_repos()

    assert summary["total_accessible_repos_checked"] == 3
    assert summary["repos_with_open_issues"] == 1
    assert summary["total_open_issues"] == 2
    assert summary["repositories"][0]["repo"] == "octocat/private-app"
    assert summary["repositories"][0]["private"] is True


async def test_create_update_and_close_issue_lifecycle() -> None:
    calls: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, body))

        if request.method == "POST" and request.url.path == "/repos/octocat/demo/issues":
            return httpx.Response(
                201,
                json=_issue_payload(42, body["title"], labels=body.get("labels", [])),
            )

        if request.method == "GET" and request.url.path == "/repos/octocat/demo/issues/42":
            return httpx.Response(
                200,
                json=_issue_payload(42, "Created issue", labels=["bug", "triage"]),
            )

        if request.method == "PATCH" and request.url.path == "/repos/octocat/demo/issues/42":
            if body.get("state") == "closed":
                return httpx.Response(
                    200,
                    json={
                        **_issue_payload(42, "Updated title", state="closed"),
                        "state_reason": body.get("state_reason"),
                    },
                )
            return httpx.Response(
                200,
                json=_issue_payload(
                    42,
                    body.get("title", "Created issue"),
                    labels=body.get("labels", []),
                ),
            )

        if request.method == "POST" and request.url.path == "/repos/octocat/demo/issues/42/comments":
            return httpx.Response(
                201,
                json={
                    "id": 999,
                    "html_url": "https://github.com/octocat/demo/issues/42#issuecomment-999",
                    "user": {"login": "octocat"},
                    "body": body["body"],
                    "created_at": "2026-01-03T00:00:00Z",
                },
            )

        raise AssertionError(f"Unexpected call: {request.method} {request.url.path}")

    async with GitHubClient(token="test-token", transport=httpx.MockTransport(handler)) as client:
        created = await client.create_issue(
            CreateIssueInput(repo="octocat/demo", title="Created issue", labels=["bug"])
        )
        assert created["number"] == 42

        updated = await client.update_issue(
            UpdateIssueInput(
                repo="octocat/demo",
                issue_number=42,
                title="Updated title",
                add_labels=["priority"],
                remove_labels=["TRIAGE"],
                comment="Investigating now",
            )
        )
        assert updated["issue"]["labels"] == ["bug", "priority"]
        assert updated["comment_posted"]["body"] == "Investigating now"

        closed = await client.close_issue(
            CloseIssueInput(
                repo="octocat/demo",
                issue_number=42,
                comment="Duplicate of #10",
                state_reason="not_planned",
            )
        )
        assert closed["issue"]["state"] == "closed"
        assert closed["issue"]["state_reason"] == "not_planned"
        assert closed["closing_comment"]["body"] == "Duplicate of #10"


async def test_error_mapping_for_auth_rate_limit_and_not_found() -> None:
    def unauthorized(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Bad credentials"})

    async with GitHubClient(token="bad", transport=httpx.MockTransport(unauthorized)) as client:
        with pytest.raises(GitHubAPIError, match="401 Unauthorized"):
            await client.verify_auth()

    def rate_limited(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1767225600"},
            json={"message": "API rate limit exceeded"},
        )

    async with GitHubClient(token="ok", transport=httpx.MockTransport(rate_limited)) as client:
        with pytest.raises(GitHubRateLimitError, match="rate limit exceeded"):
            await client.verify_auth()

    def not_found(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    async with GitHubClient(token="ok", transport=httpx.MockTransport(not_found)) as client:
        with pytest.raises(GitHubAPIError, match="Not found \\(404\\)"):
            await client.get_issue("octocat/missing", 99)

    def unprocessable(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={"message": "Validation Failed", "errors": [{"field": "assignees"}]},
        )

    async with GitHubClient(token="ok", transport=httpx.MockTransport(unprocessable)) as client:
        with pytest.raises(GitHubValidationError, match="422 Unprocessable Entity"):
            await client.create_issue(CreateIssueInput(repo="octocat/demo", title="Test"))
