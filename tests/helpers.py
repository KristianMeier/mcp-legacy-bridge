"""Fælles testhjælpere: rå stdio-klient og validering mod de officielle skemaer."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = Path(__file__).resolve().parent / "spec"

MODERN = "2026-07-28"
LEGACY = "2025-11-25"


def server_env(role: str = "analyst", audit_log: str | None = None, **extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "MCP_LEGACY_ROLE": role,
            "MCP_LEGACY_DEBUG_TOOLS": "1",
            "MCP_LEGACY_AUDIT_LOG": audit_log or "",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    env.update(extra)
    return env


def modern_meta(version: str = MODERN, **extra: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "pytest-raw", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    meta.update(extra)
    return meta


def modern_request(id_: Any, method: str, params: dict[str, Any] | None = None, version: str = MODERN) -> dict[str, Any]:
    p = dict(params or {})
    p["_meta"] = modern_meta(version)
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": p}


class RawStdioServer:
    """Starter serveren som underproces og taler rå JSON-RPC-linjer med den."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "mcp_legacy", "stdio", "--log-level", "WARNING"],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env or server_env(),
        )
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._pump_thread = threading.Thread(target=self._pump, daemon=True)
        self._pump_thread.start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in iter(self.proc.stdout.readline, b""):
            self._lines.put(line)
        self._lines.put(None)

    def send_raw(self, data: bytes | str) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        assert self.proc.stdin is not None
        self.proc.stdin.write(data.rstrip(b"\n") + b"\n")
        self.proc.stdin.flush()

    def send(self, message: Any) -> None:
        self.send_raw(json.dumps(message, ensure_ascii=False))

    def recv(self, timeout: float = 10.0) -> Any:
        line = self._lines.get(timeout=timeout)
        if line is None:
            raise EOFError("serveren lukkede stdout")
        assert line.endswith(b"\n") and b"\n" not in line[:-1], "hver besked skal være præcis én linje"
        return json.loads(line)

    def expect_silence(self, timeout: float = 0.5) -> None:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            return
        raise AssertionError(f"forventede intet svar, fik {line!r}")

    def request(self, message: Any, timeout: float = 10.0) -> Any:
        self.send(message)
        return self.recv(timeout)

    def initialize(self, version: str = LEGACY) -> dict[str, Any]:
        reply = self.request(
            {
                "jsonrpc": "2.0",
                "id": "init",
                "method": "initialize",
                "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "pytest-raw", "version": "1.0"}},
            }
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return reply

    def close(self) -> int:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        try:
            code = self.proc.wait(timeout=10)
            self._pump_thread.join(timeout=5)
            return code
        finally:
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream is not None:
                    stream.close()

    def __enter__(self) -> RawStdioServer:
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.proc.poll() is None:
            self.close()


@cache
def _schema(version: str) -> dict[str, Any]:
    return json.loads((SPEC_DIR / f"schema-{version}.json").read_text(encoding="utf-8"))


def assert_valid(version: str, definition: str, instance: Any) -> None:
    """Validér mod en definition i den officielle schema.json for versionen."""
    schema = dict(_schema(version))
    schema["$ref"] = f"#/$defs/{definition}"
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path))
    if errors:
        details = "\n".join(f"- {'/'.join(map(str, e.absolute_path))}: {e.message}" for e in errors[:10])
        raise AssertionError(f"{definition} ({version}) er ikke gyldig:\n{details}\n{json.dumps(instance, ensure_ascii=False)[:2000]}")
