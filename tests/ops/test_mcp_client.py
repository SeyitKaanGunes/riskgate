from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx

from riskgate.ops.mcp_client import PROTOCOL_VERSION, McpClientError, call_tool, endpoint_url

from .helpers import OPERATOR_KEY, OPS_URL, READER_KEY


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://ops.run.app", "https://ops.run.app/mcp"),
        ("https://ops.run.app/", "https://ops.run.app/mcp"),
        ("https://ops.run.app/mcp", "https://ops.run.app/mcp"),
        (" https://ops.run.app/mcp/ ", "https://ops.run.app/mcp"),
    ],
)
def test_endpoint_url(url: str, expected: str) -> None:
    assert endpoint_url(url) == expected


# --------------------------------------------------------------------------- against the real server app


def test_call_tool_against_the_in_process_server(mcp_client: httpx.Client) -> None:
    traffic = call_tool(OPS_URL, READER_KEY, "get_traffic", {"environment": "production"}, client=mcp_client)
    assert traffic["service"] == "riskgate-ledger"
    revisions = call_tool(
        f"{OPS_URL}/mcp", READER_KEY, "list_revisions", {"environment": "production"}, client=mcp_client
    )
    assert len(revisions["result"]) == 2


def test_tool_errors_and_rejected_tokens_raise(mcp_client: httpx.Client) -> None:
    with pytest.raises(McpClientError, match="tool rollback failed: .*operator scope"):
        call_tool(OPS_URL, READER_KEY, "rollback", {"environment": "production"}, client=mcp_client)
    with pytest.raises(McpClientError, match="initialize: HTTP 401 .*bearer token was rejected"):
        call_tool(OPS_URL, "x" * 40, "get_traffic", {"environment": "production"}, client=mcp_client)
    with pytest.raises(McpClientError, match="HTTP 401"):
        call_tool(OPS_URL, None, "get_traffic", {"environment": "production"}, client=mcp_client)
    assert call_tool(OPS_URL, OPERATOR_KEY, "rollback", {"environment": "production"}, client=mcp_client)[
        "by"
    ]


# --------------------------------------------------------------------------- protocol details with a scripted server


def sse(*messages: dict[str, Any]) -> str:
    return "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in messages)


class ScriptedServer:
    """A stateful MCP server double that answers over SSE and records what the client sent."""

    def __init__(
        self, tool_result: dict[str, Any] | None = None, error: dict[str, Any] | None = None
    ) -> None:
        self.tool_result = tool_result or {"content": [], "structuredContent": {"ok": True}, "isError": False}
        self.error = error
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(200)
        message = json.loads(request.content)
        method = message["method"]
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "serverInfo": {"name": "x", "version": "1"},
            }
            return self._sse(
                {"jsonrpc": "2.0", "id": message["id"], "result": result}, headers={"mcp-session-id": "s-1"}
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        notification = {
            "jsonrpc": "2.0",
            "method": "notifications/message",
            "params": {"level": "info", "data": "hi"},
        }
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        reply |= {"error": self.error} if self.error else {"result": self.tool_result}
        return self._sse(notification, reply)

    @staticmethod
    def _sse(*messages: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.Response(
            200, text=sse(*messages), headers={"content-type": "text/event-stream", **(headers or {})}
        )


def scripted(server: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(server))


def test_sse_responses_sessions_and_negotiated_version() -> None:
    server = ScriptedServer()
    with scripted(server) as client:
        assert call_tool("https://ops.example", "tok", "explain_policy", {}, client=client) == {"ok": True}
    initialize, initialized, tool_call, delete = server.requests
    assert json.loads(initialize.content)["params"]["protocolVersion"] == PROTOCOL_VERSION
    assert initialize.headers["authorization"] == "Bearer tok"
    assert "mcp-session-id" not in initialize.headers
    for request in (initialized, tool_call, delete):
        assert request.headers["mcp-session-id"] == "s-1"
        assert request.headers["mcp-protocol-version"] == "2025-06-18"
    assert json.loads(tool_call.content)["params"] == {"name": "explain_policy", "arguments": {}}
    assert delete.method == "DELETE"
    assert str(delete.url) == "https://ops.example/mcp"


def test_json_rpc_errors_raise() -> None:
    server = ScriptedServer(error={"code": -32602, "message": "Unknown tool: nope"})
    with (
        scripted(server) as client,
        pytest.raises(McpClientError, match="tools/call failed: Unknown tool: nope \\(code -32602\\)"),
    ):
        call_tool("https://ops.example", None, "nope", {}, client=client)
    assert "authorization" not in server.requests[0].headers
    assert server.requests[-1].method == "DELETE"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"content": [{"type": "text", "text": '{"a": 1}'}]}, {"a": 1}),
        ({"content": [{"type": "text", "text": "plain words"}]}, {"text": "plain words"}),
        ({"content": [{"type": "text", "text": "[1, 2]"}]}, {"text": "[1, 2]"}),
        ({"content": []}, {}),
    ],
)
def test_unstructured_results(result: dict[str, Any], expected: dict[str, Any]) -> None:
    with scripted(ScriptedServer(tool_result=result)) as client:
        assert call_tool("https://ops.example", "tok", "t", {}, client=client) == expected


def json_server(
    handler: Callable[[dict[str, Any]], httpx.Response],
) -> Callable[[httpx.Request], httpx.Response]:
    def serve(request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)
        if message["method"] == "initialize":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-11-25"}}
            )
        if message["method"] == "notifications/initialized":
            return httpx.Response(202)
        return handler(message)

    return serve


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(500, text="boom"), "tools/call: HTTP 500 from https://ops.example/mcp: boom"),
        (httpx.Response(403), "HTTP 403 .*rejected"),
        (
            httpx.Response(200, text="{not json", headers={"content-type": "application/json"}),
            "not valid JSON",
        ),
        (
            httpx.Response(200, json={"jsonrpc": "2.0", "id": 99, "result": {}}),
            "no JSON-RPC response with id 2",
        ),
        (httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": "x"}), "no result object"),
        (httpx.Response(202), "the server sent no response body"),
    ],
)
def test_bad_tool_call_responses(response: httpx.Response, message: str) -> None:
    with (
        scripted(json_server(lambda _message: response)) as client,
        pytest.raises(McpClientError, match=message),
    ):
        call_tool("https://ops.example", "tok", "t", {}, client=client)


def test_batched_json_response_is_accepted() -> None:
    def handler(message: dict[str, Any]) -> httpx.Response:
        result = {"structuredContent": {"v": 2}, "content": []}
        return httpx.Response(200, json=[{"jsonrpc": "2.0", "id": message["id"], "result": result}])

    with scripted(json_server(handler)) as client:
        assert call_tool("https://ops.example", "tok", "t", {}, client=client) == {"v": 2}


def test_unreachable_server() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with (
        scripted(refuse) as client,
        pytest.raises(McpClientError, match="initialize: cannot reach https://ops.example/mcp"),
    ):
        call_tool("https://ops.example", "tok", "t", {}, client=client)


def test_default_client_is_created_and_closed() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)
        if "id" not in message:
            return httpx.Response(202)
        result = (
            {"protocolVersion": "2025-11-25"}
            if message["method"] == "initialize"
            else {"structuredContent": {"ok": 1}}
        )
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    with respx.mock(assert_all_called=True) as router:
        route = router.post("https://ops.example/mcp").mock(side_effect=respond)
        assert call_tool("https://ops.example/", "tok", "t", {"x": 1}, timeout=5) == {"ok": 1}
    assert route.call_count == 3
