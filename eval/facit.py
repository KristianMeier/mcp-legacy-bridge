"""Indlæser spørgsmålene, regner facit med SQL og bedømmer svar.

Facit regnes ved hver kørsel, fordi "lige nu"-spørgsmål (forfaldne fakturaer)
afhænger af datoen. Kør modulet direkte for at se facit og tjekke, at hvert
top-k-spørgsmål er entydigt:

    uv run python -m eval.facit
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import sqlglot
import yaml
from sqlglot import exp

from mcp_legacy.db.semantic import SemanticLayer

QUESTIONS_PATH = Path(__file__).with_name("questions.yaml")

# JSON-typen, modellen skal svare med for hver svartype.
ANSWER_SCHEMA: dict[str, dict[str, Any]] = {
    "int": {"type": "integer"},
    "number": {"type": "number"},
    "list": {"type": "array", "items": {"type": "string"}},
    "text": {"type": "string"},
    "contains": {"type": "string"},
}


@dataclass(slots=True)
class Question:
    id: str
    question: str
    type: str
    sql: str | None = None
    expected: Any = None
    tol_abs: float | None = None
    codelist: str | None = None


def load_questions(path: Path = QUESTIONS_PATH) -> list[Question]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    macros = {name: " ".join(body.split()) for name, body in data["macros"].items()}
    questions = []
    for raw in data["questions"]:
        q = Question(**raw)
        if q.type not in ANSWER_SCHEMA:
            raise ValueError(f"{q.id}: ukendt svartype {q.type!r}")
        if (q.sql is None) == (q.expected is None):
            raise ValueError(f"{q.id}: skal have enten sql eller expected")
        if q.sql:
            for name, body in macros.items():
                q.sql = q.sql.replace("{" + name + "}", body)
        questions.append(q)
    return questions


def _plain(value: Any) -> Any:
    return float(value) if isinstance(value, Decimal) else value


async def compute_facit(conn: asyncpg.Connection, q: Question) -> Any:
    if q.sql is None:
        return q.expected
    rows = await conn.fetch(q.sql)
    if not rows or rows[0][0] is None:
        raise ValueError(f"{q.id}: facit-SQL'en gav intet svar")
    if q.type == "list":
        return [str(r[0]) for r in rows]
    return _plain(rows[0][0])


async def tie_check(conn: asyncpg.Connection, q: Question) -> str | None:
    """Fang top-k-spørgsmål, hvor to nabopladser (til og med k+1) står lige."""
    if q.sql is None:
        return None
    tree = sqlglot.parse_one(q.sql, dialect="postgres")
    limit, order = tree.args.get("limit"), tree.args.get("order")
    if limit is None or order is None:
        return None
    k = int(limit.expression.this)
    key = order.expressions[0].this.copy()
    probe = tree.select(exp.alias_(key, "tie_key"), append=True).limit(k + 1)
    keys = [_plain(r["tie_key"]) for r in await conn.fetch(probe.sql(dialect="postgres"))]
    ties = [i + 1 for i in range(len(keys) - 1) if keys[i] == keys[i + 1]]
    # Uafgjort inde i listen er i orden, hvis spørgsmålet selv siger, hvem der kommer først.
    if "Ved lige mange" in q.question:
        ties = [t for t in ties if t == k and len(order.expressions) < 2]
    return f"{q.id}: lige på plads {ties}, værdier {keys}" if ties else None


# Bedømmelse ---------------------------------------------------------------


def _norm(value: Any) -> str:
    return " ".join(str(value).split()).casefold()


def grade(q: Question, facit: Any, answer: Any, layer: SemanticLayer | None = None) -> bool:
    """Bedøm et svar maskinelt. Svaret har allerede den rigtige JSON-type."""
    if answer is None:
        return False
    if q.type == "int":
        return isinstance(answer, (int, float)) and not isinstance(answer, bool) and answer == facit
    if q.type == "number":
        if isinstance(answer, bool) or not isinstance(answer, (int, float)):
            return False
        # Standard: 0,2 % eller 1 kr. Nok til afrunding, for lidt til en regelfejl.
        tol = q.tol_abs if q.tol_abs is not None else max(1.0, abs(facit) * 0.002)
        return abs(answer - facit) <= tol
    if q.type == "list":
        return isinstance(answer, list) and [_norm(a) for a in answer] == [_norm(f) for f in facit]
    if q.type == "text":
        accepted = {_norm(facit)}
        if q.codelist:
            codes = (layer or SemanticLayer.load()).codes[q.codelist]
            accepted.add(_norm(codes.label(facit)))
        return _norm(answer) in accepted
    return _norm(facit) in _norm(answer)  # contains


async def all_facit(dsn: str, questions: list[Question]) -> dict[str, Any]:
    conn = await asyncpg.connect(dsn)
    try:
        return {q.id: await compute_facit(conn, q) for q in questions}
    finally:
        await conn.close()


async def main() -> int:
    from mcp_legacy.config import load_dotenv

    load_dotenv()
    questions = load_questions()
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    ties = []
    try:
        for q in questions:
            facit = json.dumps(await compute_facit(conn, q), ensure_ascii=False)
            print(f"{q.id} {q.type:8} {facit:45} {q.question}")
            if tie := await tie_check(conn, q):
                ties.append(tie)
    finally:
        await conn.close()
    print(f"\n{len(questions)} spørgsmål. Uafgjorte: {ties or 'ingen'}")
    return 1 if ties else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
