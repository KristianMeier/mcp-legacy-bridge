"""Strukturerede forespørgsler: oversættelse til SQL og afvikling mod databasen.

Sikkerhedsmodellen for query_entity:

- Begreber, felter, relationer, operatorer og aggregatfunktioner valideres mod
  det semantiske lag og rollen. Kun SQL-fragmenter fra semantic_layer.yaml
  havner i SQL-teksten.
- Alle værdier fra klienten sendes som parametre ($1, $2, ...) med eksplicit type.
- PII-felter, rollen ikke må se, kan vælges (de maskeres), men ikke bruges til
  filtrering, gruppering eller sortering. Ellers kunne man gætte et CPR-nummer
  ved at filtrere på det.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import asyncpg

from mcp_legacy.db.semantic import NUMERIC_TYPES, Entity, Field, SemanticLayer
from mcp_legacy.security.pii import mask_value, redact_any
from mcp_legacy.security.roles import Role


class QueryError(ValueError):
    """Ugyldig forespørgsel. Beskeden vises til modellen, så den kan rette sig."""

    def __init__(self, message: str, *, denied: bool = False) -> None:
        super().__init__(message)
        self.denied = denied


OPS = {"=", "!=", ">", ">=", "<", "<=", "in", "not_in", "contains", "starts_with", "is_null", "is_not_null", "between"}
COMPARISON = {"=": "=", "!=": "<>", ">": ">", ">=": ">=", "<": "<", "<=": "<="}
AGG_FUNCS = {"count", "count_distinct", "sum", "avg", "min", "max"}
_ALIAS = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
_PG_CAST = {"integer": "bigint", "number": "numeric", "money": "numeric", "text": "text", "date": "date", "boolean": "boolean"}


@dataclass(slots=True)
class ResolvedField:
    ref: str  # "navn" eller "kunde.navn"
    field: Field
    entity: Entity
    alias: str  # tabelalias
    expr: str  # SQL-udtryk med aliaser indsat


@dataclass(slots=True)
class OutputColumn:
    name: str
    field: Field | None = None  # None for aggregater
    agg: str | None = None
    agg_field: Field | None = None


@dataclass(slots=True)
class CompiledQuery:
    sql: str
    params: list[Any]
    columns: list[OutputColumn]
    limit: int
    entity: str
    masked: list[str] = field(default_factory=list)


class QueryCompiler:
    def __init__(self, layer: SemanticLayer, role: Role, default_limit: int, max_rows: int) -> None:
        self.layer = layer
        self.role = role
        self.default_limit = default_limit
        self.max_rows = max_rows
        self.params: list[Any] = []
        self.joins: dict[str, tuple[str, str]] = {}  # nøgle -> (alias, join-sql), i rækkefølge

    # Hjælpere ---------------------------------------------------------
    def entity(self, name: str) -> Entity:
        ent = self.layer.entities.get(name)
        if ent is None or not self.role.can_see_entity(name):
            visible = ", ".join(e.name for e in self.layer.visible_entities(self.role))
            raise QueryError(f"Ukendt forretningsbegreb '{name}'. Tilgængelige begreber: {visible}", denied=ent is not None)
        return ent

    def _param(self, value: Any, pg_type: str) -> str:
        self.params.append(value)
        return f"${len(self.params)}::{pg_type}"

    def resolve(self, base: Entity, ref: Any) -> ResolvedField:
        if not isinstance(ref, str):
            raise QueryError(f"Feltnavne skal være tekst, fik {ref!r}")
        if "." in ref:
            rel_name, fname = ref.split(".", 1)
            rel = base.relations.get(rel_name)
            if rel is None:
                rels = ", ".join(base.relations) or "ingen"
                raise QueryError(f"'{base.name}' har ingen relation '{rel_name}'. Relationer: {rels}")
            target = self.entity(rel.entity)
            alias = self._join(base, rel_name, target)
            f = target.fields.get(fname)
            if f is None:
                raise QueryError(f"Ukendt felt '{fname}' på '{target.name}'. Felter: {', '.join(target.fields)}")
            return ResolvedField(ref, f, target, alias, self._render(target, alias, f))
        f = base.fields.get(ref)
        if f is None:
            raise QueryError(f"Ukendt felt '{ref}' på '{base.name}'. Felter: {', '.join(base.fields)}")
        return ResolvedField(ref, f, base, "t0", self._render(base, "t0", f))

    def _join(self, base: Entity, rel_name: str, target: Entity) -> str:
        key = f"rel:{rel_name}"
        if key not in self.joins:
            rel = base.relations[rel_name]
            alias = f"t{len(self.joins) + 1}"
            sql = f"LEFT JOIN {target.from_clause(alias)} ON {alias}.{rel.remote} = t0.{rel.local}"
            self.joins[key] = (alias, sql)
        return self.joins[key][0]

    def _render(self, ent: Entity, alias: str, f: Field) -> str:
        expr = f.expr(alias)
        for d in ent.derived_used_by(f):
            key = f"derived:{alias}:{d.name}"
            if key not in self.joins:
                dalias = f"t{len(self.joins) + 1}"
                self.joins[key] = (dalias, f"LEFT JOIN {d.sql} AS {dalias} ON {dalias}.{d.remote} = {alias}.{d.local}")
            expr = expr.replace("{" + d.name + "}", self.joins[key][0])
        return expr

    def _require_unmasked(self, rf: ResolvedField, purpose: str) -> None:
        if not rf.field.visible_unmasked(self.role):
            raise QueryError(
                f"Feltet '{rf.ref}' indeholder personoplysninger ({rf.field.pii}), som rollen "
                f"'{self.role.name}' ikke må se, og kan derfor ikke bruges til {purpose}.",
                denied=True,
            )

    # Værdier -----------------------------------------------------------
    def coerce(self, rf: ResolvedField, value: Any) -> tuple[Any, str]:
        f = rf.field
        try:
            if f.type == "code":
                codes = self.layer.codes[f.codes]  # type: ignore[index]
                code = codes.resolve(value)
                return code, "integer" if codes.key_type == "integer" else "text"
            if f.type == "integer":
                if isinstance(value, bool):
                    raise ValueError
                if isinstance(value, str):
                    value = value.strip()
                return int(value), "integer"
            if f.type in ("number", "money"):
                if isinstance(value, bool):
                    raise ValueError
                return Decimal(str(value)), "money"
            if f.type == "date":
                if not isinstance(value, str):
                    raise ValueError
                return dt.date.fromisoformat(value), "date"
            if f.type == "boolean":
                if isinstance(value, bool):
                    return value, "boolean"
                if isinstance(value, str) and value.lower() in {"true", "false", "ja", "nej"}:
                    return value.lower() in {"true", "ja"}, "boolean"
                raise ValueError
            if not isinstance(value, (str, int, float)) or isinstance(value, bool):
                raise ValueError
            return str(value), "text"
        except QueryError:
            raise
        except (ValueError, TypeError, ArithmeticError) as exc:
            detail = f": {exc}" if str(exc) else ""
            hint = {"date": " (brug ÅÅÅÅ-MM-DD)", "boolean": " (brug true eller false)"}.get(f.type, "")
            raise QueryError(f"Ugyldig værdi {value!r} for '{rf.ref}' af typen {f.type}{hint}{detail}") from None

    def _typed_param(self, rf: ResolvedField, value: Any) -> str:
        v, kind = self.coerce(rf, value)
        if kind == "integer":
            return self._param(v, "bigint")
        return self._param(v, _PG_CAST.get(kind, "text"))

    def _array_param(self, rf: ResolvedField, values: Any) -> str:
        if not isinstance(values, list) or not values:
            raise QueryError(f"Operatoren in/not_in kræver en ikke-tom liste for '{rf.ref}'")
        if len(values) > 500:
            raise QueryError("Højst 500 værdier i en in-liste")
        coerced = [self.coerce(rf, v) for v in values]
        kind = coerced[0][1]
        pg = "bigint" if kind == "integer" else _PG_CAST.get(kind, "text")
        self.params.append([c[0] for c in coerced])
        return f"${len(self.params)}::{pg}[]"

    # Filtre ------------------------------------------------------------
    def condition(self, base: Entity, flt: Any) -> str:
        if not isinstance(flt, dict):
            raise QueryError("Hvert filter skal være et objekt med field, op og value")
        rf = self.resolve(base, flt.get("field"))
        self._require_unmasked(rf, "filtrering")
        op = flt.get("op", "=")
        if op not in OPS:
            raise QueryError(f"Ukendt operator '{op}'. Gyldige: {', '.join(sorted(OPS))}")
        value = flt.get("value")
        e = rf.expr
        t = rf.field.type
        if op == "is_null":
            return f"({e}) IS NULL"
        if op == "is_not_null":
            return f"({e}) IS NOT NULL"
        if op in ("in", "not_in"):
            arr = self._array_param(rf, value)
            return f"({e}) = ANY({arr})" if op == "in" else f"NOT (({e}) = ANY({arr}))"
        if op in ("contains", "starts_with"):
            if t != "text":
                raise QueryError(f"Operatoren {op} virker kun på tekstfelter, ikke '{rf.ref}' ({t})")
            if not isinstance(value, str) or not value:
                raise QueryError(f"Operatoren {op} kræver en tekst")
            escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%" if op == "contains" else f"{escaped}%"
            return f"({e}) ILIKE {self._param(pattern, 'text')}"
        if op == "between":
            if not isinstance(value, list) or len(value) != 2:
                raise QueryError("Operatoren between kræver en liste med to værdier [fra, til]")
            if t not in NUMERIC_TYPES | {"date"}:
                raise QueryError(f"between virker kun på tal og datoer, ikke '{rf.ref}' ({t})")
            return f"({e}) BETWEEN {self._typed_param(rf, value[0])} AND {self._typed_param(rf, value[1])}"
        if op in (">", ">=", "<", "<=") and t not in NUMERIC_TYPES | {"date", "text"}:
            raise QueryError(f"Operatoren {op} virker ikke på '{rf.ref}' ({t})")
        if value is None:
            raise QueryError(f"Filteret på '{rf.ref}' mangler value (brug is_null for tomme værdier)")
        return f"({e}) {COMPARISON[op]} {self._typed_param(rf, value)}"

    # Hovedindgang ------------------------------------------------------
    def compile(self, req: dict[str, Any]) -> CompiledQuery:
        base = self.entity(req["entity"])
        columns: list[OutputColumn] = []
        select: list[str] = []
        masked: list[str] = []

        group_refs = req.get("group_by") or []
        aggregates = req.get("aggregates") or []
        fields = req.get("fields")
        group_exprs: list[str] = []
        alias_names: dict[str, str] = {}  # outputnavn -> sql-alias

        def add_field(rf: ResolvedField) -> None:
            if rf.ref in alias_names:
                return
            col_alias = f"c{len(select)}"
            select.append(f"{rf.expr} AS {col_alias}")
            alias_names[rf.ref] = col_alias
            columns.append(OutputColumn(rf.ref, field=rf.field))
            if not rf.field.visible_unmasked(self.role):
                masked.append(rf.ref)

        if aggregates or group_refs:
            for ref in group_refs:
                rf = self.resolve(base, ref)
                self._require_unmasked(rf, "gruppering")
                add_field(rf)
                group_exprs.append(rf.expr)
            if fields:
                extra = [f for f in fields if f not in group_refs]
                if extra:
                    raise QueryError(f"Når der grupperes, skal alle felter i fields også stå i group_by: {', '.join(extra)}")
            for agg in aggregates:
                if not isinstance(agg, dict):
                    raise QueryError("Hvert aggregat skal være et objekt med function og evt. field og alias")
                func = agg.get("function")
                if func not in AGG_FUNCS:
                    raise QueryError(f"Ukendt aggregatfunktion '{func}'. Gyldige: {', '.join(sorted(AGG_FUNCS))}")
                ref = agg.get("field")
                if func == "count" and ref is None:
                    expr, agg_field = "count(*)", None
                else:
                    if ref is None:
                        raise QueryError(f"Aggregatet {func} kræver et field")
                    rf = self.resolve(base, ref)
                    self._require_unmasked(rf, "aggregering")
                    agg_field = rf.field
                    if func in ("sum", "avg") and rf.field.type not in NUMERIC_TYPES:
                        raise QueryError(f"{func} kræver et talfelt, men '{ref}' er {rf.field.type}")
                    if func == "count_distinct":
                        expr = f"count(DISTINCT {rf.expr})"
                    elif func == "avg":
                        expr = f"round(avg({rf.expr}), 2)"
                    else:
                        expr = f"{func}({rf.expr})"
                name = agg.get("alias") or (func if ref is None else f"{func}_{ref.replace('.', '_')}")
                if not isinstance(name, str) or not _ALIAS.match(name) or name in alias_names:
                    raise QueryError(f"Ugyldigt eller dubleret alias '{name}' (små bogstaver, tal og _)")
                col_alias = f"c{len(select)}"
                select.append(f"{expr} AS {col_alias}")
                alias_names[name] = col_alias
                columns.append(OutputColumn(name, agg=func, agg_field=agg_field))
        else:
            refs = fields or base.default_fields
            if not isinstance(refs, list) or not refs:
                raise QueryError("fields skal være en ikke-tom liste")
            if len(refs) > 40:
                raise QueryError("Højst 40 felter pr. forespørgsel")
            for ref in refs:
                add_field(self.resolve(base, ref))

        filters = req.get("filters") or []
        if not isinstance(filters, list):
            raise QueryError("filters skal være en liste")
        where = [self.condition(base, f) for f in filters]

        having: list[str] = []
        for h in req.get("having") or []:
            if not isinstance(h, dict) or h.get("aggregate") not in alias_names or h.get("aggregate") in [c.name for c in columns if c.field]:
                raise QueryError("having skal referere til et aggregats alias")
            op = h.get("op", "=")
            if op not in COMPARISON:
                raise QueryError(f"having understøtter kun {', '.join(COMPARISON)}")
            try:
                val = Decimal(str(h.get("value")))
            except ArithmeticError:
                raise QueryError("having kræver en talværdi") from None
            col = next(c for c in columns if c.name == h["aggregate"])
            idx = columns.index(col)
            agg_expr = select[idx].rsplit(" AS ", 1)[0]
            having.append(f"{agg_expr} {COMPARISON[op]} {self._param(val, 'numeric')}")

        order: list[str] = []
        for o in req.get("order_by") or []:
            if isinstance(o, str):
                o = {"field": o}
            if not isinstance(o, dict):
                raise QueryError("order_by skal være en liste af {field, direction}")
            ref = o.get("field")
            direction = str(o.get("direction", "asc")).lower()
            if direction not in ("asc", "desc"):
                raise QueryError("direction skal være asc eller desc")
            if ref in alias_names:
                expr = alias_names[ref]
            elif aggregates or group_refs:
                raise QueryError(f"Ved gruppering kan der kun sorteres på group_by-felter og aggregater, ikke '{ref}'")
            else:
                rf = self.resolve(base, ref)
                self._require_unmasked(rf, "sortering")
                expr = rf.expr
            order.append(f"{expr} {direction.upper()} NULLS LAST")

        limit = req.get("limit", self.default_limit)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise QueryError("limit skal være et positivt heltal")
        limit = min(limit, self.max_rows)

        sql = f"SELECT {', '.join(select)} FROM {base.from_clause('t0')}"
        for _, join_sql in self.joins.values():
            sql += f" {join_sql}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        if group_exprs:
            sql += " GROUP BY " + ", ".join(group_exprs)
        if having:
            sql += " HAVING " + " AND ".join(having)
        if order:
            sql += " ORDER BY " + ", ".join(order)
        sql += f" LIMIT {limit + 1}"  # én ekstra række afslører, om resultatet er afkortet
        return CompiledQuery(sql=sql, params=self.params, columns=columns, limit=limit, entity=base.name, masked=masked)


def to_json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value) if value != value.to_integral_value() else int(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return value


def shape_rows(compiled: CompiledQuery, records: list[asyncpg.Record], layer: SemanticLayer, role: Role) -> list[dict[str, Any]]:
    rows = []
    for rec in records[: compiled.limit]:
        row: dict[str, Any] = {}
        for i, col in enumerate(compiled.columns):
            v = rec[i]
            f = col.field
            if f is not None:
                if not f.visible_unmasked(role):
                    v = mask_value(f.pii or "", v)
                elif f.type == "code":
                    v = layer.codes[f.codes].label(v)  # type: ignore[index]
                else:
                    v = redact_any(v, role, freetext=f.freetext)
            elif col.agg in ("min", "max") and col.agg_field is not None and col.agg_field.type == "code":
                v = layer.codes[col.agg_field.codes].label(v)  # type: ignore[index]
            row[col.name] = to_json_value(v)
        rows.append(row)
    return rows


class Database:
    """asyncpg-pool mod legacy-databasen som read-only-brugeren."""

    def __init__(self, dsn: str | None, statement_timeout_ms: int) -> None:
        self.dsn = dsn
        self.statement_timeout_ms = statement_timeout_ms
        self._pool: asyncpg.Pool | None = None

    async def pool(self) -> asyncpg.Pool:
        if self.dsn is None:
            raise RuntimeError("DATABASE_URL er ikke sat")
        if self._pool is None:
            self._pool = await asyncpg.create_pool(
                self.dsn, min_size=1, max_size=5, command_timeout=60,
                server_settings={"application_name": "mcp-legacy-bridge"},
            )
        return self._pool

    async def fetch(self, sql: str, params: list[Any] | None = None, timeout_ms: int | None = None) -> list[asyncpg.Record]:
        pool = await self.pool()
        timeout = int(timeout_ms or self.statement_timeout_ms)
        async with pool.acquire() as conn:
            # Read-only-transaktion med påtvunget timeout. Databasebrugeren er
            # også read-only, så dette er forsvar i dybden.
            async with conn.transaction(readonly=True, isolation="repeatable_read"):
                await conn.execute(f"SET LOCAL statement_timeout = {timeout}")
                return await conn.fetch(sql, *(params or []))

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
