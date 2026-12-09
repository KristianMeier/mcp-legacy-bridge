"""SQL-vagt til run_sql: kun læsende SELECT mod tilladte tabeller og kolonner.

Vagten parser SQL med sqlglot (Postgres-dialekt) og bruger positivlister, hvor
det er muligt. Den er ét af flere lag:

1. Vagten (her): én SELECT-sætning, ingen kommentarer, kun tilladte tabeller,
   ingen skjulte PII-kolonner, kun godkendte funktioner.
2. Påtvunget LIMIT: forespørgslen pakkes ind i ``SELECT * FROM (...) LIMIT n``.
3. Påtvunget timeout: ``SET LOCAL statement_timeout`` i hver transaktion.
4. Read-only-transaktion (``BEGIN READ ONLY``).
5. Databasebrugeren har kun SELECT-rettigheder og
   ``default_transaction_read_only = on``.

Selv hvis vagten har et hul, kan der altså ikke skrives til databasen.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from mcp_legacy.security.roles import Role

MAX_SQL_LENGTH = 10_000

# Funktioner, sqlglot ikke kender som en bestemt type (exp.Anonymous), skal stå her.
ALLOWED_ANONYMOUS = frozenset(
    {
        "to_char", "to_number", "date_part", "age", "initcap", "split_part", "lpad", "rpad", "left", "right",
        "length", "char_length", "abs", "ceil", "ceiling", "floor", "greatest", "least", "trunc", "sign",
        "make_date", "justify_days", "percentile_cont", "percentile_disc", "mode", "string_agg", "array_agg",
        "position", "strpos", "replace", "translate", "reverse", "md5", "bool_and", "bool_or", "every",
        "rank", "dense_rank", "ntile", "lag", "lead", "first_value", "last_value", "nth_value", "row_number",
        "date", "isfinite", "width_bucket", "regexp_match", "regexp_matches", "regexp_split_to_array", "starts_with",
    }
)

# Afvises altid, også hvis sqlglot kender dem som en bestemt type.
DENIED_PREFIXES = ("pg_", "lo_", "dblink", "txid_", "set_config", "current_setting", "query_to_xml",
                   "table_to_xml", "cursor_to_xml", "xpath", "row_to_json", "to_json", "to_jsonb",
                   "json_populate", "jsonb_populate", "has_", "inet_", "version", "nextval", "setval", "currval")

# Node-typer, der aldrig må forekomme nogen steder i træet.
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    t for t in (
        getattr(exp, name, None)
        for name in ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "Command",
                     "Copy", "Set", "Transaction", "Commit", "Rollback", "Grant", "Revoke", "Lock", "Into",
                     "Use", "Pragma", "Analyze", "Kill", "TruncateTable", "LoadData", "Describe")
    ) if t is not None
)


class SqlGuardError(ValueError):
    pass


@dataclass(slots=True)
class GuardedSql:
    original: str
    normalized: str  # sqlglot's gengivelse af den godkendte sætning
    executable: str  # med påtvunget LIMIT
    tables: list[str]


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def check_sql(sql: str, role: Role, allowed_tables: set[str], restricted_columns: dict[str, dict[str, str]], max_rows: int) -> GuardedSql:
    """Validér SQL. Kaster SqlGuardError med en forklaring, modellen kan rette sig efter."""
    if not isinstance(sql, str) or not sql.strip():
        raise SqlGuardError("SQL mangler")
    if len(sql) > MAX_SQL_LENGTH:
        raise SqlGuardError(f"SQL er for lang (højst {MAX_SQL_LENGTH} tegn)")
    if "\x00" in sql:
        raise SqlGuardError("SQL indeholder et NUL-tegn")

    try:
        tokens = sqlglot.tokenize(sql, read="postgres")
    except (TokenError, ParseError) as exc:
        raise SqlGuardError(f"SQL kunne ikke læses: {exc}") from None
    if any(t.comments for t in tokens):
        raise SqlGuardError("Kommentarer (-- eller /* */) er ikke tilladt")
    semicolons = [i for i, t in enumerate(tokens) if t.token_type == sqlglot.TokenType.SEMICOLON]
    if semicolons and semicolons != [len(tokens) - 1]:
        raise SqlGuardError("Kun én SQL-sætning er tilladt")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except (ParseError, TokenError) as exc:
        raise SqlGuardError(f"SQL kunne ikke parses: {str(exc).splitlines()[0]}") from None
    if len(statements) != 1:
        raise SqlGuardError("Kun én SQL-sætning er tilladt")
    tree = statements[0]

    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise SqlGuardError(f"Kun SELECT er tilladt (fik {type(tree).__name__.upper()})")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise SqlGuardError(f"{type(node).__name__.upper()} er ikke tilladt. Kun læsende SELECT")
        if isinstance(node, exp.Select):
            if node.args.get("into"):
                raise SqlGuardError("SELECT INTO er ikke tilladt")
            if node.args.get("locks"):
                raise SqlGuardError("FOR UPDATE/SHARE er ikke tilladt")

    # CTE-navne må bruges som tabeller.
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}

    tables: list[str] = []
    scope_names: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise SqlGuardError("Funktioner i FROM (f.eks. generate_series) er ikke tilladt")
        name = table.name.lower()
        if table.args.get("db") or table.args.get("catalog"):
            raise SqlGuardError(f"Skema- eller databasekvalificerede tabeller er ikke tilladt: {table.sql()}")
        if name in cte_names:
            continue
        if name not in allowed_tables:
            raise SqlGuardError(
                f"Tabellen '{name}' er ikke tilladt for rollen '{role.name}'. Tilladte tabeller: {', '.join(sorted(allowed_tables))}"
            )
        tables.append(name)
        scope_names.add(name)
        if table.alias:
            scope_names.add(table.alias.lower())

    hidden = {
        col: cat
        for t in tables
        for col, cat in restricted_columns.get(t, {}).items()
        if cat not in role.pii_visible
    }

    for func in tree.find_all(exp.Func):
        fname = _function_name(func)
        if any(fname.startswith(p) for p in DENIED_PREFIXES):
            raise SqlGuardError(f"Funktionen {fname} er ikke tilladt")
        if isinstance(func, exp.Anonymous) and fname not in ALLOWED_ANONYMOUS:
            raise SqlGuardError(f"Funktionen {fname} er ikke på listen over tilladte funktioner")

    for col in tree.find_all(exp.Column):
        cname = col.name.lower()
        if not col.table and cname in scope_names:
            # "SELECT k FROM kunde_mst k" returnerer hele rækken, inkl. PII. En kolonne
            # med samme navn som et alias afvises også; det er det sikre valg.
            raise SqlGuardError(f"Hele rækker (som '{cname}') kan ikke vælges. Vælg kolonner")
        if cname in hidden:
            raise SqlGuardError(
                f"Kolonnen '{cname}' ({_describe(hidden[cname])}) er ikke tilladt for rollen '{role.name}'"
            )

    if hidden:
        for star in tree.find_all(exp.Star):
            if not isinstance(star.parent, exp.Count):
                raise SqlGuardError(
                    "SELECT * er ikke tilladt på tabeller med personoplysninger eller fritekst. Skriv kolonnerne ud "
                    f"(skjulte kolonner: {', '.join(sorted(hidden))})"
                )

    normalized = tree.sql(dialect="postgres")
    executable = f"SELECT * FROM ({normalized}) AS guarded_query LIMIT {max_rows + 1}"
    return GuardedSql(original=sql, normalized=normalized, executable=executable, tables=sorted(set(tables)))



def _describe(category: str) -> str:
    if category == "fritekst":
        return "fritekst, der kan indeholde personoplysninger. Brug query_entity, som maskerer"
    return f"personoplysning: {category}"
