"""Tjekker legacy-databasen: skema, datamængde, de bevidste fejl i data og read-only-brugeren."""

from __future__ import annotations

import asyncpg
import pytest

pytestmark = pytest.mark.db

EXPECTED_COLUMNS = {
    "kunde_mst": {"knr", "knavn", "ktype", "cprnr", "cvrnr", "adr1", "postnr", "bynavn", "tlf", "email", "oprdt", "slettet", "knr_erst", "kred_max", "slgkd", "stat_kd"},
    "vare_tab": {"vnr", "vtxt", "vgrp", "kostpris", "listepris", "udgaaet"},
    "ord_hdr": {"onr", "knr", "odat", "ldat", "stat_kd", "totbel", "slgkd", "bem"},
    "ord_lin": {"onr", "linnr", "vnr", "ant", "stk_pris", "rab_pct"},
    "fakt_x": {"fnr", "onr", "knr", "ftype", "fdat", "forf_dt", "betalt_dt", "bel_ex", "moms", "stat_kd"},
    "kode_tab": {"ktype", "kode", "ktxt"},
}


async def test_tables_and_columns(reader):
    rows = await reader.fetch(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
    )
    actual: dict[str, set[str]] = {}
    for r in rows:
        actual.setdefault(r["table_name"], set()).add(r["column_name"])
    assert actual == EXPECTED_COLUMNS


async def test_no_foreign_keys(reader):
    n = await reader.fetchval(
        "SELECT count(*) FROM information_schema.table_constraints WHERE constraint_type = 'FOREIGN KEY' AND table_schema = 'public'"
    )
    assert n == 0


async def test_row_counts(reader):
    assert await reader.fetchval("SELECT count(*) FROM kunde_mst") == 5000
    assert await reader.fetchval("SELECT count(*) FROM ord_hdr") == 50000
    assert await reader.fetchval("SELECT count(*) FROM ord_lin") > 100_000
    assert await reader.fetchval("SELECT count(*) FROM fakt_x") > 40_000


async def test_legacy_quirks_are_present(reader):
    # Datoer som tekst i to formater og ukendte datoer
    assert await reader.fetchval("SELECT count(*) FROM ord_hdr WHERE odat ~ '^\\d{2}-\\d{2}-\\d{4}$'") > 0
    assert await reader.fetchval("SELECT count(*) FROM ord_hdr WHERE odat ~ '^\\d{8}$' AND odat <> '00000000'") > 0
    assert await reader.fetchval("SELECT count(*) FROM ord_hdr WHERE odat = '00000000'") > 0
    # Dubletter af kunder (samme CPR eller CVR på flere kundenumre)
    dup = await reader.fetchval(
        "SELECT count(*) FROM (SELECT coalesce(cprnr, cvrnr) k FROM kunde_mst GROUP BY 1 HAVING count(*) > 1) d"
    )
    assert dup >= 100
    # Dublerede ordrelinjer fra konverteringen i 2011
    assert await reader.fetchval("SELECT count(*) - count(DISTINCT (onr, linnr)) FROM ord_lin") > 0
    # TOTBEL mangler før 2008
    assert await reader.fetchval("SELECT count(*) FROM ord_hdr WHERE totbel IS NULL") > 0
    # NULL-værdier
    assert await reader.fetchval("SELECT count(*) FROM kunde_mst WHERE email IS NULL") > 0
    # Kodetabellen er ufuldstændig: ordrestatus 9 findes i data, men ikke i KODE_TAB
    assert await reader.fetchval("SELECT count(*) FROM ord_hdr WHERE stat_kd = 9") > 0
    assert await reader.fetchval("SELECT count(*) FROM kode_tab WHERE ktype = 'ORD' AND kode = 9") == 0


async def test_personal_data_is_synthetic(reader):
    # Alle CPR-numre fejler modulus 11, og alle e-mails bruger reserverede domæner.
    cprs = [r["cprnr"] for r in await reader.fetch("SELECT cprnr FROM kunde_mst WHERE cprnr IS NOT NULL")]
    weights = (4, 3, 2, 7, 6, 5, 4, 3, 2, 1)
    for cpr in cprs:
        digits = [int(c) for c in cpr.replace("-", "")]
        assert sum(w * d for w, d in zip(weights, digits)) % 11 != 0, cpr
    bad = await reader.fetchval(
        "SELECT count(*) FROM kunde_mst WHERE email IS NOT NULL AND email !~ '@example\\.(com|net|org)$'"
    )
    assert bad == 0


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO kode_tab VALUES ('X', 1, 'x')",
        "UPDATE kunde_mst SET knavn = 'x' WHERE knr = 10001",
        "DELETE FROM ord_lin WHERE onr = 100001",
        "CREATE TABLE hack (id int)",
        "DROP TABLE fakt_x",
        "TRUNCATE ord_hdr",
    ],
)
async def test_reader_is_read_only(reader, sql):
    with pytest.raises(asyncpg.PostgresError):
        await reader.execute(sql)


async def test_reader_cannot_escape_read_only(reader):
    # Selv hvis read-only slås fra i sessionen, mangler brugeren rettighederne.
    async with reader.transaction():
        await reader.execute("SET LOCAL default_transaction_read_only = off")
    with pytest.raises(asyncpg.PostgresError):
        async with reader.transaction(readonly=False):
            await reader.execute("INSERT INTO kode_tab VALUES ('X', 1, 'x')")


async def test_reader_role_settings(reader):
    assert await reader.fetchval("SHOW default_transaction_read_only") == "on"
    assert await reader.fetchval("SELECT rolsuper OR rolcreaterole OR rolcreatedb FROM pg_roles WHERE rolname = current_user") is False
    members = await reader.fetchval(
        """SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid
           WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = current_user)
           AND r.rolname IN ('pg_read_server_files','pg_write_server_files','pg_execute_server_program')"""
    )
    assert members == 0
