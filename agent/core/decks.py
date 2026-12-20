"""Презентации: сборка, правки, чтение, экспорт в PDF.

Единая точка входа для агента (через MCP) и веб-редактора — раньше логика
дублировалась в mcp_servers/artifacts.py и web.py.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from core.artifacts import DATA_DIR
from core.assets import ASSETS_DIR
from core.fonts import font_path
from core.previews import render_pptx_previews
from core.templates import newest, preferred as preferred_template, template_path
from pptx_builder import build_presentation, normalize_slide, validate_presentation
from slide_content import paginate_slide, split_for_space
from slide_layout import SlideFitError, measure_with, track_text_regions

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "pptx2pdf.ps1"




def _safe_name(name: str) -> str:
    import re
    name = re.sub(r"\.(pptx|json|pdf)$", "", name.strip(), flags=re.IGNORECASE)
    slug = re.sub(r"[^\w\-]", "_", name)
    return slug or "presentation"


def sidecar_path(name: str) -> Path:
    return DATA_DIR / f"{_safe_name(name)}.json"


def pptx_path(name: str) -> Path:
    return DATA_DIR / f"{_safe_name(name)}.pptx"


def picture_names(name: str) -> set[str]:
    from pptx import Presentation
    deck = Presentation(pptx_path(name))
    return {node.get("name") for slide in deck.slides for node in
            slide._element.xpath(".//p:pic/p:nvPicPr/p:cNvPr")}


def adaptation_issues(name, template):
    """Сверяем реальные текстовые рамки и начертания с оригиналом."""
    from pptx import Presentation
    from pptx_builder import template_text_shapes

    def signature(slide):
        fields = {}
        for shape in template_text_shapes(slide.shapes):
            if not shape.text.strip():
                continue
            fonts = {run.font.name for paragraph in shape.text_frame.paragraphs
                     for run in paragraph.runs if run.font.name}
            fields[shape.shape_id] = (shape.left, shape.top, shape.width, shape.height, fonts)
        return fields

    source = Presentation(template_path(template))
    result = Presentation(pptx_path(name))
    if len(source.slides) != len(result.slides):
        return ["Восстановите порядок и количество слайдов исходной презентации."]
    issues = []
    for index, (before, after) in enumerate(zip(source.slides, result.slides), 1):
        previous, current = signature(before), signature(after)
        if previous.keys() - current.keys():
            issues.append(f"Слайд {index}. Восстановите пропущенные поля с текстом.")
        if any(previous[key] != current[key] for key in previous.keys() & current.keys()):
            issues.append(f"Слайд {index}. Проверьте шрифты и положение текста по шаблону.")
    return issues


def read_presentation(name: str) -> dict | None:
    """Структура презентации из сайдкара (None — если её нет)."""
    sidecar = sidecar_path(name)
    if not sidecar.exists():
        return None
    return json.loads(sidecar.read_text(encoding="utf-8"))


def get_presentation_text(name: str) -> str:
    """Строка для MCP-инструмента get_presentation."""
    sidecar = sidecar_path(name)
    if not sidecar.exists():
        return (f"Презентация «{name}» не найдена. Вызови list_artifacts, "
                f"чтобы увидеть, что уже сохранено.")
    return sidecar.read_text(encoding="utf-8")


def save_edited(name: str, title: str, subtitle: str, slides: list[dict],
                theme: dict | None = None, template: str = "",
                template_images: str | None = None) -> list[str]:
    """Сохранить презентацию из веб-редактора. Возвращает список замечаний."""
    try:
        pages = [page for s in slides for page in paginate_slide(normalize_slide(s))]
    except ValueError as exc:
        return [str(exc)]
    for page in pages:
        if page.get("kind") == "title" and subtitle and not page.get("subtitle"):
            page["subtitle"] = subtitle
    payload = {"title": title, "subtitle": subtitle, "slides": pages}
    old = read_presentation(name) or {}
    theme = {**(old.get("theme") or {}), **(theme or {})}
    try:
        custom_font = font_path(theme["font_id"]) if theme.get("font_id") else None
    except ValueError as exc:
        return [str(exc)]
    template_name = template or theme.get("template")
    if template_name == "__none__":
        theme.pop("template", None)
        template_name = None
    source = None
    if template_name:
        try:
            source = template_path(template_name)
        except (ValueError, FileNotFoundError) as exc:
            return [str(exc)]
        theme["template"] = source.name
    if source and source.suffix.lower() == ".pdf":
        theme["template_images"] = template_images or theme.get("template_images") or "auto"
    else:
        theme.pop("template_images", None)
    path = pptx_path(name)
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as folder:
        staged = Path(folder) / path.name
        while True:
            issues = validate_presentation(payload)
            if issues:
                return issues
            try:
                with measure_with(custom_font), track_text_regions() as regions:
                    build_presentation(staged, payload, theme or None, template=source,
                                       template_images=theme.get("template_images", "auto"))
                if sys.platform != "emscripten":
                    render_pptx_previews(staged, regions=regions)
                break
            except SlideFitError as exc:
                idx = exc.index
                replacement = split_for_space(pages[idx]) if idx is not None else []
                if not replacement:
                    where = f"Слайд {idx+1} «{pages[idx].get('title','')}». " if idx is not None else ""
                    return [where + str(exc)]
                pages[idx:idx+1] = replacement
            except ValueError as exc:
                return [str(exc)]
        staged.replace(path)
        staged_previews = staged.parent / "previews" / staged.stem
        published = path.parent / "previews" / path.stem
        images = list(staged_previews.glob("p*.png"))
        if images:
            published.mkdir(parents=True, exist_ok=True)
        for preview in images:
            preview.replace(published / preview.name)
        names = {preview.name for preview in images}
        for preview in published.glob("p*.png"):
            if preview.name not in names:
                preview.unlink()
    path.with_suffix(".json").write_text(
        json.dumps({**payload, "theme": theme}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return []


def agent_save_presentation(name: str, title: str, slides: list[dict],
                            subtitle: str = "", accent_color: str = "",
                            template: str = "", template_images: str | None = None,
                            font_id: str = "", adapt: bool = False, old_brand: str = "",
                            new_brand: str = "", logo: str = "", fresh: bool = False) -> str:
    """Сборка по структуре от модели. Строка-ответ для модели (как в MCP-инструменте).
    Если template не передан — применяется выбранный пользователем (или свежий)."""
    if fresh:
        if any("source_slide" in s or "template_fields" in s for s in slides):
            return "Для новой темы заполни title и bullets, cards или table без source_slide и template_fields."
        if len(slides) > 1 and not any(s.get("kind", "content") not in {"title", "section", "closing"}
                                       or any(s.get(k) for k in ("bullets", "cards", "stats", "table", "subsections",
                                                                 "content", "text", "body", "items", "image"))
                                       for s in slides):
            return "В презентации только заголовки. Добавь слайды с объяснениями и примерами."
    if template == "__auto__":
        template = "" if sidecar_path(name).exists() else newest() or "__none__"
    elif not template and not sidecar_path(name).exists():
        template = preferred_template()
    theme = {"accent": accent_color.lstrip("#")} if accent_color else {}
    if adapt:
        from core.templates import read_template
        if not template.lower().endswith(".pptx"):
            return "Для адаптации нужен исходный PPTX."
        count = read_template(template, count=1)["total"]
        if [slide.get("source_slide") for slide in slides] != list(range(1, count + 1)):
            return f"Сохрани исходные слайды с source_slide от 1 до {count} по порядку."
        if any(isinstance(fields := s.get("template_fields"), dict)
               and any(isinstance(v, str) and not v.strip() for v in fields.values()) for s in slides):
            return "Не очищай поля. Передавай только изменяемые ID, остальные поля сохранятся автоматически."
        theme.update(logo=logo, old_brand=old_brand, new_brand=new_brand)
    if font_id:
        theme["font_id"] = font_id
    issues = save_edited(name, title, subtitle, slides, theme, template, template_images)
    if issues:
        return ("Презентация НЕ сохранена. Исправь замечания и вызови save_presentation снова:\n- "
                + "\n- ".join(issues))
    saved = read_presentation(name)
    theme = saved["theme"]
    template_name = theme.get("template")
    path = pptx_path(name)
    note = f", по шаблону {template_name}" if template_name else ""
    if template_name and Path(template_name).suffix.lower() == ".pdf":
        note += " (без фото)" if theme.get("template_images") in ("remove", "all") else ""
    return f"Презентация сохранена и прошла проверку: {path} ({len(saved['slides'])} слайдов{note})"


def export_pdf(name: str) -> Path:
    """Конвертировать .pptx в PDF (PowerPoint COM). Путь к PDF."""
    pptx = pptx_path(name)
    if not pptx.exists():
        raise FileNotFoundError(f"презентация {pptx} не найдена")
    pdf_path = DATA_DIR / f"{_safe_name(name)}.pdf"
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as folder:
        staged_pdf = Path(folder) / "slides.pdf"
        result = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
             "-in", str(pptx.resolve()), "-out", str(staged_pdf.resolve())],
            capture_output=True, timeout=180)
        if result.returncode or not staged_pdf.is_file():
            err = result.stderr.decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"не удалось конвертировать в PDF: {err}")
        staged_pdf.replace(pdf_path)
    return pdf_path
