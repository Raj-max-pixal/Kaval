"""Every analysis tool against answer_key.json, through the API."""

from collections import Counter
from datetime import timedelta

import pytest

from backend import data_gen
from backend.analysis.rules import RULES
from backend.tests.conftest import code, new_officer
from backend.tests.test_cases import CaseFolder

SUSPECT, ACCOMPLICE = "9000010001", "9000010002"
CDR = "MSISDN,Direction,Other Party,Date,Time,Duration\n"
BANK = ("Account Number,900100200301\nAccount Holder,Murugan K\nRegistered Mobile,9000010001\n"
        "Txn Date,Narration,Counterparty UPI,Debit,Credit,Balance\n")


@pytest.fixture(params=["case_1", "case_2"])
def case(request, demo):
    return demo[request.param]


@pytest.fixture
def mine(officer):
    return CaseFolder(officer)


def get(case, path, **params):
    officer, url = (case.officer, case.url) if isinstance(case, CaseFolder) else (case["officer"], case["url"])
    response = officer.get(f"{url}/{path}", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["notice"]["code"] == "INDICATOR_TO_VERIFY"
    return body


def want(case):
    return case["expected"]["expected"]


def place(event):
    return {"file": event["citation"]["file_name"], "row": event["citation"]["source_row"]}


def clock(iso):
    assert iso.endswith("+05:30")
    return iso.removesuffix("+05:30")


def by_target(body):
    return {t["target"]: t for t in body["targets"]}


# --- Rules -------------------------------------------------------------------
def test_rules_match_the_answer_key(key):
    assert key["definitions"] == data_gen.DEFINITIONS
    assert timedelta(minutes=RULES.call_window_minutes) == data_gen.CALL_WINDOW
    assert timedelta(minutes=RULES.rapid_window_minutes) == data_gen.RAPID_WINDOW
    assert RULES.rapid_min_credit == data_gen.RAPID_MIN_CREDIT
    assert float(RULES.rapid_min_share) == data_gen.RAPID_MIN_SHARE
    assert RULES.round_unit == data_gen.ROUND_UNIT
    assert f"{RULES.night_start_hour:02d}:00:00 <= start time < {RULES.night_end_hour:02d}:00:00" in (
        key["definitions"]["night_calls"])


# --- Calls -------------------------------------------------------------------
def test_top_contacts_and_busiest_day(case, sql):
    top, days = by_target(get(case, "analysis/top-contacts")), by_target(get(case, "analysis/busiest-days"))
    assert set(top) == set(want(case)["cdr_by_target"])
    for target, expected in want(case)["cdr_by_target"].items():
        assert top[target]["voice_calls"] == expected["voice_calls"]
        assert [{k: c[k] for k in ("phone", "calls", "total_seconds")}
                for c in top[target]["contacts"]] == expected["top_contacts"]
        for contact in top[target]["contacts"]:     # the citations are the calls themselves
            assert sum(g["row_count"] for g in contact["citations"]) == contact["calls"]
            for g in contact["citations"]:
                rows = sql("SELECT DISTINCT counterparty FROM cdr_records WHERE case_id = %s "
                           "AND file_id = %s AND source_row = ANY(%s)", g["case_id"], g["file_id"],
                           g["rows"]).fetchall()
                assert rows == [(contact["phone"],)]
        busiest = days[target]["days"][0]
        assert {k: busiest[k] for k in ("date", "voice_calls")} == expected["busiest_day"]


def test_night_calls(case):
    found = by_target(get(case, "analysis/night-calls"))
    for target, expected in want(case)["cdr_by_target"].items():
        assert found[target]["count"] == expected["night_calls"]["count"]
        assert found[target]["by_date"] == expected["night_calls"]["by_date"]
        assert [place(c) for c in found[target]["items"]] == expected["night_calls"]["citations"]


def test_night_total_is_19_and_4(demo):
    totals = [sum(t["count"] for t in get(demo[c], "analysis/night-calls")["targets"])
              for c in ("case_1", "case_2")]
    assert totals == [19, 4]


def test_night_hours_can_be_changed_and_cross_midnight(demo):
    one = demo["case_1"]
    hours = {h: by_target(get(one, "analysis/night-calls", start_hour=h, end_hour=h + 1))[SUSPECT]["count"]
             for h in range(24)}
    assert sum(hours.values()) == want(one)["cdr_by_target"][SUSPECT]["voice_calls"]
    wrapped = by_target(get(one, "analysis/night-calls", start_hour=22, end_hour=5))[SUSPECT]["count"]
    assert wrapped == sum(hours[h] for h in (22, 23, 0, 1, 2, 3, 4))
    same = one["officer"].get(one["url"] + "/analysis/night-calls", params={"start_hour": 2, "end_hour": 2})
    assert code(same) == (422, "SAME_HOURS")


def test_call_forwarding(case):
    found = by_target(get(case, "analysis/call-forwarding"))
    for target, expected in want(case)["cdr_by_target"].items():
        assert [{"at": clock(e["at"]), "from": e["counterparty"], "forwarded_to": e["forwarded_to"],
                 "citation": place(e)} for e in found[target]["items"]] == expected["call_forwarding"]


def test_unique_repeat_and_first_last(case, sql):
    found = by_target(get(case, "analysis/unique-vs-repeat"))
    ends = by_target(get(case, "analysis/first-last-calls"))
    for target in want(case)["cdr_by_target"]:
        rows = sql("SELECT counterparty, source_row FROM cdr_records WHERE case_id = %s AND msisdn = %s AND "
                   "call_type IN ('VOICE_IN', 'VOICE_OUT') ORDER BY started_at, id",
                   case["case_id"], target).fetchall()
        counts = Counter(r[0] for r in rows)
        assert found[target]["one_time"]["count"] == sum(n == 1 for n in counts.values())
        assert found[target]["repeat"]["count"] == sum(n > 1 for n in counts.values())
        assert ends[target]["first"]["citation"]["source_row"] == rows[0][1]
        assert ends[target]["last"]["citation"]["source_row"] == rows[-1][1]
        contact = counts.most_common(1)[0][0]
        one = by_target(get(case, "analysis/first-last-calls", contact="+91 " + contact))[target]
        assert one["first"]["citation"]["source_row"] == next(r[1] for r in rows if r[0] == contact)


def test_activity_spikes(demo):
    spikes = by_target(get(demo["case_1"], "analysis/activity-spikes"))[SUSPECT]
    assert [(s["date"], s["voice_calls"]) for s in spikes["spikes"]] == [("2026-06-15", 33)]
    assert spikes["daily_average"] == round(537 / 30, 2) < spikes["threshold"] <= 33


# --- Money -------------------------------------------------------------------
def test_rapid_transfers(case):
    found = get(case, "analysis/rapid-transfers")
    assert found["count"] == len(want(case)["rapid_credit_debit"])
    assert [{"account": r["account_number"], "credit_at": clock(r["credit"]["at"]),
             "credit_amount": r["credit_amount"], "debited_amount": r["debited_amount"],
             "credit_citation": place(r["credit"]), "debit_citations": [place(d) for d in r["debits"]]}
            for r in found["items"]] == want(case)["rapid_credit_debit"]
    assert found["date_only_rows_not_checked"] == want(case)["date_only_guard"]["date_only_transactions"]


def test_rapid_window_can_be_changed(demo):
    counts = [get(demo["case_1"], "analysis/rapid-transfers", window_minutes=m)["count"] for m in (5, 12, 240)]
    assert counts == [0, 1, 4]      # 240 minutes also catches the slow decoy transfer


def test_round_amounts(case):
    found, expected = get(case, "analysis/round-amounts"), want(case)["round_amounts"]
    assert found["count"] == expected["count"]
    assert sorted(map(str, map(place, found["items"]))) == sorted(map(str, expected["citations"]))


# --- Identity links ----------------------------------------------------------
def test_suggested_links(case):
    links = get(case, "links")["links"]     # created by the parse step itself
    found = [{"phone_number": x["phone_number"], "bank_account": x["bank_account"], "upi_id": x["upi_id"],
              "link_source": b["source"], "citations": [
                  {"file": c["file_name"], "row": c["source_row"]} for c in b["citations"]]}
             for x in links for b in x["basis"]]
    assert sorted(found, key=str) == sorted(want(case)["identity_links"], key=str)
    assert {x["status"] for x in links} == {"SUGGESTED"}


def linked_case(mine):
    mine.put("caf.csv", "Mobile Number,Subscriber Name\n9000010001,MURUGAN K\n9000010002,Selvam\n")
    mine.put("cdr.csv", CDR + "9000010001,OUT,9000010003,14/06/2026,10:00:00,60\n"
                              "9000010001,OUT,9000010003,15/06/2026,00:05:00,60\n")
    mine.put("bank.csv", BANK + "14/06/2026 10:10:00,a,,,20000,20000\n"
                                "14/06/2026 10:12:00,b,shop@demoupi,500,,19500\n")
    assert {r["outcome"] for r in mine.parse(*mine.scan().values())} == {"PARSED"}
    return mine


def test_reject_confirm_and_manual_links(mine, sql):
    case = linked_case(mine)
    link = get(case, "links")["links"][0]
    assert link["basis"][0]["citations"][1]["source_row"] == 3      # the "Registered Mobile" line
    assert get(case, "analysis/call-to-cash")["count"] == 2

    post = lambda path, body=None: case.officer.post(f"{case.url}/links{path}", json=body or {})  # noqa: E731
    assert post(f"/{link['id']}/reject").json()["links"][0]["status"] == "REJECTED"
    assert get(case, "analysis/call-to-cash")["count"] == 0
    assert post("/suggest").json()["links"][0]["status"] == "REJECTED"     # not suggested again

    confirmed = post(f"/{link['id']}/confirm", {"notes": "Checked with bank"}).json()["links"]
    assert len(confirmed) == 1 and confirmed[0]["status"] == "CONFIRMED" and confirmed[0]["confidence"] == 1
    assert [b["source"] for b in confirmed[0]["basis"]] == ["CAF_KYC", "IO_CONFIRMED"]
    assert get(case, "analysis/call-to-cash")["count"] == 2

    assert post("", {"phone_number": "+91 90000 10003", "upi_id": "Shop@DemoUPI"}).status_code == 201
    added = get(case, "links")["links"][-1]
    assert (added["phone_number"], added["upi_id"], added["status"]) == (
        "9000010003", "shop@demoupi", "CONFIRMED")
    for body, error in (({"phone_number": "9000010001"}, "ACCOUNT_OR_UPI_NEEDED"),
                        ({"phone_number": "123", "bank_account": "900100200301"}, "INVALID_PHONE"),
                        ({"phone_number": "9000019999", "bank_account": "900100200301"}, "NOT_IN_RECORDS"),
                        ({"phone_number": "9000010001", "bank_account": "111"}, "NOT_IN_RECORDS")):
        assert code(post("", body)) == (422, error)
    actions = [r[0] for r in sql("SELECT action::text FROM audit_logs WHERE case_id = %s AND action::text "
                                 "LIKE 'LINK%%' ORDER BY id", case.info["id"]).fetchall()]
    assert actions == ["LINK_CREATE", "LINK_REJECT", "LINK_CREATE", "LINK_CREATE", "LINK_CREATE"]


def test_links_of_another_case_cannot_be_used(demo, mine):
    foreign = get(demo["case_1"], "links")["links"][0]["id"]
    for action in ("confirm", "reject"):
        response = mine.officer.post(f"{mine.url}/links/{foreign}/{action}", json={})
        assert code(response) == (404, "LINK_NOT_FOUND")


# --- Call-to-Cash ------------------------------------------------------------
def test_call_to_cash(case):
    found = get(case, "analysis/call-to-cash")
    assert [{"transaction": {"at": clock(m["transaction"]["at"]), "direction": m["transaction"]["direction"],
                             "amount": m["transaction"]["amount"], "citation": place(m["transaction"])},
             "calls": sorted(({"at": clock(c["at"]), "msisdn": c["msisdn"], "counterparty": c["counterparty"],
                               "minutes_from_transaction": c["minutes_from_transaction"],
                               "citation": place(c)} for c in m["calls"]), key=str),
             "ip_sessions": [{"public_ip": s["public_ip"], "public_port": s["public_port"],
                              "citation": place(s)} for s in m["ip_sessions"]]}
            for m in found["matches"]] == [{**m, "calls": sorted(m["calls"], key=str)}
                                           for m in want(case)["call_to_cash"]]
    assert found["date_only_rows_not_matched"] == want(case)["date_only_guard"]["date_only_transactions"]


def test_call_to_cash_counts_are_8_and_2(demo):
    assert [get(demo[c], "analysis/call-to-cash")["count"] for c in ("case_1", "case_2")] == [8, 2]


def test_date_only_rows_never_match(demo, mine):
    trap = want(demo["case_1"])["date_only_guard"]
    assert trap["wrong_matches_if_dates_are_read_as_midnight"] == 7 and trap["expected_call_matches"] == 0
    events = get(demo["case_1"], "timeline", kind="TRANSACTION")["events"]
    date_only = [e for e in events if not e["has_time"]]
    assert len(date_only) == 25
    assert all(e["at"] is None and e["related_ids"] == [] and e["linked_phones"] for e in date_only)

    mine.put("cdr.csv", CDR + "9000010001,OUT,9000010003,15/06/2026,00:05:00,60\n")
    mine.put("caf.csv", "Mobile Number,Subscriber Name\n9000010001,Murugan K\n")
    mine.put("bank.csv", BANK + "15/06/2026,a,,,20000,20000\n15/06/2026,b,,20000,,0\n")
    mine.parse(*mine.scan().values())
    assert get(mine, "links")["links"] and get(mine, "analysis/call-to-cash")["count"] == 0
    assert get(mine, "analysis/rapid-transfers")["count"] == 0


# --- Timeline ----------------------------------------------------------------
def test_timeline_has_everything_once_in_order(case, sql):
    events, cursor = [], None
    while True:
        page = get(case, "timeline", limit=97, **({"cursor": cursor} if cursor else {}))
        events += page["events"]
        if not (cursor := page["next_cursor"]):
            break
    counts = want(case)["record_counts"]
    assert Counter(e["kind"] for e in events) == {
        "CALL": counts["CDR"], "IP_SESSION": counts["IPDR"], "TRANSACTION": counts["BANK_STATEMENT"]}
    assert len({e["id"] for e in events}) == len(events)
    order = [e["at"] or e["date"] + "T00:00:00+05:30" for e in events]
    assert order == sorted(order)
    related = {e["id"]: e["related_ids"] for e in events if e.get("related_ids")}
    matches = get(case, "analysis/call-to-cash")["matches"]
    assert set(related) == {m["transaction"]["id"] for m in matches}
    everything = {i for k, v in related.items() for i in (k, *v)}
    assert {e["id"] for e in get(case, "timeline", matched_only=True)["events"]} == everything


def test_timeline_filters(demo):
    one = demo["case_1"]
    day = get(one, "timeline", date_from="2026-06-14", date_to="2026-06-14")["events"]
    assert day and {(e["at"] or e["date"])[:10] for e in day} == {"2026-06-14"}
    assert not day[0]["has_time"]       # date-only rows open the day
    phone = get(one, "timeline", phone=ACCOMPLICE)["events"]
    assert all(ACCOMPLICE in (e["msisdn"], e["counterparty"]) for e in phone if e["kind"] == "CALL")
    assert all(ACCOMPLICE in {p["phone_number"] for p in e["linked_phones"]}
               for e in phone if e["kind"] == "TRANSACTION")
    assert {e["kind"] for e in phone} == {"CALL", "TRANSACTION"}
    for cursor in ("x", "2026-06-14~0~1", "2026-06-14T00:00:00+05:30~0~99999999999999999999"):
        response = one["officer"].get(one["url"] + "/timeline", params={"cursor": cursor})
        assert code(response) == (422, "BAD_CURSOR")


# --- Profile -----------------------------------------------------------------
def test_suspect_profile(demo):
    body = get(demo["case_1"], "analysis/profile", entity="+91 90000 10001")
    profile = body["profiles"][0]
    assert body["found"] and profile["type"] == "PHONE" and profile["not_in_records"] == ["in_other_cdrs"]
    assert [s["name"] for s in profile["subscribers"]] == ["Murugan K"]
    assert profile["as_target"]["voice_calls"] == 537 and profile["as_target"]["night_calls"]["count"] == 19
    assert [d["value"] for d in profile["devices_in_cdr"]] == [data_gen.SHARED_IMEI]
    assert [x["bank_account"] for x in profile["links"]] == [data_gen.MULE_ACCOUNT]

    account = get(demo["case_1"], "analysis/profile", entity=data_gen.MULE_ACCOUNT)["profiles"][0]
    assert account["type"] == "BANK_ACCOUNT" and len(account["rapid_transfers"]) == 3
    assert {s["direction"]: s["transactions"] for s in account["own_statement"]}["CREDIT"] == 4
    handset = get(demo["case_2"], "analysis/profile", entity=data_gen.SHARED_IMEI)["profiles"][0]
    assert [p["value"] for p in handset["phones_in_cdr"]] == [data_gen.SUSPECT_2]
    used = get(demo["case_1"], "analysis/profile", entity=data_gen.SHARED_IP)["profiles"][0]["used_by"]
    assert [(u["value"], u["records"]) for u in used] == [(SUSPECT, 3)]
    upi = get(demo["case_1"], "analysis/profile", entity=data_gen.ACCOMPLICE_UPI)["profiles"][0]
    assert upi["in_statements"][0]["total_amount"] == "45000.00"


def test_unknown_entity_is_reported_as_not_found(demo):
    for entity in ("9999999999", "nobody@upi", "10.9.9.9", "hello world", "';--", "%%%"):
        body = get(demo["case_1"], "analysis/profile", entity=entity)
        assert body["found"] is False and body["profiles"] == []


# --- Cross-case graph --------------------------------------------------------
def graph(officer, **params):
    return officer.get("/graph/cross-case", params=params).json()


def test_graph_matches_the_answer_key(demo, key):
    names = {demo[c]["case_id"]: c for c in demo}
    body = graph(demo["case_1"]["officer"])
    nodes = {n["label"]: n for n in body["nodes"] if n["type"] != "CASE"}
    shared = {e["value"]: e for e in key["cross_case"]["shared_entities"]}
    assert set(nodes) == set(shared) and body["harmless_hidden"] == 2
    assert body["shared_count"] == len(shared) and body["shared_cut"] is False
    assert {n["label"] for n in body["nodes"] if n["type"] == "CASE"} == {"CR/104/2026", "CR/119/2026"}
    for value, node in nodes.items():
        assert node["type"] == shared[value]["type"]
        assert node["strength"] == ("WEAK" if node["type"] == "IP" else "STRONG")
        edges = [e for e in body["edges"] if e["target"] == node["id"]]
        found = {names[e["found_in"][0]["case_id"]]: sorted(
            (g["file_name"], g["field"], g["row_count"], g["rows"][0]) for g in e["found_in"]) for e in edges}
        assert found == {case: sorted((h["file"], h["field"], h["rows"], h["first_row"]) for h in hits)
                         for case, hits in shared[value]["found_in"].items()}
    ip_edges = [e for e in body["edges"] if e["target"] == "ip:" + data_gen.SHARED_IP]
    assert [len(e["sessions_to_confirm"]) for e in ip_edges] == [3, 2]
    assert all(s["public_port"] and s["from"] and s["to"] for e in ip_edges for s in e["sessions_to_confirm"])


def test_harmless_overlaps_are_labelled(demo, key):
    nodes = {n["label"]: n for n in graph(demo["case_1"]["officer"], include_harmless=True)["nodes"]}
    harmless = {v: n["reason"] for v, n in nodes.items() if n.get("strength") == "HARMLESS"}
    assert harmless == {"AD-DEMOBK": "SMS_SENDER_ID", "192.0.2.53": "DNS_SERVER"}
    assert set(harmless) == {e["value"] for e in key["cross_case"]["harmless_overlaps"]}


def test_graph_never_uses_other_officers_cases(demo, admin):
    """A second officer with the same suspect number sees no link to the demo cases."""
    other = CaseFolder(new_officer(admin))
    other.add("cdr.csv", CDR + f"{SUSPECT},IN,{ACCOMPLICE},14/06/2026,10:00:00,5\n")
    body = graph(other.officer)
    assert [n["case_id"] for n in body["nodes"]] == [other.info["id"]] and body["edges"] == []
    assert len([n for n in graph(demo["case_1"]["officer"])["nodes"] if n["type"] == "CASE"]) == 2


def test_graph_keeps_the_strongest_links_when_there_are_too_many(admin):
    officer = new_officer(admin)
    for _ in range(2):
        case = CaseFolder(officer)
        case.add("cdr.csv", "MSISDN,Direction,Other Party,Date,Time,Duration,IMEI\n" + "".join(
            f"9000010001,OUT,90001{n:05d},14/06/2026,10:00:00,5,{data_gen.SHARED_IMEI}\n" for n in range(250)))
    body = graph(officer)
    entities = [n for n in body["nodes"] if n["type"] != "CASE"]
    assert (body["shared_count"], body["shared_cut"], len(entities)) == (252, True, 200)
    assert [n["label"] for n in entities[:2]] == [data_gen.SHARED_IMEI, SUSPECT]
    assert {e["target"] for e in body["edges"]} == {n["id"] for n in entities}


# --- Safety ------------------------------------------------------------------
def test_overlapping_exports_are_counted_once(mine):
    calls = [f"9000010001,OUT,900001000{n},14/06/2026,1{n}:00:00,60\n" for n in range(2, 6)]
    mine.put("a.csv", CDR + "".join(calls[:3]))
    mine.put("b.csv", CDR + "".join(calls[1:]))
    mine.parse(*mine.scan().values())
    assert get(mine, "analysis/top-contacts")["targets"][0]["voice_calls"] == 4
    assert len(get(mine, "timeline")["events"]) == 4


def test_empty_case_and_audit(mine, sql):
    for path in ("top-contacts", "busiest-days", "night-calls", "first-last-calls", "unique-vs-repeat",
                 "activity-spikes", "call-forwarding"):
        assert get(mine, "analysis/" + path)["targets"] == []
    for path in ("analysis/rapid-transfers", "analysis/round-amounts", "analysis/call-to-cash"):
        assert get(mine, path)["count"] == 0
    get(mine, "analysis/profile", entity=SUSPECT)
    rows = sql("SELECT details->>'op', audit_logs::text FROM audit_logs WHERE case_id = %s "
               "AND details ? 'op'", mine.info["id"]).fetchall()
    assert len(rows) == 11 and ("SUSPECT_PROFILE" in {r[0] for r in rows})
    assert not any(SUSPECT in r[1] for r in rows)
