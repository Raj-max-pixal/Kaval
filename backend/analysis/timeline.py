"""Call-to-Cash matches and the fused timeline."""

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from itertools import islice
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis.common import (
    CALLS, SESSIONS, TXNS, call_event, query, result, session_event, txn_event,
)
from backend.analysis.links import active_links
from backend.analysis.rules import RULES
from backend.errors import api_error

# Links as a table. Rejected links are never used.
_LINKS = """
links AS (SELECT DISTINCT phone_number, bank_account, upi_id FROM phone_account_links
           WHERE case_id = :case_id AND NOT is_rejected)
"""
_LINKED = """(l.bank_account IN (t.account_number, t.counterparty_account)
              OR l.upi_id = t.counterparty_upi)"""


def _match(db: Session, case_id: int, window_minutes: int) -> dict[int, tuple[list[int], list[int]]]:
    """{transaction id: (call ids, IP session ids)} in time order.

    One pass over each time-sorted list, so 100,000 calls stay fast.
    """
    phones: dict[int, set[str]] = defaultdict(set)
    times: dict[int, datetime] = {}
    for r in query(db, f"""
            WITH {TXNS}, {_LINKS} SELECT t.id, t.txn_at, l.phone_number FROM txns t JOIN links l ON {_LINKED}
             WHERE t.has_time ORDER BY t.txn_at, t.id""", case_id=case_id):
        phones[r.id].add(r.phone_number)
        times[r.id] = r.txn_at
    linked = sorted(set().union(*phones.values()))
    calls = query(db, f"""
        WITH {CALLS} SELECT id, started_at, msisdn, counterparty FROM calls
         WHERE is_voice AND (msisdn = ANY(:linked) OR counterparty = ANY(:linked))
         ORDER BY started_at, id""", case_id=case_id, linked=linked)
    starts, window = [c.started_at for c in calls], timedelta(minutes=window_minutes)
    found: dict[int, tuple[list[int], list[int]]] = {}
    for txn_id, at in times.items():
        near = calls[bisect_left(starts, at - window):bisect_right(starts, at + window)]
        if ids := [c.id for c in near if phones[txn_id] & {c.msisdn, c.counterparty}]:
            found[txn_id] = (ids, [])

    waiting = deque(query(db, f"""
        WITH {SESSIONS} SELECT id, started_at, ended_at, msisdn FROM sessions
         WHERE msisdn = ANY(:linked) AND ended_at IS NOT NULL ORDER BY started_at, id""",
                          case_id=case_id, linked=linked) if found else [])
    open_now: list[Any] = []
    for txn_id, (_, session_ids) in found.items():
        at = times[txn_id]
        while waiting and waiting[0].started_at <= at:
            open_now.append(waiting.popleft())
        open_now = [s for s in open_now if s.ended_at >= at]
        session_ids += [s.id for s in open_now if s.msisdn in phones[txn_id]]
    return found


def _rows(db: Session, case_id: int, table: str, ids: Iterable[int]) -> dict[int, Any]:
    return {r.id: r for r in query(db, f"""
        SELECT r.*, f.file_name FROM {table} r JOIN evidence_files f ON f.id = r.file_id
         WHERE r.case_id = :case_id AND r.id = ANY(:ids)""", case_id=case_id, ids=list(ids))}


def call_to_cash(db: Session, case_id: int,
                 window_minutes: int = RULES.call_window_minutes) -> dict[str, Any]:
    """Transactions with a voice call of a LINKED phone within the window.

    Closeness in time alone is never enough, and date-only rows are never matched.
    """
    found = _match(db, case_id, window_minutes)
    shown = dict(islice(found.items(), RULES.max_items))
    txns = _rows(db, case_id, "bank_transactions", shown)
    calls = _rows(db, case_id, "cdr_records", {i for c, _ in shown.values() for i in c})
    sessions = _rows(db, case_id, "ipdr_records", {i for _, s in shown.values() for i in s})
    ends = _phones_by_end(db, case_id)
    matches = []
    for txn_id, (call_ids, session_ids) in shown.items():
        t = txns[txn_id]
        matches.append({
            "transaction": txn_event(t), "linked_phones": _linked_phones(t, ends),
            "calls": [{**call_event(calls[i]), "minutes_from_transaction": round(
                (calls[i].started_at - t.txn_at).total_seconds() / 60, 2)} for i in call_ids],
            "ip_sessions": [session_event(sessions[i]) for i in session_ids]})
    date_only = query(db, f"WITH {TXNS} SELECT count(*) FROM txns WHERE NOT has_time", case_id=case_id)[0][0]
    return result("call_to_cash", case_id, {"window_minutes": window_minutes}, count=len(found),
                  matches=matches, matches_cut=len(found) > len(matches), date_only_rows_not_matched=date_only)


def _phones_by_end(db: Session, case_id: int) -> dict[str, list[dict[str, Any]]]:
    """{account or UPI: [{phone_number, status, confidence}]}"""
    ends: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for link in active_links(db, case_id):
        for end in filter(None, (link["bank_account"], link["upi_id"])):
            ends[end].append({k: link[k] for k in ("phone_number", "status", "confidence")})
    return ends


def _linked_phones(row: Any, ends: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """`side` says whose phone it is: the statement's account or the other party."""
    found = []
    for side, values in (("ACCOUNT", (row.account_number,)),
                         ("COUNTERPARTY", (row.counterparty_account, row.counterparty_upi))):
        for value in values:
            found += [{"side": side, **p} for p in ends.get(value, [])]
    return found


# --- Timeline ----------------------------------------------------------------
KINDS = ("TRANSACTION", "CALL", "IP_SESSION")   # order for events at the same moment


def _read_cursor(cursor: str) -> tuple[datetime, int, int]:
    try:
        at, rank, row_id = cursor.split("~")
        moment = datetime.fromisoformat(at)
        if moment.tzinfo is None or not 0 <= int(row_id) < 2**63:
            raise ValueError
        return moment, int(rank), int(row_id)
    except ValueError:
        raise api_error(422, "BAD_CURSOR", "Use next_cursor exactly as received.") from None


def timeline(db: Session, case_id: int, *, date_from: date | None = None, date_to: date | None = None,
             kinds: tuple[str, ...] = KINDS, phone: str | None = None, matched_only: bool = False,
             cursor: str | None = None, limit: int = 500) -> dict[str, Any]:
    """Calls, IP sessions and transactions in time order, one page at a time.

    Date-only transactions come first on their day with at = null. Transactions
    carry `related_ids`: the calls and sessions from call_to_cash().
    """
    matches = _match(db, case_id, RULES.call_window_minutes)
    filters, parameters = [], {"case_id": case_id, "limit": limit + 1}
    if date_from:
        filters.append("at >= CAST(:date_from AS date)::timestamp AT TIME ZONE 'Asia/Kolkata'")
        parameters["date_from"] = date_from
    if date_to:
        filters.append("at < (CAST(:date_to AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'")
        parameters["date_to"] = date_to
    if cursor:
        parameters["at"], parameters["rank"], parameters["row_id"] = _read_cursor(cursor)
        filters.append("(at, rank, id) > (:at, :rank, :row_id)")
    call_where = txn_where = session_where = ""
    if phone:
        parameters["phone"] = phone
        call_where = "AND :phone IN (msisdn, counterparty)"
        session_where = "AND msisdn = :phone"
        txn_where = f"AND EXISTS (SELECT 1 FROM links l WHERE l.phone_number = :phone AND {_LINKED})"
    if matched_only:
        parameters["txns_ids"] = list(matches)
        parameters["calls_ids"] = list({i for c, _ in matches.values() for i in c})
        parameters["sessions_ids"] = list({i for _, s in matches.values() for i in s})
        call_where += " AND id = ANY(:calls_ids)"
        txn_where += " AND t.id = ANY(:txns_ids)"
        session_where += " AND id = ANY(:sessions_ids)"
    parts = {
        "TRANSACTION": f"SELECT txn_at AS at, 0 AS rank, t.id FROM txns t WHERE true {txn_where}",
        "CALL": f"SELECT started_at, 1, id FROM calls WHERE true {call_where}",
        "IP_SESSION": f"SELECT started_at, 2, id FROM sessions WHERE true {session_where}",
    }
    chosen = [parts[k] for k in KINDS if k in kinds]
    page = query(db, f"""
        WITH {CALLS}, {TXNS}, {SESSIONS}, {_LINKS},
             events(at, rank, id) AS ({' UNION ALL '.join(chosen)})
        SELECT * FROM events {'WHERE ' + ' AND '.join(filters) if filters else ''}
         ORDER BY at, rank, id LIMIT :limit""", **parameters)
    more, page = len(page) > limit, page[:limit]

    ends = _phones_by_end(db, case_id)
    rows = [_rows(db, case_id, table, [p.id for p in page if p.rank == rank])
            for rank, table in enumerate(("bank_transactions", "cdr_records", "ipdr_records"))]
    events = []
    for p in page:
        row = rows[p.rank][p.id]
        event = (txn_event, call_event, session_event)[p.rank](row)
        if p.rank == 0:
            event["linked_phones"] = _linked_phones(row, ends)
            call_ids, session_ids = matches.get(row.id, ([], []))
            event["related_ids"] = [f"CDR:{i}" for i in call_ids] + [f"IPDR:{i}" for i in session_ids]
        events.append(event)
    last = page[-1] if more else None
    return result("timeline", case_id, {
        "date_from": date_from and date_from.isoformat(), "date_to": date_to and date_to.isoformat(),
        "kinds": [k for k in KINDS if k in kinds], "phone": phone, "matched_only": matched_only,
        "window_minutes": RULES.call_window_minutes, "limit": limit},
        events=events, next_cursor=f"{last.at.isoformat()}~{last.rank}~{last.id}" if last else None)
