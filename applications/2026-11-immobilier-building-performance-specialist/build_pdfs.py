"""Build the big-companies CV and the cover letter (French) as A4 PDFs.

Single-column layout, section order from applications/_TEMPLATE/content_bigcompanies.template.md.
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

def build_cv(path):
    s = styles()
    story = []
    story += [Paragraph("THOMAS CHACRA", s["name"]),
              Paragraph("Bioingénieur en environnement | Analyste performance énergétique et durabilité", s["role"]),
              Paragraph("Bruxelles, 1000 &nbsp;•&nbsp; +32 485315276 &nbsp;•&nbsp; thomaschacra@gmail.com &nbsp;•&nbsp; www.linkedin.com/in/thomas-chacra/", s["contact"]),
              HRFlowable(width="100%", thickness=0.8, color=NAVY, spaceBefore=6, spaceAfter=2)]

    story += [Paragraph("Profil professionnel", s["h"]),
              Paragraph("Bioingénieur en environnement diplômé de l'ULB, spécialisé dans l'analyse de données énergétiques et environnementales. "
                        "J'ai participé à des <b>études de faisabilité technique</b>, y compris le CVC de bâtiments résidentiels, et je "
                        "travaille avec des outils de suivi de performance. Formé au PEB à Bruxelles, je souhaite mettre cette approche "
                        "technique et analytique au service de la <b>performance énergétique</b> de votre patrimoine immobilier.", s["body"])]

    jobs = [
        ("Sustainability Advisor", "Green Stems Products, Bruxelles", "09/2026 – Aujourd'hui", [
            "Structuration des données environnementales pour évaluer la <b>performance</b> et identifier des leviers d'amélioration.",
            "Développement d'un outil d'évaluation carbone (ISO 14067) couvrant fabrication et transport international, et pilotage du projet avec l'équipe kényane.",
        ]),
        ("Data & Sustainability Analyst", "BetterBusiness, Bruxelles", "12/2025 – 05/2026", [
            "Conception de tableaux de bord Power BI et d'outils Excel automatisés consolidant les données de durabilité.",
            "Calcul des empreintes carbone selon le GHG Protocol, avec définition d'indicateurs de performance et de suivi.",
            "Formation aux normes ISO 14001, 14040 et 45001 ; participation à des analyses d'écart.",
        ]),
        ("Chercheur et développeur (R&amp;D)", "Vertiberry, Bruxelles", "09/2024 – 09/2025", [
            "Analyse de séries temporelles environnementales pour identifier des tendances et optimiser l'<b>efficacité énergétique</b> des procédés.",
            "Définition d'indicateurs de performance en collaboration avec des ingénieurs et des agronomes.",
        ]),
        ("Consultant énergie et environnement", "Deplasse et Associés, Bruxelles", "2024", [
            "Contribution à des <b>études de faisabilité technique</b> de systèmes bas carbone : géothermie, hydrothermie et valorisation des biodéchets.",
            "Étude de faisabilité technique du <b>CVC</b> (chauffage, ventilation, climatisation) pour des bâtiments résidentiels, avec évaluation des systèmes de production de chaleur.",
            "Réalisation de bilans énergétiques de bâtiments et de calculs de rentabilité (CAPEX, ROI).",
            "Préparation de la double matérialité CSRD pour des clients.",
        ]),
    ]
    story.append(Paragraph("Expérience professionnelle", s["h"]))
    for title, co, dates, bullets in jobs:
        block = [Paragraph(f"{title} &nbsp;&nbsp;<font color='#555555'>{dates}</font>", s["job"]),
                 Paragraph(co, s["co"])]
        block += [Paragraph(b, s["bullet"], bulletText="•") for b in bullets]
        block.append(Spacer(1, 4))
        story.append(KeepTogether(block))

    story.append(Paragraph("Formation", s["h"]))
    story += [Paragraph("<b>M.Sc.</b> Bioingénieur en environnement, Université libre de Bruxelles (ULB), Bruxelles", s["body"]),
              Paragraph("<b>B.Sc.</b> Sciences de l'ingénieur, Université libre de Bruxelles (ULB), Bruxelles", s["body"])]

    story.append(Paragraph("Compétences", s["h"]))
    skills = [
        "Analyse de performance énergétique et de consommations des bâtiments",
        "Études de faisabilité technique et calcul de rentabilité (CAPEX, ROI)",
        "Power BI, Excel / Power Query, SQL, Python",
        "GHG Protocol, ISO 14067, ISO 50001, CSRD",
    ]
    story += [Paragraph(x, s["bullet"], bulletText="•") for x in skills]

    story.append(Paragraph("Certifications", s["h"]))
    story.append(Paragraph("PEB Certifier", s["bullet"], bulletText="•"))

    story.append(Paragraph("Langues", s["h"]))
    story += [Paragraph("Français : natif", s["bullet"], bulletText="•"),
              Paragraph("Néerlandais : en cours", s["bullet"], bulletText="•"),
              Paragraph("Anglais : bilingue", s["bullet"], bulletText="•")]

    texts = [str(x) for x in story if isinstance(x, Paragraph)]
    check([t for t in texts])
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=18*mm, rightMargin=18*mm, topMargin=14*mm, bottomMargin=14*mm,
                            title="CV Thomas Chacra", author="Thomas Chacra")
    doc.build(story)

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
    build_cv("out/Thomas_Chacra_CV_BigCompanies_Immobilier_FR.pdf")
    build_letter("out/Thomas_Chacra_Lettre_Immobilier_FR.pdf")
    print("built")
