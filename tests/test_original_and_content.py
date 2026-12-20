import json
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import fitz
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import workspace
from core import decks, sessions, templates
from core.original import edit_batch, edit_pdf, edit_pptx
from judge import check_deck_request, period_series, reconcile_slide_count
from llm import _local_call, _local_deck
from pptx_builder import build_presentation, normalize_slide
from slide_content import from_outline


def png(color):
    data = BytesIO()
    Image.new("RGB", (36, 24), color).save(data, format="PNG")
    return data.getvalue()


def pptx():
    deck = Presentation()
    for _ in range(2):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        group = slide.shapes.add_group_shape()
        p = group.shapes.add_textbox(0, 0, Inches(4), Inches(1)).text_frame.paragraphs[0]
        p.add_run().text = "Al"
        r = p.add_run()
        r.text = "pha 67 167"
        r.font.bold = True
        slide.shapes.add_table(1, 1, 0, Inches(2), Inches(4), Inches(1)).table.cell(0, 0).text = "Alpha"
        slide.shapes.add_picture(BytesIO(png("blue")), 0, Inches(4))
    out = BytesIO()
    deck.save(out)
    return out.getvalue()


def pdf():
    with fitz.open() as doc:
        for i in range(2):
            page = doc.new_page(width=400, height=200)
            page.insert_text((30, 50), f"Alpha 67 167 page {i+1}")
            page.insert_image(fitz.Rect(55, 75, 235, 195), stream=png("blue"))
        return doc.tobytes()


class OriginalTests(unittest.TestCase):
    def test_batch_uses_original_page_numbers_for_both_formats(self):
        request = "Сделай такую же, удали слайд 1, замени 67 на 91 на слайде 2 и покажи на слайде 2 этот скрин"
        out, count, changed, preview = edit_batch(pdf(), ".pdf", request, png("red"))
        self.assertEqual((count, changed, preview), (1, [1, 2], 1))
        with fitz.open(stream=out, filetype="pdf") as doc:
            self.assertIn("91", doc[0].get_text())
            self.assertIn("167", doc[0].get_text())
            self.assertEqual(doc[0].get_pixmap().pixel(100, 100), (255, 0, 0))
        out, count, changed, preview = edit_batch(pptx(), ".pptx", request, png("red"))
        self.assertEqual((count, changed, preview), (1, [1, 2], 1))
        slide = Presentation(BytesIO(out)).slides[0]
        self.assertEqual(slide.shapes[0].shapes[0].text, "Alpha 91 167")
        self.assertEqual(Image.open(BytesIO(slide.shapes[2].image.blob)).getpixel((0, 0))[:3], (255, 0, 0))

    def test_batch_rejects_conflicts_and_incomplete_instructions(self):
        for request in ("Удали слайд 1; замени 67 на 91 на слайде 1", "Удали слайд 1, замени данные",
                        "Удали слайд 1 и удали слайд 1", "Замени 67 на 91; замени скрин на слайде 2"):
            with self.assertRaises(ValueError):
                edit_batch(pdf(), ".pdf", request)

    def test_scoped_pdf_text_and_other_page_pixels(self):
        raw = pdf()
        out, count, pages = edit_pdf(raw, "text", 2, "67", "91")
        self.assertEqual((count, pages), (2, [2]))
        with fitz.open(stream=raw, filetype="pdf") as before, fitz.open(stream=out, filetype="pdf") as after:
            self.assertEqual(before[0].get_pixmap().digest, after[0].get_pixmap().digest)
            self.assertIn("91", after[1].get_text())
            self.assertIn("167", after[1].get_text())
            self.assertNotIn(" 67 ", after[1].get_text())

    def test_pdf_image_is_not_replaced_in_other_slides(self):
        raw = pdf()
        out, _, _ = edit_pdf(raw, "image", 1, upload=png("red"))
        with fitz.open(stream=out, filetype="pdf") as doc:
            self.assertEqual(doc[0].get_pixmap().pixel(76, 80), (255, 0, 0))
            self.assertEqual(doc[1].get_pixmap().pixel(76, 80), (0, 0, 255))
            self.assertIn("Alpha", doc[0].get_text())

    def test_pptx_text_spans_runs_groups_and_table_cells(self):
        out, count, pages = edit_pptx(pptx(), "text", 1, "Alpha", "Beta")
        self.assertEqual((count, pages), (2, [1]))
        deck = Presentation(BytesIO(out))
        box = deck.slides[0].shapes[0].shapes[0]
        self.assertEqual(box.text, "Beta 67 167")
        self.assertTrue(box.text_frame.paragraphs[0].runs[-1].font.bold)
        self.assertEqual(deck.slides[0].shapes[1].table.cell(0, 0).text, "Beta")
        self.assertEqual(deck.slides[1].shapes[0].shapes[0].text, "Alpha 67 167")

    def test_pptx_image_scope_and_whole_page(self):
        out, _, _ = edit_pptx(pptx(), "image", 2, upload=png("red"))
        deck = Presentation(BytesIO(out))
        self.assertEqual(deck.slides[0].shapes[2].image.blob, png("blue"))
        self.assertEqual(Image.open(BytesIO(deck.slides[1].shapes[2].image.blob)).getpixel((0, 0))[:3], (255, 0, 0))
        out, _, _ = edit_pptx(out, "page", 1, upload=png("green"))
        self.assertEqual(len(Presentation(BytesIO(out)).slides[0].shapes), 1)

    def test_missing_targets_never_change_all_pages(self):
        for edit, source in ((edit_pdf, pdf()), (edit_pptx, pptx())):
            for mode in ("delete", "page", "image"):
                with self.assertRaises(ValueError):
                    edit(source, mode)
            with self.assertRaises(ValueError):
                edit(source, "text", old="missing", new="new")
            out, count, _ = edit(source, "delete", 2)
            self.assertEqual(count, 1)
            with self.assertRaises(ValueError):
                edit(out, "delete", 1)

    def test_local_routes_skip_model(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(sessions, "sessions", {}))
        self.enterContext(patch.object(templates, "TEMPLATES_DIR", root / "templates"))
        (root / "templates").mkdir()
        for module in (workspace, decks):
            self.enterContext(patch.object(module, "DATA_DIR", root))
        client = TestClient(workspace.app)
        with patch.object(workspace, "agent_reply") as agent, patch.object(decks, "render_pptx_previews"):
            for name, source in (("test.pdf", pdf()), ("test.pptx", pptx())):
                response = client.post("/api/edit-original", files={"template": (name, source)},
                                       data={"mode": "text", "old": "Alpha", "new": "Beta"})
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertEqual(data["changed"], [1, 2])
                if data["pdf"]:
                    preview = client.get("/api/original-pdf/" + data["name"] + "/1")
                    self.assertEqual(preview.headers["content-type"], "image/png")
                else:
                    self.assertEqual(len(decks.read_presentation(data["name"])["slides"]), 2)
            response = client.post("/api/create-presentation", data={"compose": "true", "brief": "Title\n\nScope\nExamples"})
            self.assertEqual(response.json()["slides"], 2)
            agent.assert_not_called()


class NewTopicTests(unittest.TestCase):
    def test_empty_cards_numbers_and_table_placeholders_fail(self):
        for item in ({"cards": [{"title": "Label"}]}, {"cards": [{"text": "..."}]},
                     {"stats": [{"value": "44"}]}, {"table": {"headers": ["A", "B"], "rows": [["x", "]["]]}}):
            with self.assertRaises(ValueError):
                normalize_slide({"title": "Example", **item})
        self.assertEqual(normalize_slide({"cards": [{"heading": "A", "items": ["One", "Two"]}]})["cards"],
                         [{"title": "A", "text": "One Two"}])

    def test_outline_preserves_values_and_image_assignment(self):
        slides = from_outline("Title\nPeriod\n\nCounts\nWeek | Total\n1 | 0\n2 | 28\n\nSummary\nA\nB", ["a.png"])
        self.assertEqual(slides[1]["table"]["rows"], [["1", "0"], ["2", "28"]])
        self.assertEqual(slides[2]["image"], "a.png")
        with self.assertRaises(ValueError):
            from_outline("Title\n\nEmpty")

    def test_multi_column_content_uses_real_slots_and_ignores_blank_image_page(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        deck = Presentation()
        deck.slides.add_slide(deck.slide_layouts[0])
        deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_picture(BytesIO(png("blue")), 0, 0)
        slide = deck.slides.add_slide(deck.slide_layouts[3])
        slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(2), Inches(2), Inches(3), Inches(3))
        deck.slides.add_slide(deck.slide_layouts[0])
        deck.save(root / "source.pptx")
        page = {"kind": "content", "title": "Compare", "frame": True, "cards": [
            {"title": "A", "text": "First case"}, {"title": "B", "text": "Second case"}]}
        with patch("pptx_builder._template_analysis", return_value={}):
            build_presentation(root / "out.pptx", {"slides": [page]}, template=root / "source.pptx")
        result = Presentation(root / "out.pptx").slides[0]
        self.assertEqual([box.text for box in result.placeholders], ["Compare", "A\nFirst case", "B\nSecond case"])
        self.assertFalse(any(s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE for s in result.shapes))

    def test_local_report_drops_invented_conversions_and_preserves_input_units(self):
        from llm import _restore_metrics
        from slide_table import checked_table
        with self.assertRaises(ValueError):
            checked_table({"headers": ["Итог", "Заявки [число]"], "rows": [["1", "5"]]})
        brief = "По неделям 2, 4, 7. Средний срок составил 1,2 рабочего дня."
        pages = [{"title": "Сроки", "bullets": ["Средний срок 1,2 рабочих дня.", "То есть 6 часов."]}]
        _restore_metrics(brief, pages, period_series(brief))
        self.assertEqual(pages[0]["bullets"], ["Средний срок составил 1,2 рабочего дня."])

    def test_saved_count_overrules_judge_but_missing_literals_still_surface(self):
        brief = "Сделай 5 слайдов. Для разбора байтов используй B8 05 00."
        slides = [{"title": "Title"} for _ in range(5)]
        issues = ["количество слайдов не совпадает (требовалось 5, предоставлено 3)", "Нет примера"]
        self.assertEqual(reconcile_slide_count(issues, brief, slides), ["Нет примера"])
        self.assertEqual(reconcile_slide_count(issues, brief, slides[:3]), issues)
        self.assertIn("B8 05 00", check_deck_request(brief, slides)[0])
        slides[1]["bullets"] = ["Код b8 05 00"]
        self.assertEqual(check_deck_request(brief, slides), [])

    def test_summary_is_preserved_instead_of_repeating_the_whole_table(self):
        from llm import _restore_metrics
        pages = [{"title": "Показатели", "bullets": ["Первая — 11", "Вторая — 5", "Третья — 4"]}]
        brief = "За месяц было 20 заказов, по неделям 11, 5, 4. Средний срок 1,2 дня. Сделай 4 слайда."
        _restore_metrics(brief, pages, period_series(brief))
        self.assertEqual(pages[0]["bullets"], ["За месяц было 20 заказов.", "Средний срок 1,2 дня."])

    def test_local_schema_and_checks_protect_ordered_series(self):
        request = "Сделай 4 слайда и таблицу по неделям 13, 12, 0, 21."
        messages = [{"role": "system", "content": "Правила"}, {"role": "user", "content": request}]
        schema = _local_deck(messages)["response_format"]["json_schema"]["schema"]
        self.assertEqual(len(schema["required"]), 4)
        args = _local_call({"content": json.dumps({"cover": {"title": "Test"},
            "slide_2": {"title": "Data", "value_column": "Calls"}})}, messages)
        slides = json.loads(args["tool_calls"][0]["function"]["arguments"])["slides"]
        self.assertEqual([r[1] for r in slides[1]["table"]["rows"]], ["13", "12", "0", "21"])
        self.assertEqual(len(check_deck_request(request, slides)), 1)
        self.assertTrue(any("пропущенные" in issue for issue in check_deck_request(request, [{}])))
        bad = check_deck_request(request, [*slides, {"bullets": ["13 дней"]}, {}])
        self.assertTrue(any("единицы" in issue for issue in bad))
        self.assertIsNone(period_series("По неделям 0,5, 1,2, 1,3"))
