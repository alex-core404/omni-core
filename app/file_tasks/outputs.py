"""Render a bounded data model. No model-supplied code, paths, formulas or markup."""
import csv
import re
import textwrap
from html import escape
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from pydantic import BaseModel, Field
from app.file_tasks.inputs import InvalidFile


class Chart(BaseModel):
    label: str = Field(max_length=60)
    categories: list[str] = Field(min_length=2, max_length=8)
    values: list[float] = Field(min_length=2, max_length=8)


class Section(BaseModel):
    title: str = Field(max_length=180)
    body: str = Field(max_length=6000)
    image: int | None = None
    chart: Chart | None = None


class Report(BaseModel):
    title: str = Field(max_length=100)
    answer: str = Field(max_length=12000)
    formats: list[str] = Field(default_factory=list, max_length=7)
    columns: list[str] = Field(default_factory=list, max_length=32)
    rows: list[list[str | int | float | None]] = Field(default_factory=list, max_length=2000)
    sections: list[Section] = Field(default_factory=list, max_length=60)
    accent: str = "27635B"
    cover: Section | None = Field(default=None, exclude=True)
    slide_sources: list[str] = Field(default_factory=list, exclude=True)


def clean(value):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value if value is not None else ""))


def table(r):
    if not r.columns:
        return [["Раздел", "Текст"], *[[s.title, s.body] for s in r.sections or [Section(title=r.title, body=r.answer[:6000])]]]
    if any(len(row) != len(r.columns) for row in r.rows):
        raise InvalidFile("Число столбцов в таблице не совпало. Уточните список полей.")
    return [r.columns, *r.rows]


def plain(r):
    content = [r.title]
    content.extend(s.title + "\n" + s.body for s in r.sections)
    if not r.sections:
        content.append(r.answer)
    if r.columns:
        content.extend("\t".join(map(clean, row)) for row in table(r))
    return "\n\n".join(content)


def spreadsheet(out, r, color):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    sheet = book.active
    sheet.title = "Данные"
    sheet.freeze_panes = "A2"
    for i, row in enumerate(table(r), 1):
        for j, value in enumerate(row, 1):
            cell = sheet.cell(i, j)
            if isinstance(value, (float, int)):
                cell.value = value
            else:
                if len(clean(value))>32767:
                    raise InvalidFile("Слишком длинное значение для ячейки Excel.")
                cell.value = clean(value)
                cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if i == 1:
                cell.fill = PatternFill("solid", fgColor=color)
                cell.font = Font(color="FFFFFF", bold=True)
            elif i % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="EFF4F6")
    for j, col in enumerate(sheet.columns, 1):
        sheet.column_dimensions[get_column_letter(j)].width = min(58, max(16, 3 + max(len(clean(c.value)) for c in col)))
    sheet.auto_filter.ref = sheet.dimensions
    book.save(out)


def word(out, r):
    from docx import Document
    doc = Document()
    doc.add_heading(clean(r.title), 0)
    for sec in r.sections:
        doc.add_heading(clean(sec.title), 1)
        doc.add_paragraph(clean(sec.body))
    if not r.sections and not r.columns:
        doc.add_paragraph(clean(r.answer))
    if r.columns:
        grid = table(r)
        if len(grid)*len(r.columns) > 4000:
            raise InvalidFile("Для такой большой таблицы запросите Excel.")
        t = doc.add_table(rows=0, cols=len(r.columns))
        t.style = "Light Shading Accent 1"
        for row in grid:
            for cell, value in zip(t.add_row().cells, row):
                cell.text = clean(value)
    doc.save(out)


def pdf_report(out, r):
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph
    font = next((p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                             "/System/Library/Fonts/Supplemental/Arial.ttf") if Path(p).exists()), None)
    if not font:
        raise InvalidFile("Для PDF нужен шрифт DejaVu Sans на сервере.")
    pdfmetrics.registerFont(TTFont("OmniSans", font))
    story = []
    def add(text, size=11):
        style = ParagraphStyle("omni", fontName="OmniSans", fontSize=size, leading=size*1.4,
                               spaceAfter=10, keepWithNext=size>11)
        story.append(Paragraph(escape(clean(text)).replace("\n", "<br/>"), style))
    add(r.title, 20)
    for sec in r.sections:
        add(sec.title, 15)
        add(sec.body)
    if not r.sections and not r.columns:
        add(r.answer)
    if r.columns:
        for i, row in enumerate(r.rows, 1):
            add(str(i) + ". " + " · ".join(f"{k}: {clean(v)}" for k, v in zip(r.columns, row)))
    SimpleDocTemplate(out, title=r.title).build(story)


def slides(out, r, color, images):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt
    from pptx.enum.text import MSO_ANCHOR
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from PIL import Image
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    def label(x,y,w,h,body,size,ink,bold=False):
        frame = slide.shapes.add_textbox(*map(Inches,(x,y,w,h))).text_frame
        frame.auto_size = None
        frame.word_wrap = True
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        frame.text = clean(body)
        for p in frame.paragraphs:
            p.font.name = "Arial"
            p.font.bold = bold
            p.font.size = Pt(size)
            p.font.color.rgb = RGBColor.from_string(ink)
    pages = [r.cover or Section(title=r.title,body=""), *r.sections]
    if len(pages)==1:
        pages.append(Section(title="Главное",body=r.answer[:6000]))
    for i, sec in enumerate(pages):
        img = sec.image
        chart = sec.chart
        art = bool(not chart and img and 1 <= img <= len(images))
        width = 6.1 if chart else 7.1 if art else 11.6
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        if i == 0 and r.slide_sources:
            slide.notes_slide.notes_text_frame.text = "Источники\n" + "\n".join(r.slide_sources)
        fill = slide.background.fill
        fill.solid()
        cover = i == 0 and not chart and len(sec.body) <= 120
        fill.fore_color.rgb = RGBColor.from_string(color if cover else "F5F7F9")
        if chart:
            if len(chart.categories)!=len(chart.values):
                raise InvalidFile("Число подписей диаграммы не совпадает с данными.")
            series = CategoryChartData()
            series.categories = chart.categories
            series.add_series(chart.label,chart.values)
            graph = slide.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED,
                Inches(7.25), Inches(1.7), Inches(5.5), Inches(4.5),series).chart
            graph.has_title = True
            graph.chart_title.text_frame.text = chart.label
            graph.chart_title.text_frame.paragraphs[0].font.size = Pt(16)
            graph.category_axis.tick_labels.font.size = Pt(12)
            graph.value_axis.tick_labels.font.size = Pt(11)
            bars = graph.series[0].format.fill
            bars.solid()
            bars.fore_color.rgb = RGBColor.from_string(color)
        if art:
            with Image.open(BytesIO(images[img-1])) as source:
                ratio = source.width / source.height
            # Keep the whole subject visible, including wide views and diagrams.
            w = 6.25 if ratio > 1.15 else 5
            width = 13.333 - w - 1.45
            h = min(7.5, w / ratio)
            w = h * ratio
            slide.shapes.add_picture(BytesIO(images[img-1]), Inches(13.333-w),
                                     Inches((7.5-h)/2), Inches(w), Inches(h))
        ink = "FFFFFF" if cover else color
        label(.74,.37,4,.45,f"{i+1:02}   /   {len(pages):02}",14,ink,True)
        if cover:
            label(.74,1.3,width,3.2 if sec.body else 4.9,sec.title,40 if len(sec.title)<55 else 30,ink,True)
            if sec.body:
                label(.74,4.55,width,2.1,sec.body,18,ink)
            continue
        label(.74,.92,width,1.6,sec.title,30 if len(sec.title)<55 else 22,ink,True)
        lines = sum(max(1,len(textwrap.wrap(line, max(24,int(width * 5.3))))) for line in sec.body.splitlines())
        if lines > 14 or len(sec.title)>105:
            raise InvalidFile("На слайде слишком много текста. Попросите более короткие тезисы.")
        label(.74,2.55,width,4.45,sec.body,20 if lines<=9 else 16,"223044")
    deck.save(out)


def render(r, images):
    color = r.accent.strip("#").upper()
    if not re.fullmatch("[0-9A-F]{6}",color) or sum(bytes.fromhex(color)) > 370:
        color = "246058"
    stem = re.sub(r'[^\w .()-]', '', r.title).strip(' .')[:65] or "Результат"
    result = []
    preview = plain(r)
    if not r.formats:
        return []
    if r.columns:
        table(r)
    for ext in dict.fromkeys(r.formats):
        out = BytesIO()
        if ext == "xlsx":
            spreadsheet(out,r,color)
        elif ext == "docx":
            word(out,r)
        elif ext == "pptx":
            slides(out,r,color,images)
        elif ext == "pdf":
            pdf_report(out,r)
        elif ext == "txt":
            out.write(preview.encode())
        elif ext == "csv":
            buf = StringIO()
            writer = csv.writer(buf, delimiter=";")
            for row in table(r):
                writer.writerow([("'" if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else "")+clean(v) for v in row])
            out.write(buf.getvalue().encode("utf-8-sig"))
        elif ext == "zip":
            continue
        else:
            raise InvalidFile("Неизвестный формат результата.")
        sample = preview
        if ext in ("csv","xlsx"):
            sample = "\n".join(" · ".join(map(clean,row)) for row in table(r)[:25])
        elif ext == "pptx":
            sample = "\n\n".join([r.title]+[f"{i}. {s.title}\n{s.body}" for i,s in enumerate(r.sections,2)])
        result.append((stem+"."+ext, out.getvalue(), sample[:1800]))
    if "zip" in r.formats and not result:
        raise InvalidFile("Укажите форматы файлов для архива.")
    if "zip" in r.formats and result:
        out = BytesIO()
        with ZipFile(out,"w",ZIP_DEFLATED) as z:
            for name,data,_ in result:
                z.writestr(name,data)
        return [(stem+".zip",out.getvalue(),"\n".join(item[0] for item in result))]
    return result
