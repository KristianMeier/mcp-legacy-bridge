"""Fase 3: semantisk lag og forretningsværktøjer mod den kørende legacy-database."""

from __future__ import annotations

import json

import pytest

from mcp_legacy.app import build_app
from mcp_legacy.config import Settings
from mcp_legacy.db.introspect import validate_layer
from mcp_legacy.protocol.jsonrpc import JsonRpcError
from mcp_legacy.protocol.lifecycle import RequestContext
from mcp_legacy.security.roles import Principal, get_role

pytestmark = pytest.mark.db

# Uafhængig facit skrevet direkte mod de rå tabeller efter systembeskrivelsen
# (4.1 åben = 1, 2, 3, 9; 4.2 beløb fra linjer uden dubletter, øre -> kr).
TOP5_FACIT_SQL = """
WITH linjer AS (SELECT DISTINCT ON (onr, linnr) onr, ant, stk_pris, rab_pct FROM ord_lin ORDER BY onr, linnr),
     beloeb AS (SELECT onr, sum(ant * stk_pris / 100.0 * (1 - coalesce(rab_pct, 0) / 100.0)) AS kr FROM linjer GROUP BY onr)
SELECT h.knr, count(*) AS n
  FROM ord_hdr h JOIN beloeb b ON b.onr = h.onr
 WHERE h.stat_kd IN (1, 2, 3, 9) AND b.kr > 10000
 GROUP BY h.knr ORDER BY n DESC, h.knr LIMIT 6
"""


@pytest.fixture(scope="module")
async def app(database_url, tmp_path_factory):
    settings = Settings.from_env()
    settings.database_url = database_url
    settings.audit_log_path = str(tmp_path_factory.mktemp("audit") / "audit.jsonl")
    application = build_app(settings)
    yield application
    await application.db.close()


def ctx(role: str) -> RequestContext:
    return RequestContext(
        era="modern", protocol_version="2026-07-28", principal=Principal(f"test:{role}", get_role(role)),
        transport="test", request_id=1, client_info=None, client_capabilities={}, meta={},
    )


async def call(app, role: str, name: str, args: dict) -> tuple[bool, dict | str]:
    result = await app.registry.call_tool({"name": name, "arguments": args}, ctx(role))
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


TOP5_ARGS = {
    "name": "ordre",
    "filters": [{"field": "er_aaben", "value": True}, {"field": "beloeb_ex_moms", "op": ">", "value": 10000}],
    "group_by": ["kundenummer", "kunde.navn"],
    "aggregates": [{"function": "count", "alias": "antal"}],
    "order_by": [{"field": "antal", "direction": "desc"}, {"field": "kundenummer"}],
    "limit": 5,
}


async def test_semantic_layer_matches_database(app):
    assert await validate_layer(app.layer, app.db) == []


async def test_headline_question_matches_facit(app, reader):
    facit = await reader.fetch(TOP5_FACIT_SQL)
    # Facit skal være entydig: nr. 5 og 6 må ikke have samme antal.
    assert facit[4]["n"] > facit[5]["n"]
    is_error, out = await call(app, "support", "query_entity", TOP5_ARGS)
    assert not is_error, out
    assert [(r["kundenummer"], r["antal"]) for r in out["rows"]] == [(r["knr"], r["n"]) for r in facit[:5]]
    assert all(r["kunde.navn"] for r in out["rows"])
    assert out["truncated"] is True  # der findes flere kunder end de 5


async def test_order_amount_ignores_duplicate_lines_and_totbel(app, reader):
    # En ordre fra før juni 2011 med dublerede linjer.
    onr = await reader.fetchval(
        "SELECT onr FROM ord_lin GROUP BY onr, linnr HAVING count(*) > 1 ORDER BY onr LIMIT 1"
    )
    expected = await reader.fetchval(
        """SELECT round(sum(ant * stk_pris / 100.0 * (1 - coalesce(rab_pct, 0) / 100.0)), 2)
             FROM (SELECT DISTINCT ON (linnr) ant, stk_pris, rab_pct FROM ord_lin WHERE onr = $1 ORDER BY linnr) l""",
        onr,
    )
    naive = await reader.fetchval("SELECT round(sum(ant * stk_pris / 100.0 * (1 - coalesce(rab_pct, 0) / 100.0)), 2) FROM ord_lin WHERE onr = $1", onr)
    assert naive != expected
    is_error, out = await call(app, "support", "query_entity", {
        "name": "ordre", "fields": ["ordrenummer", "beloeb_ex_moms", "beloeb_inkl_moms"],
        "filters": [{"field": "ordrenummer", "value": onr}],
    })
    assert not is_error, out
    row = out["rows"][0]
    assert row["beloeb_ex_moms"] == pytest.approx(float(expected))
    assert row["beloeb_inkl_moms"] == pytest.approx(float(expected) * 1.25, abs=0.01)


async def test_both_date_formats_are_parsed(app, reader):
    is_error, out = await call(app, "support", "query_entity", {
        "name": "ordre", "group_by": ["ordre_aar"], "aggregates": [{"function": "count", "alias": "n"}],
        "order_by": [{"field": "ordre_aar"}], "limit": 100,
    })
    assert not is_error, out
    years = {r["ordre_aar"]: r["n"] for r in out["rows"]}
    assert 2004 in years and 2005 in years  # DD-MM-ÅÅÅÅ-æraen
    assert years[None] == await reader.fetchval("SELECT count(*) FROM ord_hdr WHERE odat = '00000000'")
    assert sum(years.values()) == await reader.fetchval("SELECT count(*) FROM ord_hdr")


async def test_codes_are_labels_and_accept_text(app):
    is_error, out = await call(app, "support", "query_entity", {
        "name": "ordre", "fields": ["status"], "filters": [{"field": "status", "value": "på hold"}], "limit": 1,
    })
    assert not is_error, out
    assert out["rows"][0]["status"] == "På hold"
    is_error, msg = await call(app, "support", "query_entity", {"name": "ordre", "filters": [{"field": "status", "value": "ukendt"}]})
    assert is_error and "Gyldige værdier" in msg


async def test_revenue_by_invoice_year(app, reader):
    expected = await reader.fetchval("SELECT round(sum(bel_ex), 2) FROM fakt_x WHERE fdat LIKE '2025%'")
    is_error, out = await call(app, "finance", "query_entity", {
        "name": "faktura", "filters": [{"field": "faktura_aar", "value": 2025}],
        "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "omsaetning"}],
    })
    assert not is_error, out
    assert out["rows"][0]["omsaetning"] == pytest.approx(float(expected))


# Roller og personoplysninger -----------------------------------------------

async def test_entities_are_filtered_by_role(app):
    _, support = await call(app, "support", "list_business_entities", {})
    _, finance = await call(app, "finance", "list_business_entities", {})
    assert {e["name"] for e in support["entities"]} == {"kunde", "ordre", "ordrelinje", "vare"}
    assert "faktura" in {e["name"] for e in finance["entities"]}
    is_error, msg = await call(app, "support", "describe_entity", {"name": "faktura"})
    assert is_error and "Ukendt forretningsbegreb" in msg
    is_error, msg = await call(app, "support", "query_entity", {"name": "faktura"})
    assert is_error


@pytest.mark.parametrize(
    ("role", "cpr_masked", "contact_masked"),
    [("support", True, False), ("finance", False, False), ("analyst", True, True)],
)
async def test_pii_masking_per_role(app, role, cpr_masked, contact_masked):
    is_error, out = await call(app, role, "query_entity", {
        "name": "kunde", "fields": ["kundenummer", "cpr_nummer", "telefon", "email"],
        "filters": [{"field": "kundetype", "value": "P"}, {"field": "email", "op": "is_not_null"} if not contact_masked else {"field": "kundetype", "value": "P"}],
        "limit": 20,
    })
    assert not is_error, out
    rows = [r for r in out["rows"] if r["cpr_nummer"]]
    assert rows
    for r in rows:
        assert (r["cpr_nummer"] == "******-****") is cpr_masked
        if r["email"]:
            assert ("***@" in r["email"]) is contact_masked
        if r["telefon"]:
            assert r["telefon"].startswith("******") is contact_masked


@pytest.mark.parametrize("purpose", ["filters", "group_by", "order_by", "aggregates"])
async def test_masked_fields_cannot_be_used_to_probe(app, purpose):
    args: dict = {"name": "kunde", "fields": ["kundenummer"]}
    if purpose == "filters":
        args["filters"] = [{"field": "cpr_nummer", "op": "starts_with", "value": "01"}]
    elif purpose == "group_by":
        args = {"name": "kunde", "group_by": ["cpr_nummer"], "aggregates": [{"function": "count"}]}
    elif purpose == "order_by":
        args["order_by"] = [{"field": "cpr_nummer"}]
    else:
        args = {"name": "kunde", "aggregates": [{"function": "min", "field": "cpr_nummer"}]}
    is_error, msg = await call(app, "support", "query_entity", args)
    assert is_error and "personoplysninger" in msg


async def test_pii_via_relation_is_masked(app):
    is_error, out = await call(app, "support", "query_entity", {
        "name": "ordre", "fields": ["ordrenummer", "kunde.cpr_nummer"],
        "filters": [{"field": "kunde.kundetype", "value": "P"}], "limit": 5,
    })
    assert not is_error, out
    assert out["masked_fields"] == ["kunde.cpr_nummer"]
    assert all(r["kunde.cpr_nummer"] in (None, "******-****") for r in out["rows"])


async def test_run_sql_is_hidden_from_non_analysts(app):
    for role in ("support", "finance"):
        listed = await app.registry.list_tools(None, ctx(role))
        assert "run_sql" not in {t["name"] for t in listed["tools"]}
        with pytest.raises(JsonRpcError) as exc:
            await app.registry.call_tool({"name": "run_sql", "arguments": {"sql": "select 1"}}, ctx(role))
        assert exc.value.code == -32602
    listed = await app.registry.list_tools(None, ctx("analyst"))
    assert "run_sql" in {t["name"] for t in listed["tools"]}


async def test_run_sql_for_analyst(app, reader):
    is_error, out = await call(app, "analyst", "run_sql", {"sql": "SELECT stat_kd, count(*) AS n FROM ord_hdr GROUP BY stat_kd ORDER BY stat_kd"})
    assert not is_error, out
    assert out["columns"] == ["stat_kd", "n"]
    assert sum(r["n"] for r in out["rows"]) == await reader.fetchval("SELECT count(*) FROM ord_hdr")


async def test_run_sql_forces_limit(app):
    is_error, out = await call(app, "analyst", "run_sql", {"sql": "SELECT onr FROM ord_hdr"})
    assert not is_error
    assert out["row_count"] == app.settings.max_rows and out["truncated"] is True


async def test_run_sql_timeout(app):
    is_error, msg = await call(app, "analyst", "run_sql", {"sql": "SELECT count(*) FROM ord_lin a, ord_lin b, ord_lin c"})
    assert is_error and "for lang tid" in msg


# Validering og fejl ----------------------------------------------------------

@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        ({"name": "ordre", "fields": ["findes_ikke"]}, "Ukendt felt"),
        ({"name": "ordre", "fields": ["kunde.findes_ikke"]}, "Ukendt felt"),
        ({"name": "ordre", "fields": ["lager.x"]}, "ingen relation"),
        ({"name": "ordre", "filters": [{"field": "ordredato", "op": ">", "value": "i går"}]}, "ÅÅÅÅ-MM-DD"),
        ({"name": "ordre", "filters": [{"field": "ordrenummer", "op": "contains", "value": "1"}]}, "tekstfelter"),
        ({"name": "ordre", "aggregates": [{"function": "sum", "field": "bemaerkning"}]}, "talfelt"),
        ({"name": "ordre", "group_by": ["status"], "aggregates": [{"function": "count"}], "order_by": [{"field": "ordredato"}]}, "gruppering"),
        ({"name": "ordre", "fields": ["ordrenummer"], "group_by": ["status"], "aggregates": [{"function": "count"}]}, "group_by"),
    ],
)
async def test_query_errors_are_explained(app, args, fragment):
    is_error, msg = await call(app, "support", "query_entity", args)
    assert is_error
    assert fragment in msg


async def test_values_are_parameters_not_sql(app):
    # Klassisk injektion i en værdi skal bare give nul rækker, ikke en fejl.
    is_error, out = await call(app, "support", "query_entity", {
        "name": "kunde", "fields": ["kundenummer"],
        "filters": [{"field": "navn", "value": "x' OR '1'='1"}],
    })
    assert not is_error, out
    assert out["rows"] == []
    is_error, out = await call(app, "support", "query_entity", {
        "name": "kunde", "fields": ["kundenummer"],
        "filters": [{"field": "navn", "op": "contains", "value": "%"}],
    })
    assert not is_error and out["rows"] == []  # % er escapet, så det matcher kun et bogstaveligt %


async def test_explain_business_rule(app):
    _, out = await call(app, "support", "explain_business_rule", {"topic": "Hvornår er en ordre åben?"})
    assert out["sections"][0]["number"] == "4.1"
    _, out = await call(app, "support", "explain_business_rule", {"topic": "hvad betyder STAT_KD 9"})
    assert any("På hold" in c for c in out["codes"])
    _, out = await call(app, "support", "explain_business_rule", {"topic": "hvordan opgøres omsætning"})
    assert out["sections"][0]["number"] == "4.7"
    _, out = await call(app, "support", "explain_business_rule", {"topic": "må jeg bruge TOTBEL"})
    assert out["sections"][0]["number"] == "4.3"


async def test_resources(app):
    listed = await app.registry.list_resources(None, ctx("support"))
    uris = {r["uri"] for r in listed["resources"]}
    assert {"legacy://semantisk-lag", "legacy://koder", "legacy://docs/systembeskrivelse"} <= uris
    layer = await app.registry.read_resource({"uri": "legacy://semantisk-lag"}, ctx("support"))
    text = layer["contents"][0]["text"]
    assert "ordre:" in text and "faktura:" not in text  # filtreret til support
    codes = await app.registry.read_resource({"uri": "legacy://koder"}, ctx("support"))
    assert "| 9 | På hold |" in codes["contents"][0]["text"]


async def test_audit_records_sql_and_rows(app):
    await call(app, "support", "query_entity", TOP5_ARGS)
    entry = app.audit.recent[-1]
    assert entry["tool"] == "query_entity" and entry["subject"] == "test:support"
    assert entry["outcome"] == "ok" and entry["row_count"] == 5
    assert entry["sql"].startswith("SELECT")
    await call(app, "support", "query_entity", {"name": "kunde", "filters": [{"field": "cpr_nummer", "value": "1"}]})
    assert app.audit.recent[-1]["outcome"] == "denied"
    json.dumps(list(app.audit.recent))  # skal kunne serialiseres
