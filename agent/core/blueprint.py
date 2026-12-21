"""Match narrative slots to reusable source pages, without sending donor copy."""
from collections import defaultdict
import json
import re

MARKER = "\nПлан макетов (тип, номер страницы образца): "


def wants_chart(brief):
    return (re.search(r"\b(?:диаграмм[уаеы]?|график)\b", brief, re.I)
            and not re.search(r"\b(?:без|не добавляй|не нужна)\s+(?:диаграмм\w*|график\w*)", brief, re.I))


def has_process(brief):
    return bool(re.search(r"\b(?:схем\w*\s+(?:процесс|маршрут|работ|обслуживан|проверк|тест)|"
                          r"этапы внедрения)\w*", brief, re.I))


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
                        role = "wide" if width > .64*deck.slide_width else "split"
                        yield role, i
                        if role == "wide":
                            yield "cards2", i


def make_plan(path, brief):
    from judge import requested_layout, period_series
    count, table = requested_layout(brief)
    if not count and re.search(r"разв[её]рнут|подробн|длинн", brief.lower()) and not re.search(r"\d+\s*слайд", brief.lower()):
        count = 14
    series = period_series(brief)
    if not count or not 8 <= count <= 40 or (series and not (wants_chart(brief) and 3 <= len(series[1]) <= 6)):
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
    rich_report = bool(series)
    process = has_process(brief)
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
        if not labs:
            if rich_report and i == 2:
                role = "series_chart"
            elif rich_report and i == 0:
                role = "series_table" if table else "concepts"
            elif rich_report and i == 3:
                role = "series_takeaway"
            elif rich_report and i == 5:
                role = "measurement"
            elif rich_report and i == 8:
                role = "pilot_scope"
            elif rich_report and i == 10:
                role = "safeguards"
            elif process and i in (4, 9):
                role = "trial_flow" if rich_report and i == 9 else "flow"
            elif rich_report and i == 6 and re.search(r"\b(?:сравн|сопостав)", brief, re.I):
                role = "matrix"
            elif rich_report and i == 11 and re.search(r"\bриски?\b", brief, re.I):
                role = "risks"
            elif rich_report and i == count-2:
                role = "decision"
            elif (rich_report or process) and i in (6, 11) and comparisons:
                role = comparisons[0]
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
            "plot и series_chart — числовая таблица для графика, series_table — исходные значения, "
            "series_takeaway — начальное и конечное значение и разница, "
            "flow — последовательно связанные этапы процесса, trial_flow — порядок проверки решения, "
            "matrix — сравнение по критериям, "
            "risks — таблица рисков и мер, decision — решение, ответственный и критерии проверки, "
            "measurement — измерение эффекта, pilot_scope — границы пилота, safeguards — контроль побочных эффектов, "
            "concepts — тезис и несколько самостоятельных "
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
            slot[0] in ("cover", "split", "wide", "cards2", "cards3", "table", "summary", "concepts", "plot",
                        "flow", "trial_flow", "series_chart", "series_table", "series_takeaway",
                        "matrix", "risks", "decision", "measurement", "pilot_scope", "safeguards")
            and type(slot[1]) is int for slot in plan):
            return plan
    except ValueError:
        pass
    return []


def bind(slides, plan, brief=""):
    if not isinstance(slides, list):
        return
    from core.long_deck import series_values
    from core.report_text import closed_report
    from judge import period_series

    use_plan = len(slides) == len(plan)
    series = period_series(brief) if use_plan else None
    closed_data = closed_report(brief, series)
    for i, slide in enumerate(slides):
        if not isinstance(slide, dict):
            continue
        slide.pop("layout_page", None)
        if not use_plan:
            continue
        role, page = plan[i]
        if closed_data and role in {"series_table", "series_chart", "series_takeaway"}:
            table = slide.get("table")
            headers = table.get("headers") if isinstance(table, dict) else None
            metric = (headers[1] if isinstance(headers, list) and len(headers) > 1 and isinstance(headers[1], str)
                      else "Значение")
            exhibit = series_values(role, {"metric": metric}, series, brief)
            if role == "series_takeaway":
                exhibit["bullets"] = ["По этой динамике нельзя определить причину изменения."]
            for key in ("subtitle", "image", "table", "chart", "chart_note", "bullets", "cards", "stats", "flow",
                        "text", "body", "items", "content", "subsections"):
                slide.pop(key, None)
            slide.update(kind="content", **exhibit)
        if role.startswith("cards") and len(slide.get("cards") or []) != int(role[-1]):
            continue
        if page:
            slide["layout_page"] = page
