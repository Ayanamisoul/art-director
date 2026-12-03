"""Рабочий каталог локального процесса или браузера."""
import atexit
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

if sys.platform != "emscripten":
    import sqlite3

ABANDONED_GRACE = 3600
INTERVAL = 60
_install = hashlib.sha256(str(Path(__file__).resolve().parents[2]).encode()).hexdigest()[:16]
BASE = Path(tempfile.gettempdir()) / ("art-director-" + _install)
BASE.mkdir(mode=0o700, exist_ok=True)
ENV = "ART_DIRECTOR_WORKSPACE"


def reap_abandoned(current):
    for path in BASE.glob("run-*"):
        if path == current or path.is_symlink() or not path.is_dir():
            continue
        try:
            if time.time() - path.stat().st_mtime < ABANDONED_GRACE:
                continue
            # Активный процесс держит блокировку до завершения.
            conn = sqlite3.connect(path / ".owner", timeout=0)
            try:
                conn.execute("BEGIN EXCLUSIVE")
            finally:
                conn.close()
            shutil.rmtree(path)
        except (OSError, sqlite3.Error):
            continue


def _workspace():
    if sys.platform == "emscripten":
        return Path("/materials")
    inherited = os.getenv(ENV)
    if inherited:
        path = Path(inherited).resolve()
        if path.parent != BASE.resolve() or not path.name.startswith("run-") or not path.is_dir():
            raise RuntimeError("Неверный временный каталог MCP.")
        return path
    temp = tempfile.TemporaryDirectory(prefix="run-", dir=BASE, ignore_cleanup_errors=True)
    path = Path(temp.name)
    owner = sqlite3.connect(path / ".owner", check_same_thread=False)
    owner.execute("BEGIN EXCLUSIVE")
    stop = threading.Event()

    def sweep():
        reap_abandoned(path)
        while not stop.wait(INTERVAL):
            reap_abandoned(path)

    thread = threading.Thread(target=sweep, daemon=True, name="temporary-materials")
    thread.start()

    def close():
        stop.set()
        thread.join()
        owner.close()
        temp.cleanup()

    atexit.register(close)
    return path


WORKSPACE = _workspace()

SCRATCH = WORKSPACE / "scratch"
SCRATCH.mkdir(exist_ok=True)
