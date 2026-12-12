"""Evalueringen testes uden API-kald: facit, bedømmelse, sløjfe og rapport."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace as NS

import asyncpg
import pytest

pytest.importorskip("anthropic", reason="kræver uv sync --group eval")

from eval.facit import Question, all_facit, grade, load_questions, tie_check  # noqa: E402
from eval.run import DESIGNS, MAX_TURNS, new_run, raw_schema, report, run_question, to_anthropic_tools, wilson  # noqa: E402
from mcp_legacy.db.semantic import SemanticLayer  # noqa: E402
from tests.test_business import TOP5_FACIT_SQL  # noqa: E402


def q(type_: str, **kw) -> Question:
    return Question(id="t", question="?", type=type_, sql="SELECT 1", **kw)


def test_forty_unique_questions():
    qs = load_questions()
    assert len(qs) == 40 == len({x.id for x in qs}) == len({x.question for x in qs})
    assert not any("{" in (x.sql or "") for x in qs if x.sql and "{8}" not in x.sql)


@pytest.mark.db
async def test_facit_computes_and_is_unambiguous():
    dsn = os.environ["DATABASE_URL"]
    qs = load_questions()
    facit = await all_facit(dsn, qs)
    conn = await asyncpg.connect(dsn)
    try:
        assert [t for x in qs if (t := await tie_check(conn, x))] == []
        # Samme svar som det uafhængige facit fra fase 3.
        top5 = [str(r[0]) for r in await conn.fetch(TOP5_FACIT_SQL)]
    finally:
        await conn.close()
    assert facit["q02"] == top5[:5]


@pytest.mark.parametrize("question,facit,answer,expected", [
    (q("int"), 335, 335, True),
    (q("int"), 335, 336, False),
    (q("int"), 1, True, False),
    (q("int"), 335, None, False),
    (q("number"), 1000000.0, 1001900.0, True),
    (q("number"), 1000000.0, 1250000.0, False),  # moms lagt til
    (q("number", tol_abs=0.1), 22.14, 22.1, True),
    (q("number", tol_abs=0.1), 22.14, 22.4, False),
    (q("list"), ["1", "2"], ["1", "2"], True),
    (q("list"), ["1", "2"], ["2", "1"], False),
    (q("text", codelist="varegruppe"), "IT1", "computere", True),
    (q("text", codelist="varegruppe"), "IT1", "it1", True),
    (q("text", codelist="varegruppe"), "IT1", "Skærme og periferi", False),
    (q("contains"), "afventer fakturering", "Leveret, afventer fakturering", True),
])
def test_grade(question, facit, answer, expected):
    assert grade(question, facit, answer) is expected


@pytest.mark.db
async def test_raw_schema_hides_personal_data():
    text = await raw_schema(os.environ["DATABASE_URL"], SemanticLayer.load())
    assert "ord_lin(" in text and "stk_pris" in text
    assert not any(c in text for c in ("cprnr", "tlf ", "email", "bem "))


# Sløjfen ---------------------------------------------------------------------


def reply(stop, *content):
    u = NS(input_tokens=10, output_tokens=5, cache_creation_input_tokens=100, cache_read_input_tokens=None, cost=0.5)
    return NS(stop_reason=stop, content=list(content), usage=u)


class FakeClaude:
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.messages = NS(create=self._create)

    async def _create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


class FakeMcp:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return NS(content=[NS(type="text", text="335")], is_error=False)


def use(name, id_="a"):
    return NS(type="tool_use", id=id_, name=name, input={"sql": "SELECT 1"})


async def ask(claude, mcp=None):
    tools = [{"name": "run_sql", "description": "", "input_schema": {}}]
    return await run_question(claude, mcp or FakeMcp(), model="m", system="s", tools=tools, q=q("int"))


async def test_loop_returns_results_and_sums_usage():
    thinking = NS(type="thinking", thinking="", signature="x")
    claude = FakeClaude(
        reply("tool_use", thinking, use("run_sql", "a"), use("run_sql", "b")),
        reply("end_turn", NS(type="text", text='{"svar": 335}')),
    )
    res = await ask(claude)
    assert (res["answer"], res["status"], len(res["calls"])) == (335, "ok", 2)
    assert res["usage"] == {"requests": 2, "input": 20, "cache_write": 200, "cache_read": 0, "output": 10, "cost": 1.0}
    _, assistant, user = claude.requests[1]["messages"]
    assert assistant["content"][0] is thinking  # thinking-blokke sendes uændret tilbage
    assert [r["tool_use_id"] for r in user["content"]] == ["a", "b"]  # samlet i én besked


async def test_loop_never_calls_tools_outside_the_design():
    mcp = FakeMcp()
    res = await ask(FakeClaude(reply("tool_use", use("query_entity")), reply("end_turn", NS(type="text", text='{"svar": null}'))), mcp)
    assert mcp.calls == [] and res["calls"][0]["is_error"] is True and res["answer"] is None


@pytest.mark.parametrize("stop,status", [("refusal", "refusal"), ("max_tokens", "max_tokens"), ("end_turn", "bad_json")])
async def test_loop_records_unusable_answers(stop, status):
    res = await ask(FakeClaude(reply(stop, NS(type="text", text="{"))))
    assert (res["answer"], res["status"]) == (None, status)


async def test_loop_stops_at_max_turns():
    res = await ask(FakeClaude(reply("tool_use", use("run_sql"))))
    assert res["status"] == "max_turns" and res["usage"]["requests"] == MAX_TURNS


def test_designs_only_expose_their_own_tools():
    names = {n for d in DESIGNS.values() for n in d.tools}
    available = [NS(name=n, description="Kører SQL. Læs describe_entity først.", input_schema={}) for n in sorted(names)]
    sql = to_anthropic_tools(available, DESIGNS["sql"])
    assert [t["name"] for t in sql] == ["run_sql"] and "describe_entity" not in sql[0]["description"]
    assert "run_sql" not in {t["name"] for t in to_anthropic_tools(available, DESIGNS["entity"])}


def test_report_keeps_api_errors_out_of_the_score():
    usage = {"input": 1000, "output": 100, "cache_write": 0, "cache_read": 0, "requests": 1, "cost": 0.003}
    base = {"design": "sql", "repeat": 0, "calls": [{}], "usage": usage, "status": "ok"}
    rows = [{**base, "id": "q01", "correct": True}, {**base, "id": "q02", "correct": False},
            {**base, "id": "q03", "correct": False, "status": "api_error", "usage": {}}]
    text = report({"model": "m", "effort": "medium", "date": "d", "repeat": 1}, rows)
    assert "1 af 2 (50,0 %)" in text and "$0,0030" in text and "1 spørgsmål mangler" in text and "forkerte q02" in text
    assert json.dumps(wilson(20, 40))  # 35-65 %
    assert [round(x, 2) for x in wilson(20, 40)] == [0.35, 0.65]


def test_two_runs_never_share_a_file(tmp_path):
    first, second = (new_run({"model": m}, tmp_path) for m in ("a/haiku", "b/glm:free"))
    assert first != second and ":" not in second.name
    assert json.loads(first.read_text())["meta"]["model"] == "a/haiku"


# Facit og det semantiske lag er skrevet hver for sig. De skal give samme tal.

AAR_2025 = {"field": "ordre_aar", "value": 2025}
CROSS_CHECKS = {
    "q05": {"name": "faktura", "filters": [{"field": "faktura_aar", "value": 2025}],
            "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "x"}]},
    "q11": {"name": "ordre", "filters": [{"field": "er_aaben", "value": True}],
            "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "x"}]},
    "q12": {"name": "ordre", "filters": [{"field": "ordre_aar", "value": 2024}],
            "aggregates": [{"function": "avg", "field": "beloeb_ex_moms", "alias": "x"}]},
    "q16": {"name": "ordrelinje",
            "filters": [{"field": "ordre.ordre_aar", "value": 2025}, {"field": "ordre.status", "value": 6},
                        {"field": "vare.varegruppe", "value": "IT1"}],
            "aggregates": [{"function": "sum", "field": "linjebeloeb", "alias": "x"}]},
    "q18": {"name": "faktura", "filters": [{"field": "er_forfalden", "value": True}],
            "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "x"}]},
    "q22": {"name": "ordre", "filters": [AAR_2025, {"field": "status", "value": 6}], "group_by": ["saelgerkode"],
            "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "b"}],
            "order_by": [{"field": "b", "direction": "desc"}], "limit": 1},
    "q40": {"name": "faktura", "filters": [{"field": "faktura_aar", "value": 2025}, {"field": "kunde.kundetype", "value": "E"}],
            "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "x"}]},
}


@pytest.mark.db
@pytest.mark.parametrize("qid", CROSS_CHECKS)
async def test_facit_agrees_with_semantic_layer(qid, tmp_path):
    from mcp_legacy.app import build_app
    from mcp_legacy.config import Settings
    from tests.test_business import call

    settings = Settings.from_env()
    settings.audit_log_path = str(tmp_path / "audit.jsonl")
    app = build_app(settings)
    question = next(x for x in load_questions() if x.id == qid)
    try:
        is_error, out = await call(app, "analyst", "query_entity", CROSS_CHECKS[qid])
    finally:
        await app.db.close()
    assert not is_error, out
    row = out["rows"][0]
    answer = row["x"] if "x" in row else row["saelgerkode"]
    facit = await all_facit(settings.database_url, [question])
    assert grade(question, facit[qid], answer), (answer, facit)
