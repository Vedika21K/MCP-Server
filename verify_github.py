"""Standalone verification script for github_client.py (Step 3 check)."""

from __future__ import annotations

import asyncio
import json

from github_client import GitHubAPIError, GitHubClient


async def main() -> None:
    print("1. Verifying GitHub PAT authentication via GET /user ...")
    try:
        async with GitHubClient() as client:
            auth_info = await client.verify_auth()
            print(json.dumps(auth_info, indent=2))

            print("\n2. Checking accessible repositories (up to 10) ...")
            repos = await client.list_accessible_repos(max_repos=10)
            for repo in repos:
                visibility = "private" if repo.get("private") else "public"
                print(
                    f"   - {repo['full_name']} ({visibility}, "
                    f"open_issues_count={repo.get('open_issues_count', 0)})"
                )

            print("\n3. Running read-only cross-repo open issues scan ...")
            summary = await client.get_all_open_issues_across_repos(
                max_repos=25, max_issues_per_repo=10
            )
            print(
                f"   Checked {summary['total_accessible_repos_checked']} repos; "
                f"found {summary['total_open_issues']} open issues across "
                f"{summary['repos_with_open_issues']} repo(s)."
            )
    except GitHubAPIError as exc:
        print(f"\n[ERROR] {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
