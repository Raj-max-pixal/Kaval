"""Turns blocks into PDF, DOCX and TXT bytes. Nothing here opens a network connection."""

import html
import io
import logging
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from backend.docs.content import Block, plain_text

FONTS = Path(__file__).with_name("fonts")
# Control characters that XML forbids, and marks that can show a file name backwards.
_HIDDEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff\u202a-\u202e\u2066-\u2069]")
_HASH = re.compile(r"[0-9a-f]{64}")
_INDENTED = re.compile(r"\s*(?:→|•)|\s{2,}")


def clean(text: str) -> str:
    return _HIDDEN.sub("", text)


# --- PDF ---------------------------------------------------------------------
class PdfNotAvailable(RuntimeError):
    """WeasyPrint or its Pango libraries are missing on this computer."""


@lru_cache
def _weasyprint():
    # Imported late: on Windows without Pango the import itself fails, and the rest must still work.
    try:
        import weasyprint
        from weasyprint.text.fonts import FontConfiguration
    except (ImportError, OSError) as error:
        raise PdfNotAvailable from error
    logging.getLogger("weasyprint").setLevel(logging.ERROR)     # its font notes are not useful here
    return weasyprint, FontConfiguration


def pdf_ready() -> bool:
    try:
        _weasyprint()
        return True
    except PdfNotAvailable:
        return False


_CSS = "".join(
    f"@font-face {{ font-family: '{family}'; font-weight: {weight}; src: url('{(FONTS / name).as_uri()}'); }}\n"
    for family, weight, name in (
        ("Kavalan Latin", 400, "NotoSans-Regular.ttf"), ("Kavalan Latin", 700, "NotoSans-Bold.ttf"),
        ("Kavalan Tamil", 400, "NotoSansTamil-Regular.ttf"), ("Kavalan Tamil", 700, "NotoSansTamil-Bold.ttf"),
        ("Kavalan Arrows", 400, "NotoSansMath-Arrows.ttf"))) + """
@page { size: A4; margin: 20mm 18mm 22mm; @bottom-left { content: element(footer); }
        @bottom-right { content: counter(page) " / " counter(pages); font: 8pt 'Kavalan Latin'; color: #444; } }
body { font: 10pt/1.5 'Kavalan Latin', 'Kavalan Tamil', 'Kavalan Arrows', sans-serif; color: #111; overflow-wrap: break-word; }
.footer { position: running(footer); font-size: 8pt; color: #444; white-space: nowrap; }
h1 { font-size: 16pt; margin: 0 0 4mm; } h2 { font-size: 11.5pt; margin: 5mm 0 1.5mm; break-after: avoid; }
p { margin: 0 0 2.5mm; white-space: pre-wrap; } .line { margin: 0; min-height: 1.5em; } .in { margin-left: 5mm; }
ul { margin: 0 0 3mm; padding-left: 6mm; } .keep { break-inside: avoid; margin-bottom: 4mm; }
table { width: 100%; border-collapse: collapse; margin: 0 0 4mm; table-layout: fixed; }
td, th { border: 0.4pt solid #888; padding: 1mm 1.5mm; text-align: left; vertical-align: top; font-size: 8.5pt; }
tr { break-inside: avoid; } thead { display: table-header-group; } th { background: #eee; }
.pairs td { font-size: 9.5pt; } .pairs td:first-child { width: 32%; font-weight: 700; }
.notice { border: 0.8pt solid #333; padding: 2mm 3mm; font-weight: 700; break-inside: avoid; }
.hash { font-size: 6.6pt; white-space: nowrap; }
.break { break-after: page; }
"""


def _html_block(b: Block) -> str:
    e = lambda x: html.escape(clean(x))     # noqa: E731
    if b.kind == "title":
        return f"<h1>{e(b.text)}</h1>"
    if b.kind == "heading":
        return f"<h2>{e(b.text)}</h2>"
    if b.kind == "items":
        return "<ul>" + "".join(f"<li>{e(x)}</li>" for x in b.rows) + "</ul>"
    if b.kind == "lines":
        lines = "".join(f'<p class="line{" in" if _INDENTED.match(x) else ""}">{e(x.strip())}</p>' for x in b.rows)
        return f'<div{" class=keep" if len(b.rows) < 12 else ""}>{lines}</div>'
    if b.kind == "pairs":
        return '<table class="pairs">' + "".join(f"<tr><td>{e(k)}</td><td>{e(x)}</td></tr>" for k, x in b.rows) + "</table>"
    if b.kind == "table":
        columns = "".join(f'<col style="width:{w}%">' for w in b.widths)
        head = "".join(f"<th>{e(x)}</th>" for x in b.head)
        body = "".join("<tr>" + "".join(f"<td{' class=hash' if _HASH.fullmatch(x) else ''}>{e(x)}</td>" for x in r) + "</tr>" for r in b.rows)
        return f"<table><colgroup>{columns}</colgroup><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    return '<div class="break"></div>' if b.kind == "break" else f'<p class="{b.kind}">{e(b.text)}</p>'


def pdf(blocks: list[Block], title: str, footer: str, author: str, language: str, at: datetime) -> bytes:
    weasyprint, FontConfiguration = _weasyprint()

    class OnlyBundledFonts(weasyprint.urls.URLFetcher):
        def fetch(self, url, headers=None):
            if not url.startswith(FONTS.as_uri() + "/"):
                raise ValueError("documents may only load the bundled fonts")
            return super().fetch(url, headers)

    fetcher, fonts = OnlyBundledFonts(allowed_protocols=("file",)), FontConfiguration()
    page = (f'<html lang="{"en" if language == "EN" else "ta"}"><head><meta charset="utf-8"><title>{html.escape(clean(title))}</title>'
            f'<meta name="author" content="{html.escape(author)}"></head><body>'
            f'<div class="footer">{html.escape(clean(footer))}</div>{"".join(map(_html_block, blocks))}</body></html>')
    css = weasyprint.CSS(string=_CSS, font_config=fonts, url_fetcher=fetcher)
    return weasyprint.HTML(string=page, url_fetcher=fetcher).write_pdf(stylesheets=[css], font_config=fonts)


# --- DOCX --------------------------------------------------------------------
_WORD_FONT = "Nirmala UI"       # part of Windows 8 and later; has Latin, Tamil and the rupee sign


def _style(style, size: float, bold: bool = False) -> None:
    style.font.name, style.font.size, style.font.bold = _WORD_FONT, Pt(size), bold
    style.font.color.rgb = None
    properties = style.element.get_or_add_rPr()
    fonts = properties.get_or_add_rFonts()
    for name in list(fonts.attrib):
        if name.endswith("Theme"):
            del fonts.attrib[name]
    for script in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        fonts.set(qn(script), _WORD_FONT)
    # Word uses separate size and bold settings for Tamil.
    for tag, value in (("w:szCs", str(int(size * 2))), *((("w:bCs", "1"),) if bold else ())):
        for old in properties.findall(qn(tag)):
            properties.remove(old)
        element = OxmlElement(tag)
        element.set(qn("w:val"), value)
        properties.append(element)


def _bold(paragraph) -> None:
    for run in paragraph.runs:
        run.font.bold = run.font.cs_bold = True


def _field(paragraph, code: str) -> None:
    for kind in ("begin", None, "end"):
        run = paragraph.add_run()
        element = OxmlElement("w:fldChar" if kind else "w:instrText")
        if kind:
            element.set(qn("w:fldCharType"), kind)
        else:
            element.text = code
        run._r.append(element)


def _word_table(document, rows: list[list[str]], widths: list[int], header: bool) -> None:
    table = document.add_table(len(rows), len(rows[0]), style="Table Grid")
    table.autofit = False
    for column, width in zip(table.columns, widths):
        column.width = Cm(17.4 * width / 100)
    cells = table._cells        # reading table.cell(r, c) each time is very slow for long tables
    for i, value in enumerate(x for r in rows for x in r):
        cell, column = cells[i], i % len(widths)
        cell.width = Cm(17.4 * widths[column] / 100)
        cell.text = clean(value)
        cell.paragraphs[0].style = document.styles["Cell"]
        if _HASH.fullmatch(value):
            cell.paragraphs[0].runs[0].font.size = Pt(6)
        if (header and i < len(widths)) or (not header and column == 0):
            _bold(cell.paragraphs[0])
    if header:
        repeat = OxmlElement("w:tblHeader")
        table.rows[0]._tr.get_or_add_trPr().append(repeat)
    document.add_paragraph().paragraph_format.space_after = Pt(0)


def docx(blocks: list[Block], title: str, footer: str, author: str, language: str, at: datetime) -> bytes:
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(1.8)
    section.top_margin = section.bottom_margin = Cm(2)
    for name, size, bold in (("Normal", 10, False), ("Title", 16, True), ("Heading 2", 11.5, True), ("List Bullet", 10, False)):
        _style(document.styles[name], size, bold)
    document.styles["Normal"].paragraph_format.space_after = Pt(6)
    for line in document.styles["Title"].element.pPr.findall(qn("w:pBdr")):
        document.styles["Title"].element.pPr.remove(line)
    small = document.styles.add_style("Cell", WD_STYLE_TYPE.PARAGRAPH)
    small.base_style = document.styles["Normal"]
    _style(small, 8.5)
    small.paragraph_format.space_after = Pt(0)
    properties = document.core_properties
    properties.author = properties.last_modified_by = author
    properties.title, properties.comments = clean(title)[:255], ""
    properties.created = properties.modified = at.astimezone(tz=None).replace(tzinfo=None)

    for b in blocks:
        text = clean(b.text)
        if b.kind == "title":
            document.add_paragraph(text, style="Title")
        elif b.kind == "heading":
            document.add_paragraph(text, style="Heading 2")
        elif b.kind == "items":
            for x in b.rows:
                document.add_paragraph(clean(x), style="List Bullet")
        elif b.kind == "lines":
            for x in b.rows:
                paragraph = document.add_paragraph(clean(x).strip())
                paragraph.paragraph_format.space_after = Pt(0)
                if _INDENTED.match(x):
                    paragraph.paragraph_format.left_indent = Cm(0.5)
            paragraph.paragraph_format.space_after = Pt(8)
        elif b.kind == "pairs":
            _word_table(document, [list(r) for r in b.rows], [32, 68], header=False)
        elif b.kind == "table":
            _word_table(document, [b.head, *b.rows], b.widths, header=True)
        elif b.kind == "break":
            document.add_page_break()
        else:
            paragraph = document.add_paragraph(text)
            if b.kind == "notice":
                _bold(paragraph)
    end = section.footer.paragraphs[0]
    end.style = small
    end.add_run(clean(footer) + "    ")
    _field(end, "PAGE")
    end.add_run(" / ")
    _field(end, "NUMPAGES")
    end.alignment = WD_ALIGN_PARAGRAPH.LEFT
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def txt(blocks: list[Block]) -> bytes:
    return clean(plain_text(blocks)).replace("\n", "\r\n").encode("utf-8")     # Notepad line breaks
