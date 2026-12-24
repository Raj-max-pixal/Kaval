"""Question in, checked answer out.

1. Fixed rules create documents on a clear request (documents.py), refuse what no record
   can hold, and open the law list only on request.
2. The model chooses tools (llm.py). It sees only this case's earlier turns.
3. Every argument is checked: facts read from the question win, and a number, date or
   account that nobody in this case's chat mentioned is thrown away.
4. The tools query PostgreSQL and write the answer with templates and citations.
"""

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.chat.documents import asks_for_document, make_document, read_request
from backend.chat.facts import Facts, absent_topic, asks_for_law, detect_language, entity_kinds, read_facts
from backend.chat.llm import RULES_VERSION, Turn, choose_tools
from backend.chat.templates import day
from backend.chat.tools import DEFAULTS, TOOLS, WINDOWS, Context, Reply, legal_provisions, not_in_records
from backend.db.models import Case, ChatLanguage, ChatMessage, ChatRole

HISTORY_TURNS = 5
_KIND = {"phone": "PHONE", "contact": "PHONE", "account": "BANK_ACCOUNT"}
_LIMITS = {"start_hour": (0, 23), "end_hour": (0, 24), "window_minutes": (1, 1440), "limit": (1, 20)}


@dataclass
class Plan:
    """What will run. Built before the database is queried again."""
    language: ChatLanguage
    facts: Facts
    calls: list[tuple[str, dict[str, Any]]]
    not_applied: list[str]
    model_version: str
    question: str = ""


# --- This case's earlier turns -----------------------------------------------
def load_history(db: Session, case_id: int) -> tuple[list[Turn], ChatLanguage | None]:
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.case_id == case_id)
                           .order_by(ChatMessage.id.desc()).limit(HISTORY_TURNS * 2)))[::-1]
    turns = [Turn(q.content, [{"tool": c["tool"], "arguments": c["arguments"]} for c in a.tool_calls
                              if c["tool"] in TOOLS], a.content)
             for q, a in zip(rows, rows[1:]) if (q.role, a.role) == (ChatRole.USER, ChatRole.ASSISTANT)]
    return turns, rows[-1].language if rows else None


# --- Planning ----------------------------------------------------------------
def make_plan(question: str, history: list[Turn], previous: ChatLanguage | None, wanted: ChatLanguage | None,
              incident: date) -> Plan:
    language = wanted or detect_language(question, previous)
    facts = read_facts(question, incident.year)
    if kind := asks_for_document(question):
        return Plan(language, facts, [("create_document", read_request(question, kind, facts, language))], facts.not_read,
                    RULES_VERSION, question)
    if topic := absent_topic(question):
        return Plan(language, facts, [("not_in_records", {"topic": topic})], [], RULES_VERSION)
    if asks_for_law(question):
        return Plan(language, facts, [("legal_provisions", {})], [], RULES_VERSION)

    version, choices = choose_tools(question, history)
    calls, used = [], set()
    for choice in choices:
        if choice["tool"] not in TOOLS:
            continue
        tool = _tool_for(choice["tool"], facts)
        if any(tool == name for name, _ in calls):
            continue
        arguments, applied = _check(tool, choice["arguments"], facts, history)
        calls.append((tool, arguments))
        used |= applied
    return Plan(language, facts, calls, _left_over(facts, used) if calls else [], version)


def _tool_for(tool: str, facts: Facts) -> str:
    """An IMEI, IP or UPI ID in the question must be looked up, not ignored by a tool that cannot use it."""
    kinds = set(facts.entities[0]) if len(facts.entities) == 1 else set()
    unusable = kinds & {"IMEI", "IP", "UPI"} and "entity" not in TOOLS[tool].params and not (
        "account" in TOOLS[tool].params and "BANK_ACCOUNT" in kinds)
    return "suspect_profile" if unusable and tool != "not_in_records" else tool


def _check(tool: str, offered: dict[str, Any], facts: Facts, history: list[Turn]) -> tuple[dict[str, Any], set[str]]:
    """Arguments that may be used, and which facts of the question they cover."""
    params, arguments, used = TOOLS[tool].params, {}, set()
    for p in params:
        value = None
        if p == "phone":
            value = (facts.of_kind("PHONE") or [None])[0] or _mentioned("PHONE", offered.get(p), history)
        elif p == "contact":
            numbers = facts.of_kind("PHONE")
            value = (numbers[1] if len(numbers) > 1 else
                     # "Did he call 9...?": the phone comes from an earlier turn.
                     _mentioned("PHONE", offered.get(p), history, facts))
            if value == arguments.get("phone"):
                earlier = _mentioned("PHONE", offered.get("phone"), history)
                arguments["phone"], value = (earlier, value) if earlier not in (None, value) else (value, None)
        elif p == "account":
            value = _account(facts) or _mentioned("BANK_ACCOUNT", offered.get(p), history)
        elif p == "entity":
            value = (next(iter(facts.entities[0].values())) if facts.entities
                     else _mentioned(None, offered.get(p) or offered.get("phone") or offered.get("account"), history))
        elif p == "dates":
            value = facts.dates or _earlier_dates(offered, history)
            used |= {"dates"} if facts.dates else set()
        elif p in ("start_hour", "end_hour"):
            if facts.hours:
                value = facts.hours[p == "end_hour"]
                used.add("hours")
        elif p == "window_minutes" and facts.minutes:
            value = facts.minutes
        elif p == "limit" and facts.limit:
            value = facts.limit
        if p in _LIMITS:
            value = _number(p, value) if value is not None else _number(p, offered.get(p), facts, history, tool)
            if value is not None and value in (facts.minutes, facts.limit):
                used.add("minutes" if p == "window_minutes" else "limit")
            if value is None:
                value = WINDOWS[tool] if p == "window_minutes" else DEFAULTS[p]
        if value is not None:
            arguments[p] = value
    if arguments.get("start_hour", 0) == arguments.get("end_hour", 1):
        arguments.update(start_hour=DEFAULTS["start_hour"], end_hour=DEFAULTS["end_hour"])
        used.discard("hours")
    used |= {str(v) for v in arguments.values() if isinstance(v, str)}
    return arguments, used


def _account(facts: Facts) -> str | None:
    """A phone number is not used as an account when it is the only thing given."""
    only = [e["BANK_ACCOUNT"] for e in facts.entities if "BANK_ACCOUNT" in e and "PHONE" not in e]
    return only[0] if only else None


def _mentioned(kind: str | None, value: Any, history: list[Turn], facts: Facts | None = None) -> str | None:
    """The model's value, only if this case's chat really contains it."""
    if not isinstance(value, str) or not value.strip():
        return None
    offered = entity_kinds(value[:100])
    wanted = offered.get(kind) if kind else next(iter(offered.values()), None)
    if wanted is None:
        return None
    known = list(facts.entities) if facts else []
    for turn in history:
        for text in (turn.question, turn.answer):
            known += read_facts(text, 2000).entities
        known += [entity_kinds(v) for c in turn.calls for v in c["arguments"].values() if isinstance(v, str)]
    return wanted if any(wanted in k.values() for k in known) else None


def _number(name: str, value: Any, facts: Facts | None = None, history: list[Turn] | None = None,
            tool: str = "") -> int | None:
    """A whole number in range. The model's own must be in the question, or carried over
    from the SAME tool: 30 minutes for transfers says nothing about calls."""
    low, high = _LIMITS[name]
    if type(value) is not int or not low <= value <= high:
        return None
    if facts is None:
        return value
    earlier = any(c["tool"] == tool and c["arguments"].get(name) == value
                  for t in history or [] for c in t.calls)
    return value if value in facts.numbers or earlier else None


def _earlier_dates(offered: dict[str, Any], history: list[Turn]) -> tuple[date, date] | None:
    """Dates carried over from an earlier turn, never new ones."""
    pair = offered.get("date_from"), offered.get("date_to")
    for turn in history:
        for call in turn.calls:
            known = call["arguments"].get("date_from"), call["arguments"].get("date_to")
            if known == pair and None not in pair:
                return date.fromisoformat(pair[0]), date.fromisoformat(pair[1])
    return None


def _left_over(facts: Facts, used: set[str]) -> list[str]:
    """Parts of the question the answer does not reflect. The officer must be told."""
    left = [next(iter(e.values())) for e in facts.entities if not used & set(e.values())]
    if facts.dates and "dates" not in used:
        left.append(" – ".join(dict.fromkeys(day(d.isoformat()) for d in facts.dates)))
    if facts.hours and "hours" not in used:
        left.append(f"{facts.hours[0]:02d}:00 – {facts.hours[1]:02d}:00")
    if facts.minutes and "minutes" not in used:
        left.append(f"{facts.minutes} min")
    if facts.limit and "limit" not in used:
        left.append(f"top {facts.limit}")
    return left + facts.not_read


# --- Running -----------------------------------------------------------------
def run_plan(db: Session, case: Case, plan: Plan) -> tuple[Reply, list[dict[str, Any]]]:
    """The answer, and the tool calls behind it as saved in chat_messages."""
    reply, kinds, made = Reply(plan.language), [], None
    context = Context(db, case, reply)
    for tool, arguments in plan.calls:
        if reply.lines:
            reply.lines.append("")
        reply.kind = "ANSWER"
        needed = TOOLS[tool].needs if tool in TOOLS else None
        if tool == "legal_provisions":
            legal_provisions(context, arguments)
        elif tool == "create_document":
            made = make_document(db, case, reply, arguments, plan.question)
        elif tool == "not_in_records":
            not_in_records(context, arguments)
        elif needed and needed not in arguments:
            reply.kind = "NEEDS_DETAIL"
            reply.add("need_" + _KIND.get(needed, "ANY"))
        else:
            _orient(context, arguments)
            TOOLS[tool].run(context, arguments)
        kinds.append(reply.kind)
    if not plan.calls:
        reply.kind = "NOT_UNDERSTOOD"
        reply.add("not_understood")
        kinds.append(reply.kind)
    if plan.not_applied:
        reply.add("not_applied", what=", ".join(plan.not_applied))
    saved = [{"tool": tool, "arguments": _as_json(made or arguments), "kind": kind}
             for (tool, arguments), kind in zip(plan.calls, kinds)] or [
                 {"tool": "none", "arguments": {}, "kind": kinds[0]}]
    return reply, saved


def _orient(context: Context, arguments: dict[str, Any]) -> None:
    """With two numbers, `phone` is the one whose CDR we hold."""
    held = context.coverage["records"]["CDR"]
    if arguments.get("contact") in held and arguments.get("phone") not in held:
        arguments["phone"], arguments["contact"] = arguments["contact"], arguments["phone"]


def _as_json(arguments: dict[str, Any]) -> dict[str, Any]:
    saved = {k: v for k, v in arguments.items() if k != "dates"}
    if dates := arguments.get("dates"):
        saved.update(date_from=dates[0].isoformat(), date_to=dates[1].isoformat())
    return json.loads(json.dumps(saved))

