"""Case ownership, folder safety, and awkward files."""

import io
import itertools
import os
import zipfile

import pytest
from openpyxl import Workbook

from backend.auth.sessions import require_io
from backend.cases.routes import own_case
from backend.main import app
from backend.tests.conftest import DEMO, EVIDENCE, OUTPUT, SCRATCH, code, new_officer
from fastapi.routing import iter_route_contexts

CDR = "MSISDN,Direction,Other Party,Date,Time,Duration\n"
CALL = "9000010001,IN,9000010002,14/06/2026,10:00:00,5\n"
_number = itertools.count(1)


class CaseFolder:
    """A case with its own evidence folder to put test files in."""

    def __init__(self, officer):
        n = next(_number)
        self.officer, self.folder = officer, EVIDENCE / f"case{n}"
        self.folder.mkdir()
        response = officer.post("/cases", json=details(self.folder, f"T/{n}/2026"))
        assert response.status_code == 201, response.text
        self.info = response.json()
        self.url = f"/cases/{self.info['id']}"

    def put(self, name, data):
        (self.folder / name).write_bytes(data.encode() if isinstance(data, str) else data)

    def scan(self):
        files = self.officer.post(self.url + "/scan").json()["files"]
        return {f["file_name"]: f for f in files if f["is_present"]}

    def parse(self, *files):
        return self.officer.post(self.url + "/parse", json={
            "file_ids": [f["id"] for f in files], "confirmed": True}).json()

    def add(self, name, data, record_type=None):
        """Scan and parse one file; returns (result, import detail)."""
        self.put(name, data)
        file = self.scan()[name]
        if record_type:
            self.officer.patch(f"{self.url}/files/{file['id']}", json={"record_type": record_type})
        result = self.parse(file)[0]
        return result, self.officer.get(f"{self.url}/files/{file['id']}/imports").json()[0]


def details(folder, number="CR/1/2026"):
    return {"crime_number": number, "incident_date": "2026-06-14", "station": "PS", "district": "D",
            "evidence_folder_path": str(folder)}


@pytest.fixture
def case(officer):
    return CaseFolder(officer)


# --- Ownership ---------------------------------------------------------------
def test_every_case_route_checks_the_owner():
    def guards(dependant):
        for child in dependant.dependencies:
            yield child.call
            yield from guards(child)

    routes = [r for r in iter_route_contexts(app.routes) if "{case_id}" in r.path]
    assert len(routes) >= 22
    for route in routes:
        assert {own_case, require_io} <= set(guards(route.dependant)), route.path


def test_other_officers_get_404_everywhere(case, admin, sql):
    case.put("a.csv", CDR + CALL)
    file = case.scan()["a.csv"]
    other = new_officer(admin)
    calls = [("GET", ""), ("PUT", ""), ("POST", "/scan"), ("GET", "/files"), ("POST", "/parse"),
             ("PATCH", f"/files/{file['id']}"), ("GET", f"/files/{file['id']}/imports")]
    bodies = {"/parse": {"file_ids": [file["id"]], "confirmed": True}, "": details("x")}
    for method, path in calls:
        response = other.request(method, case.url + path, json=bodies.get(path, {"record_type": "CDR"}))
        assert code(response) == (404, "CASE_NOT_FOUND"), path
    assert other.get("/cases").json() == []
    denied = sql("SELECT count(*) FROM audit_logs WHERE user_id = %s AND case_id = %s "
                 "AND outcome = 'DENIED'", other.id, case.info["id"]).fetchone()[0]
    assert denied == len(calls)
    # Nor can a file be reached through the other officer's own case.
    own = CaseFolder(other)
    assert code(other.get(f"{own.url}/files/{file['id']}/imports")) == (404, "FILE_NOT_FOUND")
    assert other.post(own.url + "/parse", json={"file_ids": [file["id"]], "confirmed": True}).status_code == 404


# --- Folders -----------------------------------------------------------------
def test_browse_stays_inside_the_roots(officer):
    roots = officer.get("/fs/browse").json()
    assert {f["path"] for f in roots["folders"]} == {str(DEMO), str(EVIDENCE)}
    demo = officer.get("/fs/browse", params={"path": str(DEMO)}).json()
    assert demo["can_link"] is False and demo["parent"] is None
    assert {"case_1", "case_2"} <= {f["name"] for f in demo["folders"]}

    (SCRATCH / "evidence_secret").mkdir(exist_ok=True)      # same prefix as an approved root
    link = EVIDENCE / "link_out"
    if not link.is_symlink():
        link.symlink_to(SCRATCH / "evidence_secret")
    for path in ("/", "/etc", "..", ".", "", "evidence_demo", f"{DEMO}/..", f"{DEMO}/case_1/../../..",
                 str(SCRATCH / "evidence_secret"), str(link), f"{DEMO}\0", "//server/share", str(OUTPUT)):
        assert code(officer.get("/fs/browse", params={"path": path})) == (403, "PATH_NOT_ALLOWED"), path
        assert officer.post("/cases", json=details(path)).status_code == 403, path
    names = [f["name"] for f in officer.get("/fs/browse", params={"path": str(EVIDENCE)}).json()["folders"]]
    assert "link_out" not in names
    assert officer.get("/fs/browse", params={"path": f"{DEMO}/nope"}).status_code == 404


def test_create_case_rules(case, officer):
    output = case.info["output_folder_path"]
    assert os.path.isdir(output) and output.startswith(str(OUTPUT))
    assert code(officer.post("/cases", json=details(EVIDENCE)))[1] == "CHOOSE_CASE_FOLDER"
    assert code(officer.post("/cases", json=details(case.folder, "NEW/1")))[1] == "FOLDER_IN_USE"
    (EVIDENCE / "free").mkdir(exist_ok=True)
    same = details(EVIDENCE / "free", case.info["crime_number"])
    assert code(officer.post("/cases", json=same)) == (409, "CASE_EXISTS")
    assert officer.post("/cases", json={**same, "incident_date": "2999-01-01"}).status_code == 422
    fixed = officer.put(case.url, json={**details("ignored", "FIXED/1"), "station": "நாகர்கோவில்"}).json()
    assert fixed["station"] == "நாகர்கோவில்" and fixed["evidence_folder_path"] == str(case.folder)


def test_links_are_not_followed(case):
    (SCRATCH / "secret.csv").write_text(CDR + CALL)
    (case.folder / "link.csv").symlink_to(SCRATCH / "secret.csv")
    (case.folder / "folder").symlink_to(SCRATCH)
    result = case.officer.post(case.url + "/scan").json()
    assert result["files"] == [] and {s["path"] for s in result["skipped"]} == {"link.csv", "folder"}


# --- Integrity ---------------------------------------------------------------
def test_parse_needs_confirmation_and_known_files(case):
    case.put("a.csv", CDR + CALL)
    file = case.scan()["a.csv"]
    for body in ({"file_ids": [file["id"]]}, {"file_ids": [file["id"]], "confirmed": False},
                 {"file_ids": [], "confirmed": True}):
        assert case.officer.post(case.url + "/parse", json=body).status_code == 422
    assert case.parse(file)[0]["outcome"] == "PARSED"
    assert case.parse(file)[0]["code"] == "ALREADY_PARSED"


def test_changed_file_is_refused_and_copies_are_not_counted_twice(case, sql):
    case.put("a.csv", CDR + CALL)
    first = case.scan()["a.csv"]
    case.put("a.csv", CDR + CALL + CALL)
    assert case.parse(first)[0]["code"] == "FILE_CHANGED"
    second = case.scan()["a.csv"]
    assert second["id"] != first["id"] and case.parse(first)[0]["code"] == "FILE_MISSING"
    assert case.parse(second)[0]["outcome"] == "PARSED"

    case.put("copy.csv", CDR + CALL + CALL)
    assert case.scan()["copy.csv"]["blocked_code"] == "DUPLICATE_FILE"
    case.put("a.csv", CDR + CALL * 3)
    assert case.scan()["a.csv"]["blocked_code"] == "EARLIER_VERSION_PARSED"
    count = sql("SELECT count(*) FROM cdr_records WHERE case_id = %s", case.info["id"]).fetchone()[0]
    assert count == 2


def test_wrong_type_fails_cleanly_then_can_be_corrected(case):
    result, _ = case.add("a.csv", CDR + CALL, record_type="BANK_STATEMENT")
    assert result["outcome"] == "FAILED" and "No BANK_STATEMENT header" in result["message"]
    file = case.scan()["a.csv"]
    fixed = case.officer.patch(f"{case.url}/files/{file['id']}", json={"record_type": "CDR"}).json()
    assert fixed["status"] == "READY" and fixed["can_parse"]
    done = case.parse(file)[0]
    assert done["outcome"] == "PARSED" and done["summary"]["attempt"] == 2


# --- File formats ------------------------------------------------------------
def test_format_is_detected_from_content(case):
    word = io.BytesIO()
    with zipfile.ZipFile(word, "w") as archive:
        archive.writestr("word/document.xml", "x")
    samples = {
        "photo.csv": (b"\xff\xd8\xff\xe0 jpeg", "IMAGE", "NEEDS_OCR"),
        "tool.csv": (b"MZ\x90\x00\x03\x00", "UNSUPPORTED", "UNSUPPORTED"),
        "letter.docx": (word.getvalue(), "UNSUPPORTED", "UNSUPPORTED"),
        "broken.pdf": (b"%PDF-1.4 broken", "UNSUPPORTED", "UNSUPPORTED"),
        "broken.xlsx": (b"PK\x03\x04 broken", "UNSUPPORTED", "UNSUPPORTED"),
        "nothing.csv": (b"", "EMPTY", "UNSUPPORTED"),
        "notes.txt": ("மாலை 5 மணிக்கு பேசினார்", "TEXT", "READY"),
        "cdr.txt": ((CDR + CALL).replace(",", "|"), "TEXT", "READY"),
    }
    for name, (data, _, _) in samples.items():
        case.put(name, data)
    files = case.scan()
    for name, (_, file_format, status) in samples.items():
        assert (files[name]["file_format"], files[name]["status"]) == (file_format, status), name
        assert status == "READY" or files[name]["status_reason"], name
    assert files["notes.txt"]["blocked_code"] == "CHOOSE_RECORD_TYPE"
    assert files["cdr.txt"]["record_type"] == "CDR" and files["cdr.txt"]["can_parse"]


def test_cdr_values(case, sql):
    rows = ["9000010001,IN,+44 20 7946 0958,14/06/2026,10:00,5",       # foreign number
            "9000010001,OUT,04652-223344,14-Jun-2026,02:15:00 PM,00:01:05",  # landline, 12-hour
            "9000010001,SMS-IN,ad-demobk,2026-06-14,10:00:00,",
            "9000010001,VIDEO,9000010002,14/06/2026,10:00:00,5",       # unknown type is kept
            "",                                                        # blank line still counts
            "9000010001,IN,9000010002,06/14/2026,10:00:00,5",          # month first
            "9000010001,IN,9000010002,14/06/2026,,5",
            "9000010001,IN,9000010002,14/06/2026,10:00:00,abc"]
    result, detail = case.add("a.csv", "Report\n" + CDR + "\n".join(rows))
    stored = sql("SELECT source_row, counterparty, call_type::text, duration_seconds, "
                 "to_char(started_at AT TIME ZONE 'Asia/Kolkata', 'DD HH24:MI') FROM cdr_records "
                 "WHERE file_id = %s ORDER BY 1", result["file_id"]).fetchall()
    assert stored == [(3, "442079460958", "VOICE_IN", 5, "14 10:00"),
                      (4, "4652223344", "VOICE_OUT", 65, "14 14:15"),
                      (5, "AD-DEMOBK", "SMS_IN", 0, "14 10:00"), (6, "9000010002", "OTHER", 5, "14 10:00")]
    assert [(r["row"], r["reason"]) for r in detail["rejections"]] == [
        (8, "INVALID_TIMESTAMP"), (9, "MISSING_TIME"), (10, "INVALID_DURATION")]
    assert detail["rows_read"] == 7
    assert "UNKNOWN_CALL_TYPE" in {w["code"] for w in detail["warnings"]}


def test_one_strange_value_rejects_only_its_row(case):
    header = "MSISDN,Session Start,Session End,Destination IP\n"
    rows = ["9000010001,14/06/2026 10:00:00,,1.1.1.1", "9000010001,14/06/2026 10:00:00,,fe80::1%eth0",
            "9000010001,01/01/0001 00:00:00,,1.1.1.1", "9000010001,14/06/2026 10:00:00,,999.1.1.1",
            "9000010001,14/06/2026 10:00:00,14/06/2026 09:00:00,1.1.1.1"]
    result, detail = case.add("a.csv", header + "\n".join(rows))
    assert result["outcome"] == "PARSED" and result["summary"]["rows_imported"] == 1
    assert [r["reason"] for r in detail["rejections"]] == [
        "INVALID_IP", "INVALID_TIMESTAMP", "INVALID_IP", "END_BEFORE_START"]


def test_bank_layouts(case, sql):
    book = Workbook()
    book.active.append(["Account No: 123456789012"])
    book.active.append(["Date", "Description", "Withdrawal", "Deposit", "Balance"])
    for cells in (["01-06-2026", "a", 0, 1500.5, 1500.5], ["02-06-2026", "b", 100, 0, 1400.5],
                  ["03-06-2026", "c", 5, 5, 1400.5], ["", "Closing balance", "", "", 1400.5]):
        book.active.append(cells)
    book.create_sheet("Other").append(["not imported"])
    raw = io.BytesIO()
    book.save(raw)
    result, detail = case.add("a.xlsx", raw.getvalue())
    query = ("SELECT source_row, direction::text, amount::text, has_time, account_number "
             "FROM bank_transactions WHERE file_id = %s ORDER BY 1")
    assert sql(query, result["file_id"]).fetchall() == [
        (3, "CREDIT", "1500.50", False, "123456789012"), (4, "DEBIT", "100.00", False, "123456789012")]
    assert [r["reason"] for r in detail["rejections"]] == ["INVALID_AMOUNT", "MISSING_TIMESTAMP"]
    assert {"SHEET_IGNORED", "DATE_ONLY"} <= {w["code"] for w in detail["warnings"]}

    result, _ = case.add("b.csv", "Account Number;99\nDate;Time;Amount;Dr/Cr\n"
                                  "01/06/2026;09:30;1,00,000.00;Cr\n01/06/2026;09:31;Rs. 50.00;DR\n")
    assert sql(query, result["file_id"]).fetchall() == [
        (3, "CREDIT", "100000.00", True, "99"), (4, "DEBIT", "50.00", True, "99")]
    result, _ = case.add("c.csv", "Date,Debit,Credit\n01/06/2026,5,\n")
    assert result["message"] == "Account number not found in this statement"


def test_aadhaar_is_masked_everywhere(case, sql):
    header = "Mobile Number,Subscriber Name,ID Proof Number,Address\n"
    result, detail = case.add("caf.csv", header + "9000010001,A,2345 6789 0123,Aadhaar 2345-6789-0123\n"
                                                  "123,B,234567890123,x\n")
    row = sql("SELECT id_proof_last4, raw_row::text FROM caf_records WHERE file_id = %s",
              result["file_id"]).fetchone()
    assert row[0] == "0123" and "XXXX XXXX 0123" in row[1] and "6789" not in row[1]
    assert detail["rejections"][0]["cells"]["ID Proof Number"] == "XXXXXXXX0123"


def ruled_pdf(pages):
    """A small text PDF with table lines, built by hand."""
    objects, kids = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
                     b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"], []
    for title, table in pages:
        draw = [f"BT /F1 9 Tf 40 800 Td ({title}) Tj ET"]
        for r, cells in enumerate(table):
            for c, cell in enumerate(cells):
                x, y = 40 + c * 90, 760 - r * 20
                draw.append(f"{x} {y} 90 20 re S BT /F1 8 Tf {x + 3} {y + 6} Td ({cell}) Tj ET")
        stream = "\n".join(draw).encode()
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 3 0 R >> >> >>" % len(objects))
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(kids), len(kids))
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return bytes(out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start))


def test_text_pdf_statement(case, sql):
    header = ["Txn Date", "Narration", "Debit", "Credit", "Balance"]
    data = ruled_pdf([("Account Number: 555", [header, ["01/06/2026 09:00", "a", "", "500.00", "500.00"],
                                               ["bad", "b", "1.00", "", "499.00"]]),
                      ("Page 2", [header, ["02/06/2026 09:00", "c", "10.00", "", "490.00"]])])
    result, detail = case.add("a.pdf", data)
    assert result["outcome"] == "PARSED", result["message"]
    assert sql("SELECT source_row, source_page, amount::text, account_number FROM bank_transactions "
               "WHERE file_id = %s ORDER BY 1", result["file_id"]).fetchall() == [
        (1, 1, "500.00", "555"), (3, 2, "10.00", "555")]
    assert [(r["row"], r["page"]) for r in detail["rejections"]] == [(2, 1)]
