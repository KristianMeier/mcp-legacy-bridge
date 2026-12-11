# Ét Dockerfile, to images:
#   server  MCP-serveren, der taler med databasen
#   web     læringssiden, der taler med MCP-serveren
# docker-compose.yml vælger med "target".

# --- Fælles: installér præcis de pakker, der står i uv.lock -------------------
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS deps
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Kun disse to filer først. Så genbruges laget, når kun koden er ændret.
COPY pyproject.toml uv.lock ./

FROM deps AS server-deps
RUN uv sync --frozen --no-dev --no-install-project

FROM deps AS web-deps
RUN uv sync --frozen --no-dev --no-install-project --group web

# --- Fælles: et lille image uden uv, hvor programmet ikke kører som root ------
FROM python:3.12-slim-bookworm AS base
WORKDIR /app
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
# Mapperne findes på forhånd, så Docker-volumes arver den rigtige ejer.
RUN useradd --uid 10001 --no-create-home app \
 && mkdir -p /data/server-keys /data/web-keys /data/audit \
 && chown -R app:app /data
USER app

# --- MCP-serveren -------------------------------------------------------------
FROM base AS server
COPY --from=server-deps /app/.venv /app/.venv
COPY docs ./docs
COPY mcp_legacy ./mcp_legacy
EXPOSE 8765
CMD ["python", "-m", "mcp_legacy", "http"]

# --- Læringssiden ---------------------------------------------------------------
FROM base AS web
COPY --from=web-deps /app/.venv /app/.venv
COPY web ./web
EXPOSE 8080
CMD ["uvicorn", "web.app:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "warning"]
