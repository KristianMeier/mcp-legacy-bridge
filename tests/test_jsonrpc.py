"""Enhedstests af JSON-RPC-laget."""

import pytest

from mcp_legacy.protocol import jsonrpc as j


def test_request_notification_response():
    assert j.decode('{"jsonrpc":"2.0","id":1,"method":"x","params":{}}') == j.Request(1, "x", {})
    assert j.decode('{"jsonrpc":"2.0","id":"a","method":"x"}') == j.Request("a", "x", None)
    assert j.decode('{"jsonrpc":"2.0","method":"n"}') == j.Notification("n", None)
    assert isinstance(j.decode('{"jsonrpc":"2.0","id":1,"result":{}}'), j.Response)


def test_parse_error():
    with pytest.raises(j.JsonRpcError) as exc:
        j.decode("{nope")
    assert exc.value.code == j.PARSE_ERROR


@pytest.mark.parametrize(
    "raw,code,has_id",
    [
        ('{"id":1,"method":"x"}', j.INVALID_REQUEST, True),  # mangler jsonrpc
        ('{"jsonrpc":"1.0","id":1,"method":"x"}', j.INVALID_REQUEST, True),
        ('{"jsonrpc":"2.0","id":null,"method":"x"}', j.INVALID_REQUEST, False),  # MCP: id MUST NOT be null
        ('{"jsonrpc":"2.0","id":true,"method":"x"}', j.INVALID_REQUEST, False),
        ('{"jsonrpc":"2.0","id":1.5,"method":"x"}', j.INVALID_REQUEST, False),
        ('{"jsonrpc":"2.0","id":1,"method":5}', j.INVALID_REQUEST, True),
        ('{"jsonrpc":"2.0","id":1,"method":"x","params":"s"}', j.INVALID_REQUEST, True),
        ('{"jsonrpc":"2.0","id":1,"method":"x","params":[1]}', j.INVALID_PARAMS, True),
        ('{"jsonrpc":"2.0","id":1}', j.INVALID_REQUEST, True),
        ("42", j.INVALID_REQUEST, False),
    ],
)
def test_invalid_messages(raw, code, has_id):
    msg = j.decode(raw)
    assert isinstance(msg, j.InvalidMessage)
    assert msg.error.code == code
    assert (msg.id is not None) == has_id


def test_batch():
    batch = j.decode('[{"jsonrpc":"2.0","id":1,"method":"a"},{"jsonrpc":"2.0","method":"b"},7]')
    assert isinstance(batch, j.Batch)
    assert [type(m).__name__ for m in batch.messages] == ["Request", "Notification", "InvalidMessage"]
    with pytest.raises(j.JsonRpcError) as exc:
        j.decode("[]")
    assert exc.value.code == j.INVALID_REQUEST


def test_error_response_without_id_omits_id():
    # MCP-skemaet tillader ikke id: null, så id udelades.
    resp = j.error_response(None, j.JsonRpcError(j.PARSE_ERROR, "Parse error"))
    assert resp == {"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}}


def test_encode_is_single_line():
    assert "\n" not in j.encode({"text": "linje1\nlinje2"})
