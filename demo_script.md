# 5–6 Minute Demo Script

## 0:00–0:30 — Assignment architecture

Show `workflow.mmd` and explain that the agent no longer opens resumes
directly. All resume discovery, reading, and metadata operations go through
the filesystem MCP server over JSON-RPC stdio.

## 0:30–1:30 — Start and inspect the MCP server

Create two text resumes under `resumes`:

```powershell
New-Item -ItemType Directory -Force resumes
"Python SQL AWS" | Set-Content resumes\alice.txt
"Java Spring" | Set-Content resumes\bob.txt
python .\filesystem_mcp_server.py --root .\resumes
```

Explain sandboxing, line-delimited JSON-RPC, and discovery. Terminate the
standalone server when finished.

## 1:30–2:30 — Resource and tool discovery

Run the integration tests with:

```powershell
python -m unittest discover -s tests -v
```

Call out the `tools/list`, `resources/list`, and `stdio end-to-end` scenarios.
Show that tools include `watch_directory` and `batch_process`.

## 2:30–3:45 — End-to-end matching agent

Run:

```powershell
python .\matching_agent.py "Python SQL AWS engineer" --resume-root .\resumes
```

Show resource discovery, list-files, batch read, deterministic ranking, and
the report. Mention that the same graph compiles as LangGraph when installed
and has a dependency-free equivalent fallback.

## 3:45–4:45 — New capabilities

Briefly show the `watch_directory` test and explain its `since` cursor.
Explain that `batch_process` reads many resumes in a single tool call and
returns per-file errors while preserving successful results.

## 4:45–5:30 — Production-readiness and summary

Show sandbox path checks, file-size limits, UTF-8 validation, JSON-RPC error
codes, and the four-node state machine. End by noting that a future database
or web-search MCP server can be added to the client's server registry without
coupling the matching workflow to that server's transport.
