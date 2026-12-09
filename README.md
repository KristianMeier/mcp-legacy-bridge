# mcp-legacy-bridge

En MCP-server, skrevet fra bunden uden SDK, der giver en LLM sikker læseadgang til et rodet ordre- og kundesystem fra 2004.

> Status: fase 2 af 6 (legacy-databasen) er færdig.

## Quickstart

Kræver Python 3.12, [uv](https://docs.astral.sh/uv/) og Docker.

```powershell
Copy-Item .env.example .env   # og skift adgangskoderne
docker compose up -d          # Postgres + syntetiske data
docker compose wait seed      # venter, til data er indlæst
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
- [x] **Fase 2, legacy-database:** Postgres i Docker med ORDRE2004-skemaet (`KUNDE_MST`, `ORD_HDR`, `ORD_LIN`, `VARE_TAB`, `FAKT_X`, `KODE_TAB`). 5.000 kunder og 50.000 ordrer genereret med `faker` (`da_DK`). Data har kryptiske kolonnenavne, statuskoder som tal, datoer som tekst i to formater, beløb i øre, ingen fremmednøgler, dubletter af kunder og ordrelinjer, NULL-værdier og en ufuldstændig kodetabel. Reglerne står kun i [systembeskrivelsen](docs/legacy/systembeskrivelse.md). Serveren forbinder som `mcp_reader`, der kun har `SELECT` og read-only-transaktioner.

## Legacy-databasen

| Tabel | Indhold | Faldgruber |
|---|---|---|
| `KUNDE_MST` | Kunder | `SLETTET` er `J`, `N` eller NULL. Dubletter med samme CPR/CVR. `KNR_ERST` findes kun fra 2011. |
| `ORD_HDR` | Ordrehoveder | `ODAT` er `DD-MM-ÅÅÅÅ` før 2006 og `ÅÅÅÅMMDD` efter, `00000000` er ukendt. `TOTBEL` er upålidelig. |
| `ORD_LIN` | Ordrelinjer | Pris i øre. Dublerede linjer fra 2011. Ingen primærnøgle. |
| `VARE_TAB` | Varer | Varegruppe som kode på tre tegn. |
| `FAKT_X` | Fakturaer og kreditnotaer | Kreditnotaer har negativt beløb. |
| `KODE_TAB` | Kodetekster | Mangler ordrestatus 9 og fakturastatus 5. |

Data er syntetiske: CPR-numrene fejler med vilje modulus 11-kontrollen, og e-mails bruger kun de reserverede domæner `example.com`, `example.net` og `example.org`. Generatoren er deterministisk (seed 2004, referencedato 1. december 2026).
- [ ] Fase 3, semantisk lag og værktøjer
- [ ] Fase 4, sikkerhed
- [ ] Fase 5, streamable HTTP og auth
- [ ] Fase 6, evaluering

## Resultater

> **Ikke målt endnu.** Tabellen udfyldes i fase 6 med målte tal. Indtil da står der ingen tal, heller ikke eksempeltal.

| Design | Korrekte svar (af 40) | Værktøjskald pr. spørgsmål | Tokens pr. spørgsmål |
|---|---|---|---|
| Kun `run_sql` | ikke målt | ikke målt | ikke målt |
| Kun `query_entity` + semantisk lag | ikke målt | ikke målt | ikke målt |
| Begge | ikke målt | ikke målt | ikke målt |

## Hvad gik galt

- **Specifikationen havde flyttet sig.** Projektbeskrivelsen bad om `initialize`, `ping` og HTTP-sessioner, men den aktuelle MCP-version (2026-07-28) har fjernet dem. Løsningen blev en server, der understøtter både den nye og de ældre versioner, og som testes mod begge versioners officielle skemaer.
- **Windows' grænse på 260 tegn for stier.** Projektmappen lå så dybt, at `uv sync` installerede `jsonschema` ufuldstændigt uden at fejle. Fejlen viste sig først ved import. Løsning: `UV_PROJECT_ENVIRONMENT` peger på en kort sti.
- **Global `UV_INDEX_URL`.** Et internt pakkeindeks i miljøet overtrumfede projektets PyPI-indeks og kunne ikke nås.
- **En ustabil test kom med i et commit.** Kommandokæden committede, selvom en tidsfølsom test fejlede, fordi serverens opstartstid talte med i tidsgrænsen. Testen varmer nu serveren op først.

## Kendte begrænsninger

- Fase 3 til 6 mangler endnu.
