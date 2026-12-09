# mcp-legacy-bridge

En MCP-server, skrevet fra bunden uden SDK, der giver en LLM sikker læseadgang til et rodet ordre- og kundesystem fra 2004.

> Status: fase 1 af 6 (protokollen) er færdig.

## Quickstart

Kræver Python 3.12 og [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run pytest
```

Start serveren på stdio (rollen vælges med `MCP_LEGACY_ROLE`):

```powershell
uv run python -m mcp_legacy stdio
```

Prøv den med MCP Inspector:

```powershell
npx -y @modelcontextprotocol/inspector@2.18.0 --cli -e MCP_LEGACY_DEBUG_TOOLS=1 uv run python -m mcp_legacy stdio --method tools/list
```

Bemærkninger til Windows:

- Hvis din maskine har en global `UV_INDEX_URL`, vinder den over projektets PyPI-indeks. Kør så `uv` med variablen fjernet.
- Hvis projektmappen ligger dybt, kan `.venv` ramme grænsen på 260 tegn for stier. Sæt `UV_PROJECT_ENVIRONMENT` til en kort sti.

## Protokol

Serveren følger den aktuelle MCP-specifikation, **2026-07-28**, og understøtter samtidig de ældre versioner med `initialize`-handshake (2025-11-25, 2025-06-18 og 2025-03-26). Specifikationen kalder det en "dual-era"-server:

| | Moderne (2026-07-28) | Ældre (2025-03-26 til 2025-11-25) |
|---|---|---|
| Start | Ingen handshake. Hver forespørgsel bærer version, klientinfo og capabilities i `_meta` | `initialize` med versionsforhandling og derefter `notifications/initialized` |
| Opdagelse | `server/discover` (obligatorisk) | Svaret på `initialize` |
| `ping` | Fjernet | Understøttet |
| Batch | Nej | Kun 2025-03-26 |
| Tilstand | Ingen | Pr. stdio-proces eller HTTP-session |
| Resultater | `resultType`, `ttlMs`, `cacheScope` og `serverInfo` i `_meta` | Som i den forhandlede version |

Det officielle Python SDK (`mcp` 2.3.0) bruges kun i testene som klient, i alle tre tilstande: `auto` (prober og bliver moderne), `legacy` og en fast version (`2026-07-28`). Rå protokoltests validerer hvert svar mod de officielle `schema.json`-filer for begge versioner.

## Faser

- [x] **Fase 1, protokollen:** JSON-RPC 2.0 med fejlkoder og batch, livscyklus for begge generationer, `server/discover`, `ping`, tools, resources, prompts, paginering, annullering og stdio-transport. SDK'et og MCP Inspector kan forbinde og kalde ekko-værktøjet.
- [ ] Fase 2, legacy-database
- [ ] Fase 3, semantisk lag og værktøjer
- [ ] Fase 4, sikkerhed
- [ ] Fase 5, streamable HTTP og auth
- [ ] Fase 6, evaluering
