"""JSON-RPC 2.0: beskeder, fejlkoder, parsing og batch.

Implementeret fra bunden efter https://www.jsonrpc.org/specification med de
skærpelser, MCP lægger ovenpå (basic/index i 2026-07-28):

    "Requests MUST include a string or integer ID."
    "Unlike base JSON-RPC, the ID MUST NOT be null."
    "Notifications MUST NOT include an ID."
    "Error codes MUST be integers."

Fejlsvar på beskeder, hvis id ikke kunne læses, sendes uden ``id``. JSON-RPC
2.0 bruger ``"id": null`` her, men MCP-skemaet (schema.ts, 2026-07-28) har
``JSONRPCErrorResponse.id?: RequestId`` hvor ``RequestId = string | number``,
så ``null`` er ikke en gyldig værdi i MCP. Vi følger MCP.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

JSONRPC_VERSION = "2.0"

# Standardkoder fra JSON-RPC 2.0
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# MCP-specifikke koder. schema.ts (2026-07-28):
#   "-32020 to -32099: reserved for error codes defined by the MCP specification."
HEADER_MISMATCH = -32020
MISSING_REQUIRED_CLIENT_CAPABILITY = -32021
UNSUPPORTED_PROTOCOL_VERSION = -32022

RequestId = str | int


class JsonRpcError(Exception):
    """En fejl, der skal sendes til klienten som et JSON-RPC-fejlobjekt.

    ``http_status`` bruges kun af HTTP-transporten. Specifikationen kræver
    f.eks. 400 for versions- og headerfejl og 404 for ukendte metoder.
    """

    def __init__(
        self,
        code: int,
        message: str,
        data: Any = None,
        *,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.http_status = http_status

    def to_error_object(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


@dataclass(frozen=True, slots=True)
class Request:
    id: RequestId
    method: str
    params: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Notification:
    method: str
    params: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Response:
    """Et svar fra klienten. Serveren sender aldrig selv forespørgsler, så
    svar ignoreres, men de skal kunne parses uden fejl."""

    id: RequestId | None
    result: Any = None
    error: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class InvalidMessage:
    """En besked, der ikke er gyldig JSON-RPC. ``id`` er sat, hvis det kunne læses."""

    id: RequestId | None
    error: JsonRpcError


Message = Request | Notification | Response | InvalidMessage


@dataclass(slots=True)
class Batch:
    messages: list[Message] = field(default_factory=list)


def _is_valid_id(value: Any) -> bool:
    # bool er en underklasse af int i Python, men true/false er ikke gyldige id'er.
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def parse_message(obj: Any) -> Message:
    """Validér ét allerede JSON-dekodet objekt og lav det om til en besked."""
    if not isinstance(obj, dict):
        return InvalidMessage(None, JsonRpcError(INVALID_REQUEST, "Invalid Request: message must be an object"))

    raw_id = obj.get("id")
    known_id = raw_id if _is_valid_id(raw_id) else None

    if obj.get("jsonrpc") != JSONRPC_VERSION:
        return InvalidMessage(known_id, JsonRpcError(INVALID_REQUEST, 'Invalid Request: jsonrpc must be "2.0"'))

    if "method" in obj:
        method = obj["method"]
        if not isinstance(method, str) or not method:
            return InvalidMessage(known_id, JsonRpcError(INVALID_REQUEST, "Invalid Request: method must be a string"))
        params = obj.get("params")
        if "params" in obj and not isinstance(params, (dict, list)):
            return InvalidMessage(known_id, JsonRpcError(INVALID_REQUEST, "Invalid Request: params must be an object"))

        if "id" not in obj:
            # Notifikationer får aldrig svar, heller ikke fejlsvar.
            return Notification(method, params if isinstance(params, dict) else None)
        if raw_id is None:
            return InvalidMessage(None, JsonRpcError(INVALID_REQUEST, "Invalid Request: id must not be null"))
        if not _is_valid_id(raw_id):
            return InvalidMessage(None, JsonRpcError(INVALID_REQUEST, "Invalid Request: id must be a string or integer"))
        if isinstance(params, list):
            # JSON-RPC tillader positionelle parametre, men alle MCP-metoder bruger et objekt.
            return InvalidMessage(raw_id, JsonRpcError(INVALID_PARAMS, "Invalid params: params must be an object"))
        return Request(raw_id, method, params)

    if "result" in obj or "error" in obj:
        return Response(known_id, obj.get("result"), obj.get("error"))

    return InvalidMessage(known_id, JsonRpcError(INVALID_REQUEST, "Invalid Request: missing method"))


def decode(raw: str | bytes) -> Message | Batch:
    """Dekodér en rå besked. Kaster ``JsonRpcError(PARSE_ERROR)`` ved ugyldig JSON."""
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise JsonRpcError(PARSE_ERROR, "Parse error") from exc

    if isinstance(obj, list):
        if not obj:
            # JSON-RPC 2.0: "an empty Array ... The Server should respond with
            # a single Response object" med Invalid Request.
            raise JsonRpcError(INVALID_REQUEST, "Invalid Request: empty batch")
        return Batch([parse_message(item) for item in obj])
    return parse_message(obj)


def result_response(request_id: RequestId, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


def error_response(request_id: RequestId | None, error: JsonRpcError) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION}
    if request_id is not None:
        msg["id"] = request_id
    msg["error"] = error.to_error_object()
    return msg


def notification(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def encode(message: dict[str, Any] | list[dict[str, Any]]) -> str:
    """Kompakt JSON uden linjeskift. Linjeskift i strenge escapes af json.dumps,
    så resultatet kan sendes som én linje på stdio."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))
