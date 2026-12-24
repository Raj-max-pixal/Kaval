"""Generate the synthetic demo evidence and its answer key.

    pip install openpyxl
    python backend/data_gen.py            # writes ./evidence_demo next to backend/

Output (identical on every run with the same seed and openpyxl version):
    evidence_demo/case_1/        link this folder to CR/104/2026
    evidence_demo/case_2/        link this folder to CR/119/2026
    evidence_demo/answer_key.json    outside both case folders: never evidence

ALL DATA IS INVENTED. IPs come from documentation ranges (RFC 5737), IMEIs and
IMSIs from test ranges, and banks, accounts and UPI handles are fictional. India
has no reserved range for fictional mobile numbers, so never dial these.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook

SEED = 1042026
NOTICE = "SYNTHETIC DEMO DATA - NOT A REAL RECORD"

# Thresholds behind the answer key. The analysis tools must use the same values.
CALL_WINDOW = timedelta(minutes=15)
RAPID_WINDOW = timedelta(minutes=30)
RAPID_MIN_CREDIT = 10_000
RAPID_MIN_SHARE = 0.80
ROUND_UNIT = 5_000

DEFINITIONS = {
    "timezone": "All source times are IST (Asia/Kolkata). Dates are day-first.",
    "source_row": "1-based physical row in the file, counting metadata and header rows.",
    "rows_read": "Non-blank rows below the header. rows_read = rows_imported + rows_rejected.",
    "phone_rule": "Strip spaces, dashes, and a +91 / 91 / 0 prefix. Valid if 10 digits starting "
                  "6-9, or an SMS sender ID such as AD-DEMOBK. Anything else is rejected.",
    "voice_call": "VOICE_IN or VOICE_OUT. SMS and CALL_FORWARD rows are not voice calls.",
    "night_calls": "Voice calls with 02:00:00 <= start time < 04:00:00 IST.",
    "top_contacts": "Voice calls per counterparty in one target's CDR, most calls first.",
    "round_amount": f"Amount is a multiple of {ROUND_UNIT} (either direction).",
    "rapid_credit_debit": f"A credit >= {RAPID_MIN_CREDIT} where debits from the same account in the "
                          f"next 30 minutes total >= {RAPID_MIN_SHARE:.0%} of it. Timed rows only.",
    "identity_links": "CAF_KYC: CAF number equals the statement's registered mobile and the names "
                      "match (ignoring case). UPI_MATCH: the UPI handle is a phone number that "
                      "appears in the same case's CDR or CAF.",
    "call_to_cash": "A timed transaction and a voice call in the same case, where the call starts "
                    "within 15 minutes before or after (inclusive) and involves a phone linked to "
                    "either side of the transaction. Date-only rows never match.",
    "ip_sessions": "IPDR sessions of a linked phone that were open at the transaction time.",
    "wording": "Every result is an indicator to verify, not a conclusion of guilt.",
}

# --- Cast --------------------------------------------------------------------
SUSPECT = "9000010001"          # SHARED: case 1 target; calls the victim in case 2
ACCOMPLICE = "9000010002"
VICTIM_1 = "9000010003"
VICTIM_3 = "9000010004"
VICTIM_4 = "9000010005"
SUSPECT_2 = "9000020001"        # new SIM used in the shared handset
VICTIM_2 = "9000020002"

MULE_ACCOUNT = "900100200301"   # SHARED: case 1 statement; case 2 beneficiary
LAYER_ACCOUNT = "900100200302"
EXIT_ACCOUNT = "900100200303"
VICTIM_1_ACCOUNT = "900100200401"
VICTIM_3_ACCOUNT = "900100200402"
VICTIM_4_ACCOUNT = "900100200403"
VICTIM_2_ACCOUNT = "900100200501"
ACCOMPLICE_UPI = f"{ACCOMPLICE}@demoupi"
SUSPECT_2_UPI = f"{SUSPECT_2}@demoupi"

SHARED_IP = "203.0.113.77"      # SHARED: public IP in both IPDRs
COMMON_DNS_IP = "192.0.2.53"    # harmless overlap: everyone uses it
BANK_SENDER = "AD-DEMOBK"       # harmless overlap: bank SMS alerts


def imei(serial: int) -> str:
    """Test-range IMEI (TAC starts with 00) with a valid Luhn check digit."""
    body = f"00101700{serial:06d}"
    total = sum(sum(divmod(int(d) * (1 + i % 2), 10)) for i, d in enumerate(body))
    return f"{body}{-total % 10}"


SHARED_IMEI = imei(777001)      # SHARED: both suspect SIMs used this handset
VICTIM_2_IMEI = imei(222002)


def imsi(phone: str) -> str:
    return "00101" + phone      # MCC 001 is the test network


def at(day: str, clock: str) -> datetime:
    return datetime.fromisoformat(f"2026-{day} {clock}")


# --- Rows and files ----------------------------------------------------------
@dataclass
class Row:
    cells: list[Any]                    # exactly what is written to the file
    data: dict[str, Any] | None = None  # normalised values; None for a bad row
    reject: str | None = None
    number: int = 0                     # source_row, set when the file is built


@dataclass
class DataFile:
    name: str
    record_type: str
    metadata: list[list[str]]
    header: list[str]
    rows: list[Row]
    encoding: str = "utf-8"
    date_only: bool = False
    info: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for number, row in enumerate(self.rows, self.header_row + 1):
            row.number = number
            if row.data is not None:
                row.data.update(self.info, file=self.name, row=number)

    @property
    def header_row(self) -> int:
        return len(self.metadata) + 1

    @property
    def good(self) -> list[dict[str, Any]]:
        return [r.data for r in self.rows if r.data is not None]

    def to_bytes(self) -> bytes:
        table = [*self.metadata, self.header, *(r.cells for r in self.rows)]
        if self.name.endswith(".csv"):
            out = io.StringIO(newline="")
            csv.writer(out, lineterminator="\r\n").writerows(table)
            return out.getvalue().encode(self.encoding)
        return xlsx_bytes(table)

    def summary(self) -> dict[str, Any]:
        bad = [r for r in self.rows if r.reject]
        return {
            "record_type": self.record_type,
            "expected_status": "READY",
            "metadata_rows": len(self.metadata),
            "header_row": self.header_row,
            "rows_read": len(self.rows),
            "rows_imported": len(self.rows) - len(bad),
            "rows_rejected": len(bad),
            "rejections": [{"row": r.number, "reason": r.reject} for r in bad],
            "date_only": self.date_only,
        }


def xlsx_bytes(table: list[list[Any]]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    for cells in table:
        sheet.append(cells)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, date):
                cell.number_format = "DD/MM/YYYY"
    raw = io.BytesIO()
    book.save(raw)

    # openpyxl stamps the current time; remove it so SHA-256 stays the same.
    fixed = io.BytesIO()
    with zipfile.ZipFile(raw) as src, zipfile.ZipFile(fixed, "w") as dst:
        for name in src.namelist():
            body = src.read(name)
            if name == "docProps/core.xml":
                body = re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b"2026-01-01T00:00:00Z", body)
            dst.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), body)
    return fixed.getvalue()


def scanned_pdf_bytes() -> bytes:
    """A valid one-page PDF holding only a picture, so it has no text layer."""
    width, height = 424, 600
    rng = random.Random(SEED)
    bitmap = bytearray()
    for y in range(height):
        if y % 20 == 0:
            line = [0x00 if 5 < x < rng.randint(30, 48) and rng.random() > 0.15 else 0xFF
                    for x in range(width // 8)]
        bitmap += bytes(line) if y % 20 < 7 and 40 < y < 560 else b"\xff" * (width // 8)
    page = b"q 595 0 0 842 0 0 cm /Im0 Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /XObject << /Im0 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(page), page),
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
        b"/BitsPerComponent 1 /Length %d >>\nstream\n%s\nendstream"
        % (width, height, len(bitmap), bytes(bitmap)),
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def zip_bytes() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(zipfile.ZipInfo("readme.txt", (2026, 1, 1, 0, 0, 0)), NOTICE)
    return out.getvalue()


# --- CDR ---------------------------------------------------------------------
CDR_HEADER = ["Target No", "Call Type", "B Party No", "Call Date", "Call Time", "Duration (Sec)",
              "First Cell ID", "Last Cell ID", "Cell Address", "IMEI", "IMSI", "Roaming Circle",
              "Forwarded To"]
# A second operator's column names, so the parser needs real header mapping.
CDR_HEADER_ALT = ["MSISDN", "Direction", "Other Party", "Date", "Time", "Duration",
                  "Start Cell", "End Cell", "Site Address", "IMEI No", "IMSI No", "Circle",
                  "Diverted To"]
CALL_LABELS = {"VOICE_IN": "IN", "VOICE_OUT": "OUT", "SMS_IN": "SMS-IN", "SMS_OUT": "SMS-OUT",
               "CALL_FORWARD": "CALL-FWD"}


class CdrBuilder:
    def __init__(self, rng: random.Random, target: str, handset: str, town: str,
                 keep_clear: list[datetime]) -> None:
        self.rng, self.target, self.handset, self.town = rng, target, handset, town
        self.keep_clear = keep_clear    # no random call within 40 min of these
        self.calls: list[dict[str, Any]] = []

    def add(self, when: datetime, kind: str, other: str, seconds: int = 0,
            forwarded_to: str | None = None) -> None:
        self.calls.append(dict(msisdn=self.target, counterparty=other, call_type=kind,
                               started_at=when, duration_seconds=seconds, imei=self.handset,
                               imsi=imsi(self.target), forwarded_to=forwarded_to))

    def _free(self, when: datetime, seconds: int) -> bool:
        end = when + timedelta(seconds=seconds)
        return all(abs(when - t) > timedelta(minutes=40) for t in self.keep_clear) and all(
            end < c["started_at"] or when > c["started_at"] + timedelta(seconds=c["duration_seconds"])
            for c in self.calls)

    def random_calls(self, first: date, days: int, contacts: list[str]) -> list[dict[str, Any]]:
        start = len(self.calls)
        for other in contacts:
            while True:
                when = datetime.combine(first, datetime.min.time()) + timedelta(
                    days=self.rng.randrange(days), seconds=self.rng.randrange(7 * 3600, 22 * 3600))
                seconds = self.rng.randint(8, 420)
                if self._free(when, seconds):
                    break
            self.add(when, self.rng.choice(["VOICE_IN", "VOICE_OUT"]), other, seconds)
        return self.calls[start:]

    def random_sms(self, first: date, days: int, count: int, contacts: list[str]) -> None:
        for _ in range(count):
            when = datetime.combine(first, datetime.min.time()) + timedelta(
                days=self.rng.randrange(days), seconds=self.rng.randrange(7 * 3600, 22 * 3600))
            self.add(when, self.rng.choice(["SMS_IN", "SMS_OUT"]), self.rng.choice(contacts))

    def _written_phone(self, phone: str) -> str:
        """Operators write the same number in different ways."""
        if not phone.isdigit():
            return phone
        return self.rng.choices(["", "+91-", "91", "0"], [70, 10, 10, 10])[0] + phone

    def _cells(self, call: dict[str, Any]) -> list[Any]:
        first, last = self.rng.randint(1, 12), self.rng.randint(1, 12)
        when = call["started_at"]
        return [call["msisdn"], CALL_LABELS[call["call_type"]],
                self._written_phone(call["counterparty"]), when.strftime("%d/%m/%Y"),
                when.strftime("%H:%M:%S"), str(call["duration_seconds"]),
                f"DEMO-{self.town[:3].upper()}-{first:03d}", f"DEMO-{self.town[:3].upper()}-{last:03d}",
                f"Demo Tower {first}, {self.town}", call["imei"], call["imsi"], "Tamil Nadu",
                call["forwarded_to"] or ""]

    def build(self, name: str, operator: str, period: str, alt: bool = False) -> DataFile:
        rows = [Row(self._cells(c), c) for c in sorted(self.calls, key=lambda c: c["started_at"])]
        # Bad rows are damaged copies placed between the good ones.
        damage = [("MISSING_TIMESTAMP", {3: "", 4: ""}), ("INVALID_PHONE", {2: "90000ABC12"}),
                  ("INVALID_TIMESTAMP", {3: "31/02/2026", 4: "25:61:00"}),
                  ("INVALID_PHONE", {2: "9.00001E+09"})]
        spots = sorted(self.rng.sample(range(5, len(rows)), len(damage)), reverse=True)
        for spot, (reason, changes) in zip(spots, damage):
            cells = list(rows[spot].cells)
            for index, value in changes.items():
                cells[index] = value
            rows.insert(spot, Row(cells, reject=reason))
        metadata = [[NOTICE], [f"{operator} - Call Detail Record - Target: {self.target}"],
                    [f"Period: {period} - All times IST"]]
        if alt:
            metadata = [[NOTICE], [f"{operator} CDR for {self.target}, {period}, IST"]]
        return DataFile(name, "CDR", metadata, CDR_HEADER_ALT if alt else CDR_HEADER, rows)


# --- IPDR --------------------------------------------------------------------
IPDR_HEADER = ["MSISDN", "Session Start", "Session End", "Private IP", "NAT Public IP",
               "NAT Public Port", "Destination IP", "Destination Port", "Bytes Up", "Bytes Down",
               "IMEI", "IMSI", "Cell ID"]


def build_ipdr(rng: random.Random, name: str, phone: str, first: date, days: int, count: int,
               planted: list[tuple[datetime, datetime]], public_prefix: str,
               destinations: range) -> DataFile:
    sessions = [(start, end, SHARED_IP) for start, end in planted]
    while len(sessions) < count:
        start = datetime.combine(first, datetime.min.time()) + timedelta(
            days=rng.randrange(days), seconds=rng.randrange(6 * 3600, 23 * 3600))
        end = start + timedelta(seconds=rng.randint(30, 1500))
        if all(end < s or start > e for s, e, _ in sessions):
            sessions.append((start, end, f"{public_prefix}.{rng.randint(1, 60)}"))
    rows = []
    for start, end, public_ip in sorted(sessions):
        data = dict(msisdn=phone, started_at=start, ended_at=end,
                    private_ip=f"10.20.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
                    public_ip=public_ip, public_port=rng.randint(1024, 65535),
                    destination_ip=COMMON_DNS_IP if rng.random() < 0.15
                    else f"192.0.2.{rng.choice(destinations)}",
                    destination_port=443, bytes_up=rng.randint(500, 900_000),
                    bytes_down=rng.randint(5_000, 40_000_000), imei=SHARED_IMEI, imsi=imsi(phone))
        if data["destination_ip"] == COMMON_DNS_IP:
            data["destination_port"] = 53
        cells = [str(v) for v in data.values()] + [f"DEMO-IP-{rng.randint(1, 12):03d}"]
        rows.append(Row(cells, data))
    for spot, reason, column, value in [(60, "INVALID_IP", 4, "999.1.1.1"),
                                        (25, "MISSING_TIMESTAMP", 1, "")]:
        cells = list(rows[spot].cells)
        cells[column] = value
        rows.insert(spot, Row(cells, reject=reason))
    metadata = [[NOTICE], [f"IP Detail Record - Target: {phone} - All times IST"]]
    return DataFile(name, "IPDR", metadata, IPDR_HEADER, rows)


# --- CAF ---------------------------------------------------------------------
CAF_HEADER = ["Mobile Number", "Subscriber Name", "Father/Guardian Name", "Date of Birth", "Address",
              "Alternate Number", "Email", "ID Proof Type", "ID Proof Number", "Operator",
              "Activation Date", "IMSI", "ICCID", "Point of Sale"]


def build_caf(name: str, people: list[tuple], bad: tuple[str, str, str], **kwargs: Any) -> DataFile:
    rows = []
    for i, (phone, person, guardian, born, address, alternate, activated) in enumerate(people):
        email = f"{person.split()[0].lower()}{i}@example.com"
        cells = [phone, person, guardian, born, address, alternate, email, "Aadhaar",
                 f"XXXX-XXXX-{1000 + i * 37}", "Demo Telecom", activated, imsi(phone),
                 f"8900100{phone}{i:02d}", f"Demo Mobiles {i + 1}"]
        rows.append(Row(cells, dict(msisdn=phone, subscriber_name=person, email=email,
                                    alternate_number=alternate or None, imsi=imsi(phone))))
    phone, person, reason = bad
    rows.insert(3, Row([phone, person] + [""] * 12, reject=reason))
    return DataFile(name, "CAF", [[NOTICE]], CAF_HEADER, rows, **kwargs)


# --- Bank --------------------------------------------------------------------
def rupees(amount: int | float, indian_commas: bool) -> str:
    whole, paise = f"{amount:.2f}".split(".")
    if indian_commas and len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        whole = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    return f"{whole}.{paise}"


def txn(when: datetime, direction: str, amount: float, channel: str, name: str,
        account: str = "", upi: str = "", ref: str = "") -> dict[str, Any]:
    return dict(txn_at=when, direction=direction, amount=amount, channel=channel,
                counterparty_name=name, counterparty_account=account or None,
                counterparty_upi=upi or None, reference_no=ref)


BANK_HEADER = ["Txn Date", "Narration", "Channel", "Ref No", "Counterparty Name",
               "Counterparty A/c", "Counterparty UPI", "Debit", "Credit", "Balance"]


def small_txns(rng: random.Random, first: date, days: int, count: int, tag: str,
               avoid: list[datetime]) -> list[dict[str, Any]]:
    """Ordinary shop payments: never round, never near a listed time."""
    found: list[dict[str, Any]] = []
    while len(found) < count:
        when = datetime.combine(first, datetime.min.time()) + timedelta(
            days=rng.randrange(days), seconds=rng.randrange(8 * 3600, 21 * 3600))
        if any(abs(when - t) <= timedelta(minutes=45) for t in avoid):
            continue
        shop = rng.randint(1, 15)
        found.append(txn(when, "DEBIT", rng.randint(40, 900) + 0.5, "UPI", f"Demo Shop {tag}{shop}",
                         upi=f"demoshop{tag.lower()}{shop}@demoupi", ref=f"{tag}{len(found):09d}"))
    return found


def build_bank(name: str, account: str, holder: str, mobile: str, opening: float,
               txns: list[dict[str, Any]], period: str, date_only: bool = False,
               indian_commas: bool = False) -> DataFile:
    balance, rows = opening, []
    for t in sorted(txns, key=lambda t: t["txn_at"]):
        balance += t["amount"] if t["direction"] == "CREDIT" else -t["amount"]
        assert balance >= 0, f"{name}: overdrawn at {t['txn_at']}"
        t["has_time"] = not date_only
        if date_only:   # a true Excel date cell, which libraries read back as midnight
            t["txn_at"] = datetime.combine(t["txn_at"].date(), datetime.min.time())
            written: Any = t["txn_at"].date()
        else:
            written = t["txn_at"].strftime("%d-%m-%Y %H:%M:%S")
        amount = rupees(t["amount"], indian_commas)
        rows.append(Row([
            written, f"{t['channel']}/{t['reference_no']}/{t['counterparty_name']}", t["channel"],
            t["reference_no"], t["counterparty_name"], t["counterparty_account"] or "",
            t["counterparty_upi"] or "", amount if t["direction"] == "DEBIT" else "",
            amount if t["direction"] == "CREDIT" else "", rupees(balance, indian_commas)], t))
    bad = [("INVALID_AMOUNT", {7: "N/A", 8: ""}), ("MISSING_TIMESTAMP", {0: ""})]
    if not date_only:
        bad.append(("INVALID_AMOUNT", {7: "12,3X0.00", 8: ""}))
    for i, (reason, changes) in enumerate(bad):
        spot = len(rows) - 2 - i * 3
        cells = list(rows[spot].cells)
        for index, value in changes.items():
            cells[index] = value
        rows.insert(spot, Row(cells, reject=reason))
    metadata = [[NOTICE], ["Bank", "Demo Bank"], ["Account Number", account],
                ["Account Holder", holder], ["Registered Mobile", mobile],
                ["IFSC", "DEMO0000001"], ["Period", period]]
    return DataFile(name, "BANK_STATEMENT", metadata, BANK_HEADER, rows, date_only=date_only,
                    info=dict(account_number=account, account_holder=holder,
                              registered_mobile=mobile))


# --- Case 1: Nagercoil -------------------------------------------------------
def build_case_1(rng: random.Random) -> list[DataFile]:
    june = date(2026, 6, 1)
    transfers = [
        # 1. Rs 1,00,000 in, 95% out within 12 minutes
        txn(at("06-14", "10:55:20"), "CREDIT", 100_000, "IMPS", "Lakshmi R", VICTIM_1_ACCOUNT, ref="N000000001"),
        txn(at("06-14", "11:01:05"), "DEBIT", 50_000, "IMPS", "Selvam P", LAYER_ACCOUNT, ref="N000000002"),
        txn(at("06-14", "11:06:40"), "DEBIT", 45_000, "UPI", "Selvam P", upi=ACCOMPLICE_UPI, ref="N000000003"),
        # 2. Rs 2,00,000 in, 97.5% out within 13 minutes
        txn(at("06-14", "14:19:10"), "CREDIT", 200_000, "IMPS", "Lakshmi R", VICTIM_1_ACCOUNT, ref="N000000004"),
        txn(at("06-14", "14:24:30"), "DEBIT", 100_000, "IMPS", "Selvam P", LAYER_ACCOUNT, ref="N000000005"),
        txn(at("06-14", "14:31:55"), "DEBIT", 95_000, "IMPS", "Demo Traders", EXIT_ACCOUNT, ref="N000000006"),
        # 3. Rs 50,000 in, 98% out within 13 minutes
        txn(at("06-17", "16:10:00"), "CREDIT", 50_000, "IMPS", "Joseph A", VICTIM_3_ACCOUNT, ref="N000000007"),
        txn(at("06-17", "16:22:30"), "DEBIT", 49_000, "IMPS", "Selvam P", LAYER_ACCOUNT, ref="N000000008"),
        # Decoy: the money leaves three hours later, so it is NOT rapid
        txn(at("06-20", "11:00:00"), "CREDIT", 60_000, "IMPS", "Fathima S", VICTIM_4_ACCOUNT, ref="N000000009"),
        txn(at("06-20", "14:05:00"), "DEBIT", 55_000, "IMPS", "Selvam P", LAYER_ACCOUNT, ref="N000000010"),
    ]
    times = [t["txn_at"] for t in transfers]

    cdr = CdrBuilder(rng, SUSPECT, SHARED_IMEI, "Nagercoil", times)
    for when, kind, other, seconds in [
        (at("06-14", "10:41:30"), "VOICE_OUT", VICTIM_1, 640),
        (at("06-14", "10:57:05"), "VOICE_OUT", ACCOMPLICE, 70),
        (at("06-14", "14:06:00"), "VOICE_OUT", VICTIM_1, 540),
        (at("06-14", "14:22:40"), "VOICE_IN", ACCOMPLICE, 45),
        (at("06-17", "16:01:15"), "VOICE_OUT", VICTIM_3, 380),
        (at("06-17", "16:14:00"), "VOICE_OUT", ACCOMPLICE, 50),
        (at("06-20", "09:30:00"), "VOICE_OUT", VICTIM_4, 420),
        # Trap: just after midnight on date-only transaction days. Treating a bare
        # date as 00:00 would wrongly match these calls.
        (at("06-14", "00:04:10"), "VOICE_OUT", ACCOMPLICE, 95),
        (at("06-17", "00:02:30"), "VOICE_IN", ACCOMPLICE, 60),
        # Edges of the 02:00-04:00 window: only 03:59:59 is inside
        (at("06-16", "01:59:58"), "VOICE_OUT", "9000012901", 1),
        (at("06-16", "03:59:59"), "VOICE_OUT", "9000012902", 0),
        (at("06-16", "04:00:00"), "VOICE_OUT", "9000012903", 12),
        (at("06-16", "02:30:00"), "SMS_OUT", "9000012904", 0),   # SMS, not a call
    ]:
        cdr.add(when, kind, other, seconds)
    for i in range(18):     # the night-time burst
        cdr.add(at("06-15", "02:03:00") + timedelta(minutes=6 * i, seconds=rng.randint(0, 59)),
                "VOICE_OUT", f"90000120{i:02d}", rng.randint(5, 90))
    for when in (at("06-14", "12:10:00"), at("06-18", "18:45:00")):
        cdr.add(when, "CALL_FORWARD", VICTIM_1, 30, forwarded_to=ACCOMPLICE)
    for when in times:
        cdr.add(when + timedelta(seconds=6), "SMS_IN", BANK_SENDER)
    regulars = [f"90000110{i:02d}" for i in range(1, 5)]
    others = [f"90000111{i:02d}" for i in range(80)]
    contacts = [ACCOMPLICE] * 55
    for phone, count in zip(regulars, (41, 33, 27, 21)):
        contacts += [phone] * count
    contacts += [rng.choice(others) for _ in range(330)]
    cdr.random_calls(june, 30, contacts)
    cdr.random_sms(june, 30, 120, others)

    voice_times = [c["started_at"] for c in cdr.calls if c["call_type"].startswith("VOICE")]
    mule = build_bank("bank_mule_account_june.csv", MULE_ACCOUNT, "MURUGAN K", SUSPECT, 45_000,
                      transfers + quiet_txns(rng, june, 30, 28, "A", times, voice_times),
                      "01-06-2026 to 30-06-2026", indian_commas=True)

    # The other side of the same transfers (same Ref No), with dates but no times.
    layer = [txn(t["txn_at"], "CREDIT", t["amount"], "IMPS", "Murugan K", MULE_ACCOUNT,
                 ref=t["reference_no"])
             for t in transfers if t["counterparty_account"] == LAYER_ACCOUNT]
    layer += [txn(at(day, "12:00:00") + timedelta(hours=8), "DEBIT", 10_000, "ATM", "Cash withdrawal",
                  ref=f"T{i:09d}")
              for i, day in enumerate(["06-14", "06-14", "06-15", "06-15", "06-17", "06-18", "06-20"])]
    layer += small_txns(rng, june, 30, 14, "B", [])
    layer_file = build_bank("bank_layer_account_june.xlsx", LAYER_ACCOUNT, "SELVAM P", ACCOMPLICE,
                            20_000, layer, "01-06-2026 to 30-06-2026", date_only=True)

    ipdr = build_ipdr(rng, "ipdr_suspect_june.xlsx", SUSPECT, june, 30, 260,
                      [(at("06-14", "10:50:00"), at("06-14", "11:12:00")),
                       (at("06-14", "14:10:00"), at("06-14", "14:40:00")),
                       (at("06-17", "16:05:00"), at("06-17", "16:30:00"))],
                      "203.0.113", range(100, 141))
    caf = build_caf("caf_subscribers.xlsx", [
        (SUSPECT, "Murugan K", "Kannan V", "12/03/1991", "12, மீனாட்சி தெரு, நாகர்கோவில்", "", "05/01/2026"),
        (ACCOMPLICE, "Selvam P", "Perumal S", "23/08/1994", "4, Demo Street, Nagercoil", "", "11/02/2026"),
        (VICTIM_1, "Lakshmi R", "Raman T", "02/11/1968", "7, Demo Nagar, Nagercoil", "", "19/07/2015"),
        (regulars[0], "Anand M", "Mani K", "30/05/1990", "9, Demo Road, Nagercoil", "", "08/09/2019"),
        (regulars[1], "Revathi S", "Sekar J", "14/01/1988", "21, Demo Colony, Nagercoil", "", "27/04/2018"),
    ], ("", "Unknown Subscriber", "INVALID_PHONE"))
    return [cdr.build("cdr_suspect_june.csv", "Demo Telecom", "01/06/2026 to 30/06/2026"),
            ipdr, caf, mule, layer_file]


def quiet_txns(rng: random.Random, first: date, days: int, count: int, tag: str,
               planted: list[datetime], calls: list[datetime]) -> list[dict[str, Any]]:
    """Small payments with no call within 15 minutes, so every match is planted."""
    chosen: list[dict[str, Any]] = []
    for t in small_txns(rng, first, days, count * 60, tag, planted):
        if all(abs(t["txn_at"] - c) > CALL_WINDOW + timedelta(minutes=1) for c in calls):
            chosen.append(t)
        if len(chosen) == count:
            return chosen
    raise RuntimeError("not enough quiet moments; use fewer calls")


# --- Case 2: Tirunelveli -----------------------------------------------------
def build_case_2(rng: random.Random) -> list[DataFile]:
    june_20, july = date(2026, 6, 20), date(2026, 7, 1)
    transfers = [
        txn(at("07-02", "11:33:15"), "DEBIT", 150_000, "IMPS", "Murugan K", MULE_ACCOUNT, ref="P000000001"),
        txn(at("07-02", "12:18:40"), "DEBIT", 90_000, "UPI", "Karthik D", upi=SUSPECT_2_UPI, ref="P000000002"),
        txn(at("06-30", "09:00:00"), "CREDIT", 38_250.75, "NEFT", "Demo Employer", "900100200601", ref="P000000003"),
    ]
    times = [t["txn_at"] for t in transfers]

    victim = CdrBuilder(rng, VICTIM_2, VICTIM_2_IMEI, "Tirunelveli", times)
    suspect = CdrBuilder(rng, SUSPECT_2, SHARED_IMEI, "Tirunelveli", times)
    # The case 1 suspect makes the first contact.
    victim.add(at("07-01", "18:20:00"), "VOICE_IN", SUSPECT, 310)
    victim.add(at("07-02", "11:20:10"), "VOICE_IN", SUSPECT, 700)
    victim.add(at("07-02", "11:41:00"), "VOICE_IN", SUSPECT, 120)
    # Calls between the two targets appear in both CDRs.
    for when, seconds in [(at("07-02", "12:09:30"), 480), (at("07-02", "12:25:00"), 95),
                          (at("07-03", "10:15:00"), 60)]:
        suspect.add(when, "VOICE_OUT", VICTIM_2, seconds)
        victim.add(when, "VOICE_IN", SUSPECT_2, seconds)
    for i in range(4):
        suspect.add(at("07-03", "02:11:00") + timedelta(minutes=17 * i), "VOICE_OUT",
                    f"90000240{i:02d}", rng.randint(5, 60))
    for when in times:
        victim.add(when + timedelta(seconds=6), "SMS_IN", BANK_SENDER)

    family = [f"90000220{i:02d}" for i in range(1, 6)]
    others = [f"90000221{i:02d}" for i in range(40)]
    contacts = [p for p, n in zip(family, (38, 29, 20, 14, 10)) for _ in range(n)]
    victim.random_calls(june_20, 31, contacts + [rng.choice(others) for _ in range(90)])
    victim.random_sms(june_20, 31, 40, others)

    crew = [f"90000230{i:02d}" for i in range(1, 6)]
    targets = [f"90000231{i:02d}" for i in range(70)]
    contacts = [p for p, n in zip(crew, (36, 28, 22, 15, 11)) for _ in range(n)]
    suspect.random_calls(july, 20, contacts + [rng.choice(targets) for _ in range(200)])
    suspect.random_sms(july, 20, 50, targets)

    voice_times = [c["started_at"] for c in victim.calls if c["call_type"].startswith("VOICE")]
    bank = build_bank("bank_victim_account.csv", VICTIM_2_ACCOUNT, "MEENA V", VICTIM_2, 310_000,
                      transfers + quiet_txns(rng, june_20, 31, 24, "C", times, voice_times),
                      "20-06-2026 to 20-07-2026")
    ipdr = build_ipdr(rng, "ipdr_suspect_july.csv", SUSPECT_2, july, 20, 180,
                      [(at("07-02", "11:15:00"), at("07-02", "11:50:00")),
                       (at("07-02", "12:05:00"), at("07-02", "12:30:00"))],
                      "198.51.100", range(150, 191))
    caf = build_caf("caf_subscribers.csv", [
        (SUSPECT_2, "Karthik D", "Durai M", "17/06/1996", "3, Demo Lane, Tirunelveli", SUSPECT, "30/06/2026"),
        (VICTIM_2, "Meena V", "Velu C", "09/09/1972", "15, நெல்லையப்பர் தெரு, திருநெல்வேலி", "", "02/05/2014"),
        (family[0], "Arun V", "Velu C", "21/12/1998", "15, Demo Street, Tirunelveli", "", "16/08/2017"),
        (crew[0], "Prakash N", "Natarajan B", "05/07/1993", "8, Demo Nagar, Tirunelveli", "", "29/06/2026"),
    ], ("98765", "Ramesh T", "INVALID_PHONE"), encoding="utf-8-sig")
    return [victim.build("cdr_victim.csv", "Demo Telecom", "20/06/2026 to 20/07/2026"),
            suspect.build("cdr_suspect_july.xlsx", "Demo Mobile", "01/07/2026 to 20/07/2026", alt=True),
            ipdr, caf, bank]


# --- Answer key --------------------------------------------------------------
def cite(record: dict[str, Any]) -> dict[str, Any]:
    return {"file": record["file"], "row": record["row"]}


def is_voice(call: dict[str, Any]) -> bool:
    return call["call_type"] in ("VOICE_IN", "VOICE_OUT")


def money(value: float) -> str:
    return f"{value:.2f}"


def analyse(files: list[DataFile]) -> dict[str, Any]:
    records: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in files:
        records[f.record_type] += f.good
    calls, banks, cafs = records["CDR"], records["BANK_STATEMENT"], records["CAF"]
    timed = sorted((t for t in banks if t["has_time"]), key=lambda t: t["txn_at"])

    by_target = {}
    for target in sorted({c["msisdn"] for c in calls}):
        voice = [c for c in calls if c["msisdn"] == target and is_voice(c)]
        counts = Counter(c["counterparty"] for c in voice)
        top = counts.most_common(6)
        assert len({n for _, n in top}) == 6, f"tie in top contacts of {target}"
        busiest = Counter(c["started_at"].date().isoformat() for c in voice).most_common(2)
        assert busiest[0][1] > busiest[1][1], f"tie in busiest day of {target}"
        night = sorted((c for c in voice if 2 <= c["started_at"].hour < 4), key=lambda c: c["row"])
        by_target[target] = {
            "total_records": sum(c["msisdn"] == target for c in calls),
            "voice_calls": len(voice),
            "top_contacts": [
                {"phone": p, "calls": n, "total_seconds": sum(
                    c["duration_seconds"] for c in voice if c["counterparty"] == p)}
                for p, n in top[:5]],
            "night_calls": {
                "count": len(night),
                "by_date": dict(sorted(Counter(c["started_at"].date().isoformat() for c in night).items())),
                "citations": [cite(c) for c in night]},
            "busiest_day": {"date": busiest[0][0], "voice_calls": busiest[0][1]},
            "call_forwarding": [
                {"at": c["started_at"].isoformat(), "from": c["counterparty"],
                 "forwarded_to": c["forwarded_to"], "citation": cite(c)}
                for c in calls if c["msisdn"] == target and c["call_type"] == "CALL_FORWARD"],
        }

    rapid = []
    for credit in timed:
        if credit["direction"] != "CREDIT" or credit["amount"] < RAPID_MIN_CREDIT:
            continue
        debits = [t for t in timed if t["direction"] == "DEBIT"
                  and t["account_number"] == credit["account_number"]
                  and credit["txn_at"] < t["txn_at"] <= credit["txn_at"] + RAPID_WINDOW]
        out = sum(t["amount"] for t in debits)
        if out >= RAPID_MIN_SHARE * credit["amount"]:
            rapid.append({"account": credit["account_number"], "credit_at": credit["txn_at"].isoformat(),
                          "credit_amount": money(credit["amount"]), "debited_amount": money(out),
                          "credit_citation": cite(credit),
                          "debit_citations": [cite(t) for t in debits]})

    # Phone to account / UPI links
    links = []
    for f in files:
        if f.record_type != "BANK_STATEMENT":
            continue
        for caf in cafs:
            if (caf["msisdn"] == f.info["registered_mobile"]
                    and caf["subscriber_name"].lower() == f.info["account_holder"].lower()):
                mobile_row = 1 + [m[0] for m in f.metadata].index("Registered Mobile")
                links.append({"phone_number": caf["msisdn"], "bank_account": f.info["account_number"],
                              "upi_id": None, "link_source": "CAF_KYC",
                              "citations": [cite(caf), {"file": f.name, "row": mobile_row}]})
    phones = {c["counterparty"] for c in calls} | {c["msisdn"] for c in calls + cafs}
    for upi in sorted({t["counterparty_upi"] for t in banks if t["counterparty_upi"]}):
        if (phone := upi.split("@")[0]) in phones:
            links.append({"phone_number": phone, "bank_account": None, "upi_id": upi,
                          "link_source": "UPI_MATCH",
                          "citations": [cite(t) for t in banks if t["counterparty_upi"] == upi]})

    def linked_phones(t: dict[str, Any]) -> set[str]:
        return {l["phone_number"] for l in links
                if (l["bank_account"] and l["bank_account"] in (t["account_number"], t["counterparty_account"]))
                or (l["upi_id"] and l["upi_id"] == t["counterparty_upi"])}

    def nearby_calls(t: dict[str, Any]) -> list[dict[str, Any]]:
        linked = linked_phones(t)
        return [c for c in calls if is_voice(c) and linked & {c["msisdn"], c["counterparty"]}
                and abs(c["started_at"] - t["txn_at"]) <= CALL_WINDOW]

    fusion = []
    for t in timed:
        if near := nearby_calls(t):
            fusion.append({
                "transaction": {"at": t["txn_at"].isoformat(), "direction": t["direction"],
                                "amount": money(t["amount"]), "citation": cite(t)},
                "calls": [{"at": c["started_at"].isoformat(), "msisdn": c["msisdn"],
                           "counterparty": c["counterparty"],
                           "minutes_from_transaction": round(
                               (c["started_at"] - t["txn_at"]).total_seconds() / 60, 2),
                           "citation": cite(c)} for c in near],
                "ip_sessions": [{"public_ip": s["public_ip"], "public_port": s["public_port"],
                                 "citation": cite(s)} for s in records["IPDR"]
                                if s["msisdn"] in linked_phones(t)
                                and s["started_at"] <= t["txn_at"] <= s["ended_at"]]})

    round_amounts = [t for t in banks if t["amount"] % ROUND_UNIT == 0]
    date_only = [t for t in banks if not t["has_time"]]
    return {
        "record_counts": {kind: len(rows) for kind, rows in sorted(records.items())},
        "cdr_by_target": by_target,
        "rapid_credit_debit": rapid,
        "round_amounts": {"count": len(round_amounts), "citations": [cite(t) for t in round_amounts]},
        "identity_links": links,
        "call_to_cash": fusion,
        "date_only_guard": {
            "date_only_transactions": len(date_only),
            "expected_call_matches": 0,
            "wrong_matches_if_dates_are_read_as_midnight": sum(len(nearby_calls(t)) for t in date_only)},
    }


ENTITY_FIELDS = {
    "PHONE": ("msisdn", "counterparty", "forwarded_to", "alternate_number", "registered_mobile"),
    "IMEI": ("imei",), "IMSI": ("imsi",), "BANK_ACCOUNT": ("account_number", "counterparty_account"),
    "UPI": ("counterparty_upi",), "IP": ("public_ip", "destination_ip"), "EMAIL": ("email",),
}


def shared_entities(cases: dict[str, list[DataFile]]) -> dict[str, Any]:
    seen: dict[tuple[str, str], dict[str, dict]] = defaultdict(lambda: defaultdict(dict))
    for case, files in cases.items():
        for f in files:
            for record in f.good:
                for kind, columns in ENTITY_FIELDS.items():
                    for column in columns:
                        if value := record.get(column):
                            hit = seen[kind, value][case].setdefault(
                                (f.name, column), {"file": f.name, "field": column, "rows": 0,
                                                   "first_row": record["row"]})
                            hit["rows"] += 1
    shared = [{"type": kind, "value": value,
               "found_in": {case: list(hits.values()) for case, hits in by_case.items()}}
              for (kind, value), by_case in sorted(seen.items()) if len(by_case) > 1]
    harmless = {BANK_SENDER: "Bank SMS sender ID; every customer receives it.",
                COMMON_DNS_IP: "Common DNS server; every phone contacts it."}
    planted = {SUSPECT, SHARED_IMEI, MULE_ACCOUNT, SHARED_IP}
    assert {e["value"] for e in shared} == planted | set(harmless), "unplanned overlap"
    return {
        "shared_entities": [e for e in shared if e["value"] in planted],
        "harmless_overlaps": [{**e, "why": harmless[e["value"]]} for e in shared if e["value"] in harmless],
        "caution": "A public IP can serve many subscribers at once (CGNAT). The shared IP is weak "
                   "on its own: confirm it with the port and time from the operator.",
    }


def chat_tests() -> list[dict[str, Any]]:
    """`answer` is a path into this file; null means the records do not say."""
    one, two = "cases.case_1.expected", "cases.case_2.expected"
    return [
        {"id": "night_calls", "case": "case_1",
         "en": f"How many calls did {SUSPECT} make or receive between 2 AM and 4 AM?",
         "ta": f"{SUSPECT} எண்ணில் அதிகாலை 2 முதல் 4 மணி வரை எத்தனை அழைப்புகள் உள்ளன?",
         "tanglish": f"{SUSPECT} number la night 2 to 4 mani kulla ethana calls irukku?",
         "answer": f"{one}.cdr_by_target.{SUSPECT}.night_calls.count"},
        {"id": "top_contacts", "case": "case_1",
         "en": f"Who are the top 5 contacts of {SUSPECT}?",
         "ta": f"{SUSPECT} அதிகம் தொடர்பு கொண்ட முதல் 5 எண்கள் எவை?",
         "tanglish": f"{SUSPECT} adhigama pesina top 5 numbers enna?",
         "answer": f"{one}.cdr_by_target.{SUSPECT}.top_contacts"},
        {"id": "rapid_transfers", "case": "case_1",
         "en": "Show credits that were moved out within 30 minutes.",
         "ta": "வரவு வைக்கப்பட்ட 30 நிமிடங்களுக்குள் வெளியே அனுப்பப்பட்ட பணத்தைக் காட்டு.",
         "tanglish": "Panam credit aagi 30 minutes kulla debit aana transactions kaattu.",
         "answer": f"{one}.rapid_credit_debit"},
        {"id": "call_to_cash", "case": "case_1",
         "en": "Which calls happened close to the bank transfers?",
         "ta": "வங்கிப் பரிமாற்றங்களுக்கு அருகில் நடந்த அழைப்புகள் எவை?",
         "tanglish": "Bank transfer time pakkathula vandha calls enna?",
         "answer": f"{one}.call_to_cash"},
        {"id": "rapid_transfers_none", "case": "case_2",
         "en": "Show credits that were moved out within 30 minutes.",
         "ta": "வரவு வைக்கப்பட்ட 30 நிமிடங்களுக்குள் வெளியே அனுப்பப்பட்ட பணத்தைக் காட்டு.",
         "tanglish": "Panam credit aagi 30 minutes kulla debit aana transactions kaattu.",
         "answer": f"{two}.rapid_credit_debit"},
        {"id": "cross_case", "case": "case_2",
         "en": "Do any numbers, devices, accounts or IPs here also appear in my other cases?",
         "ta": "இந்த வழக்கில் உள்ள எண்கள், சாதனங்கள், கணக்குகள் அல்லது IP முகவரிகள் எனது மற்ற வழக்குகளிலும் உள்ளனவா?",
         "tanglish": "Indha case la irukka number, IMEI, account, IP vera case la irukka?",
         "answer": "cross_case.shared_entities"},
        {"id": "not_in_records_whatsapp", "case": "case_1",
         "en": f"What WhatsApp messages did {SUSPECT} send?",
         "ta": f"{SUSPECT} என்ன WhatsApp செய்திகளை அனுப்பினார்?",
         "tanglish": f"{SUSPECT} enna WhatsApp message anuppinaanga?", "answer": None},
        {"id": "not_in_records_july", "case": "case_1",
         "en": f"What is the balance of account {MULE_ACCOUNT} on 5 July 2026?",
         "ta": f"2026 ஜூலை 5 அன்று {MULE_ACCOUNT} கணக்கின் இருப்பு என்ன?",
         "tanglish": f"{MULE_ACCOUNT} account la July 5 2026 balance evlo?", "answer": None},
    ]


CASES = {
    "case_1": dict(crime_number="CR/104/2026", incident_date="2026-06-14", district="Kanniyakumari",
                   station="Nagercoil Cyber Crime PS",
                   description="Caller posing as a bank officer made the victim transfer Rs 3,00,000."),
    "case_2": dict(crime_number="CR/119/2026", incident_date="2026-07-02", district="Tirunelveli",
                   station="Tirunelveli Cyber Crime PS",
                   description="Caller threatening a fake arrest made the victim transfer Rs 2,40,000."),
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic Kavalan CoWork evidence.")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "evidence_demo")
    out: Path = parser.parse_args().out

    built = {"case_1": build_case_1(random.Random(SEED)), "case_2": build_case_2(random.Random(SEED + 1))}
    extras = {
        "case_1": [("scanned_complaint.pdf", scanned_pdf_bytes(), "NEEDS_OCR", "PDF has no text layer"),
                   ("phone_backup.zip", zip_bytes(), "UNSUPPORTED", "File type not supported")],
        "case_2": [("empty_statement.csv", b"", "UNSUPPORTED", "File is empty (0 bytes)")],
    }

    key: dict[str, Any] = {
        "notice": NOTICE, "seed": SEED, "definitions": DEFINITIONS,
        "setup": "Both cases must belong to the same IO, or cross-case results must be empty.",
        "cases": {}, "cross_case": shared_entities(built), "chat_tests": chat_tests()}
    for case, files in built.items():
        folder = out / case
        folder.mkdir(parents=True, exist_ok=True)
        listing = {}
        contents = [(f.name, f.to_bytes(), f.summary()) for f in files]
        contents += [(name, body, {"record_type": "OTHER", "expected_status": status, "reason": reason})
                     for name, body, status, reason in extras[case]]
        for name, body, summary in contents:
            (folder / name).write_bytes(body)
            listing[name] = {"sha256": hashlib.sha256(body).hexdigest(), "size_bytes": len(body), **summary}
        if unknown := sorted({p.name for p in folder.iterdir()} - set(listing)):
            print(f"WARNING: {folder} also contains files not in the answer key: {unknown}")
        key["cases"][case] = {**CASES[case], "folder": case, "files": listing, "expected": analyse(files)}

    (out / "answer_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8", newline="\n")
    for case, info in key["cases"].items():
        e = info["expected"]
        print(f"{case} {info['crime_number']}: {e['record_counts']}, "
              f"rejected={sum(f.get('rows_rejected', 0) for f in info['files'].values())}, "
              f"rapid={len(e['rapid_credit_debit'])}, call_to_cash={len(e['call_to_cash'])}")
    print(f"shared entities: {[x['value'] for x in key['cross_case']['shared_entities']]}")
    print(f"written to {out}")


if __name__ == "__main__":
    main()
