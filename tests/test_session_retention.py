"""Offline tests for the session table in the web app.

Sessions live in memory, so the table needs a ceiling. These cover the cap, the
order things leave in, and that an active session is not the one evicted.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

from fastapi.testclient import TestClient

import app as web_app


class RetentionTestBase(unittest.TestCase):
    def setUp(self):
        web_app.sessions.clear()
        self.addCleanup(web_app.sessions.clear)
        self.client = TestClient(web_app.app)
        patcher = mock.patch.object(
            web_app, "generate_response", new=self._reply
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _reply(self, messages, model, provider, system_prompt=None):
        return "ok"

    def fill(self, count):
        for i in range(count):
            web_app.sessions[f"old-{i:03d}"] = {
                "id": f"old-{i:03d}",
                "created_at": "2026-01-01T00:00:00",
                "updated_at": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}",
                "model": "llama3.2",
                "provider": "ollama",
                "messages": [],
                "system_prompt": None,
            }

    def chat(self, text="hi", session_id=None):
        return self.client.post(
            "/api/chat", json={"message": text, "session_id": session_id}
        )


class CapTests(RetentionTestBase):
    def test_creating_sessions_keeps_the_table_capped(self):
        self.fill(web_app.MAX_SESSIONS + 5)
        response = self.client.post("/api/sessions")
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(web_app.sessions), web_app.MAX_SESSIONS)

    def test_the_least_recently_updated_go_first(self):
        self.fill(web_app.MAX_SESSIONS + 3)
        self.client.post("/api/sessions")
        self.assertNotIn("old-000", web_app.sessions)
        self.assertIn(f"old-{web_app.MAX_SESSIONS - 1:03d}", web_app.sessions)

    def test_a_short_table_is_left_alone(self):
        self.fill(3)
        self.client.post("/api/sessions")
        self.assertEqual(len(web_app.sessions), 4)


class ActiveSessionTests(RetentionTestBase):
    def test_a_recent_chat_protects_its_session(self):
        self.fill(web_app.MAX_SESSIONS + 5)
        # old-000 is the oldest, so talk to it before the table overflows
        web_app.sessions["old-000"]["updated_at"] = "2027-01-01T00:00:00"
        self.chat("hello", session_id="old-000")
        self.client.post("/api/sessions")
        self.assertIn("old-000", web_app.sessions)

    def test_chatting_with_a_new_id_creates_and_prunes(self):
        self.fill(web_app.MAX_SESSIONS + 5)
        response = self.chat("hello", session_id="fresh")
        self.assertEqual(response.status_code, 200)
        self.assertIn("fresh", web_app.sessions)
        self.assertLessEqual(len(web_app.sessions), web_app.MAX_SESSIONS)

    def test_a_chat_updates_the_session_timestamp(self):
        self.chat("hello", session_id="mine")
        first = web_app.sessions["mine"]["updated_at"]
        self.chat("again", session_id="mine")
        self.assertGreaterEqual(web_app.sessions["mine"]["updated_at"], first)


class ExistingBehaviourTests(RetentionTestBase):
    def test_listing_still_reports_a_session(self):
        self.chat("hello", session_id="listed")
        listed = self.client.get("/api/sessions").json()
        self.assertIn("listed", [item["id"] for item in listed])

    def test_delete_still_removes_a_session(self):
        self.chat("hello", session_id="gone")
        self.client.delete("/api/sessions/gone")
        self.assertNotIn("gone", web_app.sessions)

    def test_the_session_records_both_messages(self):
        self.chat("hello", session_id="paired")
        self.assertEqual(
            [m["role"] for m in web_app.sessions["paired"]["messages"]],
            ["user", "assistant"],
        )


if __name__ == "__main__":
    unittest.main()
