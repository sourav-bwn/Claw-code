"""Offline tests for the CLI in python/cli.py.

Every network call is faked: the Ollama probe, the Ollama chat call and the
Gemini call. The Anthropic and OpenAI clients are stubs, so the tests need
neither keys nor the vendor packages.
"""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))

import httpx

import cli as uclaw


def run(coro):
    return asyncio.run(coro)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakeClient:
    """Stands in for httpx.AsyncClient."""

    response = FakeResponse()
    last = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, params=None, headers=None):
        FakeClient.last = {"url": url, "json": json or {}, "params": params or {}}
        if isinstance(FakeClient.response, Exception):
            raise FakeClient.response
        return FakeClient.response


class CLITestBase(unittest.TestCase):
    def setUp(self):
        FakeClient.response = FakeResponse()
        FakeClient.last = {}
        patcher = mock.patch.object(httpx, "AsyncClient", FakeClient)
        patcher.start()
        self.addCleanup(patcher.stop)


class DefaultModelTests(unittest.TestCase):
    def make(self, provider):
        with mock.patch.object(uclaw.UclawCLI, "_init_clients"):
            return uclaw.UclawCLI(provider=provider)

    def test_each_provider_has_its_default(self):
        self.assertEqual(self.make("ollama").model, "llama3.2")
        self.assertEqual(self.make("anthropic").model, "claude-sonnet-4-6")
        self.assertEqual(self.make("openai").model, "gpt-4o-mini")
        self.assertEqual(self.make("gemini").model, "gemini-2.0-flash")

    def test_an_unknown_provider_falls_back_to_llama(self):
        self.assertEqual(self.make("martian").model, "llama3.2")

    def test_an_explicit_model_wins(self):
        with mock.patch.object(uclaw.UclawCLI, "_init_clients"):
            self.assertEqual(uclaw.UclawCLI(provider="ollama", model="mistral").model, "mistral")


class OllamaProbeTests(unittest.TestCase):
    def test_a_200_from_ollama_counts_as_running(self):
        cli = uclaw.UclawCLI.__new__(uclaw.UclawCLI)
        with mock.patch.object(httpx, "get", return_value=FakeResponse(200)):
            self.assertTrue(cli.check_ollama())

    def test_a_refused_connection_counts_as_not_running(self):
        cli = uclaw.UclawCLI.__new__(uclaw.UclawCLI)
        with mock.patch.object(httpx, "get", side_effect=OSError("refused")):
            self.assertFalse(cli.check_ollama())

    def test_a_non_200_counts_as_not_running(self):
        cli = uclaw.UclawCLI.__new__(uclaw.UclawCLI)
        with mock.patch.object(httpx, "get", return_value=FakeResponse(500)):
            self.assertFalse(cli.check_ollama())

    def test_the_probe_does_not_shell_out(self):
        cli = uclaw.UclawCLI.__new__(uclaw.UclawCLI)
        with mock.patch.object(httpx, "get", return_value=FakeResponse(200)), \
                mock.patch.object(uclaw.subprocess, "run") as shell:
            cli.check_ollama()
        shell.assert_not_called()


class ChatRoutingTests(CLITestBase):
    def make(self, provider):
        with mock.patch.object(uclaw.UclawCLI, "_init_clients"):
            return uclaw.UclawCLI(provider=provider)

    def test_the_user_message_is_recorded_before_the_call(self):
        cli = self.make("ollama")
        cli.check_ollama = lambda: False
        reply = run(cli.chat("hello"))
        self.assertIn("Ollama is not running", reply)
        self.assertEqual(cli.messages[0], {"role": "user", "content": "hello"})

    def test_ollama_reply_is_appended_to_history(self):
        cli = self.make("ollama")
        cli.check_ollama = lambda: True
        FakeClient.response = FakeResponse(200, {"message": {"content": "hi there"}})
        reply = run(cli.chat("hello"))
        self.assertEqual(reply, "hi there")
        self.assertEqual(cli.messages[-1], {"role": "assistant", "content": "hi there"})

    def test_an_ollama_error_status_is_reported(self):
        cli = self.make("ollama")
        cli.check_ollama = lambda: True
        FakeClient.response = FakeResponse(500, {})
        self.assertEqual(run(cli.chat("hello")), "Error: 500")

    def test_a_provider_without_a_client_says_so(self):
        cli = self.make("anthropic")
        reply = run(cli.chat("hello"))
        self.assertIn("No provider available", reply)

    def test_gemini_without_a_key_asks_for_one(self):
        cli = self.make("gemini")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            reply = run(cli.chat("hello"))
        self.assertIn("GEMINI_API_KEY", reply)

    def test_gemini_network_failure_is_reported_not_raised(self):
        cli = self.make("gemini")
        FakeClient.response = OSError("no route to host")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "key"}):
            reply = run(cli.chat("hello"))
        self.assertIn("Error connecting to Gemini", reply)

    def test_gemini_success_records_the_reply(self):
        cli = self.make("gemini")
        FakeClient.response = FakeResponse(
            200, {"candidates": [{"content": {"parts": [{"text": "gemini says hi"}]}}]}
        )
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "key"}):
            reply = run(cli.chat("hello"))
        self.assertEqual(reply, "gemini says hi")
        self.assertEqual(cli.messages[-1]["content"], "gemini says hi")
        self.assertEqual(FakeClient.last["params"]["key"], "key")

    def test_gemini_error_status_is_reported(self):
        cli = self.make("gemini")
        FakeClient.response = FakeResponse(429, {})
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "key"}):
            self.assertEqual(run(cli.chat("hello")), "Error: 429")

    def test_anthropic_failure_is_reported_not_raised(self):
        cli = self.make("anthropic")
        cli.anthropic_client = mock.Mock()
        cli.anthropic_client.messages.create.side_effect = RuntimeError("boom")
        reply = run(cli.chat("hello"))
        self.assertIn("Error calling Anthropic", reply)

    def test_anthropic_success_records_the_reply(self):
        cli = self.make("anthropic")
        cli.anthropic_client = mock.Mock()
        cli.anthropic_client.messages.create.return_value = mock.Mock(
            content=[mock.Mock(text="claude says hi")]
        )
        reply = run(cli.chat("hello"))
        self.assertEqual(reply, "claude says hi")
        self.assertEqual(cli.messages[-1]["content"], "claude says hi")

    def test_openai_failure_is_reported_not_raised(self):
        cli = self.make("openai")
        cli.openai_client = mock.Mock()
        cli.openai_client.chat.completions.create.side_effect = RuntimeError("boom")
        reply = run(cli.chat("hello"))
        self.assertIn("Error calling OpenAI", reply)

    def test_openai_success_records_the_reply(self):
        cli = self.make("openai")
        cli.openai_client = mock.Mock()
        cli.openai_client.chat.completions.create.return_value = mock.Mock(
            choices=[mock.Mock(message=mock.Mock(content="gpt says hi"))]
        )
        self.assertEqual(run(cli.chat("hello")), "gpt says hi")


class HistoryTests(unittest.TestCase):
    def test_clear_empties_the_conversation(self):
        cli = uclaw.UclawCLI.__new__(uclaw.UclawCLI)
        cli.messages = [{"role": "user", "content": "x"}]
        cli.clear()
        self.assertEqual(cli.messages, [])


if __name__ == "__main__":
    unittest.main()
