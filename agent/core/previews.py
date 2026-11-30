"""Рендер настоящих превью слайдов: PPTX -> PDF (PowerPoint COM) -> PNG (fitz).

Зачем: CSS-превью в чате показывает нашу «дефолтную» стилизацию и врёт,
если презентация собрана по пользовательскому шаблону. PNG из самого файла
показывают ровно то, что увидит пользователь в PowerPoint.

Вызывается после каждой сборки презентации (MCP save_presentation и правки
в редакторе). При любой ошибке возвращает None — веб тогда рисует CSS-вариант.
"""
import json
import subprocess
from math import floor
import tempfile
from pathlib import Path

from pptx import Presentation
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Pt
from slide_layout import SlideFitError

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "pptx2pdf.ps1"
from core.temporary import SCRATCH, WORKSPACE

PREVIEW_DIR = WORKSPACE / "artifacts" / "previews"
PREVIEW_DIR.mkdir(parents=True, exist_ok=True)


def _adjust_overflow(path, measurements, regions):
    deck = None
    for m in measurements:
        key = (m["page"], m["id"])
        if key not in regions:
            continue
        (x, y, w, h), minimum = regions[key]
        tolerance = .75  # PowerPoint reports fractional points at glyph edges.
        if (m["x"] >= x - tolerance and m["y"] >= y - tolerance
                and m["x"] + m["width"] <= x + w + tolerance
                and m["y"] + m["height"] <= y + h + tolerance):
            continue
        if deck is None:
            deck = Presentation(path)
        shape = next(s for s in deck.slides[m["page"]-1].shapes if s.shape_id == m["id"])
        frame = shape.text_frame
        scale = min(.92, w / max(1, m["width"]), h / max(1, m["height"]))
        changed = False
        if minimum is not None:
            changed = not frame.word_wrap
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.NONE
            for paragraph in frame.paragraphs:
                for run in paragraph.runs:
                    original = run.font.size.pt if run.font.size else m["size"]
                    size = max(minimum, floor(original * scale))
                    if size < original:
                        run.font.size = Pt(size)
                        changed = True
        if not changed:
            exc = SlideFitError(f"Текст поля «{shape.text[:45]}» выходит за границы блока в PowerPoint.")
            exc.index = m["page"] - 1
            raise exc
    if deck is not None:
        deck.save(path)
        return True
    return False


def render_pptx_previews(pptx_path: Path, max_slides: int | None = None,
                         dpi: int = 72, *, regions=None) -> int | None:
    """Сохранить превью-картинки слайдов. Возвращает число картинок или None."""
    try:
        import fitz  # pymupdf
    except ImportError:
        return None
    pptx_path = Path(pptx_path)
    if not pptx_path.exists() or not SCRIPT.exists():
        return None
    out_dir = pptx_path.parent / "previews" / pptx_path.stem
    try:
        with tempfile.TemporaryDirectory(dir=SCRATCH) as tmp:
            pdf_path = Path(tmp) / "out.pdf"
            command = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
                       "-in", str(pptx_path.resolve()), "-out", str(pdf_path.resolve())]
            report = Path(tmp) / "layout.json"
            if regions:
                command.extend(["-layoutPath", str(report)])
            while True:
                report.unlink(missing_ok=True)
                result = subprocess.run(command, capture_output=True, timeout=180)
                if regions and report.is_file():
                    measurements = json.loads(report.read_text(encoding="utf-8-sig"))
                    if _adjust_overflow(pptx_path, measurements, regions):
                        pdf_path.unlink(missing_ok=True)
                        continue
                if result.returncode or not pdf_path.exists():
                    print("preview: PowerPoint не смог отрисовать презентацию.")
                    return None
                if regions and not report.is_file():
                    raise ValueError("PowerPoint не вернул размеры текстовых полей.")
                break
            doc = fitz.open(str(pdf_path))
            out_dir.mkdir(parents=True, exist_ok=True)
            for old in out_dir.glob("p*.png"):
                old.unlink()
            count = len(doc) if max_slides is None else min(max_slides, len(doc))
            for i in range(count):
                doc[i].get_pixmap(dpi=dpi).save(str(out_dir / f"p{i + 1}.png"))
            doc.close()
            return count
    except ValueError:
        raise
    except Exception as exc:
        print("Preview unavailable")
        return None
