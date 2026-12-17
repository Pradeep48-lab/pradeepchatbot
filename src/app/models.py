"""How the app calls the chat models.

Works with both older models (gpt-4.1) and newer reasoning models (gpt-6.2-sol, gpt-5.4-mini)
without code changes: each deployment has a "reasoning effort" app setting.

  AZURE_OPENAI_CHAT_REASONING_EFFORT   default "off" (gpt-4.1); "low" for gpt-6.2-sol
  AZURE_OPENAI_FAST_REASONING_EFFORT   default "off" (gpt-4.1-mini); "none" for gpt-5.4-mini (follow-up rewriting, summaries,
                                                       data-question check)

Values:
  off                    older models such as gpt-4.1: send temperature, no reasoning_effort
  none                   reasoning switched off: send reasoning_effort=none and temperature
  low / medium / high …  send reasoning_effort and NO temperature (reasoning models reject it).
                         Thinking tokens count against max_completion_tokens, so
                         REASONING_TOKEN_ALLOWANCE is added to the limit. Only tokens actually
                         used are billed, so the higher limit does not cost more by itself.

Safety net: if Azure refuses "temperature" or "reasoning_effort" for a deployment, the call is
retried once without it, and the app remembers this for that deployment until it restarts.
A model whose rules differ from the setting therefore never breaks the chat; it logs a warning.
"""
import logging
import os
import threading

log = logging.getLogger("chatbot.models")

EFFORTS = ("off", "none", "minimal", "low", "medium", "high", "xhigh", "max")
RETRYABLE_PARAMS = ("temperature", "reasoning_effort")


def read_effort(name: str, default: str) -> str:
    value = (os.environ.get(name, default) or "").strip().lower() or "off"
    if value not in EFFORTS:
        log.warning("%s=%r is not one of %s; using %r", name, value, ", ".join(EFFORTS), default)
        return default
    return value


# Defaults match today's models (gpt-4.1 / gpt-4.1-mini). Bicep sets low / none when useNewModels is true.
CHAT_REASONING_EFFORT = read_effort("AZURE_OPENAI_CHAT_REASONING_EFFORT", "off")
FAST_REASONING_EFFORT = read_effort("AZURE_OPENAI_FAST_REASONING_EFFORT", "off")
REASONING_TOKEN_ALLOWANCE = int(os.environ.get("REASONING_TOKEN_ALLOWANCE", "2000"))

_refused: dict[str, set[str]] = {}     # deployment -> parameters Azure refused for it
_lock = threading.Lock()


def build_params(deployment: str, effort: str, temperature: float, max_completion_tokens: int) -> dict:
    """The model parameters to send for this deployment and effort setting."""
    params: dict = {"max_completion_tokens": max_completion_tokens}
    if effort == "off":
        params["temperature"] = temperature
    elif effort == "none":
        params["reasoning_effort"] = "none"
        params["temperature"] = temperature
    else:
        params["reasoning_effort"] = effort
        params["max_completion_tokens"] = max_completion_tokens + REASONING_TOKEN_ALLOWANCE
    for name in _refused.get(deployment, ()):
        params.pop(name, None)
    return params


def refused_param(e: Exception) -> str | None:
    """'temperature' or 'reasoning_effort' if Azure rejected that parameter (HTTP 400), else None."""
    if getattr(e, "status_code", None) != 400:
        return None
    text = str(e)
    lowered = text.lower()
    for name in RETRYABLE_PARAMS:
        if getattr(e, "param", None) == name:
            return name
        if f"'{name}'" in text and ("unsupported" in lowered or "not supported" in lowered):
            return name
    return None


def create(openai_client, deployment: str, effort: str, *, temperature: float,
           max_completion_tokens: int, **kwargs):
    """chat.completions.create with the right parameters for the model behind `deployment`."""
    for _ in range(len(RETRYABLE_PARAMS) + 1):
        params = build_params(deployment, effort, temperature, max_completion_tokens)
        try:
            return openai_client.chat.completions.create(model=deployment, **params, **kwargs)
        except Exception as e:
            name = refused_param(e)
            if name is None or name not in params:
                raise
            with _lock:
                _refused.setdefault(deployment, set()).add(name)
            log.warning("Deployment '%s' does not accept '%s'; retrying without it. "
                        "Check its AZURE_OPENAI_*_REASONING_EFFORT setting.", deployment, name)
    raise RuntimeError(f"Deployment '{deployment}' refused every optional parameter")


def reset_refused() -> None:
    """For tests."""
    with _lock:
        _refused.clear()
