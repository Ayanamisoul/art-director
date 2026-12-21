"""Картинки пользователя (data/assets/): загрузка, список, удаление."""
import hashlib
import re
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import fitz
from PIL import Image

from core.temporary import WORKSPACE

ASSETS_DIR = WORKSPACE / "assets"
ASSETS_DIR.mkdir(parents=True, exist_ok=True)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp"}


def list_names() -> list[str]:
    return sorted(p.name for p in ASSETS_DIR.iterdir() if p.is_file())


def save_slide_upload(filename: str, data: bytes) -> str:
    """Привязать изображение к брифу, сохранив отдельные версии одноимённых файлов."""
    source = Path(filename.replace("\\", "/")).name
    suffix = Path(source).suffix.lower()
    if suffix not in IMAGE_EXTS:
        raise ValueError(f"«{source}»: выберите файл изображения.")
    digest = hashlib.sha256(data).hexdigest()[:16]
    try:
        if suffix == ".svg":
            with fitz.open(stream=data, filetype="svg") as doc:
                page = doc[0]
                scale = 1600 / max(page.rect.width, page.rect.height)
                data = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True).tobytes("png")
            source += ".png"
        else:
            with Image.open(BytesIO(data)) as image:
                image.verify()
    except (OSError, ValueError, RuntimeError, ZeroDivisionError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Не удалось прочитать изображение «{source}».") from exc
    target = ASSETS_DIR / f"{digest}_{source}"
    if not target.exists():
        with TemporaryDirectory(dir=ASSETS_DIR) as temp:
            staged = Path(temp) / "image"
            staged.write_bytes(data)
            staged.replace(target)
    else:
        target.touch()
    return target.name


def accept_upload_bytes(name: str, data: bytes) -> tuple[str, bool]:
    """Сохранить картинку (инвариант имён без регистра). (имя, перезаписана?)"""
    if Path(name).name != name or ":" in name or "\\" in name:
        raise ValueError("Укажите только имя файла изображения.")
    if Path(name).suffix.lower() not in IMAGE_EXTS:
        raise ValueError(f"«{name}» — не изображение. Форматы: "
                         f"{', '.join(sorted(e.lstrip('.') for e in IMAGE_EXTS))}")
    for p in ASSETS_DIR.iterdir():
        if p.name.lower() == name.lower():
            name = p.name
            break
    replaced = (ASSETS_DIR / name).exists()
    (ASSETS_DIR / name).write_bytes(data)
    return name, replaced


def delete(name: str) -> bool:
    """Удалить картинку по имени. False — если её не было."""
    p = ASSETS_DIR / Path(name).name
    if not p.exists():
        return False
    p.unlink()
    return True


def text_list() -> str:
    """Текстовый список для MCP-инструмента list_images."""
    files = list_names()
    if not files:
        return "Пользователь пока не загрузил изображений."
    return ("Изображения пользователя (СТАВЬ НА СЛАЙДЫ ТОЛЬКО ЕСЛИ ПОЛЬЗОВАТЕЛЬ "
            "ЯВНО ПРОСИЛ ИМЕННО ИХ ИСПОЛЬЗОВАТЬ):\n" + "\n".join(files))

def place_slide_uploads(slides: list[dict], names: list[str], brief: str) -> None:
    """Assign approved attachments to content slides with space beside their text."""
    if not isinstance(slides, list) or not all(isinstance(slide, dict) for slide in slides):
        return
    candidates = [i for i, slide in enumerate(slides)
                  if slide.get("bullets") and slide.get("kind", "content") == "content"
                  and not any(slide.get(key) for key in ("table", "chart", "flow", "cards", "stats", "verified_example"))]
    supplied = set(names)
    suggested = {slide["image"]: i for i, slide in enumerate(slides)
                 if isinstance(slide.get("image"), str) and slide["image"] in supplied and i in candidates}
    for slide in slides:
        slide.pop("image", None)

    def keywords(text):
        return {word[:5] for word in re.findall(r"[^\W\d_]{4,}", text.casefold())
                if word not in {"фотография", "изображение", "картинка"}}

    occupied = set()
    for name in names:
        original = re.sub(r"^[0-9a-f]{16}_", "", name)
        stem = Path(original).stem
        # The user can name a slide in the brief, without depending on the internal upload ID.
        match = re.search(re.escape(original) + r"[»\"']?\s+(?:на|для)\s+слайд\w*\s+[«\"]([^»\"]+)[»\"]",
                          brief, re.I)
        requested = match[1].casefold().strip() if match else ""
        words = keywords(stem)
        available = [i for i in candidates if i not in occupied]
        if available:
            def priority(i):
                slide = slides[i]
                title = slide.get("title", "")
                text = " ".join(str(block) for block in slide["bullets"])
                return (title.casefold().strip() == requested, suggested.get(name) == i,
                        len(words & keywords(title)) * 2 + len(words & keywords(text)), -len(text))
            i = max(available, key=priority)
            slides[i]["image"] = name
            occupied.add(i)
        else:
            title = re.sub(r"[_-]+", " ", stem).strip()[:60] or "Иллюстрация"
            slides.insert(len(slides) - 1 if len(slides) > 1 else len(slides),
                          {"title": title, "image": name})
            # Once all compatible slots are used, any additional photos get a
            # slide of their own rather than displacing charts or other images.
