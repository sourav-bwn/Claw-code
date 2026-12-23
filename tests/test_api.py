"""Offline tests for the Uclaw web API.

The model providers are either stubbed or exercised through their
missing-key / connection-failure paths, so nothing here touches the network.
"""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

import httpx
from fastapi.testclient import TestClient

import app as web_app


def _run(coro):
    return asyncio.run(coro)


class ApiTestBase(unittest.TestCase):
    def setUp(self):
        web_app.sessions.clear()
        self.client = TestClient(web_app.app)

    def tearDown(self):
        web_app.sessions.clear()


class TestSessionLifecycle(ApiTestBase):
    def test_create_then_list_then_delete(self):
        created = self.client.post("/api/sessions", params={"model": "codellama"}).json()
        session_id = created["id"]
        self.assertEqual(created["model"], "codellama")
        self.assertEqual(created["message_count"], 0)

        listed = self.client.get("/api/sessions").json()
        self.assertEqual([s["id"] for s in listed], [session_id])

        self.assertEqual(
            self.client.delete(f"/api/sessions/{session_id}").json(), {"status": "ok"}
        )
        self.assertEqual(self.client.get("/api/sessions").json(), [])

    def test_delete_of_unknown_session_still_reports_ok(self):
        self.assertEqual(self.client.delete("/api/sessions/nope").json(), {"status": "ok"})


class TestChatRoute(ApiTestBase):
    def test_chat_creates_a_session_and_records_both_messages(self):
        with mock.patch.object(
            web_app, "generate_response", new=mock.AsyncMock(return_value="hello there")
        ):
            resp = self.client.post(
                "/api/chat",
                json={"message": "hi", "session_id": "chat-one", "model": "llama3.2"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["session_id"], "chat-one")
        self.assertEqual(body["message"], "hello there")
        self.assertEqual(body["provider"], "ollama")
        self.assertEqual(body["usage"], {"total_tokens": len("hello there") // 4})

        session = web_app.sessions["chat-one"]
        self.assertEqual([m["role"] for m in session["messages"]], ["user", "assistant"])
        self.assertEqual(session["messages"][0]["content"], "hi")

    def test_chat_reuses_an_existing_session(self):
        with mock.patch.object(
            web_app, "generate_response", new=mock.AsyncMock(return_value="again")
        ):
            self.client.post("/api/chat", json={"message": "one", "session_id": "reuse"})
            self.client.post("/api/chat", json={"message": "two", "session_id": "reuse"})
        self.assertEqual(len(web_app.sessions["reuse"]["messages"]), 4)

    def test_missing_message_is_rejected(self):
        resp = self.client.post("/api/chat", json={})
        self.assertEqual(resp.status_code, 422)


class TestProviderFallbacks(unittest.TestCase):
    def test_missing_keys_are_reported_per_provider(self):
        cases = {
            "anthropic": "ANTHROPIC_API_KEY",
            "openai": "OPENAI_API_KEY",
            "gemini": "GEMINI_API_KEY",
        }
        for provider, env_var in cases.items():
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(env_var, None)
                reply = _run(
                    web_app.generate_response(
                        messages=[{"role": "user", "content": "hi"}],
                        model="x",
                        provider=provider,
                    )
                )
            self.assertIn(f"Set {env_var}", reply, provider)

    def test_unknown_provider_falls_back_to_ollama(self):
        with mock.patch.object(
            web_app,
            "generate_ollama_response",
            new=mock.AsyncMock(return_value="local reply"),
        ):
            reply = _run(
                web_app.generate_response(
                    messages=[{"role": "user", "content": "hi"}],
                    model="x",
                    provider="mystery",
                )
            )
        self.assertEqual(reply, "local reply")


class FakeOllama:
    status_code = 404

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, *args, **kwargs):
        return self

    def json(self):
        return {}


class ConnectFailingOllama(FakeOllama):
    async def post(self, *args, **kwargs):
        raise httpx.ConnectError("refused")


class TestOllamaPaths(unittest.TestCase):
    def test_missing_model_points_at_ollama_pull(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", FakeOllama):
            reply = _run(
                web_app.generate_ollama_response(
                    [{"role": "user", "content": "hi"}], "missing-model"
                )
            )
        self.assertIn("not found", reply)
        self.assertIn("ollama pull", reply)

    def test_connection_failure_explains_how_to_start_ollama(self):
        with mock.patch.object(web_app.httpx, "AsyncClient", ConnectFailingOllama):
            reply = _run(
                web_app.generate_ollama_response(
                    [{"role": "user", "content": "hi"}], "llama3.2"
                )
            )
        self.assertIn("Ollama is not running", reply)
        self.assertIn("ollama serve", reply)


class TestHelperEndpoints(ApiTestBase):
    def test_health(self):
        body = self.client.get("/health").json()
        self.assertIn("status", body)

    def test_models_are_listed(self):
        resp = self.client.get("/api/models")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json())


if __name__ == "__main__":
    unittest.main()
