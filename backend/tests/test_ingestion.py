"""Demo evidence against answer_key.json: every file, row count and rejection.

    python -m pytest backend/tests/test_ingestion.py -v
"""

from collections import Counter

import pytest

TABLES = {"CDR": "cdr_records", "IPDR": "ipdr_records", "CAF": "caf_records",
          "BANK_STATEMENT": "bank_transactions"}


@pytest.fixture(params=["case_1", "case_2"])
def imported(request, demo):
    return demo[request.param]


def test_every_file_status_type_and_hash(imported):
    expected = imported["expected"]["files"]
    assert set(imported["files"]) == set(expected)
    for name, file in imported["files"].items():
        want = expected[name]
        assert (file["sha256_hash"], file["size_bytes"], file["status"], file["record_type"]) == (
            want["sha256"], want["size_bytes"], want["expected_status"], want["record_type"]), name
        assert file["status_reason"] == want.get("reason"), name


def test_every_row_count_and_rejection(imported):
    for name, want in imported["expected"]["files"].items():
        if want["expected_status"] != "READY":
            assert name not in imported["results"]
            continue
        result = imported["results"][name]
        assert result["outcome"] == "PARSED", (name, result["message"])
        assert {k: result["summary"][k] for k in ("rows_read", "rows_imported", "rows_rejected")} == {
            k: want[k] for k in ("rows_read", "rows_imported", "rows_rejected")}, name
        detail = imported["officer"].get(
            f"{imported['url']}/files/{result['file_id']}/imports").json()[0]
        assert [{"row": r["row"], "reason": r["reason"]} for r in detail["rejections"]] == want["rejections"]
        assert all(any(r["cells"].values()) for r in detail["rejections"])  # original cells are kept


def test_database_rows_match(imported, sql):
    case_id, files = imported["case_id"], imported["expected"]["files"]
    counts = {kind: sql(f"SELECT count(*) FROM {table} WHERE case_id = %s", case_id).fetchone()[0]
              for kind, table in TABLES.items()}
    assert counts == imported["expected"]["expected"]["record_counts"]
    for name, want in files.items():
        if "rows_read" not in want:
            continue
        rows = {r[0] for r in sql(f"SELECT source_row FROM {TABLES[want['record_type']]} WHERE file_id = %s",
                                  imported["files"][name]["id"]).fetchall()}
        rejected = {r["row"] for r in want["rejections"]}
        first = want["header_row"] + 1
        assert rows | rejected == set(range(first, first + want["rows_read"])) and not rows & rejected
        if want["record_type"] == "BANK_STATEMENT":
            flags = sql("SELECT DISTINCT has_time FROM bank_transactions WHERE file_id = %s",
                        imported["files"][name]["id"]).fetchall()
            assert flags == [(not want["date_only"],)], name


def test_values_give_the_expected_answers(imported, sql):
    """Counts could match with wrong values, so check real answers too."""
    case_id, expected = imported["case_id"], imported["expected"]["expected"]
    for target, want in expected["cdr_by_target"].items():
        rows = sql("SELECT f.file_name, r.source_row, r.counterparty, r.duration_seconds, "
                   "extract(hour FROM r.started_at AT TIME ZONE 'Asia/Kolkata') "
                   "FROM cdr_records r JOIN evidence_files f ON f.id = r.file_id WHERE r.case_id = %s "
                   "AND r.msisdn = %s AND r.call_type IN ('VOICE_IN', 'VOICE_OUT') ORDER BY 2",
                   case_id, target).fetchall()
        calls, seconds = Counter(), Counter()
        for _, _, other, duration, _ in rows:
            calls[other] += 1
            seconds[other] += duration
        assert [{"phone": p, "calls": n, "total_seconds": seconds[p]}
                for p, n in calls.most_common(5)] == want["top_contacts"]
        assert [{"file": r[0], "row": r[1]} for r in rows if 2 <= r[4] < 4] == want["night_calls"]["citations"]
    round_rows = sql("SELECT count(*) FROM bank_transactions WHERE case_id = %s AND amount %% 5000 = 0",
                     case_id).fetchone()[0]
    assert round_rows == expected["round_amounts"]["count"]
    links = sql("SELECT DISTINCT c.msisdn, b.account_number FROM caf_records c JOIN bank_transactions b "
                "ON b.case_id = c.case_id AND b.registered_mobile = c.msisdn "
                "AND lower(b.account_holder) = lower(c.subscriber_name) WHERE c.case_id = %s",
                case_id).fetchall()
    assert set(links) == {(l["phone_number"], l["bank_account"]) for l in expected["identity_links"]
                          if l["link_source"] == "CAF_KYC"}


def test_audit_has_ids_and_hashes_but_no_file_names(imported, sql):
    rows = sql("SELECT action::text, source_file_id, source_file_sha256, audit_logs::text FROM audit_logs "
               "WHERE case_id = %s AND source_file_id IS NOT NULL", imported["case_id"]).fetchall()
    hashes = {f["id"]: f["sha256_hash"] for f in imported["files"].values()}
    assert {r[1] for r in rows if r[0] == "FOLDER_SCAN"} == set(hashes)
    assert {r[1] for r in rows if r[0] == "PARSE"} == {r["file_id"] for r in imported["results"].values()}
    assert all(hashes[r[1]] == r[2] for r in rows)
    everything = str(sql("SELECT audit_logs::text FROM audit_logs").fetchall())
    assert not any(name in everything for name in imported["files"])


def test_chain_is_valid(imported, admin):
    assert admin.get("/admin/audit/verify").json()["is_valid"] is True
