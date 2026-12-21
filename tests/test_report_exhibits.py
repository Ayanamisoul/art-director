import sys
import tempfile
import unittest
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.blueprint import make_plan
from core.long_deck import report_error, series_values, statistics_error
from judge import period_series
from pptx_builder import build_presentation


BRIEF = ("Подготовь 14 слайдов. Медианное ожидание по неделям: 14, 12, 10, 8 минут. Других результатов нет. "
         "Покажи таблицу, диаграмму, схему процесса, сравни варианты, опиши риски.")


class ReportExhibits(unittest.TestCase):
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
