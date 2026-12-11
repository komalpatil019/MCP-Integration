#!/usr/bin/env python3
"""Resume-matching workflow that obtains all file access through MCP."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, TypedDict


class McpClientError(RuntimeError):
    pass


class McpStdioClient:
    """Small MCP stdio client for JSON-RPC 2.0 servers."""

    def __init__(self, command: list[str], name: str = "mcp"):
        self.name = name
        self.command = command
        self.process: subprocess.Popen[str] | None = None
        self.next_id = 1

    def __enter__(self) -> "McpStdioClient":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def start(self) -> None:
        self.process = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "matching-agent", "version": "1.0.0"},
            },
        )
        self.notify("notifications/initialized")

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        process = self.process
        if process is None or process.stdin is None or process.stdout is None:
            raise McpClientError(f"{self.name}: client is not started")
        request_id = self.next_id
        self.next_id += 1
        process.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
            + "\n"
        )
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            stderr = process.stderr.read() if process.stderr else ""
            raise McpClientError(f"{self.name}: MCP server stopped unexpectedly: {stderr.strip()}")
        try:
            response = json.loads(line)
        except json.JSONDecodeError as exc:
            raise McpClientError(f"{self.name}: malformed JSON-RPC response") from exc
        if response.get("id") != request_id:
            raise McpClientError(f"{self.name}: response ID did not match request")
        if "error" in response:
            error = response["error"]
            raise McpClientError(f"{self.name}: MCP error {error['code']}: {error['message']}")
        return response.get("result")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        process = self.process
        if process is None or process.stdin is None:
            raise McpClientError(f"{self.name}: client is not started")
        process.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n"
        )
        process.stdin.flush()

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise McpClientError(f"{self.name}: tool {name} failed")
        if "structuredContent" in result:
            return result["structuredContent"]
        content = result.get("content", [])
        if content and content[0].get("type") == "text":
            return json.loads(content[0]["text"])
        raise McpClientError(f"{self.name}: tool {name} returned no usable content")

    def close(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.process = None


class MatchState(TypedDict, total=False):
    job_description: str
    resume_directory: str
    resume_pattern: str
    top_k: int
    paths: list[str]
    documents: list[dict[str, Any]]
    matches: list[dict[str, Any]]
    report: str


class ResumeMatchingWorkflow:
    def __init__(self, mcp_clients: dict[str, McpStdioClient], top_k: int = 5):
        self.mcp_clients = mcp_clients
        self.top_k = top_k

    @property
    def filesystem(self) -> McpStdioClient:
        try:
            return self.mcp_clients["filesystem"]
        except KeyError as exc:
            raise McpClientError("A filesystem MCP server is required") from exc

    def discover_resumes(self, state: MatchState) -> MatchState:
        tools = self.filesystem.request("tools/list")["tools"]
        names = {tool["name"] for tool in tools}
        required = {"list_files", "batch_process"}
        if not required.issubset(names):
            raise McpClientError(f"Filesystem MCP is missing tools: {sorted(required - names)}")
        paths = self.filesystem.call_tool(
            "list_files",
            {
                "directory": state.get("resume_directory", "."),
                "pattern": state.get("resume_pattern", "*.txt"),
                "recursive": True,
            },
        )
        return {**state, "paths": paths}

    def load_documents(self, state: MatchState) -> MatchState:
        batch = self.filesystem.call_tool(
            "batch_process",
            {"paths": state.get("paths", []), "operation": "read", "max_chars": 100000},
        )
        if batch["errors"]:
            failed = ", ".join(error["path"] for error in batch["errors"])
            raise McpClientError(f"Could not process resume files: {failed}")
        return {**state, "documents": batch["results"]}

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-zA-Z][a-zA-Z0-9+#.-]{1,}", value.casefold())
            if token not in {
                "and", "are", "for", "from", "has", "have", "the", "that", "this",
                "with", "will", "your", "you", "our", "years", "year", "work",
            }
        }

    def rank_resumes(self, state: MatchState) -> MatchState:
        required = self._tokens(state["job_description"])
        ranked = []
        for document in state.get("documents", []):
            content_tokens = self._tokens(document["content"])
            overlap = required & content_tokens
            score = len(overlap) / len(required) if required else 0.0
            ranked.append(
                {
                    "path": document["path"],
                    "score": round(score, 4),
                    "matched_keywords": sorted(overlap),
                }
            )
        ranked.sort(key=lambda item: (-item["score"], item["path"].casefold()))
        return {**state, "matches": ranked[: state.get("top_k", self.top_k)]}

    def format_report(self, state: MatchState) -> MatchState:
        lines = ["Resume matches", "--------------"]
        for index, match in enumerate(state.get("matches", []), start=1):
            keywords = ", ".join(match["matched_keywords"]) or "none"
            lines.append(f"{index}. {match['path']} — {match['score']:.1%} ({keywords})")
        if not state.get("matches"):
            lines.append("No resumes were available.")
        return {**state, "report": "\n".join(lines)}

    def _run_sequentially(self, state: MatchState) -> MatchState:
        for node in (
            self.discover_resumes,
            self.load_documents,
            self.rank_resumes,
            self.format_report,
        ):
            state = node(state)
        return state

    def compile(self) -> Any:
        """Build a real LangGraph workflow when LangGraph is installed.

        The fallback intentionally mirrors the same four-node state machine so
        the example remains runnable in a dependency-free training environment.
        """
        try:
            from langgraph.graph import END, START, StateGraph
        except ImportError:
            return self

        graph = StateGraph(MatchState)
        graph.add_node("discover", self.discover_resumes)
        graph.add_node("load", self.load_documents)
        graph.add_node("rank", self.rank_resumes)
        graph.add_node("report", self.format_report)
        graph.add_edge(START, "discover")
        graph.add_edge("discover", "load")
        graph.add_edge("load", "rank")
        graph.add_edge("rank", "report")
        graph.add_edge("report", END)
        return graph.compile()

    def invoke(self, state: MatchState) -> MatchState:
        return self._run_sequentially(state)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Match resumes using a filesystem MCP server.")
    parser.add_argument("job_description", nargs="?", help="Job requirements as plain text.")
    parser.add_argument(
        "--job-file",
        type=Path,
        help="Read the job description locally for CLI convenience; resume I/O still uses MCP.",
    )
    parser.add_argument("--resume-root", type=Path, default=Path("resumes"))
    parser.add_argument("--resume-directory", default=".")
    parser.add_argument("--pattern", default="*.txt")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--server-script",
        type=Path,
        default=Path(__file__).with_name("filesystem_mcp_server.py"),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    description = args.job_description
    if args.job_file:
        description = args.job_file.read_text(encoding="utf-8")
    if not description:
        raise SystemExit("Provide a job description or --job-file.")

    command = [sys.executable, str(args.server_script), "--root", str(args.resume_root.resolve())]
    with McpStdioClient(command, "filesystem") as client:
        discovered = client.request("resources/list")["resources"]
        print(f"Discovered {len(discovered)} filesystem resources.", file=sys.stderr)
        app = ResumeMatchingWorkflow({"filesystem": client}, args.top_k).compile()
        result = app.invoke(
            {
                "job_description": textwrap.dedent(description),
                "resume_directory": args.resume_directory,
                "resume_pattern": args.pattern,
                "top_k": args.top_k,
            }
        )
    print(result["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
