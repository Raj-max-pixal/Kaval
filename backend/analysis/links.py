"""Phone to bank account / UPI links: suggested by rules, decided by the officer.

One link is a (phone, account, UPI) combination. Each reason for it is its own row
in phone_account_links, so confirming a suggestion never erases its original basis.
Rejecting applies to the whole link, and a rejected link is never suggested again.
"""

import re
from collections import defaultdict
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.analysis.common import query, result
from backend.analysis.rules import RULES
from backend.audit import Actor, log_audit_event
from backend.db.models import AuditAction, EvidenceFile, LinkSource, PhoneAccountLink
from backend.errors import api_error
from backend.ingestion.parsers import RowError, phone

Key = tuple[str, str | None, str | None]


# --- Suggestions -------------------------------------------------------------
def _caf_kyc(db: Session, case_id: int) -> dict[Key, list[dict[str, Any]]]:
    """CAF number = the statement's registered mobile, and the names match."""
    found: dict[Key, list[dict[str, Any]]] = defaultdict(list)
    for r in query(db, """
            SELECT c.msisdn, c.file_id AS caf_file, c.source_row AS caf_row, c.source_page AS caf_page,
                   s.account_number, s.file_id AS bank_file, s.first_row,
                   (SELECT i.statement_notes -> 'registered_mobile' FROM import_summaries i
                     WHERE i.file_id = s.file_id AND i.rows_imported > 0 LIMIT 1) AS place
              FROM caf_records c JOIN (
                   SELECT file_id, account_number, registered_mobile, account_holder,
                          min(source_row) AS first_row
                     FROM bank_transactions WHERE case_id = :case_id GROUP BY 1, 2, 3, 4) s
                ON s.registered_mobile = c.msisdn AND lower(s.account_holder) = lower(c.subscriber_name)
             WHERE c.case_id = :case_id ORDER BY c.file_id, c.source_row, s.file_id""", case_id=case_id):
        place = r.place or {"row": r.first_row, "page": None}   # files parsed before migration 004
        for citation in ({"file_id": r.caf_file, "row": r.caf_row, "page": r.caf_page},
                         {"file_id": r.bank_file, **place}):
            if citation not in found[r.msisdn, r.account_number, None]:
                found[r.msisdn, r.account_number, None].append(citation)
    return found


def _upi_match(db: Session, case_id: int) -> dict[Key, list[dict[str, Any]]]:
    """The UPI handle is a phone number that appears in this case's CDR or CAF."""
    found: dict[Key, list[dict[str, Any]]] = defaultdict(list)
    for r in query(db, r"""
            SELECT split_part(counterparty_upi, '@', 1) AS phone, counterparty_upi AS upi,
                   file_id, source_row, source_page
              FROM bank_transactions b
             WHERE case_id = :case_id AND counterparty_upi ~ '^[6-9][0-9]{9}@'
               AND split_part(counterparty_upi, '@', 1) IN (
                   SELECT msisdn FROM cdr_records WHERE case_id = :case_id
                   UNION SELECT counterparty FROM cdr_records WHERE case_id = :case_id
                   UNION SELECT msisdn FROM caf_records WHERE case_id = :case_id)
             ORDER BY file_id, source_row""", case_id=case_id):
        citations = found[r.phone, None, r.upi]
        if len(citations) < RULES.max_cited_rows:
            citations.append({"file_id": r.file_id, "row": r.source_row, "page": r.source_page})
    return found


def suggest_links(db: Session, case_id: int, actor: Actor) -> int:
    """Save new suggestions and return how many. Safe to run any number of times."""
    added = 0
    for source, confidence, links in (
            (LinkSource.CAF_KYC, RULES.confidence_caf_kyc, _caf_kyc(db, case_id)),
            (LinkSource.UPI_MATCH, RULES.confidence_upi_match, _upi_match(db, case_id))):
        for key, citations in links.items():
            added += _insert(db, case_id, key, source, confidence, citations, actor)
    db.commit()
    return added


def _insert(db: Session, case_id: int, key: Key, source: LinkSource, confidence: Any,
            citations: list[dict[str, Any]], actor: Actor, notes: str | None = None) -> bool:
    created = db.scalar(insert(PhoneAccountLink).values(
        case_id=case_id, phone_number=key[0], bank_account=key[1], upi_id=key[2], link_source=source,
        confidence=confidence, citations=citations, notes=notes,
        confirmed_by=actor.id if source is LinkSource.IO_CONFIRMED else None,
    ).on_conflict_do_nothing().returning(PhoneAccountLink.id))
    if created:
        log_audit_event(db, AuditAction.LINK_CREATE, actor=actor, case_id=case_id,
                        details={"op": source.value})
    return created is not None


# --- Reading -----------------------------------------------------------------
def list_links(db: Session, case_id: int) -> dict[str, Any]:
    names = dict(db.execute(select(EvidenceFile.id, EvidenceFile.file_name)
                            .where(EvidenceFile.case_id == case_id)).all())
    links: dict[Key, dict[str, Any]] = {}
    for row in db.scalars(select(PhoneAccountLink).where(PhoneAccountLink.case_id == case_id)
                          .order_by(PhoneAccountLink.id).execution_options(populate_existing=True)):
        link = links.setdefault((row.phone_number, row.bank_account, row.upi_id), {
            "id": row.id, "phone_number": row.phone_number, "bank_account": row.bank_account,
            "upi_id": row.upi_id, "status": "REJECTED", "confidence": 0.0, "basis": []})
        if not row.is_rejected:
            link["confidence"] = max(link["confidence"], float(row.confidence))
            if link["status"] != "CONFIRMED":
                link["status"] = ("CONFIRMED" if row.link_source is LinkSource.IO_CONFIRMED
                                  else "SUGGESTED")
        link["basis"].append({
            "source": row.link_source.value, "confidence": float(row.confidence), "notes": row.notes,
            "citations": [{"case_id": case_id, "file_id": c["file_id"], "file_name": names[c["file_id"]],
                           "source_row": c["row"], "source_page": c.get("page")} for c in row.citations]})
    return result("identity_links", case_id, {}, links=list(links.values()))


def active_links(db: Session, case_id: int) -> list[dict[str, Any]]:
    return [x for x in list_links(db, case_id)["links"] if x["status"] != "REJECTED"]


# --- Officer decisions -------------------------------------------------------
def _same_link(row: PhoneAccountLink) -> tuple[Any, ...]:
    return (PhoneAccountLink.case_id == row.case_id, PhoneAccountLink.phone_number == row.phone_number,
            PhoneAccountLink.bank_account.is_not_distinct_from(row.bank_account),
            PhoneAccountLink.upi_id.is_not_distinct_from(row.upi_id))


def _get(db: Session, case_id: int, link_id: int) -> PhoneAccountLink:
    row = db.get(PhoneAccountLink, link_id)
    if row is None or row.case_id != case_id:
        raise api_error(404, "LINK_NOT_FOUND", "No such link in this case.")
    return row


def confirm_link(db: Session, case_id: int, link_id: int, actor: Actor, notes: str | None) -> None:
    row = _get(db, case_id, link_id)
    _confirm(db, case_id, (row.phone_number, row.bank_account, row.upi_id), actor, notes, row.citations)


def add_link(db: Session, case_id: int, actor: Actor, phone_number: str, bank_account: str | None,
             upi_id: str | None, notes: str | None) -> None:
    """A link the officer knows about. Both ends must appear in this case's records,
    which catches typing mistakes: a link to anything else could never match."""
    account = re.sub(r"\s", "", bank_account or "") or None
    upi = (upi_id or "").strip().lower() or None
    if account is None and upi is None:
        raise api_error(422, "ACCOUNT_OR_UPI_NEEDED", "Give a bank account or a UPI ID.")
    try:
        number = phone(phone_number.strip())
    except RowError:
        raise api_error(422, "INVALID_PHONE", "This is not a valid mobile number.") from None
    known = query(db, """
        SELECT EXISTS (SELECT 1 FROM cdr_records WHERE case_id = :case_id AND :phone IN (msisdn, counterparty))
            OR EXISTS (SELECT 1 FROM ipdr_records WHERE case_id = :case_id AND msisdn = :phone)
            OR EXISTS (SELECT 1 FROM caf_records WHERE case_id = :case_id AND :phone IN (msisdn, alternate_number))
            OR EXISTS (SELECT 1 FROM bank_transactions WHERE case_id = :case_id AND registered_mobile = :phone)
               AS phone,
            CAST(:account AS text) IS NULL OR EXISTS (SELECT 1 FROM bank_transactions WHERE case_id = :case_id
                AND :account IN (account_number, counterparty_account)) AS account,
            CAST(:upi AS text) IS NULL OR EXISTS (SELECT 1 FROM bank_transactions WHERE case_id = :case_id
                AND counterparty_upi = :upi) AS upi""",
                  case_id=case_id, phone=number, account=account, upi=upi)[0]
    if not (known.phone and known.account and known.upi):
        raise api_error(422, "NOT_IN_RECORDS", "The phone, account and UPI ID must appear in this case's "
                                               "records.")
    _confirm(db, case_id, (number, account, upi), actor, notes, [])


def _confirm(db: Session, case_id: int, key: Key, actor: Actor, notes: str | None,
             citations: list[dict[str, Any]]) -> None:
    _insert(db, case_id, key, LinkSource.IO_CONFIRMED, RULES.confidence_io_confirmed, citations, actor, notes)
    row = db.scalar(select(PhoneAccountLink).where(
        PhoneAccountLink.case_id == case_id, PhoneAccountLink.phone_number == key[0],
        PhoneAccountLink.bank_account.is_not_distinct_from(key[1]),
        PhoneAccountLink.upi_id.is_not_distinct_from(key[2])).limit(1))
    restored = db.execute(update(PhoneAccountLink).where(*_same_link(row), PhoneAccountLink.is_rejected)
                          .values(is_rejected=False)).rowcount
    if restored:
        log_audit_event(db, AuditAction.LINK_CREATE, actor=actor, case_id=case_id, details={"op": "RESTORE"})
    db.commit()


def reject_link(db: Session, case_id: int, link_id: int, actor: Actor) -> None:
    row = _get(db, case_id, link_id)
    db.execute(update(PhoneAccountLink).where(*_same_link(row)).values(is_rejected=True))
    log_audit_event(db, AuditAction.LINK_REJECT, actor=actor, case_id=case_id)
    db.commit()
