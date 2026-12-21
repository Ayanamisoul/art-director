import json
import sys
import tempfile
import unittest
from pathlib import Path

import fitz
from pptx import Presentation

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.blueprint import make_plan
from core.trace import OPS, evaluate, example
from pptx_builder import build_presentation


class TeachingExhibits(unittest.TestCase):
    def test_partial_review_requires_evidence(self):
        from judge import check_cited_issues
        excerpt = "Слайд 2. Процессор выполняет машинный код."
        verdict = {"ok": False, "issues": ["Слайд 2. Отсутствуют примеры."], "status": "issues"}
        self.assertEqual(check_cited_issues(verdict, excerpt)["status"], "unavailable")
        verdict["issues"].append("Слайд 2. Проверьте фразу «Процессор выполняет машинный код».")
        self.assertEqual(check_cited_issues(verdict, excerpt)["issues"], verdict["issues"][1:])

    def test_syntax_labels_follow_operand_order(self):
        state = dict(title="Запись команды", explanation="Мнемоника и операнды", RAX=10, RBX=4,
                     step1=dict(op="MOV", dest="RBX", operand="RAX"))
        page = example(state, "syntax", ("MOV",), ("RAX", "RBX"))
        self.assertIn("MOV RBX, RAX", page["bullets"][0])
        self.assertEqual(page["stats"][1]["value"], "RBX")
        self.assertIn("Первый операнд", page["stats"][1]["caption"])
        self.assertEqual(page["stats"][2]["value"], "RAX")
        self.assertIn("Второй операнд", page["stats"][2]["caption"])

    def test_numeric_report_charts_use_supplied_series(self):
        from llm import _local_call, _local_deck
        brief = "5 слайдов Затраты. По месяцам: 11, 12, 14. Построй диаграмму."
        messages = [{"role": "system", "content": "Готовь презентацию"}, {"role": "user", "content": brief}]
        schema = _local_deck(messages)["response_format"]["json_schema"]["schema"]
        self.assertIn("value_column", schema["properties"]["slide_2"]["properties"])
        message = {"content": json.dumps({"cover": {"title": "Затраты"}, "slides": [{"title": "Данные",
                                                                                    "value_column": "Рубли"}]})}
        call = _local_call(message, messages)
        chart_slide = json.loads(call["tool_calls"][0]["function"]["arguments"])["slides"][1]
        self.assertEqual(chart_slide["chart"], "column")
        self.assertEqual([r[1] for r in chart_slide["table"]["rows"]], ["11", "12", "14"])

    def test_integer_examples_respect_intel_operand_order(self):
        state = {"RAX": 10, "RBX": 4}
        steps = [{"op": "MOV", "dest": "RBX", "src": "RAX"}, {"op": "DEC", "dest": "RBX"},
                 {"op": "ADD", "dest": "RAX", "src": "RBX"}, {"op": "SUB", "dest": "RBX", "src": 2},
                 {"op": "INC", "dest": "RAX"}]
        rows = evaluate(state, steps)
        self.assertEqual(rows[-1], ("INC RAX", {"RAX": 20, "RBX": 7}, "19 + 1"))
        self.assertEqual(state, {"RAX": 10, "RBX": 4})
        for invalid in [{"op": "INC", "dest": "RAX", "src": 3},
                        {"op": "MOV", "dest": "RDX", "src": 7},
                        {"op": "SUB", "dest": "RAX", "src": 15}]:
            with self.assertRaises(ValueError):
                evaluate(state, [invalid])

    def test_generated_values_survive_chart_export_in_pdf_template(self):
        seed = dict(title="Изменение регистра", explanation="Проследим значение.", RAX=10, RBX=4,
                    step1=dict(op="ADD", dest="RAX", operand="RBX"),
                    step2=dict(op="DEC", dest="RAX", operand="2"),
                    step3=dict(op="MOV", dest="RAX", operand="RBX"),
                    step4=dict(op="INC", dest="RAX", operand="RBX"))
        plot = example(seed, "plot", OPS, ("RAX", "RBX"))
        self.assertEqual([r[1] for r in plot["table"]["rows"]], ["10", "14", "13", "4", "5"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            source = path / "sample.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page(width=960, height=540)
                page.insert_text((55, 180), "Title", fontsize=50)
                page = pdf.new_page(width=960, height=540)
                page.draw_rect((325, 0, 960, 540), fill=(.96, .95, .94), color=None)
                page.insert_text((55, 155), "Exhibit", fontsize=42)
                for x in (480, 540, 600):
                    page.draw_rect((x, 165, x+46, 380), fill=(.9, .2, .1), color=None)
                pdf.new_page(width=960, height=540)
                pdf.save(source)
            brief = "Ассемблер x86-64 на 16 слайдах. Инструкции MOV, ADD, SUB, DEC, INC. Регистры RAX и RBX."
            plan = make_plan(source, brief)
            self.assertIn(["plot", 2], plan)
            destination = path / "chart.pptx"
            build_presentation(destination,
                               {"title": "Учебный пример", "slides": [
                                   {"kind": "title", "title": "Учебный пример"}, dict(plot, layout_page=2)]},
                               template=source)
            slide = Presentation(destination).slides[1]
            chart = next(shape.chart for shape in slide.shapes if shape.has_chart)
            self.assertEqual(tuple(chart.series[0].values), (10, 14, 13, 4, 5))
            self.assertEqual(str(chart.series[0].format.fill.fore_color.rgb), "E5331A")
