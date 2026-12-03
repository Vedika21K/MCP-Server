"""Offline unit tests for MCP tool registration and error formatting in server.py."""

from __future__ import annotations

import json
from typing import Any

import pytest

import server


class _StubGitHubClient:
    """Async context manager stub replacing GitHubClient for server tool tests."""

    async def __aenter__(self) -> _StubGitHubClient:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def verify_auth(self) -> dict[str, Any]:
        return {"authenticated": True, "login": "octocat"}

    async def list_repo_issues(self, params: Any) -> list[dict[str, Any]]:
        return [{"number": 1, "title": "Stub issue", "state": params.state}]

    async def get_all_open_issues_across_repos(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "total_accessible_repos_checked": 1,
            "repos_with_open_issues": 1,
            "total_open_issues": 1,
            "repositories": [{"repo": "octocat/demo", "open_issue_count": 1, "issues": []}],
        }

    async def create_issue(self, params: Any) -> dict[str, Any]:
        return {"number": 7, "title": params.title, "state": "open"}

    async def update_issue(self, params: Any) -> dict[str, Any]:
        return {"issue": {"number": params.issue_number, "title": params.title or "Updated"}}

    async def close_issue(self, params: Any) -> dict[str, Any]:
        return {
            "issue": {
                "number": params.issue_number,
                "state": "closed",
                "state_reason": params.state_reason,
            }
        }


async def test_mcp_server_registers_all_six_tools() -> None:
    tools = await server.mcp.list_tools()
    names = sorted(tool.name for tool in tools)
    assert names == [
        "close_issue",
        "create_issue",
        "get_all_open_issues_across_repos",
        "list_repo_issues",
        "update_issue",
        "verify_github_auth",
    ]


async def test_server_tools_return_structured_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "GitHubClient", lambda: _StubGitHubClient())

    auth_payload = json.loads(await server.verify_github_auth())
    assert auth_payload == {"authenticated": True, "login": "octocat"}

    listed_payload = json.loads(await server.list_repo_issues(repo="octocat/demo", state="open"))
    assert listed_payload["count"] == 1
    assert listed_payload["issues"][0]["number"] == 1

    scan_payload = json.loads(await server.get_all_open_issues_across_repos())
    assert scan_payload["total_open_issues"] == 1

    created_payload = json.loads(await server.create_issue(repo="octocat/demo", title="New bug"))
    assert created_payload["status"] == "created"
    assert created_payload["issue"]["number"] == 7

    updated_payload = json.loads(
        await server.update_issue(repo="octocat/demo", issue_number=7, title="Renamed")
    )
    assert updated_payload["status"] == "updated"

    closed_payload = json.loads(
        await server.close_issue(repo="octocat/demo", issue_number=7, state_reason="completed")
    )
    assert closed_payload["status"] == "closed"
    assert closed_payload["issue"]["state"] == "closed"


async def test_server_validation_error_returns_readable_json() -> None:
    raw = await server.list_repo_issues(repo="invalid-repo-name")
    payload = json.loads(raw)
    assert payload["error"] == "Validation error"
    assert any("owner/repo" in detail for detail in payload["details"])
