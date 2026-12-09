"""stdio-transport: én JSON-RPC-besked pr. linje på stdin og stdout.

basic/transports/stdio (2026-07-28):
    "Messages are delimited by newlines, and MUST NOT contain embedded newlines."
    "The server MUST NOT write anything to its stdout that is not a valid MCP message."
    "The server MAY write UTF-8 strings to stderr for any logging purposes."
    "Servers SHOULD exit promptly when their standard input is closed or reads
    return end-of-file."

stdin læses i en tråd. asyncio kan ikke læse anonyme pipes på Windows
(ProactorEventLoop kræver overlapped I/O), så en læsetråd er den
platformuafhængige løsning. Forespørgsler køres som selvstændige opgaver, så
``notifications/cancelled`` kan afbryde dem.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from typing import Any, BinaryIO

from mcp_legacy.protocol.dispatcher import Dispatcher
from mcp_legacy.protocol.jsonrpc import (
    Batch,
    JsonRpcError,
    Notification,
    Request,
    decode,
    encode,
    error_response,
)
from mcp_legacy.protocol.lifecycle import ConnectionState
from mcp_legacy.security.roles import Principal

log = logging.getLogger(__name__)

SHUTDOWN_GRACE_SECONDS = 2.0


class StdioTransport:
    def __init__(
        self,
        dispatcher: Dispatcher,
        principal: Principal,
        stdin: BinaryIO | None = None,
        stdout: BinaryIO | None = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.principal = principal
        self.stdin = stdin or sys.stdin.buffer
        # Binær stdout: ingen \n -> \r\n-oversættelse på Windows.
        self.stdout = stdout or sys.stdout.buffer
        self.conn = ConnectionState(transport="stdio")
        self.inflight: dict[Any, asyncio.Task[None]] = {}

    def _write(self, message: dict[str, Any] | list[dict[str, Any]]) -> None:
        data = encode(message).encode("utf-8") + b"\n"
        self.stdout.write(data)
        self.stdout.flush()

    def _start_reader(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[bytes | None]) -> None:
        def reader() -> None:
            try:
                for line in iter(self.stdin.readline, b""):
                    loop.call_soon_threadsafe(queue.put_nowait, line)
            except (OSError, ValueError):
                log.debug("stdin lukket")
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=reader, name="stdin-reader", daemon=True).start()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._start_reader(loop, queue)
        log.info("stdio-transport klar (rolle: %s)", self.principal.role.name)

        while True:
            line = await queue.get()
            if line is None:
                break
            line = line.strip()
            if not line:
                continue
            await self._on_line(line)

        await self._shutdown()

    async def _on_line(self, line: bytes) -> None:
        try:
            message = decode(line)
        except JsonRpcError as exc:
            self._write(error_response(None, exc))
            return

        if isinstance(message, Notification) and message.method == "notifications/cancelled":
            self._cancel(message)
            return

        if isinstance(message, Request) and message.method == "initialize":
            # Køres med det samme og i rækkefølge, så forespørgsler sendt lige
            # efter initialize ser den forhandlede version.
            # 2025-11-25 cancellation: "The client MUST NOT attempt to cancel its initialize request."
            reply = await self.dispatcher.handle(message, self.conn, self.principal)
            if reply is not None:
                self._write(reply)
            return

        if isinstance(message, (Request, Batch)):
            key = message.id if isinstance(message, Request) else object()
            task = asyncio.create_task(self._process(message, key))
            self.inflight[key] = task
            return

        reply = await self.dispatcher.handle(message, self.conn, self.principal)
        if reply is not None:
            self._write(reply)

    async def _process(self, message: Request | Batch, key: Any) -> None:
        try:
            reply = await self.dispatcher.handle(message, self.conn, self.principal)
            if reply is not None:
                self._write(reply)
        except asyncio.CancelledError:
            # cancellation (2026-07-28): serveren "MUST NOT send further messages for that request".
            log.info("Forespørgsel %r blev annulleret", key)
        finally:
            self.inflight.pop(key, None)

    def _cancel(self, note: Notification) -> None:
        request_id = (note.params or {}).get("requestId")
        task = self.inflight.get(request_id)
        if task is not None:
            task.cancel()
        # Ukendte eller færdige id'er ignoreres: "MAY ignore" (cancellation).

    async def _shutdown(self) -> None:
        if self.inflight:
            tasks = list(self.inflight.values())
            _, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_GRACE_SECONDS)
            for task in pending:
                task.cancel()
        log.info("stdin lukket, serveren stopper")
