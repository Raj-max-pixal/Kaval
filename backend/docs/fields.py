"""Fills every field of a document from the case records, or says what the officer must give.

Order: what the officer typed now, then the case records, then (for the officer's own rank
and reply address only) the officer's last document. Nothing is ever guessed or left blank.
"""

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.analysis.common import query
from backend.analysis.gaps import record_gaps, record_coverage
from backend.chat.templates import day
from backend.db.models import Case, DocumentTemplate, DocumentType, GeneratedDocument, User
from backend.docs.wording import say
from backend.ingestion.parsers import RowError, phone

RECORDS = {"TELECOM": ("CDR", "CAF", "IPDR"), "BANK": ("STATEMENT", "KYC", "ACCESS_LOGS")}

# What an officer can type: name -> (type, English label, Tamil label)
FIELDS: dict[str, tuple[str, str, str]] = {
    "recipient_type": ("CHOICE", "Telecom operator or bank?", "தொலைத்தொடர்பு நிறுவனமா, வங்கியா?"),
    "operator": ("TEXT", "Telecom operator", "தொலைத்தொடர்பு நிறுவனம்"),
    "phone_numbers": ("PHONES", "Mobile numbers", "கைபேசி எண்கள்"),
    "bank_name": ("TEXT", "Bank name", "வங்கியின் பெயர்"),
    "account_number": ("ACCOUNT", "Account number or UPI ID", "கணக்கு எண் அல்லது UPI ID"),
    "records_requested": ("CHOICES", "Records requested", "கோரப்படும் பதிவுகள்"),
    "period_from": ("DATE", "Records from", "தொடக்க தேதி"),
    "period_to": ("DATE", "Records until", "முடிவு தேதி"),
    "officer_rank": ("TEXT", "Your rank", "உங்கள் பதவி"),
    "reply_to": ("TEXT", "Official email or address for the reply", "பதில் அனுப்ப வேண்டிய அலுவலக மின்னஞ்சல் அல்லது முகவரி"),
    "reply_within_days": ("NUMBER", "Reply within (days)", "பதிலளிக்க வேண்டிய நாட்கள்"),
    "recipient_address": ("TEXT", "Address of the operator or bank", "பெறுநரின் முகவரி"),
    "recipient_email": ("TEXT", "Email of the operator or bank", "பெறுநரின் மின்னஞ்சல்"),
    "reference_no": ("TEXT", "Reference number of this letter", "கடிதக் குறிப்பு எண்"),
    "legal_basis": ("TEXT", "Section of law (as you want it printed)", "சட்டப் பிரிவு (அச்சிட வேண்டியபடி)"),
}
# Always read from the database; a template may use them but nobody can type them.
FROM_CASE = ("crime_number", "incident_date", "station", "district", "description", "officer_name", "username",
             "today")
_LETTER = ("records_requested", "period_from", "period_to", "officer_rank", "reply_to")
REQUIRED = {"REPORT": (), "TELECOM": ("operator", "phone_numbers", *_LETTER), "BANK": ("bank_name", "account_number", *_LETTER)}
# With the officer's own text, only the address and signature are always needed, plus what the text uses.
REQUIRED_WITH_TEMPLATE = {"REPORT": (), "TELECOM": ("operator", "officer_rank"), "BANK": ("bank_name", "officer_rank")}
OPTIONAL = {"REPORT": ("officer_rank",), **{kind: ("reply_within_days", "recipient_address", "recipient_email",
                                                   "reference_no", "legal_basis") for kind in ("TELECOM", "BANK")}}
HEADER = ("reference_no", "recipient_address", "recipient_email")       # printed around any letter text
REMEMBERED = ("officer_rank", "reply_to")

# --- Placeholders ------------------------------------------------------------
TOKEN = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
_BLANKS = r"\{\{|\}\}|<<[^<>]{1,60}>>|_{4,}|\.{5,}|…{2,}"
LEFT_IN_TEXT = re.compile(rf"\[[A-Z][A-Z0-9 _/-]*\]|{_BLANKS}")
LEFT_IN_TEMPLATE = re.compile(rf"\[[^\[\]\d]{{2,60}}\]|{_BLANKS}")
_NOT_AN_ANSWER = re.compile(r"(?:tbd|tbc|n/?a|nil|none|x{2,}|[?.\-_ ]+)", re.IGNORECASE)


def template_fields(*texts: str | None) -> list[str]:
    return list(dict.fromkeys(name for t in texts if t for name in TOKEN.findall(t)))


def fill(text: str, values: dict[str, str]) -> str:
    return TOKEN.sub(lambda m: values[m[1]], text)


# --- Names -------------------------------------------------------------------
_OPERATORS = {"Bharti Airtel Limited": r"\bairtel\b|ஏர்டெல்", "Reliance Jio Infocomm Limited": r"\bjio\b|ஜியோ",
              "Vodafone Idea Limited": r"\bvi\b|vodafone|\bidea cellular\b|வோடபோன்",
              "Bharat Sanchar Nigam Limited": r"\bbsnl\b|பி\.?எஸ்\.?என்\.?எல்"}


def known_operator(text: str) -> str | None:
    """'notice to Airtel' -> 'Bharti Airtel Limited'"""
    return next((name for name, p in _OPERATORS.items()
                 if name.casefold() in text.casefold() or re.search(p, text, re.IGNORECASE)), None)


def _same(a: str, b: str) -> bool:
    return (known_operator(a) or a).casefold() == (known_operator(b) or b).casefold()


# --- Result ------------------------------------------------------------------
@dataclass
class Resolved:
    kind: str                                   # REPORT, TELECOM or BANK
    values: dict[str, Any]                      # raw: ISO dates, lists
    sources: dict[str, str]                     # OFFICER, RECORDS, PREVIOUS_DOCUMENT
    warnings: list[dict[str, str]] = field(default_factory=list)

    def printed(self, language: str) -> dict[str, str]:
        return {name: _printed(name, value, language) for name, value in self.values.items()}


def _printed(name: str, value: Any, language: str) -> str:
    if name == "records_requested":
        return "; ".join(say(r, language) for r in value)
    if name in ("period_from", "period_to", "incident_date", "today"):
        return day(value)
    return ", ".join(value) if isinstance(value, list) else str(value)


def problem(code: str, message: str, fields: list[dict[str, Any]]) -> HTTPException:
    return HTTPException(422, detail={"code": code, "message": message, "fields": fields})


def describe(name: str, choices: list[dict[str, str]] | None = None) -> dict[str, Any]:
    kind, english, tamil = FIELDS.get(name, ("TEXT", name.replace("_", " ").capitalize(), name.replace("_", " ")))
    return {"name": name, "type": kind, "label": {"en": english, "ta": tamil}, "choices": choices or []}


# --- Checking what the officer typed -----------------------------------------
class _Bad(ValueError):
    pass


def _text(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 500:
        raise _Bad("TEXT_EXPECTED")
    value = " ".join(value.split())
    if re.search(r"[\x00-\x1f]", value):
        raise _Bad("TEXT_EXPECTED")
    if LEFT_IN_TEXT.search(value):
        raise _Bad("PLACEHOLDER_LEFT")
    return "" if _NOT_AN_ANSWER.fullmatch(value) else value


def _phones(value: Any) -> list[str]:
    items = re.split(r"[,;\n]+", value) if isinstance(value, str) else value
    try:
        found = [phone(i.strip()) for i in items if i.strip()]
    except (RowError, TypeError, AttributeError):
        raise _Bad("INVALID_PHONE") from None
    return list(dict.fromkeys(found))


def _day(value: Any) -> str:
    if value == "":
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise _Bad("INVALID_DATE") from None


def _account(value: Any) -> str:
    value = re.sub(r"\s", "", _text(value))
    if value and not re.fullmatch(r"[A-Za-z0-9]{6,34}|[\w.+-]{2,}@[A-Za-z][\w.]*", value, re.ASCII):
        raise _Bad("INVALID_ACCOUNT")
    return value


def _number(value: Any) -> str:
    if value == "":
        return ""
    if isinstance(value, bool) or not re.fullmatch(r"[1-9]\d{0,2}", str(value), re.ASCII):
        raise _Bad("INVALID_NUMBER")
    return str(value)


def _records(kind: str, value: Any) -> list[str]:
    items = [value] if isinstance(value, str) and value else value or []
    if not isinstance(items, list) or not set(items) <= set(RECORDS[kind]):
        raise _Bad("INVALID_CHOICE")
    return [r for r in RECORDS[kind] if r in items]


def _read_typed(kind: str, typed: dict[str, Any], allowed: set[str]) -> dict[str, Any]:
    readers: dict[str, Callable[[Any], Any]] = {
        "phone_numbers": _phones, "account_number": _account, "period_from": _day, "period_to": _day,
        "reply_within_days": _number, "records_requested": lambda v: _records(kind, v)}
    values, bad = {}, []
    for name, value in typed.items():
        try:
            if name not in allowed:
                raise _Bad("UNKNOWN_FIELD")
            if value := readers.get(name, _text)(value):
                values[name] = value
        except _Bad as error:
            bad.append({"name": name[:60], "reason": str(error)})
    if values.get("period_from", "0") > values.get("period_to", "9"):
        bad.append({"name": "period_to", "reason": "BEFORE_START"})
    if bad:
        raise problem("INVALID_FIELDS", "Some values cannot be used.", bad)
    return values


# --- What the case records say -----------------------------------------------
Choices = dict[str, list[dict[str, str]]]


def _month_end(iso: str) -> str:
    start = date.fromisoformat(iso)
    last = start.replace(day=calendar.monthrange(start.year, start.month)[1])
    return min(last, date.today()).isoformat()


def telecom_facts(db: Session, case: Case) -> list[dict[str, Any]]:
    """Numbers of this case with their operator (from the CAF) and what is missing for them."""
    needs: dict[str, list[str]] = {}
    for g in record_gaps(db, case.id, case.owner_id):
        if g["code"] in ("NO_CDR", "NO_CAF"):
            needs.setdefault(g["values"]["phone"], []).append(g["code"][3:])
    known = {r.msisdn: r.operator for r in query(db, """
        SELECT DISTINCT msisdn, NULL::text AS operator FROM cdr_records WHERE case_id = :id
        UNION ALL SELECT DISTINCT ON (msisdn) msisdn, operator FROM (
            SELECT * FROM caf_records WHERE case_id = :id ORDER BY activated_on DESC NULLS LAST, id) c""", id=case.id)}
    return [{"phone": p, "operator": known.get(p), "needs": needs.get(p, [])}
            for p in [*needs, *(p for p in known if p not in needs)] if re.fullmatch(r"[6-9]\d{9}", p)]


def bank_facts(db: Session, case: Case) -> list[dict[str, Any]]:
    """Accounts with a gap first, most useful first, then the other accounts of this case."""
    coverage = record_coverage(db, case.id)["records"]["BANK_STATEMENT"]
    # The bank of an account may be known from a statement in another case of this officer.
    banks = dict(query(db, """
        SELECT DISTINCT b.account_number, b.bank_name FROM bank_transactions b
          JOIN cases c ON c.id = b.case_id AND c.owner_id = :owner WHERE b.bank_name IS NOT NULL""", owner=case.owner_id))
    found: dict[str, dict[str, Any]] = {}
    for g in record_gaps(db, case.id, case.owner_id):
        account, v = g["values"].get("account"), g["values"]
        if not account:
            continue
        item = found.setdefault(account, {"account": account, "bank_name": banks.get(account), "reason": g["code"],
                                          "needs": ["STATEMENT"], "period_from": None, "period_to": None})
        if item["reason"] != g["code"]:
            continue
        if g["code"] == "STATEMENT_ENDS_EARLY":
            start = (date.fromisoformat(v["ends"]) + timedelta(days=1)).isoformat()
            item.update(period_from=start, period_to=_month_end(v["paid_last"]))
        elif g["code"] in ("NO_STATEMENT", "UPI_ACCOUNT_UNKNOWN"):
            item.update(needs=["STATEMENT", "KYC"], period_from=v["paid_on"][:8] + "01",
                        period_to=_month_end(v["paid_last"]))
        elif g["code"] == "NO_CLOCK_TIMES":
            item.update(period_from=coverage[account]["first"], period_to=coverage[account]["last"])
    for account in coverage:
        found.setdefault(account, {"account": account, "bank_name": banks.get(account), "reason": None,
                                   "needs": ["STATEMENT", "KYC"], "period_from": None, "period_to": None})
    return list(found.values())


def _from_telecom(db: Session, case: Case, given: dict[str, Any], choices: Choices, warnings: list) -> dict[str, Any]:
    facts, values = telecom_facts(db, case), {}
    by_phone = {f["phone"]: f for f in facts}
    operators = sorted({f["operator"] for f in facts if f["operator"]})
    choices["operator"] = [{"value": o, "label": o} for o in operators]
    choices["phone_numbers"] = [{"value": f["phone"], "label": " · ".join(filter(None, (f["phone"], f["operator"])))} for f in facts]
    phones = given.get("phone_numbers")
    if phones:
        its = {by_phone[p]["operator"] for p in phones if p in by_phone}
        if len(its) == 1 and None not in its and all(p in by_phone for p in phones):
            values["operator"] = its.pop()
    else:
        missing = [f for f in facts if f["needs"]]
        operator = given.get("operator")
        if not operator and len({f["operator"] for f in missing}) == 1 and missing[0]["operator"]:
            operator = values["operator"] = missing[0]["operator"]
        # Only numbers whose CAF names this operator. For any other number the officer must choose.
        if chosen := [f["phone"] for f in missing if operator and f["operator"] and _same(f["operator"], operator)]:
            phones = values["phone_numbers"] = chosen
    operator = given.get("operator") or values.get("operator")
    for p in phones or []:
        if p not in by_phone:
            warnings.append({"code": "PHONE_NOT_IN_RECORDS", "value": p})
        elif operator and by_phone[p]["operator"] and not _same(by_phone[p]["operator"], operator):
            warnings.append({"code": "OPERATOR_DIFFERS_FROM_CAF", "value": f"{p}: {by_phone[p]['operator']}"})
    needs = {n for p in phones or [] if p in by_phone for n in by_phone[p]["needs"]} or {"CDR", "CAF"}
    values["records_requested"] = [r for r in RECORDS["TELECOM"] if r in needs]
    days = [h for held in record_coverage(db, case.id)["records"].values() for h in held.values()]
    if days:        # the period the other records of this case cover
        values.update(period_from=min(h["first"] for h in days), period_to=max(h["last"] for h in days))
    return values


def _from_bank(db: Session, case: Case, given: dict[str, Any], choices: Choices, warnings: list) -> dict[str, Any]:
    facts = everything = bank_facts(db, case)
    values: dict[str, Any] = {}
    if bank := given.get("bank_name"):      # keep accounts whose bank is not known
        facts = [f for f in facts if not f["bank_name"] or f["bank_name"].casefold() == bank.casefold()]
    choices["account_number"] = [{"value": f["account"], "label": " · ".join(filter(None, (f["account"], f["bank_name"])))}
                                 for f in facts]
    choices["bank_name"] = [{"value": b, "label": b} for b in dict.fromkeys(f["bank_name"] for f in facts) if b]
    account = given.get("account_number")
    if not account:
        # The clearest gap only: one account whose statement stops before a payment into it.
        early = [f for f in facts if f["reason"] == "STATEMENT_ENDS_EARLY"]
        early = early or [f for f in facts if f["reason"] in ("NO_STATEMENT", "UPI_ACCOUNT_UNKNOWN")]
        if len(early) == 1 and (not bank or early[0]["bank_name"]):
            account = values["account_number"] = early[0]["account"]
    found = next((f for f in everything if f["account"].casefold() == (account or "").casefold()), None)
    if account and not found:
        warnings.append({"code": "ACCOUNT_NOT_IN_RECORDS", "value": account})
    if found:
        values.update({k: found[k] for k in ("bank_name", "period_from", "period_to") if found[k]})
        if bank and found["bank_name"] and bank.casefold() != found["bank_name"].casefold():
            warnings.append({"code": "BANK_DIFFERS_FROM_STATEMENT", "value": found["bank_name"]})
    values["records_requested"] = found["needs"] if found else ["STATEMENT", "KYC"]
    return values


def remembered(db: Session, user_id: int) -> dict[str, str]:
    """The officer's own rank and reply address, from their latest document that had them."""
    found: dict[str, str] = {}
    for name in REMEMBERED:
        value = db.scalar(select(GeneratedDocument.fields[name].astext).where(
            GeneratedDocument.generated_by == user_id, GeneratedDocument.fields.has_key(name))
            .order_by(GeneratedDocument.id.desc()).limit(1))
        if value:
            found[name] = value
    return found


# --- All together ------------------------------------------------------------
def resolve(db: Session, case: Case, user: User, document_type: DocumentType, recipient_type: str | None,
            typed: dict[str, Any], template: DocumentTemplate | None) -> Resolved:
    kind = {DocumentType.REPORT: "REPORT", DocumentType.TELECOM_LETTER: "TELECOM",
            DocumentType.BANK_LETTER: "BANK"}.get(document_type, recipient_type)
    if kind is None:
        raise problem("MISSING_FIELDS", "Some details are needed first.", [describe("recipient_type", [
            {"value": "TELECOM", "label": "Telecom operator"}, {"value": "BANK", "label": "Bank"}])])
    used = template_fields(template.subject, template.body) if template else []
    needed = list(dict.fromkeys([*(REQUIRED_WITH_TEMPLATE if template else REQUIRED)[kind],
                                 *(n for n in used if n not in FROM_CASE)]))
    given = _read_typed(kind, typed, {*needed, *REQUIRED[kind], *OPTIONAL[kind]})

    choices: Choices = {}
    warnings: list[dict[str, str]] = []
    found = {"TELECOM": _from_telecom, "BANK": _from_bank}[kind](db, case, given, choices, warnings) if kind != "REPORT" else {}
    # Dates typed by the officer are never combined with a suggested date that contradicts them.
    if given.get("period_from", "0") > found.get("period_to", "9") or found.get("period_from", "0") > given.get("period_to", "9"):
        found = {k: v for k, v in found.items() if not k.startswith("period_")}
    earlier = remembered(db, user.id)
    values, sources = {}, {}
    extra = HEADER if template and kind != "REPORT" else OPTIONAL[kind]
    warnings += [{"code": "FIELD_NOT_IN_TEMPLATE", "value": n} for n in given if n not in {*needed, *extra}]
    for name in dict.fromkeys([*needed, *extra]):
        for source, known in (("OFFICER", given), ("RECORDS", found), ("PREVIOUS_DOCUMENT", earlier)):
            if known.get(name):
                values[name], sources[name] = known[name], source
                break
    from_case = {"crime_number": case.crime_number, "incident_date": case.incident_date.isoformat(),
                 "station": case.station, "district": case.district, "description": case.description,
                 "officer_name": user.full_name, "username": user.username, "today": date.today().isoformat()}
    must = [n for n in FROM_CASE if n != "description" or n in used]
    if empty := [n for n in must if not from_case[n].strip() or LEFT_IN_TEXT.search(from_case[n])]:
        raise problem("CASE_DETAILS_INCOMPLETE", "Complete the case details first.",
                      [{"name": n, "reason": "EMPTY_OR_PLACEHOLDER"} for n in empty])
    if LEFT_IN_TEXT.search(case.description):
        raise problem("CASE_DETAILS_INCOMPLETE", "The case description still has a placeholder.",
                      [{"name": "description", "reason": "EMPTY_OR_PLACEHOLDER"}])
    if missing := [n for n in needed if n not in values]:
        choices["records_requested"] = [{"value": r, "label": say(r, "EN")} for r in RECORDS.get(kind, ())]
        raise problem("MISSING_FIELDS", "Some details are needed first.", [describe(n, choices.get(n)) for n in missing])
    return Resolved(kind, {**from_case, **values}, sources, warnings)
