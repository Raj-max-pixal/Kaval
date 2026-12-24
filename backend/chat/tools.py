"""The only things the chat can do. Each tool runs one fixed analysis function and
writes its result with templates and citations. There is no SQL and no model text."""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis import calls, gaps, graph, links, profile, timeline, transfers
from backend.analysis.rules import RULES
from backend.chat import legal
from backend.chat.templates import COLUMN, clock, day, moment, rupees, say
from backend.db.models import Case, ChatLanguage

MAX_LINES = 20      # listed in the answer; the citation still covers every row


class Reply:
    """Answer text plus numbered citations. `kind` is that of the first part."""

    def __init__(self, language: ChatLanguage) -> None:
        self.language, self.lines, self.citations = language, [], []
        self.kind = "ANSWER"
        self._numbers: dict[str, int] = {}

    def text(self, key: str, **values: Any) -> str:
        # Values from evidence files may hold line breaks.
        return say(key, self.language, **{k: " ".join(v.split()) if isinstance(v, str) else v
                                          for k, v in values.items()})

    def mark(self, citations: Iterable[dict[str, Any]]) -> str:
        marks = []
        for citation in citations:
            number = self._numbers.setdefault(json.dumps(citation, sort_keys=True), len(self._numbers) + 1)
            if number > len(self.citations):
                self.citations.append({"n": number, **citation})
            marks.append(f"[{number}]")
        return " ".join(dict.fromkeys(marks))

    def add(self, key: str, cites: Iterable[dict[str, Any]] = (), **values: Any) -> None:
        self.lines.append(f"{self.text(key, **values)} {self.mark(cites)}".rstrip())

    def refuse(self, key: str, cites: Iterable[dict[str, Any]] = (), **values: Any) -> None:
        self.kind = "NOT_IN_RECORDS"
        self.add("not_available")
        self.add(key, cites, **values)


@dataclass
class Context:
    db: Session
    case: Case
    reply: Reply
    coverage: dict[str, Any] = field(init=False)

    def __post_init__(self) -> None:
        self.coverage = gaps.record_coverage(self.db, self.case.id)

    def has(self, record: str, value: str | None = None, dates: tuple[date, date] | None = None) -> bool:
        """Is there a record that could answer? If not, say what is missing instead of '0 found'."""
        held, r = self.coverage["records"][record], self.reply
        kind = r.text(record)
        if not held:
            r.refuse("no_records", type=kind)
            return False
        if value and value not in held:
            r.refuse("no_record_for", _all(held), type=kind, value=value, have=", ".join(held))
            return False
        if dates:
            chosen = {value: held[value]} if value else held
            start, end = (d.isoformat() for d in dates)
            if not any(h["first"] <= end and h["last"] >= start for h in chosen.values()):
                asked = day(start) if start == end else f"{day(start)} – {day(end)}"
                r.kind = "NOT_IN_RECORDS"
                r.add("not_available")
                for name, h in chosen.items():
                    r.add("outside", h["citations"], type=kind, value=name, first=day(h["first"]),
                          last=day(h["last"]), asked=asked)
                return False
            for name, h in chosen.items():
                if start < h["first"] or end > h["last"]:
                    r.add("partly_outside", h["citations"], type=kind, value=name,
                          first=day(h["first"]), last=day(h["last"]))
        return True

    def searched(self, record: str, value: str | None = None) -> None:
        """Cite what was checked, so 'none found' can be verified too."""
        held = self.coverage["records"][record]
        self.reply.add("searched", _all({value: held[value]} if value in held else held))


def _all(held: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for h in held.values() for c in h["citations"]]


Args = dict[str, Any]
Run = Callable[[Context, Args], None]


@dataclass(frozen=True)
class Tool:
    description: str
    run: Run
    params: tuple[str, ...] = ()
    needs: str | None = None        # parameter without which the tool cannot run


# --- Wording helpers ---------------------------------------------------------
def _duration(r: Reply, seconds: int) -> str:
    return r.text("seconds", s=seconds) if seconds < 60 else r.text("minutes", m=seconds // 60, s=seconds % 60)


def _call(r: Reply, c: dict[str, Any]) -> str:
    at, other = moment(c["at"]), c["counterparty"]
    if c["call_type"] == "CALL_FORWARD":
        return r.text("forwarded", at=at, other=other, to=c["forwarded_to"] or r.text("unnamed"))
    if c["call_type"].startswith("SMS"):
        return r.text("sms", at=at, phone=c["msisdn"], other=other)
    return r.text("call_out" if c["call_type"] == "VOICE_OUT" else "call_in", at=at, phone=c["msisdn"],
                  other=other, duration=_duration(r, c["duration_seconds"]))


def _txn(r: Reply, t: dict[str, Any]) -> str:
    at = moment(t["at"]) if t["at"] else r.text("no_time", date=day(t["date"]))
    who = [t["counterparty_name"], t["counterparty_account"] or t["counterparty_upi"]]
    return r.text("txn_in" if t["direction"] == "CREDIT" else "txn_out", at=at, amount=rupees(t["amount"]),
                  account=t["account_number"], other=" / ".join(filter(None, who)) or r.text("unnamed"))


def _event(r: Reply, e: dict[str, Any]) -> str:
    if e["kind"] == "CALL":
        return _call(r, e)
    if e["kind"] == "TRANSACTION":
        return _txn(r, e)
    return r.text("session", at=moment(e["at"]), phone=e["msisdn"], ip=e["public_ip"] or r.text("unnamed"),
                  port=e["public_port"] or r.text("unnamed"))


def _put(r: Reply, line: str, citations: Iterable[dict[str, Any]]) -> None:
    r.lines.append(f"{line} {r.mark(citations)}".rstrip())


def _rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One citation per file that covers every event, listed or not."""
    files: dict[int, dict[str, Any]] = {}
    for c in (e["citation"] for e in events):
        group = files.setdefault(c["file_id"], {"case_id": c["case_id"], "file_id": c["file_id"],
                                                "file_name": c["file_name"], "row_count": 0, "rows": [],
                                                "rows_cut": False})
        group["rows"].append(c["source_row"])
    for group in files.values():
        rows = sorted(set(group["rows"]))
        group.update(row_count=len(rows), rows=rows[:RULES.max_cited_rows], rows_cut=len(rows) > RULES.max_cited_rows)
    return list(files.values())


def _more(r: Reply, count: int, shown: int = MAX_LINES) -> None:
    if count > shown:
        r.add("more", count=count - shown)


def _within(iso: str, dates: tuple[date, date] | None) -> bool:
    return dates is None or dates[0].isoformat() <= iso[:10] <= dates[1].isoformat()


def _targets(c: Context, a: Args, result: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in result["targets"] if a.get("phone") in (None, t["target"])]


def _has_cdr(c: Context, a: Args) -> bool:
    """For a number without its own CDR, also say where it does appear."""
    phone = a.get("phone")
    if c.has("CDR", phone, a.get("dates")):
        return True
    if phone and phone not in c.coverage["records"]["CDR"]:
        _in_other_cdrs(c, profile.suspect_profile(c.db, c.case.id, phone))
    return False


def _in_other_cdrs(c: Context, found: dict[str, Any]) -> None:
    for p in found["profiles"]:
        for x in p.get("in_other_cdrs", []):
            c.reply.add("in_cdr", x["citations"], target=x["target"], calls=x["calls"],
                        first=moment(x["first_call"]), last=moment(x["last_call"]))


# --- Calls -------------------------------------------------------------------
def _night_calls(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    r = c.reply
    hours = a["start_hour"], a["end_hour"]
    if a.get("dates"):
        r.add("for_dates", start=day(a["dates"][0].isoformat()), end=day(a["dates"][1].isoformat()))
    for t in _targets(c, a, calls.night_calls(c.db, c.case.id, *hours)):
        found = [x for x in t["items"] if _within(x["at"], a.get("dates"))]
        # items is cut only above 1,000 calls; then the exact total is still in t["count"].
        count = len(found) if a.get("dates") else t["count"]
        r.add("night_calls", _rows(found), phone=t["target"], count=count, start=clock(hours[0]), end=clock(hours[1]))
        for x in found[:MAX_LINES]:
            _put(r, "• " + _call(r, x), [x["citation"]])
        _more(r, count)
        if not count:
            c.searched("CDR", t["target"])


def _top_contacts(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    for t in _targets(c, a, calls.top_contacts(c.db, c.case.id, a["limit"])):
        c.reply.add("top_contacts", phone=t["target"], shown=len(t["contacts"]), calls=t["voice_calls"])
        _contacts(c.reply, t["contacts"])


def _contacts(r: Reply, contacts: list[dict[str, Any]]) -> None:
    for n, x in enumerate(contacts, 1):
        r.add("contact", x["citations"], n=n, phone=x["phone"], calls=x["calls"],
              duration=_duration(r, x["total_seconds"]))


def _unique_repeat(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    r = c.reply
    for t in _targets(c, a, calls.unique_vs_repeat_contacts(c.db, c.case.id)):
        r.add("unique_repeat", c.coverage["records"]["CDR"][t["target"]]["citations"], phone=t["target"],
              contacts=t["contacts"], once=t["one_time"]["count"], repeat=t["repeat"]["count"])
        if t["repeat"]["items"]:
            r.add("most_repeated")
            _contacts(r, t["repeat"]["items"][:5])


def _busiest_days(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    for t in _targets(c, a, calls.busiest_days(c.db, c.case.id, a["limit"])):
        c.reply.add("busiest_days", phone=t["target"])
        for n, d in enumerate(t["days"], 1):
            c.reply.add("day", d["citations"], n=n, date=day(d["date"]), calls=d["voice_calls"])


def _first_last(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    r = c.reply
    for t in _targets(c, a, calls.first_last_calls(c.db, c.case.id, a.get("contact"))):
        if not t["first"]:
            if a.get("contact"):
                r.add("no_calls_between", c.coverage["records"]["CDR"][t["target"]]["citations"],
                      phone=t["target"], contact=a["contact"])
            continue
        for end in ("first", "last"):
            r.add(f"{end}_call", [t[end]["citation"]], phone=t["target"], call=_call(r, t[end]))


def _calls_between(c: Context, a: Args) -> None:
    if not c.has("CDR"):
        return
    r, phone, contact = c.reply, a["phone"], a.get("contact")
    if not contact:
        _need(r, "need_PHONE")
        return
    held = c.coverage["records"]["CDR"]
    if phone not in held and contact not in held:
        r.refuse("no_record_for", _all(held), type=r.text("CDR"), value=f"{phone}, {contact}", have=", ".join(held))
        return
    found = calls.calls_between(c.db, c.case.id, phone, contact)["targets"]
    for t in found:
        r.add("calls_between", t["citations"], phone=phone, contact=contact, target=t["target"], calls=t["calls"],
              duration=_duration(r, t["total_seconds"]), first=moment(t["first_call"]), last=moment(t["last_call"]))
    if not found:
        r.add("no_calls_between", _all({p: held[p] for p in (phone, contact) if p in held}),
              phone=phone, contact=contact)


def _spikes(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    for t in _targets(c, a, calls.activity_spikes(c.db, c.case.id)):
        c.reply.add("spikes", c.coverage["records"]["CDR"][t["target"]]["citations"], phone=t["target"],
                    count=len(t["spikes"]), average=t["daily_average"], threshold=t["threshold"])
        for n, d in enumerate(t["spikes"][:MAX_LINES], 1):
            c.reply.add("day", d["citations"], n=n, date=day(d["date"]), calls=d["voice_calls"])


def _forwarding(c: Context, a: Args) -> None:
    if not _has_cdr(c, a):
        return
    r = c.reply
    if a.get("dates"):
        r.add("for_dates", start=day(a["dates"][0].isoformat()), end=day(a["dates"][1].isoformat()))
    for t in _targets(c, a, calls.call_forwarding_indicators(c.db, c.case.id)):
        found = [x for x in t["items"] if _within(x["at"], a.get("dates"))]
        count = len(found) if a.get("dates") else t["count"]
        r.add("forwarding", _rows(found), phone=t["target"], count=count)
        for x in found[:MAX_LINES]:
            r.add("forwarded", [x["citation"]], at="• " + moment(x["at"]), other=x["counterparty"],
                  to=x["forwarded_to"] or r.text("unnamed"))
        _more(r, count)
        if not count:
            c.searched("CDR", t["target"])


# --- Money -------------------------------------------------------------------
def _money_filter(c: Context, a: Args) -> bool:
    if not c.has("BANK_STATEMENT", a.get("account"), a.get("dates")):
        return False
    if a.get("account"):
        c.reply.add("for_account", account=a["account"])
    if a.get("dates"):
        c.reply.add("for_dates", start=day(a["dates"][0].isoformat()), end=day(a["dates"][1].isoformat()))
    return True


def _rapid(c: Context, a: Args) -> None:
    if not _money_filter(c, a):
        return
    r, result = c.reply, transfers.rapid_transfers(c.db, c.case.id, a["window_minutes"])
    found = [x for x in result["items"] if a.get("account") in (None, x["account_number"])
             and _within(x["credit"]["at"], a.get("dates"))]
    count = result["count"] if not a.get("account") and not a.get("dates") else len(found)
    r.add("rapid", _rows([e for x in found for e in (x["credit"], *x["debits"])]), count=count,
          minutes=a["window_minutes"], least=rupees(str(RULES.rapid_min_credit)), share=int(RULES.rapid_min_share * 100))
    for n, x in enumerate(found[:MAX_LINES], 1):
        r.add("rapid_item", [x["credit"]["citation"], *(d["citation"] for d in x["debits"])], n=n,
              account=x["account_number"], credit=rupees(x["credit_amount"]), at=moment(x["credit"]["at"]),
              out=rupees(x["debited_amount"]), share=x["share_percent"], minutes=x["minutes_to_last_debit"])
        for d in x["debits"]:
            _put(r, "   → " + _txn(r, d), [d["citation"]])
    _more(r, count)
    if not count:
        c.searched("BANK_STATEMENT", a.get("account"))
    _date_only(c, a, result["date_only_rows_not_checked"])


def _date_only(c: Context, a: Args, count: int) -> None:
    """How many rows had no time. The total is for the whole case."""
    if count and not a.get("account") and not a.get("dates"):
        rows = [g for g in gaps.case_gaps(c.db, c.case.id, c.case.owner_id)["gaps"] if g["code"] == "NO_CLOCK_TIMES"]
        c.reply.add("date_only", [x for g in rows for x in g["citations"]], count=count)


def _round(c: Context, a: Args) -> None:
    if not _money_filter(c, a):
        return
    r, result = c.reply, transfers.round_amount_transfers(c.db, c.case.id)
    found = [t for t in result["items"] if a.get("account") in (None, t["account_number"])
             and _within(t["date"], a.get("dates"))]
    count = result["count"] if not a.get("account") and not a.get("dates") else len(found)
    r.add("round", _rows(found), count=count, unit=rupees(str(RULES.round_unit)))
    for t in found[:MAX_LINES]:
        _put(r, "• " + _txn(r, t), [t["citation"]])
    _more(r, count)
    if not count:
        c.searched("BANK_STATEMENT", a.get("account"))


def _counterparties(c: Context, a: Args) -> None:
    if not c.has("BANK_STATEMENT", a.get("account")):
        return
    r, phone, wanted = c.reply, a.get("phone"), {a["account"]} if a.get("account") else None
    if phone and not wanted:        # "Who did 9... pay?": the statements linked to that phone
        held = c.coverage["records"]["BANK_STATEMENT"]
        linked = [x for x in links.active_links(c.db, c.case.id)
                  if x["phone_number"] == phone and x["bank_account"] in held]
        if not linked:
            r.refuse("no_record_for", _all(held), type=r.text("BANK_STATEMENT"), value=phone, have=", ".join(held))
            return
        _link_lines(r, linked)
        wanted = {x["bank_account"] for x in linked}
    for x in transfers.money_counterparties(c.db, c.case.id)["accounts"]:
        if wanted and x["account"] not in wanted:
            continue
        for side in ("paid_to", "received_from"):
            found = x[side]
            r.add(side, c.coverage["records"]["BANK_STATEMENT"][x["account"]]["citations"], account=x["account"],
                  count=found["count"])
            for n, i in enumerate(found["items"][:5], 1):
                r.add("payee", i["citations"], n=n, amount=rupees(i["total"]), count=i["transactions"],
                      other=" / ".join(filter(None, (i["name"], i["account"]))) or r.text("unnamed"))
            _more(r, found["count"], 5)


def _balance(c: Context, a: Args) -> None:
    r, account = c.reply, a["account"]
    dates = a.get("dates")
    if not c.has("BANK_STATEMENT", account, dates and (dates[1], dates[1])):
        _related_gaps(c, account)
        return
    found = gaps.account_balance(c.db, c.case.id, account, dates and dates[1])
    if found["balance"] is None:
        r.refuse("no_balance", c.coverage["records"]["BANK_STATEMENT"][account]["citations"])
        return
    t = found["transaction"]
    at = moment(t["at"]) if t["at"] else r.text("no_time", date=day(t["date"]))
    r.add("balance", [t["citation"]], account=account, date=day(found["parameters"]["date"]), amount=rupees(found["balance"]), at=at)


def _call_to_cash(c: Context, a: Args) -> None:
    dates = a.get("dates")
    if not c.has("BANK_STATEMENT", None, dates) or not c.has("CDR", None, dates):
        return
    r, minutes, phone = c.reply, a["window_minutes"], a.get("phone")
    active = links.active_links(c.db, c.case.id)
    if not active:
        r.add("no_links", _all(c.coverage["records"]["BANK_STATEMENT"]))
        return
    if phone:
        r.add("for_phone", phone=phone)
    if dates:
        r.add("for_dates", start=day(dates[0].isoformat()), end=day(dates[1].isoformat()))
    result = timeline.call_to_cash(c.db, c.case.id, minutes)
    found = []
    for m in result["matches"]:
        near = [x for x in m["calls"] if phone in (None, x["msisdn"], x["counterparty"])]
        if near and _within(m["transaction"]["date"], dates):
            found.append((m, near))
    count = result["count"] if not phone and not dates else len(found)
    r.add("call_to_cash", _rows([e for m, near in found for e in (m["transaction"], *near)]),
          count=count, minutes=minutes)
    for n, (m, near) in enumerate(found[:MAX_LINES], 1):
        _put(r, f"{n}. " + _txn(r, m["transaction"]), [m["transaction"]["citation"]])
        for x in near[:5]:
            away = x["minutes_from_transaction"]
            r.add("call_near", [x["citation"]], when=r.text("before" if away < 0 else "after", m=abs(away)),
                  call=_call(r, x))
        _more(r, len(near), 5)
        for s in m["ip_sessions"][:3]:
            r.add("ip_open", [s["citation"]], phone=s["msisdn"], ip=s["public_ip"] or r.text("unnamed"),
                  port=s["public_port"] or r.text("unnamed"))
    _more(r, count)
    if not count:
        c.searched("BANK_STATEMENT")
        c.searched("CDR")
    _date_only(c, a, result["date_only_rows_not_matched"])
    waiting = [x for x in active if x["status"] == "SUGGESTED"]
    if waiting:
        r.add("links_unconfirmed", [y for x in waiting for y in x["basis"][0]["citations"][:5]], count=len(waiting))


# --- Profile, links, timeline, records ---------------------------------------
def _profile(c: Context, a: Args) -> None:
    r, found = c.reply, profile.suspect_profile(c.db, c.case.id, a["entity"])
    if not found["found"]:
        r.refuse("entity_unknown", value=found["parameters"]["entity"])
        held = c.coverage
        cites = [x for source in held["records"].values() for x in _all(source)] + held["caf"]
        if cites:
            r.add("searched", cites)
        return
    for p in found["profiles"]:
        r.add("profile", type=r.text(p["type"]), value=p["value"])
        for s in p.get("subscribers", []):
            name = s["name"] or r.text("unnamed")
            if s["matched_on"] == "msisdn":
                r.add("subscriber", [s["citation"]], name=name, operator=s["operator"] or r.text("unnamed"),
                      date=s["activated_on"] and day(s["activated_on"]) or r.text("unnamed"))
            else:
                r.add("alternate_of", [s["citation"]], name=name)
        if own := p.get("as_target"):
            r.add("own_calls", c.coverage["records"]["CDR"][p["value"]]["citations"], calls=own["voice_calls"],
                  night=own["night_calls"]["count"], start=clock(RULES.night_start_hour), end=clock(RULES.night_end_hour))
            _contacts(r, own["contacts"][:3])
        for x in p.get("in_other_cdrs", []):
            r.add("in_cdr", x["citations"], target=x["target"], calls=x["calls"],
                  first=moment(x["first_call"]), last=moment(x["last_call"]))
        for section, kind in (("devices_in_cdr", "IMEI"), ("devices_in_ipdr", "IMEI"), ("public_ips", "IP"),
                              ("phones_in_cdr", "PHONE"), ("phones_in_ipdr", "PHONE"), ("used_by", "PHONE"),
                              ("contacted_by", "PHONE")):
            for x in p.get(section, [])[:5]:
                r.add("used_with", x["citations"], type=r.text(kind), value=x["value"], rows=x["records"],
                      first=moment(x["first_seen"]), last=moment(x["last_seen"]))
        for section in ("own_statement", "in_other_statements", "in_statements"):
            for x in p.get(section, []):
                r.add("credits" if x["direction"] == "CREDIT" else "debits", x["citations"],
                      account=x["account_number"], holder=x["account_holder"] or r.text("unnamed"),
                      count=x["transactions"], amount=rupees(x["total_amount"]),
                      first=day(x["first_date"]), last=day(x["last_date"]))
        if p.get("rapid_transfers"):
            r.add("rapid_count", _rows([x["credit"] for x in p["rapid_transfers"]]), count=len(p["rapid_transfers"]))
        _link_lines(r, p.get("links", []))


def _link_lines(r: Reply, found: list[dict[str, Any]]) -> None:
    for n, x in enumerate(found, 1):
        r.add("link", [y for b in x["basis"] for y in b["citations"][:5]], n=n, phone=x["phone_number"],
              other=x["bank_account"] or x["upi_id"], status=r.text(x["status"]),
              basis=", ".join(dict.fromkeys(r.text(b["source"]) for b in x["basis"])))


def _links(c: Context, a: Args) -> None:
    found, phone = links.list_links(c.db, c.case.id)["links"], a.get("phone")
    if phone and found:
        mine = [x for x in found if x["phone_number"] == phone]
        if not mine:
            c.reply.add("no_link_for", [y for x in found for y in x["basis"][0]["citations"][:5]], phone=phone)
            return
        found = mine
    if not found:
        c.reply.add("no_links", _all(c.coverage["records"]["BANK_STATEMENT"]))
        return
    c.reply.add("links", count=len(found))
    _link_lines(c.reply, found)


def _timeline(c: Context, a: Args) -> None:
    r, dates, phone = c.reply, a.get("dates"), a.get("phone")
    held = {name: rows for name, rows in c.coverage["records"].items() if rows}
    if not held:
        r.refuse("no_records", type=r.text("CDR"))
        return
    if dates and not any(h["first"] <= dates[1].isoformat() and h["last"] >= dates[0].isoformat()
                         for rows in held.values() for h in rows.values()):
        for name in held:               # each says what it covers
            c.has(name, None, dates)
        r.lines = list(dict.fromkeys(r.lines))
        return
    if phone:
        r.add("for_phone", phone=phone)
    result = timeline.timeline(c.db, c.case.id, date_from=dates and dates[0], date_to=dates and dates[1],
                               phone=phone, matched_only=not dates and not phone, limit=MAX_LINES)
    if dates:
        r.add("timeline", start=day(dates[0].isoformat()), end=day(dates[1].isoformat()))
    elif not phone:
        r.add("timeline_matched")
    for e in result["events"]:
        _put(r, "• " + _event(r, e), [e["citation"]])
    if not result["events"]:
        r.add("none", [x for rows in held.values() for x in _all(rows)])
    if result["next_cursor"]:
        r.add("more_events")


def _records(c: Context, a: Args) -> None:
    r, held = c.reply, c.coverage
    if not held["caf"] and not any(held["records"].values()):
        r.refuse("no_records", type="CDR, IPDR, CAF, " + r.text("BANK_STATEMENT"))
        return
    r.add("records")
    for name, rows in held["records"].items():
        for value, h in rows.items():
            r.add("record", h["citations"], type="• " + r.text(name), value=value, first=day(h["first"]),
                  last=day(h["last"]), rows=sum(g["row_count"] for g in h["citations"]))
    if held["caf"]:
        r.add("caf", held["caf"], rows=sum(g["row_count"] for g in held["caf"]))


def _cross_case(c: Context, a: Args) -> None:
    r, result = c.reply, graph.cross_case_graph(c.db, c.case.owner_id)
    names = {n["case_id"]: n["label"] for n in result["nodes"] if n["type"] == "CASE"}
    shared = [n for n in result["nodes"] if n["type"] != "CASE" and c.case.id in n["case_ids"]]
    if value := a.get("entity"):
        readings = set(profile.read_entity(value).items())
        shared = [n for n in shared if (n["type"], n["label"]) in readings]
        if not shared:
            r.add("entity_not_shared", value=value)
            return
    if not shared:
        r.add("not_shared")
    else:
        r.add("shared", count=len(shared))
    for n, node in enumerate(shared[:MAX_LINES], 1):
        cites = [{k: v for k, v in g.items() if k not in ("field", "sha256_hash")}
                 for e in result["edges"] if e["target"] == node["id"] for g in e["found_in"]]
        reason = "STRONG" if node["strength"] == "STRONG" else node["reason"]
        r.add("shared_item", cites, n=n, type=r.text(node["type"]), value=node["label"],
              cases=", ".join(names[i] for i in node["case_ids"]), strength=r.text(reason))
    _more(r, len(shared))
    if result["harmless_hidden"] and not a.get("entity"):
        r.add("harmless", count=result["harmless_hidden"])


# --- What next, and refusals -------------------------------------------------
def _gap_line(r: Reply, gap: dict[str, Any], prefix: str) -> None:
    values = dict(gap["values"])
    for name in ("amount", "ends", "paid_on"):
        if name in values:
            values[name] = rupees(values[name]) if name == "amount" else day(values[name])
    _put(r, prefix + r.text("gap_" + gap["code"], **values), gap["citations"])


def _next_steps(c: Context, a: Args) -> None:
    c.reply.kind = "NEXT_STEPS"
    found = gaps.case_gaps(c.db, c.case.id, c.case.owner_id)["gaps"]
    c.reply.add("next_steps" if found else "no_gaps")
    for n, gap in enumerate(found[:MAX_LINES], 1):
        _gap_line(c.reply, gap, f"{n}. ")
    _more(c.reply, len(found))


def _related_gaps(c: Context, value: str) -> None:
    """After a refusal: the step that would fill exactly this hole, if the records show one."""
    found = [g for g in gaps.case_gaps(c.db, c.case.id, c.case.owner_id)["gaps"]
             if g["code"] != "NO_CLOCK_TIMES" and g["values"].get("account") == value]
    if found:
        c.reply.add("next_steps")
        for gap in found:
            _gap_line(c.reply, gap, "→ ")


def _need(r: Reply, key: str) -> None:
    r.kind = "NEEDS_DETAIL"
    r.add(key)


def not_in_records(c: Context, a: Args) -> None:
    c.reply.refuse("absent_" + a.get("topic", "OTHER"))
    if any(c.coverage["records"].values()):
        _records(c, a)


def legal_provisions(c: Context, a: Args) -> None:
    """Only the agent calls this, and only when asks_for_law() is true."""
    r = c.reply
    r.kind = "LEGAL"
    r.add("legal_stamp")
    r.add("legal_intro")
    new = c.case.incident_date >= legal.NEW_LAWS_FROM
    r.add("legal_new" if new else "legal_old", date=day(c.case.incident_date.isoformat()))
    for law, about in legal.provisions(c.case.incident_date, COLUMN[r.language]):
        r.add("legal_item", law=law, about=about)
    rapid = transfers.rapid_transfers(c.db, c.case.id)
    near = timeline.call_to_cash(c.db, c.case.id)
    if rapid["count"] or near["count"]:
        r.add("legal_records")
    if rapid["count"]:
        r.add("rapid_count", _rows([e for x in rapid["items"] for e in (x["credit"], *x["debits"])]), count=rapid["count"])
    if near["count"]:
        r.add("call_to_cash", _rows([e for m in near["matches"] for e in (m["transaction"], *m["calls"])]),
              count=near["count"], minutes=RULES.call_window_minutes)
    r.add("legal_stamp")


# --- What the model may choose from ------------------------------------------
TOOLS: dict[str, Tool] = {
    "night_calls": Tool("Voice calls inside a range of clock hours, for example at night or 14:00 to 16:00: how many and "
                        "which.", _night_calls, ("phone", "start_hour", "end_hour", "dates")),
    "top_contacts": Tool("The numbers a phone spoke with most.", _top_contacts, ("phone", "limit")),
    "unique_vs_repeat_contacts": Tool("How many different numbers a phone spoke with: once only or repeatedly.",
                                      _unique_repeat, ("phone",)),
    "busiest_days": Tool("The dates with the most calls.", _busiest_days, ("phone", "limit")),
    "activity_spikes": Tool("Days with unusually or suspiciously many calls compared with the average.", _spikes, ("phone",)),
    "first_last_calls": Tool("The first and the last call of a phone, or with one contact.", _first_last, ("phone", "contact")),
    "calls_between": Tool("Did two given phone numbers call each other, how often and when. Needs two phone numbers.",
                          _calls_between, ("phone", "contact"), needs="phone"),
    "call_forwarding_indicators": Tool("Calls that were forwarded or diverted to another number.", _forwarding,
                                       ("phone", "dates")),
    "rapid_transfers": Tool("Money credited to an account and quickly debited or moved out again.", _rapid,
                            ("window_minutes", "account", "dates")),
    "round_amount_transfers": Tool("Bank transactions with round amounts.", _round, ("account", "dates")),
    "money_counterparties": Tool("Only for: who was paid, who sent money, where did the money go or come from.",
                                 _counterparties, ("account", "phone")),
    "account_balance": Tool("The balance of a bank account, on a date or the latest.", _balance, ("account", "dates"),
                            needs="account"),
    "call_to_cash": Tool("Phone calls made close in time to bank transfers.", _call_to_cash,
                         ("window_minutes", "phone", "dates")),
    "suspect_profile": Tool("Tell me about ONE phone number, bank account, UPI ID, IMEI or IP: whose is it, who is it, "
                            "all details, where is it used.", _profile, ("entity",), needs="entity"),
    "identity_links": Tool("Which phone number belongs to which bank account or UPI ID.", _links,
                           ("phone",)),
    "timeline": Tool("All events (calls, internet, transactions) in order: what happened on a date or around a phone.",
                     _timeline, ("dates", "phone")),
    "case_records": Tool("Which files, record types and periods this case has.", _records),
    "cross_case_graph": Tool("Whether numbers, devices, accounts or IPs also appear in the officer's OTHER cases.",
                             _cross_case, ("entity",)),
    "next_steps": Tool("What the officer should do next: missing records and gaps in the investigation.", _next_steps),
    "not_in_records": Tool("The question asks for something that call, internet, subscriber and bank records can never "
                           "contain, such as chat messages, recordings, video, a person's motive or criminal history.",
                           not_in_records),
}
DEFAULTS = {"start_hour": RULES.night_start_hour, "end_hour": RULES.night_end_hour, "limit": 5}
WINDOWS = {"rapid_transfers": RULES.rapid_window_minutes, "call_to_cash": RULES.call_window_minutes}


def default_arguments(tool: str) -> Args:
    """For running a tool over the whole case, as the report does."""
    return {p: WINDOWS[tool] if p == "window_minutes" else DEFAULTS[p]
            for p in TOOLS[tool].params if p in DEFAULTS or p == "window_minutes"}
