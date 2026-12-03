"""Async GitHub REST API client with Pydantic input validation and error handling."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

# Load .env relative to this file so stdio clients running from another cwd still find it.
PROJECT_DIR = Path(__file__).resolve().parent
ENV_PATH = PROJECT_DIR / ".env"

GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
PLACEHOLDER_TOKEN = "ghp_your_personal_access_token_here"
MAX_BODY_CHARS = 2000


class GitHubAPIError(Exception):
    """Base error raised for GitHub client and API failures."""


class GitHubConfigError(GitHubAPIError):
    """Raised when GITHUB_TOKEN is missing or still set to a placeholder."""


class GitHubValidationError(GitHubAPIError):
    """Raised when caller inputs fail validation before or during an API call."""


class GitHubRateLimitError(GitHubAPIError):
    """Raised when GitHub API rate limits are exceeded."""


def _validate_repo_slug(value: str) -> str:
    """Validate and normalize an 'owner/repo' repository slug."""
    cleaned = value.strip()
    if not REPO_PATTERN.match(cleaned):
        raise ValueError(
            f"Invalid repository format '{value}'. Expected 'owner/repo' "
            "(for example, 'octocat/hello-world')."
        )
    return cleaned


def _clean_optional_str_list(values: list[str] | None) -> list[str] | None:
    """Strip whitespace and drop empty entries from an optional string list."""
    if values is None:
        return None
    cleaned = [item.strip() for item in values if item and item.strip()]
    return cleaned


class RepoIssuesInput(BaseModel):
    """Validated parameters for listing issues in a single repository."""

    repo: str = Field(..., description="Repository in 'owner/repo' format.")
    state: Literal["open", "closed", "all"] = Field(
        default="open",
        description="Filter issues by state: 'open', 'closed', or 'all'.",
    )
    labels: list[str] | None = Field(
        default=None,
        description="Optional list of label names to filter by (AND match).",
    )
    limit: int = Field(
        default=30,
        ge=1,
        le=100,
        description="Maximum number of issues (excluding PRs) to return (1-100).",
    )

    @field_validator("repo")
    @classmethod
    def check_repo(cls, v: str) -> str:
        return _validate_repo_slug(v)

    @field_validator("labels")
    @classmethod
    def check_labels(cls, v: list[str] | None) -> list[str] | None:
        return _clean_optional_str_list(v)


class CreateIssueInput(BaseModel):
    """Validated parameters for creating a new GitHub issue."""

    repo: str = Field(..., description="Repository in 'owner/repo' format.")
    title: str = Field(..., min_length=1, max_length=256, description="Issue title.")
    body: str | None = Field(default=None, description="Optional Markdown body.")
    labels: list[str] | None = Field(default=None, description="Optional label names.")
    assignees: list[str] | None = Field(
        default=None, description="Optional GitHub usernames to assign."
    )

    @field_validator("repo")
    @classmethod
    def check_repo(cls, v: str) -> str:
        return _validate_repo_slug(v)

    @field_validator("title")
    @classmethod
    def check_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Issue title cannot be blank.")
        return cleaned

    @field_validator("labels", "assignees")
    @classmethod
    def check_lists(cls, v: list[str] | None) -> list[str] | None:
        return _clean_optional_str_list(v)


class UpdateIssueInput(BaseModel):
    """Validated parameters for updating or commenting on an existing issue."""

    repo: str = Field(..., description="Repository in 'owner/repo' format.")
    issue_number: int = Field(..., ge=1, description="Issue number (positive integer).")
    title: str | None = Field(default=None, max_length=256, description="New title.")
    body: str | None = Field(default=None, description="New Markdown body.")
    state: Literal["open", "closed"] | None = Field(
        default=None, description="Optionally change state to 'open' or 'closed'."
    )
    labels: list[str] | None = Field(
        default=None,
        description="Replace all labels with this exact list (pass [] to clear).",
    )
    add_labels: list[str] | None = Field(
        default=None, description="Labels to add without removing existing labels."
    )
    remove_labels: list[str] | None = Field(
        default=None, description="Labels to remove from the existing labels."
    )
    assignees: list[str] | None = Field(
        default=None,
        description="Replace assignees with this exact list (pass [] to clear).",
    )
    comment: str | None = Field(
        default=None, description="Optional comment to post on the issue."
    )

    @field_validator("repo")
    @classmethod
    def check_repo(cls, v: str) -> str:
        return _validate_repo_slug(v)

    @field_validator("title")
    @classmethod
    def check_title(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("If provided, title cannot be blank.")
        return cleaned

    @field_validator("comment")
    @classmethod
    def check_comment(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("If provided, comment cannot be blank.")
        return cleaned

    @field_validator("labels", "add_labels", "remove_labels", "assignees")
    @classmethod
    def check_lists(cls, v: list[str] | None) -> list[str] | None:
        return _clean_optional_str_list(v)

    @model_validator(mode="after")
    def validate_update_combination(self) -> UpdateIssueInput:
        if self.labels is not None and (
            self.add_labels is not None or self.remove_labels is not None
        ):
            raise ValueError(
                "Use either 'labels' (to replace all labels) OR 'add_labels'/'remove_labels', "
                "not both at the same time."
            )

        has_any_change = any(
            value is not None
            for value in (
                self.title,
                self.body,
                self.state,
                self.labels,
                self.add_labels,
                self.remove_labels,
                self.assignees,
                self.comment,
            )
        )
        if not has_any_change:
            raise ValueError(
                "Provide at least one field to update (title, body, state, labels, "
                "add_labels, remove_labels, assignees) or a comment."
            )
        return self


class CloseIssueInput(BaseModel):
    """Validated parameters for closing an issue."""

    repo: str = Field(..., description="Repository in 'owner/repo' format.")
    issue_number: int = Field(..., ge=1, description="Issue number to close.")
    comment: str | None = Field(
        default=None, description="Optional closing comment explaining why."
    )
    state_reason: Literal["completed", "not_planned"] = Field(
        default="completed",
        description="GitHub close reason: 'completed' or 'not_planned'.",
    )

    @field_validator("repo")
    @classmethod
    def check_repo(cls, v: str) -> str:
        return _validate_repo_slug(v)

    @field_validator("comment")
    @classmethod
    def check_comment(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


def load_github_token() -> str:
    """Load and validate GITHUB_TOKEN from .env or the environment."""
    load_dotenv(dotenv_path=ENV_PATH, override=False)
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise GitHubConfigError(
            f"GITHUB_TOKEN is not set. Create '{ENV_PATH}' (you can copy '.env.example') "
            "and add: GITHUB_TOKEN=your_personal_access_token"
        )
    if token == PLACEHOLDER_TOKEN or token.startswith("ghp_your_"):
        raise GitHubConfigError(
            f"GITHUB_TOKEN in '{ENV_PATH}' is still set to the example placeholder. "
            "Replace it with a real GitHub Personal Access Token."
        )
    return token


def _truncate_text(text: str | None, limit: int = MAX_BODY_CHARS) -> str:
    """Trim overly long issue bodies cleanly while preserving normal descriptions."""
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}\n... [truncated, {len(text) - limit} more chars]"


def format_issue(raw: dict[str, Any], include_body: bool = True) -> dict[str, Any]:
    """Normalize a raw GitHub issue JSON object into a concise dictionary."""
    issue_data: dict[str, Any] = {
        "number": raw["number"],
        "title": raw["title"],
        "state": raw["state"],
        "url": raw["html_url"],
        "author": raw.get("user", {}).get("login") if raw.get("user") else None,
        "labels": [label["name"] for label in raw.get("labels", [])],
        "assignees": [assignee["login"] for assignee in raw.get("assignees", [])],
        "comments_count": raw.get("comments", 0),
        "created_at": raw.get("created_at"),
        "updated_at": raw.get("updated_at"),
    }
    if raw.get("state_reason"):
        issue_data["state_reason"] = raw["state_reason"]
    if include_body:
        issue_data["body"] = _truncate_text(raw.get("body"))
    return issue_data


def _format_reset_time(reset_epoch: str | None) -> str:
    """Convert GitHub's X-RateLimit-Reset epoch header into a readable UTC timestamp."""
    if not reset_epoch or not reset_epoch.isdigit():
        return "unknown reset time"
    dt = datetime.fromtimestamp(int(reset_epoch), tz=UTC)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


class GitHubClient:
    """Async GitHub REST API client using Personal Access Token authentication."""

    def __init__(
        self,
        token: str | None = None,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = token.strip() if token else load_github_token()
        self._timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> GitHubClient:
        self._client = httpx.AsyncClient(
            base_url=GITHUB_API_BASE,
            timeout=self._timeout,
            transport=self._transport,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": GITHUB_API_VERSION,
                "User-Agent": "custom-github-issues-mcp/1.0",
            },
        )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the underlying httpx AsyncClient."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError(
                "GitHubClient must be used inside 'async with GitHubClient() as client:'"
            )
        return self._client

    def _raise_for_github_error(self, response: httpx.Response, context: str) -> None:
        """Translate HTTP error responses into clear, actionable exceptions."""
        status = response.status_code
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        gh_message = payload.get("message", response.text.strip() or "Unknown error")

        if status == 401:
            raise GitHubAPIError(
                f"GitHub authentication failed (401 Unauthorized) while {context}: "
                f"{gh_message}. Check that GITHUB_TOKEN in '.env' is valid and not expired."
            )

        if status in (403, 429):
            remaining = response.headers.get("X-RateLimit-Remaining")
            if status == 429 or remaining == "0" or "rate limit" in gh_message.lower():
                reset_str = _format_reset_time(response.headers.get("X-RateLimit-Reset"))
                raise GitHubRateLimitError(
                    f"GitHub API rate limit exceeded ({status}) while {context}. "
                    f"Limit resets at {reset_str}."
                )
            raise GitHubAPIError(
                f"Permission denied (403 Forbidden) while {context}: {gh_message}. "
                "Verify your PAT has the 'repo' scope (classic) or Issues Read/Write "
                "access (fine-grained) for this repository."
            )

        if status == 404:
            raise GitHubAPIError(
                f"Not found (404) while {context}. Verify that the repository name "
                "('owner/repo') and issue number exist, and that your token has access "
                "if the repository is private."
            )

        if status == 422:
            details = payload.get("errors", [])
            detail_text = f" Details: {details}" if details else ""
            raise GitHubValidationError(
                f"GitHub rejected the request (422 Unprocessable Entity) while {context}: "
                f"{gh_message}.{detail_text}"
            )

        raise GitHubAPIError(
            f"GitHub API error ({status}) while {context}: {gh_message}"
        )

    async def _request(
        self,
        method: str,
        endpoint: str,
        context: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Execute an HTTP request and handle network and API errors consistently."""
        client = self._ensure_client()
        try:
            response = await client.request(
                method=method,
                url=endpoint,
                params=params,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            raise GitHubAPIError(
                f"Request to GitHub timed out after {self._timeout}s while {context}."
            ) from exc
        except httpx.RequestError as exc:
            raise GitHubAPIError(
                f"Network error contacting GitHub while {context}: {exc}"
            ) from exc

        if response.status_code >= 400:
            self._raise_for_github_error(response, context)

        return response

    async def verify_auth(self) -> dict[str, Any]:
        """Verify PAT authentication by calling GET /user."""
        response = await self._request("GET", "/user", "verifying authenticated user")
        user = response.json()
        scopes_header = response.headers.get("X-OAuth-Scopes", "")
        scopes = [s.strip() for s in scopes_header.split(",") if s.strip()]

        return {
            "authenticated": True,
            "login": user.get("login"),
            "name": user.get("name"),
            "profile_url": user.get("html_url"),
            "public_repos": user.get("public_repos", 0),
            "owned_private_repos": user.get("owned_private_repos", 0),
            "token_scopes": scopes if scopes else ["(fine-grained PAT or no classic scope header)"],
            "rate_limit_remaining": response.headers.get("X-RateLimit-Remaining"),
        }

    async def list_accessible_repos(
        self,
        *,
        include_forks: bool = False,
        include_archived: bool = False,
        max_repos: int = 100,
    ) -> list[dict[str, Any]]:
        """List repositories accessible to the authenticated user (public + private)."""
        repos: list[dict[str, Any]] = []
        page = 1

        while len(repos) < max_repos:
            per_page = min(100, max_repos - len(repos))
            response = await self._request(
                "GET",
                "/user/repos",
                f"listing accessible repositories (page {page})",
                params={
                    "visibility": "all",
                    "affiliation": "owner,collaborator,organization_member",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": per_page,
                    "page": page,
                },
            )
            batch = response.json()
            if not batch:
                break

            for repo in batch:
                if not include_forks and repo.get("fork"):
                    continue
                if not include_archived and repo.get("archived"):
                    continue
                repos.append(repo)
                if len(repos) >= max_repos:
                    break

            if len(batch) < per_page:
                break
            page += 1

        return repos

    async def list_repo_issues(self, params: RepoIssuesInput) -> list[dict[str, Any]]:
        """List issues in a repository, filtering out pull requests."""
        issues: list[dict[str, Any]] = []
        page = 1

        # Fetch pages until we collect 'limit' real issues (excluding PRs).
        while len(issues) < params.limit:
            query: dict[str, Any] = {
                "state": params.state,
                "per_page": 100,
                "page": page,
                "sort": "updated",
                "direction": "desc",
            }
            if params.labels:
                query["labels"] = ",".join(params.labels)

            response = await self._request(
                "GET",
                f"/repos/{params.repo}/issues",
                f"listing {params.state} issues for '{params.repo}'",
                params=query,
            )
            batch = response.json()
            if not batch:
                break

            for item in batch:
                # GitHub's /issues endpoint includes pull requests with a 'pull_request' key.
                if "pull_request" in item:
                    continue
                issues.append(format_issue(item))
                if len(issues) >= params.limit:
                    break

            if len(batch) < 100:
                break
            page += 1

        return issues

    async def get_all_open_issues_across_repos(
        self,
        *,
        include_forks: bool = False,
        include_archived: bool = False,
        max_repos: int = 100,
        max_issues_per_repo: int = 30,
    ) -> dict[str, Any]:
        """Scan accessible repositories and return open issues grouped by repo."""
        all_repos = await self.list_accessible_repos(
            include_forks=include_forks,
            include_archived=include_archived,
            max_repos=max_repos,
        )

        # Skip repos that have issues disabled or zero open items (open_issues_count >= real issues).
        candidate_repos = [
            repo
            for repo in all_repos
            if repo.get("has_issues", True) and repo.get("open_issues_count", 0) > 0
        ]

        semaphore = asyncio.Semaphore(5)

        async def fetch_for_repo(
            repo_meta: dict[str, Any],
        ) -> tuple[dict[str, Any] | None, str | None]:
            full_name = repo_meta["full_name"]
            async with semaphore:
                try:
                    repo_issues = await self.list_repo_issues(
                        RepoIssuesInput(
                            repo=full_name,
                            state="open",
                            limit=max_issues_per_repo,
                        )
                    )
                except GitHubAPIError as exc:
                    logger.warning("Skipping repo %s: %s", full_name, exc)
                    return None, f"{full_name}: {exc}"

                if not repo_issues:
                    return None, None

                return (
                    {
                        "repo": full_name,
                        "private": bool(repo_meta.get("private", False)),
                        "repo_url": repo_meta.get("html_url"),
                        "open_issue_count": len(repo_issues),
                        "issues": repo_issues,
                    },
                    None,
                )

        results = await asyncio.gather(*(fetch_for_repo(r) for r in candidate_repos))

        grouped_repos: list[dict[str, Any]] = []
        warnings: list[str] = []
        total_open_issues = 0

        for repo_entry, warning in results:
            if warning:
                warnings.append(warning)
            if repo_entry:
                grouped_repos.append(repo_entry)
                total_open_issues += repo_entry["open_issue_count"]

        grouped_repos.sort(key=lambda item: (-item["open_issue_count"], item["repo"].lower()))

        summary: dict[str, Any] = {
            "total_accessible_repos_checked": len(all_repos),
            "candidate_repos_with_open_items": len(candidate_repos),
            "repos_with_open_issues": len(grouped_repos),
            "total_open_issues": total_open_issues,
            "repositories": grouped_repos,
        }
        if warnings:
            summary["warnings"] = warnings
        return summary

    async def get_issue(self, repo: str, issue_number: int) -> dict[str, Any]:
        """Fetch a single issue by number and ensure it is not a pull request."""
        validated_repo = _validate_repo_slug(repo)
        response = await self._request(
            "GET",
            f"/repos/{validated_repo}/issues/{issue_number}",
            f"fetching issue #{issue_number} in '{validated_repo}'",
        )
        raw = response.json()
        if "pull_request" in raw:
            raise GitHubValidationError(
                f"#{issue_number} in '{validated_repo}' is a Pull Request, not an Issue."
            )
        return raw

    async def create_issue(self, params: CreateIssueInput) -> dict[str, Any]:
        """Create a new issue in the target repository."""
        payload: dict[str, Any] = {"title": params.title}
        if params.body is not None:
            payload["body"] = params.body
        if params.labels:
            payload["labels"] = params.labels
        if params.assignees:
            payload["assignees"] = params.assignees

        response = await self._request(
            "POST",
            f"/repos/{params.repo}/issues",
            f"creating issue in '{params.repo}'",
            json_body=payload,
        )
        return format_issue(response.json())

    async def add_issue_comment(
        self, repo: str, issue_number: int, body: str
    ) -> dict[str, Any]:
        """Post a comment on an existing issue."""
        validated_repo = _validate_repo_slug(repo)
        response = await self._request(
            "POST",
            f"/repos/{validated_repo}/issues/{issue_number}/comments",
            f"posting comment on #{issue_number} in '{validated_repo}'",
            json_body={"body": body},
        )
        raw = response.json()
        return {
            "id": raw.get("id"),
            "url": raw.get("html_url"),
            "author": raw.get("user", {}).get("login") if raw.get("user") else None,
            "body": raw.get("body"),
            "created_at": raw.get("created_at"),
        }

    async def update_issue(self, params: UpdateIssueInput) -> dict[str, Any]:
        """Update fields, labels, assignees, and/or add a comment to an issue."""
        patch_payload: dict[str, Any] = {}

        if params.title is not None:
            patch_payload["title"] = params.title
        if params.body is not None:
            patch_payload["body"] = params.body
        if params.state is not None:
            patch_payload["state"] = params.state
        if params.assignees is not None:
            patch_payload["assignees"] = params.assignees

        if params.labels is not None:
            patch_payload["labels"] = params.labels
        elif params.add_labels is not None or params.remove_labels is not None:
            current = await self.get_issue(params.repo, params.issue_number)
            existing_labels = [lbl["name"] for lbl in current.get("labels", [])]
            remove_set = {lbl.lower() for lbl in (params.remove_labels or [])}
            updated_labels = [
                lbl for lbl in existing_labels if lbl.lower() not in remove_set
            ]
            existing_lower = {lbl.lower() for lbl in updated_labels}
            for new_lbl in params.add_labels or []:
                if new_lbl.lower() not in existing_lower:
                    updated_labels.append(new_lbl)
                    existing_lower.add(new_lbl.lower())
            patch_payload["labels"] = updated_labels

        updated_issue: dict[str, Any] | None = None
        if patch_payload:
            response = await self._request(
                "PATCH",
                f"/repos/{params.repo}/issues/{params.issue_number}",
                f"updating issue #{params.issue_number} in '{params.repo}'",
                json_body=patch_payload,
            )
            updated_issue = format_issue(response.json())

        posted_comment: dict[str, Any] | None = None
        if params.comment is not None:
            posted_comment = await self.add_issue_comment(
                params.repo, params.issue_number, params.comment
            )

        if updated_issue is None:
            raw_issue = await self.get_issue(params.repo, params.issue_number)
            updated_issue = format_issue(raw_issue)

        result: dict[str, Any] = {"issue": updated_issue}
        if posted_comment is not None:
            result["comment_posted"] = posted_comment
        return result

    async def close_issue(self, params: CloseIssueInput) -> dict[str, Any]:
        """Optionally post a closing comment and close the issue."""
        posted_comment: dict[str, Any] | None = None
        if params.comment:
            posted_comment = await self.add_issue_comment(
                params.repo, params.issue_number, params.comment
            )

        response = await self._request(
            "PATCH",
            f"/repos/{params.repo}/issues/{params.issue_number}",
            f"closing issue #{params.issue_number} in '{params.repo}'",
            json_body={
                "state": "closed",
                "state_reason": params.state_reason,
            },
        )
        result: dict[str, Any] = {"issue": format_issue(response.json())}
        if posted_comment is not None:
            result["closing_comment"] = posted_comment
        return result
