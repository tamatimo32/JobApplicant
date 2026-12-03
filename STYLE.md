# Standing rules for written content

These are the applicant's own instructions. They override any stylistic habit
of the model, and they apply to **every** CV and letter from now on.

Read this file before writing `content.<lang>.json` or `letter.<lang>.json`.

---

## 1. Never use em dashes

No `—` anywhere in text the applicant will send: CV summary, bullets, sidebar,
letter paragraphs, subject line, addressee line.

This is not a preference about typography. Em dashes have become a tell for
machine-written text, and the applicant does not want to sound machine-written.

Do not swap the em dash for an en dash, a double hyphen, or a spaced hyphen
either. **Rewrite the sentence so no dash is needed.** That is almost always
better prose anyway:

| Instead of | Write |
| --- | --- |
| `l'analyse technique — carbone, énergie, données ESG — et la traduction` | `l'analyse technique (carbone, énergie, données ESG) et la traduction` |
| `un jury mixte — un exercice de pédagogie` | `un jury mixte, un exercice de pédagogie` |
| `offre 2026/129CDD — ULB` | `offre 2026/129CDD, ULB` |

Preferred substitutes, in order: recast the clause, commas, a colon, brackets.

### One deliberate exception

The line that introduces a job in the CV is `Title — Employer` and that
separator is part of the master layout (`CV_Master_Format.pdf`), rendered by
`render_cv.py`. It is structural, not prose, and it stays. If the applicant
ever asks for that separator to go as well, change it there and nowhere else.

Check before every delivery:

```bash
grep -n '—' applications/<slug>/content.*.json applications/<slug>/letter.*.json
```

The only acceptable hit is the rendered job-title separator, which is generated
by the renderer and never typed into the JSON.

---

## 2. Do not name previous employers in the letter's prose

In a motivation letter, do not write "Chez BetterBusiness, j'ai…" or
"At Vertiberry, I…".

Refer to the experience generically:

- French: "lors de mes expériences précédentes", "dans mon expérience en
  conseil", "au cours de mes années de recherche", "dans un précédent poste".
- English: "in my previous experiences", "in my consulting work", "during my
  research years", "in a previous role".

Reasons this works better:

- the reader does not know those companies, so the names cost attention and
  buy nothing;
- naming a competitor or a small unknown firm can only invite comparisons;
- it keeps the letter about the applicant and the addressee, not about a list.

**Employer names still belong in the CV**, where the recruiter expects them.
This rule is about the letter's prose only.

When the employer *is* the point (for instance a role that is a direct
continuation of one of them), say so without the name: "dans mon poste actuel
d'adviseur durabilité".

---

## 3. Professional register, medium sentences

**Revised 2026-11-13.** The applicant read the letters produced in the month
before and said the results were "deceiving": they needed to be *less cringy*,
*more professional*, and written in *medium sentences*. That instruction
supersedes the earlier "human register, read it aloud like a conversation"
guidance, which had drifted into a chatty, over-familiar tone.

What that means now:

- **Third register, not first-person anecdote.** "I am writing to apply for…"
  is acceptable. An opening that performs personality ("A permit is only worth
  the evidence behind it") is not.
- **Medium sentences.** Aim for a mean of 18 to 22 words, with almost nothing
  above 30. Split a sentence rather than stringing three clauses with commas
  and a relative pronoun. Vary the length, but inside that band.
- **Measured, not chummy.** Avoid asides, rhetorical questions, sentence
  fragments used for effect, and phrases like "that is the bit I enjoy".
- **No performed honesty.** State a limit once, factually ("I have not
  conducted a risk assessment on a vessel"), then move on. Do not dramatise
  the gap or apologise twice for it.
- **Formal connectives are allowed** in this register: "Par ailleurs",
  "En revanche", "In addition", "I would welcome". The earlier ban was written
  for a conversational voice and no longer applies.
- first person, plain words, no corporate gloss;
- concrete nouns and numbers beat adjectives. "ISO 14067" is worth more than
  "solide expertise";

Still avoid:

- "passionné par", "je suis convaincu que", "fort de mon expérience de",
  "dans un monde en constante évolution";
- English: "I am passionate about", "leverage", "seamless", "delve",
  "in today's fast-paced world", "I am thrilled to", "proven track record";
- three-item lists in every sentence. One is fine, in one place;
- starting consecutive sentences with the same word, especially "Je";
- **invented specifics.** Numbers, dates and quantities must come from
  `experience_master.json`. A single fabricated figure discredits the letter.

Close with a normal professional sentence: availability, thanks, willingness
to discuss. The "happy to hear feedback even if rejected" move from the older
letters reads as needy in this register and is retired.

A useful test before delivering: read one paragraph and ask whether a
competent professional would be embarrassed to sign it. If yes, rewrite.

---

## 4. Everything already true from README still applies

Layout fidelity, one page, `LayoutOverflow` instead of shrinking fonts,
verification flags, French punctuation spacing. See `README.md`.

---

## 4. No emoji, no icon images

The contact bar on the CV carries **text only**, separated by a middle dot
(`·`). The emoji bitmaps that the original master used (pin, phone, mail, car,
LinkedIn) are no longer drawn. Reasons: they are raster, they render
inconsistently across viewers, and they date the document.

`tools/render_cv.py` enforces this: `assert_no_icons()` fails the render if the
page holds any image besides `assets/photo.jpg`. The `icon` key in a content
file is ignored, so old files keep working.

**The photo stays.** "No images" means no emoji; the applicant's portrait is
part of the template.

### Sidebar headings are one line, so keep them short

A sidebar heading is drawn once at 12 pt and never wrapped. A long one does not
error usefully: it runs straight through the rounded edge of the panel. The
Amazon CV shipped `Stakeholders & communication` (172.3 pt wide) into a panel
that only offers 129.2 pt, and the text was sliced off at the page edge.

`tools/render_cv.py` now measures every sidebar heading before drawing it and
raises `LayoutOverflow` when it does not fit with 6 pt to spare. Keep headings
to two words where possible (`Stakeholder work`, not `Stakeholders and
communication`). The same limit applies to `Languages`, which renders its
heading at 11 pt.

## 5. No tables in the letter

The motivation letter is absolute-positioned text lines, not a table, and it
must stay that way. If a line looks "misaligned" (a word hanging past the right
margin), the cause is in the renderer, not the content: see the "Two traps"
section of `README.md`. Never fix it by adding a table, a column, or manual
spaces.

## 6. Motivation letters stay short

**220 to 300 words, four paragraphs.** The four letters written before
2026-11-10 ran to 350 to 372 words; the applicant asked for shorter ones. Aim
for the lower half of the range.

What this means in practice: one dense evidence paragraph, not two. Cut any
sentence that only restates the CV. A one-sentence close is enough. The page
stays two-thirds full and that is correct, not an oversight.

The detailed four-paragraph structure is in `README.md`, under
"Length: keep it short".

## 5. CVs: metrics and posting keywords

For **every CV**, regardless of kind or language:

- Include meaningful numbers or metrics in achievement bullets whenever they
  can be substantiated: impact, scale, time saved, volume, or duration. Use
  only figures supported by the experience sheet or other applicant-provided
  evidence, and retain any verification flags. Never invent or infer a number.
  If no suitable figure is verified, ask the applicant for one and mark the CV
  pending verification rather than fabricating one. An unverified example in
  `data/experience_master.json` is the 70% faster ShiftingPact analysis; confirm
  it before presenting it as fact.
- Identify the important skills, methods and terms repeated or emphasised in
  the job posting. Use the posting's wording where it accurately describes the
  applicant's experience, and repeat key terms naturally across relevant
  sections when useful. Avoid keyword stuffing and excessive repetition; do
  not claim an unsupported skill or experience.
- **Bold the relevant job-posting keywords** selectively, not entire
  paragraphs. For the `master` PDF use paired `**keyword**` markers in the
  summary, experience bullets, or sidebar text/skills/bullets; the renderer
  produces real bold text. For `big-companies`, apply actual bold formatting
  in the Google Doc and verify it survives delivery. Plain text or literal
  Markdown markers alone are not bold formatting.
- Before delivery, check the figures against their sources, review the keyword
  balance and actual bold formatting, and show the CV to the applicant for
  verification.
