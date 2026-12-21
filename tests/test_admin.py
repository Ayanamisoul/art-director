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

    def test_server_chooses_chat_design_and_judge_without_disclosing_keys(self):
        settings = admin.load().model_copy(deep=True)
        settings.models = [
            admin.ModelBackend(name=name, model=name, base_url="https://internal.example/v1",
                               api_key="private-token")
            for name in ("zai", "qwen", "review")
        ]
        settings.chat_model = "qwen"
        settings.judge_model = "review"
        client = TestClient(web.app)
        with patch.object(admin, "load", return_value=settings), patch.object(web, "complete", return_value={}) as model:
            public = client.get("/api/client/settings")
            self.assertNotIn("private-token", public.text)
            self.assertNotIn("internal.example", public.text)
            self.assertNotIn("models", public.json())
            for purpose, expected in (("chat", "qwen"), ("design", "qwen"), ("judge", "review")):
                payload = {"purpose": purpose, "messages": [{"role": "user", "content": "test"}], "backend": "zai"}
                self.assertEqual(client.post("/api/client/model", json=payload).status_code, 200)
                self.assertEqual(model.call_args.args[2], expected)
            settings.models[1].enabled = False
            self.assertEqual(client.post("/api/client/model", json={**payload, "purpose": "chat"}).status_code, 503)
            self.assertEqual(model.call_count, 3)

    def test_admin_roundtrip_protects_key_and_does_not_transfer_to_new_url(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(admin, "FOLDER", Path(tmp)))
        self.enterContext(patch.dict(os.environ, ART_DIRECTOR_ADMIN_PASSWORD="test-password"))
        client = TestClient(admin_web.app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 12345))
        auth = ("admin", "test-password")
        initial = client.get("/api/admin", auth=auth).json()["settings"]
        initial["models"] = [{"name": "local", "base_url": "http://localhost/v1",
                              "api_key": "test-secret-1234", "model": "qwen"}]
        saved = client.put("/api/admin", auth=auth, json=initial)
        self.assertEqual(saved.status_code, 200)
        self.assertNotIn("test-secret", saved.text)
        self.assertEqual(client.get("/api/admin", auth=auth).json()["settings"], saved.json())
        updated = client.put("/api/admin", auth=auth, json=saved.json()).json()
        self.assertEqual(admin.load().models[0].api_key, "test-secret-1234")
        updated["models"][0].update(base_url="https://other.example/v1", api_key="")
        self.assertEqual(client.put("/api/admin", auth=auth, json=updated).status_code, 422)

    def test_codex_backend_only_reaches_cli_from_a_direct_local_request(self):
        backend = {"base_url": "codex://local", "api_key": "", "model": "gpt-6.3-astra"}
        payload = {"messages": [{"role": "user", "content": "План презентации"}]}
        local = TestClient(web.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
        remote = TestClient(web.app, base_url="http://127.0.0.1:8000", client=("192.0.2.1", 12345))
        with patch.object(admin, "backend", return_value=backend), patch.object(
                web, "complete", return_value={"role": "assistant", "content": "OK"}) as model:
            self.assertEqual(remote.post("/api/client/model", json=payload).status_code, 403)
            self.assertEqual(local.post("/api/client/model", json=payload,
                                        headers={"X-Forwarded-For": "192.0.2.1"}).status_code, 403)
            model.assert_not_called()
            self.assertEqual(local.post("/api/client/model", json=payload).status_code, 200)
            model.assert_called_once()

    def test_codex_structured_response_is_returned_as_an_application_tool_call(self):
        import json
        from subprocess import CompletedProcess
        from core import codex_backend
        result = {"content": "", "tool_calls": [
            {"name": "save_presentation", "arguments": '{"title":"Пилот","slides":[]}'},
        ]}
        tools = [{"function": {"name": "save_presentation"}}]
        with patch.object(codex_backend.shutil, "which", return_value="codex"), patch.object(
                codex_backend.subprocess, "run", return_value=CompletedProcess(
                    [], 0, stdout=json.dumps(result).encode())) as run:
            message = codex_backend.complete("gpt-6.3-astra", [{"role": "user", "content": "Пилот"}], tools, 30)
        self.assertEqual(message["tool_calls"][0]["function"], result["tool_calls"][0])
        args = run.call_args.args[0]
        self.assertIn("--ephemeral", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("shell_tool", args)
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_rate_and_size_limits_precede_model_calls(self):
        client = TestClient(web.app)
        with patch.object(web, "requests_by_ip", {}), patch.object(web, "PER_MINUTE", 1), patch.object(web, "complete") as model:
            self.assertEqual(client.post("/api/client/model", content=b"a" * (web.MAX_BODY + 1)).status_code, 413)
            self.assertEqual(client.post("/api/client/model", json={"messages": [{}]}).status_code, 429)
            model.assert_not_called()

    def test_only_transient_provider_failures_are_retried_once(self):
        import llm
        from urllib.error import HTTPError
        from io import BytesIO

        def error(code):
            return HTTPError("https://example.test", code, "", {}, None)

        response = BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')
        with patch("llm.time.sleep") as sleep, patch("llm.urllib.request.urlopen") as send:
            send.side_effect = [error(503), response, error(401), error(502), error(502)]
            self.assertEqual(llm.complete("https://example.test", "", "model", [])["content"], "ok")
            for code in (401, 502):
                with self.assertRaises(HTTPError) as failure:
                    llm.complete("https://example.test", "", "model", [])
                failure.exception.close()
                self.assertEqual(failure.exception.code, code)
            self.assertEqual(send.call_count, 5)
            self.assertEqual(sleep.call_count, 2)

    def test_malformed_tool_arguments_are_corrected_before_execution(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from main import agent_reply

        toolbox = Mock()
        toolbox.openai_tools.return_value = [{"function": {"name": "read_template"}}]
        toolbox.call = AsyncMock(return_value="OK")
        messages = []
        calls = [{"role": "assistant", "tool_calls": [{"id": str(i), "function": {
            "name": "read_template", "arguments": args}}]} for i, args in enumerate(["[]", {"name": "a"}])]
        with patch("main.complete", side_effect=[*calls, {"role": "assistant", "content": "ok"}]):
            asyncio.run(agent_reply({"base_url": "", "api_key": "", "model": ""}, messages, toolbox,
                                    selections={"read_template": {"name": "chosen"}}))
        toolbox.call.assert_awaited_once_with("read_template", {"name": "chosen"})
        self.assertIn("JSON", messages[1]["content"])
