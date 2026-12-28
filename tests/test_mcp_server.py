"""Offline tests for the MCP server in mcp/server.py.

The server is a JSON-RPC dispatcher over stdin/stdout: nothing here opens a
socket or spawns a process. Tools are registered by hand and the input stream is
a fake so the request loop can be driven line by line.
"""
import asyncio
import io
import json
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp"))

import server as mcp


class EchoTool(mcp.MCPTool):
    def __init__(self):
        self.seen = []

    def get_definition(self):
        return mcp.ToolDefinition(
            name="echo",
            description="Echo the text back",
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        )

    async def execute(self, params):
        self.seen.append(params)
        return {"success": True, "text": params.get("text", "")}


class BoomTool(mcp.MCPTool):
    def get_definition(self):
        return mcp.ToolDefinition(name="boom", description="Always fails", input_schema={})

    async def execute(self, params):
        raise RuntimeError("kaboom")


class MemoryProvider(mcp.MCPResourceProvider):
    def get_resources(self):
        return [
            mcp.Resource(uri="mem://one", name="one", description="first", mime_type="text/plain"),
            mcp.Resource(uri="mem://two", name="two", description="second", mime_type="text/markdown"),
        ]

    async def read_resource(self, uri):
        return f"body of {uri}"


def run(coro):
    return asyncio.run(coro)


def request(method, params=None, id=1):
    return mcp.MCPRequest(id=id, method=method, params=params)


class ServerTestBase(unittest.TestCase):
    def setUp(self):
        self.server = mcp.UclawMCPServer()
        self.echo = EchoTool()
        self.server.register_tool(self.echo)
        self.server.register_tool(BoomTool())
        self.server.register_resource_provider(MemoryProvider())


class InitializeTests(ServerTestBase):
    def test_initialize_reports_protocol_and_capabilities(self):
        response = run(self.server.handle_request(request("initialize")))
        self.assertEqual(response.id, 1)
        self.assertEqual(response.result["protocolVersion"], "2024-11-05")
        self.assertEqual(response.result["capabilities"], self.server.capabilities)
        self.assertEqual(response.result["serverInfo"]["name"], "uc law-mcp")
        self.assertIsNone(response.error)


class ToolTests(ServerTestBase):
    def test_tools_list_describes_every_registered_tool(self):
        response = run(self.server.handle_request(request("tools/list")))
        names = sorted(t["name"] for t in response.result["tools"])
        self.assertEqual(names, ["boom", "echo"])
        echo = [t for t in response.result["tools"] if t["name"] == "echo"][0]
        self.assertEqual(echo["description"], "Echo the text back")
        self.assertIn("properties", echo["input_schema"])

    def test_tools_call_passes_arguments_and_wraps_the_result(self):
        response = run(
            self.server.handle_request(
                request("tools/call", {"name": "echo", "arguments": {"text": "hi"}})
            )
        )
        self.assertEqual(self.echo.seen, [{"text": "hi"}])
        content = response.result["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(json.loads(content[0]["text"]), {"success": True, "text": "hi"})

    def test_unknown_tool_is_an_invalid_params_error(self):
        response = run(
            self.server.handle_request(request("tools/call", {"name": "nope", "arguments": {}}))
        )
        self.assertEqual(response.error["code"], -32602)
        self.assertIn("nope", response.error["message"])

    def test_a_raising_tool_becomes_an_internal_error(self):
        response = run(
            self.server.handle_request(request("tools/call", {"name": "boom", "arguments": {}}))
        )
        self.assertEqual(response.error["code"], -32603)
        self.assertIn("kaboom", response.error["message"])


class ResourceTests(ServerTestBase):
    def test_resources_list_aggregates_providers(self):
        response = run(self.server.handle_request(request("resources/list")))
        uris = [r["uri"] for r in response.result["resources"]]
        self.assertEqual(uris, ["mem://one", "mem://two"])

    def test_resources_read_returns_the_body_and_mime_type(self):
        response = run(self.server.handle_request(request("resources/read", {"uri": "mem://two"})))
        contents = response.result["contents"][0]
        self.assertEqual(contents["text"], "body of mem://two")
        self.assertEqual(contents["mimeType"], "text/markdown")

    def test_unknown_resource_is_an_invalid_params_error(self):
        response = run(self.server.handle_request(request("resources/read", {"uri": "mem://nope"})))
        self.assertEqual(response.error["code"], -32602)


class MiscTests(ServerTestBase):
    def test_prompts_list_is_empty_but_valid(self):
        response = run(self.server.handle_request(request("prompts/list")))
        self.assertEqual(response.result, {"prompts": []})

    def test_ping_answers_with_an_empty_result(self):
        response = run(self.server.handle_request(request("ping")))
        self.assertEqual(response.result, {})
        self.assertIsNone(response.error)

    def test_unknown_method_is_method_not_found(self):
        response = run(self.server.handle_request(request("does/not/exist")))
        self.assertEqual(response.error["code"], -32601)
        self.assertIn("does/not/exist", response.error["message"])


class StreamTests(unittest.TestCase):
    def test_blank_line_is_end_of_input(self):
        server = mcp.UclawMCPServer()
        with unittest.mock.patch.object(sys, "stdin", io.StringIO("")):
            self.assertIsNone(run(server.read_message()))

    def test_a_valid_line_becomes_a_request(self):
        server = mcp.UclawMCPServer()
        line = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {"a": 1}})
        with unittest.mock.patch.object(sys, "stdin", io.StringIO(line + "\n")):
            parsed = run(server.read_message())
        self.assertEqual(parsed.id, 7)
        self.assertEqual(parsed.method, "ping")
        self.assertEqual(parsed.params, {"a": 1})

    def test_malformed_json_raises_a_parse_error(self):
        server = mcp.UclawMCPServer()
        with unittest.mock.patch.object(sys, "stdin", io.StringIO("{not json\n")):
            with self.assertRaises(mcp.JsonRpcParseError):
                run(server.read_message())

    def test_one_bad_line_does_not_end_the_session(self):
        server = mcp.UclawMCPServer()
        lines = "{broken\n" + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n"
        written = []

        async def fake_write(response):
            written.append(response)

        async def drive():
            with unittest.mock.patch.object(sys, "stdin", io.StringIO(lines)):
                with unittest.mock.patch.object(server, "write_message", fake_write):
                    await server.run()

        run(drive())
        self.assertEqual(len(written), 1, "the session must stop at end of input")
        self.assertEqual(written[0].error["code"], -32700)
        self.assertIsNone(written[0].id)
        self.assertEqual(written[0].error["message"], "Parse error")


if __name__ == "__main__":
    unittest.main()
