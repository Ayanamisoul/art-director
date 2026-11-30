import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core import sessions, temporary


class RetentionTests(unittest.TestCase):
    def test_expire_removes_uploads_exports_and_nested_previews(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("assets/photo", "templates/template", "fonts/font", "landing_examples/example",
                         "artifacts/deck.pptx", "artifacts/deck.json", "artifacts/previews/deck/p1.png",
                         "templates/pdf_cache/analysis/data.json", "scratch/profile/history"):
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"expired")
                os.utime(file, (now - temporary.TTL, now - temporary.TTL))
            fresh = root / "artifacts/new.html"
            fresh.write_bytes(b"fresh")
            temporary.expire(root, now + .01)
            self.assertEqual([f for f in root.rglob("*") if f.is_file()], [fresh])
            self.assertTrue((root / "artifacts/previews").is_dir())

    def test_expired_chat_leaves_memory(self):
        with patch.object(sessions, "sessions", {}):
            old = sessions.ensure(None)
            fresh = sessions.ensure(None)
            sessions.save(old)
            old["_touched"] -= temporary.TTL + 1
            sessions.expire()
            self.assertIsNone(sessions.get(old["id"]))
            self.assertIs(sessions.get(fresh["id"]), fresh)
