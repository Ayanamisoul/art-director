import json
import sys
import unittest
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.blueprint import bind, instruction, make_plan, parse_plan
from core.long_deck import flagged_pages, generate, generation_schema, invalid_fields, schema_for


class DeckPlanTests(unittest.TestCase):
    def test_judge_uses_file_count_and_catches_wrong_operand_count(self):
        from judge import check_deck_request, reconcile_slide_count
        brief = "Ассемблер x86-64 на 16 слайдов"
        slides = [{"bullets": ["INC RAX"]} for _ in range(16)]
        slides[14] = {"bullets": ["INC RAX 3; DEC RBX 2"]}
        self.assertIn("Слайд 15", check_deck_request(brief, slides)[0])
        self.assertEqual(reconcile_slide_count(["Количество слайдов не соответствует 16"], brief, slides), [])
        slides[14] = {"bullets": ["RAX = 3. После INC RAX получим 4."]}
        self.assertEqual(check_deck_request(brief, slides), [])

    def test_judge_can_address_multiple_slide_numbers_and_require_an_answer(self):
        self.assertEqual(flagged_pages("Слайд 2 и 3. На слайдах 15, 16 проверь 40 рублей.", 16), [1, 2, 14, 15])
        self.assertEqual(schema_for("wide", "Задание для самостоятельного решения")["required"],
                         ["question", "steps", "answer"])

    def test_long_lines_are_rewritten_instead_of_truncated(self):
        schema = schema_for("split")
        self.assertNotIn("maxLength", json.dumps(generation_schema(schema)))
        page = {"explanation": "Принцип", "example": "Фрагмент", "conclusion": "Вывод"}
        self.assertFalse(invalid_fields(page, schema))
        for bad in ["Строка\nСтрока", "a" * 115, "", "..."]:
            self.assertTrue(invalid_fields({**page, "example": bad}, schema))

    def test_empty_pptx_placeholders_are_planned(self):
        from pptx import Presentation
        with tempfile.TemporaryDirectory() as temp:
            deck = Presentation()
            for kind in (0, 1, 0):
                deck.slides.add_slide(deck.slide_layouts[kind])
            path = Path(temp) / "blank.pptx"
            deck.save(path)
            plan = make_plan(path, "Сравнение на 8 слайдах, не добавляй таблицу")
            self.assertTrue(all(page == 2 and role != "table" for role, page in plan[1:]))

    def test_repeatable_order_uses_source_rows(self):
        catalog = [("cards2", 7), ("cards3", 9), ("split", 4), ("wide", 5)]
        brief = "Сравнение моделей на 16 слайдах"
        with patch("core.blueprint._catalog", return_value=catalog):
            plan = make_plan(Path("test.pdf"), brief)
            self.assertEqual(make_plan(Path("test.pdf"), brief), plan)
        self.assertEqual(parse_plan(instruction(plan)), plan)
        self.assertEqual(len(plan), 16)
        self.assertEqual(plan[2], ["cards2", 7])
        self.assertEqual(plan[7], ["cards3", 9])
        self.assertEqual(plan[5], ["table", 5])
        pages = [{"layout_page": 17} for _ in plan]
        pages[2]["cards"] = [{}, {}]
        bind(pages, plan)
        self.assertEqual(pages[2]["layout_page"], 7)
        self.assertNotIn("layout_page", pages[7])
        self.assertEqual(pages[5]["layout_page"], 5)
        self.assertFalse(any("source_slide" in page for page in pages))

    def test_short_requests_and_ordered_series_keep_existing_path(self):
        self.assertEqual(make_plan(None, "Сделай 5 слайдов"), [])
        self.assertEqual(make_plan(None, "Подробно, до 10 слайдов"), [])
        self.assertEqual(make_plan(None, "10 слайдов, таблица по дням: 1, 2, 3, 4"), [])
        self.assertEqual(len(make_plan(None, "Подробный материал по теме")), 14)

    def test_only_flagged_slide_is_rewritten(self):
        plan = make_plan(None, "8 слайдов")
        slides = [{"title": f"Тема {i}", "bullets": ["исходный текст"]} for i in range(1, 9)]
        args = json.dumps({"slides": slides})
        messages = [{"role": "system", "content": instruction(plan)}, {"role": "user", "content": "8 слайдов"},
                    {"role": "assistant", "tool_calls": [{"function": {
                        "name": "save_presentation", "arguments": args}}]},
                    {"role": "user", "content": "Слайд 7. Исправь пример."}]
        update = {"slide_7": {"explanation": "суть", "example": "новый пример", "conclusion": "вывод"}}
        response = {"message": {"content": json.dumps(update)}}
        with patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(response).encode())) as send:
            deck = generate("test", messages, plan, 5)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(deck["slides"][5]["bullets"][1], "новый пример")
        self.assertEqual(deck["slides"][:5], slides[1:6])
        self.assertEqual(deck["slides"][-1], slides[-1])
