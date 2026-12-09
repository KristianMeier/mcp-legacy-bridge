"""Maskering af personoplysninger (CPR, telefon og e-mail).

To lag:

1. Kendte PII-felter fra det semantiske lag maskeres efter kategori, hvis
   rollen ikke har adgang til kategorien.
2. Tekst skannes for mønstre, der ligner CPR-numre og e-mails. Fritekstfelter
   (f.eks. ordrebemærkninger) skannes også for telefonnumre. Det fanger
   personoplysninger, der står steder, hvor de ikke burde stå. Telefonmønsteret
   bruges kun på fritekst, fordi otte cifre også kan være en dato (ÅÅÅÅMMDD)
   eller et CVR-nummer.
"""

from __future__ import annotations

import re
from typing import Any

from mcp_legacy.security.roles import Role

CPR_RE = re.compile(r"(?<!\d)([0-3]\d[01]\d\d\d)-?(\d{4})(?!\d)")
EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
# Danske numre: 8 cifre, evt. med +45 og mellemrum eller bindestreger.
PHONE_RE = re.compile(r"(?<![\d-])(?:\+45[\s-]?)?(?:\d[\s-]?){6}(\d)[\s-]?(\d)(?![\d-])")

MASK_CPR = "******-****"


def mask_value(category: str, value: Any) -> Any:
    if value is None:
        return None
    text = str(value)
    if category == "cpr":
        return MASK_CPR
    if category == "email":
        m = EMAIL_RE.search(text)
        return f"{m.group(1)}***@{m.group(2)}" if m else "***"
    if category == "telefon":
        digits = re.sub(r"\D", "", text)
        return "******" + digits[-2:] if len(digits) >= 2 else "***"
    return "***"


def redact_text(text: str, role: Role, *, freetext: bool = False) -> str:
    """Skjul PII-mønstre for de kategorier, rollen ikke må se."""
    if "cpr" not in role.pii_visible:
        text = CPR_RE.sub(MASK_CPR, text)
    if "email" not in role.pii_visible:
        text = EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    if freetext and "telefon" not in role.pii_visible:
        text = PHONE_RE.sub(lambda m: f"******{m.group(1)}{m.group(2)}", text)
    return text


def redact_any(value: Any, role: Role, *, freetext: bool = False) -> Any:
    if isinstance(value, str):
        return redact_text(value, role, freetext=freetext)
    return value
