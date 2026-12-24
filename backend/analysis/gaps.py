"""What the case records cover, what they are missing, and which row shows it."""

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis.common import TXNS, cite, cite_group, ist, money, query, result, txn_event
from backend.analysis.links import active_links
from backend.analysis.rules import RULES
from backend.analysis.timeline import call_to_cash

_SOURCES = (("CDR", "cdr_records", "msisdn", "started_at"), ("IPDR", "ipdr_records", "msisdn", "started_at"),
            ("BANK_STATEMENT", "bank_transactions", "account_number", "txn_at"))


def record_coverage(db: Session, case_id: int) -> dict[str, Any]:
    """First and last recorded day per phone or account. The records say nothing outside it."""
    records: dict[str, dict[str, Any]] = {name: {} for name, *_ in _SOURCES}
    for name, table, owner, at in _SOURCES:
        for r in query(db, f"""
                SELECT {owner} AS value, r.file_id, f.file_name, min({at}) AS first, max({at}) AS last,
                       array_agg(source_row) AS rows
                  FROM {table} r JOIN evidence_files f ON f.id = r.file_id
                 WHERE r.case_id = :case_id GROUP BY 1, 2, 3 ORDER BY 1, 2""", case_id=case_id):
            first, last = ist(r.first)[:10], ist(r.last)[:10]
            item = records[name].setdefault(r.value, {"first": first, "last": last, "citations": []})
            item["first"], item["last"] = min(item["first"], first), max(item["last"], last)
            item["citations"].append(cite_group(case_id, r.file_id, r.file_name, r.rows))
    caf = [cite_group(case_id, r.file_id, r.file_name, r.rows) for r in query(db, """
        SELECT r.file_id, f.file_name, array_agg(source_row) AS rows
          FROM caf_records r JOIN evidence_files f ON f.id = r.file_id
         WHERE r.case_id = :case_id GROUP BY 1, 2 ORDER BY 1""", case_id=case_id)]
    return result("record_coverage", case_id, {}, records=records, caf=caf)


def account_balance(db: Session, case_id: int, account: str, on: date | None = None) -> dict[str, Any]:
    """The balance printed on the last transaction up to that day. Never carried past the statement."""
    rows = query(db, f"""
        WITH {TXNS} SELECT *, (txn_at AT TIME ZONE 'Asia/Kolkata')::date AS day
          FROM txns WHERE account_number = :account ORDER BY file_id, source_row""",
                 case_id=case_id, account=account)
    # Some banks list newest first, so rows with the same time follow the file's own direction.
    ends: dict[int, list[Any]] = {}
    for r in rows:
        ends.setdefault(r.file_id, [r.txn_at, None])[1] = r.txn_at
    rows.sort(key=lambda r: (r.txn_at, r.file_id,
                             -r.source_row if ends[r.file_id][0] > ends[r.file_id][1] else r.source_row))
    first, last = (rows[0].day, rows[-1].day) if rows else (None, None)
    on = on or last
    before = [r for r in rows if r.day <= on and r.balance is not None] if rows and on <= last else []
    found = before[-1] if before else None
    return result("account_balance", case_id, {"account": account, "date": on and on.isoformat()},
                  statement_from=first and first.isoformat(), statement_to=last and last.isoformat(),
                  balance=found and money(found.balance), transaction=found and txn_event(found),
                  last_transaction=txn_event(rows[-1]) if rows else None)


# --- What next? --------------------------------------------------------------
def case_gaps(db: Session, case_id: int, owner_id: int) -> dict[str, Any]:
    """Missing records, most useful first. Each gap cites the rows that show it."""
    gaps = [*_statements(db, case_id, owner_id), *_phones(db, case_id), *_ip_sessions(db, case_id),
            *_date_only(db, case_id), *_links(db, case_id), *_files(db, case_id)]
    return result("case_gaps", case_id, {}, gaps=gaps)


def record_gaps(db: Session, case_id: int, owner_id: int) -> list[dict[str, Any]]:
    """Only the gaps a letter can close: missing records of a number or an account. Much quicker than case_gaps()."""
    return [*_statements(db, case_id, owner_id), *_phones(db, case_id), *_date_only(db, case_id)]


def _gap(code: str, citations: list[dict[str, Any]], **values: Any) -> dict[str, Any]:
    return {"code": code, "values": values, "citations": citations}


def _statements(db: Session, case_id: int, owner_id: int) -> list[dict[str, Any]]:
    """Large payments whose receiving account has no statement, or one that ended too early.

    Looks at the officer's other cases too: a payment recorded there can show that this
    case's statement stops too soon.
    """
    own = "JOIN cases c ON c.id = b.case_id AND c.owner_id = :owner"
    ends = {r.account: r for r in query(db, f"""
        SELECT DISTINCT ON (account_number) account_number AS account, b.*, f.file_name, c.crime_number
          FROM bank_transactions b {own} JOIN evidence_files f ON f.id = b.file_id
         ORDER BY account_number, txn_at DESC, b.id DESC""", owner=owner_id)}
    here = {r[0] for r in query(db, "SELECT DISTINCT account_number FROM bank_transactions "
                                    "WHERE case_id = :case_id", case_id=case_id)}
    late: dict[str, list[Any]] = defaultdict(list)
    missing: dict[str, list[Any]] = defaultdict(list)
    for r in query(db, f"""
            SELECT b.*, f.file_name, c.crime_number FROM bank_transactions b {own}
              JOIN evidence_files f ON f.id = b.file_id
             WHERE direction = 'DEBIT' AND amount >= :least
               AND (counterparty_account IS NOT NULL OR counterparty_upi IS NOT NULL)
             ORDER BY txn_at, b.id""", owner=owner_id, least=RULES.rapid_min_credit):
        account = r.counterparty_account
        if account in ends:
            if ist(r.txn_at)[:10] > ist(ends[account].txn_at)[:10] and (r.case_id == case_id or account in here):
                late[account].append(r)
        elif r.case_id == case_id:
            missing[account or r.counterparty_upi].append(r)

    def total(rows: list[Any]) -> Any:
        return sum(r.amount for r in rows)

    gaps = [_gap("STATEMENT_ENDS_EARLY", [*map(cite, rows), cite(ends[account])], account=account,
                 amount=money(total(rows)), paid_on=ist(rows[0].txn_at)[:10], paid_last=ist(rows[-1].txn_at)[:10],
                 paid_in=rows[0].crime_number, ends=ist(ends[account].txn_at)[:10])
            for account, rows in sorted(late.items(), key=lambda g: -total(g[1]))]
    for payee, rows in sorted(missing.items(), key=lambda g: -total(g[1])):
        gaps.append(_gap("UPI_ACCOUNT_UNKNOWN" if "@" in payee else "NO_STATEMENT", [cite(r) for r in rows],
                         account=payee, amount=money(total(rows)), count=len(rows),
                         paid_on=ist(rows[0].txn_at)[:10], paid_last=ist(rows[-1].txn_at)[:10]))
    return gaps


def _phones(db: Session, case_id: int) -> list[dict[str, Any]]:
    """Linked and forwarded-to numbers without their own CDR or CAF."""
    seen: dict[str, list[dict[str, Any]]] = {}
    for link in active_links(db, case_id):
        seen.setdefault(link["phone_number"], link["basis"][0]["citations"])
    for r in query(db, """
            SELECT r.*, f.file_name FROM cdr_records r JOIN evidence_files f ON f.id = r.file_id
             WHERE r.case_id = :case_id AND forwarded_to IS NOT NULL ORDER BY started_at, r.id""",
                   case_id=case_id):
        seen.setdefault(r.forwarded_to, [cite(r)])
    gaps = []
    for code, table in (("NO_CDR", "cdr_records"), ("NO_CAF", "caf_records")):
        known = {r[0] for r in query(db, f"SELECT DISTINCT msisdn FROM {table} WHERE case_id = :case_id",
                                     case_id=case_id)}
        gaps += [_gap(code, citations, phone=p) for p, citations in seen.items() if p not in known]
    return gaps


def _ip_sessions(db: Session, case_id: int) -> list[dict[str, Any]]:
    sessions = {s["id"]: s for m in call_to_cash(db, case_id)["matches"] for s in m["ip_sessions"]}
    return [_gap("IP_SUBSCRIBER", [s["citation"] for s in sessions.values()][:RULES.max_cited_rows],
                 count=len(sessions))] if sessions else []


def _date_only(db: Session, case_id: int) -> list[dict[str, Any]]:
    return [_gap("NO_CLOCK_TIMES", [cite_group(case_id, r.file_id, r.file_name, r.rows)],
                 account=r.account_number, count=len(r.rows)) for r in query(db, """
        SELECT account_number, b.file_id, f.file_name, array_agg(source_row) AS rows
          FROM bank_transactions b JOIN evidence_files f ON f.id = b.file_id
         WHERE b.case_id = :case_id AND NOT has_time GROUP BY 1, 2, 3 ORDER BY 1""", case_id=case_id)]


def _links(db: Session, case_id: int) -> list[dict[str, Any]]:
    waiting = [x for x in active_links(db, case_id) if x["status"] == "SUGGESTED"]
    return [_gap("LINKS_NOT_CONFIRMED", [c for x in waiting for c in x["basis"][0]["citations"]],
                 count=len(waiting))] if waiting else []


def _files(db: Session, case_id: int) -> list[dict[str, Any]]:
    unread = query(db, """
        SELECT id, file_name FROM evidence_files
         WHERE case_id = :case_id AND is_present AND status <> 'PARSED' ORDER BY id""", case_id=case_id)
    rejected = query(db, """
        SELECT i.file_id, f.file_name, i.rows_rejected, i.rejections
          FROM import_summaries i JOIN evidence_files f ON f.id = i.file_id
         WHERE f.case_id = :case_id AND f.status = 'PARSED' AND i.rows_imported > 0 AND i.rows_rejected > 0
         ORDER BY i.file_id""", case_id=case_id)
    gaps = [_gap("FILES_NOT_READ", [cite_group(case_id, r.id, r.file_name, []) for r in unread],
                 count=len(unread), files=", ".join(r.file_name for r in unread))] if unread else []
    if rejected:
        gaps.append(_gap("ROWS_REJECTED", [cite_group(case_id, r.file_id, r.file_name,
                                                      [x["row"] for x in r.rejections]) for r in rejected],
                         count=sum(r.rows_rejected for r in rejected)))
    return gaps
