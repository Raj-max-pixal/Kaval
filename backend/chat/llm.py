"""Asks the local Ollama model which tool fits the question.

The reply must match a JSON schema whose tool names are a fixed list, so Ollama
cannot produce any other tool. This works with every model, including ones such as
phi3 that have no tool-calling support of their own. Only tool names and arguments
are read from the reply; it is never shown to the officer.
"""

import json
from dataclasses import dataclass
from typing import Any

import httpx

from backend.chat.mock import choose_by_keywords
from backend.chat.tools import TOOLS
from backend.config import get_settings
from backend.errors import api_error

RULES_VERSION = "kavalan-rules-1"       # model_version when no model was needed
MOCK_VERSION = "mock-keywords-1"
MAX_CALLS = 2


@dataclass
class Turn:
    """One earlier question in this case, and how it was answered."""
    question: str
    calls: list[dict[str, Any]]
    answer: str


Choice = list[dict[str, Any]]           # [{"tool": "night_calls", "arguments": {...}}]

_ARGUMENTS = {
    "phone": {"type": "string"}, "contact": {"type": "string"}, "account": {"type": "string"},
    "entity": {"type": "string"}, "date_from": {"type": "string"}, "date_to": {"type": "string"},
    "start_hour": {"type": "integer"}, "end_hour": {"type": "integer"},
    "window_minutes": {"type": "integer"}, "limit": {"type": "integer"},
}
SCHEMA = {
    "type": "object", "required": ["calls"], "additionalProperties": False,
    "properties": {"calls": {"type": "array", "maxItems": MAX_CALLS, "items": {
        "type": "object", "required": ["tool", "arguments"], "additionalProperties": False,
        "properties": {
            "tool": {"type": "string", "enum": list(TOOLS)},
            "arguments": {"type": "object", "properties": _ARGUMENTS, "additionalProperties": False}}}}},
}


def _signature(params: tuple[str, ...]) -> str:
    return ", ".join("date_from, date_to" if p == "dates" else p for p in params)


SYSTEM = """You route questions from a police officer to tools. The officer writes in English, Tamil, or Tamil in English letters (Tanglish).
Reply with JSON only: {"calls": [{"tool": ..., "arguments": {...}}]}.

Tools:
""" + "\n".join(f"- {name}({_signature(t.params)}): {t.description}" for name, t in TOOLS.items()) + """

Rules:
- Choose the ONE tool that answers the question. Use two only if the officer asks two separate things.
- Never answer the question yourself. Never write SQL.
- Copy numbers and accounts exactly as written. Leave out every argument the officer did not give. Dates are YYYY-MM-DD, hours 0-24.
- For a follow-up ("that number", "his", "and between 1 and 5?"), take the missing tool or argument from the earlier turns.
- If no tool fits, or the message is only a greeting, reply {"calls": []}.

Examples:
"Did 9111111111 ring 9222222222?" -> {"calls": [{"tool": "calls_between", "arguments": {"phone": "9111111111", "contact": "9222222222"}}]}
"9111111111 yaaru?" -> {"calls": [{"tool": "suspect_profile", "arguments": {"entity": "9111111111"}}]}
"எந்த நாளில் அதிக அழைப்புகள்?" -> {"calls": [{"tool": "busiest_days", "arguments": {}}]}
"Next enna seiyanum?" -> {"calls": [{"tool": "next_steps", "arguments": {}}]}
"Panam vandha odane veliya pona transactions" -> {"calls": [{"tool": "rapid_transfers", "arguments": {}}]}
"9111111111 oda bank account edhu?" -> {"calls": [{"tool": "identity_links", "arguments": {"phone": "9111111111"}}]}
"Panam yaarukku pochu?" -> {"calls": [{"tool": "money_counterparties", "arguments": {}}]}
"அழைப்பு வந்த நேரத்தில் பணம் அனுப்பப்பட்டதா?" -> {"calls": [{"tool": "call_to_cash", "arguments": {}}]}
"""


def _client() -> httpx.Client:
    settings = get_settings()
    # trust_env=False: a system proxy setting must never carry a question off this computer.
    return httpx.Client(base_url=settings.ollama_url, trust_env=False, follow_redirects=False,
                        timeout=httpx.Timeout(settings.ollama_timeout_seconds, connect=5))


def model_status() -> dict[str, Any]:
    """{ready, mock, model, model_version, problem}. Never raises."""
    settings = get_settings()
    status = {"ready": False, "mock": settings.ollama_mock, "model": settings.ollama_model,
              "model_version": None, "problem": None}
    if settings.ollama_mock:
        return {**status, "ready": True, "model": None, "model_version": MOCK_VERSION}
    try:
        with _client() as client:
            models = client.get("/api/tags", timeout=5).raise_for_status().json()["models"]
        wanted = settings.ollama_model if ":" in settings.ollama_model else settings.ollama_model + ":latest"
        found = next((m for m in models if wanted == m["name"]), None)
        if found is None:
            return {**status, "problem": "MODEL_NOT_INSTALLED"}
        # Ollama can pass "cloud" models on to the internet. Case data must never go there.
        if found.get("remote_host") or found.get("remote_model") or wanted.endswith("cloud"):
            return {**status, "problem": "MODEL_IS_REMOTE"}
        return {**status, "ready": True, "model_version": f"{wanted}@{found['digest'][:12]}"}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return {**status, "problem": "OLLAMA_NOT_RUNNING"}


PROBLEMS = {
    "OLLAMA_NOT_RUNNING": "The local AI model is not answering. Start Ollama and try again.",
    "MODEL_NOT_INSTALLED": "The configured AI model is not installed in Ollama.",
    "MODEL_IS_REMOTE": "The configured AI model runs on the internet and must not be used.",
    "MODEL_FAILED": "The local AI model did not give a usable reply. Try again.",
}


def problem(name: str):
    return api_error(503, name, PROBLEMS[name])


def choose_tools(question: str, history: list[Turn]) -> tuple[str, Choice]:
    """(model version, the model's choice). Unchecked: agent.py validates every argument."""
    status = model_status()
    if not status["ready"]:
        raise problem(status["problem"])
    version = status["model_version"]
    if status["mock"]:
        return version, choose_by_keywords(question, history[-1].calls if history else [])
    messages = [{"role": "system", "content": SYSTEM}]
    for turn in history:
        messages += [{"role": "user", "content": turn.question},
                     {"role": "assistant", "content": json.dumps({"calls": turn.calls}, ensure_ascii=False)}]
    messages.append({"role": "user", "content": question})
    try:
        with _client() as client:
            reply = client.post("/api/chat", json={
                "model": get_settings().ollama_model, "messages": messages, "stream": False, "format": SCHEMA,
                "keep_alive": "1h", "options": {"temperature": 0, "seed": 1, "num_ctx": 8192, "num_predict": 300},
            }).raise_for_status().json()
        calls = json.loads(reply["message"]["content"])["calls"]
        return version, [{"tool": c["tool"], "arguments": dict(c["arguments"])} for c in calls][:MAX_CALLS]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise problem("MODEL_FAILED") from None     # the original error may hold the question
