"""Render a big-companies (single-column) CV, optionally followed by a cover letter, as one A4 PDF.

Usage:  python tools/render_bigcompanies_cv.py <content.json> <out.pdf>

The JSON keys are: name, headline, contact (one line), summary, experience (list of
{title, employer, dates, bullets}), education (list of {degree, school, years}),
skills (list), certifications (list), languages (list of [language, level]),
links (one line), and optionally cover_letter {heading, paragraphs, closing, signature}.
Section order follows applications/_TEMPLATE/content_bigcompanies.template.md.
"""
import json
import sys

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer

NAVY = HexColor("#1F3A5F")
GREY = HexColor("#555555")


def _styles():
    base = dict(fontName="Helvetica", fontSize=9.5, leading=12.5)
    return {
        "name": ParagraphStyle("name", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=NAVY),
        "role": ParagraphStyle("role", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=GREY),
        "contact": ParagraphStyle("contact", fontSize=9, leading=12, textColor=GREY),
        "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=NAVY, spaceBefore=8, spaceAfter=2),
        "body": ParagraphStyle("body", spaceAfter=3, **base),
        "job": ParagraphStyle("job", fontName="Helvetica-Bold", fontSize=9.5, leading=12.5),
        "co": ParagraphStyle("co", fontName="Helvetica-Oblique", fontSize=9.5, leading=12.5, textColor=GREY, spaceAfter=1),
        "bullet": ParagraphStyle("bullet", leftIndent=10, bulletIndent=0, spaceAfter=1, **base),
        "letter": ParagraphStyle("letter", fontName="Helvetica", fontSize=10, leading=14, spaceAfter=7),
    }


def _check(texts):
    for t in texts:
        assert "\u2014" not in t, f"em dash in: {t[:60]}"


DEFAULT_HEADINGS = {
    "summary": "Profile", "experience": "Professional experience", "education": "Education",
    "skills": "Skills", "certifications": "Certifications", "languages": "Languages", "links": "Profiles",
}


def _cv_story(c, s):
    h = {**DEFAULT_HEADINGS, **c.get("headings", {})}
    story = [Paragraph(c["name"].upper(), s["name"]),
             Paragraph(c["headline"], s["role"]),
             Paragraph(c["contact"], s["contact"]),
             HRFlowable(width="100%", thickness=0.8, color=NAVY, spaceBefore=6, spaceAfter=2),
             Paragraph(h["summary"], s["h"]),
             Paragraph(c["summary"], s["body"]),
             Paragraph(h["experience"], s["h"])]
    for job in c["experience"]:
        # Title on its own line, then employer and dates: plain text parses cleanly in ATS.
        block = [Paragraph(job["title"], s["job"]),
                 Paragraph(f"{job['employer']}  |  {job['dates']}", s["co"])]
        block += [Paragraph(b, s["bullet"], bulletText="\u2022") for b in job.get("bullets", [])]
        block.append(Spacer(1, 4))
        story.append(KeepTogether(block))
    story.append(Paragraph(h["education"], s["h"]))
    for ed in c["education"]:
        years = f", {ed['years']}" if ed.get("years") else ""
        story.append(Paragraph(f"<b>{ed['degree']}</b>, {ed['school']}{years}", s["body"]))
    story.append(Paragraph(h["skills"], s["h"]))
    if c.get("skills_inline"):
        story.append(Paragraph(" | ".join(c["skills"]), s["body"]))
    else:
        story += [Paragraph(x, s["bullet"], bulletText="\u2022") for x in c["skills"]]
    story.append(Paragraph(h["certifications"], s["h"]))
    story += [Paragraph(x, s["bullet"], bulletText="\u2022") for x in c["certifications"]]
    story.append(Paragraph(h["languages"], s["h"]))
    story += [Paragraph(f"{lang}: {level}", s["bullet"], bulletText="\u2022") for lang, level in c["languages"]]
    story.append(Paragraph(h["links"], s["h"]))
    story.append(Paragraph(c["links"], s["body"]))
    return story


def _letter_story(letter, s):
    story = [Paragraph(letter.get("heading", "Cover letter"), s["h"]), Spacer(1, 6)]
    story += [Paragraph(p, s["letter"]) for p in letter["paragraphs"]]
    story.append(Paragraph(letter["closing"], s["letter"]))
    story.append(Paragraph(letter["signature"], s["letter"]))
    return story


def build(content, out_path):
    s = _styles()
    story = _cv_story(content, s)
    if content.get("cover_letter"):
        story += [PageBreak()] + _letter_story(content["cover_letter"], s)
    _check([str(x.text) for x in story if isinstance(x, Paragraph)])
    doc = SimpleDocTemplate(out_path, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"{content['name']}", author=content["name"])
    doc.build(story)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as fh:
        build(json.load(fh), sys.argv[2])
    print("wrote", sys.argv[2])
