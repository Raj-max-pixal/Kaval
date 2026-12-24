"""Call tools. Results are per target: the number a CDR was issued for.

A call between two targets is in both CDRs, so never add targets together.
"""

from collections import defaultdict
from datetime import date, timedelta
from statistics import fmean, pstdev
from typing import Any

from sqlalchemy.orm import Session

from backend.analysis.common import CALLS, call_event, cite_group, ist, limited, query, result
from backend.analysis.rules import RULES


def _targets(db: Session, case_id: int) -> list[str]:
    return [r.msisdn for r in query(
        db, "SELECT DISTINCT msisdn FROM cdr_records WHERE case_id = :case_id ORDER BY 1", case_id=case_id)]


def voice_groups(db: Session, case_id: int, by: str) -> dict[str, dict[Any, dict[str, Any]]]:
    """{target: {key: {calls, total_seconds, first, last, citations}}} for voice calls.

    `by` is a column expression written in this module, never user input.
    """
    groups: dict[str, dict[Any, dict[str, Any]]] = {t: {} for t in _targets(db, case_id)}
    for r in query(db, f"""
            WITH {CALLS}
            SELECT msisdn, {by} AS key, file_id, file_name, count(*) AS calls,
                   sum(duration_seconds) AS seconds, min(local_at) AS first, max(local_at) AS last,
                   array_agg(source_row) AS rows
              FROM calls WHERE is_voice GROUP BY 1, 2, 3, 4 ORDER BY file_id""", case_id=case_id):
        group = groups[r.msisdn].setdefault(
            r.key, {"calls": 0, "total_seconds": 0, "first": r.first, "last": r.last, "citations": []})
        group["calls"] += r.calls
        group["total_seconds"] += r.seconds
        group["first"], group["last"] = min(group["first"], r.first), max(group["last"], r.last)
        group["citations"].append(cite_group(case_id, r.file_id, r.file_name, r.rows))
    return groups


def _contacts(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Most calls first; ties by talk time, then number."""
    ranked = sorted(groups.items(), key=lambda g: (-g[1]["calls"], -g[1]["total_seconds"], g[0]))
    return [{"phone": phone, "calls": g["calls"], "total_seconds": g["total_seconds"],
             "first_call": ist(g["first"]), "last_call": ist(g["last"]), "citations": g["citations"]}
            for phone, g in ranked]


def top_contacts(db: Session, case_id: int, limit: int = 5) -> dict[str, Any]:
    return result("top_contacts", case_id, {"limit": limit}, targets=[
        {"target": target, "voice_calls": sum(g["calls"] for g in groups.values()),
         "contacts": _contacts(groups)[:limit]}
        for target, groups in voice_groups(db, case_id, "counterparty").items()])


def unique_vs_repeat_contacts(db: Session, case_id: int) -> dict[str, Any]:
    """Contacts with exactly one voice call, and contacts with two or more."""
    targets = []
    for target, groups in voice_groups(db, case_id, "counterparty").items():
        contacts = _contacts(groups)
        targets.append({"target": target, "contacts": len(contacts),
                        "one_time": limited([c for c in contacts if c["calls"] == 1]),
                        "repeat": limited([c for c in contacts if c["calls"] > 1])})
    return result("unique_vs_repeat_contacts", case_id, {}, targets=targets)


def busiest_days(db: Session, case_id: int, limit: int = 5) -> dict[str, Any]:
    targets = []
    for target, groups in voice_groups(db, case_id, "local_at::date").items():
        ranked = sorted(groups.items(), key=lambda g: (-g[1]["calls"], g[0]))[:limit]
        targets.append({"target": target, "days": [
            {"date": day.isoformat(), "voice_calls": g["calls"], "citations": g["citations"]}
            for day, g in ranked]})
    return result("busiest_days", case_id, {"limit": limit}, targets=targets)


def activity_spikes(db: Session, case_id: int) -> dict[str, Any]:
    """Days far above the target's own daily average. Days without calls count as 0."""
    periods = {r.msisdn: (r.first, r.last) for r in query(db, f"""
        WITH {CALLS} SELECT msisdn, min(local_at)::date AS first, max(local_at)::date AS last
          FROM calls GROUP BY 1""", case_id=case_id)}
    targets = []
    for target, groups in voice_groups(db, case_id, "local_at::date").items():
        first, last = periods[target]
        days: list[date] = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        counts = [groups[d]["calls"] if d in groups else 0 for d in days]
        average = fmean(counts)
        threshold = max(average + RULES.spike_deviations * pstdev(counts), RULES.spike_min_calls)
        targets.append({
            "target": target, "period": {"from": first.isoformat(), "to": last.isoformat()},
            "daily_average": round(average, 2), "threshold": round(threshold, 2),
            "spikes": [{"date": d.isoformat(), "voice_calls": groups[d]["calls"],
                        "citations": groups[d]["citations"]}
                       for d, n in zip(days, counts) if n >= threshold]})
    return result("activity_spikes", case_id, {
        "deviations": RULES.spike_deviations, "min_calls": RULES.spike_min_calls}, targets=targets)


def night_calls(db: Session, case_id: int, start_hour: int = RULES.night_start_hour,
                end_hour: int = RULES.night_end_hour) -> dict[str, Any]:
    """Voice calls from start_hour:00:00 up to, not including, end_hour:00:00 IST.

    22 to 5 crosses midnight. `by_date` uses the calendar date of each call.
    """
    if not (0 <= start_hour <= 23 and 0 <= end_hour <= 24 and start_hour != end_hour):
        raise ValueError("start_hour must be 0-23, end_hour 0-24, and they must differ")
    inside = (":start_hour <= hour AND hour < :end_hour" if start_hour < end_hour
              else "(hour >= :start_hour OR hour < :end_hour)")
    found: dict[str, list[dict[str, Any]]] = {t: [] for t in _targets(db, case_id)}
    for r in query(db, f"""
            WITH {CALLS}, clock AS (SELECT *, extract(hour FROM local_at) AS hour FROM calls WHERE is_voice)
            SELECT * FROM clock WHERE {inside} ORDER BY started_at, id""",
                   case_id=case_id, start_hour=start_hour, end_hour=end_hour):
        found[r.msisdn].append(call_event(r))
    targets = []
    for target, calls in found.items():
        by_date: dict[str, int] = defaultdict(int)
        for call in calls:
            by_date[call["at"][:10]] += 1
        targets.append({"target": target, "by_date": dict(by_date), **limited(calls)})
    return result("night_calls", case_id, {"start_hour": start_hour, "end_hour": end_hour}, targets=targets)


def first_last_calls(db: Session, case_id: int, contact: str | None = None) -> dict[str, Any]:
    """First and last voice call of each target, optionally with one contact only."""
    ends: dict[str, dict[str, Any]] = {t: {"first": None, "last": None} for t in _targets(db, case_id)}
    only = "AND counterparty = :contact" if contact else ""
    for name, order in (("first", "ASC"), ("last", "DESC")):
        for r in query(db, f"""
                WITH {CALLS} SELECT DISTINCT ON (msisdn) * FROM calls WHERE is_voice {only}
                 ORDER BY msisdn, started_at {order}, id {order}""",
                       case_id=case_id, **({"contact": contact} if contact else {})):
            ends[r.msisdn][name] = call_event(r)
    return result("first_last_calls", case_id, {"contact": contact},
                  targets=[{"target": t, **e} for t, e in ends.items()])


def calls_between(db: Session, case_id: int, phone: str, contact: str) -> dict[str, Any]:
    """Voice calls between two numbers, from each CDR that shows them."""
    groups = voice_groups(db, case_id, "counterparty")
    return result("calls_between", case_id, {"phone": phone, "contact": contact}, targets=[
        {"target": target, **_contacts({other: groups[target][other]})[0]}
        for target, other in ((phone, contact), (contact, phone)) if other in groups.get(target, {})])


def call_forwarding_indicators(db: Session, case_id: int) -> dict[str, Any]:
    found: dict[str, list[dict[str, Any]]] = {t: [] for t in _targets(db, case_id)}
    for r in query(db, f"""
            WITH {CALLS} SELECT * FROM calls
             WHERE call_type = 'CALL_FORWARD' OR forwarded_to IS NOT NULL
             ORDER BY started_at, id""", case_id=case_id):
        found[r.msisdn].append(call_event(r))
    return result("call_forwarding_indicators", case_id, {},
                  targets=[{"target": t, **limited(calls)} for t, calls in found.items()])
