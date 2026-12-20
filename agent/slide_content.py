"""Разбиение слайдов по смысловым границам до подбора кегля."""
import re
import textwrap

from pptx_builder import MAX_BULLETS, MAX_BULLET_LEN, MAX_SUB, MAX_SUB_LEN, MAX_TOTAL_LINES, uses_body


def from_outline(text, images=()):
    """Build slides from an explicit outline, preserving the author's facts."""
    if len(text) > 60000:
        raise ValueError("Разделите текст на части до 60 000 символов.")
    blocks = re.split(r"\n[ \t]*\n+|\n(?=#{1,3} )", text.replace("\r\n", "\n").strip())
    slides = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        heading = re.sub(r"^#{1,3}\s+", "", lines.pop(0))
        if not slides:
            cover = {"kind": "title", "title": heading}
            if len(lines) == 1 and len(lines[0]) <= 90 and len(blocks) > 1:
                cover["subtitle"] = lines.pop()
            slides.append(cover)
            if not lines:
                continue
        if not lines:
            raise ValueError(f"Добавьте текст под заголовком «{heading}». Разделяйте слайды пустой строкой.")
        slide = {"kind": "content", "title": heading}
        if len(lines) > 1 and all("|" in line for line in lines):
            rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines
                    if not re.fullmatch(r"[-:| ]+", line)]
            if len(rows) < 2:
                raise ValueError("Добавьте заголовки колонок и строки с данными.")
            slide["table"] = {"headers": rows[0], "rows": rows[1:]}
        else:
            slide["bullets"] = lines
        slides.append(slide)
    if len(slides) < 2:
        raise ValueError("Введите заголовок, затем с новой строки добавьте текст.")
    available = [s for s in slides[1:] if "table" not in s]
    if len(images) > len(available):
        raise ValueError("Каждому изображению нужен отдельный текстовый слайд. Добавьте разделы или уберите лишние изображения.")
    for slide, image in zip(available, images):
        slide["image"] = image
    return slides


def _phrases(text, limit):
    if len(text) <= limit:
        return [text] if text else []
    pieces = []
    for sentence in re.split(r"(?<=[.!?…])\s+|\n+", text):
        pieces.extend(textwrap.wrap(sentence, limit, break_long_words=False, break_on_hyphens=False))
    return pieces


def _items(bullets):
    for b in bullets:
        text = b["text"] if isinstance(b, dict) else b
        parts = _phrases(text, MAX_BULLET_LEN)
        subs = [s for sub in b.get("sub", []) for s in _phrases(sub, MAX_SUB_LEN)] if isinstance(b, dict) else []
        if subs:
            yield from parts[:-1]
            for i in range(0, len(subs), MAX_SUB):
                yield {"text": parts[-1], "sub": subs[i:i+MAX_SUB]}
        else:
            yield from parts


def _lines(item):
    return [item["text"], *item.get("sub", [])] if isinstance(item, dict) else [item]


def _continued(slide):
    title = slide["title"]
    return {**slide, "title": title if title.endswith(" (продолжение)") else title + " (продолжение)",
            "subtitle": "", "image": ""}


def paginate_slide(slide):
    if "source_slide" in slide or not uses_body(slide):
        return [slide]
    role = slide.get("kind", "content")
    if role in ("title", "closing", "section"):
        content = {**slide, "kind": "content"}
        if role == "title":
            cover = {**slide, "bullets": [], "stats": [], "cards": [], "image": ""}
            cover.pop("table", None)
            return [cover, *paginate_slide({**content, "subtitle": ""})]
        pages = paginate_slide(content)
        pages[-1 if role == "closing" else 0]["kind"] = role
        return pages
    if slide.get("subtitle"):
        slide = {**slide, "bullets": [slide["subtitle"], *slide.get("bullets", [])], "subtitle": ""}
    bullets, cards, stats = (slide.get(key) or [] for key in ("bullets", "cards", "stats"))
    if slide.get("table"):
        table = slide["table"]
        other = dict(slide)
        del other["table"]
        result = paginate_slide(other) if any((bullets, cards, stats, slide.get("image"))) else []
        for start in range(0, len(table["rows"]), 6):
            page = _continued(slide) if result else slide
            result.append({**page, "bullets": [], "cards": [], "stats": [], "image": "",
                           "table": {**table, "rows": table["rows"][start:start+6]}})
        return result
    length = sum(len(line) for b in bullets for line in _lines(b))
    length += sum(len(value) for c in [*cards, *stats] for value in c.values())
    if length > 8000:
        raise ValueError(f"«{slide['title']}»: в одном блоке {length} символов. "
                         "Выделите основные мысли и разделите исходник по темам.")
    # Карточки с длинной аргументацией получают свои страницы.
    if cards and (len(cards) not in (2, 3, 4) or any(len(c["text"]) > 200 or len(c["title"]) > 60 for c in cards)):
        result = []
        if bullets or stats:
            result.extend(paginate_slide({**slide, "cards": []}))
        for card in cards:
            page = {**slide, "title": card["title"] or slide["title"], "bullets": [card["text"] or card["title"]],
                    "subtitle": "", "cards": [], "stats": []}
            if result:
                page.pop("image", None)
            result.extend(paginate_slide(page))
        return result
    if len(stats) > 3:
        result = []
        for i in range(0, len(stats), 3):
            page = slide if i == 0 else {**_continued(slide), "bullets": [], "cards": []}
            result.extend(paginate_slide({**page, "stats": stats[i:i+3]}))
        return result

    pages, group = [], []
    chars = lines = 0
    for item in _items(bullets):
        values = _lines(item)
        size = sum(map(len, values))
        # Редакционный предел, дополнительно проверяемый по физическим размерам поля.
        budget = 340 if not pages and slide.get("image") else 540
        repeated_heading = (group and isinstance(group[-1], dict) and isinstance(item, dict)
                            and item["text"] == group[-1]["text"])
        if group and (repeated_heading or len(group) >= MAX_BULLETS or lines + len(values) > MAX_TOTAL_LINES
                      or chars + size > budget):
            pages.append(group)
            group, chars, lines = [], 0, 0
        group.append(item)
        chars += size
        lines += len(values)
    pages.append(group)

    result = []
    for i, group in enumerate(pages):
        page = {**(slide if i == 0 else _continued(slide)), "bullets": group}
        if i < len(pages)-1:
            page.update(cards=[], stats=[])
        result.append(page)
    return result


def split_for_space(slide):
    """Дополнительный разрез при переполнении конкретного поля выбранного шаблона."""
    if "source_slide" in slide or not uses_body(slide):
        return []
    if slide.get("kind") in ("section", "closing"):
        pages = split_for_space({**slide, "kind": "content"})
        if pages:
            pages[-1 if slide["kind"] == "closing" else 0]["kind"] = slide["kind"]
        return pages
    first, more = dict(slide), _continued(slide)
    items, cards, stats = (slide.get(key) or [] for key in ("bullets", "cards", "stats"))
    if slide.get("table"):
        table = slide["table"]
        if len(table["rows"]) < 2:
            return []
        middle = (len(table["rows"]) + 1) // 2
        first["table"] = {**table, "rows": table["rows"][:middle]}
        more["table"] = {**table, "rows": table["rows"][middle:]}
    elif stats and (items or cards):
        first["stats"] = []
        more.update(bullets=[], cards=[])
    elif cards and items:
        first["cards"] = []
        more["bullets"] = []
    elif len(items) > 1:
        middle = (len(items) + 1) // 2
        first["bullets"], more["bullets"] = items[:middle], items[middle:]
    elif len(items) == 1 and isinstance(items[0], dict) and items[0].get("sub"):
        heading, details = items[0]["text"], items[0]["sub"]
        if len(details) > 1:
            middle = (len(details) + 1) // 2
            first["bullets"] = [{"text": heading, "sub": details[:middle]}]
            more["bullets"] = [{"text": heading, "sub": details[middle:]}]
        elif slide.get("image"):
            first["bullets"] = []
        elif len(title := slide["title"].removesuffix(" (продолжение)") + " — " + heading) <= 110:
            return [{**slide, "title": title, "bullets": details}]
        else:
            return []
    elif cards:
        if len(cards) == 4:
            first["cards"], more["cards"] = cards[:2], cards[2:]
        else:
            return [{**(first if i == 0 else more), "cards": [], "title": c["title"] or slide["title"],
                     "bullets": _phrases(c["text"] or c["title"], MAX_BULLET_LEN)}
                    for i, c in enumerate(cards)]
    elif len(stats) > 1:
        first["stats"], more["stats"] = stats[:1], stats[1:]
    elif slide.get("image") and (items or stats):
        first.update(bullets=[], stats=[])
    elif len(stats) == 1:
        stat = stats[0]
        return [{**slide, "stats": [], "bullets": _phrases(" — ".join(
            str(stat[k]) for k in ("value", "caption") if stat.get(k)), MAX_BULLET_LEN)}]
    elif len(items) == 1 and isinstance(items[0], str):
        text = items[0].strip()
        breaks = list(re.finditer(r"(?<=[.!?…])\s+", text)) or list(re.finditer(r"\s+", text))
        if not breaks:
            return []
        cut = min(breaks, key=lambda match: abs(match.start() - len(text)/2))
        first["bullets"], more["bullets"] = [text[:cut.start()]], [text[cut.end():]]
    else:
        return []
    return [first, more]
