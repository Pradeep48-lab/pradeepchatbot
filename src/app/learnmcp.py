"""Microsoft Learn MCP client: official Microsoft documentation for the "General Azure guidance" section.

When our tickets and documents don't cover a question, the answer still gives general guidance. Without
this module that guidance comes from the model's memory. With it, the app first asks Microsoft's public
Learn MCP server (https://learn.microsoft.com/api/mcp, no sign-in needed) for the most relevant
documentation passages, and the model writes the general guidance from those, with links.

What is sent: only the search query, which is built from the question AFTER masking (emails, phone
numbers, Azure IDs and secrets are already labels). Nothing from our tickets is sent.

Protocol: MCP over Streamable HTTP (JSON-RPC 2.0). One search = initialize -> notifications/initialized
-> tools/call "microsoft_docs_search". The server may answer with JSON or with Server-Sent Events; both
are handled. Any failure or timeout returns [] so the chat carries on exactly as before (fail-open).

Settings (App Service):
  LEARN_MCP_MODE        fallback (default): only when search found no or weak matches (see LEARN_MCP_WHEN)
                        always: on every question; off: never
  LEARN_MCP_WHEN        retrieval confidence levels that count as "not covered" (default "none,low")
  LEARN_MCP_URL         default https://learn.microsoft.com/api/mcp
  LEARN_MCP_TIMEOUT     seconds for the whole search, default 8
  LEARN_MCP_MAX_DOCS    passages kept, default 3
  LEARN_MCP_MAX_CHARS   characters kept per passage, default 2500
"""
import json
import logging
import os
import threading
import time

import httpx

log = logging.getLogger("chatbot.learnmcp")

LEARN_MCP_MODE = os.environ.get("LEARN_MCP_MODE", "fallback").strip().lower()
LEARN_MCP_WHEN = {s.strip().lower() for s in os.environ.get("LEARN_MCP_WHEN", "none,low").split(",") if s.strip()}
LEARN_MCP_URL = os.environ.get("LEARN_MCP_URL", "https://learn.microsoft.com/api/mcp")
LEARN_MCP_TIMEOUT = float(os.environ.get("LEARN_MCP_TIMEOUT", "8"))
LEARN_MCP_MAX_DOCS = int(os.environ.get("LEARN_MCP_MAX_DOCS", "3"))
LEARN_MCP_MAX_CHARS = int(os.environ.get("LEARN_MCP_MAX_CHARS", "2500"))

PROTOCOL_VERSION = "2025-06-18"
SEARCH_TOOL = "microsoft_docs_search"
_ALLOWED_LINK_PREFIX = "https://learn.microsoft.com/"
_COOLDOWN_SECONDS = 300           # after a failure, skip Learn for 5 minutes instead of slowing every answer

_lock = threading.Lock()
_skip_until = 0.0


def should_use(confidence_level: str) -> bool:
    """True when this question should get Microsoft Learn passages."""
    if LEARN_MCP_MODE == "always":
        return True
    if LEARN_MCP_MODE != "fallback":
        return False
    return (confidence_level or "").lower() in LEARN_MCP_WHEN


class LearnMcpError(Exception):
    pass


class _Session:
    """A minimal MCP Streamable HTTP client session for one search."""

    def __init__(self, client: httpx.Client, url: str):
        self.client = client
        self.url = url
        self.session_id: str | None = None
        self.next_id = 1

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
            h["MCP-Protocol-Version"] = PROTOCOL_VERSION
        return h

    def request(self, method: str, params: dict) -> dict:
        msg_id = self.next_id
        self.next_id += 1
        body = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}
        r = self.client.post(self.url, headers=self._headers(), json=body)
        if r.status_code >= 400:
            raise LearnMcpError(f"{method}: HTTP {r.status_code}")
        if not self.session_id and r.headers.get("mcp-session-id"):
            self.session_id = r.headers["mcp-session-id"]
        message = _find_response(r, msg_id)
        if "error" in message:
            raise LearnMcpError(f"{method}: {str(message['error'])[:200]}")
        return message.get("result") or {}

    def notify(self, method: str) -> None:
        r = self.client.post(self.url, headers=self._headers(), json={"jsonrpc": "2.0", "method": method})
        if r.status_code >= 400:
            raise LearnMcpError(f"{method}: HTTP {r.status_code}")


def _find_response(r: httpx.Response, msg_id: int) -> dict:
    """The JSON-RPC response with our id, from a JSON body or a Server-Sent Events stream."""
    ctype = r.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        messages, data = [], []
        for line in r.text.splitlines() + [""]:
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line.strip() and data:
                try:
                    messages.append(json.loads("\n".join(data)))
                except json.JSONDecodeError:
                    pass
                data = []
    else:
        try:
            payload = r.json()
        except ValueError as e:
            raise LearnMcpError("response is not JSON") from e
        messages = payload if isinstance(payload, list) else [payload]
    for m in messages:
        if isinstance(m, dict) and m.get("id") == msg_id:
            return m
    raise LearnMcpError("no response for the request")


def _parse_results(result: dict) -> list[dict]:
    """Turn the tool result into [{title, url, content}], whatever exact shape the server uses."""
    items: list = []
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        for key in ("results", "chunks", "items"):
            if isinstance(structured.get(key), list):
                items = structured[key]
                break
    elif isinstance(structured, list):
        items = structured
    if not items:
        for block in result.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text") or ""
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                parsed = next((parsed[k] for k in ("results", "chunks", "items") if isinstance(parsed.get(k), list)), [parsed])
            if isinstance(parsed, list):
                items.extend(parsed)
            elif text.strip():
                items.append({"content": text})
    docs = []
    for it in items:
        if not isinstance(it, dict):
            continue
        content = str(it.get("content") or it.get("text") or it.get("snippet") or "").strip()
        if not content:
            continue
        url = str(it.get("contentUrl") or it.get("url") or it.get("link") or "").strip().replace('"', "")
        if not url.startswith(_ALLOWED_LINK_PREFIX):
            url = ""          # only real Microsoft Learn links are shown to engineers
        docs.append({"title": str(it.get("title") or "Microsoft Learn").strip()[:200],
                     "url": url[:500],
                     "content": content[:LEARN_MCP_MAX_CHARS]})
        if len(docs) >= LEARN_MCP_MAX_DOCS:
            break
    return docs


def search_learn(query: str, client: httpx.Client | None = None) -> list[dict]:
    """Microsoft Learn passages for the (already masked) query. [] on any problem."""
    global _skip_until
    query = (query or "").strip()[:500]
    if not query or LEARN_MCP_MODE == "off":
        return []
    if time.monotonic() < _skip_until:
        return []
    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=httpx.Timeout(LEARN_MCP_TIMEOUT, connect=min(4.0, LEARN_MCP_TIMEOUT)))
    started = time.monotonic()
    try:
        session = _Session(client, LEARN_MCP_URL)
        session.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "support-chatbot", "version": "4"},
        })
        session.notify("notifications/initialized")
        if time.monotonic() - started > LEARN_MCP_TIMEOUT:
            raise LearnMcpError("timed out")
        result = session.request("tools/call", {"name": SEARCH_TOOL, "arguments": {"query": query}})
        if result.get("isError"):
            raise LearnMcpError("tool returned an error")
        docs = _parse_results(result)
        log.info("Microsoft Learn: %d passage(s) in %d ms", len(docs), int((time.monotonic() - started) * 1000))
        return docs
    except Exception as e:   # fail open: the answer is written without Learn passages
        with _lock:
            _skip_until = time.monotonic() + _COOLDOWN_SECONDS
        log.warning("Microsoft Learn search skipped (%s); trying again in %d minutes",
                    type(e).__name__ if not isinstance(e, LearnMcpError) else e, _COOLDOWN_SECONDS // 60)
        return []
    finally:
        if owns_client:
            client.close()


def reset_cooldown() -> None:
    """For tests."""
    global _skip_until
    with _lock:
        _skip_until = 0.0
