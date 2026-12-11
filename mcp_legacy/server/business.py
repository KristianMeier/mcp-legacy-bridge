"""Forretningsværktøjer, -ressourcer og -prompts oven på det semantiske lag.

Værktøjer (navne fra projektbeskrivelsen):

- list_business_entities: hvilke begreber rollen kan se
- describe_entity(name): felter, typer, koder, relationer og forretningsregler
- query_entity(name, filters, fields, limit, ...): struktureret forespørgsel
- run_sql(sql): fri SELECT gennem SQL-vagten. Kun rollen analyst.
- explain_business_rule(topic): opslag i den gamle systembeskrivelse
"""

from __future__ import annotations

import json
import logging
from typing import Any

import asyncpg
import yaml

from mcp_legacy.config import Settings
from mcp_legacy.db.query import AGG_FUNCS, OPS, Database, QueryCompiler, QueryError, shape_rows, to_json_value
from mcp_legacy.db.semantic import Entity, SemanticLayer
from mcp_legacy.protocol.lifecycle import RequestContext
from mcp_legacy.security.pii import redact_text
from mcp_legacy.security.sql_guard import SqlGuardError, check_sql
from mcp_legacy.server.knowledge import DOC_PATH, Knowledge
from mcp_legacy.server.registry import (
    PromptArgument,
    PromptSpec,
    Registry,
    ResourceSpec,
    ToolError,
    ToolOutput,
    ToolSpec,
)

log = logging.getLogger(__name__)


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=to_json_value)


def _db_error(exc: Exception, sql: str | None) -> ToolError:
    if isinstance(exc, asyncpg.QueryCanceledError):
        return ToolError("Forespørgslen tog for lang tid og blev afbrudt. Afgræns den med filtre, eller brug aggregater.", sql=sql)
    if isinstance(exc, asyncpg.PostgresError):
        # Postgres' fejltekster (f.eks. "column x does not exist") hjælper modellen
        # med at rette sig og indeholder ingen data.
        return ToolError(f"Databasefejl: {exc.__class__.__name__}: {str(exc).splitlines()[0]}", sql=sql)
    return ToolError("Databasen kunne ikke nås. Prøv igen om lidt.", sql=sql)


class BusinessService:
    def __init__(self, settings: Settings, layer: SemanticLayer, db: Database, knowledge: Knowledge) -> None:
        self.settings = settings
        self.layer = layer
        self.db = db
        self.knowledge = knowledge

    # list_business_entities ------------------------------------------------
    async def list_entities(self, args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
        role = ctx.principal.role
        items = [
            {
                "name": e.name,
                "title": e.title,
                "description": e.description,
                "fields": len(e.fields),
                "relations": sorted(r for r, rel in e.relations.items() if role.can_see_entity(rel.entity)),
            }
            for e in self.layer.visible_entities(role)
        ]
        payload = {"role": role.name, "entities": items}
        return ToolOutput(text=_dump(payload), structured=payload)

    # describe_entity --------------------------------------------------------
    def describe(self, ent: Entity, ctx: RequestContext) -> dict[str, Any]:
        role = ctx.principal.role
        show_sql = role.can_use_tool("run_sql")
        fields = []
        for f in ent.fields.values():
            d: dict[str, Any] = {"name": f.name, "title": f.title, "type": f.type}
            if f.description:
                d["description"] = f.description
            if f.regel:
                d["rule"] = f"systembeskrivelsen {f.regel}"
            if f.codes:
                d["codes"] = {str(k): v for k, v in self.layer.codes[f.codes].values.items()}
            if f.pii:
                d["pii"] = f.pii
                d["masked_for_you"] = not f.visible_unmasked(role)
            if f.freetext:
                d["freetext"] = True
            if show_sql:
                d["sql"] = " ".join(f.expr(ent.base_table if ent.source == ent.base_table else "t").split())
            fields.append(d)
        relations = {
            name: {"entity": rel.entity, "join": f"{ent.base_table}.{rel.local} = {self.layer.entities[rel.entity].base_table}.{rel.remote}"}
            for name, rel in ent.relations.items()
            if role.can_see_entity(rel.entity)
        }
        out: dict[str, Any] = {
            "name": ent.name,
            "title": ent.title,
            "description": ent.description,
            "key": ent.key,
            "default_fields": ent.default_fields,
            "fields": fields,
            "relations": relations,
            "usage": (
                "Brug felter fra relationer med punktum, f.eks. 'kunde.navn' på ordre. "
                f"Operatorer: {', '.join(sorted(OPS))}. Aggregater: {', '.join(sorted(AGG_FUNCS))}."
            ),
        }
        if show_sql:
            out["table"] = ent.base_table
            if ent.source != ent.base_table:
                out["source_sql"] = ent.source
            if ent.derived:
                out["derived_sql"] = {
                    d.name: f"LEFT JOIN {d.sql} AS {d.name} ON {d.name}.{d.remote} = {ent.base_table}.{d.local}"
                    for d in ent.derived.values()
                }
        return out

    async def describe_entity(self, args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
        try:
            ent = QueryCompiler(self.layer, ctx.principal.role, 1, 1).entity(args["name"])
        except QueryError as exc:
            raise ToolError(str(exc), denied=exc.denied) from None
        payload = self.describe(ent, ctx)
        return ToolOutput(text=_dump(payload), structured=payload)

    # query_entity -----------------------------------------------------------
    async def query_entity(self, args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
        role = ctx.principal.role
        req = dict(args)
        req["entity"] = req.pop("name")
        compiler = QueryCompiler(self.layer, role, self.settings.default_limit, self.settings.max_rows)
        try:
            compiled = compiler.compile(req)
        except QueryError as exc:
            raise ToolError(str(exc), denied=exc.denied) from None
        try:
            records = await self.db.fetch(compiled.sql, compiled.params)
        except (asyncpg.PostgresError, OSError) as exc:
            raise _db_error(exc, compiled.sql) from None
        rows = shape_rows(compiled, records, self.layer, role)
        truncated = len(records) > compiled.limit
        payload: dict[str, Any] = {
            "entity": compiled.entity,
            "row_count": len(rows),
            "truncated": truncated,
            "rows": rows,
        }
        if compiled.masked:
            payload["masked_fields"] = compiled.masked
        if truncated:
            payload["note"] = f"Resultatet er afkortet til {compiled.limit} rækker. Brug filtre eller aggregater for et fuldt svar."
        if role.can_use_tool("run_sql"):
            payload["sql"] = compiled.sql
        return ToolOutput(text=_dump(payload), structured=payload, sql=compiled.sql, row_count=len(rows))

    # run_sql ----------------------------------------------------------------
    async def run_sql(self, args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
        role = ctx.principal.role
        sql = args["sql"]
        try:
            guarded = check_sql(
                sql,
                role,
                self.layer.tables_for_role(role),
                self.layer.restricted_columns(),
                self.settings.max_rows,
                known_tables=self.layer.all_tables(),
            )
        except SqlGuardError as exc:
            raise ToolError(f"SQL afvist: {exc}", sql=sql, denied=True) from None
        try:
            records = await self.db.fetch(guarded.executable)
        except (asyncpg.PostgresError, OSError) as exc:
            raise _db_error(exc, guarded.executable) from None
        columns = list(records[0].keys()) if records else []
        rows = []
        for rec in records[: self.settings.max_rows]:
            row = {}
            for k, v in rec.items():
                v = to_json_value(v)
                # Forsvar i dybden: skjul tekst, der ligner CPR-numre eller e-mails.
                row[k] = redact_text(v, role) if isinstance(v, str) else v
            rows.append(row)
        truncated = len(records) > self.settings.max_rows
        payload: dict[str, Any] = {"columns": columns, "row_count": len(rows), "truncated": truncated, "rows": rows}
        if truncated:
            payload["note"] = f"Resultatet er afkortet til {self.settings.max_rows} rækker (påtvunget LIMIT)."
        return ToolOutput(text=_dump(payload), structured=payload, sql=guarded.executable, row_count=len(rows))

    # explain_business_rule --------------------------------------------------
    async def explain_business_rule(self, args: dict[str, Any], ctx: RequestContext) -> ToolOutput:
        topic = args["topic"]
        codes = self.knowledge.code_matches(topic)
        sections = self.knowledge.search(topic)
        if not codes and not sections:
            raise ToolError(
                "Fandt intet om emnet i systembeskrivelsen. Prøv et andet ord, f.eks. 'åbne ordrer', "
                "'omsætning', 'dubletter', 'forfalden' eller 'STAT_KD 7'."
            )
        parts = []
        if codes:
            parts.append("Koder:\n" + "\n".join(f"- {c}" for c in codes))
        for s in sections:
            parts.append(f"Systembeskrivelsen afsnit {s.number} ({s.title}):\n{s.text}")
        payload = {
            "topic": topic,
            "codes": codes,
            "sections": [{"number": s.number, "title": s.title, "text": s.text} for s in sections],
        }
        return ToolOutput(text="\n\n".join(parts), structured=payload)

    # Ressourcer -------------------------------------------------------------
    async def semantic_layer_resource(self, ctx: RequestContext) -> str:
        role = ctx.principal.role
        doc = {
            "role": role.name,
            "entities": {e.name: self.describe(e, ctx) for e in self.layer.visible_entities(role)},
        }
        header = (
            "# Det semantiske lag for ORDRE2004, filtreret til din rolle.\n"
            "# Kilde: semantic_layer.yaml. Forretningsregler: systembeskrivelsen afsnit 4.\n"
        )
        return header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120)

    async def codes_resource(self, ctx: RequestContext) -> str:
        lines = ["# Kodeordbog for ORDRE2004", "", "Kilde: systembeskrivelsen afsnit 3. Åbne ordrer: status 1, 2, 3 og 9 (afsnit 4.1).", ""]
        for cl in self.layer.codes.values():
            lines += [f"## {cl.title} (afsnit {cl.regel})", "", "| Kode | Betydning |", "|---|---|"]
            lines += [f"| {k} | {v} |" for k, v in cl.values.items()]
            lines.append("")
        return "\n".join(lines)

    async def system_description_resource(self, ctx: RequestContext) -> str:
        return DOC_PATH.read_text(encoding="utf-8")


def _question_prompt(args: dict[str, str], ctx: RequestContext) -> list[dict[str, Any]]:
    text = (
        f"Besvar dette forretningsspørgsmål ud fra ORDRE2004: {args['spoergsmaal']}\n\n"
        "Fremgangsmåde:\n"
        "1. Kald list_business_entities og describe_entity for de relevante begreber.\n"
        "2. Slå forretningsregler op med explain_business_rule, når spørgsmålet bruger ord som "
        "'åben', 'omsætning', 'forfalden' eller 'kunde' (dubletter).\n"
        "3. Brug query_entity med filtre, group_by og aggregates. Hent ikke rå rækker for at tælle selv.\n"
        "4. Svar kort, angiv tallene og hvilke regler, du har brugt."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


FILTER_SCHEMA = {
    "type": "object",
    "properties": {
        "field": {"type": "string", "description": "Feltnavn, evt. via relation: 'kunde.navn'"},
        "op": {"type": "string", "enum": sorted(OPS), "default": "="},
        "value": {"description": "Værdi. Liste for in/not_in/between. Udelades for is_null/is_not_null. Datoer som ÅÅÅÅ-MM-DD. Koder som kode eller tekst."},
    },
    "required": ["field"],
    "additionalProperties": False,
}


def register_business(registry: Registry, service: BusinessService) -> None:
    max_rows = service.settings.max_rows
    registry.add_tool(ToolSpec(
        name="list_business_entities",
        title="Forretningsbegreber",
        description="Viser de forretningsbegreber (kunde, ordre, faktura ...), din rolle kan forespørge på. Start her.",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=service.list_entities,
    ))
    registry.add_tool(ToolSpec(
        name="describe_entity",
        title="Beskriv begreb",
        description=(
            "Beskriver et forretningsbegreb: felter, typer, koder, relationer og de forretningsregler, "
            "felterne bygger på. Kald den, før du bruger query_entity på et begreb."
        ),
        input_schema={
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Begrebets navn, f.eks. 'ordre'"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=service.describe_entity,
    ))
    registry.add_tool(ToolSpec(
        name="query_entity",
        title="Forespørg på begreb",
        description=(
            "Henter data om et forretningsbegreb uden SQL. Forretningsreglerne er indbygget: ordrebeløb "
            "beregnes fra ordrelinjer uden dubletter, datoer er renset, og koder vises som tekst. "
            "Brug filters, group_by, aggregates og order_by til at svare direkte, f.eks. "
            "'top 5 kunder efter antal åbne ordrer': name=ordre, filters=[{field: er_aaben, value: true}], "
            "group_by=[kundenummer, kunde.navn], aggregates=[{function: count, alias: antal}], "
            "order_by=[{field: antal, direction: desc}], limit=5. "
            f"Højst {max_rows} rækker."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Begrebets navn, f.eks. 'ordre'"},
                "fields": {"type": "array", "items": {"type": "string"}, "maxItems": 40,
                           "description": "Felter at returnere. Udelad for standardfelterne."},
                "filters": {"type": "array", "items": FILTER_SCHEMA, "maxItems": 20,
                            "description": "Filtre, der alle skal være opfyldt (AND)"},
                "group_by": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                "aggregates": {
                    "type": "array",
                    "maxItems": 10,
                    "items": {
                        "type": "object",
                        "properties": {
                            "function": {"type": "string", "enum": sorted(AGG_FUNCS)},
                            "field": {"type": "string", "description": "Udelades for count(*)"},
                            "alias": {"type": "string", "pattern": "^[a-z_][a-z0-9_]{0,40}$"},
                        },
                        "required": ["function"],
                        "additionalProperties": False,
                    },
                },
                "having": {
                    "type": "array",
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "properties": {
                            "aggregate": {"type": "string", "description": "Et aggregats alias"},
                            "op": {"type": "string", "enum": ["=", "!=", ">", ">=", "<", "<="]},
                            "value": {"type": "number"},
                        },
                        "required": ["aggregate", "value"],
                        "additionalProperties": False,
                    },
                },
                "order_by": {
                    "type": "array",
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string", "description": "Felt, group_by-felt eller aggregatalias"},
                            "direction": {"type": "string", "enum": ["asc", "desc"], "default": "asc"},
                        },
                        "required": ["field"],
                        "additionalProperties": False,
                    },
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": max_rows, "default": service.settings.default_limit},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=service.query_entity,
    ))
    registry.add_tool(ToolSpec(
        name="run_sql",
        title="Kør SQL (analytiker)",
        description=(
            "Kører én læsende SELECT mod de rå legacy-tabeller (Postgres). Kun for analytikere. "
            "Kolonner med personoplysninger og fritekst er spærret, kommentarer og flere sætninger afvises, "
            f"og der påtvinges LIMIT {max_rows} og en tidsgrænse. Tabellerne har legacy-faldgruber: "
            "datoer er tekst i to formater, STK_PRIS er i øre, ordrelinjer har dubletter, og TOTBEL er forkert. "
            "Læs describe_entity (feltet sql) eller explain_business_rule først."
        ),
        input_schema={
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "Én SELECT-sætning", "maxLength": 10000}},
            "required": ["sql"],
            "additionalProperties": False,
        },
        handler=service.run_sql,
    ))
    registry.add_tool(ToolSpec(
        name="explain_business_rule",
        title="Forklar forretningsregel",
        description=(
            "Slår et begreb, en regel eller en kode op i den gamle systembeskrivelse, f.eks. "
            "'åbne ordrer', 'omsætning', 'dubletter', 'forfalden faktura' eller 'STAT_KD 9'."
        ),
        input_schema={
            "type": "object",
            "properties": {"topic": {"type": "string", "minLength": 1, "maxLength": 500}},
            "required": ["topic"],
            "additionalProperties": False,
        },
        handler=service.explain_business_rule,
    ))

    registry.add_resource(ResourceSpec(
        uri="legacy://semantisk-lag",
        name="semantisk-lag",
        title="Semantisk lag",
        description="Forretningsbegreber, felter, koder og relationer, filtreret til din rolle (YAML).",
        mime_type="application/yaml",
        reader=service.semantic_layer_resource,
    ))
    registry.add_resource(ResourceSpec(
        uri="legacy://koder",
        name="statuskoder",
        title="Kodeordbog",
        description="Alle statuskoder og andre koder i ORDRE2004 med deres betydning.",
        mime_type="text/markdown",
        reader=service.codes_resource,
    ))
    registry.add_resource(ResourceSpec(
        uri="legacy://docs/systembeskrivelse",
        name="systembeskrivelse",
        title="Systembeskrivelse for ORDRE2004",
        description="Den gamle systembeskrivelse (version 3.2) med tabeller, koder og forretningsregler.",
        mime_type="text/markdown",
        reader=service.system_description_resource,
    ))
    registry.add_prompt(PromptSpec(
        name="forretningsspoergsmaal",
        title="Besvar et forretningsspørgsmål",
        description="Guider modellen gennem semantisk lag, forretningsregler og query_entity.",
        arguments=[PromptArgument("spoergsmaal", "Spørgsmålet, f.eks. 'Hvilke 5 kunder har flest åbne ordrer?'")],
        render=_question_prompt,
    ))
