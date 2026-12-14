import os
import base64
import json
from io import BytesIO
from zipfile import ZipFile
from contextlib import closing
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core import sessions, temporary, library, decks


class RetentionTests(unittest.TestCase):
    def test_cleanup_only_removes_abandoned_workspaces(self):
        old = time.time() - temporary.ABANDONED_GRACE - 1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current, active, abandoned = (root / f'run-{name}' for name in ('current', 'active', 'old'))
            for path in (current, active, abandoned):
                file = path / 'artifacts' / 'result.pptx'
                file.parent.mkdir(parents=True)
                file.write_bytes(b'presentation')
                os.utime(file, (old, old))
            with closing(sqlite3.connect(active / '.owner')) as owner:
                owner.execute('BEGIN EXCLUSIVE')
                for path in (current, active, abandoned):
                    os.utime(path, (old, old))
                with patch.object(temporary, 'BASE', root):
                    temporary.reap_abandoned(current)
                for path in (current, active):
                    self.assertTrue((path / 'artifacts' / 'result.pptx').is_file())
                self.assertFalse(abandoned.exists())

    def test_open_workspace_keeps_chat_until_deleted(self):
        with patch.object(sessions, "sessions", {}):
            chat = sessions.ensure()
            chat["presentation"] = "demo"
            sessions.save(chat)
            with patch("time.time", return_value=time.time() + 86400):
                self.assertIs(sessions.get(chat["id"]), chat)
                self.assertIs(sessions.for_presentation("demo"), chat)
                self.assertEqual(sessions.summaries()[0]["id"], chat["id"])
                self.assertTrue(sessions.delete(chat["id"]))
                self.assertIsNone(sessions.get(chat["id"]))


class LocalLibraryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(library, "WORKSPACE", root))
        self.enterContext(patch.object(decks, "DATA_DIR", root / "artifacts"))
        self.enterContext(patch.object(sessions, "sessions", {}))
        self.root = root
        decks.DATA_DIR.mkdir()
        self.deck = {"title": "Учебная", "slides": [{"image": "pic.png"}],
                     "theme": {"template": "sample.pptx", "font_id": "test", "logo": "logo.png"}}
        decks.sidecar_path("demo").write_text(json.dumps(self.deck), encoding="utf-8")
        decks.pptx_path("demo").write_bytes(b"original")
        for file in ("assets/pic.png", "assets/logo.png", "assets/unused.png",
                     "fonts/test.ttf", "templates/sample.pptx"):
            path = root / file
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(file.encode())

    def test_roundtrip_preserves_deck_and_only_used_files(self):
        copy = json.loads(library.pack("demo", "tab-1"))
        with ZipFile(BytesIO(base64.b64decode(copy["archive"]))) as archive:
            self.assertEqual(set(archive.namelist()), {"deck.pptx", "deck.json", "assets/pic.png",
                "assets/logo.png", "fonts/test.ttf", "templates/sample.pptx"})
        (self.root / "assets/pic.png").unlink()
        restored = json.loads(library.restore(copy["id"], copy["archive"]))
        self.assertEqual(decks.read_presentation(restored["name"]), self.deck)
        self.assertEqual(decks.pptx_path(restored["name"]).read_bytes(), b"original")
        self.assertEqual((self.root / "assets/pic.png").read_bytes(), b"assets/pic.png")
        self.assertEqual(sessions.get(restored["session_id"])["presentation"], restored["name"])
        self.assertEqual(json.loads(library.pack(restored["name"], "tab-2"))["id"], copy["id"])
        self.assertNotEqual(json.loads(library.pack("demo", "tab-2"))["id"], copy["id"])

    def test_invalid_archive_does_not_replace_existing_deck(self):
        key = "a" * 32
        path = decks.pptx_path("presentation_" + key)
        path.write_bytes(b"last saved")
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("deck.json", json.dumps({"slides": [{"image": "../private"}]}))
            archive.writestr("deck.pptx", b"new")
        with self.assertRaises(ValueError):
            library.restore(key, base64.b64encode(stream.getvalue()))
        self.assertEqual(path.read_bytes(), b"last saved")

    def test_large_copy_keeps_download_available(self):
        with patch.object(library, "MAX_ARCHIVE", 10), self.assertRaises(OverflowError):
            library.pack("demo", "tab-1")
        self.assertEqual(decks.pptx_path("demo").read_bytes(), b"original")
