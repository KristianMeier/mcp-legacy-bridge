# mcp-legacy-bridge

En MCP-server, skrevet fra bunden uden SDK, der giver en LLM sikker læseadgang til et rodet ordre- og kundesystem fra 2004.

> Status: alle seks faser er færdige. Med det semantiske lag og forretningsreglerne svarede modellen rigtigt på 38 af 40 spørgsmål mod 31 af 40 med ren SQL-adgang. Se [Resultater](#resultater). Projektet er på pause, og de næste trin står i [HANDOVER.md](HANDOVER.md).

![Læringssiden: den rå ordre fra 2004 ved siden af den oversatte](docs/laeringsside.png)

## Læringssiden

Den hurtigste måde at forstå projektet på. Den kræver kun Docker:

```powershell
Copy-Item .env.example .env   # og skift adgangskoderne
docker compose up -d --build
```

Åbn derefter http://localhost:8088. Første gang tager det nogle minutter, fordi images skal bygges og 50.000 ordrer indlæses.

### Ny computer, eller Docker er slettet

Alt, der skal til, ligger i repoet. Databasen gemmes ikke som en fil, men bygges af [generate.py](legacy_db/generate.py), som laver præcis de samme kunder og ordrer hver gang. Sletter du images og volumes, så kør `docker compose up -d --build` igen. På en ny computer:

```powershell
git clone https://github.com/KristianMeier/mcp-legacy-bridge.git
cd mcp-legacy-bridge
Copy-Item .env.example .env
docker compose up -d --build
```

Kun to ting følger ikke med: nøglen til OpenRouter, som skrives i `.env` på hver computer, og revisionsloggen, som starter forfra.

Siden viser med rigtige kald til serveren og databasen:

- den samme ordre, som den står i tabellerne, og som AI'en får den
- et spørgsmål hele vejen fra Claude til databasen, og hvad svaret var blevet, hvis AI'en gættede
- hvad tre roller ser, når de slår samme kunde op
- angreb, som serveren afviser, og revisionsloggen, hvor de bliver skrevet ned
- en chat, hvor en AI selv vælger værktøjer. Den er slukket, indtil `OPENROUTER_API_KEY` står i `.env`, og du har kørt `docker compose up -d web`. Et spørgsmål koster under 1 cent med standardmodellen, Claude Haiku 5.5. Skift model med `CHAT_MODEL`.

I gennemgangen er Claudes valg skrevet på forhånd. Alt efter det er ægte.

```mermaid
flowchart LR
    B["Browser"] -->|HTTP| W["web<br/>siden og chatten"]
    W -->|MCP med API-nøgle| V["server<br/>mcp-legacy-bridge"]
    V -->|SQL, kun læsning| D[("db<br/>Postgres")]
    W -.->|kun chatten| AI["OpenRouter<br/>Claude Haiku 5.5"]
    N["keys<br/>laver nøgler én gang"] -.-> W
    N -.->|kun hash| V
    I["seed<br/>indlæser data én gang"] -.-> D
```

`web` er ikke på samme netværk som databasen og kan derfor kun nå den gennem serveren. Nøglerne bliver i `web` og sendes ikke til browseren. Koden ligger i [web/](web/) uden byggetrin: ren HTML, CSS og JavaScript og en lille MCP-klient i [mcp_client.py](web/mcp_client.py), der viser præcis, hvad der sendes.

## Arkitektur

```mermaid
flowchart LR
    C["MCP-klient<br/>(Claude, SDK, Inspector)"]
    K["Keycloak<br/>OAuth 2.1"]

    subgraph S["mcp-legacy-bridge"]
        T["Transport<br/>stdio eller streamable HTTP"]
        A["Auth<br/>API-nøgle eller token giver rollen"]
        D["Dispatcher<br/>JSON-RPC 2.0, begge protokolgenerationer"]
        R["Værktøjer<br/>skjules efter rolle"]
        Q["query_entity<br/>semantisk lag bygger SQL"]
        G["run_sql<br/>SQL-vagt, kun analyst"]
        P["PII-maskering"]
        L[("Revisionslog")]
    end

    DB[("Postgres: ORDRE2004<br/>bruger med kun SELECT")]

    C -->|JSON-RPC| T
    C -.->|henter token| K
    K -.->|signeringsnøgler| A
    T --> A --> D --> R
    R --> Q --> DB
    R --> G --> DB
    DB --> P -->|svar| C
    R --> L
```

## Quickstart til udvikling

Kræver Python 3.12, [uv](https://docs.astral.sh/uv/) og Docker. Vil du bare se projektet, så brug [læringssiden](#læringssiden).

```powershell
Copy-Item .env.example .env   # og skift adgangskoderne
docker compose up -d db seed  # kun Postgres + syntetiske data
docker compose wait seed      # venter, til data er indlæst
uv run --group web pytest     # uden --group web springes testene af læringssiden over
```

Start serveren på stdio (rollen vælges med `MCP_LEGACY_ROLE`):

```powershell
uv run python -m mcp_legacy stdio
```

Tjek, at det semantiske lag passer til databasen:

```powershell
uv run python -m mcp_legacy check
```

Prøv den med MCP Inspector:

```powershell
npx -y @modelcontextprotocol/inspector@2.18.0 --cli -e MCP_LEGACY_DEBUG_TOOLS=1 uv run python -m mcp_legacy stdio --method tools/list
```

Tilføj den til Claude Desktop (`claude_desktop_config.json`). Når projektet kører i Docker, er dette nok:

```json
{
  "mcpServers": {
    "ordre2004": {
      "command": "docker",
      "args": ["exec", "-i", "-e", "MCP_LEGACY_ROLE=analyst", "mcp-legacy-bridge-server-1", "python", "-m", "mcp_legacy", "stdio"]
    }
  }
}
```

Uden Docker til serveren bruges `uv`. Stien er projektmappen:

```json
{
  "mcpServers": {
    "ordre2004": {
      "command": "uv",
      "args": ["run", "--directory", "C:/sti/til/mcp-legacy-bridge", "python", "-m", "mcp_legacy", "stdio"],
      "env": { "MCP_LEGACY_ROLE": "support" }
    }
  }
}
```

### Over HTTP (fjernforbindelse)

Med API-nøgler. Nøglen vises én gang, og `api_keys.json` gemmer kun dens SHA-256:

```powershell
uv run python -m mcp_legacy new-key --subject anna --role support
uv run python -m mcp_legacy http      # http://127.0.0.1:8765/mcp
```

Klienten sender `Authorization: Bearer <nøgle>`. Med OAuth 2.1 og Keycloak som lokal autorisationsserver:

```powershell
docker compose --profile auth up -d keycloak    # realm "mcp" på http://127.0.0.1:8180
$env:MCP_LEGACY_AUTH_MODE = "oauth"; uv run python -m mcp_legacy http
```

Uden token svarer serveren `401` med `WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp", scope="mcp:tools"`. Klienten finder Keycloak via Protected Resource Metadata (RFC 9728) og logger ind med authorization code og PKCE (klient `mcp-client`). Demobrugerne `anna.support`, `frank.finance` og `alma.analyst` har adgangskoden fra `MCP_DEMO_PASSWORD`. Rollen kommer fra tokenets `mcp_role`. Serveren afviser tokens med forkert audience (RFC 8707), forkert issuer, udløbet tid, manglende scope eller ukendt rolle.

Til en fjernforbindelse som en remote connector i Claude skal serveren nås over HTTPS. Sæt `MCP_LEGACY_PUBLIC_URL` og `OAUTH_AUDIENCE` til den offentlige adresse, og læg en TLS-terminerende proxy foran.

Bemærkninger til Windows:

- Hvis din maskine har en global `UV_INDEX_URL`, vinder den over projektets PyPI-indeks. Kør så `uv` med variablen fjernet.
- Hvis projektmappen ligger dybt, kan `.venv` ramme grænsen på 260 tegn for stier. Sæt `UV_PROJECT_ENVIRONMENT` til en kort sti.

## Hvorfor er protokollen bygget fra bunden?

Et SDK ville have været hurtigere, og i et almindeligt projekt er det det rigtige valg. Her er protokollen skrevet selv af tre grunde:

- **Forståelse.** Man lærer først, hvad et SDK skjuler, når man selv skal håndtere versionsforhandling, fejlkoder, annullering og sessioner. Svære steder i koden citerer den del af specifikationen, de følger.
- **Kontrol over sikkerheden.** Rolle, værktøjsliste og revisionslog sidder direkte i kaldets vej. Et værktøj, rollen ikke må bruge, findes ikke for den, og det kan testes helt ned på JSON-RPC-niveau.
- **To generationer på én gang.** Den nyeste version er tilstandsløs, og de ældre bruger sessioner. Serveren taler med begge slags klienter.

Prisen er mere kode at vedligeholde, når specifikationen ændrer sig. Derfor valideres svarene mod de officielle skemaer, og det officielle SDK bruges som testklient.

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
- [x] **Fase 3, semantisk lag og værktøjer:** Se [Værktøjer](#værktøjer). Verificeret med SDK'et som klient. Claude Desktop er ikke testet automatisk, se kendte begrænsninger.
- [x] **Fase 4, sikkerhed:** Se [Sikkerhedsmodel](#sikkerhedsmodel). 130 tests for injektion, omgåelse, roller, PII og revisionslog.
- [x] **Fase 5, streamable HTTP og auth:** Se [HTTP-transporten](#http-transporten). API-nøgler og OAuth 2.1 med Keycloak i Docker. Rollen kommer fra nøglen eller tokenet. SDK'et er testet over rigtig HTTP i både moderne og ældre tilstand, også med et rigtigt Keycloak-token.
- [x] **Fase 6, evaluering:** 40 spørgsmål i tre designs, 120 kørsler. Se [Resultater](#resultater).

## Værktøjer

| Værktøj | Roller | Hvad det gør |
|---|---|---|
| `list_business_entities` | alle | Viser de forretningsbegreber, rollen kan se |
| `describe_entity(name)` | alle | Felter, typer, koder, relationer og hvilke regler felterne bygger på |
| `query_entity(name, filters, fields, limit, ...)` | alle | Struktureret forespørgsel med `group_by`, `aggregates`, `having` og `order_by`. Ingen SQL fra klienten |
| `run_sql(sql)` | analyst | Én SELECT mod de rå tabeller gennem SQL-vagten |
| `explain_business_rule(topic)` | alle | Opslag i systembeskrivelsen og kodeordbogen |

Ressourcer: `legacy://semantisk-lag` (filtreret til rollen), `legacy://koder` og `legacy://docs/systembeskrivelse`. Prompt: `forretningsspoergsmaal`.

Det [semantiske lag](mcp_legacy/db/semantic_layer.yaml) oversætter `ORD_HDR.STAT_KD IN (1,2,3,9)` til `ordre.er_aaben`, datoer i to tekstformater til rigtige datoer, øre til kroner og koder til tekst. Ordrebeløbet beregnes fra ordrelinjerne uden dubletter via et afledt join, der kun kommer med, når feltet bruges. `query_entity` bygger SQL alene af fragmenter fra laget, og alle værdier sendes som parametre.

Hovedspørgsmålet fra fase 3, "Hvilke 5 kunder har flest åbne ordrer over 10.000 kr.?", er ét kald:

```json
{"name": "ordre",
 "filters": [{"field": "er_aaben", "value": true}, {"field": "beloeb_ex_moms", "op": ">", "value": 10000}],
 "group_by": ["kundenummer", "kunde.navn"],
 "aggregates": [{"function": "count", "alias": "antal"}],
 "order_by": [{"field": "antal", "direction": "desc"}], "limit": 5}
```

Svaret er kunde 16568 (19 ordrer), 14279 (8), 14950 (7), 10814 (4) og 17192 (4). En test sammenligner med en uafhængig facit skrevet direkte i SQL, både i processen og gennem SDK'et over stdio.

## HTTP-transporten

| | Moderne (2026-07-28) | Ældre (2025-03-26 til 2025-11-25) |
|---|---|---|
| Tilstand | Ingen. Hver POST bærer `_meta` | Session med `MCP-Session-Id` fra `initialize`, bundet til den, der oprettede den |
| Påkrævede headers | `MCP-Protocol-Version`, `Mcp-Method` og `Mcp-Name` (Base64-sentinel understøttet). Afvigelse giver `400` og `-32020` | `MCP-Session-Id`. Mangler den, giver det `400`. Ukendt eller udløbet session giver `404` |
| GET og DELETE | `405` | GET `405` (serveren sender intet på eget initiativ), DELETE afslutter sessionen |
| Fejl | Ukendt metode `404` og `-32601`. Ukendt version `400` og `-32022` | JSON-RPC-fejl med `200` |
| Annullering | En afbrudt forbindelse annullerer arbejdet | Samme |

Fælles: Origin valideres (`403`), der bindes til `127.0.0.1`, kroppen må højst være 1 MB, og auth sker før alt andet.

## Sikkerhedsmodel

Forsvar i lag. Hvert lag skal holde alene, og hvert lag har sine egne tests i [test_security.py](tests/test_security.py).

| Lag | Hvad det sikrer |
|---|---|
| Rolle | Rollen kommer fra miljøet (stdio) eller tokenet (HTTP), aldrig fra klientens selvrapporterede info. Ukendt rolle afvises. Uden konfiguration bruges den mindst privilegerede rolle, `support`. |
| Værktøjsadgang | Værktøjer, rollen ikke må bruge, findes ikke for den: de vises ikke i `tools/list`, og et kald giver "Unknown tool". Forsøget logges som `denied`. |
| Begreber | `support` ser kunde, ordre, ordrelinje og vare. `finance` ser også faktura. `analyst` ser alt og er den eneste med `run_sql`. |
| `query_entity` | SQL bygges kun af fragmenter fra det semantiske lag. Felter, operatorer, aggregater og aliasser valideres mod positivlister. Alle værdier er parametre. |
| SQL-vagt (`run_sql`) | sqlglot parser forespørgslen. Den skal være én SELECT uden kommentarer, kun mod rollens tabeller og kun med godkendte funktioner. CTE'er må ikke skygge for tabeller, og PII-kolonner, fritekst, `SELECT *` og hele rækker afvises. Den normaliserede SQL køres, ikke klientens tekst. |
| LIMIT og tidsgrænse | Forespørgslen pakkes ind i `SELECT * FROM (...) LIMIT n`, og `SET LOCAL statement_timeout` sættes i hver transaktion. |
| PII | CPR, telefon og e-mail maskeres efter rolle: `support` ser telefon og e-mail, `finance` ser også CPR, og `analyst` ser ingen. Maskerede felter kan vises, men ikke bruges til filtrering, gruppering, sortering eller aggregering, så man ikke kan gætte værdien. Fritekst skannes for CPR-, e-mail- og telefonmønstre. |
| Database | Serveren forbinder som `mcp_reader` med kun `SELECT`, `default_transaction_read_only = on` og read-only-transaktioner. Testene kører skrivninger direkte uden om vagten og forventer, at de fejler. |
| Revisionslog | Hvert værktøjskald skrives som én JSON-linje: hvem, rolle, transport, værktøj, argumenter, udfald (`ok`, `denied`, `tool_error` ...), SQL, antal rækker og varighed. |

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

## Resultater

Målt 12. december 2026 med Claude Haiku 5.5 gennem OpenRouter, effort `medium`, én gang pr. spørgsmål. Hele målingen kostede 0,17 dollars. Alle svar og værktøjskald ligger i [eval/results/](eval/results/).

| Design | Rigtige svar (af 40) | 95 %-interval | Efter gennemlæsning | Værktøjskald pr. spørgsmål | Tokens pr. spørgsmål (ind + ud) | Pris pr. spørgsmål |
|---|---|---|---|---|---|---|
| Kun `run_sql` | 31 (77,5 %) | 62-88 % | 33 | 4,2 | 17.252 + 1.160 | $0,0015 |
| Kun `query_entity` | 37 (92,5 %) | 80-97 % | 38 | 3,4 | 15.891 + 553 | $0,0013 |
| **Begge** | **38 (95,0 %)** | 83-99 % | 39 | 3,4 | 16.488 + 537 | $0,0014 |

"Rigtige svar" er den automatiske bedømmelse. Bagefter er alle forkerte svar læst igennem. q15 var rigtigt i alle tre designs, men skrevet som en hel sætning i stedet for kun koden, og q25 var rigtigt med andre ord. Bedømmelsen er ikke ændret bagefter, så begge tal står her.

**Det viser målingen:**

- **Reglerne er vigtigere end SQL.** De 7 reelle fejl med ren SQL handler alle om forretningsregler, der ikke står i databasen: hvad der tæller som en åben ordre, hvad "på hold" er, og hvornår en faktura er forfalden. Modellen skrev gyldig SQL, men svarede på et andet spørgsmål. Den fandt 855 åbne ordrer, hvor der er 335.
- **Fejlene ligner rigtige svar.** Kun ét af de 7 var et "ved ikke". De andre så ud som almindelige svar.
- **`query_entity` kan ikke alt.** De to reelle fejl (q24 og q33) kræver beregninger, værktøjet ikke har. Her svarede modellen "ved ikke" i stedet for at gætte. Med `run_sql` ved siden af løste den begge, men talte til gengæld forkert i q30.
- **Anbefaling: begge værktøjer** til analytikere og kun `query_entity` til alle andre.

Forskellen mellem `run_sql` og de to andre er stor, men 40 spørgsmål er få. Parvis test (McNemar) af `run_sql` mod begge giver p = 0,04 med den automatiske bedømmelse og 0,07 efter gennemlæsning. Mellem `query_entity` og begge er der ingen målbar forskel.

### Sådan måles der

Modellen (Claude Haiku 5.5 gennem OpenRouter) får 40 [forretningsspørgsmål](eval/questions.yaml) i hvert design og kalder den rigtige server over stdio. Facit er håndskrevet SQL mod de rå tabeller efter systembeskrivelsen, uden om det semantiske lag. Svarene er JSON og bedømmes af kode, ikke af en model. Beløb må afvige 0,2 % (mindst 1 kr.), mens antal og lister skal være præcise.

| Design | Værktøjer | Ekstra i prompten |
|---|---|---|
| Kun `run_sql` | `run_sql` | Tabeller og kolonner, som i en almindelig tekst-til-SQL-løsning |
| Kun `query_entity` | `query_entity`, `list_business_entities`, `describe_entity` og `explain_business_rule` | Intet |
| Begge | Alle fem | Intet |

Alle tre bruger rollen `analyst`, samme model og samme prompt i øvrigt. Beskrivelsen af `run_sql` advarer selv om legacy-faldgruberne (øre, dubletter, `TOTBEL`), så det design er stærkere end helt rå SQL-adgang.

```powershell
uv sync --group eval
uv run --group eval python -m eval.facit           # viser facit, gratis
uv run --group eval python -m eval.run --dry-run   # viser opsætningen, gratis
uv run --group eval python -m eval.run             # 120 kørsler, ca. 0,20 dollars
```

Kørslen kræver `OPENROUTER_API_KEY` i `.env` og kan genoptages med `--resume`. Vælg en anden model med `--model`. Prisen er den, OpenRouter faktisk trækker. Den skriver den færdige tabel med 95 %-intervaller.

## Hvad gik galt

- **Specifikationen havde flyttet sig.** Projektbeskrivelsen bad om `initialize`, `ping` og HTTP-sessioner, men den aktuelle MCP-version (2026-07-28) har fjernet dem. Løsningen blev en server, der understøtter både den nye og de ældre versioner, og som testes mod begge versioners officielle skemaer.
- **Windows' grænse på 260 tegn for stier.** Projektmappen lå så dybt, at `uv sync` installerede `jsonschema` ufuldstændigt uden at fejle. Fejlen viste sig først ved import. Løsning: `UV_PROJECT_ENVIRONMENT` peger på en kort sti.
- **Global `UV_INDEX_URL`.** Et internt pakkeindeks i miljøet overtrumfede projektets PyPI-indeks og kunne ikke nås.
- **Ordrebeløbet var for langsomt.** Første udgave beregnede beløbet med en korreleret underforespørgsel pr. ordre. Omsætning pr. år over 50.000 ordrer tog 4,2 sekunder, tæt på tidsgrænsen på 5. Et afledt join med forudberegnede linjesummer tager 0,4 sekunder.
- **SQL-vagten havde et hul, som testene fandt.** CTE-navne blev godkendt som tabeller. Men i Postgres peger navnet inde i en ikke-rekursiv CTE's egen krop på den rigtige tabel, så `WITH fakt_x AS (SELECT * FROM fakt_x) ...` gav support-rollen adgang til fakturaer. Nu afvises CTE-navne, der også er tabelnavne eller starter med `pg_`.
- **`version()` slap igennem.** sqlglot kender den som en bestemt nodetype og ikke som en ukendt funktion, så positivlisten for ukendte funktioner greb ikke. Nu tjekkes alle navne, en funktion kan have, mod spærrelisten.
- **Starlette havde fjernet `on_shutdown`.** Den installerede version kræver `lifespan`. Det blev fanget af første testkørsel.
- **Det midlertidige Python-miljø forsvandt ved en genstart.** Det lå i en midlertidig mappe. Det ligger nu på en kort, fast sti.
- **En ustabil test kom med i et commit.** Kommandokæden committede, selvom en tidsfølsom test fejlede, fordi serverens opstartstid talte med i tidsgrænsen. Testen varmer nu serveren op først.
- **To af de 40 spørgsmål havde ikke ét rigtigt svar.** I begge stod to kandidater lige. Et automatisk tjek fandt dem, før de kunne give forkerte fejl i målingen.

- **Databasen kom ikke igen, da Docker genstartede.** Docker Desktop genstartede midt i en testkørsel. Serveren og siden startede igen af sig selv, men databasen manglede `restart: unless-stopped`. Nu kommer alle tre igen.
- **Et eksempel på læringssiden var for tungt.** Opslaget, der finder en ordre med forkert `TOTBEL`, gennemgik alle ordrelinjer og ramte serverens tidsgrænse på en travl computer. Nu ser det kun på de nyeste ordrer.
- **Bedømmelsen var for streng på to spørgsmål.** q15 og q25 krævede en bestemt ordlyd, så rigtige svar talte som forkerte. Det sås først ved gennemlæsning. Spørgsmålene burde have sagt, hvilken form svaret skulle have.
- **Tre målinger skrev til samme fil.** Filnavnet var kun tidspunktet i sekunder, så tre modeller, der blev prøvet samtidig, blev blandet sammen. Nu står modellen i navnet, og en fil kan ikke overskrives.

## Kendte begrænsninger

- Læringssiden har ikke noget login. Alle, der kan åbne den, kan vælge enhver rolle. Derfor lytter den kun på `127.0.0.1` og må ikke lægges på nettet.
- Chatten bruger en lille, billig model og kan svare forkert. Tallene kommer fra serveren, men modellen kan misforstå spørgsmålet.

- Evalueringen er kørt én gang med én lille model. En større model eller en ny kørsel kan give andre tal.
- Designet med ren SQL har ikke adgang til `explain_business_rule`. Målingen viser derfor værdien af regler og semantisk lag samlet, ikke af hver del for sig.
- 40 spørgsmål giver stor usikkerhed: ved 50 % rigtige går 95 %-intervallet fra 35 % til 65 %. Små forskelle mellem designs siger derfor ikke noget.
- Spørgsmål og facit er skrevet af samme forfatter som det semantiske lag. Det kan favorisere `query_entity`. Omvendt kan mindst to spørgsmål (q24 om `TOTBEL` og q33 om betalingstid) ikke besvares direkte med `query_entity`.
- HTTP-svar er altid JSON, aldrig SSE. Serveren har ingen fremskridtsbeskeder eller forespørgsler til klienten, så det er tilladt, men lange forespørgsler giver ingen mellemliggende besked.
- Sessioner ligger i hukommelsen i én proces. Flere serverinstanser bag en load balancer kræver sticky sessions, eller at klienterne bruger den moderne, tilstandsløse protokol.
- Keycloak kører i udviklingstilstand uden TLS. Remote connectoren i Claude er ikke testet, fordi den kræver en offentlig HTTPS-adresse.
- SQL-vagten er en positivliste over funktioner. En legitim analyse, der bruger en funktion uden for listen, bliver afvist og skal skrives om, eller listen skal udvides.
- `run_sql` kan ikke læse `SELECT *` fra `ORD_HDR`, fordi bemærkningsfeltet er fritekst. Kolonnerne skal skrives ud.
- Revisionsloggen gemmer argumenterne uændret. En finance-bruger, der slår et CPR-nummer op, efterlader det i loggen. Det er bevidst, for loggen er et sikkerhedsspor, men loggen skal derfor beskyttes som persondata.
- Opsætningen til Claude Desktop er afprøvet med SDK'et som klient, ikke i selve programmet. Der er endnu ingen GIF.
- `explain_business_rule` rangerer afsnit efter ordoverlap. Det er forudsigeligt og hurtigt, men forstår ikke omskrivninger, der ikke står i synonymlisten.
