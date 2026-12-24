"""'Generate notice to Airtel', 'create case summary report': requests to make a document.

Fixed rules decide this, never the language model, so a wrong guess by the model cannot
create an official letter. The document itself is made by the same code as the endpoint.
"""

import re
from datetime import date
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.analysis.common import query
from backend.chat.facts import Facts, asks_for_law, normalise
from backend.chat.templates import day
from backend.chat.tools import Reply
from backend.db.models import Case, ChatLanguage, DocumentFormat, DocumentType, User
from backend.docs.fields import FIELDS, known_operator
from backend.docs.service import generate

_EMAIL = re.compile(r"\be-?mails?\b|\bmail\b|மின்னஞ்சல்|minnanjal", re.IGNORECASE)
_LETTER = re.compile(r"\bletters?\b|\bnotices?\b|\brequisitions?\b|\brequest\s+to\b|கடித|நோட்டீஸ்|அறிவிப்பு|kad[ih]+dh?a\w*|kadidham",
                     re.IGNORECASE)
_REPORT = re.compile(r"\breports?\b|\bcase summary\b|அறிக்கை|\barikkai", re.IGNORECASE)
_CASE_REPORT = re.compile(r"\b(?:case|investigation|summary|final|full|status)\s+(?:summary\s+)?report\b|\bcase summary\b|"
                          r"(?:விசாரணை|வழக்கு)\S*\s+(?:சுருக்க\S*\s+)?அறிக்கை", re.IGNORECASE)
_MAKE = re.compile(r"\b(?:generate|create|draft|prepare|make|write|compose|produce)\b|\bready\s+(?:pann\w*|sei\w*)|uruvaak\w*|"
                   r"thayaar\w*|thayar\w*|\bezhudh\w*|\beludh\w*|\b(?:create|generate|draft|prepare)\s+pann\w*|உருவாக்க|"
                   r"தயார்|தயாரி|எழுது|எழுதவும்|எழுதித்", re.IGNORECASE)
_WANT = re.compile(r"\b(?:need|want|give|send|get)\b|\bvenum\b|\bvendum\b|\bkudu\w*|\banupp\w*|\bpodu\w*|வேண்டும்|கொடு|அனுப்ப",
                   re.IGNORECASE)
# Questions about a document, and refusals, must never create one.
_NOT_NOW = re.compile(r"^\s*(?:did|does|do\s+(?:we|i|they)|was|were|has|have|is|are|who|when|which|what|why|how|where)\b|"
                      r"\b(?:don'?t|do\s+not|never|without|no\s+need)\b|வேண்டாம்|\bvenda(?:m|aam)?\b|\bvendaam\b|"
                      r"\b(?:yaar|yaaru|eppo|epdi|eppadi|yen)\b|(?<![\u0B80-\u0BFF])(?:யார்|யாரு|எப்போது|எப்படி|ஏன்)", re.IGNORECASE)

_TELECOM = re.compile(r"telecom|\boperators?\b|service provider|தொலைத்தொடர்பு|\bnodal\b", re.IGNORECASE)
_BANK = re.compile(r"\bbanks?\b|வங்கி|\bvangi", re.IGNORECASE)
_BANKS = {"State Bank of India": r"\bsbi\b|state bank of india", "HDFC Bank": r"\bhdfc\b", "ICICI Bank": r"\bicici\b",
          "Axis Bank": r"\baxis bank\b", "Canara Bank": r"\bcanara\b", "Indian Overseas Bank": r"\biob\b|indian overseas",
          "Indian Bank": r"\bindian bank\b", "Punjab National Bank": r"\bpnb\b|punjab national",
          "Union Bank of India": r"union bank", "Bank of Baroda": r"bank of baroda", "Kotak Mahindra Bank": r"\bkotak\b",
          "Karur Vysya Bank": r"\bkvb\b|karur vysya", "City Union Bank": r"city union"}
_IN_TAMIL = re.compile(r"\bin tamil\b|\btamil\s*(?:la|letter|report|version|notice)|தமிழில்|தமிழ்\s", re.IGNORECASE)
_IN_ENGLISH = re.compile(r"\bin english\b|\benglish\s*(?:la|letter|report|version|notice)|ஆங்கில", re.IGNORECASE)
_BOTH = re.compile(r"both languages|bilingual|tamil (?:and|&|\+|um) english|english (?:and|&|\+|um) tamil|இரு மொழி|"
                   r"rendu (?:language|mozhi)", re.IGNORECASE)
_WORD = re.compile(r"\bdocx?\b|\bword\b", re.IGNORECASE)
_PDF = re.compile(r"\bpdf\b", re.IGNORECASE)


def asks_for_document(question: str) -> str | None:
    """EMAIL, LETTER or REPORT, only for a clear request to make one."""
    text = normalise(question)
    if _NOT_NOW.search(text):
        return None
    make, want = _MAKE.search(text), _WANT.search(text)
    if not make and not want:
        return None
    if _EMAIL.search(text):
        return "EMAIL"
    if _LETTER.search(text):
        return "LETTER"
    # அறிக்கை also means a bank statement, and "give me a report" is vague: both need a clearer request.
    if _CASE_REPORT.search(text) or (make and _REPORT.search(text) and not _BANK.search(text)):
        return "REPORT"
    return None


def read_request(question: str, wanted: str, facts: Facts, language: ChatLanguage) -> dict[str, Any]:
    """The request as POST /cases/{id}/generate takes it. Names from the case are added in make_document()."""
    text, fields = normalise(question), {}
    if phones := [p for p in facts.of_kind("PHONE") if len(p) == 10]:
        fields["phone_numbers"] = phones
    accounts = [next(e[k] for k in ("UPI", "BANK_ACCOUNT") if k in e) for e in facts.entities
                if "PHONE" not in e and {"UPI", "BANK_ACCOUNT"} & set(e)]
    if accounts:
        fields["account_number"] = accounts[0]
    if operator := known_operator(text):
        fields["operator"] = operator
    if bank := next((name for name, p in _BANKS.items() if re.search(p, text, re.IGNORECASE)), None):
        fields["bank_name"] = bank
    if facts.dates:
        fields.update(period_from=facts.dates[0].isoformat(), period_to=min(facts.dates[1], max(date.today(), facts.dates[0])).isoformat())
    request: dict[str, Any] = {"document_type": {"REPORT": "REPORT", "EMAIL": "EMAIL_DRAFT"}.get(wanted), "fields": fields}
    request["language"] = ("BOTH" if _BOTH.search(text) else "TA" if _IN_TAMIL.search(text) else "EN" if _IN_ENGLISH.search(text)
                           else "TA" if language is ChatLanguage.TA else "EN")
    if wanted != "EMAIL" and bool(_WORD.search(text)) != bool(_PDF.search(text)):
        request["formats"] = ["DOCX" if _WORD.search(text) else "PDF"]
    return request


def _mentioned(names: list[str], text: str) -> str | None:
    text = text.casefold()
    return next((n for n in sorted(filter(None, names), key=len, reverse=True) if n.casefold() in text), None)


def _recipient(db: Session, case: Case, question: str, request: dict[str, Any]) -> str | None:
    """TELECOM or BANK. None if the question names neither, or both."""
    fields, text = request["fields"], normalise(question)
    operators = [r[0] for r in query(db, "SELECT DISTINCT operator FROM caf_records WHERE case_id = :id", id=case.id)]
    banks = [r[0] for r in query(db, """SELECT DISTINCT bank_name FROM bank_transactions b JOIN cases c ON c.id = b.case_id
                                        WHERE c.owner_id = :owner""", owner=case.owner_id)]
    if name := _mentioned(operators, text):
        fields["operator"] = name
    if name := _mentioned(banks, text):
        fields["bank_name"] = name
    telecom = "operator" in fields or bool(_TELECOM.search(text))
    bank = "bank_name" in fields or bool(_BANK.search(text))
    if not telecom and not bank:
        telecom, bank = "phone_numbers" in fields, "account_number" in fields
        if telecom == bank and re.search(r"\b(?:cdr|caf|ipdr|statement)\b", text, re.IGNORECASE):
            bank = bool(re.search(r"\bstatement\b", text, re.IGNORECASE))
            telecom = bool(re.search(r"\b(?:cdr|caf|ipdr)\b", text, re.IGNORECASE))
    return None if telecom == bank else "TELECOM" if telecom else "BANK"


def make_document(db: Session, case: Case, reply: Reply, request: dict[str, Any], question: str) -> dict[str, Any]:
    """Creates the document, or says what is missing. Returns what chat_messages keeps."""
    fields, unused = request["fields"], []
    if request["document_type"] != "REPORT":
        to = _recipient(db, case, question, request)
        if to is None:
            reply.kind = "NEEDS_DETAIL"
            reply.add("doc_recipient")
            return {"request": request, "missing": ["recipient_type"], "documents": []}
        if request["document_type"] == "EMAIL_DRAFT":
            request["recipient_type"] = to
        else:
            request["document_type"] = f"{to}_LETTER"
        drop = ("bank_name", "account_number") if to == "TELECOM" else ("operator", "phone_numbers")
    else:
        drop = tuple(fields)        # a report always covers the whole case
    for name in drop:
        if name in fields:
            value = fields.pop(name)
            unused.append(", ".join(value) if isinstance(value, list) else day(value) if name.startswith("period") else value)

    try:
        made = generate(db, case, db.get_one(User, case.owner_id), DocumentType(request["document_type"]),
                        recipient_type=request.get("recipient_type"), language=request["language"],
                        formats=[DocumentFormat(f) for f in request.get("formats", [])] or None, typed=fields)
    except HTTPException as error:
        detail = error.detail
        missing = [f["name"] for f in detail.get("fields", [])] if detail["code"] == "MISSING_FIELDS" else []
        reply.kind = "NEEDS_DETAIL" if missing else "DOCUMENT_FAILED"
        if missing:
            column = 2 if reply.language is ChatLanguage.TA else 1
            reply.add("doc_missing")
            for f in detail["fields"]:
                options = ", ".join(c["value"] for c in f["choices"][:8])
                reply.lines.append(f"• {FIELDS[f['name']][column]}" + (f" ({options})" if options else ""))
            reply.add("doc_form")
        else:
            reply.add("doc_failed", reason=detail["message"])
        return {"request": request, "missing": missing, "problem": detail["code"], "documents": []}

    reply.kind = "DOCUMENT"
    first = made["documents"][0]
    reply.add("doc_made", title=first["title"], version=first["version"])
    for d in made["documents"]:
        reply.lines.append(f"• {d['format']}: {d['file_name']}")
    printed = {f["name"]: f["value"] for f in made["fields"]}
    if about := printed.get("phone_numbers") or printed.get("account_number"):
        reply.add("doc_about", about=", ".join(about) if isinstance(about, list) else about,
                  start=day(printed["period_from"]), end=day(printed["period_to"]))
    for w in made["warnings"]:
        reply.add("doc_" + w["code"], value=w["value"])
    if unused:
        reply.add("not_applied", what=", ".join(unused))
    if request["document_type"] != "REPORT":
        if asks_for_law(question):
            reply.add("doc_law")
        reply.add("doc_check_email" if request["document_type"] == "EMAIL_DRAFT" else "doc_check")
    return {"request": request, "missing": [], "warnings": made["warnings"], "documents": [
        {k: d[k] for k in ("id", "format", "version", "file_name", "download_url")} for d in made["documents"]]}
