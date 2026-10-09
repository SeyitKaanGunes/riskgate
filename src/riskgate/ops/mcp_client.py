"""A small synchronous MCP client: ``initialize`` then ``tools/call`` over Streamable HTTP with Bearer auth.

It speaks the 2025-11-25 protocol (what GitLab's MCP clients use), accepts JSON and SSE responses, and works
with stateless servers (no session id) as well as stateful ones.
"""

from __future__ import annotations

import itertools
import json
import logging
from typing import Any

import httpx

from riskgate import __version__

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-11-25"
CLIENT_INFO = {"name": "riskgate", "version": __version__}


class McpClientError(RuntimeError):
    """The MCP call failed: transport, HTTP status, JSON-RPC error, or a tool result marked as an error."""


def endpoint_url(url: str) -> str:
    """Accept a server base URL or its ``/mcp`` endpoint; return the endpoint."""
    url = url.strip().rstrip("/")
    return url if url.endswith("/mcp") else f"{url}/mcp"


def _sse_messages(text: str) -> list[dict[str, Any]]:
    """JSON-RPC messages from an SSE body (``data:`` lines, events separated by blank lines)."""
    messages: list[dict[str, Any]] = []
    data: list[str] = []
    for line in [*text.splitlines(), ""]:
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            payload = json.loads("\n".join(data))
            if isinstance(payload, dict):
                messages.append(payload)
            data = []
    return messages


class _Session:
    def __init__(self, http: httpx.Client, endpoint: str, token: str | None, timeout: float) -> None:
        self._http = http
        self._endpoint = endpoint
        self._timeout = timeout
        self._ids = itertools.count(1)
        self._headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    def initialize(self) -> None:
        result = self.request(
            "initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}
        )
        self._headers["MCP-Protocol-Version"] = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = next(self._ids)
        response = self._post({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        if response is None:
            raise McpClientError(f"{method}: the server sent no response body")
        if method == "initialize" and (session := response.headers.get("mcp-session-id")):
            self._headers["Mcp-Session-Id"] = session
        message = self._find_response(response, request_id, method)
        if "error" in message:
            error = message["error"] or {}
            raise McpClientError(f"{method} failed: {error.get('message', error)} (code {error.get('code')})")
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpClientError(f"{method}: the response has no result object")
        return result

    def close(self) -> None:
        """End a stateful session; stateless servers have none."""
        if "Mcp-Session-Id" in self._headers:
            try:
                self._http.delete(self._endpoint, headers=self._headers, timeout=self._timeout)
            except httpx.HTTPError as exc:
                log.debug("closing the MCP session failed: %s", exc)

    def _post(self, message: dict[str, Any]) -> httpx.Response | None:
        method = message["method"]
        try:
            response = self._http.post(
                self._endpoint, json=message, headers=self._headers, timeout=self._timeout
            )
        except httpx.HTTPError as exc:
            raise McpClientError(f"{method}: cannot reach {self._endpoint}: {exc}") from exc
        if response.status_code in (401, 403):
            raise McpClientError(
                f"{method}: HTTP {response.status_code} from {self._endpoint}: the bearer token was rejected"
            )
        if response.status_code >= 400:
            raise McpClientError(
                f"{method}: HTTP {response.status_code} from {self._endpoint}: {response.text[:200]}"
            )
        return None if response.status_code == 202 or not response.content else response

    @staticmethod
    def _find_response(response: httpx.Response, request_id: int, method: str) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "")
        try:
            if content_type.startswith("text/event-stream"):
                messages = _sse_messages(response.text)
            else:
                body = response.json()
                messages = body if isinstance(body, list) else [body]
        except ValueError as exc:
            raise McpClientError(f"{method}: the response is not valid JSON: {exc}") from exc
        for message in messages:
            if isinstance(message, dict) and message.get("id") == request_id:
                return message
        raise McpClientError(f"{method}: no JSON-RPC response with id {request_id}")


def _tool_payload(tool: str, result: dict[str, Any]) -> dict[str, Any]:
    texts = [block.get("text", "") for block in result.get("content") or [] if block.get("type") == "text"]
    if result.get("isError"):
        raise McpClientError(f"tool {tool} failed: {' '.join(texts) or 'no details'}")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    if texts:
        try:
            parsed = json.loads(texts[0])
        except ValueError:
            parsed = None
        return parsed if isinstance(parsed, dict) else {"text": "\n".join(texts)}
    return {}


def call_tool(
    url: str,
    token: str | None,
    tool: str,
    args: dict[str, Any],
    timeout: float = 30,
    *,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Call one MCP tool and return its structured result (or its JSON text content as a dict).

    ``url`` is the server base URL or its ``/mcp`` endpoint. ``client`` lets callers reuse or inject an
    ``httpx.Client``. Raises :class:`McpClientError` on any failure, including a tool error result.
    """
    http = client or httpx.Client(timeout=timeout)
    try:
        session = _Session(http, endpoint_url(url), token, timeout)
        session.initialize()
        try:
            result = session.request("tools/call", {"name": tool, "arguments": args})
        finally:
            session.close()
    finally:
        if client is None:
            http.close()
    return _tool_payload(tool, result)
