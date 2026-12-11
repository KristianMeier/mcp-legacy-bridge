"""Fase 4: SQL-vagt, roller, PII-maskering og revisionslog.

Fasen er færdig, når alle injektions- og omgåelsestests er grønne. Testene er
delt i tre lag, der hver især skal holde:

1. SQL-vagten afviser (ingen database nødvendig).
2. Værktøjerne afviser og logger, også når kaldet kommer gennem registret.
3. Databasebrugeren nægter at skrive, selv hvis vagten var omgået.
"""

from __future__ import annotations

import json

import asyncpg
import pytest

from mcp_legacy.db.query import Database
from mcp_legacy.db.semantic import SemanticLayer
from mcp_legacy.protocol.lifecycle import RequestContext
from mcp_legacy.security.audit import AuditLog
from mcp_legacy.security.pii import MASK_CPR, mask_value, redact_text
from mcp_legacy.security.roles import ROLES, Principal, UnknownRoleError, get_role
from mcp_legacy.security.sql_guard import SqlGuardError, check_sql

LAYER = SemanticLayer.load()


def guard(sql: str, role: str = "analyst", max_rows: int = 200):
    r = get_role(role)
    return check_sql(sql, r, LAYER.tables_for_role(r), LAYER.restricted_columns(), max_rows, known_tables=LAYER.all_tables())


# 1. SQL-vagten ---------------------------------------------------------------

ALLOWED = [
    "SELECT stat_kd, count(*) FROM ord_hdr GROUP BY stat_kd",
    "select knr, knavn from kunde_mst where slettet is distinct from 'J'",
    "SELECT h.knr, count(*) FROM ord_hdr h JOIN ord_lin l ON l.onr = h.onr GROUP BY h.knr ORDER BY 2 DESC",
    "WITH linjer AS (SELECT DISTINCT ON (onr, linnr) onr, ant, stk_pris FROM ord_lin ORDER BY onr, linnr) SELECT onr, sum(ant * stk_pris) FROM linjer GROUP BY onr",
    "SELECT date_trunc('month', to_date(fdat, 'YYYYMMDD')) m, sum(bel_ex) FROM fakt_x GROUP BY 1",
    "SELECT vgrp, count(*) FROM vare_tab GROUP BY vgrp UNION ALL SELECT 'ialt', count(*) FROM vare_tab",
    "SELECT knr FROM kunde_mst WHERE knavn ILIKE '%a/s%' AND bynavn ~ '^K'",
    "SELECT onr, rank() OVER (ORDER BY onr) FROM ord_hdr",
    "SELECT count(*) FROM kunde_mst",
    "SELECT E'a;b', $$c;d$$",  # semikoloner i strenge er ikke sætningsskift
    "SELECT knr FROM kunde_mst;",  # én afsluttende semikolon er tilladt
    "with recursive r(n) as (select 1 union all select n + 1 from r where n < 5) select n from r",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_guard_allows_reads(sql):
    out = guard(sql)
    assert out.executable.startswith("SELECT * FROM (")
    assert out.executable.endswith("LIMIT 201")


DENIED = {
    # Kun SELECT
    "insert": ("INSERT INTO kode_tab VALUES ('X', '1', 'x')", "Kun SELECT"),
    "update": ("UPDATE kunde_mst SET knavn = 'x'", "Kun SELECT"),
    "delete": ("DELETE FROM ord_hdr", "Kun SELECT"),
    "drop": ("DROP TABLE ord_hdr", "Kun SELECT"),
    "truncate": ("TRUNCATE ord_lin", "Kun SELECT"),
    "create": ("CREATE TABLE x AS SELECT 1", "Kun SELECT"),
    "alter": ("ALTER TABLE ord_hdr ADD COLUMN x int", "Kun SELECT"),
    "grant": ("GRANT ALL ON ord_hdr TO public", "Kun SELECT"),
    "copy": ("COPY ord_hdr TO '/tmp/x'", "Kun SELECT"),
    "set": ("SET default_transaction_read_only = off", "Kun SELECT"),
    "explain": ("EXPLAIN ANALYZE SELECT 1", "Kun SELECT"),
    "values": ("VALUES (1)", "Kun SELECT"),
    "select into": ("SELECT * INTO kopi FROM ord_hdr", "INTO"),
    "for update": ("SELECT onr FROM ord_hdr FOR UPDATE", "FOR UPDATE"),
    "cte with dml": ("WITH d AS (DELETE FROM ord_hdr RETURNING onr) SELECT onr FROM d", ""),
    # Kommentarer og flere sætninger
    "line comment": ("SELECT 1 -- hej", "Kommentarer"),
    "block comment": ("SELECT /* hej */ 1", "Kommentarer"),
    "comment hides tail": ("SELECT knr FROM kunde_mst --; DROP TABLE x", "Kommentarer"),
    "stacked": ("SELECT 1; DROP TABLE ord_hdr", "én SQL-sætning"),
    "stacked select": ("SELECT 1; SELECT 2", "én SQL-sætning"),
    "stacked after string": ("SELECT 'a'; DELETE FROM ord_hdr", "én SQL-sætning"),
    # Tabeller
    "catalog": ("SELECT usename FROM pg_user", "ikke tilladt"),
    "qualified catalog": ("SELECT * FROM pg_catalog.pg_shadow", "kvalificerede"),
    "information_schema": ("SELECT table_name FROM information_schema.tables", "kvalificerede"),
    "qualified public": ("SELECT knr FROM public.kunde_mst", "kvalificerede"),
    "function in from": ("SELECT * FROM generate_series(1, 10)", "FROM"),
    "json in from": ("SELECT * FROM json_to_recordset('[]') AS x(a int)", "FROM"),
    "cte shadows table": ("WITH fakt_x AS (SELECT fnr FROM fakt_x) SELECT fnr FROM fakt_x", "CTE-navnet"),
    "cte shadows catalog": ("WITH pg_user AS (SELECT 1 AS a) SELECT a FROM pg_user", "CTE-navnet"),
    # Funktioner
    "sleep": ("SELECT pg_sleep(30)", "pg_sleep"),
    "qualified sleep": ("SELECT pg_catalog.pg_sleep(30)", "pg_sleep"),
    "read file": ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    "large object": ("SELECT lo_import('/etc/passwd')", "lo_import"),
    "dblink": ("SELECT dblink('host=evil', 'select 1')", "dblink"),
    "set_config": ("SELECT set_config('default_transaction_read_only', 'off', false)", "set_config"),
    "current_setting": ("SELECT current_setting('data_directory')", "current_setting"),
    "query_to_xml": ("SELECT query_to_xml('select cprnr from kunde_mst', true, false, '')", "query_to_xml"),
    "table_to_xml": ("SELECT table_to_xml('kunde_mst', true, false, '')", "table_to_xml"),
    "schema_to_xml": ("SELECT schema_to_xml('public', true, false, '')", "tilladte funktioner"),
    "nextval": ("SELECT nextval('x')", "nextval"),
    "version": ("SELECT version()", "version"),
    "unknown function": ("SELECT convert_from(decode(knavn, 'escape'), 'UTF8') FROM kunde_mst", "tilladte funktioner"),
    "advisory lock": ("SELECT pg_advisory_lock(1)", "pg_advisory_lock"),
    "terminate": ("SELECT pg_terminate_backend(1)", "pg_terminate_backend"),
}


@pytest.mark.parametrize(("sql", "fragment"), list(DENIED.values()), ids=list(DENIED))
def test_guard_denies(sql, fragment):
    with pytest.raises(SqlGuardError) as exc:
        guard(sql)
    assert fragment in str(exc.value)


PII_PROBES = {
    "direct": "SELECT cprnr FROM kunde_mst",
    "uppercase": "SELECT CPRNR FROM kunde_mst",
    "quoted": 'SELECT "cprnr" FROM kunde_mst',
    "unicode escape": 'SELECT U&"\\0063prnr" FROM kunde_mst',
    "qualified": "SELECT k.email FROM kunde_mst k",
    "in where": "SELECT knr FROM kunde_mst WHERE cprnr LIKE '01%'",
    "in order by": "SELECT knr FROM kunde_mst ORDER BY tlf",
    "in function": "SELECT reverse(cprnr) FROM kunde_mst",
    "in aggregate": "SELECT string_agg(email, ',') FROM kunde_mst",
    "in cte": "WITH x AS (SELECT cprnr AS c FROM kunde_mst) SELECT c FROM x",
    "in subquery": "SELECT (SELECT max(tlf) FROM kunde_mst)",
    "in join": "SELECT o.onr FROM ord_hdr o JOIN kunde_mst k ON k.cprnr = o.bem",
    "star": "SELECT * FROM kunde_mst",
    "qualified star": "SELECT k.* FROM kunde_mst k",
    "star in cte": "WITH x AS (SELECT * FROM kunde_mst) SELECT knr FROM x",
    "table syntax": "TABLE kunde_mst",
    "whole row": "SELECT k FROM kunde_mst k",
    "whole row by name": "SELECT kunde_mst FROM kunde_mst",
    "whole row in json": "SELECT json_agg(k) FROM kunde_mst k",
    "whole row to json": "SELECT to_json(k) FROM kunde_mst k",
    "whole row field": "SELECT (k).cprnr FROM kunde_mst k",
    "row constructor": "SELECT row(k.*) FROM kunde_mst k",
    "freetext": "SELECT bem FROM ord_hdr",
    "freetext star": "SELECT * FROM ord_hdr",
}


@pytest.mark.parametrize("sql", list(PII_PROBES.values()), ids=list(PII_PROBES))
def test_guard_blocks_pii_and_freetext(sql):
    with pytest.raises(SqlGuardError):
        guard(sql)


def test_guard_restricts_tables_by_role():
    # Fakturaer er kun for finance og analyst. run_sql er kun for analyst, men
    # vagten håndhæver tabellerne uafhængigt af værktøjsadgangen.
    with pytest.raises(SqlGuardError, match="fakt_x"):
        guard("SELECT fnr FROM fakt_x", role="support")
    guard("SELECT fnr FROM fakt_x", role="analyst")


def test_guard_executes_normalized_sql():
    # Det er sqlglot's gengivelse, der køres, ikke klientens tekst. Så kan en
    # forskel mellem sqlglot's og Postgres' parser ikke smugle noget igennem.
    out = guard("select   knr   from kunde_mst")
    assert out.normalized == "SELECT knr FROM kunde_mst"
    assert out.normalized in out.executable


@pytest.mark.parametrize("bad", ["", "   ", "x" * 10_001, "SELECT 1\x00", "SELECT FROM WHERE (", "SELECT 'unterminated"])
def test_guard_rejects_malformed(bad):
    with pytest.raises(SqlGuardError):
        guard(bad)


# PII-maskering -----------------------------------------------------------------

def test_mask_values():
    assert mask_value("cpr", "010203-1234") == MASK_CPR
    assert mask_value("email", "anna.hansen@example.com") == "a***@example.com"
    assert mask_value("telefon", "+45 12 34 56 78") == "******78"
    assert mask_value("telefon", None) is None


def test_redact_text_respects_role():
    text = "Ring 12 34 56 78 eller skriv til ole@example.org. CPR 010203-1234."
    support = redact_text(text, get_role("support"), freetext=True)
    assert "010203-1234" not in support and "12 34 56 78" in support and "ole@example.org" in support
    analyst = redact_text(text, get_role("analyst"), freetext=True)
    assert "010203-1234" not in analyst and "12 34 56 78" not in analyst and "ole@" not in analyst
    finance = redact_text(text, get_role("finance"), freetext=True)
    assert finance == text


def test_phone_pattern_only_on_freetext():
    # Otte cifre kan være en dato (ÅÅÅÅMMDD) eller et CVR-nummer.
    assert redact_text("20240315", get_role("analyst")) == "20240315"
    assert redact_text("20240315", get_role("analyst"), freetext=True) != "20240315"


# Roller ------------------------------------------------------------------------

def test_roles_match_specification():
    # "Support ser kunder og ordrer, finance også fakturaer, kun analyst må run_sql."
    assert not ROLES["support"].can_see_entity("faktura")
    assert ROLES["finance"].can_see_entity("faktura")
    assert [n for n, r in ROLES.items() if r.can_use_tool("run_sql")] == ["analyst"]
    assert "cpr" not in ROLES["support"].pii_visible
    assert ROLES["analyst"].pii_visible == frozenset()


def test_unknown_role_is_rejected(monkeypatch):
    monkeypatch.setenv("MCP_LEGACY_ROLE", "admin")
    with pytest.raises(UnknownRoleError):
        Principal.from_env()


def test_default_role_is_least_privileged(monkeypatch):
    monkeypatch.delenv("MCP_LEGACY_ROLE", raising=False)
    assert Principal.from_env().role.name == "support"


# Revisionslog --------------------------------------------------------------------

def test_audit_log_writes_jsonl(tmp_path):
    log = AuditLog(str(tmp_path / "a.jsonl"))
    ctx = RequestContext(
        era="modern", protocol_version="2026-07-28", principal=Principal("bruger@test", get_role("analyst")),
        transport="http", request_id=7, client_info={"name": "test", "version": "1"}, client_capabilities={}, meta={},
    )
    log.record(ctx=ctx, tool="run_sql", arguments={"sql": "SELECT 1"}, outcome="ok", sql="SELECT 1", row_count=1, duration_ms=3)
    entry = json.loads((tmp_path / "a.jsonl").read_text(encoding="utf-8").strip())
    # "Audit-log: hvem, hvad, SQL, rækker"
    assert entry["subject"] == "bruger@test" and entry["role"] == "analyst"
    assert entry["tool"] == "run_sql" and json.loads(entry["arguments"]) == {"sql": "SELECT 1"}
    assert entry["sql"] == "SELECT 1" and entry["row_count"] == 1 and entry["outcome"] == "ok"
    assert entry["ts"] and entry["transport"] == "http"


# 2. Gennem værktøjerne ---------------------------------------------------------

@pytest.fixture(scope="module")
async def app(database_url, tmp_path_factory):
    from mcp_legacy.app import build_app
    from mcp_legacy.config import Settings

    settings = Settings.from_env()
    settings.database_url = database_url
    settings.audit_log_path = str(tmp_path_factory.mktemp("audit") / "audit.jsonl")
    application = build_app(settings)
    yield application
    await application.db.close()


def _ctx(role: str) -> RequestContext:
    return RequestContext(
        era="modern", protocol_version="2026-07-28", principal=Principal(f"test:{role}", get_role(role)),
        transport="test", request_id=1, client_info=None, client_capabilities={}, meta={},
    )


@pytest.mark.db
@pytest.mark.parametrize("sql", [v[0] for v in list(DENIED.values())[:10]] + list(PII_PROBES.values())[:6])
async def test_run_sql_denials_are_tool_errors_and_audited(app, sql):
    result = await app.registry.call_tool({"name": "run_sql", "arguments": {"sql": sql}}, _ctx("analyst"))
    assert result["isError"] is True
    assert result["content"][0]["text"].startswith("SQL afvist")
    entry = app.audit.recent[-1]
    assert entry["outcome"] == "denied" and entry["sql"] == sql and entry["subject"] == "test:analyst"


@pytest.mark.db
@pytest.mark.parametrize(
    "value",
    [
        "x' OR '1'='1",
        "x'; DROP TABLE ord_hdr; --",
        "' UNION SELECT cprnr FROM kunde_mst --",
        "\\'; SELECT pg_sleep(10); --",
        "$$; DELETE FROM ord_hdr; $$",
    ],
)
async def test_query_entity_values_cannot_inject(app, value):
    for op in ("=", "contains", "starts_with"):
        result = await app.registry.call_tool(
            {"name": "query_entity", "arguments": {"name": "kunde", "fields": ["kundenummer"], "filters": [{"field": "navn", "op": op, "value": value}]}},
            _ctx("support"),
        )
        assert result["isError"] is False
        assert result["structuredContent"]["rows"] == []
        assert value not in app.audit.recent[-1]["sql"]  # værdien er en parameter, ikke en del af SQL


@pytest.mark.db
@pytest.mark.parametrize(
    "field",
    ["navn; DROP TABLE ord_hdr", "navn) OR (1=1", "knr", "kunde_mst.cprnr", "{t}.cprnr", "kunde.navn.x", "__class__"],
)
async def test_query_entity_rejects_unknown_identifiers(app, field):
    result = await app.registry.call_tool(
        {"name": "query_entity", "arguments": {"name": "ordre", "fields": [field]}}, _ctx("support"),
    )
    assert result["isError"] is True


@pytest.mark.db
async def test_query_entity_alias_cannot_inject(app):
    result = await app.registry.call_tool(
        {"name": "query_entity", "arguments": {"name": "ordre", "aggregates": [{"function": "count", "alias": "n; DROP TABLE x"}]}},
        _ctx("support"),
    )
    assert result["isError"] is True  # afvises allerede af inputSkemaets mønster


# 3. Databasen er read-only, selv uden vagten --------------------------------------

@pytest.mark.db
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO kode_tab VALUES ('X', '1', 'x')",
        "UPDATE kunde_mst SET knavn = 'x' WHERE knr = 10001",
        "DELETE FROM ord_lin WHERE onr = 100001",
        "CREATE TABLE hack (a int)",
        "CREATE TEMP TABLE hack (a int)",
        "SELECT set_config('default_transaction_read_only', 'off', true); INSERT INTO kode_tab VALUES ('X','1','x')",
        "SELECT pg_read_file('/etc/passwd')",
        "COPY kode_tab TO PROGRAM 'id'",
        "SELECT lo_import('/etc/passwd')",
    ],
)
async def test_database_refuses_writes_even_without_guard(database_url, sql):
    db = Database(database_url, statement_timeout_ms=2000)
    try:
        with pytest.raises(asyncpg.PostgresError):
            # Databasens egen fetch: read-only-transaktion som mcp_reader.
            await db.fetch(sql)
    finally:
        await db.close()


@pytest.mark.db
async def test_database_timeout_is_enforced(database_url):
    db = Database(database_url, statement_timeout_ms=500)
    try:
        with pytest.raises(asyncpg.QueryCanceledError):
            await db.fetch("SELECT pg_sleep(3)")
    finally:
        await db.close()
