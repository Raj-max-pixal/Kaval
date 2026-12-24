"""Identifiers shared between one officer's own cases.

    STRONG    phone, IMEI, IMSI, bank account, UPI ID, email: points to one user or device
    WEAK      IP address or partly hidden account: needs more proof
    HARMLESS  SMS sender IDs, DNS servers, placeholder values: everyone shares these
"""

import re
from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis.common import cite, cite_group, ist, query, result
from backend.analysis.rules import RULES

# (type, table, column)
_SOURCES = [
    ("PHONE", "cdr_records", "msisdn"), ("PHONE", "cdr_records", "counterparty"),
    ("PHONE", "cdr_records", "forwarded_to"), ("PHONE", "ipdr_records", "msisdn"),
    ("PHONE", "caf_records", "msisdn"), ("PHONE", "caf_records", "alternate_number"),
    ("PHONE", "bank_transactions", "registered_mobile"),
    ("IMEI", "cdr_records", "imei"), ("IMEI", "ipdr_records", "imei"),
    ("IMSI", "cdr_records", "imsi"), ("IMSI", "ipdr_records", "imsi"), ("IMSI", "caf_records", "imsi"),
    ("BANK_ACCOUNT", "bank_transactions", "account_number"),
    ("BANK_ACCOUNT", "bank_transactions", "counterparty_account"),
    ("UPI", "bank_transactions", "counterparty_upi"), ("EMAIL", "caf_records", "email"),
    ("IP", "ipdr_records", "public_ip"), ("IP", "ipdr_records", "destination_ip"),
]

_STRENGTHS = ("STRONG", "WEAK", "HARMLESS")


def _value(kind: str, column: str) -> str:
    return {"IP": f"host({column})", "EMAIL": f"lower({column})"}.get(kind, column)


def _judge(kind: str, value: str, columns: set[str], only_dns: bool) -> tuple[str, str]:
    """(strength, reason code)"""
    if len(set(re.sub(r"\W", "", value))) <= 1:
        return "HARMLESS", "PLACEHOLDER_VALUE"
    if kind == "PHONE" and not value.isdigit():
        return "HARMLESS", "SMS_SENDER_ID"
    if kind == "BANK_ACCOUNT" and re.search(r"[xX*]{2}", value):
        return "WEAK", "PARTLY_HIDDEN_ACCOUNT"
    if kind == "IP":
        if columns == {"destination_ip"}:
            return ("HARMLESS", "DNS_SERVER") if only_dns else ("WEAK", "SHARED_DESTINATION")
        return "WEAK", "IP_NEEDS_PORT_AND_TIME"
    return "STRONG", "EXACT_IDENTIFIER"


REASONS = {
    "EXACT_IDENTIFIER": "The same identifier is recorded in each case. Verify who used it at the time.",
    "IP_NEEDS_PORT_AND_TIME": "Many subscribers can share one public IP. Ask the operator who held this "
                              "IP with this port at this time.",
    "SHARED_DESTINATION": "Both cases contacted this server. Check what service it hosts.",
    "PARTLY_HIDDEN_ACCOUNT": "Part of the number is hidden, so these may be different accounts.",
    "SMS_SENDER_ID": "Company SMS sender ID; sent to many customers.",
    "DNS_SERVER": "Used only for DNS lookups, which every phone makes.",
    "PLACEHOLDER_VALUE": "Not a real identifier.",
}


def cross_case_graph(db: Session, owner_id: int, include_harmless: bool = False) -> dict[str, Any]:
    cases = query(db, "SELECT id, crime_number, station, district FROM cases WHERE owner_id = :owner "
                      "ORDER BY id", owner=owner_id)
    # First find shared values from small per-file summaries, then fetch their rows.
    union = " UNION ALL ".join(
        f"SELECT '{kind}' AS kind, {_value(kind, column)} AS value, '{column}' AS field, r.case_id, r.file_id,"
        f" array_agg(r.source_row) AS rows FROM {table} r JOIN mine ON mine.id = r.case_id"
        f" WHERE {column} IS NOT NULL AND {column}{'::text' if kind == 'IP' else ''} <> ''"
        f" GROUP BY 1, 2, 3, 4, 5"
        for kind, table, column in _SOURCES)
    found: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for r in query(db, f"""
            WITH mine AS (SELECT id FROM cases WHERE owner_id = :owner),
                 seen AS ({union}),
                 shared AS (SELECT kind, value FROM seen GROUP BY 1, 2 HAVING count(DISTINCT case_id) > 1)
            SELECT seen.*, f.file_name, f.sha256_hash FROM seen JOIN shared USING (kind, value)
              JOIN evidence_files f ON f.id = seen.file_id
             ORDER BY kind, value, case_id, file_id, field""", owner=owner_id):
        found[r.kind, r.value].append(r)

    dns = _dns_only(db, owner_id, [value for kind, value in found if kind == "IP"])
    entities, hidden = [], 0
    for (kind, value), rows in found.items():
        strength, reason = _judge(kind, value, {r.field for r in rows}, value in dns)
        if strength == "HARMLESS" and not include_harmless:
            hidden += 1
        else:
            entities.append((kind, value, rows, strength, reason))
    # Strongest first, then in most cases, then rarer kinds before phone numbers.
    entities.sort(key=lambda e: (_STRENGTHS.index(e[3]), -len({r.case_id for r in e[2]}),
                                 e[0] == "PHONE", -sum(len(r.rows) for r in e[2]), e[0], e[1]))
    shown = entities[:RULES.max_graph_entities]
    sessions = _ip_sessions(db, owner_id, [e[1] for e in shown if e[4] == "IP_NEEDS_PORT_AND_TIME"])

    nodes = [{"id": f"case:{c.id}", "type": "CASE", "label": c.crime_number, "case_id": c.id,
              "station": c.station, "district": c.district} for c in cases]
    edges = []
    for kind, value, rows, strength, reason in shown:
        node_id, case_ids = f"{kind.lower()}:{value}", sorted({r.case_id for r in rows})
        nodes.append({"id": node_id, "type": kind, "label": value, "strength": strength,
                      "reason": reason, "explanation": REASONS[reason], "case_ids": case_ids})
        for case_id in case_ids:
            edge = {"id": f"case:{case_id}|{node_id}", "source": f"case:{case_id}", "target": node_id,
                    "strength": strength, "found_in": [
                        {"field": r.field, "sha256_hash": r.sha256_hash,
                         **cite_group(case_id, r.file_id, r.file_name, r.rows)}
                        for r in rows if r.case_id == case_id]}
            if reason == "IP_NEEDS_PORT_AND_TIME":
                here = sessions[value, case_id]
                edge["sessions_to_confirm"] = here[:RULES.max_cited_rows]
                edge["sessions_cut"] = len(here) > RULES.max_cited_rows
            edges.append(edge)
    return result("cross_case_graph", None, {"include_harmless": include_harmless},
                  nodes=nodes, edges=edges, shared_count=len(entities), shared_cut=len(entities) > len(shown),
                  harmless_hidden=hidden)


def _dns_only(db: Session, owner_id: int, ips: list[str]) -> set[str]:
    """IPs that were only ever contacted for DNS lookups."""
    return {r.ip for r in query(db, """
        SELECT host(destination_ip) AS ip FROM ipdr_records r
          JOIN cases c ON c.id = r.case_id AND c.owner_id = :owner
         WHERE destination_ip = ANY(CAST(:ips AS inet[]))
         GROUP BY 1 HAVING bool_and(destination_port IS NOT DISTINCT FROM :dns)""",
                                owner=owner_id, ips=ips, dns=RULES.dns_port)} if ips else set()


def _ip_sessions(db: Session, owner_id: int, ips: list[str]) -> dict[tuple[str, int], list[dict[str, Any]]]:
    """Port and time of each session on a shared public IP: what the operator needs."""
    found: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in query(db, """
            SELECT * FROM (
                SELECT r.*, host(public_ip) AS ip, f.file_name,
                       row_number() OVER (PARTITION BY r.case_id, public_ip ORDER BY started_at, r.id) AS n
                  FROM ipdr_records r JOIN cases c ON c.id = r.case_id AND c.owner_id = :owner
                  JOIN evidence_files f ON f.id = r.file_id
                 WHERE public_ip = ANY(CAST(:ips AS inet[]))) s
             WHERE n <= :most ORDER BY started_at, id""",
                   owner=owner_id, ips=ips, most=RULES.max_cited_rows + 1) if ips else []:
        found[r.ip, r.case_id].append({
            "msisdn": r.msisdn, "public_port": r.public_port, "from": ist(r.started_at),
            "to": ist(r.ended_at), "citation": cite(r)})
    return found
