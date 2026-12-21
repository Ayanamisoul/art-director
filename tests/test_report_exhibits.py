import sys
import tempfile
import unittest
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.assets import place_slide_uploads
from core.blueprint import bind, make_plan
from core.long_deck import report_error, schema_for, series_values, statistics_error
from core.report_text import align_metric, measurement_interval, named_options, report_titles, write_batch
from judge import period_series
from pptx_builder import build_presentation


BRIEF = ("Подготовь 14 слайдов. Медианное ожидание по неделям: 14, 12, 10, 8 минут. Других результатов нет. "
         "Покажи таблицу, диаграмму, схему процесса, сравни варианты, опиши риски.")


class ReportExhibits(unittest.TestCase):
    def test_long_report_titles_preserve_purpose_and_do_not_repeat(self):
        roles = [role for role, _ in make_plan(None, BRIEF)][1:]
        titles = report_titles(roles)
        self.assertEqual(len(set(titles)), 13)
        self.assertTrue(all(len(title) <= 42 for title in titles))
        self.assertEqual(titles[roles.index("risks")], "Риски и ответные меры")
        self.assertIn("Порядок проверки гипотезы", titles)

    def test_repairs_the_invalid_caption_and_keeps_good_stages(self):
        requests = []
        initial = {"lead": "Обслуживание начинается у кассы.", "steps": [
            {"title": "Заказ", "text": "Посетитель выбирает блюда из меню."},
            {"title": "Подготовка", "text": "Новая линия сократила ожидание на 20%."},
            {"title": "Выдача", "text": "Сотрудник сверяет заказ с чеком."}]}

        def ask(schema, prompt, seed=42):
            requests.append(schema["required"])
            if len(requests) == 1:
                return {"slide_6": initial}
            return {"text": "Кухня собирает блюда по номеру заказа."}

        result = write_batch(ask, {"slide_6": ("Путь заказа", "flow", schema_for("flow"))},
                             {}, "", report_error, lambda value, role: "")
        self.assertEqual(requests, [["slide_6"], ["text"]])
        self.assertEqual(result["slide_6"]["steps"][0], initial["steps"][0])
        self.assertEqual(result["slide_6"]["steps"][2], initial["steps"][2])
        self.assertEqual(result["slide_6"]["steps"][1]["text"], "Кухня собирает блюда по номеру заказа.")
        self.assertIn("20%", initial["steps"][1]["text"])

    def test_repair_does_not_publish_editor_instructions(self):
        requests = []
        slide = {"explanation": "Пробы проводят в сравнимые часы.",
                 "example": "Добавь конкретное действие или условие. Избегай словосочетаний без пояснения.",
                 "conclusion": "Затем сопоставляют результаты двух режимов."}

        def ask(schema, prompt, seed=42):
            requests.append(prompt)
            if len(requests) == 1:
                return {"slide_7": slide}
            self.assertNotIn(slide["example"], prompt)
            return {"example": "Наблюдатель записывает время входа в очередь."}

        result = write_batch(ask, {"slide_7": ("Метод замера", "measurement", schema_for("measurement"))},
                             {}, "", report_error, lambda value, role: "")
        self.assertEqual(result["slide_7"]["example"], "Наблюдатель записывает время входа в очередь.")
        self.assertEqual(len(requests), 2)

    def test_use_the_report_statistic_when_describing_measurement(self):
        text = "Сравнение среднего времени ожидания для обоих вариантов."
        self.assertEqual(align_metric(text, BRIEF),
                         "Сравнение медианного времени ожидания для обоих вариантов.")
        self.assertEqual(align_metric(text, "Метод замеров выбирает команда."), text)

    def test_explicit_measurement_interval_is_preserved(self):
        self.assertEqual(measurement_interval(
            "Опиши порядок замера ожидания от входа в очередь до получения блюда, роли кассира."),
            "от входа в очередь до получения блюда")
        self.assertEqual(measurement_interval("Запланируй пилот от начала до конца."), "")

    def test_risk_repair_keeps_the_risk_and_requests_signal_and_action(self):
        requests = []
        slide = {"risk": "Перегружена зона выдачи", "signal": "Перегружена зона выдачи",
                 "response": "Перегружена зона выдачи"}

        def ask(schema, prompt, seed=42):
            requests.append(schema["required"])
            if len(requests) == 1:
                return {"slide_12": slide}
            return {"signal": "Люди перекрывают проход к столам.",
                    "response": "Перенести место ожидания за пределы прохода."}

        result = write_batch(ask, {"slide_12": ("Побочные эффекты", "safeguards", schema_for("safeguards"))},
                             {}, "", report_error, lambda value, role: "")
        self.assertEqual(requests, [["slide_12"], ["signal", "response"]])
        self.assertEqual(result["slide_12"]["risk"], slide["risk"])
        self.assertIn("Перенести", result["slide_12"]["response"])

    def test_explicit_picture_assignments_leave_charts_and_page_count_intact(self):
        slides = [
            {"title": "Обложка", "kind": "title"},
            {"title": "Динамика", "table": {"headers": ["Период", "Значение"], "rows": [["1", "14"]]},
             "chart": "column", "image": "incorrect.jpg"},
            {"title": "Как измерять эффект", "bullets": ["Записывать продолжительность ожидания в минутах."]},
            {"title": "Границы пилота", "bullets": ["Выбрать часы для пилотного запуска."]},
        ]
        names = ["a"*16 + "_hall.jpg", "b"*16 + "_tray.jpg"]
        place_slide_uploads(
            slides, names, "Ставь «hall.jpg» на слайде «Границы пилота», «tray.jpg» на слайде «Как измерять эффект».",
        )
        self.assertEqual(len(slides), 4)
        self.assertNotIn("image", slides[1])
        self.assertEqual(slides[1]["chart"], "column")
        self.assertEqual([slide["image"] for slide in slides[2:]], list(reversed(names)))

    def test_exact_options_are_read_from_brief(self):
        self.assertEqual(named_options("Сравни ровно два варианта: предзаказ и отдельная линия выдачи."),
                         ("предзаказ", "отдельная линия выдачи"))
        self.assertEqual(named_options("Предложи варианты самостоятельно."), ())

    def test_safe_complete_sentence_survives_without_model_retry(self):
        slide = {"explanation": "Пробы проводят в сравнимые часы.",
                 "example": "Замер позволяет оценить типичное ожидание. Время уже уменьшилось на 10%.",
                 "conclusion": "Затем сопоставляют результаты двух режимов."}

        def ask(schema, prompt, seed=42):
            self.assertEqual(schema["required"], ["slide_7"])
            return {"slide_7": slide}

        result = write_batch(ask, {"slide_7": ("Метод замера", "measurement", schema_for("measurement"))},
                             {}, "", report_error, lambda value, role: "")
        self.assertEqual(result["slide_7"]["example"], "Замер позволяет оценить типичное ожидание.")

    def test_median_definition_does_not_substitute_the_mean(self):
        wrong = {"items": [{"term": "Медианное ожидание", "meaning": "Среднее время ожидания."}]}
        right = {"items": [{"term": "Медианное ожидание", "meaning": "Середина упорядоченного ряда замеров."}]}
        self.assertTrue(statistics_error(wrong))
        self.assertFalse(statistics_error(right))

    def test_closed_report_keeps_numbers_and_calculates_change(self):
        layout = make_plan(None, BRIEF)
        roles = [role for role, _ in layout]
        self.assertEqual(len(layout), 14)
        self.assertTrue({"series_table", "series_chart", "series_takeaway", "flow", "matrix", "risks", "decision"}
                        .issubset(roles))
        series = period_series(BRIEF)
        chart = series_values("series_chart", {"metric": "Медианное ожидание"}, series, BRIEF)
        self.assertEqual(chart["table"]["headers"][1], "Медианное ожидание, мин")
        self.assertEqual([r[1] for r in chart["table"]["rows"]], ["14", "12", "10", "8"])
        change = series_values("series_takeaway", {"lead": "Обнаружена динамика."}, series, BRIEF)
        self.assertEqual([b["value"] for b in change["stats"]], ["14 мин", "8 мин", "−6 мин"])
        self.assertTrue(report_error({"example": "Предзаказ повысил загрузку на 10%."}))
        self.assertTrue(report_error({"example": "Персонал сократил очереди."}))
        self.assertFalse(report_error({"example": "Проверьте предзаказ на одном обеденном перерыве."}))

    def test_binding_supplies_the_chart_and_compact_summary_for_any_provider(self):
        plan = make_plan(None, BRIEF)
        chart = next(i for i, slot in enumerate(plan) if slot[0] == "series_chart")
        summary = next(i for i, slot in enumerate(plan) if slot[0] == "series_takeaway")
        slides = [{"title": f"Слайд {i+1}", "bullets": ["Старое пояснение.", "И ещё одно."]}
                  for i in range(len(plan))]
        bind(slides, plan, BRIEF)
        self.assertEqual(slides[chart]["chart"], "column")
        self.assertEqual([row[1] for row in slides[chart]["table"]["rows"]], ["14", "12", "10", "8"])
        self.assertNotIn("bullets", slides[chart])
        self.assertEqual(len(slides[summary]["bullets"]), 1)
        self.assertEqual(slides[summary]["stats"][2]["value"], "−6 мин")

    def test_powerpoint_keeps_chart_and_connected_stages(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            template = path / "sample.pptx"
            out = path / "report.pptx"
            source = Presentation()
            source.slide_width, source.slide_height = Inches(10), Inches(7.5)
            for idx in (0, 1, 0):
                source.slides.add_slide(source.slide_layouts[idx])
            source.save(template)
            chart = series_values("series_chart", {"metric": "Медианное ожидание"}, period_series(BRIEF), BRIEF)
            slides = [{"kind": "title", "title": "Пилот"},
                      {"title": "Динамика", "layout_page": 2, **chart},
                      {"title": "Маршрут заказа", "layout_page": 2, "flow": True, "bullets": ["После оплаты."],
                       "cards": [{"title": "Проверка", "text": "Кассир подтверждает заказ."},
                                 {"title": "Подготовка", "text": "Сотрудник собирает позиции."},
                                 {"title": "Выдача", "text": "Посетитель забирает заказ."}]}]
            build_presentation(out, {"title": "Пилот", "slides": slides}, template=template)
            deck = Presentation(out)
            self.assertEqual((deck.slide_width, deck.slide_height), (Inches(10), Inches(7.5)))
            chart = next(s.chart for s in deck.slides[1].shapes if s.has_chart)
            self.assertEqual(tuple(chart.series[0].values), (14, 12, 10, 8))
            arrows = [s for s in deck.slides[2].shapes if s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE
                      and s.auto_shape_type == MSO_SHAPE.CHEVRON]
            self.assertEqual(len(arrows), 2)
