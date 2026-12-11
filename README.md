# MCP Filesystem Resume Matcher

This implementation replaces application-specific filesystem tools with one
sandboxed MCP server. It uses the MCP stdio transport and JSON-RPC 2.0. It has no
runtime dependencies; when `langgraph` is available, the agent compiles its
nodes into a real LangGraph `StateGraph`. Otherwise it runs the identical
state-machine nodes sequentially.

## Components

- `filesystem_mcp_server.py` — JSON-RPC/MCP server with tool and resource
  discovery, path sandboxing, structured errors, `watch_directory`, and
  `batch_process`.
- `matching_agent.py` — MCP client, four-node matching workflow, and CLI.
- `tests/test_mcp_integration.py` — protocol, security, discovery, watch,
  batch, and end-to-end agent scenarios.
- `workflow.mmd` — state-machine/workflow diagram for agent/MCP interaction.
- `demo_script.md` — 5–6 minute recording guide.

## Exposed MCP methods

| Method | Purpose |
| --- | --- |
| `initialize`, `ping` | Protocol negotiation and liveness |
| `tools/list`, `tools/call` | Standard MCP tool discovery and execution |
| `resources/list`, `resources/read` | Filesystem resource discovery and reading |
| `config/get` | Safe server configuration inspection |

Tools: `list_files`, `read_file`, `file_info`, `search_files`,
`watch_directory`, and `batch_process`.

## Run

From this directory:

```powershell
New-Item -ItemType Directory -Force resumes
"Python SQL and AWS experience" | Set-Content resumes\alice.txt
"Java Spring experience" | Set-Content resumes\bob.txt
python .\filesystem_mcp_server.py --root .\resumes
```

The server waits for newline-delimited JSON-RPC requests on standard input.
For the end-to-end agent:

```powershell
python .\matching_agent.py "Python SQL AWS" --resume-root .\resumes --top-k 2
```

## Test

```powershell
python -m unittest discover -s tests -v
```

## Error and security behavior

JSON-RPC parse and request errors use standard `-32700`, `-32600`, `-32601`,
and `-32602` status codes. Missing resources use `-32001`; unsupported text uses
`-32002`; unexpected server failures use `-32603`. Every path is resolved
under the configured root, including symlink checks, and batch failures are
reported per file without hiding partial results.

`watch_directory` is cursor-based polling. Call it with the returned `cursor`
as the next `since` value to monitor new or changed resumes.
