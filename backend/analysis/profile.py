"""Everything the case records say about one phone, account, UPI ID, IMEI or IP."""

import ipaddress
import re
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis import calls as call_tools
from backend.analysis.common import (
    CALLS, SESSIONS, TXNS, cite, cite_group, ist, money, query, result,
)
from backend.analysis.links import list_links
from backend.analysis.transfers import rapid_transfers
from backend.ingestion.parsers import RowError, phone


def read_entity(value: str) -> dict[str, str]:
    """Every way the text could be read. A 10-digit value may be a phone or an account."""
    value = value.strip()
    compact = re.sub(r"\s", "", value)
    kinds: dict[str, str] = {}
    try:
        kinds["PHONE"] = phone(value, any_party=True)
    except RowError:
        pass
    try:
        return {"IP": str(ipaddress.ip_address(compact))}
    except ValueError:
        pass
    if "@" in compact:
        return {"UPI": compact.lower()}
    if re.fullmatch(r"\d{14,16}", compact, re.ASCII):
        kinds["IMEI"] = compact
    if re.fullmatch(r"[A-Za-z0-9*]{4,34}", compact, re.ASCII):
        kinds["BANK_ACCOUNT"] = compact
    return kinds


def _usage(db: Session, case_id: int, table: str, column: str, where: str, value: str) -> list[dict[str, Any]]:
    """Distinct values of a column with their rows. SQL names come from this module only."""
    merged: dict[str, dict[str, Any]] = {}
    for r in query(db, f"""
            WITH {CALLS}, {SESSIONS}
            SELECT {column} AS value, file_id, file_name, min(started_at) AS first, max(started_at) AS last,
                   array_agg(source_row) AS rows
              FROM {table} WHERE {column} IS NOT NULL AND {where} GROUP BY 1, 2, 3 ORDER BY 4""",
                   case_id=case_id, value=value):
        item = merged.setdefault(r.value, {"value": r.value, "records": 0, "first_seen": ist(r.first),
                                           "last_seen": ist(r.last), "citations": []})
        item["records"] += len(r.rows)
        item["last_seen"] = max(item["last_seen"], ist(r.last))
        item["citations"].append(cite_group(case_id, r.file_id, r.file_name, r.rows))
    return sorted(merged.values(), key=lambda i: (-i["records"], i["value"]))


def _for_target(tool: dict[str, Any], number: str) -> dict[str, Any] | None:
    found = next((t for t in tool["targets"] if t["target"] == number), None)
    return found and {k: v for k, v in found.items() if k != "target"}


def _phone(db: Session, case_id: int, number: str) -> dict[str, Any]:
    subscribers = [{
        "name": r.subscriber_name, "guardian_name": r.guardian_name, "address": r.address,
        "alternate_number": r.alternate_number, "email": r.email, "operator": r.operator,
        "activated_on": r.activated_on and r.activated_on.isoformat(),
        "matched_on": "msisdn" if r.msisdn == number else "alternate_number", "citation": cite(r)}
        for r in query(db, """
            SELECT r.*, f.file_name FROM caf_records r JOIN evidence_files f ON f.id = r.file_id
             WHERE r.case_id = :case_id AND :number IN (msisdn, alternate_number)
             ORDER BY r.file_id, r.source_row""", case_id=case_id, number=number)]
    as_target = None
    if top := _for_target(call_tools.top_contacts(db, case_id), number):
        as_target = {
            **top,
            "first_last": _for_target(call_tools.first_last_calls(db, case_id), number),
            "night_calls": _for_target(call_tools.night_calls(db, case_id), number),
            "busiest_days": _for_target(call_tools.busiest_days(db, case_id), number)["days"],
            "activity_spikes": _for_target(call_tools.activity_spikes(db, case_id), number),
            "call_forwarding": _for_target(call_tools.call_forwarding_indicators(db, case_id), number)}
    in_other_cdrs = [
        {"target": target, "calls": groups[number]["calls"], "total_seconds": groups[number]["total_seconds"],
         "first_call": ist(groups[number]["first"]), "last_call": ist(groups[number]["last"]),
         "citations": groups[number]["citations"]}
        for target, groups in call_tools.voice_groups(db, case_id, "counterparty").items() if number in groups]
    mine = "msisdn = :value"
    return {
        "subscribers": subscribers, "as_target": as_target, "in_other_cdrs": in_other_cdrs,
        "devices_in_cdr": _usage(db, case_id, "calls", "imei", mine, number),
        "devices_in_ipdr": _usage(db, case_id, "sessions", "imei", mine, number),
        "public_ips": _usage(db, case_id, "sessions", "host(public_ip)", mine, number)[:20],
        "links": [x for x in list_links(db, case_id)["links"] if x["phone_number"] == number]}


def _money(db: Session, case_id: int, where: str, value: str) -> list[dict[str, Any]]:
    return [{
        "account_number": r.account_number, "account_holder": r.account_holder,
        "registered_mobile": r.registered_mobile, "direction": r.direction, "transactions": len(r.rows),
        "total_amount": money(r.total), "first_date": ist(r.first)[:10], "last_date": ist(r.last)[:10],
        "has_time": r.has_time, "citations": [cite_group(case_id, r.file_id, r.file_name, r.rows)]}
        for r in query(db, f"""
            WITH {TXNS} SELECT account_number, account_holder, registered_mobile, direction, has_time, file_id,
                   file_name, sum(amount) AS total, min(txn_at) AS first, max(txn_at) AS last,
                   array_agg(source_row) AS rows
              FROM txns WHERE {where} GROUP BY 1, 2, 3, 4, 5, 6, 7 ORDER BY file_id, direction""",
                       case_id=case_id, value=value)]


def _account(db: Session, case_id: int, account: str) -> dict[str, Any]:
    rapid = [x for x in rapid_transfers(db, case_id)["items"] if x["account_number"] == account]
    return {
        "own_statement": _money(db, case_id, "account_number = :value", account),
        "in_other_statements": _money(db, case_id, "counterparty_account = :value", account),
        "rapid_transfers": rapid,
        "links": [x for x in list_links(db, case_id)["links"] if x["bank_account"] == account]}


def _upi(db: Session, case_id: int, upi: str) -> dict[str, Any]:
    return {"in_statements": _money(db, case_id, "counterparty_upi = :value", upi),
            "links": [x for x in list_links(db, case_id)["links"] if x["upi_id"] == upi]}


def _imei(db: Session, case_id: int, number: str) -> dict[str, Any]:
    """More than one phone number here means a shared handset, or a changed SIM."""
    return {"phones_in_cdr": _usage(db, case_id, "calls", "msisdn", "imei = :value", number),
            "phones_in_ipdr": _usage(db, case_id, "sessions", "msisdn", "imei = :value", number)}


def _ip(db: Session, case_id: int, address: str) -> dict[str, Any]:
    return {"used_by": _usage(db, case_id, "sessions", "msisdn", "public_ip = CAST(:value AS inet)", address),
            "contacted_by": _usage(db, case_id, "sessions", "msisdn",
                                   "destination_ip = CAST(:value AS inet)", address)}


_READERS = {"PHONE": _phone, "BANK_ACCOUNT": _account, "UPI": _upi, "IMEI": _imei, "IP": _ip}


def suspect_profile(db: Session, case_id: int, number_or_entity: str) -> dict[str, Any]:
    """`profiles` has one entry per reading that is really in the records. If it is
    empty, the records say nothing about this entity, and the answer must say so."""
    profiles = []
    for kind, value in read_entity(number_or_entity).items():
        sections = _READERS[kind](db, case_id, value)
        if any(sections.values()):
            profiles.append({"type": kind, "value": value, **sections,
                             "not_in_records": [name for name, found in sections.items() if not found]})
    return result("suspect_profile", case_id, {"entity": number_or_entity.strip()},
                  found=bool(profiles), profiles=profiles)
