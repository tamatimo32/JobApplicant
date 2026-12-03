"""Conservative, explainable checks for language requirements (not advert language).

This is a vocabulary-based heuristic, not a natural-language parser. Optional
skills, explicit negations and accepted English/French alternatives are retained.
Keep punctuation until after splitting clauses so unrelated requirements do not
turn a language mentioned in another sentence into a mandatory skill.
"""

from __future__ import annotations

import re

from .model import fold

# Names and common French aliases found in the target boards. English and French
# are included to recognise lists and alternatives, not to reject them.
_LANGUAGES = {
    "English": "english|anglais|anglophone",
    "French": "french|francais|francophone",
    "Dutch": "dutch|nederlands|neerlandais",
    "German": "german|deutsch|allemand",
    "Greek": "greek|grec|grecque|hellenic",
    "Spanish": "spanish|espagnol",
    "Italian": "italian|italien",
    "Portuguese": "portuguese|portugais",
    "Arabic": "arabic|arabe",
    "Chinese": "chinese|mandarin|cantonese|chinois",
    "Russian": "russian|russe",
    "Polish": "polish|polonais",
    "Turkish": "turkish|turc",
    "Japanese": "japanese|japonais",
    "Korean": "korean|coreen",
    "Hindi": "hindi",
    "Bengali": "bengali",
    "Urdu": "urdu",
    "Romanian": "romanian|roumain",
    "Hungarian": "hungarian|hongrois",
    "Czech": "czech|tcheque",
    "Slovak": "slovak|slovaque",
    "Slovenian": "slovenian|slovene",
    "Croatian": "croatian|croate",
    "Serbian": "serbian|serbe",
    "Bulgarian": "bulgarian|bulgare",
    "Ukrainian": "ukrainian|ukrainien",
    "Swedish": "swedish|suedois",
    "Danish": "danish|danois",
    "Norwegian": "norwegian|norvegien",
    "Finnish": "finnish|finnois",
    "Estonian": "estonian|estonien",
    "Latvian": "latvian|letton",
    "Lithuanian": "lithuanian|lituanien",
    "Luxembourgish": "luxembourgish|luxembourgeois|letzebuergesch",
    "Hebrew": "hebrew|hebreu",
    "Farsi": "farsi|persian|persan",
    "Indonesian": "indonesian|indonesien",
    "Vietnamese": "vietnamese|vietnamien",
    "Thai": "thai",
    "Swahili": "swahili",
}
_LANGUAGE = re.compile(r"\b(?:" + "|".join(_LANGUAGES.values()) + r")\b")
_LABELS = {alias: label for label, aliases in _LANGUAGES.items()
           for alias in aliases.split("|")}
_ACCEPTED = {"English", "French"}
_LIST_GAP = re.compile(r"^(?:[\s,&/()\-]|\b(?:and|or|et|ou)\b)*$")
_REQUIREMENT = re.compile(
    r"\b(?:required|mandatory|essential|must|need(?:ed)?|necessary|"
    r"fluent|fluency|native|excellent|proficien\w*|command|mother tongue|"
    r"speak(?:er|ing)?|speakers|b[12]|c[12]|working knowledge|"
    r"professional (?:knowledge|level)|maitrise|courant\w*|exig\w*|"
    r"obligatoire|indispensable)\b")
_NEGATED_LANGUAGE = re.compile(r"\bno\s+(?:" + "|".join(_LANGUAGES.values()) + r")\b")
_OPTIONAL = re.compile(
    r"\b(?:preferred|preferable|desirable|optional|advantage|asset|bonus|"
    r"a plus|nice to have|not (?:strictly )?(?:required|essential|necessary)|"
    r"no (?:knowledge|fluency|proficiency|command|requirement)|"
    r"without|not mandatory|not needed|not a requirement|non requis|"
    r"pas (?:requis|obligatoire)|atout|un plus|facultatif|souhait\w*)\b")


def required_other_languages(title: str, description: str = "") -> list[str]:
    """Names of recognised mandatory languages outside English/French.

    Lists such as 'excellent written and verbal English and Greek' require
    both. 'Greek or English required' has an accepted alternative. Separate
    sentences and contrast clauses are checked independently.
    """
    found: set[str] = set()
    for text in (title or "", (description or "")[:8000]):
        clauses = re.split(r"[.!?;\n]+|\b(?:but|however|mais|whereas)\b", text,
                           flags=re.I)
        for raw in clauses:
            # Keep commas for separating qualifiers, but permit comma-separated
            # language lists (English, French and Greek) within a single group.
            clause = ",".join(fold(part) for part in raw.split(","))
            matches = list(_LANGUAGE.finditer(clause))
            groups: list[list[re.Match]] = []
            for match in matches:
                if groups and _LIST_GAP.fullmatch(clause[groups[-1][-1].end():match.start()]):
                    groups[-1].append(match)
                else:
                    groups.append([match])
            for i, group in enumerate(groups):
                start, end = group[0].start(), group[-1].end()
                # Bound context by neighbouring language groups as well as
                # sentence boundaries to avoid leaking optional qualifiers.
                left = groups[i-1][-1].end() if i else 0
                right = groups[i+1][0].start() if i+1 < len(groups) else len(clause)
                before = clause[max(left, start-90):start].rsplit(",", 1)[-1]
                after = clause[end:min(right, end+90)].split(",", 1)[0]
                context = before + " " + clause[start:end] + " " + after
                if (_OPTIONAL.search(context) or _NEGATED_LANGUAGE.search(context)
                        or not _REQUIREMENT.search(context)):
                    continue
                expression = clause[start:end]
                branches = re.split(r"\b(?:or|ou)\b|/", expression)
                branch_languages = [
                    {_LABELS[m.group()] for m in _LANGUAGE.finditer(branch)}
                    for branch in branches]
                if any(langs and langs <= _ACCEPTED for langs in branch_languages):
                    continue
                found.update(_LABELS[m.group()] for m in group
                             if _LABELS[m.group()] not in _ACCEPTED)
    return sorted(found)
