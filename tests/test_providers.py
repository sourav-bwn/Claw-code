"""Offline tests for the key-based provider calls.

Each provider is exercised against a fake httpx client, so the request shape,
the response parsing and the error text are covered without a network call or a
real key.
"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

import httpx

import app as web_app


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class RecordingClient:
    """Fake httpx.AsyncClient: records the call, returns a canned response."""

    last = {}
    response = FakeResponse()

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None, params=None):
        RecordingClient.last = {
            "url": url,
            "headers": headers or {},
            "json": json or {},
            "params": params or {},
        }
        return RecordingClient.response


def run(coro):
    return asyncio.run(coro)


MESSAGES = [
    {"role": "system", "content": "be brief"},
    {"role": "user", "content": "hello"},
    {"role": "assistant", "content": "hi"},
]


class ClaudeTests(unittest.TestCase):
    def setUp(self):
        RecordingClient.response = FakeResponse(
            200, {"content": [{"text": "claude reply"}]}
        )

    def test_returns_the_text(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            reply = run(web_app.generate_claude_response(MESSAGES, "claude-x", "key"))
        self.assertEqual(reply, "claude reply")

    def test_error_status_is_reported(self):
        RecordingClient.response = FakeResponse(429, {})
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            reply = run(web_app.generate_claude_response(MESSAGES, "claude-x", "key"))
        self.assertEqual(reply, "⚠️ Claude error: 429")

    def test_request_shape(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            run(
                web_app.generate_claude_response(
                    MESSAGES, "claude-x", "secret", system_prompt="you are terse"
                )
            )
        sent = RecordingClient.last
        self.assertEqual(sent["headers"]["x-api-key"], "secret")
        self.assertEqual(sent["json"]["model"], "claude-x")
        self.assertEqual(sent["json"]["max_tokens"], 4096)
        self.assertEqual(sent["json"]["system"], "you are terse")
        self.assertNotIn(
            "system",
            [m["role"] for m in sent["json"]["messages"]],
            "system messages must not be forwarded inside the message list",
        )


class OpenAITests(unittest.TestCase):
    def setUp(self):
        RecordingClient.response = FakeResponse(
            200, {"choices": [{"message": {"content": "openai reply"}}]}
        )

    def test_returns_the_text(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            reply = run(web_app.generate_openai_response(MESSAGES, "gpt-x", "key"))
        self.assertEqual(reply, "openai reply")

    def test_error_status_is_reported(self):
        RecordingClient.response = FakeResponse(401, {})
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            reply = run(web_app.generate_openai_response(MESSAGES, "gpt-x", "key"))
        self.assertEqual(reply, "⚠️ OpenAI error: 401")

    def test_system_prompt_leads_the_message_list(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            run(
                web_app.generate_openai_response(
                    MESSAGES, "gpt-x", "secret", system_prompt="you are terse"
                )
            )
        sent = RecordingClient.last
        self.assertEqual(sent["headers"]["Authorization"], "Bearer secret")
        self.assertEqual(sent["json"]["messages"][0], {"role": "system", "content": "you are terse"})
        self.assertEqual([m["role"] for m in sent["json"]["messages"][1:]], ["user", "assistant"])


class GeminiTests(unittest.TestCase):
    def setUp(self):
        RecordingClient.response = FakeResponse(
            200, {"candidates": [{"content": {"parts": [{"text": "gemini reply"}]}}]}
        )

    def test_returns_the_text(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            reply = run(web_app.generate_gemini_response(MESSAGES, "gemini-x", "key"))
        self.assertEqual(reply, "gemini reply")

    def test_error_status_is_reported(self):
        RecordingClient.response = FakeResponse(400, {})
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            reply = run(web_app.generate_gemini_response(MESSAGES, "gemini-x", "key"))
        self.assertEqual(reply, "⚠️ Gemini error: 400")

    def test_request_shape_maps_roles_and_sends_the_key(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            run(web_app.generate_gemini_response(MESSAGES, "gemini-x", "secret"))
        sent = RecordingClient.last
        self.assertEqual(sent["params"]["key"], "secret")
        self.assertIn("gemini-x", sent["url"])
        roles = [c["role"] for c in sent["json"]["contents"]]
        self.assertEqual(roles, ["user", "model"])

    def test_system_message_goes_to_system_instruction(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            run(web_app.generate_gemini_response(MESSAGES, "gemini-x", "secret"))
        payload = RecordingClient.last["json"]
        self.assertEqual(
            payload["systemInstruction"], {"parts": [{"text": "be brief"}]}
        )
        self.assertNotIn(
            "be brief",
            [c["parts"][0]["text"] for c in payload["contents"]],
            "a system message must not also be sent as a turn",
        )

    def test_system_prompt_argument_goes_to_system_instruction(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            run(
                web_app.generate_gemini_response(
                    MESSAGES, "gemini-x", "secret", system_prompt="you are terse"
                )
            )
        payload = RecordingClient.last["json"]
        self.assertEqual(
            payload["systemInstruction"], {"parts": [{"text": "you are terse"}]}
        )

    def test_no_system_instruction_without_a_system_prompt(self):
        plain = [{"role": "user", "content": "hello"}]
        with mock.patch.object(web_app.httpx, "AsyncClient", RecordingClient):
            run(web_app.generate_gemini_response(plain, "gemini-x", "secret"))
        self.assertNotIn("systemInstruction", RecordingClient.last["json"])


if __name__ == "__main__":
    unittest.main()
