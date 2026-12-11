import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from filesystem_mcp_server import FilesystemMcpServer
from matching_agent import McpStdioClient, ResumeMatchingWorkflow


class FilesystemMcpServerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.server = FilesystemMcpServer(self.root)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_tools_and_resources_are_discoverable(self):
        (self.root / "resume.txt").write_text("Python SQL", encoding="utf-8")
        tools = self.server.dispatch("tools/list")["tools"]
        resources = self.server.dispatch("resources/list")["resources"]
        self.assertIn("batch_process", {tool["name"] for tool in tools})
        self.assertEqual(["filesystem:///resume.txt"], [item["uri"] for item in resources])

    def test_batch_process_reports_per_file_errors(self):
        (self.root / "good.txt").write_text("hello", encoding="utf-8")
        result = self.server.dispatch(
            "tools/call",
            {"name": "batch_process", "arguments": {"paths": ["good.txt", "missing.txt"]}},
        )["structuredContent"]
        self.assertEqual(1, len(result["results"]))
        self.assertEqual("missing.txt", result["errors"][0]["path"])

    def test_paths_cannot_escape_root(self):
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": "../secret.txt"}},
            }
        )
        self.assertEqual(-32602, response["error"]["code"])

    def test_json_rpc_errors_are_well_formed(self):
        response = self.server.handle(
            {"jsonrpc": "2.0", "id": 2, "method": "unknown", "params": {}}
        )
        self.assertEqual("2.0", response["jsonrpc"])
        self.assertEqual(-32601, response["error"]["code"])

    def test_watch_directory_detects_new_resume(self):
        cursor = time.time()
        time.sleep(0.01)
        (self.root / "new_resume.txt").write_text("Python", encoding="utf-8")
        result = self.server.watch_directory(pattern="*.txt", since=cursor, timeout=0)
        self.assertEqual(["new_resume.txt"], [event["path"] for event in result["events"]])

    def test_stdio_protocol_end_to_end(self):
        (self.root / "a.txt").write_text("Python", encoding="utf-8")
        command = [
            sys.executable,
            str(PROJECT_ROOT / "filesystem_mcp_server.py"),
            "--root",
            str(self.root),
        ]
        with McpStdioClient(command, "test-filesystem") as client:
            result = client.call_tool("read_file", {"path": "a.txt"})
            self.assertEqual("Python", result["content"])


class AgentWorkflowTests(unittest.TestCase):
    def test_agent_only_uses_mcp_for_resume_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "alice.txt").write_text("Python SQL AWS", encoding="utf-8")
            (root / "bob.txt").write_text("Java Spring", encoding="utf-8")
            command = [
                sys.executable,
                str(PROJECT_ROOT / "filesystem_mcp_server.py"),
                "--root",
                str(root),
            ]
            with McpStdioClient(command, "filesystem") as client:
                app = ResumeMatchingWorkflow({"filesystem": client}, top_k=1).compile()
                result = app.invoke(
                    {
                        "job_description": "Python SQL AWS engineer",
                        "resume_directory": ".",
                        "resume_pattern": "*.txt",
                        "top_k": 1,
                    }
                )
            self.assertEqual("alice.txt", result["matches"][0]["path"])
            self.assertGreater(result["matches"][0]["score"], 0.7)


if __name__ == "__main__":
    unittest.main()
