"""Bank transaction tools."""

from bisect import bisect_right
from collections import defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis.common import TXNS, cite_group, ist, limited, money, query, result, txn_event
from backend.analysis.rules import RULES


def rapid_transfers(db: Session, case_id: int,
                    window_minutes: int = RULES.rapid_window_minutes) -> dict[str, Any]:
    """Credits mostly paid out again from the same account within the window.

    Needs clock times, so date-only statements cannot be checked and are counted
    separately instead of being guessed.
    """
    accounts: dict[str, list[Any]] = defaultdict(list)
    for row in query(db, f"WITH {TXNS} SELECT * FROM txns WHERE has_time ORDER BY txn_at, id", case_id=case_id):
        accounts[row.account_number].append(row)
    found = []
    for rows in accounts.values():
        times = [r.txn_at for r in rows]
        for credit in rows:
            if credit.direction != "CREDIT" or credit.amount < RULES.rapid_min_credit:
                continue
            end = bisect_right(times, credit.txn_at + timedelta(minutes=window_minutes))
            debits = [r for r in rows[bisect_right(times, credit.txn_at):end] if r.direction == "DEBIT"]
            out = sum(r.amount for r in debits)
            if debits and out >= RULES.rapid_min_share * credit.amount:
                found.append({
                    "account_number": credit.account_number, "credit_amount": money(credit.amount),
                    "debited_amount": money(out),
                    "share_percent": round(float(out / credit.amount * 100), 1),
                    "minutes_to_last_debit": round(
                        (debits[-1].txn_at - credit.txn_at).total_seconds() / 60, 2),
                    "credit": txn_event(credit), "debits": [txn_event(r) for r in debits]})
    found.sort(key=lambda r: r["credit"]["at"])
    date_only = query(db, f"WITH {TXNS} SELECT count(*) FROM txns WHERE NOT has_time", case_id=case_id)
    return result("rapid_transfers", case_id, {
        "window_minutes": window_minutes, "min_credit": RULES.rapid_min_credit,
        "min_share_percent": int(RULES.rapid_min_share * 100)},
        date_only_rows_not_checked=date_only[0][0], **limited(found))


def round_amount_transfers(db: Session, case_id: int) -> dict[str, Any]:
    rows = query(db, f"""
        WITH {TXNS} SELECT * FROM txns WHERE mod(amount, :unit) = 0 ORDER BY txn_at, id""",
                 case_id=case_id, unit=RULES.round_unit)
    return result("round_amount_transfers", case_id, {"multiple_of": RULES.round_unit},
                  **limited([txn_event(r) for r in rows]))


def money_counterparties(db: Session, case_id: int) -> dict[str, Any]:
    """Who each account paid and was paid by, largest total first."""
    accounts: dict[str, dict[str, dict[Any, dict[str, Any]]]] = {}
    for r in query(db, f"""
            WITH {TXNS} SELECT account_number, direction, counterparty_name AS name,
                   coalesce(counterparty_account, counterparty_upi) AS account, file_id, file_name,
                   sum(amount) AS total, min(txn_at) AS first, max(txn_at) AS last, array_agg(source_row) AS rows
              FROM txns GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, file_id""", case_id=case_id):
        sides = accounts.setdefault(r.account_number, {"CREDIT": {}, "DEBIT": {}})
        item = sides[r.direction].setdefault((r.name, r.account), {
            "name": r.name, "account": r.account, "transactions": 0, "total": 0,
            "first_date": ist(r.first)[:10], "last_date": ist(r.last)[:10], "citations": []})
        item["transactions"] += len(r.rows)
        item["total"] += r.total
        item["first_date"] = min(item["first_date"], ist(r.first)[:10])
        item["last_date"] = max(item["last_date"], ist(r.last)[:10])
        item["citations"].append(cite_group(case_id, r.file_id, r.file_name, r.rows))

    def ranked(items: dict[Any, dict[str, Any]]) -> dict[str, Any]:
        ordered = sorted(items.values(), key=lambda i: (-i["total"], i["name"] or "", i["account"] or ""))
        return limited([{**i, "total": money(i["total"])} for i in ordered])

    return result("money_counterparties", case_id, {}, accounts=[
        {"account": a, "paid_to": ranked(s["DEBIT"]), "received_from": ranked(s["CREDIT"])}
        for a, s in accounts.items()])
