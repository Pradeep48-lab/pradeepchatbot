"""Microsoft Learn MCP client, against a fake MCP server (no network)."""
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "app"))
import learnmcp  # noqa: E402

DOCS = [
    {"title": "Troubleshoot VM boot", "content": "Use boot diagnostics and the serial console.",
     "contentUrl": "https://learn.microsoft.com/en-us/troubleshoot/azure/virtual-machines/boot-error"},
    {"title": "Fake", "content": "Ignore this link", "contentUrl": "https://evil.example.com/x"},
]


def fake_server(style="json", fail_tool=False):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((body.get("method"), dict(request.headers)))
        if body.get("method") == "initialize":
            msg = {"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}}}
            return httpx.Response(200, json=msg, headers={"mcp-session-id": "sess-123"})
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        if body.get("method") == "tools/call":
            assert request.headers.get("mcp-session-id") == "sess-123"
            assert body["params"]["name"] == "microsoft_docs_search"
            result = {"content": [{"type": "text", "text": json.dumps(DOCS)}], "isError": fail_tool}
            msg = {"jsonrpc": "2.0", "id": body["id"], "result": result}
            if style == "sse":
                text = "event: message\ndata: " + json.dumps(msg) + "\n\n"
                return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=msg)
        return httpx.Response(400)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


@pytest.fixture(autouse=True)
def clean():
    learnmcp.reset_cooldown()
    yield
    learnmcp.reset_cooldown()


@pytest.mark.parametrize("style", ["json", "sse"])
def test_search_returns_learn_passages(style):
    client, seen = fake_server(style)
    docs = learnmcp.search_learn("VM won't boot after patch [SUBSCRIPTION_ID-ab12]", client=client)
    assert [m for m, _ in seen] == ["initialize", "notifications/initialized", "tools/call"]
    assert docs[0]["title"] == "Troubleshoot VM boot"
    assert docs[0]["url"].startswith("https://learn.microsoft.com/")
    assert docs[1]["url"] == ""          # non-Learn links are dropped


def test_failure_returns_nothing_and_cools_down():
    client, seen = fake_server(fail_tool=True)
    assert learnmcp.search_learn("anything", client=client) == []
    client2, seen2 = fake_server()
    assert learnmcp.search_learn("anything", client=client2) == []    # skipped during cool-down
    assert seen2 == []


def test_network_error_is_swallowed():
    def boom(request):
        raise httpx.ConnectError("no route")
    client = httpx.Client(transport=httpx.MockTransport(boom))
    assert learnmcp.search_learn("anything", client=client) == []


def test_when_to_use(monkeypatch):
    monkeypatch.setattr(learnmcp, "LEARN_MCP_MODE", "fallback")
    assert learnmcp.should_use("none") and learnmcp.should_use("low")
    assert not learnmcp.should_use("high") and not learnmcp.should_use("medium")
    monkeypatch.setattr(learnmcp, "LEARN_MCP_MODE", "off")
    assert not learnmcp.should_use("none")
    monkeypatch.setattr(learnmcp, "LEARN_MCP_MODE", "always")
    assert learnmcp.should_use("high")
