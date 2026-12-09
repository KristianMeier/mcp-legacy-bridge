"""Revisionslog: hvem kaldte hvad, med hvilken SQL, og hvor mange rækker.

Én JSON-linje pr. værktøjskald, også for afviste og fejlede kald. Loggen
skrives kun lokalt (append-only fil) og indeholder aldrig resultatdata, kun
metadata om kaldet.
"""

from __future__ import annotations

import json
import os
import threading
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp_legacy.protocol.lifecycle import RequestContext

MAX_ARG_CHARS = 2000


class AuditLog:
    def __init__(self, path: str | os.PathLike[str] | None, keep_in_memory: int = 1000) -> None:
        self.path = Path(path) if path else None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.recent: deque[dict[str, Any]] = deque(maxlen=keep_in_memory)

    def record(
        self,
        *,
        ctx: RequestContext,
        tool: str,
        arguments: dict[str, Any],
        outcome: str,
        sql: str | None = None,
        row_count: int | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]:
        args_json = json.dumps(arguments, ensure_ascii=False, default=str)
        if len(args_json) > MAX_ARG_CHARS:
            args_json = args_json[:MAX_ARG_CHARS] + "...(afkortet)"
        client = ctx.client_info or {}
        entry = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "subject": ctx.principal.subject,
            "role": ctx.principal.role.name,
            "transport": ctx.transport,
            "protocol_version": ctx.protocol_version,
            # Selvrapporteret af klienten, kun til fejlsøgning.
            "client": f"{client.get('name', '?')}/{client.get('version', '?')}",
            "tool": tool,
            "arguments": args_json,
            "outcome": outcome,
            "sql": sql,
            "row_count": row_count,
            "error": error,
            "duration_ms": duration_ms,
        }
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            self.recent.append(entry)
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        return entry
