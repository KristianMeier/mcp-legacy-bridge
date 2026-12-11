"""Måler tre værktøjsdesigns: kun run_sql, kun query_entity og begge dele.

Claude får hvert af de 40 spørgsmål og kalder den rigtige MCP-server over stdio
gennem det officielle SDK. Svarene bedømmes mod facit (eval/facit.py). Vi måler
rigtige svar, værktøjskald og tokens.

    uv run --group eval python -m eval.run --dry-run     # gratis: viser opsætningen
    uv run --group eval python -m eval.run               # kører alt, koster penge
    uv run --group eval python -m eval.run --report-only eval/runs/<fil>.jsonl

Kørslen kan genoptages med --resume <fil>. Kun manglende og fejlede spørgsmål
køres igen.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import anthropic
import asyncpg
from mcp import Client, StdioServerParameters

from eval.facit import ANSWER_SCHEMA, Question, all_facit, grade, load_questions
from mcp_legacy.config import load_dotenv
from mcp_legacy.db.semantic import SemanticLayer

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "eval" / "runs"
DEFAULT_MODEL = "claude-sonnet-5-5"
EFFORT = "medium"
MAX_TURNS = 20

# Dollar pr. million tokens: input, output, cache-skrivning (5 min), cache-læsning.
PRICES = {"claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10)}

SEMANTIC_TOOLS = ("list_business_entities", "describe_entity", "query_entity", "explain_business_rule")


@dataclass(frozen=True, slots=True)
class Design:
    key: str
    title: str
    tools: tuple[str, ...]
    schema_in_prompt: bool = False


DESIGNS = {
    d.key: d
    for d in (
        # Uden de semantiske værktøjer kan modellen ikke finde tabellerne (vagten
        # spærrer kataloget), så her står tabeller og kolonner i prompten, som i
        # en almindelig tekst-til-SQL-løsning.
        Design("sql", "Kun `run_sql`", ("run_sql",), schema_in_prompt=True),
        Design("entity", "Kun `query_entity`", SEMANTIC_TOOLS),
        Design("both", "Begge", (*SEMANTIC_TOOLS, "run_sql")),
    )
}

SYSTEM = """Du besvarer forretningsspørgsmål om ordresystemet ORDRE2004 ved hjælp af værktøjerne.
Dags dato er {today}. Tallene skal komme fra værktøjerne, ikke fra gæt.
Dit endelige svar er JSON med feltet "svar". Tal skrives som rene tal uden enhed og uden afrunding til hele tusinder.
Kan spørgsmålet ikke besvares med værktøjerne, så sæt "svar" til null."""


# Modelsløjfen ---------------------------------------------------------------


def answer_format(q: Question) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "schema": {
            "type": "object",
            "properties": {"svar": {"anyOf": [ANSWER_SCHEMA[q.type], {"type": "null"}]}},
            "required": ["svar"],
            "additionalProperties": False,
        },
    }


def to_anthropic_tools(mcp_tools: list[Any], design: Design) -> list[dict[str, Any]]:
    by_name = {t.name: t for t in mcp_tools}
    missing = [n for n in design.tools if n not in by_name]
    if missing:
        raise RuntimeError(f"Serveren mangler værktøjerne {missing}")
    tools = []
    for name in design.tools:
        description = by_name[name].description or ""
        if design.key == "sql":
            # Henvisningen til værktøjer, der ikke er med i dette design, fjernes.
            description = description.split(" Læs describe_entity")[0]
        tools.append({"name": name, "description": description, "input_schema": by_name[name].input_schema})
    return tools


async def run_question(
    claude: Any, mcp: Any, *, model: str, system: str, tools: list[dict[str, Any]], q: Question,
) -> dict[str, Any]:
    """Kør ét spørgsmål til ende, og returnér svar og forbrug."""
    allowed = {t["name"] for t in tools}
    messages: list[dict[str, Any]] = [{"role": "user", "content": q.question}]
    usage = Counter()
    calls: list[dict[str, Any]] = []
    started = time.perf_counter()
    answer, status = None, "max_turns"

    for _ in range(MAX_TURNS):
        # Serverens fallback til en anden model er bevidst ikke slået til: så
        # ville vi måle to modeller. Afslag registreres i stedet som "refusal".
        response = await claude.messages.create(
            model=model,
            max_tokens=16000,
            system=system,
            tools=tools,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": EFFORT, "format": answer_format(q)},
            cache_control={"type": "ephemeral"},
        )
        usage["requests"] += 1
        usage["input"] += response.usage.input_tokens
        usage["cache_write"] += response.usage.cache_creation_input_tokens or 0
        usage["cache_read"] += response.usage.cache_read_input_tokens or 0
        usage["output"] += response.usage.output_tokens

        if response.stop_reason == "tool_use":
            # Hele indholdet skal med tilbage, også thinking-blokke.
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                if block.name in allowed:
                    out = await mcp.call_tool(block.name, block.input)
                    text = "\n".join(c.text for c in out.content if c.type == "text")
                    is_error = bool(out.is_error)
                else:
                    text, is_error = f"Ukendt værktøj: {block.name}", True
                calls.append({"tool": block.name, "input": block.input, "is_error": is_error})
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error})
            messages.append({"role": "user", "content": results})
            continue

        status = response.stop_reason
        if status == "end_turn":
            text = "".join(b.text for b in response.content if b.type == "text")
            try:
                answer = json.loads(text)["svar"]
                status = "ok"
            except (json.JSONDecodeError, KeyError, TypeError):
                status = "bad_json"
        break

    return {
        "answer": answer, "status": status, "calls": calls, "usage": dict(usage),
        "seconds": round(time.perf_counter() - started, 1),
    }


# Kørsel ---------------------------------------------------------------------


async def raw_schema(dsn: str, layer: SemanticLayer) -> str:
    """Tabeller og kolonner, som de hedder i databasen, uden de spærrede kolonner."""
    hidden = layer.restricted_columns()
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' ORDER BY table_name, ordinal_position"
        )
    finally:
        await conn.close()
    tables: dict[str, list[str]] = {}
    for table, column, dtype in rows:
        if table in layer.all_tables() and column not in hidden.get(table, {}):
            tables.setdefault(table, []).append(f"{column} {dtype}")
    return "Tabeller (Postgres):\n" + "\n".join(f"{t}({', '.join(c)})" for t, c in tables.items())


def server_params() -> StdioServerParameters:
    # Samme rolle i alle designs, så kun værktøjerne er forskellige. Serveren
    # får ikke API-nøglen til Claude.
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    env.update({"MCP_LEGACY_ROLE": "analyst", "MCP_LEGACY_DEBUG_TOOLS": "0", "PYTHONIOENCODING": "utf-8"})
    return StdioServerParameters(
        command=sys.executable, args=["-m", "mcp_legacy", "stdio", "--log-level", "WARNING"], env=env, cwd=str(ROOT),
    )


def read_run(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines or "meta" not in lines[0]:
        raise SystemExit(f"{path} er ikke en kørsel: første linje mangler 'meta'")
    # Nyeste forsøg vinder, når et fejlet spørgsmål er kørt igen.
    latest = {(r["design"], r["id"], r["repeat"]): r for r in lines[1:]}
    return lines[0]["meta"], list(latest.values())


async def main_async(args: argparse.Namespace) -> int:
    load_dotenv()
    questions = load_questions()
    if args.only:
        questions = [q for q in questions if q.id in args.only]
    designs = [DESIGNS[d] for d in args.designs]
    model = args.model or os.environ.get("EVAL_MODEL") or DEFAULT_MODEL
    layer = SemanticLayer.load()
    dsn = os.environ["DATABASE_URL"]
    facit = await all_facit(dsn, questions)
    schema = await raw_schema(dsn, layer)
    today = date.today().isoformat()

    async with Client(server_params(), mode="auto") as mcp:
        mcp_tools = (await mcp.list_tools()).tools
        setup = {}
        for d in designs:
            system = SYSTEM.format(today=today) + (f"\n\n{schema}" if d.schema_in_prompt else "")
            setup[d.key] = (system, to_anthropic_tools(mcp_tools, d))

        total = len(designs) * len(questions) * args.repeat
        if args.dry_run:
            for d in designs:
                system, tools = setup[d.key]
                print(f"== {d.key}: {[t['name'] for t in tools]}\n{system}\n")
            print(f"{total} kørsler med {model}, effort {EFFORT}. Intet er sendt til API'et.")
            return 0
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ANTHROPIC_API_KEY mangler i .env.", file=sys.stderr)
            return 2

        RUNS.mkdir(parents=True, exist_ok=True)
        meta = {"model": model, "effort": EFFORT, "date": today, "repeat": args.repeat}
        done: set[tuple[str, str, int]] = set()
        if args.resume:
            path = args.resume
            old_meta, old = read_run(path)
            changed = {k: (old_meta.get(k), v) for k, v in meta.items() if k != "repeat" and old_meta.get(k) != v}
            if changed:
                # "Lige nu"-facit skifter med datoen, og modeller må ikke blandes.
                raise SystemExit(f"Kan ikke genoptage, opsætningen er ændret: {changed}")
            done = {(r["design"], r["id"], r["repeat"]) for r in old if r["status"] != "api_error"}
        else:
            path = RUNS / f"{datetime.now():%Y%m%d-%H%M%S}.jsonl"
            path.write_text(json.dumps({"meta": meta}) + "\n", encoding="utf-8")

        jobs = [(d, q, r) for r in range(args.repeat) for q in questions for d in designs if (d.key, q.id, r) not in done]
        gate = asyncio.Semaphore(args.concurrency)
        finished = 0

        async with anthropic.AsyncAnthropic(max_retries=5) as claude:

            async def one(d: Design, q: Question, rep: int) -> None:
                nonlocal finished
                system, tools = setup[d.key]
                async with gate:
                    try:
                        res = await run_question(claude, mcp, model=model, system=system, tools=tools, q=q)
                    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.BadRequestError):
                        raise  # Opsætningsfejl rammer alle spørgsmål, så stop straks.
                    except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
                        res = {"answer": None, "status": "api_error", "error": type(exc).__name__, "calls": [], "usage": {}}
                res.update(design=d.key, id=q.id, repeat=rep, facit=facit[q.id], correct=grade(q, facit[q.id], res["answer"], layer))
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(res, ensure_ascii=False) + "\n")
                finished += 1
                mark = "ok " if res["correct"] else "FEJL"
                print(f"[{finished}/{len(jobs)}] {d.key:6} {q.id} {mark} svar={res['answer']!r} facit={facit[q.id]!r} ({res['status']})", flush=True)

            async with asyncio.TaskGroup() as tg:
                for job in jobs:
                    tg.create_task(one(*job))

    print(f"\nGemt i {path.relative_to(ROOT)}\n")
    print(report(*read_run(path)))
    return 0


# Rapport --------------------------------------------------------------------


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95 %-interval for en andel. Med 40 spørgsmål er usikkerheden stor."""
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def cost(usage: dict[str, int], model: str) -> float | None:
    if model not in PRICES:
        return None
    i, o, w, r = PRICES[model]
    return (usage.get("input", 0) * i + usage.get("output", 0) * o
            + usage.get("cache_write", 0) * w + usage.get("cache_read", 0) * r) / 1e6


def _da(x: float, digits: int = 0) -> str:
    return f"{x:,.{digits}f}".replace(",", "#").replace(".", ",").replace("#", ".")


def report(meta: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    out = [
        f"Model `{meta['model']}`, effort `{meta['effort']}`, kørt {meta['date']}, {meta['repeat']} gang(e) pr. spørgsmål.",
        "",
        "| Design | Rigtige svar | 95 %-interval | Værktøjskald pr. spørgsmål | Input-tokens pr. spørgsmål | Output-tokens pr. spørgsmål | Pris pr. spørgsmål |",
        "|---|---|---|---|---|---|---|",
    ]
    notes = []
    for d in DESIGNS.values():
        mine = [r for r in rows if r["design"] == d.key]
        failed = [r for r in mine if r["status"] == "api_error"]
        ok = [r for r in mine if r["status"] != "api_error"]
        if failed:
            notes.append(f"{d.title}: {len(failed)} spørgsmål mangler pga. API-fejl og er ikke talt med. Kør igen med --resume.")
        if not ok:
            continue
        k, n = sum(r["correct"] for r in ok), len(ok)
        lo, hi = wilson(k, n)
        inputs = [sum(r["usage"].get(x, 0) for x in ("input", "cache_write", "cache_read")) for r in ok]
        prices = [cost(r["usage"], meta["model"]) for r in ok]
        price = f"${_da(statistics.mean(prices), 4)}" if None not in prices else "ukendt"
        out.append(
            f"| {d.title} | {k} af {n} ({_da(100 * k / n)} %) | {_da(100 * lo)}-{_da(100 * hi)} % "
            f"| {_da(statistics.mean(len(r['calls']) for r in ok), 1)} | {_da(statistics.mean(inputs))} "
            f"| {_da(statistics.mean(r['usage']['output'] for r in ok))} | {price} |"
        )
        wrong = sorted({r["id"] for r in ok if not r["correct"]})
        notes.append(f"{d.title}: forkerte {', '.join(wrong) or 'ingen'}. Status: {dict(Counter(r['status'] for r in ok))}.")
    return "\n".join([*out, "", *(f"- {n}" for n in notes)])


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--designs", nargs="+", choices=list(DESIGNS), default=list(DESIGNS))
    p.add_argument("--only", nargs="+", metavar="ID", help="kun disse spørgsmål, f.eks. q01 q02")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--model", help=f"standard: EVAL_MODEL eller {DEFAULT_MODEL}")
    p.add_argument("--resume", type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--report-only", type=Path, metavar="FIL")
    args = p.parse_args()
    if args.report_only:
        print(report(*read_run(args.report_only)))
        return 0
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
