"""End-to-end stdio test client for server.py using the official MCP ClientSession."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = Path(__file__).resolve().parent / "server.py"


def _extract_text(result) -> str:
    """Extract text content from an MCP CallToolResult."""
    parts = [getattr(item, "text", str(item)) for item in result.content]
    return "\n".join(parts)


async def run_tests(test_repo: str | None, run_write_test: bool) -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_PATH)],
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            print("[PASS] Connected to server.py over stdio and initialized MCP session.")

            tools_response = await session.list_tools()
            tool_names = [tool.name for tool in tools_response.tools]
            print(f"[PASS] Discovered {len(tool_names)} tools: {tool_names}")

            # 1. Verify authentication tool
            auth_res = await session.call_tool("verify_github_auth", arguments={})
            auth_text = _extract_text(auth_res)
            print("\n--- verify_github_auth ---")
            print(auth_text)

            # 2. Cross-repo open issues scan (read-only)
            scan_res = await session.call_tool(
                "get_all_open_issues_across_repos",
                arguments={"max_repos": 20, "max_issues_per_repo": 10},
            )
            scan_data = json.loads(_extract_text(scan_res))
            print("\n--- get_all_open_issues_across_repos ---")
            print(
                f"Checked {scan_data.get('total_accessible_repos_checked')} repos, "
                f"found {scan_data.get('total_open_issues')} open issue(s)."
            )

            # 3. Single-repo list test (read-only)
            if test_repo:
                list_res = await session.call_tool(
                    "list_repo_issues",
                    arguments={"repo": test_repo, "state": "open", "limit": 5},
                )
                print(f"\n--- list_repo_issues ({test_repo}) ---")
                print(_extract_text(list_res))

            # 4. Optional full lifecycle write test (create -> update -> close)
            if test_repo and run_write_test:
                print(f"\n--- Running write lifecycle test on {test_repo} ---")
                create_res = await session.call_tool(
                    "create_issue",
                    arguments={
                        "repo": test_repo,
                        "title": "[MCP Test] Automated lifecycle check",
                        "body": "Created by test_mcp_stdio.py to verify create/update/close tools.",
                    },
                )
                created_payload = json.loads(_extract_text(create_res))
                print("Created:", json.dumps(created_payload, indent=2))

                if "error" in created_payload:
                    raise RuntimeError(f"create_issue failed: {created_payload['error']}")

                issue_number = created_payload["issue"]["number"]

                update_res = await session.call_tool(
                    "update_issue",
                    arguments={
                        "repo": test_repo,
                        "issue_number": issue_number,
                        "title": "[MCP Test] Updated lifecycle check",
                        "comment": "Updated via MCP update_issue tool.",
                    },
                )
                print("Updated:", _extract_text(update_res))

                close_res = await session.call_tool(
                    "close_issue",
                    arguments={
                        "repo": test_repo,
                        "issue_number": issue_number,
                        "comment": "Closing automated MCP test issue.",
                        "state_reason": "completed",
                    },
                )
                print("Closed:", _extract_text(close_res))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Test the GitHub Issues MCP server over stdio."
    )
    parser.add_argument(
        "--repo",
        help="Optional 'owner/repo' to test list_repo_issues (and write test if --write-test is set).",
    )
    parser.add_argument(
        "--write-test",
        action="store_true",
        help="Create, update, comment on, and close a real test issue in --repo.",
    )
    args = parser.parse_args()

    if args.write_test and not args.repo:
        parser.error("--write-test requires --repo owner/repo")

    asyncio.run(run_tests(args.repo, args.write_test))


if __name__ == "__main__":
    main()
