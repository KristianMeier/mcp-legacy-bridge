"""Opslag i den gamle systembeskrivelse og kodeordbogen (explain_business_rule).

Bevidst simpelt: dokumentet deles i afsnit, og afsnittene rangeres efter
ordoverlap med spørgsmålet. Ingen embeddings og ingen netværkskald. Koder
som "STAT_KD = 7" slås desuden op direkte i kodelisterne.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from mcp_legacy.config import PROJECT_ROOT
from mcp_legacy.db.semantic import SemanticLayer

DOC_PATH = PROJECT_ROOT / "docs" / "legacy" / "systembeskrivelse.md"

STOPWORDS = frozenset(
    "en et den det de og i på af til for med er som at hvad hvordan hvornår hvor hvilke hvilken hvilket "
    "betyder betyde mener menes om kan skal må ikke der har have være eller fra ved når så the a of is "
    "what does mean".split()
)

# Synonymer, så forretningssprog rammer de tekniske afsnit.
SYNONYMS = {
    "annulleret": ["7", "annulleret"],
    "aaben": ["aabne", "aaben", "4.1"],
    "aabne": ["aabne", "aaben", "4.1"],
    "beloeb": ["beloeb", "stk_pris", "4.2"],
    "omsaetning": ["omsaetning", "4.7", "bel_ex"],
    "restance": ["restance", "forfalden", "4.8"],
    "forfalden": ["forfalden", "restance", "4.8"],
    "dublet": ["dubletter", "knr_erst", "4.6"],
    "dubletter": ["dubletter", "knr_erst", "4.6"],
    "slettet": ["slettet", "4.5"],
    "slettede": ["slettet", "4.5"],
    "dato": ["datoer", "odat", "4.4"],
    "datoer": ["datoer", "odat", "4.4"],
    "moms": ["moms", "4.2"],
    "cpr": ["cprnr", "personoplysninger", "4.10"],
    "personoplysninger": ["personoplysninger", "4.10"],
    "kredit": ["kredit", "kred_max", "4.9"],
    "totbel": ["totbel", "4.3"],
}


def _fold(text: str) -> str:
    text = text.lower().replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9_.]+", _fold(text)) if t not in STOPWORDS and len(t) > 0]


@dataclass(slots=True)
class Section:
    number: str
    title: str
    text: str
    tokens: list[str]


def load_sections(path: Path = DOC_PATH) -> list[Section]:
    sections: list[Section] = []
    current: list[str] = []
    title = "Indledning"
    number = "0"

    def flush() -> None:
        body = "\n".join(current).strip()
        if body:
            sections.append(Section(number, title, body, _tokens(title + " " + body)))

    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^#{2,3}\s+(\d+(?:\.\d+)*)\.?\s+(.*)$", line)
        if m:
            flush()
            number, title = m.group(1), m.group(2).strip()
            current = [line]
        else:
            current.append(line)
    flush()
    return sections


def _prefix_match(q: str, tokens: list[str]) -> int:
    # Simpel "stemming": de første fem tegn skal passe (annulleret ~ annullering).
    if q.replace(".", "").isdigit() or len(q) < 5:
        return tokens.count(q)
    stem = q[:5]
    return sum(1 for t in tokens if t.startswith(stem))


class Knowledge:
    def __init__(self, layer: SemanticLayer, path: Path = DOC_PATH) -> None:
        self.layer = layer
        self.sections = load_sections(path)

    def code_matches(self, topic: str) -> list[str]:
        """Find koder nævnt i spørgsmålet, f.eks. 'STAT_KD = 7' eller 'status 9'."""
        out: list[str] = []
        folded = _fold(topic)
        numbers = {int(n) for n in re.findall(r"(?:stat_kd|status|kode|code)\s*(?:=|er|is)?\s*(\d+)", folded)}
        letter_codes = set(re.findall(r"(?:vgrp|ktype|ftype|varegruppe|kundetype)\s*(?:=|er)?\s*'?([a-z0-9]{1,3})'?", folded))
        lists = self.layer.codes
        wanted_lists = [c for c in lists.values() if any(w in folded for w in (_fold(c.title), c.name))]
        for code in sorted(numbers):
            for cl in (wanted_lists or lists.values()):
                if code in cl.values:
                    out.append(f"{cl.title} {code} = {cl.values[code]} (systembeskrivelsen afsnit {cl.regel})")
        for code in sorted(letter_codes):
            for cl in lists.values():
                key = code.upper()
                if key in cl.values:
                    out.append(f"{cl.title} {key} = {cl.values[key]} (systembeskrivelsen afsnit {cl.regel})")
        return out

    def search(self, topic: str, top_k: int = 3) -> list[Section]:
        q = _tokens(topic)
        expanded: list[str] = []
        for t in q:
            expanded.extend(SYNONYMS.get(t, [t]))
        # Afsnitsnummer nævnt direkte, f.eks. "regel 4.3"
        direct = [s for s in self.sections if s.number in re.findall(r"\d+\.\d+", topic)]
        scored = []
        for s in self.sections:
            score = sum(_prefix_match(t, s.tokens) for t in expanded)
            # Rubrikken vægter højere end brødteksten
            score += 3 * sum(_prefix_match(t, _tokens(s.title)) for t in expanded)
            if s.number.startswith("4."):
                score *= 1.2  # forretningsregler foretrækkes
            if score > 0:
                scored.append((score, s))
        scored.sort(key=lambda x: -x[0])
        result = direct + [s for _, s in scored if s not in direct]
        return result[:top_k]

    def section(self, number: str) -> Section | None:
        return next((s for s in self.sections if s.number == number), None)
