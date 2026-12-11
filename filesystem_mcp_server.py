#!/usr/bin/env python3
"""Filesystem tools exposed through a JSON-RPC 2.0 MCP server.

The server uses MCP's newline-delimited JSON-RPC stdio transport.  No external
packages are required.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
import time
from pathlib import Path
from typing import Any


PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "filesystem-mcp"


class JsonRpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class FilesystemMcpServer:
    def __init__(self, root: str | os.PathLike[str], max_file_bytes: int = 2_000_000):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_file_bytes = max_file_bytes
        self.started_at = time.time()

    def _resolve(self, value: str = ".") -> Path:
        if not isinstance(value, str):
            raise JsonRpcError(-32602, "Path must be a string")
        candidate = (self.root / value).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise JsonRpcError(-32602, "Path escapes the configured filesystem root", value) from exc
        return candidate

    def list_files(self, directory: str = ".", pattern: str = "*", recursive: bool = True) -> list[str]:
        base = self._resolve(directory)
        if not base.exists():
            raise JsonRpcError(-32001, "Directory not found", directory)
        if not base.is_dir():
            raise JsonRpcError(-32602, "Expected a directory", directory)
        iterator = base.rglob(pattern) if recursive else base.glob(pattern)
        return sorted(
            str(path.relative_to(self.root))
            for path in iterator
            if path.is_file() and path.resolve().is_relative_to(self.root)
        )

    def read_file(self, path: str, max_chars: int = 100_000) -> dict[str, Any]:
        if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
            raise JsonRpcError(-32602, "max_chars must be a positive integer")
        target = self._resolve(path)
        if not target.exists() or not target.is_file():
            raise JsonRpcError(-32001, "File not found", path)
        if target.stat().st_size > self.max_file_bytes:
            raise JsonRpcError(-32602, "File exceeds configured size limit", path)
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise JsonRpcError(-32002, "File is not UTF-8 text", path) from exc
        return {
            "path": str(target.relative_to(self.root)),
            "content": text[:max_chars],
            "truncated": len(text) > max_chars,
            "characters": len(text),
        }

    def file_info(self, path: str) -> dict[str, Any]:
        target = self._resolve(path)
        if not target.exists() or not target.is_file():
            raise JsonRpcError(-32001, "File not found", path)
        stat = target.stat()
        return {
            "path": str(target.relative_to(self.root)),
            "size": stat.st_size,
            "modified": stat.st_mtime,
            "extension": target.suffix.lower(),
        }

    def search_files(
        self,
        query: str,
        directory: str = ".",
        pattern: str = "*",
        case_sensitive: bool = False,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        if not isinstance(query, str):
            raise JsonRpcError(-32602, "query must be a string")
        if not isinstance(max_results, int) or isinstance(max_results, bool) or max_results < 1:
            raise JsonRpcError(-32602, "max_results must be a positive integer")
        needle = query if case_sensitive else query.casefold()
        results: list[dict[str, Any]] = []
        for path in self.list_files(directory, pattern):
            document = self.read_file(path)
            content = document["content"]
            haystack = content if case_sensitive else content.casefold()
            if needle in haystack:
                results.append(
                    {
                        "path": path,
                        "occurrences": haystack.count(needle),
                        "score": 1.0,
                    }
                )
                if len(results) == max_results:
                    break
        return results

    def watch_directory(
        self,
        directory: str = ".",
        pattern: str = "*",
        since: float | None = None,
        timeout: float = 0.5,
        max_events: int = 100,
    ) -> dict[str, Any]:
        if (
            not isinstance(timeout, (int, float))
            or isinstance(timeout, bool)
            or timeout < 0
            or timeout > 60
        ):
            raise JsonRpcError(-32602, "timeout must be between 0 and 60 seconds")
        if (
            not isinstance(max_events, int)
            or isinstance(max_events, bool)
            or max_events < 1
            or max_events > 1000
        ):
            raise JsonRpcError(-32602, "max_events must be between 1 and 1000")
        base = self._resolve(directory)
        if not base.exists() or not base.is_dir():
            raise JsonRpcError(-32001, "Directory not found", directory)

        if since is not None:
            try:
                floor = float(since)
            except (TypeError, ValueError) as exc:
                raise JsonRpcError(-32602, "since must be a numeric timestamp") from exc
        else:
            floor = self.started_at
        deadline = time.monotonic() + timeout
        while True:
            events = []
            for target in base.rglob("*"):
                if (
                    target.is_file()
                    and fnmatch.fnmatch(target.name, pattern)
                    and target.resolve().is_relative_to(self.root)
                    and target.stat().st_mtime >= floor
                ):
                    events.append(
                        {
                            "event": "created_or_modified",
                            "path": str(target.relative_to(self.root)),
                            "modified": target.stat().st_mtime,
                        }
                    )
                    if len(events) == max_events:
                        break
            if events or time.monotonic() >= deadline:
                return {
                    "events": sorted(events, key=lambda item: item["modified"]),
                    "cursor": time.time(),
                    "timed_out": not events,
                }
            time.sleep(min(0.1, deadline - time.monotonic()))

    def batch_process(
        self,
        paths: list[str],
        operation: str = "read",
        max_chars: int = 100_000,
    ) -> dict[str, Any]:
        if operation not in {"read", "metadata"}:
            raise JsonRpcError(-32602, "operation must be 'read' or 'metadata'")
        if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
            raise JsonRpcError(-32602, "paths must be an array of strings")
        if len(paths) > 500:
            raise JsonRpcError(-32602, "A batch cannot exceed 500 paths")
        if not paths:
            return {"operation": operation, "results": [], "errors": []}

        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for path in paths:
            try:
                value = self.read_file(path, max_chars) if operation == "read" else self.file_info(path)
                results.append(value)
            except JsonRpcError as exc:
                errors.append({"path": path, "code": exc.code, "message": exc.message})
        return {"operation": operation, "results": results, "errors": errors}

    @staticmethod
    def tools() -> list[dict[str, Any]]:
        object_schema = {"type": "object"}
        return [
            {
                "name": "list_files",
                "description": "List files beneath a sandboxed directory.",
                "inputSchema": {
                    **object_schema,
                    "properties": {
                        "directory": {"type": "string", "default": "."},
                        "pattern": {"type": "string", "default": "*"},
                        "recursive": {"type": "boolean", "default": True},
                    },
                },
            },
            {
                "name": "read_file",
                "description": "Read a UTF-8 text file.",
                "inputSchema": {
                    **object_schema,
                    "properties": {
                        "path": {"type": "string"},
                        "max_chars": {"type": "integer", "minimum": 1, "default": 100000},
                    },
                    "required": ["path"],
                },
            },
            {
                "name": "file_info",
                "description": "Return safe file metadata.",
                "inputSchema": {
                    **object_schema,
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
            {
                "name": "search_files",
                "description": "Search text files for a query.",
                "inputSchema": {
                    **object_schema,
                    "properties": {
                        "query": {"type": "string"},
                        "directory": {"type": "string", "default": "."},
                        "pattern": {"type": "string", "default": "*"},
                        "case_sensitive": {"type": "boolean", "default": False},
                        "max_results": {"type": "integer", "minimum": 1, "maximum": 1000},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "watch_directory",
                "description": "Wait for newly created or modified files and return a polling cursor.",
                "inputSchema": {
                    **object_schema,
                    "properties": {
                        "directory": {"type": "string", "default": "."},
                        "pattern": {"type": "string", "default": "*"},
                        "since": {"type": "number"},
                        "timeout": {"type": "number", "default": 0.5},
                        "max_events": {"type": "integer", "minimum": 1, "maximum": 1000},
                    },
                },
            },
            {
                "name": "batch_process",
                "description": "Read or inspect multiple files in one MCP request.",
                "inputSchema": {
                    **object_schema,
                    "properties": {
                        "paths": {"type": "array", "items": {"type": "string"}},
                        "operation": {"type": "string", "enum": ["read", "metadata"]},
                        "max_chars": {"type": "integer", "minimum": 1},
                    },
                    "required": ["paths"],
                },
            },
        ]

    def resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": f"filesystem:///{path.replace(os.sep, '/')}",
                "name": Path(path).name,
                "mimeType": "text/plain",
            }
            for path in self.list_files()
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        prefix = "filesystem:///"
        if not uri.startswith(prefix):
            raise JsonRpcError(-32602, "Unsupported resource URI", uri)
        relative_path = uri[len(prefix) :]
        document = self.read_file(relative_path)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/plain",
                    "text": document["content"],
                }
            ]
        }

    def tool_call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(name, str):
            raise JsonRpcError(-32602, "Tool name must be a string")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise JsonRpcError(-32602, "arguments must be an object")
        implementations = {
            "list_files": self.list_files,
            "read_file": self.read_file,
            "file_info": self.file_info,
            "search_files": self.search_files,
            "watch_directory": self.watch_directory,
            "batch_process": self.batch_process,
        }
        if name not in implementations:
            raise JsonRpcError(-32601, f"Unknown tool: {name}")
        try:
            value = implementations[name](**arguments)
        except TypeError as exc:
            raise JsonRpcError(-32602, f"Invalid arguments for {name}", str(exc)) from exc
        return {
            "content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
            "structuredContent": value,
            "isError": False,
        }

    def dispatch(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise JsonRpcError(-32602, "params must be an object")
        if method == "initialize":
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"resources": {"listChanged": False}, "tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": "1.0.0"},
                "instructions": "All paths are relative to the configured filesystem root.",
            }
        if method == "notifications/initialized":
            return None
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tools()}
        if method == "tools/call":
            return self.tool_call(params.get("name", ""), params.get("arguments", {}))
        if method == "resources/list":
            return {"resources": self.resources()}
        if method == "resources/read":
            return self.read_resource(params.get("uri", ""))
        if method == "config/get":
            return {
                "root": str(self.root),
                "max_file_bytes": self.max_file_bytes,
                "protocol_version": PROTOCOL_VERSION,
            }
        raise JsonRpcError(-32601, f"Method not found: {method}")

    def handle(self, message: Any) -> dict[str, Any] | None:
        request_id = message.get("id") if isinstance(message, dict) else None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(request_id, -32600, "Invalid Request")
        if not isinstance(message.get("method"), str):
            return self._error(request_id, -32600, "Invalid Request")
        try:
            result = self.dispatch(message["method"], message.get("params"))
            if "id" not in message:
                return None
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except JsonRpcError as exc:
            if "id" not in message:
                return None
            return self._error(request_id, exc.code, exc.message, exc.data)
        except Exception as exc:
            print(f"Unhandled server error: {exc}", file=sys.stderr)
            if "id" not in message:
                return None
            return self._error(request_id, -32603, "Internal error")

    @staticmethod
    def _error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": request_id, "error": error}

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                response = self._error(None, -32700, "Parse error")
            else:
                response = self.handle(message)
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a filesystem MCP server over stdio.")
    parser.add_argument("--root", default=os.environ.get("FILESYSTEM_MCP_ROOT", "."))
    parser.add_argument(
        "--max-file-bytes",
        type=int,
        default=int(os.environ.get("FILESYSTEM_MCP_MAX_FILE_BYTES", "2000000")),
    )
    args = parser.parse_args()
    FilesystemMcpServer(args.root, args.max_file_bytes).serve_stdio()


if __name__ == "__main__":
    main()


