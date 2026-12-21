"""Match narrative slots to reusable source pages, without sending donor copy."""
from collections import defaultdict
import json
import re

MARKER = "\nПлан макетов (тип, номер страницы образца): "


def _catalog(path):
    if path.suffix.lower() == ".pdf":
        import fitz
        from pdf_template import Layout
        with fitz.open(path) as doc:
            for i in range(1, min(len(doc)-1, 40)):
                layout = Layout(doc[i])
                if layout.body_box().height < .32*layout.height:
                    continue
                count = next((n for n in (2, 3) if layout.card_row(n)), None)
                if count:
                    yield "cards"+str(count), i+1
                elif not layout.panels and not layout.images:
                    yield "split" if layout.vertical else "wide", i+1
                    if layout.vertical and layout.chart_color is not None:
                        yield "plot", i+1
    else:
        from pptx import Presentation
        from pptx.enum.shapes import PP_PLACEHOLDER
        from pptx_builder import _text_shapes
        deck = Presentation(path)
        for i, slide in enumerate(deck.slides, 1):
            if 1 < i < len(deck.slides):
                bodies = [ph for ph in slide.placeholders if ph.has_text_frame and
                          ph.placeholder_format.type in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT)]
                fields = [s for s in (bodies or _text_shapes(slide)[1:])
                          if (s.height or 0) >= .16*deck.slide_height]
                if fields:
                    width = max(s.width or 0 for s in fields)
                    if width > .27*deck.slide_width:
                        yield "wide" if width > .64*deck.slide_width else "split", i


def make_plan(path, brief):
    from judge import requested_layout, period_series
    count, table = requested_layout(brief)
    if not count and re.search(r"разв[её]рнут|подробн|длинн", brief.lower()) and not re.search(r"\d+\s*слайд", brief.lower()):
        count = 14
    if not count or not 8 <= count <= 40 or period_series(brief):
        return []
    pools = defaultdict(list)
    if path:
        for role, page in _catalog(path):
            pools[role].append(page)
    used = defaultdict(int)
    plan = [["cover", 1 if path else 0]]
    comparisons = [key for key in ("cards2", "cards3") if pools[key]]
    rhythm = ["split", "compare", "wide", "split", "wide"]
    from core.trace import activities
    labs = activities(brief, count)
    for i in range(count-1):
        role = rhythm[i % len(rhythm)]
        if i == count-2:
            role = "summary"
        elif table and i == 0:
            role = "table"
        elif role == "compare":
            role = comparisons[(i//len(rhythm)) % len(comparisons)] if comparisons else "wide"
        elif (i == 4 and not table and re.search(r"сравн|сопостав|пошагов", brief.lower())
              and not re.search(r"(?:без|не нужна|не добавляй|не делай)\s+таблиц", brief.lower())):
            role = "table"
        if i+1 in labs:
            activity, _ = labs[i+1]
            role = {"demo": "wide" if i % 2 else "split", "trace": "table", "syntax": "split",
                    "compare": "cards2", "sequence": "cards3", "plot": "plot", "quiz": "split"}[activity]
        elif role == "wide" and (labs or i % 5 == 2):
            role = "concepts"
        pool = pools[role] or pools["wide"] or pools["split"] or [0]
        if role == "split" and not pools["split"]:
            role = "wide"
        page = pool[used[role] % len(pool)]
        used[role] += 1
        plan.append([role, page])
    return plan


def instruction(plan):
    return ("\nСоблюдай порядок макетов. На каждый элемент нужен один слайд. "
            "cover — обложка, split — короткий заголовок и пояснение, wide — развёрнутый пример, "
            "cards2 и cards3 — ровно 2 или 3 заполненных блока cards, table — таблица, "
            "plot — числовая таблица для графика, concepts — тезис и несколько самостоятельных "
            "пояснений с короткими заголовками или значениями (поле stats), "
            "summary — содержательный итог. Номера страниц не выводи в тексте."
            + MARKER + json.dumps(plan))


def parse_plan(system):
    if MARKER not in system:
        return []
    try:
        plan = json.loads(system.rsplit(MARKER, 1)[1])
        if isinstance(plan, list) and 8 <= len(plan) <= 40 and all(
            isinstance(slot, list) and len(slot) == 2 and
            slot[0] in ("cover", "split", "wide", "cards2", "cards3", "table", "summary", "concepts", "plot")
            and type(slot[1]) is int for slot in plan):
            return plan
    except ValueError:
        pass
    return []


def bind(slides, plan):
    if not isinstance(slides, list):
        return
    for i, slide in enumerate(slides):
        if not isinstance(slide, dict):
            continue
        slide.pop("layout_page", None)
        if len(slides) == len(plan) and plan[i][1]:
            role, page = plan[i]
            if role.startswith("cards") and len(slide.get("cards") or []) != int(role[-1]):
                continue
            slide["layout_page"] = page
