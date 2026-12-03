import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import web
import admin_web
import workspace
from core import admin


class AdminTests(unittest.TestCase):
    def test_public_site_exposes_only_visitor_routes(self):
        public = TestClient(web.app)
        auth = ("admin", "test-password")
        with patch.dict(os.environ, ART_DIRECTOR_ADMIN_PASSWORD="test-password"):
            self.assertEqual(public.get("/admin", auth=auth).status_code, 404)
            self.assertEqual(public.get("/api/admin", auth=auth).status_code, 404)
            self.assertEqual(public.put("/api/admin", json={}, auth=auth).status_code, 404)
        for path in ("/", "/workspace"):
            response = public.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('href="/admin"', response.text)

    def test_access_revision_and_live_skill_routing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(admin, "FOLDER", Path(tmp)), patch.dict(os.environ, ART_DIRECTOR_ADMIN_PASSWORD="test-password"):
            client = TestClient(admin_web.app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 12345))
            auth = ("admin", "test-password")
            self.assertEqual(client.get("/admin").status_code, 401)
            self.assertEqual(client.get("/api/admin", auth=("admin","wrong")).status_code, 401)
            initial = client.get("/api/admin", auth=auth).json()["settings"]
            initial["skills"] = [{"name":"Проверка", "route":"landing", "prompt":"Метка теста", "enabled":True}]
            self.assertEqual(client.put("/api/admin", json=initial).status_code, 401)
            self.assertEqual(client.put("/api/admin", auth=auth, json=initial).status_code, 200)
            self.assertEqual(client.put("/api/admin", auth=auth, json=initial).status_code, 409)
            self.assertIn("Метка теста", workspace._system_prompt({"chosen_format":"landing"}))
            self.assertNotIn("Метка теста", workspace._system_prompt({"chosen_format":"presentation"}))

    def test_remote_and_forwarded_requests_are_rejected(self):
        base_url = "http://127.0.0.1:8010"
        auth = ("admin", "test-password")
        remote = TestClient(admin_web.app, base_url=base_url, client=("192.0.2.1", 12345))
        local = TestClient(admin_web.app, base_url=base_url, client=("127.0.0.1", 12345))
        with patch.dict(os.environ, ART_DIRECTOR_ADMIN_PASSWORD="test-password"):
            self.assertEqual(remote.get("/admin", auth=auth).status_code, 404)
            self.assertEqual(local.get("/admin", auth=auth, headers={"X-Forwarded-For": "192.0.2.1"}).status_code, 404)
            self.assertEqual(local.get("/admin", auth=auth).status_code, 200)
        public = TestClient(web.app)
        for path in ("/api/files", "/api/sessions", "/api/assets", "/files/example.pptx"):
            self.assertEqual(public.get(path).status_code, 404)
        self.assertEqual(public.post("/api/create-presentation", data={"brief": "test"}).status_code, 404)

    def test_skill_tools_are_enforced_during_dispatch(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from main import agent_reply

        settings = admin.Settings(prompt="base", judge="judge", skills=[
            admin.Skill(name="Deck", route="presentation", prompt="deck", tools=["read_template"]),
            admin.Skill(name="Site", route="landing", prompt="site", tools=[])])
        toolbox = Mock()
        toolbox.openai_tools.return_value = [{"function":{"name":n}} for n in ("read_template","save_presentation")]
        toolbox.call = AsyncMock()
        messages = []
        calls = [{"id":"1","function":{"name":"save_presentation","arguments":"{}"}}]
        with patch("core.admin.load", return_value=settings), patch("main.complete", side_effect=[
            {"role":"assistant","tool_calls":calls}, {"role":"assistant","content":"done"}]) as model:
            asyncio.run(agent_reply({"base_url":"","api_key":"","model":""}, messages, toolbox, output_format="presentation"))
        self.assertEqual(model.call_args.kwargs["tools"], [{"function":{"name":"read_template"}}])
        toolbox.call.assert_not_awaited()
        self.assertEqual(admin.permitted_tools(settings, "landing", toolbox.openai_tools()), [])
        settings.skills[0].tools = None
        self.assertEqual(admin.permitted_tools(settings, "presentation", toolbox.openai_tools()), toolbox.openai_tools())
