"""Læringssiden: eksemplerne skal være sande, og nøglerne må ikke slippe ud."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("anthropic", reason="kør med --group web")

from eval.facit import all_facit, grade, load_questions  # noqa: E402
from mcp_legacy.config import Settings  # noqa: E402
from mcp_legacy.security.auth import ensure_demo_keys, hash_key  # noqa: E402
from tests.helpers import ROOT  # noqa: E402
from web.app import STATIC, create_app  # noqa: E402
from web.demos import DEMOS  # noqa: E402
from web.mcp_client import McpClient  # noqa: E402

BASE = "http://localhost:8088"
db = pytest.mark.db


# --- Nøgler -------------------------------------------------------------------


def test_demo_keys_are_hashed_and_only_made_once(tmp_path):
    server, client = tmp_path / "api_keys.json", tmp_path / "keys.json"
    assert ensure_demo_keys(server, client) is True
    keys = json.loads(client.read_text())
    assert set(keys) == {"support", "finance", "analyst"}
    assert not any(key in server.read_text() for key in keys.values())

    before = server.read_text(), client.read_text()
    assert ensure_demo_keys(server, client) is False
    assert (server.read_text(), client.read_text()) == before


def test_demo_keys_are_replaced_when_the_files_do_not_match(tmp_path):
    server, client = tmp_path / "api_keys.json", tmp_path / "keys.json"
    server.write_text(json.dumps({"keys": [{"subject": "kollega", "role": "support", "sha256": hash_key("x")}]}))
    ensure_demo_keys(server, client)
    client.unlink()
    assert ensure_demo_keys(server, client) is True
    subjects = [k["subject"] for k in json.loads(server.read_text())["keys"]]
    assert sorted(subjects) == ["demo-analyst", "demo-finance", "demo-support", "kollega"]


# --- Siden mod den rigtige server og database ------------------------------------


@pytest.fixture(scope="module")
async def mcp(database_url, tmp_path_factory):
    from mcp_legacy.app import build_app
    from mcp_legacy.protocol.transport_http import HttpTransport

    folder = tmp_path_factory.mktemp("web")
    ensure_demo_keys(folder / "api_keys.json", folder / "keys.json")
    settings = Settings.from_env()
    settings.database_url = database_url
    settings.auth_mode = "apikey"
    settings.api_keys_file = str(folder / "api_keys.json")
    settings.audit_log_path = str(folder / "audit.jsonl")
    server = build_app(settings)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=HttpTransport(server).asgi), timeout=30)
    client = McpClient("http://127.0.0.1:8765/mcp", folder / "keys.json", http)
    client.folder = folder
    yield client
    await client.aclose()
    await server.db.close()


def browser(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, timeout=30)


@pytest.fixture
async def page(mcp, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    async with browser(create_app(mcp, audit_path=str(mcp.folder / "audit.jsonl"))) as client:
        yield client


async def tool(page, role, name, arguments):
    reply = await page.post("/api/tool", json={"role": role, "tool": name, "arguments": arguments})
    assert reply.status_code == 200, reply.text
    return reply.json()


def shown(demo, rows, field):
    """Svaret, som siden viser det: ét tal eller en rækkefølge af kundenumre."""
    return rows[0][field] if demo["answer"]["kind"] == "number" else [r[demo["answer"]["key"]] for r in rows]


@db
@pytest.mark.parametrize("demo", DEMOS, ids=lambda d: d["id"])
async def test_demo_is_right_and_the_guess_is_wrong(page, database_url, demo):
    question = next(q for q in load_questions() if q.id == demo["facit"])
    facit = (await all_facit(database_url, [question]))[question.id]
    right = await tool(page, "analyst", "query_entity", demo["arguments"])
    guess = await tool(page, "analyst", "run_sql", {"sql": demo["naive_sql"]})
    assert grade(question, facit, shown(demo, right["data"]["rows"], demo["answer"]["field"]))
    assert not grade(question, facit, shown(demo, guess["data"]["rows"], demo["naive_field"]))
    assert right["data"]["sql"], "siden viser serverens SQL"

    rule = await tool(page, "analyst", "explain_business_rule", {"topic": demo["rule"]})
    assert demo["rule"] in [s["number"] for s in rule["data"]["sections"]]


@db
async def test_orders_show_one_of_each_mess(page):
    orders = {o["kind"]: o for o in (await page.get("/api/orders")).json()}
    assert set(orders) == {"hold", "gammel", "ukendt", "totbel", "dublet"}
    assert orders["hold"]["raw"]["stat_kd"] == 9 and orders["hold"]["clean"]["er_aaben"]
    assert orders["gammel"]["raw"]["odat"][2] == "-"
    assert orders["ukendt"]["clean"]["ordredato"] is None
    assert abs(orders["totbel"]["raw"]["totbel"] - orders["totbel"]["clean"]["beloeb_ex_moms"]) > 1000
    numbers = [line["linnr"] for line in orders["dublet"]["lines"]]
    assert len(numbers) > len(set(numbers))


@db
async def test_the_three_roles_see_different_things(page):
    ask = {"name": "kunde", "fields": ["cpr_nummer", "telefon"], "filters": [{"field": "kundenummer", "value": 10130}]}
    seen = {role: (await tool(page, role, "query_entity", ask))["data"] for role in ("support", "finance", "analyst")}
    assert seen["support"]["masked_fields"] == ["cpr_nummer"]
    assert not seen["finance"].get("masked_fields")
    assert set(seen["analyst"]["masked_fields"]) == {"cpr_nummer", "telefon"}
    assert "*" in seen["support"]["rows"][0]["cpr_nummer"]


@db
async def test_audit_shows_refusals_but_only_from_the_page(page, mcp):
    path = mcp.folder / "audit.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"subject": "apikey:kollega", "tool": "hemmelig"}) + "\n")
    out = await tool(page, "analyst", "run_sql", {"sql": "DROP TABLE kunde_mst"})
    assert not out["ok"]
    entries = (await page.get("/api/audit")).json()
    assert entries[0]["outcome"] != "ok" and "DROP" in entries[0]["arguments"]
    assert len(entries) <= 15 and all(e["subject"].startswith("apikey:demo-") for e in entries)


@db
async def test_keys_never_reach_the_browser(page, mcp):
    keys = json.loads(mcp.keys_file.read_text()).values()
    replies = [await page.get(p) for p in ("/", "/main.js", "/api/status", "/api/demos", "/api/orders", "/api/audit")]
    replies.append(await page.post("/api/tool", json={"role": "support", "tool": "run_sql", "arguments": {"sql": "SELECT 1"}}))
    for reply in replies:
        assert reply.status_code == 200
        assert not any(key in reply.text for key in keys)
    assert (await page.get("/../mcp_client.py")).status_code == 404


# --- Indgangen ----------------------------------------------------------------------


@pytest.fixture
async def offline(tmp_path, monkeypatch):
    """Siden uden en MCP-server bag sig."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    ensure_demo_keys(tmp_path / "api_keys.json", tmp_path / "keys.json")

    def down(request):
        raise httpx.ConnectError("nede")

    mcp = McpClient("http://server/mcp", tmp_path / "keys.json", httpx.AsyncClient(transport=httpx.MockTransport(down)))
    async with browser(create_app(mcp, audit_path=str(tmp_path / "findes-ikke.jsonl"))) as client:
        yield client


@pytest.mark.parametrize("data", [
    [], {"role": "admin", "tool": "x", "arguments": {}}, {"role": "support"},
    {"role": "support", "tool": "x", "arguments": "nej"}, {"role": "support", "tool": "æ\r\nX: y", "arguments": {}},
])
async def test_bad_input_is_refused(offline, data):
    reply = await offline.post("/api/tool", json=data)
    assert reply.status_code == 400 and reply.json()["error"]


async def test_other_websites_cannot_use_the_page(offline):
    body = json.dumps({"role": "support", "tool": "x", "arguments": {}})
    assert (await offline.post("/api/tool", content=body, headers={"Content-Type": "text/plain"})).status_code == 400
    assert (await offline.get("/api/status", headers={"Host": "ond.example"})).status_code == 400
    page = await offline.get("/")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert "access-control-allow-origin" not in page.headers


async def test_clear_messages_when_something_is_missing(offline):
    reply = await offline.post("/api/tool", json={"role": "support", "tool": "x", "arguments": {}})
    assert reply.status_code == 502 and "docker compose ps" in reply.json()["error"]
    assert (await offline.get("/api/audit")).json() == []
    assert (await offline.get("/api/status")).json() == {"chat": False, "model": None}
    reply = await offline.post("/api/chat", json={"role": "support", "text": "Hej"})
    assert reply.status_code == 503 and "OPENROUTER_API_KEY" in reply.json()["error"]


def test_the_page_fits_its_own_security_policy():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"\sstyle=|\son\w+=|<style|<script(?![^>]*\ssrc=)", html)
    js = "".join(p.read_text(encoding="utf-8") for p in STATIC.glob("*.js"))
    assert "innerHTML" not in js
    for used in set(re.findall(r"\$\(\"#([\w-]+)", js)):
        assert f'id="{used}"' in html, used


def test_images_leave_secrets_out():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").replace("/\n", "\n").split()
    assert {".env", ".git"} <= set(ignored) and any("api_keys" in line for line in ignored)


# --- Forbindelsen til OpenRouter --------------------------------------------------


async def test_only_the_openrouter_key_is_sent_to_openrouter(monkeypatch):
    import httpx2  # SDK'ets egen udgave af httpx

    from web.llm import make_client

    monkeypatch.setenv("ANTHROPIC_API_KEY", "maa-ikke-sendes")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    assert make_client() is None
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    seen = {}

    def reply(request):
        seen.update(request.headers, url=str(request.url))
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [],
                                         "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = make_client().with_options(http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(reply)))
    await client.messages.create(model="x", max_tokens=1, messages=[{"role": "user", "content": "hej"}])
    assert seen["url"].startswith("https://openrouter.ai/api/v1/messages")
    assert seen["authorization"] == "Bearer or-test"
    assert "maa-ikke-sendes" not in str(seen)


# --- Chatten med en falsk Claude -------------------------------------------------------


def says(text, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)])


def uses(name, **arguments):
    return SimpleNamespace(stop_reason="tool_use", content=[SimpleNamespace(type="tool_use", id="t1", name=name, input=arguments)])


class FakeClaude:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []
        self.messages = SimpleNamespace(create=self.create)

    async def create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.replies.pop(0)


async def chat(client, text, role="support", conversation=None):
    reply = await client.post("/api/chat", json={"role": role, "text": text, "conversation": conversation})
    assert reply.status_code == 200, reply.text
    return [json.loads(line) for line in reply.text.splitlines()]


@db
async def test_chat_runs_tools_with_the_chosen_role(mcp):
    claude = FakeClaude(uses("run_sql", sql="SELECT 1"), says("Det må jeg ikke."), says("Igen."), says("Ny."))
    async with browser(create_app(mcp, claude)) as client:
        first = await chat(client, "Kør SQL")
        assert [e["type"] for e in first] == ["start", "tool_call", "tool_result", "answer"]
        assert first[2]["ok"] is False and first[3]["text"] == "Det må jeg ikke."
        assert "run_sql" not in [t["name"] for t in claude.calls[0]["tools"]]
        sent = claude.calls[1]["messages"][-1]["content"][0]
        assert sent["tool_use_id"] == "t1" and sent["is_error"] is True

        conversation = first[0]["conversation"]
        again = await chat(client, "Og nu?", conversation=conversation)
        assert again[0]["conversation"] == conversation and len(claude.calls[2]["messages"]) == 5

        # En ny rolle må ikke arve det, den gamle rolle har set.
        other = await chat(client, "Hej", role="analyst", conversation=conversation)
        assert other[0]["conversation"] != conversation and len(claude.calls[3]["messages"]) == 1


@db
async def test_chat_survives_a_refusal(mcp):
    claude = FakeClaude(says("", stop="refusal"), says("Hej."))
    async with browser(create_app(mcp, claude)) as client:
        first = await chat(client, "Et afvist spørgsmål")
        assert first[-1]["type"] == "error"
        second = await chat(client, "Hej", conversation=first[0]["conversation"])
        assert second[-1]["text"] == "Hej." and len(claude.calls[1]["messages"]) == 1
