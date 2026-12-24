"""Documents: what must and must not be printed, versions, hashes, templates, privacy."""

import hashlib
import io
import re
import string
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pdfplumber
import pytest
from docx import Document

from backend.chat.documents import asks_for_document
from backend.config import get_settings
from backend.docs import render, service
from backend.docs.wording import DISCLAIMER, TEXT
from backend.tests.conftest import DEMO, EVIDENCE, code, new_officer, snapshot
from backend.tests.test_analysis import BANK, CDR
from backend.tests.test_cases import CaseFolder

ME = {"officer_rank": "Inspector of Police", "reply_to": "cyber.ps@example.com"}
EXACT = "This document is a processed extract. Original files are preserved unaltered."
LETTERS = [{"document_type": "TELECOM_LETTER"}, {"document_type": "BANK_LETTER"},
           {"document_type": "EMAIL_DRAFT", "recipient_type": "BANK"}, {"document_type": "EMAIL_DRAFT", "recipient_type": "TELECOM"}]


@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setenv("OLLAMA_MOCK", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
def mine(officer):
    case = CaseFolder(officer)
    case.put("cdr_file.csv", CDR + "9000010001,OUT,9000010003,14/06/2026,02:10:00,60\n")
    case.put("bank_file.csv", BANK + "14/06/2026 10:10:00,a,,,20000,20000\n")
    case.parse(*case.scan().values())
    return case


def _of(case):
    return (case.officer, case.url) if isinstance(case, CaseFolder) else (case["officer"], case["url"])


def make(case, status=201, **body):
    officer, url = _of(case)
    response = officer.post(url + "/generate", json=body)
    assert response.status_code == status, response.text
    return response.json() if status == 201 else response.json()["detail"]


def fetch(case, document):
    officer, _ = _of(case)
    response = officer.get(document["download_url"])
    assert response.status_code == 200, response.text
    assert hashlib.sha256(response.content).hexdigest() == document["sha256_hash"] == response.headers["x-document-sha256"]
    return response.content


def read(data, kind):
    """All text a reader can see, with single spaces."""
    if kind == "TXT":
        text = data.decode("utf-8")
    elif kind == "PDF":
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            text = " ".join(page.extract_text() for page in pdf.pages) + " " + " ".join(map(str, pdf.metadata.values()))
    else:
        d = Document(io.BytesIO(data))
        p = d.core_properties
        text = " ".join([*(x.text for x in d.paragraphs), *(c.text for t in d.tables for r in t.rows for c in r.cells),
                         *(x.text for x in d.sections[0].footer.paragraphs), p.title, p.author, p.comments])
    return " ".join(text.split())


def output(case):
    officer, url = _of(case)
    return Path(officer.get(url).json()["output_folder_path"])


# --- FR-4.3: reports, and letters that are not reports -----------------------
@pytest.mark.parametrize("language", ["EN", "TA", "BOTH"])
def test_report_has_every_mandatory_part(demo, language):
    case = demo["case_1"]
    made = make(case, document_type="REPORT", language=language)
    assert [d["format"] for d in made["documents"]] == ["PDF", "DOCX"] and made["warnings"] == []
    for d in made["documents"]:
        text = read(fetch(case, d), d["format"])
        assert EXACT in text and DISCLAIMER == EXACT
        assert "CR/104/2026" in text and case["officer"].name in text
        assert re.search(r"\d\d-\d\d-\d{4} \d\d:\d\d:\d\d IST", text)
        for name, file in case["expected"]["files"].items():        # hashes from the answer key, not from the app
            assert name in text and file["sha256"] in text, name
        assert "9000010002" in text and "₹1,00,000.00" in text and "19" in text


def test_report_findings_cite_rows(demo):
    d = make(demo["case_1"], document_type="REPORT", formats=["DOCX"])["documents"][0]
    document = Document(io.BytesIO(fetch(demo["case_1"], d)))
    text = "\n".join(p.text for p in document.paragraphs)
    used = {int(n) for n in re.findall(r"\[(\d+)\]", text)}
    listed = {int(r.cells[0].text.strip("[]")): (r.cells[1].text, r.cells[2].text) for r in document.tables[1].rows[1:]}
    assert used == set(listed) and used
    assert ("bank_victim_account.csv (case CR/119/2026)", "20") in listed.values()     # the July payment
    assert "9000010001: 19 voice calls" in text and "3 credits were mostly moved out" in text
    assert not re.search(r"\b(?:IPC|BNSS?|BSA|PMLA)\b|Open the", text)                 # no law, no screen wording


@pytest.mark.parametrize("language", ["EN", "TA", "BOTH"])
@pytest.mark.parametrize("body", LETTERS, ids=lambda b: "-".join(b.values()))
def test_letters_and_emails_leave_out_report_details(demo, body, language):
    case = demo["case_1"]
    made = make(case, **body, language=language, fields=ME)
    assert {d["format"] for d in made["documents"]} == ({"TXT"} if body["document_type"] == "EMAIL_DRAFT" else {"PDF", "DOCX"})
    for d in made["documents"]:
        text = read(fetch(case, d), d["format"])
        assert "CR/104/2026" in text and case["officer"].name in text and " IST" in text
        assert ME["officer_rank"] in text and ME["reply_to"] in text
        assert "processed extract" not in text and "preserved unaltered" not in text
        assert TEXT["disclaimer_local"][1] not in text and not re.search(r"[0-9a-f]{64}", text)
        for name in case["expected"]["files"]:
            assert name not in text and name.rsplit(".", 1)[0] not in text
        assert not re.search(r"\{|\}|\[|\]|<<|____|\bNone\b", text)
        assert not re.search(r"\b(?:IPC|BNSS?|BSA|PMLA|TRAI)\b", text)      # no section of law unless typed


def test_fields_come_from_the_records(demo):
    made = make(demo["case_1"], document_type="BANK_LETTER", formats=["PDF"], fields=ME)
    fields = {f["name"]: (f["value"], f["source"]) for f in made["fields"]}
    assert fields["account_number"] == ("900100200301", "RECORDS") and fields["bank_name"] == ("Demo Bank", "RECORDS")
    # Statement ends 29-06-2026; the payment that shows the gap is on 02-07-2026.
    assert (fields["period_from"][0], fields["period_to"][0]) == ("2026-06-30", "2026-07-31")
    assert fields["records_requested"][0] == ["STATEMENT"] and fields["officer_rank"] == (ME["officer_rank"], "OFFICER")
    text = read(fetch(demo["case_1"], made["documents"][0]), "PDF")
    assert "for the period 30-06-2026 to 31-07-2026" in text and "account / UPI ID 900100200301" in text

    made = make(demo["case_1"], document_type="TELECOM_LETTER", formats=["DOCX"])
    fields = {f["name"]: (f["value"], f["source"]) for f in made["fields"]}
    assert fields["operator"][0] == "Demo Telecom" and fields["phone_numbers"][0] == ["9000010002"]
    assert fields["records_requested"][0] == ["CDR"] and fields["officer_rank"][1] == "PREVIOUS_DOCUMENT"


def test_pdf_and_word_say_the_same(demo):
    made = make(demo["case_1"], document_type="BANK_LETTER", fields={**ME, "legal_basis": "Section 94 BNSS", "reply_within_days": 7})
    pdf, docx = (fetch(demo["case_1"], d) for d in made["documents"])
    text = read(pdf, "PDF")
    for paragraph in Document(io.BytesIO(docx)).paragraphs:
        assert " ".join(paragraph.text.split()) in text
    assert "made under Section 94 BNSS." in text and "within 7 days" in text


# --- FR-12.3: never an unfilled field ----------------------------------------
def test_missing_fields_block_and_nothing_is_written(mine, sql):
    detail = make(mine, 422, document_type="TELECOM_LETTER")
    assert detail["code"] == "MISSING_FIELDS"
    assert [f["name"] for f in detail["fields"]] == ["operator", "phone_numbers", "officer_rank", "reply_to"]
    assert [c["value"] for c in detail["fields"][1]["choices"]] == ["9000010001"]
    assert all(f["label"]["en"] and f["label"]["ta"] for f in detail["fields"])
    assert make(mine, 422, document_type="EMAIL_DRAFT")["fields"][0]["name"] == "recipient_type"
    assert list(output(mine).iterdir()) == [] and mine.officer.get(mine.url + "/documents").json() == []
    assert sql("SELECT count(*) FROM audit_logs WHERE case_id = %s AND action = 'DOC_GENERATE'", mine.info["id"]).fetchone()[0] == 0


@pytest.mark.parametrize("value, expected", [
    ("", "MISSING_FIELDS"), ("   ", "MISSING_FIELDS"), ("TBD", "MISSING_FIELDS"), ("N/A", "MISSING_FIELDS"), ("???", "MISSING_FIELDS"),
    ("[PLACEHOLDER]", "INVALID_FIELDS"), ("{{rank}}", "INVALID_FIELDS"), ("________", "INVALID_FIELDS"), ("<<RANK>>", "INVALID_FIELDS"),
    (["a"], "INVALID_FIELDS"), ("x" * 501, "INVALID_FIELDS")])
def test_values_that_are_not_an_answer(demo, value, expected):
    detail = make(demo["case_1"], 422, document_type="BANK_LETTER",
                  fields={**ME, "bank_name": "Demo Bank", "account_number": "123456789012", "period_from": "2026-01-01",
                          "period_to": "2026-01-31", "recipient_address": "x", "records_requested": ["KYC"]} | {
                              "reply_to" if expected == "INVALID_FIELDS" else "bank_name": value})
    assert detail["code"] == expected and len(detail["fields"]) == 1


@pytest.mark.parametrize("fields, reason", [
    ({"phone_numbers": ["12345"]}, "INVALID_PHONE"), ({"phone_numbers": 5}, "INVALID_PHONE"), ({"period_from": "31/06/2026"}, "INVALID_DATE"),
    ({"period_from": "2026-06-02", "period_to": "2026-06-01"}, "BEFORE_START"), ({"records_requested": ["KYC"]}, "INVALID_CHOICE"),
    ({"reply_within_days": 0}, "INVALID_NUMBER"), ({"crime_number": "CR/1"}, "UNKNOWN_FIELD"), ({"operater": "Airtel"}, "UNKNOWN_FIELD")])
def test_bad_values(demo, fields, reason):
    detail = make(demo["case_1"], 422, document_type="TELECOM_LETTER", fields={**ME, **fields})
    assert detail["code"] == "INVALID_FIELDS" and detail["fields"][0]["reason"] == reason


def test_placeholder_in_the_case_details_blocks(mine):
    details = {k: mine.info[k] for k in ("crime_number", "incident_date", "station", "district")}
    mine.officer.put(mine.url, json={**details, "description": "Victim [NAME] paid"})
    assert make(mine, 422, document_type="REPORT")["code"] == "CASE_DETAILS_INCOMPLETE"


def test_report_needs_scanned_files(officer):
    assert make(CaseFolder(officer), 422, document_type="REPORT")["code"] == "NO_SOURCE_FILES"


def test_unknown_numbers_and_other_operators_are_flagged(demo):
    made = make(demo["case_1"], document_type="TELECOM_LETTER", formats=["DOCX"],
                fields={**ME, "operator": "Airtel", "phone_numbers": "+91 90000 10002, 9111111111"})
    assert [w["code"] for w in made["warnings"]] == ["OPERATOR_DIFFERS_FROM_CAF", "PHONE_NOT_IN_RECORDS"]


# --- Versions, hashes and the output folder ----------------------------------
def test_versions_never_overwrite(mine, sql):
    first = make(mine, document_type="REPORT")["documents"]
    before = snapshot(output(mine))
    second = make(mine, document_type="REPORT")["documents"]
    assert [d["file_name"] for d in first] == ["report_en_v1.pdf", "report_en_v1.docx"]
    assert [d["file_name"] for d in second] == ["report_en_v2.pdf", "report_en_v2.docx"]
    after = snapshot(output(mine))
    assert len(after) == 4 and before.items() <= after.items()         # v1 is byte for byte the same
    listed = mine.officer.get(mine.url + "/documents").json()
    assert [(d["version"], d["is_latest"]) for d in listed] == [(2, True)] * 2 + [(1, False)] * 2
    for d in listed:
        assert after[d["file_name"]][2] == d["sha256_hash"]
        assert f"v{d['version']}" in read(fetch(mine, d), d["format"])
    stored = sql("SELECT source_files, generated_by, model_version FROM generated_documents WHERE id = %s", first[0]["id"]).fetchone()
    assert {f["file_name"] for f in stored[0]} == {"cdr_file.csv", "bank_file.csv"} and stored[2] == "kavalan-templates-1"


def test_a_file_already_there_is_never_replaced(mine):
    output(mine).mkdir(exist_ok=True)
    (output(mine) / "report_en_v1.docx").write_text("left by a crash")
    made = make(mine, document_type="REPORT", formats=["PDF"])["documents"][0]
    assert made["version"] == 2 and (output(mine) / "report_en_v1.docx").read_text() == "left by a crash"


def test_parallel_requests_get_their_own_versions(mine):
    with ThreadPoolExecutor(4) as pool:
        made = list(pool.map(lambda _: make(mine, document_type="REPORT", formats=["DOCX"])["documents"][0], range(4)))
    assert sorted(d["version"] for d in made) == [1, 2, 3, 4] and len(snapshot(output(mine))) == 4


def test_changed_or_missing_files_are_not_served(mine, sql):
    d1, d2 = make(mine, document_type="REPORT")["documents"]
    path = output(mine) / d1["file_name"]
    path.write_bytes(path.read_bytes() + b" ")
    (output(mine) / d2["file_name"]).unlink()
    assert code(mine.officer.get(d1["download_url"])) == (409, "DOCUMENT_CHANGED")
    assert code(mine.officer.get(d2["download_url"])) == (409, "DOCUMENT_FILE_MISSING")
    assert sql("SELECT count(*) FROM audit_logs WHERE case_id = %s AND action = 'EXPORT' AND outcome = 'FAILURE'",
               mine.info["id"]).fetchone()[0] == 2


def test_failure_halfway_leaves_nothing(mine, monkeypatch):
    monkeypatch.setattr(render, "docx", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        make(mine, document_type="REPORT")
    assert list(output(mine).iterdir()) == [] and mine.officer.get(mine.url + "/documents").json() == []


def test_evidence_is_untouched_and_output_is_never_scanned(mine):
    before, demo_before = snapshot(mine.folder), snapshot(DEMO)
    make(mine, document_type="REPORT")
    make(mine, document_type="EMAIL_DRAFT", recipient_type="BANK",
         fields={**ME, "bank_name": "B", "account_number": "900100200301", "period_from": "2026-06-01", "period_to": "2026-06-30"})
    assert snapshot(mine.folder) == before and snapshot(DEMO) == demo_before
    assert not output(mine).is_relative_to(mine.folder) and not output(mine).is_relative_to(EVIDENCE)
    assert set(mine.scan()) == {"cdr_file.csv", "bank_file.csv"}
    assert code(mine.officer.get("/fs/browse", params={"path": str(output(mine))})) == (403, "PATH_NOT_ALLOWED")


def test_output_folder_inside_evidence_is_refused(mine, sql):
    trap = EVIDENCE / f"trap{mine.info['id']}"
    trap.mkdir()
    sql("UPDATE cases SET output_folder_path = %s WHERE id = %s", str(trap), mine.info["id"])
    assert make(mine, 409, document_type="REPORT")["code"] == "OUTPUT_FOLDER_UNSAFE"
    link = output(mine).parent.parent / "output" / f"link{mine.info['id']}"
    link.symlink_to(trap)
    sql("UPDATE cases SET output_folder_path = %s WHERE id = %s", str(link), mine.info["id"])
    assert make(mine, 409, document_type="REPORT")["code"] == "OUTPUT_FOLDER_UNSAFE" and list(trap.iterdir()) == []


# --- Who may do what ---------------------------------------------------------
def test_admin_and_other_officers(mine, admin):
    d = make(mine, document_type="REPORT", formats=["DOCX"])["documents"][0]
    other = new_officer(admin)
    for method, path in (("POST", "/generate"), ("GET", "/generate/options"), ("GET", "/documents"),
                         ("GET", f"/documents/{d['id']}/download")):
        body = {"document_type": "REPORT"} if method == "POST" else None
        assert code(admin.request(method, mine.url + path, json=body)) == (403, "WRONG_ROLE")
        assert code(other.request(method, mine.url + path, json=body)) == (404, "CASE_NOT_FOUND")
    own = CaseFolder(other)
    assert code(other.get(f"{own.url}/documents/{d['id']}/download")) == (404, "DOCUMENT_NOT_FOUND")
    assert code(admin.get("/templates")) == (403, "WRONG_ROLE")


def test_audit_has_hashes_and_no_case_data(mine, sql, admin):
    fields = {**ME, "bank_name": "Secret Bank", "account_number": "900100200301", "period_from": "2026-06-01", "period_to": "2026-06-30"}
    made = make(mine, document_type="BANK_LETTER", fields=fields)["documents"]
    for d in made:
        fetch(mine, d)
    rows = sql("SELECT action::text, document_id, model_version, details, audit_logs::text FROM audit_logs WHERE case_id = %s "
               "AND action IN ('DOC_GENERATE', 'EXPORT') ORDER BY id", mine.info["id"]).fetchall()
    assert [(r[0], r[1], r[3]["doc_sha256"]) for r in rows] == [
        (action, d["id"], d["sha256_hash"]) for action in ("DOC_GENERATE", "EXPORT") for d in made]
    assert {r[2] for r in rows} == {"kavalan-templates-1"} and rows[0][3]["version"] == 1
    assert not re.search(r"Secret|900100200301|Inspector|\.pdf|\.csv", " ".join(r[4] for r in rows))
    assert admin.get("/admin/audit/verify").json()["is_valid"] is True


# --- Officers' own templates -------------------------------------------------
def template(officer, status=201, **changes):
    body = {"name": "Freeze", "document_type": "BANK_LETTER", "language": "EN", "subject": "Hold on {{account_number}}",
            "body": "Please place a hold on {{account_number}} at {{ Branch Name }}.\n\nCase {{crime_number}}."} | changes
    response = officer.post("/templates", json=body)
    assert response.status_code == status, response.text
    return response.json() if status == 201 else response.json()["detail"]


def test_template_is_reused_and_asks_for_its_own_fields(mine):
    t = template(mine.officer)
    assert [(f["name"], f["from_case"]) for f in t["fields"]] == [("account_number", False), ("branch_name", False), ("crime_number", True)]
    body = {"document_type": "BANK_LETTER", "template_id": t["id"], "formats": ["DOCX"]}
    detail = make(mine, 422, **body)
    assert detail["code"] == "MISSING_FIELDS" and "branch_name" in [f["name"] for f in detail["fields"]]
    fields = {"officer_rank": "SI", "bank_name": "Demo Bank", "account_number": "900100200301", "branch_name": "Vadasery"}
    for version in (1, 2):
        d = make(mine, **body, fields=fields)["documents"][0]
        text = read(fetch(mine, d), "DOCX")
        assert d["version"] == version and d["template_id"] == t["id"] and "Hold on 900100200301" in text
        assert f"Please place a hold on 900100200301 at Vadasery. Case {mine.info['crime_number']}." in text and "{{" not in text


def test_template_editing_keeps_the_old_text(officer, sql):
    t = template(officer)
    new = officer.put(f"/templates/{t['id']}", json={"language": "TA", "body": "வணக்கம் {{bank_name}}"}).json()
    assert (new["version"], new["name"], new["subject"]) == (2, "Freeze", None) and new["id"] != t["id"]
    assert [x["id"] for x in officer.get("/templates").json()] == [new["id"]]
    assert code(officer.put(f"/templates/{t['id']}", json={"language": "EN", "body": "x"})) == (409, "TEMPLATE_CHANGED")
    assert template(officer, 409)["code"] == "TEMPLATE_EXISTS"
    assert officer.delete(f"/templates/{new['id']}").status_code == 204 and officer.get("/templates").json() == []
    assert template(officer)["version"] == 3
    assert sql("SELECT count(*) FROM document_templates WHERE owner_id = %s", officer.id).fetchone()[0] == 3


def test_templates_are_private(mine, admin):
    t = template(new_officer(admin))
    assert make(mine, 404, document_type="BANK_LETTER", template_id=t["id"])["code"] == "TEMPLATE_NOT_FOUND"
    assert code(mine.officer.delete(f"/templates/{t['id']}")) == (404, "TEMPLATE_NOT_FOUND") and mine.officer.get("/templates").json() == []


@pytest.mark.parametrize("changes, expected", [
    ({"body": "Dear [NAME]"}, "UNMARKED_PLACEHOLDER"), ({"body": "Dear [Name of bank]"}, "UNMARKED_PLACEHOLDER"),
    ({"body": "Date: ________"}, "UNMARKED_PLACEHOLDER"), ({"body": "Date: ........"}, "UNMARKED_PLACEHOLDER"),
    ({"body": "Dear {{bank_name"}, "UNMARKED_PLACEHOLDER"), ({"body": "{{பெயர்}}"}, "BAD_FIELD_NAME"), ({"body": "{{}}"}, "BAD_FIELD_NAME"),
    ({"body": "{{operator}}"}, "BAD_FIELD_NAME"), ({"body": "  "}, "TEMPLATE_EMPTY"), ({"body": "x " + EXACT}, "NOT_ALLOWED_IN_LETTER")])
def test_template_text_is_checked_when_saved(officer, changes, expected):
    assert template(officer, 422, **changes)["code"] == expected


def test_letters_cannot_carry_file_names_or_hashes(mine):
    fields = {**ME, "bank_name": "B", "account_number": "900100200301", "period_from": "2026-06-01", "period_to": "2026-06-30"}
    for value in ("see CDR_FILE.csv", "a" * 64, EXACT):
        assert make(mine, 422, document_type="BANK_LETTER", fields={**fields, "recipient_address": value})["code"] == "NOT_ALLOWED_IN_LETTER"
    assert list(output(mine).iterdir()) == []


# --- Rendering ---------------------------------------------------------------
def test_only_bundled_fonts_are_used(demo):
    d = make(demo["case_1"], document_type="REPORT", language="TA", formats=["PDF"])["documents"][0]
    with pdfplumber.open(io.BytesIO(fetch(demo["case_1"], d))) as pdf:
        fonts = {c["fontname"].split("+")[1] for p in pdf.pages for c in p.chars}
    assert fonts == {"Kavalan-Latin", "Kavalan-Latin-Bold", "Kavalan-Tamil", "Kavalan-Tamil-Bold", "Kavalan-Arrows"}


def test_case_text_cannot_inject_markup(mine, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    details = {k: mine.info[k] for k in ("crime_number", "incident_date", "station", "district")}
    text = f"<b>x</b> <img src='{secret.as_uri()}'><link rel=attachment href='{secret.as_uri()}'> \u202egnp.exe"
    mine.officer.put(mine.url, json={**details, "description": text})
    for d in make(mine, document_type="REPORT")["documents"]:
        data = fetch(mine, d)
        shown = read(data, d["format"])
        assert "<b>x</b>" in shown and "\u202e" not in shown and b"TOP-SECRET" not in data and b"EmbeddedFile" not in data


def test_without_pango(mine, monkeypatch):
    def missing():
        raise render.PdfNotAvailable
    monkeypatch.setattr(render, "_weasyprint", missing)
    made = make(mine, document_type="REPORT")
    assert [d["format"] for d in made["documents"]] == ["DOCX"] and made["warnings"][0]["code"] == "PDF_NOT_AVAILABLE"
    detail = make(mine, 503, document_type="REPORT", formats=["PDF"])
    assert detail["code"] == "PDF_NOT_AVAILABLE" and "Pango" in detail["message"]
    assert mine.officer.get(mine.url + "/generate/options").json()["pdf_ready"] is False
    assert make(mine, 422, document_type="REPORT", formats=["TXT"])["code"] == "INVALID_FORMAT"


def test_wording_is_complete():
    for key, texts in TEXT.items():
        names = [{n for _, n, _, _ in string.Formatter().parse(t) if n is not None} for t in texts]
        assert len(texts) == 2 and names[0] == names[1] or key == "disclaimer_local", key
        assert not re.search(r"[\u0B80-\u0BFF]", texts[0]) and not re.search(r"\b(?:IPC|BNSS?|BSA|Cr\.?PC|PMLA)\b", texts[0]), key


# --- Asking in the chat ------------------------------------------------------
@pytest.mark.parametrize("question, kind", [
    ("generate notice to Airtel", "LETTER"), ("create case summary report", "REPORT"), ("Draft an email to the bank", "EMAIL"),
    ("Please prepare a letter to Demo Bank", "LETTER"), ("Can you write a report in Tamil?", "REPORT"), ("I need the investigation report", "REPORT"),
    ("Airtel ku notice ready pannu", "LETTER"), ("Bank ku letter venum", "LETTER"), ("Case report create pannu", "REPORT"),
    ("ஏர்டெல் நிறுவனத்திற்கு கடிதம் தயார் செய்", "LETTER"), ("விசாரணை அறிக்கையை உருவாக்கு", "REPORT"), ("வங்கிக்கு மின்னஞ்சல் எழுது", "EMAIL"),
    ("Did the bank send a notice?", None), ("Who wrote the letter?", None), ("Don't create a report", None), ("How do I create a report?", None),
    ("அறிக்கை வேண்டாம்", None), ("வங்கி அறிக்கை தயார் செய்", None), ("Show the bank statement report", None), ("give me a report", None),
    ("Night calls?", None), ("Create a timeline", None), ("What makes 9000010001 a suspect?", None)])
def test_which_requests_make_a_document(question, kind):
    assert asks_for_document(question) == kind


def test_answer_key_questions_never_make_documents(key):
    assert not [q for q in key["chat_tests"] for lang in ("en", "ta", "tanglish") if asks_for_document(q[lang])]


def chat(case, message):
    officer, url = _of(case)
    response = officer.post(url + "/chat", json={"message": message})
    assert response.status_code == 201, response.text
    return response.json()["answer"]


def test_chat_creates_documents_without_a_model(demo, monkeypatch):
    monkeypatch.setenv("OLLAMA_MOCK", "false")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")       # nothing listens here
    get_settings.cache_clear()
    case = demo["case_1"]
    make(case, document_type="BANK_LETTER", formats=["DOCX"], fields=ME)       # the officer's rank is now known
    answer = chat(case, "create case summary report")
    call = answer["tool_calls"][0]
    assert (answer["kind"], call["tool"], call["arguments"]["request"]["document_type"]) == ("DOCUMENT", "create_document", "REPORT")
    assert [d["format"] for d in call["arguments"]["documents"]] == ["PDF", "DOCX"]
    for d in call["arguments"]["documents"]:
        assert EXACT in read(case["officer"].get(d["download_url"]).content, d["format"])

    answer = chat(case, "வங்கிக்கு கடிதம் தயார் செய், PDF")
    call = answer["tool_calls"][0]["arguments"]
    assert (answer["kind"], answer["language"], call["request"]["language"]) == ("DOCUMENT", "TA", "TA")
    assert [d["format"] for d in call["documents"]] == ["PDF"] and "900100200301" in answer["content"] and "31-07-2026" in answer["content"]
    answer = chat(case, "Write a letter to Demo Telecom for 9000010003 from 1 June 2026 to 5 June 2026 under section 94 BNSS")
    assert "9000010003" in answer["content"] and "01-06-2026 to 05-06-2026" in answer["content"]
    assert "No section of law was added" in answer["content"]
    monkeypatch.undo()
    get_settings.cache_clear()


def test_chat_asks_instead_of_guessing(demo, mock, sql):
    case, count = demo["case_1"], lambda: len(demo["case_1"]["officer"].get(demo["case_1"]["url"] + "/documents").json())
    before = count()
    # No number in this case is an Airtel number, so the officer must say which.
    answer = chat(case, "generate notice to Airtel")
    call = answer["tool_calls"][0]["arguments"]
    assert answer["kind"] == "NEEDS_DETAIL" and "phone_numbers" in call["missing"]
    assert call["request"]["document_type"] == "TELECOM_LETTER" and call["request"]["fields"]["operator"] == "Bharti Airtel Limited"
    for question in ("Prepare a letter", "Prepare a letter to SBI and Airtel"):
        assert chat(case, question)["tool_calls"][0]["arguments"]["missing"] == ["recipient_type"]
    assert count() == before
    # The prefilled request goes straight to the endpoint once the officer adds the missing part.
    request = call["request"] | {"fields": {**call["request"]["fields"], **ME, "phone_numbers": ["9000010002"]}, "formats": ["DOCX"]}
    assert make(case, **request)["documents"][0]["document_type"] == "TELECOM_LETTER"
    email = chat(case, "Draft an email to Demo Bank")
    assert email["kind"] == "DOCUMENT" and "Nothing was sent" in email["content"]


def test_service_has_no_way_to_send():
    source = "".join(p.read_text(encoding="utf-8") for p in Path(service.__file__).parent.glob("*.py"))
    assert not re.search(r"smtplib|imaplib|httpx|requests|urllib\.request|socket", source)
