"""Roller og rettigheder.

Tre roller med stigende adgang til data, men ikke til personoplysninger:

- ``support`` ser kunder, ordrer, ordrelinjer og varer. Må se kontaktoplysninger
  (telefon og e-mail), men ikke CPR-numre.
- ``finance`` ser desuden fakturaer og må se CPR-numre (bruges ved fakturering
  af privatkunder).
- ``analyst`` ser alle forretningsbegreber og er den eneste rolle, der må bruge
  ``run_sql``. Analytikere arbejder med aggregater og ser ingen personoplysninger.

Rollen kommer fra miljøet på stdio og fra tokenet på HTTP. Den kommer aldrig
fra klientinfo, som specifikationen kalder selvrapporteret: "SHOULD NOT rely on
it for security decisions."
"""

from __future__ import annotations

import os
from dataclasses import dataclass

PII_CATEGORIES = frozenset({"cpr", "telefon", "email"})

BASE_TOOLS = frozenset(
    {"list_business_entities", "describe_entity", "query_entity", "explain_business_rule"}
)


@dataclass(frozen=True, slots=True)
class Role:
    name: str
    entities: frozenset[str]
    tools: frozenset[str]
    pii_visible: frozenset[str]

    def can_see_entity(self, entity: str) -> bool:
        return entity in self.entities

    def can_use_tool(self, tool: str) -> bool:
        return tool in self.tools


ROLES: dict[str, Role] = {
    "support": Role(
        name="support",
        entities=frozenset({"kunde", "ordre", "ordrelinje", "vare"}),
        tools=BASE_TOOLS,
        pii_visible=frozenset({"telefon", "email"}),
    ),
    "finance": Role(
        name="finance",
        entities=frozenset({"kunde", "ordre", "ordrelinje", "vare", "faktura"}),
        tools=BASE_TOOLS,
        pii_visible=frozenset({"cpr", "telefon", "email"}),
    ),
    "analyst": Role(
        name="analyst",
        entities=frozenset({"kunde", "ordre", "ordrelinje", "vare", "faktura"}),
        tools=BASE_TOOLS | {"run_sql"},
        pii_visible=frozenset(),
    ),
}

DEFAULT_ROLE = "support"  # Mindst mulig adgang, hvis intet er konfigureret.


class UnknownRoleError(ValueError):
    pass


def get_role(name: str) -> Role:
    try:
        return ROLES[name]
    except KeyError:
        raise UnknownRoleError(f"Ukendt rolle: {name!r}. Gyldige roller: {', '.join(sorted(ROLES))}") from None


@dataclass(frozen=True, slots=True)
class Principal:
    """Den, der kalder serveren: et subjekt (bruger eller nøgle) og en rolle."""

    subject: str
    role: Role

    @classmethod
    def from_env(cls) -> Principal:
        """stdio: authorization.md (2026-07-28): "Implementations using an
        STDIO transport SHOULD NOT follow this specification, and instead
        retrieve credentials from the environment." """
        role = get_role(os.environ.get("MCP_LEGACY_ROLE", DEFAULT_ROLE))
        subject = os.environ.get("MCP_LEGACY_SUBJECT", f"stdio:{role.name}")
        return cls(subject=subject, role=role)
