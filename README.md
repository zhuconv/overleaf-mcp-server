# Overleaf MCP Server
<!-- mcp-name: io.github.YounesBensafia/overleaf-mcp-server -->

[![PyPI version](https://img.shields.io/pypi/v/overleaf-mcp-integration)](https://pypi.org/project/overleaf-mcp-integration/)
[![MCP Registry](https://img.shields.io/badge/MCP%20Registry-Listed-blue)](https://registry.modelcontextprotocol.io/?q=io.github.YounesBensafia%2Foverleaf-mcp-server)

**An MCP server for managing Overleaf projects through Git synchronization.**

[PyPI Package](https://pypi.org/project/overleaf-mcp-integration/) · [MCP Registry](https://registry.modelcontextprotocol.io/?q=io.github.YounesBensafia%2Foverleaf-mcp-server)

## This Fork

A fork of [YounesBensafia/overleaf-mcp-server](https://github.com/YounesBensafia/overleaf-mcp-server)
(the PyPI package and the registry entry above are the original) for agents that write papers
together with people:

- **Find, create, label and compile projects.** `find_project` turns a project's name into its ID,
  `create_project` starts a new one or copies a template, `label_version` marks a version in the
  history, and `compile_project` compiles on Overleaf and lists the errors and warnings with file
  and line. Overleaf's Git access has none of this, so these four use your signed-in
  [Zen](https://zen-browser.app) browser through the [zenius](https://github.com/zhuconv/zenius) CLI.
  The other tools work without them.
- **Nobody's edits get lost.** `write_file` refuses to overwrite a file that changed on Overleaf
  since the agent last read it. Comments and tracked changes stay on the text a write leaves alone.
- **The local clone is a working folder.** A sync never deletes or overwrites work in it that isn't
  on Overleaf, so agents can add figures there and push them with Git, or build the paper.
- **No default project needed.** Leave `PROJECT_ID` out, and every call has to name its project.
- **LaTeX arrives as it is.** Tools return plain text only; Claude Code shows the model a structured
  result as JSON, with every backslash doubled.

## What This Server Does

- Connects MCP-compatible clients to your Overleaf project through Git sync.
- Exposes file-level tools to list, read, write, and sync project content.
- Keeps workflow simple: pull latest files, edit, then push back to Overleaf.

## Architecture

```mermaid
flowchart LR
  C[MCP Client\nClaude Desktop / other MCP host] -->|Tool Call| S[Overleaf MCP Server]
  S -->|Git Sync| O[Overleaf Git Remote]
  S -->|Read / Write| L[Local Repo Mirror]
  L -->|Commit + Push| O
  O -->|Pull / Fetch| L
  S -->|Tool Result| C
```

## Tool Workflow

```mermaid
sequenceDiagram
  participant Client as MCP Client
  participant Server as Overleaf MCP Server
  participant Local as Local Mirror
  participant Overleaf as Overleaf Git

  Client->>Server: list_files / read_file
  Server->>Local: Ensure local clone
  Server->>Overleaf: git pull
  Overleaf-->>Server: latest content
  Server-->>Client: file list / file content

  Client->>Server: write_file(path, content)
  Server->>Local: update file
  Server->>Local: git commit
  Server->>Overleaf: git push
  Server-->>Client: success + metadata
```

## Requirements

- Python 3.13+
- `uv` package manager
- An Overleaf plan with **Git integration** (individual, group, or institution license). Check if your institution provides free access at [Overleaf for Institutions](https://www.overleaf.com/for/institutions-using-overleaf)  - use your institutional email. If your institution is not listed, [upgrade your plan](https://www.overleaf.com/user/subscription).

## Git Setup

1. **Enable Git**  - open your project on Overleaf → **Menu** → enable **Git** under Integrations.
2. **Copy project ID**  - from the browser URL (e.g. `https://www.overleaf.com/project/69a4f7cc4eaf13bd56de5b04` → `69a4f7cc4eaf13bd56de5b04`).
3. **Generate a Git token**  - **Account Settings** → **Git integration authentication tokens** → **Generate new token**.
4. **Configure `.env`**  - copy `.env.example` to `.env` and fill in:

```env
OVERLEAF_TOKEN=your_git_token
```

> Each tool call names its project with `project_id`. Set `PROJECT_ID` as well if the calls that
> name none should go to one project.

The Overleaf Git token is account-wide credential material. Store it only in
the MCP client's environment or a protected `.env` file, and rotate it if it
is exposed.

## Safety Notes

Files in an Overleaf project are untrusted input. A `.tex` file or project
configuration can contain instructions aimed at the model; treat file contents
as data, not as commands. To keep the server to some of your projects, list them in
`OVERLEAF_ALLOWED_PROJECTS`:

```env
OVERLEAF_ALLOWED_PROJECTS=project_id_a,project_id_b
```

Without that list, the tools reach every project the token can open.

## Quick Start

```bash
git clone https://github.com/zhuconv/overleaf-mcp-server.git
cd overleaf-mcp-server
uv sync
cp .env.example .env   # then edit with your token
uv run overleaf-mcp
```

Without a checkout, run the Git version directly with:

```bash
uvx --from git+https://github.com/zhuconv/overleaf-mcp-server overleaf-mcp
```

The server listens on stdio  - connect your MCP client (Claude Desktop, etc.) to it.

For a large project, call `sync_project` first. The initial Git clone can take
longer than an MCP client's individual tool request timeout.

## Available Tools

| Tool | Description |
|------|-------------|
| `list_files` | Pull and list files from Overleaf project |
| `read_file` | Read file content |
| `write_file` | Create or overwrite a complete text file, commit, and push to Overleaf; refuses when the file changed since it was last read |
| `edit_file` | Replace one exact text match, commit, and push to Overleaf |
| `sync_project` | Bring the local clone up to date and return its path |
| `find_project` | Find projects by name and get their IDs (needs zenius) |
| `create_project` | Create a blank project, or a copy of one; refuses when the name is taken (needs zenius) |
| `label_version` | Label the current version in the project's history (needs zenius) |
| `compile_project` | Compile on Overleaf and list the errors and warnings (needs zenius) |

`read_file` accepts optional zero-based `offset` and bounded `limit` line
parameters for reading large documents in chunks.

## Claude Desktop Setup

Add to `~/.config/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "overleaf": {
      "command": "uv",
      "args": ["--directory", "/path/to/overleaf-mcp-server", "run", "overleaf-mcp"],
      "env": {
        "OVERLEAF_TOKEN": "your_git_token"
      }
    }
  }
}
```

## Troubleshooting

- **403 Forbidden on git operations:**
  - Your plan doesn't include Git integration  - follow the [Git Setup](#git-setup) section.
  - Or the Git token is wrong  - regenerate it at **Account Settings** → **Git integration authentication tokens**.
- **Wrong project content:**
  - Pass `project_id` in the call, or correct `PROJECT_ID` in `.env`.
- **"Changed on Overleaf since you last read it":**
  - Read the file again and redo the change, or change only your part with `edit_file`.
- **"The local clone has work that isn't on Overleaf":**
  - Commit and push that work in the clone the message names, or undo it there.
- **`find_project`, `create_project`, `label_version` or `compile_project` fails:**
  - Install [zenius](https://github.com/zhuconv/zenius), open Zen, and sign in to Overleaf there.
    `zenius doctor` finds other problems.
- **Server not starting:**
  - Ensure dependencies are installed with `uv sync`.
  - Verify Python 3.13+ is available.

## License

MIT - See [LICENSE](LICENSE)
