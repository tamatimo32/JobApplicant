"""Build the cover letter (French) as an A4 PDF.

The CV is rendered by tools/render_cv_arcadis.py from content.fr.json.
Run from the repo root:  .venv/bin/python applications/2026-11-immobilier-building-performance-specialist/build_pdfs.py
"""
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.colors import HexColor
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable, KeepTogether

NAVY = HexColor("#1F3A5F")
GREY = HexColor("#555555")

def styles():
    base = dict(fontName="Helvetica", fontSize=9.5, leading=12.5, textColor=HexColor("#000000"))
    return {
        "name": ParagraphStyle("name", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=NAVY),
        "role": ParagraphStyle("role", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=GREY),
        "contact": ParagraphStyle("contact", fontSize=9, leading=12, textColor=GREY),
        "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=NAVY, spaceBefore=8, spaceAfter=2),
        "body": ParagraphStyle("body", spaceAfter=3, **base),
        "job": ParagraphStyle("job", fontName="Helvetica-Bold", fontSize=9.5, leading=12.5),
        "co": ParagraphStyle("co", fontName="Helvetica-Oblique", fontSize=9.5, leading=12.5, textColor=GREY, spaceAfter=1),
        "bullet": ParagraphStyle("bullet", leftIndent=10, bulletIndent=0, spaceAfter=1, **base),
        "letter": ParagraphStyle("letter", spaceAfter=7, fontSize=10, leading=14, fontName="Helvetica"),
    }

def check(texts):
    for t in texts:
        assert "\u2014" not in t, f"em dash in: {t[:60]}"

def build_letter(path):
    s = styles()
    paras = [
        "Madame, Monsieur,",
        "Je vous adresse ma candidature pour le poste de <b>Building Performance &amp; Energy Specialist</b>. "
        "Bioingénieur en environnement de formation, je travaille sur l'analyse de données énergétiques et environnementales "
        "et sur des études de faisabilité technique depuis 2024. Votre recherche d'un profil capable de relier les enjeux techniques, "
        "la performance des bâtiments et les nouvelles technologies énergétiques correspond à cette expérience.",
        "Chez Deplasse et Associés, j'ai participé à des études de faisabilité technique, y compris pour le CVC de bâtiments résidentiels. "
        "Ce travail comprenait aussi des calculs de rentabilité pour les investissements envisagés. "
        "Chez Green Stems Products, j'analyse aujourd'hui des données de performance et je mène un projet d'évaluation carbone. "
        "Ces missions m'ont appris à traduire une question technique en choix d'investissement compréhensible pour les décideurs.",
        "J'ai par ailleurs suivi la formation PEB à Bruxelles, qui me permet de travailler avec les exigences de performance énergétique "
        "des bâtiments. Je maîtrise le français et l'anglais, et je poursuis l'apprentissage du néerlandais. "
        "Je serais heureux d'échanger avec vous sur la manière dont je pourrais contribuer à vos projets.",
        "Je vous prie d'agréer, Madame, Monsieur, l'expression de mes salutations distinguées.",
        "Thomas Chacra<br/>+32 485315276 • thomaschacra@gmail.com",
    ]
    check(paras)
    story = [Paragraph("Thomas Chacra", styles()["name"]), Spacer(1, 2),
             Paragraph("Bruxelles, 1000 • +32 485315276 • thomaschacra@gmail.com", s["contact"]), Spacer(1, 14)]
    story += [Paragraph(p, s["letter"]) for p in paras]
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=22*mm, rightMargin=22*mm, topMargin=18*mm, bottomMargin=18*mm,
                            title="Lettre de motivation Thomas Chacra", author="Thomas Chacra")
    doc.build(story)

if __name__ == "__main__":
    build_letter("out/Thomas_Chacra_Lettre_Immobilier_FR.pdf")
    print("built")
