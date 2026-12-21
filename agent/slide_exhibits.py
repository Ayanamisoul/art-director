"""Editable visual explanations shared by the PowerPoint and PDF template paths."""
from math import ceil, log10
import re

from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Pt

from slide_layout import SlideFitError, fit_body, track_text
from template_palette import tint


def column_chart(slide, box, table, font, ink, accent):
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_MARK

    rows = table["rows"]
    if len(table["headers"]) != 2 or not 2 <= len(rows) <= 6:
        return False
    if not all(re.fullmatch(r"\d{1,10}", str(row[1])) for row in rows):
        return False
    values = [int(row[1]) for row in rows]
    data = CategoryChartData()
    data.categories = [row[0] for row in rows]
    data.add_series(table["headers"][1], values)
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *box, data).chart
    chart.has_legend = False
    chart.has_title = True
    chart.chart_title.text_frame.text = table["headers"][1]
    chart.font.name, chart.font.size = font, Pt(17)
    chart.font.color.rgb = RGBColor.from_string(ink)
    top = max(1, max(values))
    scale = 10 ** int(log10(max(1, top // 5)))
    step = next(n * scale for n in (1, 2, 5, 10) if n * scale >= top / 6)
    chart.value_axis.minimum_scale = 0
    chart.value_axis.major_unit = step
    chart.value_axis.maximum_scale = (top // step + 1) * step
    for axis in (chart.category_axis, chart.value_axis):
        axis.major_tick_mark = XL_TICK_MARK.NONE
    plot = chart.plots[0]
    plot.gap_width = 55
    plot.has_data_labels = True
    plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
    plot.data_labels.show_value = True
    plot.data_labels.font.bold = True
    plot.data_labels.font.size = Pt(19)
    fill = chart.series[0].format.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor.from_string(accent)
    return True


def add_flow(slide, box, stages, font, ink, accent, background, *, connected=True):
    """Lay out named blocks using the active template palette."""
    x, y, width, height = box
    count = len(stages)
    gap = max(Pt(16), round(width*.039))
    panel_width = (width-gap*(count-1))//count
    panel_height = min(height, Pt(222))
    pad = Pt(10)

    def paint(shape, color):
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor.from_string(color)
        shape.line.fill.background()
        shape.shadow.inherit = False

    def label(bounds, rows, size, regular=False):
        text_box = slide.shapes.add_textbox(*bounds)
        track_text(text_box)
        frame = text_box.text_frame
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.NONE
        for j, (text, ratio) in enumerate(rows):
            p = frame.paragraphs[0] if not j else frame.add_paragraph()
            p.line_spacing = 1.
            if not j:
                p.space_after = Pt(8)
            run = p.add_run()
            run.text = text
            run.font.name, run.font.size, run.font.bold = font, Pt(size*ratio), not (regular or j)
            run.font.color.rgb = RGBColor.from_string(ink)

    def fit(rows, w, h):
        return fit_body(rows, .90*w/12700, .90*h/12700, low=18, high=23, font=font, spacing=.32)

    def panel(left, top, w, h):
        surface = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, w, h)
        paint(surface, tint(background, accent, .10))

    stage_rows = [[(s["title"], 1.4 if not connected and len(s["title"]) <= 15 else 1.14),
                   (s["text"], 1.)] for s in stages]
    try:
        sizes = [fit(rows, panel_width-2*pad, panel_height-2*pad) for rows in stage_rows]
    except SlideFitError:
        # A narrow slide can use horizontal rows with a separate heading column.
        row_gap = Pt(14)
        row_h = (height-(count-1)*row_gap)//count
        heading_width = int(width*.33)
        for i, stage in enumerate(stages):
            top = y+i*(row_h+row_gap)
            panel(x, top, width, row_h)
            paint(slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, top, Pt(3), row_h), accent)
            if i and connected:
                arrow = slide.shapes.add_shape(MSO_SHAPE.CHEVRON, x+heading_width//2-Pt(6),
                                               top-row_gap+Pt(1), Pt(12), row_gap-Pt(2))
                arrow.rotation = 90
                paint(arrow, accent)
            for name, left, w in (("title", x, heading_width), ("text", x+heading_width, width-heading_width)):
                rows = [(stage[name], 1.)]
                size = fit(rows, w-2*pad, row_h-2*pad)
                label((left+pad, top+pad, w-2*pad, row_h-2*pad), rows, size, regular=name=="text")
        return
    y += min(Pt(12), max(0, (height-panel_height)//6))
    for i, (rows, size) in enumerate(zip(stage_rows, sizes)):
        left = x+i*(panel_width+gap)
        panel(left, y, panel_width, panel_height)
        paint(slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, y, panel_width, Pt(3)), accent)
        if i and connected:
            arrow = slide.shapes.add_shape(MSO_SHAPE.CHEVRON, left-gap+Pt(2), y+panel_height//2-Pt(7),
                                           gap-Pt(4), Pt(14))
            paint(arrow, accent)
        label((left+pad, y+pad, panel_width-2*pad, panel_height-2*pad), rows, size)
