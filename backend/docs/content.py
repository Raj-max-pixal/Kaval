"""What each document says, as simple blocks. The PDF, DOCX and TXT files are all made
from the same blocks, so they cannot say different things."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis.rules import NOTICE
from backend.chat.tools import TOOLS, Context, Reply, default_arguments
from backend.db.models import Case, ChatLanguage, DocumentTemplate, EvidenceFile, FileStatus
from backend.docs.fields import Resolved, fill
from backend.docs.wording import DISCLAIMER, TEXT, say

SECTIONS = ("case_records", "identity_links", "top_contacts", "night_calls", "call_forwarding_indicators",
            "rapid_transfers", "money_counterparties", "call_to_cash", "cross_case_graph", "next_steps")
ROWS_SHOWN = 12


@dataclass
class Block:
    kind: str                               # title, heading, text, lines, items, pairs, table, notice, break
    text: str = ""
    rows: list[Any] = field(default_factory=list)
    head: list[str] = field(default_factory=list)
    widths: list[int] = field(default_factory=list)     # percent


@dataclass
class Stamp:
    """Printed on every document (FR-4.3)."""
    username: str
    at: str                                 # 24-12-2026 18:10:05 IST
    version: int


def _paragraphs(text: str) -> list[Block]:
    return [Block("text", p.strip("\n")) for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]


# --- Report ------------------------------------------------------------------
def _rows(c: dict[str, Any], language: str) -> str:
    if "source_row" in c:
        page = c.get("source_page")
        return say("row_page", language, row=c["source_row"], page=page) if page else str(c["source_row"])
    if not c["row_count"]:
        return say("whole_file", language)
    shown = ", ".join(map(str, c["rows"][:ROWS_SHOWN]))
    return shown if c["row_count"] <= ROWS_SHOWN else say("row_total", language, rows=shown, count=c["row_count"])


class _PaperReply(Reply):
    """The chat's wording, except lines that only make sense on a screen."""

    def text(self, key: str, **values: Any) -> str:
        if "paper_" + key in TEXT:
            return say("paper_" + key, self.language.value, **values)
        return super().text(key, **values)


def report(db: Session, case: Case, files: Iterable[EvidenceFile], found: Resolved, template: DocumentTemplate | None,
           language: str, stamp: Stamp) -> list[Block]:
    v = found.printed(language)
    pairs = [("case_number", v["crime_number"]), ("incident_date", v["incident_date"]), ("station", v["station"]),
             ("district", v["district"])]
    if v["description"].strip():
        pairs.append(("description", v["description"]))
    officer = ", ".join(filter(None, (v["officer_name"], v.get("officer_rank"))))
    pairs += [("generated_by", f"{stamp.username} ({officer})"), ("generated_at", stamp.at), ("version", f"v{stamp.version}")]
    blocks = [Block("title", say("report_title", language)),
              Block("pairs", rows=[(say(k, language), x) for k, x in pairs]),
              Block("notice", NOTICE["ta" if language == "TA" else "en"])]
    if template:
        blocks += [Block("heading", fill(template.subject, v) if template.subject else say("officer_note", language)),
                   *_paragraphs(fill(template.body, v))]

    # The findings are the same checked answers the chat gives, with one numbering for all citations.
    reply = _PaperReply(ChatLanguage(language))
    context = Context(db, case, reply)
    for tool in SECTIONS:
        reply.lines = []
        TOOLS[tool].run(context, default_arguments(tool))
        blocks += [Block("heading", say(tool, language)), Block("lines", rows=list(reply.lines))]

    if reply.citations:
        others = {c["case_id"] for c in reply.citations} - {case.id}
        numbers = {i: n for i, n in db.execute(Case.__table__.select().with_only_columns(Case.id, Case.crime_number)
                                               .where(Case.id.in_(others), Case.owner_id == case.owner_id))} if others else {}
        blocks += [Block("heading", say("cited", language)),
                   Block("table", head=["[n]", say("file", language), say("rows", language)], widths=[8, 42, 50], rows=[
                       [f"[{c['n']}]", c["file_name"] + (f" ({say('of_case', language, case=numbers[c['case_id']])})"
                                                         if c["case_id"] in numbers else ""), _rows(c, language)]
                       for c in reply.citations])]
    blocks += [Block("heading", say("source_files", language)), Block("text", say("source_note", language)),
               Block("table", head=[say(k, language) for k in ("number", "file", "hash", "use")], widths=[6, 29, 53, 12], rows=[
                   [str(n), f.relative_path + ("" if f.is_present else " " + say("GONE", language)), f.sha256_hash,
                    say("PARSED" if f.status is FileStatus.PARSED else "NOT_PARSED", language)]
                   for n, f in enumerate(files, 1)])]
    blocks.append(Block("notice", DISCLAIMER))
    if local := say("disclaimer_local", language):
        blocks.append(Block("text", local))
    return blocks


# --- Letters and emails ------------------------------------------------------
def subject(found: Resolved, template: DocumentTemplate | None, language: str) -> str:
    v = found.printed(language)
    if template and template.subject:
        return fill(template.subject, v)
    return say("subject_" + found.kind, language, crime_number=v["crime_number"])


def _request(found: Resolved, v: dict[str, str], language: str) -> list[Block]:
    """The standard text between the greeting and the signature."""
    blocks = [Block("text", say("opening", language, **v))]
    if v.get("legal_basis"):
        blocks.append(Block("text", say("legal", language, **v)))
    blocks.append(Block("text", say("ask_" + found.kind, language, **v)))
    if found.kind == "TELECOM":
        blocks.append(Block("items", rows=found.values["phone_numbers"]))
    blocks += [Block("text", say("records_heading", language)),
               Block("items", rows=[say(r, language) for r in found.values["records_requested"]])]
    reply = "reply_days" if v.get("reply_within_days") else "reply"
    return blocks + [Block("text", say(k, language, **v)) for k in ("send_as", "preserve", reply, "confidential")]


def _signature(v: dict[str, str], language: str, stamp: Stamp, by_hand: bool) -> Block:
    lines = [say("closing", language), *([""] * 3 if by_hand else [""]), v["officer_name"], v["officer_rank"],
             f"{v['station']}, {v['district']}"]
    if by_hand:
        lines.append(say("signature", language))
    return Block("lines", rows=lines)


def letter(found: Resolved, template: DocumentTemplate | None, language: str, stamp: Stamp) -> list[Block]:
    v = found.printed(language)
    to = [say("nodal_officer" if found.kind == "TELECOM" else "bank_officer", language),
          v["operator" if found.kind == "TELECOM" else "bank_name"], *filter(None, (v.get("recipient_address"),))]
    pairs = [("case_number", v["crime_number"]), ("reference_no", v.get("reference_no")),
             ("generated_by", stamp.username), ("generated_at", stamp.at)]
    return [Block("title", f"{v['station']}, {v['district']}"),
            Block("pairs", rows=[(say(k, language), x) for k, x in pairs if x]),
            Block("lines", rows=[say("to", language) + ":", *to]),
            Block("heading", f"{say('subject', language)}: {subject(found, template, language)}"),
            Block("text", say("salutation", language)),
            *(_paragraphs(fill(template.body, v)) if template else _request(found, v, language)),
            _signature(v, language, stamp, by_hand=True)]


def email(found: Resolved, template: DocumentTemplate | None, language: str, stamp: Stamp) -> list[Block]:
    v = found.printed(language)
    head = [f"{say('to', language)}: {v['recipient_email']}"] if v.get("recipient_email") else []
    head.append(f"{say('subject', language)}: {subject(found, template, language)}")
    name = v["operator" if found.kind == "TELECOM" else "bank_name"]
    return [Block("lines", rows=head),
            Block("lines", rows=[say("nodal_officer" if found.kind == "TELECOM" else "bank_officer", language), name]),
            Block("text", say("salutation", language)),
            *(_paragraphs(fill(template.body, v)) if template else _request(found, v, language)),
            _signature(v, language, stamp, by_hand=False),
            Block("lines", rows=[f"{say(k, language)}: {x}" for k, x in (
                ("case_number", v["crime_number"]), ("reference_no", v.get("reference_no")), ("user", stamp.username),
                ("generated_at", stamp.at)) if x])]


def plain_text(blocks: list[Block]) -> str:
    parts = []
    for b in blocks:
        if b.kind == "items":
            parts.append("\n".join(f"- {x}" for x in b.rows))
        elif b.kind == "pairs":
            parts.append("\n".join(f"{k}: {x}" for k, x in b.rows))
        elif b.kind == "table":
            parts.append("\n".join(" | ".join(r) for r in [b.head, *b.rows]))
        elif b.kind == "lines":
            parts.append("\n".join(b.rows))
        elif b.kind != "break":
            parts.append(b.text)
    return "\n\n".join(parts) + "\n"
