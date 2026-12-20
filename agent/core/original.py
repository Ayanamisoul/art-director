"""Local edits to source slides. Only explicitly addressed content may change."""
from collections import Counter
from io import BytesIO
import re

import fitz
from PIL import Image, ImageOps
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn

from pptx_builder import _check_source_text, _replace_paragraph_brand


def find_text(old):
    if not old.strip():
        raise ValueError("Укажите текст, который нужно заменить.")
    # Do not change 67 inside 167 or 670.
    return re.compile((r"(?<!\d)" if old[0].isdigit() else "") +
                      r"\s+".join(map(re.escape, old.split())) +
                      (r"(?!\d)" if old[-1].isdigit() else ""), re.I)


def _validate(mode, page_no, old, new, upload):
    if mode == "text":
        if not old.strip() or not new.strip():
            raise ValueError("Укажите исходный текст и замену.")
    elif mode not in {"page", "image", "delete"} or page_no is None:
        raise ValueError("Выберите действие и укажите номер страницы.")
    if mode in {"page", "image"} and not upload:
        raise ValueError("Прикрепите файл для замены.")


def _pages(count, number):
    if number is None:
        return range(count)
    if not 1 <= number <= count:
        raise ValueError(f"В файле {count} стр. Укажите номер от 1 до {count}.")
    return [number - 1]


def _pick(images, number):
    if not images:
        raise ValueError("На странице нет отдельного изображения. Оно может быть частью фона.")
    if number is None and len(images) > 1:
        raise ValueError(f"На странице {len(images)} изображений. Укажите номер сверху вниз, слева направо.")
    if number is not None and not 1 <= number <= len(images):
        raise ValueError(f"На странице {len(images)} изображений. Проверьте номер.")
    return images[(number or 1) - 1]


def parse_edits(request):
    """Only unambiguous replacements. Never silently discard an unknown clause."""
    verb = r"(?:замени(?:ть)?|поменяй|обнови|измени|удали(?:ть)?|убери|покажи|поставь)"
    page = r"(?:на\s+)?(?:слайд[ае]?|страниц[аеуы])\s*№?\s*(\d+)"
    request = re.sub(r"^(?:пожалуйста[,\s]+)?(?:сделай такую же(?: презентацию)?[,:\s]+)?",
                     "", request.strip(), flags=re.I)
    clauses = re.split(r"(?:[;\n]+\s*|[,.]?\s+(?:и\s+)?(?=" + verb + r"\s))", request, flags=re.I)
    if not 1 <= len(clauses) <= 16:
        raise ValueError("За один раз можно применить от 1 до 16 правок.")
    edits = []
    for clause in clauses:
        clause = clause.strip(" ,.\t")
        targets = re.findall(page, clause, re.I)
        if len(targets) > 1:
            raise ValueError("Укажите одну страницу в каждой правке.")
        number = int(targets[0]) if targets else None
        command = re.sub(r"\s*" + page + r"[:,]?", "", clause, flags=re.I).strip()
        if number and re.fullmatch(r"удали(?:ть)?|убери", command, re.I):
            edits.append(("delete", number, "", "", None))
            continue
        match = re.fullmatch(verb + r"\s+(?:(?:этот|это|эту|новый|новое)\s+)?"
                             r"(?:скрин(?:шот)?|изображение|картинку|фото)(?:\s*№?\s*(\d+))?", command, re.I)
        if match and number and not re.match("удали|убери", command, re.I):
            edits.append(("image", number, "", "", int(match[1]) if match[1] else None))
            continue
        pair = re.fullmatch(r"(?:замени(?:ть)?|поменяй|обнови|измени)\s+(?:название компании\s+|число\s+)?"
                            r'(«[^»]+»|"[^"]+"|[^\s]+)\s+на\s+(«[^»]+»|"[^"]+"|[^\s]+)', command, re.I)
        if pair and not re.fullmatch("данные|название|компанию|число|текст", pair[1], re.I):
            old, new = (v[1:-1] if v.startswith(('«', '"')) else v for v in pair.groups())
            edits.append(("text", number, old, new, None))
            continue
        raise ValueError(f"Уточните правку «{clause[:90]}». Например, «замени 67 на 72 на слайде 7». "
                         "Фразы из нескольких слов заключите в кавычки. Разделите команды точкой с запятой.")
    return edits


def edit_batch(source, suffix, request, upload=None):
    edits = parse_edits(request)
    deleted = [page for mode, page, *_ in edits if mode == "delete"]
    if len(set(deleted)) != len(deleted) or any(
            page in deleted for mode, page, *_ in edits if mode != "delete"):
        raise ValueError("На удаляемом слайде указана ещё одна правка.")
    if sum(mode == "image" for mode, *_ in edits) != int(bool(upload)):
        raise ValueError("Для замены одного скриншота прикрепите одно изображение.")
    edit = edit_pdf if suffix == ".pdf" else edit_pptx
    changed = set()
    # Keep every number relative to the original until all replacements succeed.
    ordered = [e for e in edits if e[0] != "delete"]
    ordered.extend(("delete", n, "", "", None) for n in sorted(deleted, reverse=True))
    for mode, page, old, new, image_no in ordered:
        source, count, touched = edit(source, mode, page, old, new, upload, image_no)
        if mode == "text" and not set(touched).difference(deleted):
            raise ValueError("Искомый текст найден только на удаляемых слайдах.")
        changed.update(touched)
    first = min(changed.difference(deleted), default=min(changed))
    preview = min(count, first - sum(n < first for n in deleted))
    return source, count, sorted(changed), preview


def _image(data):
    with Image.open(BytesIO(data)) as original:
        image = ImageOps.exif_transpose(original).convert("RGBA")
        out = BytesIO()
        image.save(out, format="PNG")
        return out.getvalue(), image.width / image.height


def _fit(rect, ratio):
    w, h = min(rect.width, rect.height*ratio), min(rect.height, rect.width/ratio)
    x, y = rect.x0+(rect.width-w)/2, rect.y0+(rect.height-h)/2
    return fitz.Rect(x, y, x+w, y+h)


def _pdf_text(doc, page, pattern, replacement):
    lines = [line for block in page.get_text("rawdict", flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
             for line in block.get("lines", [])]
    changes = []
    # MuPDF in WebAssembly can report Unnamed-T3 instead of a Type3 span name.
    outline_text = any(font[2] == "Type3" for font in page.get_fonts(full=True))
    drawings = page.get_drawings() if outline_text else []
    for line in lines:
        chars = [(char, span) for span in line["spans"] for char in span["chars"]]
        text = "".join(c["c"] for c, _ in chars)
        for match in pattern.finditer(text):
            if tuple(line["dir"]) != (1., 0.) or page.rotation:
                raise ValueError("Поворот текста не поддерживается. Используйте исходный PPTX.")
            found = chars[match.start():match.end()]
            span = found[0][1]
            rect = fitz.Rect(found[0][0]["bbox"])
            for char, _ in found:
                rect |= fitz.Rect(char["bbox"])
            base = found[0][0]["origin"][1]
            # Narrow redactions protect neighbouring lines with overlapping font boxes.
            mid = (rect.y0 + rect.y1) / 2
            target = fitz.Rect(rect.x0+.1, mid-rect.height*.08, rect.x1-.1, mid+rect.height*.08)
            if any(target.intersects(other["bbox"]) for other in lines if other is not line):
                raise ValueError(f"На странице {page.number+1} текст пересекается с соседней строкой.")
            face = _pdf_font(doc, page, span, replacement)
            width = face.text_length(replacement, fontsize=span["size"])
            left, right = rect.x0, rect.x1
            if not text[:match.start()].strip() and not text[match.end():].strip():
                if rect.x1 > page.rect.width*.8:
                    left = max(rect.x1 - width, page.rect.width*.52,
                               max((b["bbox"][2]+4 for b in lines if b is not line and
                                    b["bbox"][2] <= rect.x0 and b["bbox"][1] < rect.y1 and
                                    b["bbox"][3] > rect.y0), default=0))
                    left = min(rect.x0, left)
                elif rect.x0 < page.rect.width*.3:
                    right = min(rect.x0+width, page.rect.width*.95,
                                min((b["bbox"][0]-4 for b in lines if b is not line and
                                     b["bbox"][0] >= rect.x1 and b["bbox"][1] < rect.y1 and
                                     b["bbox"][3] > rect.y0), default=page.rect.width))
                    right = max(rect.x1, right)
            size = span["size"] * min(1., (right-left)/max(width, .01))
            if size < span["size"]*.68:
                raise ValueError(f"Страница {page.number+1}. Замена слишком длинная для исходного поля.")
            x = right - face.text_length(replacement, fontsize=size) if rect.x1 > page.rect.width*.8 and not text[match.end():].strip() else left
            color = tuple(c/255 for c in span["color"].to_bytes(3, "big"))
            cover = None
            if outline_text:
                # Figma exports selectable text and a second visible layer of vector outlines.
                ink = [p["rect"] for p in drawings if p.get("fill") and p["rect"].intersects(target)
                       and p["rect"].height < rect.height * 1.3 and len(p["items"]) > 4]
                if ink:
                    area = fitz.Rect(rect.x0, max(rect.y0-2, min(b.y0 for b in ink)-1),
                                     rect.x1, min(rect.y1+rect.height*.25, max(b.y1 for b in ink)+1))
                    sample = page.get_pixmap(clip=area + (-2, -2, 2, 2), alpha=False)
                    pixels = sample.samples
                    background = Counter(zip(pixels[::3], pixels[1::3], pixels[2::3])).most_common(1)[0][0]
                    cover = (area, tuple(c/255 for c in background))
            changes.append((target, (x, base), face, size, color, cover))
    if changes:
        for target, *_ in changes:
            page.add_redact_annot(target, fill=False, cross_out=False)
        page.apply_redactions(images=0, graphics=0)
        for _, pos, face, size, color, cover in changes:
            if cover:
                page.draw_rect(cover[0], fill=cover[1], color=None)
            writer = fitz.TextWriter(page.rect)
            writer.append(pos, replacement, font=face, fontsize=size)
            writer.write_text(page, color=color)
    return len(changes)


def _pdf_font(doc, page, span, text):
    family = span["font"].split("+")[-1]
    if not family.startswith(("Type3", "Unnamed-T3")):
        for xref, _, _, base, *_ in page.get_fonts():
            if not xref or base.split("+")[-1] != family:
                continue
            data = doc.extract_font(xref)[3]
            if data:
                try:
                    font = fitz.Font(fontbuffer=data)
                    if font.is_writable and all(font.has_glyph(ord(c)) for c in text):
                        return font
                except (RuntimeError, ValueError):
                    pass
    return fitz.Font("hebo" if span["flags"] & 16 else "helv")


def edit_pdf(source, mode, page_no=None, old="", new="", upload=None, image_no=None):
    _validate(mode, page_no, old, new, upload)
    touched = []
    with fitz.open(stream=source, filetype="pdf") as doc:
        if doc.needs_pass:
            raise ValueError("Для правки нужен PDF без пароля.")
        for i in _pages(len(doc), page_no):
            page = doc[i]
            if mode == "delete":
                if len(doc) == 1:
                    raise ValueError("Нельзя удалить единственную страницу.")
                doc.delete_page(i)
            elif mode == "text":
                if not _pdf_text(doc, page, find_text(old), new):
                    continue
            elif mode == "image":
                images = sorted(page.get_image_info(xrefs=True), key=lambda x: (x["bbox"][1], x["bbox"][0]))
                target = _pick(images, image_no)
                region = fitz.Rect(target["bbox"])
                if any(region.intersects(other["bbox"]) for other in images if other is not target):
                    raise ValueError("Здесь изображения наложены друг на друга. Выберите замену всей страницы.")
                png, ratio = _image(upload)
                page.add_redact_annot(region, fill=False, cross_out=False)
                page.apply_redactions(images=1, graphics=0, text=1)
                page.insert_image(_fit(region, ratio), stream=png)
            elif mode == "page":
                if upload.startswith(b"%PDF"):
                    with fitz.open(stream=upload, filetype="pdf") as replacement:
                        if len(replacement) != 1 or replacement.needs_pass:
                            raise ValueError("Загрузите одностраничный PDF без пароля.")
                        doc.insert_pdf(replacement, start_at=i)
                else:
                    png, ratio = _image(upload)
                    rect = page.rect
                    doc.new_page(pno=i, width=rect.width, height=rect.height).insert_image(_fit(rect, ratio), stream=png)
                doc.delete_page(i+1)
            else:
                raise ValueError("Неизвестный тип правки.")
            touched.append(i+1)
        if not touched:
            raise ValueError("Не найден исходный текст. Проверьте написание и номер страницы. В скане текст может быть частью изображения.")
        return doc.tobytes(garbage=3, deflate=True), len(doc), touched


def _walk(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk(shape.shapes)
        else:
            yield shape


def edit_pptx(source, mode, page_no=None, old="", new="", upload=None, image_no=None):
    prs = Presentation(BytesIO(source))
    _validate(mode, page_no, old, new, upload)
    touched = []
    indices = _pages(len(prs.slides), page_no)
    if mode == "delete":
        from pptx_builder import _delete_slide
        if len(prs.slides) == 1:
            raise ValueError("Нельзя удалить единственный слайд.")
        _delete_slide(prs, prs.slides[indices[0]])
        touched.append(indices[0]+1)
        indices = []
    for i in indices:
        slide = prs.slides[i]
        shapes = list(_walk(slide.shapes))
        if mode == "text":
            pattern = find_text(old)
            fields = [sh for sh in shapes if sh.has_text_frame]
            for field in fields:
                if pattern.search(field.text):
                    _check_source_text(slide, field, pattern.sub(lambda m: new, field.text), i+1)
            frames = [sh.text_frame for sh in fields]
            frames.extend(cell.text_frame for sh in shapes if sh.has_table
                          for row in sh.table.rows for cell in row.cells)
            matches = [p for frame in frames for p in frame.paragraphs if pattern.search(p.text)]
            if not matches:
                continue
            for para in matches:
                expected = pattern.sub(lambda m: new, para.text)
                _replace_paragraph_brand(para, pattern, new)
                if para.text != expected:
                    raise ValueError(f"Слайд {i+1}. Поле содержит специальный символ или перенос.")
        elif mode == "image":
            pics = sorted((sh for sh in shapes if sh._element.tag == qn("p:pic")),
                          key=lambda sh: (sh.top, sh.left))
            picture = _pick(pics, image_no)
            png, ratio = _image(upload)
            _, rid = slide.part.get_or_add_image_part(BytesIO(png))
            old_id = picture._element.blip_rId
            picture._element.xpath("./p:blipFill/a:blip")[0].set(qn("r:embed"), rid)
            for node in picture._element.xpath("./p:blipFill/a:srcRect"):
                node.getparent().remove(node)
            w, h = picture.width, picture.height
            width, height = min(w, round(h*ratio)), min(h, round(w/ratio))
            picture.left += (w-width)//2
            picture.top += (h-height)//2
            picture.width, picture.height = width, height
            if old_id and not slide._element.xpath(f'.//a:blip[@r:embed="{old_id}"]'):
                slide.part.drop_rel(old_id)
        elif mode == "page":
            if upload.startswith(b"%PDF"):
                with fitz.open(stream=upload, filetype="pdf") as replacement:
                    if len(replacement) != 1 or replacement.needs_pass:
                        raise ValueError("Загрузите PDF с одной страницей.")
                    p = replacement[0]
                    zoom = 2000/max(p.rect.width, p.rect.height)
                    upload = p.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes("png")
            png, ratio = _image(upload)
            for sh in list(slide.shapes):
                sh._element.getparent().remove(sh._element)
            slide._element.set("showMasterSp", "0")
            w, h = prs.slide_width, prs.slide_height
            width, height = min(w, round(h*ratio)), min(h, round(w/ratio))
            slide.shapes.add_picture(BytesIO(png), (w-width)//2, (h-height)//2, width, height)
        else:
            raise ValueError("Неизвестный тип правки.")
        touched.append(i+1)
    if not touched:
        raise ValueError("Текст не найден в полях и таблицах. Проверьте написание и номер слайда.")
    output = BytesIO()
    prs.save(output)
    return output.getvalue(), len(prs.slides), touched
