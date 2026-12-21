"""Editable PowerPoint tables for slide-sized datasets."""
from math import ceil, isfinite, sqrt
import re

from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Pt

from slide_layout import SlideFitError, longest_word_width, text_height
from template_palette import tint


def is_placeholder(text):
    return not text.strip() or text.strip().lower() in {"…", "...", "][", "[]", "{}", "tbd"} or bool(
        re.search(r"\[(?:число|номер|название|заголовок|вставьте|текст|значение|дата|placeholder)(?:\s+[^]]*)?\]",
                  text, re.I))


def checked_table(value):
    if not isinstance(value, dict):
        raise ValueError("Для таблицы нужны headers и rows.")
    headers, rows = value.get("headers"), value.get("rows")
    if not isinstance(headers, list) or not 2 <= len(headers) <= 5 or not all(
            isinstance(h, str) and h.strip() for h in headers):
        raise ValueError("Для таблицы задайте от 2 до 5 названий колонок.")
    if not isinstance(rows, list) or not rows or any(
            not isinstance(r, list) or len(r) != len(headers) or
            any(type(c) not in (str, int, float) for c in r) for r in rows):
        raise ValueError("В каждой строке таблицы нужно значение для каждой колонки.")
    rows = [[str(c) for c in row] for row in rows]
    if any(is_placeholder(c) for row in [headers, *rows] for c in row):
        raise ValueError("Заполните все ячейки таблицы значениями из задания.")
    if sum(len(c) for r in [headers, *rows] for c in r) > 8000:
        raise ValueError("Разделите большую таблицу по темам.")
    return {"headers": headers, "rows": rows}


def add_table(slide, data, bounds, font, ink, surface, background="FFFFFF", header_ink=None):
    x, y, w, h = bounds
    values = [data["headers"], *data["rows"]]
    columns = list(zip(*values))
    weights = [sqrt(max(4, min(80, max(map(len, column))))) for column in columns]
    target_height = min(42, h // (12700*len(values)))
    for size in range(24, 17, -1):
        minimums = [Pt(ceil(max(longest_word_width(text, size, font) for text in col)/.88)+16)
                    for col in columns]
        extra = w - sum(minimums)
        if extra < 0:
            continue
        widths = [min_width + round(extra*weight/sum(weights)) for min_width, weight in zip(minimums, weights)]
        widths[-1] += w - sum(widths)
        heights = []
        for i, row in enumerate(values):
            needed = max(text_height(value, (width/12700-16)*(.91 if i == 0 else .96), size, font)
                         for width, value in zip(widths, row))
            if not isfinite(needed):
                break
            heights.append(Pt(ceil(max(target_height, needed*1.07+11))))
        if len(heights) == len(values) and sum(heights) <= h:
            break
    else:
        raise SlideFitError("Таблица не помещается с кеглем от 18 пт. Сократите подписи или разделите строки.")
    table = slide.shapes.add_table(len(values), len(widths), x, y, w, sum(heights)).table
    table.first_row = table.horz_banding = False
    for col, width in zip(table.columns, widths):
        col.width = width
    numeric = [all(re.fullmatch(r"[+−-]?\d+(?:[.,]\d+)?%?", value) for value in column[1:])
               for column in columns]
    for i, row in enumerate(values):
        table.rows[i].height = heights[i]
        for j, value in enumerate(row):
            cell = table.cell(i, j)
            cell.fill.solid()
            shade = surface if i == 0 else tint(background, surface, .35) if i % 2 == 0 else background
            cell.fill.fore_color.rgb = RGBColor.from_string(shade)
            cell.margin_left = cell.margin_right = Pt(8)
            cell.margin_top = cell.margin_bottom = Pt(4)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.text_frame.word_wrap = True
            para = cell.text_frame.paragraphs[0]
            if j and numeric[j]:
                para.alignment = PP_ALIGN.RIGHT
            run = para.add_run()
            run.text = value
            run.font.name, run.font.size, run.font.bold = font, Pt(size), i == 0
            run.font.color.rgb = RGBColor.from_string((header_ink or ink) if i == 0 else ink)
