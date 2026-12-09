"""MCP Inspector (CLI-tilstand) mod serveren over stdio.

Kører kun med ``RUN_INSPECTOR=1``, fordi den henter Inspector via npx.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from tests.helpers import ROOT

INSPECTOR = "@modelcontextprotocol/inspector@2.18.0"

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_INSPECTOR") != "1" or shutil.which("npx") is None,
    reason="sæt RUN_INSPECTOR=1 og installer Node.js for at køre Inspector-testen",
)


def run_inspector(*method_args: str) -> dict:
    cmd = [
        shutil.which("npx") or "npx", "-y", INSPECTOR, "--cli", "--cwd", str(ROOT),
        "-e", "MCP_LEGACY_DEBUG_TOOLS=1", "-e", "MCP_LEGACY_AUDIT_LOG=", "-e", "MCP_LEGACY_ROLE=analyst",
        sys.executable, "-m", "mcp_legacy", "stdio", "--log-level", "WARNING", *method_args,
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=180, check=True)
    return json.loads(out.stdout)


def test_inspector_lists_and_calls_tools():
    tools = run_inspector("--method", "tools/list")
    assert "echo" in [t["name"] for t in tools["tools"]]
    result = run_inspector("--method", "tools/call", "--tool-name", "echo", "--tool-arg", "message=inspector")
    assert result["isError"] is False
    assert result["structuredContent"]["message"] == "inspector"
