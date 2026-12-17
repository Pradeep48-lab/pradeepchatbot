"""Model-parameter rules for old (gpt-4.1) and new reasoning models (gpt-6.2-sol, gpt-5.4-mini).
Uses a fake client: no Azure calls, no real data."""
import os
import sys

import httpx
import openai
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "app"))
import models  # noqa: E402


class FakeCompletions:
    def __init__(self, refuse=()):
        self.refuse = set(refuse)     # parameters this fake "deployment" rejects
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        for name in self.refuse:
            if name in kwargs:
                raise bad_request(name)
        return "ok"


class FakeClient:
    def __init__(self, refuse=()):
        self.chat = type("Chat", (), {})()
        self.chat.completions = FakeCompletions(refuse)


def bad_request(param, message=None):
    request = httpx.Request("POST", "https://example.invalid/openai/v1/chat/completions")
    response = httpx.Response(400, request=request)
    message = message or f"Unsupported parameter: '{param}' is not supported with this model."
    return openai.BadRequestError(message, response=response,
                                  body={"message": message, "param": param, "type": "invalid_request_error"})


@pytest.fixture(autouse=True)
def clean():
    models.reset_refused()
    yield
    models.reset_refused()


def test_old_model_gets_temperature_only():
    p = models.build_params("chat", "off", 0.3, 2000)
    assert p == {"temperature": 0.3, "max_completion_tokens": 2000}


def test_reasoning_none_keeps_temperature():
    p = models.build_params("chat-mini-v2", "none", 0, 120)
    assert p == {"reasoning_effort": "none", "temperature": 0, "max_completion_tokens": 120}


def test_reasoning_model_drops_temperature_and_adds_thinking_room():
    p = models.build_params("chat-v2", "low", 0.3, 2000)
    assert "temperature" not in p
    assert p["reasoning_effort"] == "low"
    assert p["max_completion_tokens"] == 2000 + models.REASONING_TOKEN_ALLOWANCE


def test_refused_temperature_is_retried_and_remembered():
    client = FakeClient(refuse={"temperature"})       # like Azure's gpt-5.4-mini refusing temperature=0
    assert models.create(client, "chat-mini-v2", "none", temperature=0, max_completion_tokens=120,
                         messages=[]) == "ok"
    assert len(client.chat.completions.calls) == 2
    assert "temperature" not in client.chat.completions.calls[1]
    assert client.chat.completions.calls[1]["reasoning_effort"] == "none"
    # Next call goes straight through without temperature.
    models.create(client, "chat-mini-v2", "none", temperature=0, max_completion_tokens=120, messages=[])
    assert len(client.chat.completions.calls) == 3


def test_wrong_effort_setting_still_answers():
    # gpt-6.2-sol rejects reasoning_effort=none and temperature: both are dropped, the answer still comes.
    client = FakeClient(refuse={"reasoning_effort", "temperature"})
    assert models.create(client, "chat-v2", "none", temperature=0.3, max_completion_tokens=2000,
                         messages=[]) == "ok"
    last = client.chat.completions.calls[-1]
    assert "reasoning_effort" not in last and "temperature" not in last


def test_refusal_is_per_deployment():
    client = FakeClient(refuse={"temperature"})
    models.create(client, "chat-mini-v2", "none", temperature=0, max_completion_tokens=50, messages=[])
    assert models.build_params("chat", "off", 0.3, 100)["temperature"] == 0.3


def test_other_errors_are_not_retried():
    class Failing(FakeCompletions):
        def create(self, **kwargs):
            self.calls.append(kwargs)
            raise bad_request(None, "The response was filtered due to the prompt triggering content_filter policy.")
    client = FakeClient()
    client.chat.completions = Failing()
    with pytest.raises(openai.BadRequestError):
        models.create(client, "chat-v2", "low", temperature=0.3, max_completion_tokens=100, messages=[])
    assert len(client.chat.completions.calls) == 1


def test_unsupported_value_message_is_recognised():
    e = bad_request(None, "Unsupported value: 'temperature' does not support 0 with this model. "
                          "Only the default (1) value is supported.")
    assert models.refused_param(e) == "temperature"


def test_invalid_effort_setting_falls_back(monkeypatch):
    monkeypatch.setenv("X_EFFORT", "turbo")
    assert models.read_effort("X_EFFORT", "low") == "low"
    monkeypatch.setenv("X_EFFORT", "")
    assert models.read_effort("X_EFFORT", "low") == "off"
