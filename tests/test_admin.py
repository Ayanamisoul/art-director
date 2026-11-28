import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import web
from core import admin


class AdminTests(unittest.TestCase):
    def test_access_revision_and_live_skill_routing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(admin, "FOLDER", Path(tmp)), patch.dict(os.environ, ART_DIRECTOR_ADMIN_PASSWORD="test-password"):
            client = TestClient(web.app)
            auth = ("admin", "test-password")
            self.assertEqual(client.get("/admin").status_code, 401)
            self.assertEqual(client.get("/api/admin", auth=("admin","wrong")).status_code, 401)
            initial = client.get("/api/admin", auth=auth).json()["settings"]
            initial["skills"] = [{"name":"Проверка", "route":"landing", "prompt":"Метка теста", "enabled":True}]
            self.assertEqual(client.put("/api/admin", json=initial).status_code, 401)
            self.assertEqual(client.put("/api/admin", auth=auth, json=initial).status_code, 200)
            self.assertEqual(client.put("/api/admin", auth=auth, json=initial).status_code, 409)
            self.assertIn("Метка теста", web._system_prompt({"chosen_format":"landing"}))
            self.assertNotIn("Метка теста", web._system_prompt({"chosen_format":"presentation"}))
