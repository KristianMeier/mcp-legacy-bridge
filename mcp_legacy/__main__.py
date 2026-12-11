"""Kommandolinje: ``python -m mcp_legacy stdio``, ``http``, ``check`` eller ``new-key``.

``demo-keys`` laver én nøgle pr. rolle til læringssiden i Docker og gør intet,
hvis de allerede findes. ``check`` validerer det semantiske lag mod databasen og afslutter med kode 1 ved fejl.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys


def _configure_logging(level: str) -> None:
    # Al logning går til stderr. stdout er forbeholdt MCP-beskeder på stdio.
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mcp-legacy", description=__doc__)
    parser.add_argument("transport", nargs="?", choices=["stdio", "http", "check", "new-key", "demo-keys"], default="stdio")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--subject", help="new-key: hvem nøglen tilhører")
    parser.add_argument("--role", help="new-key: support, finance eller analyst")
    parser.add_argument("--out", help="demo-keys: fil, som nøglerne skrives til")
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    from mcp_legacy.app import build_app
    from mcp_legacy.config import Settings

    settings = Settings.from_env()
    if args.transport == "new-key":
        from pathlib import Path

        from mcp_legacy.security.auth import create_api_key

        if not args.subject or not args.role:
            parser.error("new-key kræver --subject og --role")
        key = create_api_key(Path(settings.api_keys_file), args.subject, args.role)
        print(f"Ny API-nøgle til {args.subject} ({args.role}). Den vises kun denne ene gang:", file=sys.stderr)
        print(key)
        return
    if args.transport == "demo-keys":
        from pathlib import Path

        from mcp_legacy.security.auth import ensure_demo_keys

        if not args.out:
            parser.error("demo-keys kræver --out")
        created = ensure_demo_keys(Path(settings.api_keys_file), Path(args.out))
        print("Demonøgler er oprettet." if created else "Demonøglerne findes allerede.", file=sys.stderr)
        return
    if args.host:
        settings.http_host = args.host
    if args.port:
        settings.http_port = args.port
    app = build_app(settings)

    if args.transport == "check":
        from mcp_legacy.db.introspect import validate_layer

        async def _check() -> list[str]:
            try:
                return await validate_layer(app.layer, app.db)
            finally:
                await app.db.close()

        problems = asyncio.run(_check())
        for p in problems:
            print(f"FEJL: {p}", file=sys.stderr)
        print("Det semantiske lag passer til databasen." if not problems else f"{len(problems)} problem(er).", file=sys.stderr)
        sys.exit(1 if problems else 0)
    elif args.transport == "stdio":
        from mcp_legacy.protocol.transport_stdio import StdioTransport
        from mcp_legacy.security.roles import Principal

        asyncio.run(StdioTransport(app.dispatcher, Principal.from_env()).run())
    else:
        from mcp_legacy.protocol.transport_http import serve

        serve(app)


if __name__ == "__main__":
    main()
