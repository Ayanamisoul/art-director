"""Перенос одной презентации между виртуальным диском WebAssembly и локальным хранилищем браузера."""
import base64
import hashlib
import json
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from core import decks, sessions
from core.temporary import WORKSPACE

MAX_CONTENT = 96 * 1024 * 1024
MAX_ARCHIVE = MAX_CONTENT


def dependencies(deck):
    theme = deck.get("theme") or {}
    files = set()
    if theme.get("template"):
        files.add(("templates", theme["template"]))
    if theme.get("font_id"):
        files.add(("fonts", theme["font_id"] + ".ttf"))
    if theme.get("logo"):
        files.add(("assets", theme["logo"]))
    for slide in deck["slides"]:
        if slide.get("image"):
            files.add(("assets", slide["image"]))
    for folder, name in files:
        if name in (".", "..") or Path(name).name != name or "\\" in name or ":" in name:
            raise ValueError("Недопустимое имя файла.")
        yield folder + "/" + name


def pack(name, workspace_id):
    deck = decks.read_presentation(name)
    if not deck:
        raise ValueError("Презентация не найдена.")
    match = re.fullmatch(r"presentation_([0-9a-f]{32})", name)
    key = match[1] if match else hashlib.sha256(f"{workspace_id}/{name}".encode()).hexdigest()[:32]
    files = {"deck.json": decks.sidecar_path(name), "deck.pptx": decks.pptx_path(name)}
    for relative in dependencies(deck):
        files[relative] = WORKSPACE / relative
    if sum(path.stat().st_size for path in files.values()) > MAX_CONTENT:
        raise OverflowError()
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED, compresslevel=2) as archive:
        for relative, path in files.items():
            archive.write(path, relative)
            if buffer.tell() > MAX_ARCHIVE:
                raise OverflowError()
    if buffer.tell() > MAX_ARCHIVE:
        raise OverflowError()
    return json.dumps({"id": key, "title": deck["title"], "slides": len(deck["slides"]),
                       "archive": base64.b64encode(buffer.getvalue()).decode("ascii")}, ensure_ascii=False)


def restore(key, encoded):
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Неизвестная презентация.")
    name = "presentation_" + key
    with ZipFile(BytesIO(base64.b64decode(encoded, validate=True))) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_CONTENT:
            raise ValueError("Архив слишком большой.")
        deck = json.loads(archive.read("deck.json"))
        if not isinstance(deck.get("slides"), list) or not deck["slides"]:
            raise ValueError("Нет слайдов.")
        targets = {"deck.json": decks.sidecar_path(name), "deck.pptx": decks.pptx_path(name)}
        if targets["deck.pptx"].is_file() and targets["deck.pptx"].read_bytes() != archive.read("deck.pptx"):
            raise ValueError("В этой вкладке уже открыта другая версия. Откройте копию в новой вкладке.")
        for relative in dependencies(deck):
            path = WORKSPACE / relative
            if path.exists() and path.read_bytes() != archive.read(relative):
                raise ValueError("В этой вкладке уже есть другой файл с таким именем. Откройте в новой вкладке.")
            targets[relative] = path
        if len(archive.infolist()) != len(targets) or set(archive.namelist()) != targets.keys() or archive.testzip() is not None:
            raise ValueError("Повреждённая копия.")
        for relative, path in targets.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.read(relative))
    chat = sessions.for_presentation(name)
    theme = deck.get("theme") or {}
    chat.update(chosen_format="presentation", chosen_template=theme.get("template", "__none__"))
    if theme.get("font_id"):
        chat["font_id"] = theme["font_id"]
    return json.dumps({"name": name, "title": deck["title"], "slides": len(deck["slides"]),
                       "file": f"/files/{name}.pptx", "session_id": chat["id"]}, ensure_ascii=False)
