"""Custom GitHub Issues MCP Server running locally over stdio via MCPServer (mcp 2.x)."""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from github_client import (
    CloseIssueInput,
    CreateIssueInput,
    GitHubAPIError,
    GitHubClient,
    RepoIssuesInput,
    UpdateIssueInput,
)

# IMPORTANT: Never log or print to stdout in a stdio MCP server.
# stdout is reserved exclusively for JSON-RPC protocol messages.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("github-issues-mcp")

mcp = MCPServer("github-issues-mcp")


def _to_json(data: Any) -> str:
    """Serialize tool output cleanly as readable JSON for the MCP client."""
    return json.dumps(data, indent=2, ensure_ascii=False)


def _format_error(exc: Exception) -> str:
    """Convert Pydantic validation or GitHub API errors into clear messages."""
    if isinstance(exc, ValidationError):
        issues = [
            f"{'.'.join(str(part) for part in err['loc']) or 'input'}: {err['msg']}"
            for err in exc.errors()
        ]
        return _to_json({"error": "Validation error", "details": issues})

    if isinstance(exc, GitHubAPIError):
        return _to_json({"error": str(exc)})

    logger.exception("Unexpected error in MCP tool")
    return _to_json({"error": f"Unexpected server error: {exc}"})


@mcp.tool()
async def verify_github_auth() -> str:
    """Verify GitHub PAT authentication by querying the authenticated /user endpoint.

    Returns the signed-in GitHub username, repo counts, token scopes, and remaining rate limit.
    """
    try:
        async with GitHubClient() as client:
            result = await client.verify_auth()
        return _to_json(result)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def list_repo_issues(
    repo: str,
    state: Literal["open", "closed", "all"] = "open",
    labels: list[str] | None = None,
    limit: int = 30,
) -> str:
    """List issues in a specific GitHub repository, automatically excluding pull requests.

    Args:
        repo: Repository in 'owner/repo' format (e.g. 'octocat/hello-world').
        state: Issue state filter: 'open', 'closed', or 'all'.
        labels: Optional list of label names to filter by (AND match).
        limit: Maximum number of issues to return (1-100, default 30).
    """
    try:
        params = RepoIssuesInput(repo=repo, state=state, labels=labels, limit=limit)
        async with GitHubClient() as client:
            issues = await client.list_repo_issues(params)
        return _to_json(
            {
                "repo": params.repo,
                "state": params.state,
                "count": len(issues),
                "issues": issues,
            }
        )
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def get_all_open_issues_across_repos(
    include_forks: bool = False,
    include_archived: bool = False,
    max_repos: int = 100,
    max_issues_per_repo: int = 30,
) -> str:
    """Scan all accessible public and private repos and return open issues grouped by repo.

    Use this to answer questions like 'Which issues are still open across all my repos?'.
    Pull requests are automatically filtered out.

    Args:
        include_forks: Whether to include forked repositories (default False).
        include_archived: Whether to include archived repositories (default False).
        max_repos: Maximum number of recently updated repos to check (1-200, default 100).
        max_issues_per_repo: Maximum open issues to return per repository (1-100, default 30).
    """
    try:
        bounded_repos = max(1, min(max_repos, 200))
        bounded_issues = max(1, min(max_issues_per_repo, 100))
        async with GitHubClient() as client:
            summary = await client.get_all_open_issues_across_repos(
                include_forks=include_forks,
                include_archived=include_archived,
                max_repos=bounded_repos,
                max_issues_per_repo=bounded_issues,
            )
        return _to_json(summary)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def create_issue(
    repo: str,
    title: str,
    body: str | None = None,
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
) -> str:
    """Create a new issue in a GitHub repository.

    Args:
        repo: Target repository in 'owner/repo' format.
        title: Title of the new issue.
        body: Optional Markdown description for the issue.
        labels: Optional list of label names to attach.
        assignees: Optional list of GitHub usernames to assign.
    """
    try:
        params = CreateIssueInput(
            repo=repo,
            title=title,
            body=body,
            labels=labels,
            assignees=assignees,
        )
        async with GitHubClient() as client:
            created = await client.create_issue(params)
        return _to_json({"status": "created", "repo": params.repo, "issue": created})
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def update_issue(
    repo: str,
    issue_number: int,
    title: str | None = None,
    body: str | None = None,
    state: Literal["open", "closed"] | None = None,
    labels: list[str] | None = None,
    add_labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
    assignees: list[str] | None = None,
    comment: str | None = None,
) -> str:
    """Update an existing GitHub issue and/or post a comment on it.

    Args:
        repo: Repository in 'owner/repo' format.
        issue_number: Positive issue number to update.
        title: Optional new title.
        body: Optional new Markdown body.
        state: Optional new state ('open' or 'closed').
        labels: Replace all labels with this exact list (do not combine with add/remove_labels).
        add_labels: Labels to add while keeping existing labels.
        remove_labels: Labels to remove from existing labels.
        assignees: Replace assignees with this exact list (pass [] to clear).
        comment: Optional comment text to post on the issue.
    """
    try:
        params = UpdateIssueInput(
            repo=repo,
            issue_number=issue_number,
            title=title,
            body=body,
            state=state,
            labels=labels,
            add_labels=add_labels,
            remove_labels=remove_labels,
            assignees=assignees,
            comment=comment,
        )
        async with GitHubClient() as client:
            result = await client.update_issue(params)
        return _to_json({"status": "updated", "repo": params.repo, **result})
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def close_issue(
    repo: str,
    issue_number: int,
    comment: str | None = None,
    state_reason: Literal["completed", "not_planned"] = "completed",
) -> str:
    """Close an open GitHub issue, optionally posting a closing comment first.

    Args:
        repo: Repository in 'owner/repo' format.
        issue_number: Positive issue number to close.
        comment: Optional explanation comment posted right before closing.
        state_reason: Reason for closing: 'completed' (default) or 'not_planned'.
    """
    try:
        params = CloseIssueInput(
            repo=repo,
            issue_number=issue_number,
            comment=comment,
            state_reason=state_reason,
        )
        async with GitHubClient() as client:
            result = await client.close_issue(params)
        return _to_json({"status": "closed", "repo": params.repo, **result})
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


if __name__ == "__main__":
    logger.info("Starting github-issues-mcp server over stdio...")
    mcp.run(transport="stdio")
