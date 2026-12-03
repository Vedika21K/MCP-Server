# Custom GitHub Issues MCP Server (Python / `stdio`)

A lightweight, modular **Model Context Protocol (MCP)** server built from scratch in Python using the official `mcp` 2.x SDK (`MCPServer`), `httpx`, `pydantic`, and `python-dotenv`. It runs locally over `stdio` (no Docker required) and authenticates with your GitHub Personal Access Token (PAT) to inspect and manage issues across both public and private repositories.

## Architecture

```text
MCP Host / AI Client (Claude Desktop, Cursor, VS Code, etc.)
        │
        │  JSON-RPC over stdin / stdout (no Docker, no HTTP port)
        ▼
  server.py  (MCPServer tool definitions & stderr logging)
        │
        │  Pydantic validation + async calls
        ▼
github_client.py  (httpx.AsyncClient + PAT auth + pagination + error handling)
        │
        │  HTTPS (Authorization: Bearer <GITHUB_TOKEN>)
        ▼
GitHub REST API (https://api.github.com)
```

## Project Structure

- `server.py` — `MCPServer` (`mcp` 2.x) exposing `@mcp.tool()` endpoints over `stdio`
- `github_client.py` — Async GitHub REST API wrapper, Pydantic input validators, pagination, and error handling
- `verify_github.py` — Standalone check for PAT authentication (`/user`), repo access, and cross-repo issue scanning
- `test_mcp_stdio.py` — End-to-end MCP `stdio` client test harness
- `requirements.txt` — Python dependencies (`mcp[cli]`, `httpx`, `python-dotenv`, `pydantic`)
- `.env.example` — Environment template for `GITHUB_TOKEN`
- `.gitignore` — Excludes `.env`, `.venv/`, and caches from Git

## Implemented MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `verify_github_auth` | Confirms PAT authentication via `GET /user` and reports scopes & rate limit |
| `list_repo_issues` | Lists `open`, `closed`, or `all` issues in `owner/repo` (filters out PRs) |
| `get_all_open_issues_across_repos` | Scans all accessible public & private repos and groups open issues by repo |
| `create_issue` | Creates a new issue with `title`, optional `body`, `labels`, and `assignees` |
| `update_issue` | Updates `title`, `body`, `state`, `labels`/`add_labels`/`remove_labels`, `assignees`, and/or posts a `comment` |
| `close_issue` | Closes an issue with an optional closing `comment` and `state_reason` |

## Quick Start

### 1. Create a Virtual Environment & Install Dependencies (Python 3.11+)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure Your GitHub Personal Access Token

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Generate a GitHub Personal Access Token:
   - **Fine-grained PAT (recommended):** GitHub -> Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens -> select target repositories (or All repositories) -> **Repository permissions -> Issues: Read and write** and **Metadata: Read-only**.
   - **Classic PAT:** GitHub -> Settings -> Developer settings -> Personal access tokens -> Tokens (classic) -> select the `repo` scope (needed for private repositories).
3. Paste the token into `.env`:
   ```env
   GITHUB_TOKEN=your_real_token_here
   ```

### 3. Verify GitHub Authentication

```powershell
python verify_github.py
```

### 4. Test the MCP Server Over `stdio`

Run the automated `stdio` test client:

```powershell
# Read-only verification
python test_mcp_stdio.py

# Include a single repo read test
python test_mcp_stdio.py --repo your-username/your-test-repo

# Optional: run full create -> update -> close lifecycle on a test repo
python test_mcp_stdio.py --repo your-username/your-test-repo --write-test
```

Or launch the interactive **MCP Inspector** (requires Node.js + `npx`):

```powershell
mcp dev server.py
```

### 5. Connect to an MCP Client

Point your MCP client configuration (using the full path to `.venv\Scripts\python.exe` so the virtual environment is always used) to `server.py`:

```json
{
  "mcpServers": {
    "github-issues": {
      "command": "E:\\Projects mysekf\\MCP server\\.venv\\Scripts\\python.exe",
      "args": ["E:\\Projects mysekf\\MCP server\\server.py"]
    }
  }
}
```

## Security Notes

- `GITHUB_TOKEN` is loaded from `.env` (gitignored) and never hardcoded.
- `server.py` logs strictly to `stderr` so `stdout` remains clean for MCP JSON-RPC frames.
- Error handlers translate 401, 403/429 rate-limit resets, 404, and 422 responses into human-readable messages without leaking secrets.
