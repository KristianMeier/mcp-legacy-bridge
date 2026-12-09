"""Introspektion af legacy-databasen og validering af det semantiske lag mod den.

Det semantiske lag er håndskrevet, og legacy-skemaer ændrer sig uden varsel.
``validate_layer`` fanger det, før en bruger gør: hver kolonne, laget henviser
til, skal findes, og hvert feltudtryk skal kunne planlægges af Postgres.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import asyncpg

from mcp_legacy.db.query import Database
from mcp_legacy.db.semantic import SemanticLayer

_COLREF = re.compile(r"\{t\}\.([a-z_][a-z0-9_]*)")


@dataclass(frozen=True, slots=True)
class ColumnInfo:
    table: str
    column: str
    data_type: str
    nullable: bool


async def introspect(db: Database) -> dict[str, dict[str, ColumnInfo]]:
    rows = await db.fetch(
        """SELECT table_name, column_name, data_type, is_nullable = 'YES' AS nullable
             FROM information_schema.columns
            WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position"""
    )
    schema: dict[str, dict[str, ColumnInfo]] = {}
    for r in rows:
        schema.setdefault(r["table_name"], {})[r["column_name"]] = ColumnInfo(
            r["table_name"], r["column_name"], r["data_type"], r["nullable"]
        )
    return schema


async def validate_layer(layer: SemanticLayer, db: Database) -> list[str]:
    """Returnér en liste af problemer. Tom liste betyder, at laget passer til databasen."""
    schema = await introspect(db)
    problems: list[str] = []
    for ent in layer.entities.values():
        if ent.base_table not in schema:
            problems.append(f"{ent.name}: tabellen {ent.base_table} findes ikke")
            continue
        cols = schema[ent.base_table]
        for f in ent.fields.values():
            for col in _COLREF.findall(f.sql):
                if col not in cols:
                    problems.append(f"{ent.name}.{f.name}: kolonnen {ent.base_table}.{col} findes ikke")
            try:
                await db.fetch("EXPLAIN " + ent.standalone_sql(f))
            except asyncpg.PostgresError as exc:
                problems.append(f"{ent.name}.{f.name}: udtrykket kan ikke planlægges: {exc}")
        for rel in ent.relations.values():
            target = layer.entities[rel.entity]
            if rel.local not in cols:
                problems.append(f"{ent.name}.{rel.name}: kolonnen {rel.local} findes ikke")
            if rel.remote not in schema.get(target.base_table, {}):
                problems.append(f"{ent.name}.{rel.name}: kolonnen {target.base_table}.{rel.remote} findes ikke")
    return problems
