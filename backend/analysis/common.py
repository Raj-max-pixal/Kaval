"""Shared SQL, citations and event shapes.

Tools return plain JSON-ready dicts: times are IST ISO strings, money is a string.
They trust case_id: callers must have checked ownership (OwnCase) first.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row, text
from sqlalchemy.orm import Session

from backend.analysis.rules import NOTICE, RULES

IST = ZoneInfo("Asia/Kolkata")

# When two exports overlap, the same event is in both files. It is counted once,
# from the file scanned first. Identical rows inside one file are all kept. A window
# is one sort, so it stays fast on large files that PostgreSQL has not analysed yet.
def _once(name: str, table: str, same_event: str, extra: str = "") -> str:
    return f"""
{name} AS (
    SELECT * FROM (
        SELECT r.*, f.file_name, {extra}
               min(r.file_id) OVER (PARTITION BY {same_event}) AS first_file_id
          FROM {table} r JOIN evidence_files f ON f.id = r.file_id
         WHERE r.case_id = :case_id) every
     WHERE file_id = first_file_id)
"""


CALLS = _once("calls", "cdr_records", "msisdn, counterparty, call_type, started_at, duration_seconds",
              "r.started_at AT TIME ZONE 'Asia/Kolkata' AS local_at, "
              "r.call_type IN ('VOICE_IN', 'VOICE_OUT') AS is_voice,")
TXNS = _once("txns", "bank_transactions",
             "account_number, txn_at, has_time, direction, amount, balance, reference_no")
SESSIONS = _once("sessions", "ipdr_records", "msisdn, started_at, ended_at, public_ip, public_port, "
                                             "destination_ip, destination_port")


def query(db: Session, sql: str, **parameters: Any) -> list[Row]:
    return list(db.execute(text(sql), parameters))


def ist(value: datetime | None) -> str | None:
    if value is None:
        return None
    # `local_at` columns are already IST clock time without a zone.
    return (value.replace(tzinfo=IST) if value.tzinfo is None else value.astimezone(IST)).isoformat()


def money(value: Any) -> str | None:
    return None if value is None else f"{value:.2f}"


def result(tool: str, case_id: int | None, parameters: dict[str, Any], **content: Any) -> dict[str, Any]:
    return {"tool": tool, "case_id": case_id, "parameters": parameters, "notice": NOTICE, **content}


# --- Citations ---------------------------------------------------------------
def cite(row: Any) -> dict[str, Any]:
    """One exact source row."""
    return {"case_id": row.case_id, "file_id": row.file_id, "file_name": row.file_name,
            "source_row": row.source_row, "source_page": row.source_page}


def cite_group(case_id: int, file_id: int, file_name: str, rows: Iterable[int]) -> dict[str, Any]:
    """Many rows of one file. row_count is exact even when the list is cut."""
    ordered = sorted(rows)
    return {"case_id": case_id, "file_id": file_id, "file_name": file_name, "row_count": len(ordered),
            "rows": ordered[:RULES.max_cited_rows], "rows_cut": len(ordered) > RULES.max_cited_rows}


def limited(items: list[Any]) -> dict[str, Any]:
    """Exact count, with a very long list cut."""
    return {"count": len(items), "items": items[:RULES.max_items], "items_cut": len(items) > RULES.max_items}


# --- Events ------------------------------------------------------------------
def call_event(row: Any) -> dict[str, Any]:
    return {"id": f"CDR:{row.id}", "kind": "CALL", "at": ist(row.started_at), "has_time": True,
            "call_type": row.call_type, "msisdn": row.msisdn, "counterparty": row.counterparty,
            "duration_seconds": row.duration_seconds, "forwarded_to": row.forwarded_to,
            "citation": cite(row)}


def txn_event(row: Any) -> dict[str, Any]:
    """`at` is null for date-only rows, so nobody can treat midnight as a real time."""
    at = ist(row.txn_at)
    return {"id": f"BANK:{row.id}", "kind": "TRANSACTION", "at": at if row.has_time else None,
            "date": at[:10], "has_time": row.has_time, "direction": row.direction,
            "amount": money(row.amount), "account_number": row.account_number,
            "account_holder": row.account_holder, "channel": row.channel,
            "counterparty_name": row.counterparty_name, "counterparty_account": row.counterparty_account,
            "counterparty_upi": row.counterparty_upi, "reference_no": row.reference_no,
            "citation": cite(row)}


def session_event(row: Any) -> dict[str, Any]:
    def ip(value: Any) -> str | None:
        return None if value is None else str(value)
    return {"id": f"IPDR:{row.id}", "kind": "IP_SESSION", "at": ist(row.started_at),
            "ended_at": ist(row.ended_at), "has_time": True, "msisdn": row.msisdn,
            "public_ip": ip(row.public_ip), "public_port": row.public_port,
            "destination_ip": ip(row.destination_ip), "destination_port": row.destination_port,
            "citation": cite(row)}
