# Handover

Skrevet 12. december 2026, da projektet blev sat på pause. Her står, hvor langt det er, hvordan du starter igen, og hvad de næste trin er. Alt om selve projektet står i [README.md](README.md).

## Hvor langt er vi?

Alle seks faser er bygget. Læringssiden, serveren og databasen kører i Docker. Målingen er kørt: AI'en svarede rigtigt på 38 af 40 spørgsmål med alle værktøjer og på 31 af 40 med ren SQL.

Der mangler kun en GIF for at opfylde projektbeskrivelsen. Resten af listen nedenfor er forbedringer.

## Sådan starter du igen

Du skal bruge Git og Docker Desktop. Start Docker Desktop først.

1. Hent projektet, og lav din egen `.env`:

   ```powershell
   git clone https://github.com/KristianMeier/mcp-legacy-bridge.git
   cd mcp-legacy-bridge
   Copy-Item .env.example .env
   ```

2. Åbn `.env`, og skriv din nøgle fra [OpenRouter](https://openrouter.ai/keys) ved `OPENROUTER_API_KEY=`. Skift også adgangskoderne. Uden nøglen virker alt undtagen chatten og målingen. Læg aldrig `.env` på GitHub.

3. Start det hele. Det tager nogle minutter første gang:

   ```powershell
   docker compose up -d --build
   ```

4. Åbn http://localhost:8088.

Databasen bygges forfra med præcis de samme data hver gang. Derfor er der ingen database at tage backup af.

## Næste trin

### 1. Prøv serveren i Claude Desktop, og optag en GIF

Det eneste, der mangler fra projektbeskrivelsen. Opsætningen er afprøvet med det officielle MCP-SDK, men ikke i selve Claude Desktop.

1. Start projektet i Docker.
2. Åbn **Indstillinger → Udvikler → Rediger konfiguration** i Claude Desktop, og indsæt Docker-opsætningen fra [README](README.md#quickstart-til-udvikling).
3. Luk Claude Desktop helt, og åbn det igen.
4. Spørg: "Brug ordre2004. Hvor mange ordrer er åbne lige nu?" Det rigtige svar er 335.
5. Optag 10-20 sekunder med **Win + Shift + R**, lav videoen til en GIF, og gem den som `docs/demo.gif`.
6. Sæt GIF'en øverst i README, og ret punktet om Claude Desktop under "Kendte begrænsninger".

### 2. Find de to ustabile tests

Da Docker var bygget op fra nul, fejlede 2 tests i første kørsel. I næste kørsel bestod alle 327. Navnene på de to blev ikke gemt. Computeren var travl, så tidsgrænser er et godt gæt, men det er ikke undersøgt.

```powershell
uv run --group web --group eval pytest -rf --tb=short
```

Kør testene et par gange, og notér navnene, hvis noget fejler. En kørsel tager cirka 5 minutter.

### 3. Kør testene af login med Keycloak

De 4 tests bestod tidligere, men er ikke kørt, siden Docker blev bygget op igen. De springes over, når Keycloak ikke kører.

```powershell
docker compose --profile auth up -d keycloak
uv run pytest tests/test_oauth_keycloak.py
```

### 4. Gør målingen mere sikker

- Kør hvert spørgsmål flere gange med `--repeat 3`. Det koster cirka 0,50 dollars med Claude Haiku 5.5.
- Skriv i spørgsmål q15 og q25, hvilken form svaret skal have. Rigtige svar blev talt som forkerte på grund af ordlyden.
- Tilføj et fjerde design: ren SQL sammen med `explain_business_rule`. Så kan man se, om det er reglerne eller det semantiske lag, der hjælper mest.

### 5. Giv `query_entity` de beregninger, den mangler

To spørgsmål kan ikke besvares med værktøjet alene: ordrer med forkert `TOTBEL` (q24) og den gennemsnitlige betalingstid (q33). Det kan løses med to beregnede felter i [semantic_layer.yaml](mcp_legacy/db/semantic_layer.yaml).

## Beslutninger at kende

- **Postgres og ikke SQLite.** SQLite blev foreslået, så data kunne ligge i repoet. Det er ikke nødvendigt, for data bygges fra [generate.py](legacy_db/generate.py). SQLite har heller ikke databasebrugere, og projektbeskrivelsen kræver en bruger, der kun kan læse. Et skifte betyder, at SQL-vagten, det semantiske lag, testene og facit skal laves om.
- **Protokollen er skrevet i hånden.** Det officielle SDK må kun bruges som testklient.
- **Kun syntetiske data.** Ingen rigtige personoplysninger må komme ind i projektet.
- **Læringssiden har ikke login.** Den må kun køre på din egen computer.

## Det ligger ikke på GitHub

- `.env` med nøglen til OpenRouter og adgangskoderne
- revisionsloggen og API-nøglerne, som Docker laver igen ved næste start
- den oprindelige projektbeskrivelse (`05-mcp-server-legacy-db.md`)
