import os
from contextlib import closing
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core import sessions, temporary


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

    def test_expired_chat_leaves_memory(self):
        with patch.object(sessions, "sessions", {}):
            old = sessions.ensure(None)
            fresh = sessions.ensure(None)
            sessions.save(old)
            old["_touched"] -= sessions.TTL + 1
            sessions.expire()
            self.assertIsNone(sessions.get(old["id"]))
            self.assertIs(sessions.get(fresh["id"]), fresh)
