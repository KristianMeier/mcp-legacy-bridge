"""Kommandolinje: ``python -m mcp_legacy stdio``, ``http`` eller ``check``.

``check`` validerer det semantiske lag mod databasen og afslutter med kode 1 ved fejl.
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
    parser.add_argument("transport", nargs="?", choices=["stdio", "http", "check"], default="stdio")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    from mcp_legacy.app import build_app
    from mcp_legacy.config import Settings

    settings = Settings.from_env()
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
