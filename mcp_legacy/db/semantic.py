"""Indlæser og validerer det semantiske lag (semantic_layer.yaml)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from mcp_legacy.security.roles import PII_CATEGORIES, Role

DEFAULT_PATH = Path(__file__).with_name("semantic_layer.yaml")
FIELD_TYPES = {"integer", "number", "money", "text", "date", "boolean", "code"}
NUMERIC_TYPES = {"integer", "number", "money"}
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class SemanticLayerError(ValueError):
    pass


def _check(condition: object, message: str) -> None:
    if not condition:
        raise SemanticLayerError(message)


@dataclass(frozen=True, slots=True)
class CodeList:
    name: str
    title: str
    regel: str | None
    values: dict[Any, str]

    @property
    def key_type(self) -> str:
        return "integer" if all(isinstance(k, int) for k in self.values) else "text"

    def label(self, code: Any) -> str | None:
        if code is None:
            return None
        return self.values.get(code, f"Ukendt kode {code}")

    def resolve(self, value: Any) -> Any:
        """Tag imod en kode eller en tekst (uanset store/små bogstaver) og returnér koden."""
        if value in self.values:
            return value
        if isinstance(value, str):
            v = value.strip()
            if self.key_type == "integer" and v.lstrip("-").isdigit() and int(v) in self.values:
                return int(v)
            for code, label in self.values.items():
                if label.casefold() == v.casefold() or str(code).casefold() == v.casefold():
                    return code
        valid = ", ".join(f"{k} ({v})" for k, v in self.values.items())
        raise ValueError(f"ukendt {self.title.lower()} {value!r}. Gyldige værdier: {valid}")


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    sql: str
    type: str
    title: str
    description: str | None = None
    codes: str | None = None
    pii: str | None = None
    regel: str | None = None
    freetext: bool = False

    def expr(self, alias: str) -> str:
        return self.sql.replace("{t}", alias)

    def visible_unmasked(self, role: Role) -> bool:
        return self.pii is None or self.pii in role.pii_visible


@dataclass(frozen=True, slots=True)
class Relation:
    name: str
    entity: str
    local: str
    remote: str


@dataclass(frozen=True, slots=True)
class Derived:
    """En afledt tabel, der joines på ``{t}.local = derived.remote``, når et felt bruger den."""

    name: str
    sql: str
    local: str
    remote: str


@dataclass(frozen=True, slots=True)
class Entity:
    name: str
    title: str
    description: str
    source: str
    base_table: str
    key: list[str]
    default_fields: list[str]
    fields: dict[str, Field]
    relations: dict[str, Relation] = field(default_factory=dict)
    derived: dict[str, Derived] = field(default_factory=dict)

    def from_clause(self, alias: str) -> str:
        return f"{self.source} AS {alias}"

    def derived_used_by(self, f: Field) -> list[Derived]:
        return [d for d in self.derived.values() if "{" + d.name + "}" in f.sql]

    def standalone_sql(self, f: Field, alias: str = "t0") -> str:
        """SELECT af ét felt med de afledte joins, feltet kræver (til validering)."""
        expr = f.expr(alias)
        joins = []
        for i, d in enumerate(self.derived_used_by(f)):
            dalias = f"{alias}_d{i}"
            expr = expr.replace("{" + d.name + "}", dalias)
            joins.append(f"LEFT JOIN {d.sql} AS {dalias} ON {dalias}.{d.remote} = {alias}.{d.local}")
        return f"SELECT {expr} FROM {self.from_clause(alias)} " + " ".join(joins)


@dataclass(slots=True)
class SemanticLayer:
    codes: dict[str, CodeList]
    entities: dict[str, Entity]
    raw_yaml: str

    @classmethod
    def load(cls, path: Path | None = None) -> SemanticLayer:
        path = path or DEFAULT_PATH
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        codes = {
            name: CodeList(name, c["title"], c.get("regel"), dict(c["values"]))
            for name, c in data.get("codes", {}).items()
        }
        entities: dict[str, Entity] = {}
        for name, e in data["entities"].items():
            fields = {}
            for fname, f in e["fields"].items():
                fields[fname] = Field(
                    name=fname,
                    sql=f["sql"].strip(),
                    type=f["type"],
                    title=f.get("title", fname),
                    description=f.get("description"),
                    codes=f.get("codes"),
                    pii=f.get("pii"),
                    regel=f.get("regel"),
                    freetext=bool(f.get("freetext", False)),
                )
            relations = {
                rname: Relation(rname, r["entity"], r["local"], r["remote"]) for rname, r in (e.get("relations") or {}).items()
            }
            derived = {
                dname: Derived(dname, " ".join(d["sql"].split()), d["local"], d["remote"])
                for dname, d in (e.get("derived") or {}).items()
            }
            key = e["key"] if isinstance(e["key"], list) else [e["key"]]
            source = e["source"]
            entities[name] = Entity(
                name=name,
                title=e["title"],
                description=" ".join(e["description"].split()),
                source=source,
                base_table=e.get("base_table", source),
                key=key,
                default_fields=e["default_fields"],
                fields=fields,
                relations=relations,
                derived=derived,
            )
        layer = cls(codes=codes, entities=entities, raw_yaml=text)
        layer.validate()
        return layer

    def validate(self) -> None:
        """Fang konfigurationsfejl ved opstart i stedet for midt i et kald."""
        for ename, ent in self.entities.items():
            _check(_NAME.match(ename), ename)
            for f in ent.fields.values():
                _check(_NAME.match(f.name), f"{ename}.{f.name}")
                _check(f.type in FIELD_TYPES, f"{ename}.{f.name}: ukendt type {f.type}")
                if f.type == "code":
                    _check(f.codes in self.codes, f"{ename}.{f.name}: ukendt kodeliste {f.codes}")
                if f.pii is not None:
                    _check(f.pii in PII_CATEGORIES, f"{ename}.{f.name}: ukendt pii-kategori {f.pii}")
            for d in ent.default_fields:
                _check(d in ent.fields, f"{ename}: default_fields indeholder {d}")
            for k in ent.key:
                _check(k in ent.fields, f"{ename}: nøglen {k} findes ikke")
            for r in ent.relations.values():
                _check(r.entity in self.entities, f"{ename}.{r.name}: ukendt begreb {r.entity}")
                _check(bool(_NAME.match(r.local) and _NAME.match(r.remote)), f"{ename}.{r.name}: ugyldige kolonnenavne")
                _check(r.name not in ent.fields, f"{ename}: relation og felt hedder begge {r.name}")

    def visible_entities(self, role: Role) -> list[Entity]:
        return [e for e in self.entities.values() if role.can_see_entity(e.name)]

    def restricted_columns(self) -> dict[str, dict[str, str]]:
        """Tabel -> kolonne -> kategori, til SQL-vagten.

        Kategorien er en PII-kategori (cpr, telefon, email) eller "fritekst".
        Fritekstkolonner kan indeholde personoplysninger, som ingen kan
        garantere at fange i vilkårlig SQL, så run_sql må ikke læse dem.
        """
        out: dict[str, dict[str, str]] = {}
        for ent in self.entities.values():
            for f in ent.fields.values():
                category = f.pii or ("fritekst" if f.freetext else None)
                if category:
                    for col in re.findall(r"\{t\}\.([a-z_][a-z0-9_]*)", f.sql):
                        out.setdefault(ent.base_table, {})[col] = category
        return out

    def all_tables(self) -> set[str]:
        return {e.base_table for e in self.entities.values()} | {"kode_tab"}

    def tables_for_role(self, role: Role) -> set[str]:
        tables = {e.base_table for e in self.visible_entities(role)}
        tables.add("kode_tab")  # kodetekster er ikke følsomme
        return tables
