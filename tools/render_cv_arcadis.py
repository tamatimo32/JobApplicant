"""Render the big-companies CV (Arcadis-style reference) as a one-page A4 PDF.

Usage:  python tools/render_cv_arcadis.py <content.json> <out.pdf>

Visual contract: assets/reference/Thomas_Chacra_CV_Arcadis_Format.pdf
  - name in teal capitals, headline in grey serif, contact line, teal rule
  - photo top right (assets/photo.jpg)
  - teal section headings, bold job titles, grey employer lines, bullets
  - Education, Skills and Languages in two columns
  - **double asterisks** in any text become bold keywords

Fixed sections (contact, summary, education, certifications, languages, links, job titles,
employers and dates) come from assets/cv/big_companies_base.json. A job's file only needs its
headline, skills and experience bullets, e.g. {"headline": ..., "skills": [...], "experience":
[{"bullets": [...]}, ...]}. Other keys still override the base.

Full schema:
  name, headline, contact, headings (optional overrides), summary,
  experience [{title, employer, dates, bullets}], education [{degree, school, years}],
  skills [str], certifications [str], languages [[language, level]],
  links (str or list of str).
`skills_inline` is accepted and ignored: this layout always lists skills in two columns.

Fonts: Open Sans (text and headings) and Noto Serif (headline), both OFL, in assets/fonts.
The reference uses Droid Serif for the headline; Noto Serif is its successor.

The renderer fails rather than shrinking text: one page or an error.
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate, Paragraph, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "assets" / "fonts"
PHOTO = ROOT / "assets" / "photo.jpg"
BASE = ROOT / "assets" / "cv" / "big_companies_base.json"

TEAL = HexColor("#009193")
INK = HexColor("#1A1A1A")
GREY_EMPLOYER = HexColor("#666666")
GREY_SUB = HexColor("#4A4A4A")

PAGE_W, PAGE_H = A4
LEFT = 48.2
RIGHT = PAGE_W - 48.2
COL_LEFT_W = 259.0          # right column starts at LEFT + COL_LEFT_W ≈ 307 pt, as in the reference
PHOTO_BOX = (478.9, PAGE_H - 73.0, 78.75, 72.75)   # x, y (bottom), w, h

DEFAULT_HEADINGS = {
    "summary": "Professional Summary",
    "experience": "Experience",
    "education": "Education",
    "skills": "Skills",
    "certifications": "Certifications",
    "languages": "Languages",
    "links": "Websites, Portfolios, Profiles, Articles",
}


class LayoutOverflow(RuntimeError):
    pass


def register_fonts() -> None:
    pdfmetrics.registerFont(TTFont("OpenSans", str(FONTS / "OpenSans-Regular.ttf")))
    pdfmetrics.registerFont(TTFont("OpenSans-Bold", str(FONTS / "OpenSans-Bold.ttf")))
    pdfmetrics.registerFont(TTFont("NotoSerif", str(FONTS / "NotoSerif-Regular.ttf")))
    from reportlab.pdfbase.pdfmetrics import registerFontFamily
    registerFontFamily("OpenSans", normal="OpenSans", bold="OpenSans-Bold",
                       italic="OpenSans", boldItalic="OpenSans-Bold")


def _styles() -> dict[str, ParagraphStyle]:
    body = dict(fontName="OpenSans", fontSize=8.5, leading=12.5, textColor=INK)
    return {
        "heading": ParagraphStyle("heading", fontName="OpenSans-Bold", fontSize=10.5,
                                  leading=13, textColor=TEAL, spaceBefore=11, spaceAfter=3),
        "summary": ParagraphStyle("summary", **body),
        "job": ParagraphStyle("job", fontName="OpenSans", fontSize=10, leading=13,
                              textColor=INK, spaceBefore=5, spaceAfter=0),
        "employer": ParagraphStyle("employer", fontName="OpenSans-Bold", fontSize=8.5,
                                   leading=12, textColor=GREY_EMPLOYER, spaceAfter=1),
        "bullet": ParagraphStyle("bullet", leftIndent=17.3, bulletIndent=6.8,
                                 bulletFontName="OpenSans", bulletFontSize=8.5, **body),
        "plain": ParagraphStyle("plain", **body),
        "list": ParagraphStyle("list", leftIndent=10.5, bulletIndent=0, fontName="OpenSans",
                               fontSize=8.5, leading=13.5, textColor=INK,
                               bulletFontName="OpenSans", bulletFontSize=8.5),
        "name": ParagraphStyle("name", fontName="OpenSans-Bold", fontSize=20.5, leading=24,
                               textColor=TEAL),
        "headline": ParagraphStyle("headline", fontName="NotoSerif", fontSize=9.5, leading=12,
                                   textColor=GREY_SUB),
        "contact": ParagraphStyle("contact", fontName="OpenSans", fontSize=8, leading=11,
                                  textColor=INK),
    }


def _md(text: str) -> str:
    """Escape XML, then turn **keyword** into bold."""
    escaped = html.escape(str(text), quote=False)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)


def _header_on_page(canvas, name: str, headline: str, contact: str) -> None:
    """Name, headline, teal rule, contact line and photo, at the reference's baselines."""
    canvas.saveState()
    canvas.setFillColor(TEAL)
    canvas.setFont("OpenSans-Bold", 20.5)
    canvas.drawString(LEFT, PAGE_H - 37.5, name.upper())
    canvas.setFillColor(GREY_SUB)
    canvas.setFont("NotoSerif", 9.5)
    canvas.drawString(LEFT + 4, PAGE_H - 50.5, headline)
    canvas.setStrokeColor(TEAL)
    canvas.setLineWidth(1.0)
    canvas.line(LEFT, PAGE_H - 55.5, PHOTO_BOX[0] - 2, PAGE_H - 55.5)
    canvas.setFillColor(INK)
    canvas.setFont("OpenSans", 8)
    canvas.drawString(LEFT, PAGE_H - 67.3, " \u2022  ".join(
        part.strip() for part in contact.split("|")) if contact else "")
    if PHOTO.exists():
        x, y, w, h = PHOTO_BOX
        canvas.drawImage(str(PHOTO), x, y, width=w, height=h)
    canvas.restoreState()


def _bullets(items, style):
    return [Paragraph(_md(t), style, bulletText="•") for t in items if str(t).strip()]


def _two_columns(left, right, style=None):
    """Two borderless columns; the left column is the first half of the list."""
    rows = max(len(left), len(right))
    left = left + [""] * (rows - len(left))
    right = right + [""] * (rows - len(right))
    data = [[l, r] for l, r in zip(left, right)]
    t = Table(data, colWidths=[COL_LEFT_W, RIGHT - LEFT - COL_LEFT_W])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return t


def _split(items):
    half = (len(items) + 1) // 2
    return items[:half], items[half:]


def merge_base(content: dict) -> dict:
    """Fixed sections from assets/cv/big_companies_base.json, with the job's own content on top.

    Per job, only the headline, skills and experience bullets change. Experience entries are
    matched by position, so an entry may give just its bullets; title, employer and dates
    come from the base. Any other key in *content* replaces the base value.
    """
    base = json.loads(BASE.read_text(encoding="utf-8"))
    merged = json.loads(json.dumps(base))
    for key, value in content.items():
        if key == "experience":
            for i, job in enumerate(value):
                if i < len(merged["experience"]):
                    merged["experience"][i] = {**merged["experience"][i], **job}
                else:
                    merged["experience"].append(job)
        else:
            merged[key] = value
    return merged


def build(content: dict, out_path: str) -> None:
    content = merge_base(content)
    register_fonts()
    s = _styles()
    h = {**DEFAULT_HEADINGS, **content.get("headings", {})}
    story = []

    story.append(Paragraph(html.escape(h["summary"]), s["heading"]))
    story.append(Paragraph(_md(content["summary"]), s["summary"]))

    story.append(Paragraph(html.escape(h["experience"]), s["heading"]))
    for job in content.get("experience", []):
        story.append(Paragraph(
            f"<b>{html.escape(job['title'])}</b>, {html.escape(job['dates'])}", s["job"]))
        story.append(Paragraph(html.escape(job["employer"]), s["employer"]))
        story.extend(_bullets(job.get("bullets", []), s["bullet"]))

    story.append(Paragraph(html.escape(h["education"]), s["heading"]))
    edu_cells = []
    for e in content.get("education", []):
        school = html.escape(e.get("school", ""))
        years = f" ({html.escape(e['years'])})" if e.get("years") else ""
        cell = (f"<b>{html.escape(e['degree'])}</b><br/>"
                f"<font name='OpenSans'>{school}{years}</font>")
        edu_cells.append(Paragraph(cell, s["plain"]))
    left, right = _split(edu_cells)
    story.append(_two_columns(left, right))

    story.append(Paragraph(html.escape(h["skills"]), s["heading"]))
    left, right = _split(content.get("skills", []))
    story.append(_two_columns(
        [Paragraph(_md(x), s["list"], bulletText="•") for x in left],
        [Paragraph(_md(x), s["list"], bulletText="•") for x in right]))

    if content.get("certifications"):
        story.append(Paragraph(html.escape(h["certifications"]), s["heading"]))
        story.extend(_bullets(content["certifications"], s["list"]))

    if content.get("languages"):
        story.append(Paragraph(html.escape(h["languages"]), s["heading"]))
        langs = [f"{lang} | {level}" for lang, level in content["languages"]]
        left, right = _split(langs)
        story.append(_two_columns(
            [Paragraph(html.escape(x), s["list"], bulletText="•") for x in left],
            [Paragraph(html.escape(x), s["list"], bulletText="•") for x in right]))

    links = content.get("links", [])
    if links:
        story.append(Paragraph(html.escape(h["links"]), s["heading"]))
        for line in ([links] if isinstance(links, str) else links):
            story.append(Paragraph(_md(line), s["plain"]))

    doc = BaseDocTemplate(out_path, pagesize=A4, title=f"{content['name']} CV",
                          author=content["name"], leftMargin=LEFT, rightMargin=PAGE_W - RIGHT,
                          topMargin=0, bottomMargin=0)
    # The first flowable starts below the header block.
    frame = Frame(LEFT, 30, RIGHT - LEFT, PAGE_H - 30 - 82, id="body",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    def on_page(canvas, _doc):
        _header_on_page(canvas, content["name"], content.get("headline", ""),
                        content.get("contact", ""))

    doc.addPageTemplates([PageTemplate(id="cv", frames=[frame], onPage=on_page)])
    doc.build(story)

    import pymupdf  # only to check the page count of the result
    pages = pymupdf.open(out_path).page_count
    if pages != 1:
        raise LayoutOverflow(f"{pages} pages; the CV must fit on one page. Cut content.")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as fh:
        content = json.load(fh)
    build(content, sys.argv[2])
    print("wrote", sys.argv[2])


if __name__ == "__main__":
    main()
