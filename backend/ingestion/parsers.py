"""CDR, IPDR, CAF and bank statement parsers.

Rows in, normalised records out. No database and no file access.

Every non-blank row below the header ends up either in `records` or in
`rejections` with a reason: rows_read == len(records) + len(rejections).

Rejection reasons: MISSING_TIMESTAMP, INVALID_TIMESTAMP, MISSING_TIME, INVALID_PHONE,
INVALID_IP, INVALID_AMOUNT, INVALID_DURATION, END_BEFORE_START, MISSING_NAME,
INVALID_DIRECTION.
An unreadable OPTIONAL value does not reject the row: it is left empty, counted
in `warnings`, and still visible in raw_row.
"""

import ipaddress
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

from backend.db.models import (
    BankTransaction, Base, CafRecord, CallType, CdrRecord, FileFormat, IpdrRecord, RecordType,
    TxnDirection,
)
from backend.ingestion.tables import ParseFailure, Sheet, is_blank, read_sheets, text

PARSER_VERSION = "1.0"
HEADER_SEARCH_ROWS = 40
IST = ZoneInfo("Asia/Kolkata")


class RowError(Exception):
    """This row must be rejected; the message is the reason code."""


# --- Values ------------------------------------------------------------------
_MOBILE = re.compile(r"(?:\+91|91|0)?([6-9]\d{9})", re.ASCII)
_SENDER_ID = re.compile(r"[A-Z]{2}-[A-Z0-9]{3,9}(?:-[A-Z])?")
_FOREIGN = re.compile(r"(?:\+|00)(?!91)([1-9]\d{7,14})", re.ASCII)
_LANDLINE = re.compile(r"(?:\+91|0)([1-5]\d{9})", re.ASCII)


@lru_cache(maxsize=100_000)
def phone(value: str, *, any_party: bool = False) -> str:
    """Indian mobiles become 10 digits. `any_party` also accepts what can appear on
    the other end of a call: SMS sender IDs, foreign numbers written with + or 00,
    and landlines written with 0 or +91."""
    compact = re.sub(r"[\s()-]", "", value)
    if match := _MOBILE.fullmatch(compact):
        return match[1]
    if any_party:
        if _SENDER_ID.fullmatch(value.upper()):
            return value.upper()
        if match := _FOREIGN.fullmatch(compact) or _LANDLINE.fullmatch(compact):
            return match[1]
    raise RowError("INVALID_PHONE")


_DATE = re.compile(
    r"(?:(?P<y1>\d{4})[-/.](?P<m1>\d{1,2})[-/.](?P<d1>\d{1,2})"
    r"|(?P<d2>\d{1,2})[-/. ](?P<m2>\d{1,2}|[A-Za-z]{3,9})[-/. ](?P<y2>\d{4}|\d{2}))"
    r"(?:[T ,]+(?P<time>\d.*))?", re.ASCII)
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*([AaPp][Mm])?"
                   r"\s*(Z|UTC|IST|[+-]\d{2}:?\d{2})?", re.ASCII)
_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


@lru_cache(maxsize=10_000)
def _parse_date(value: str) -> tuple[date, str]:
    """Day-first. 06/14/2026 is rejected, never silently read as month-first."""
    match = _DATE.fullmatch(value)
    if not match:
        raise RowError("INVALID_TIMESTAMP")
    month = match["m1"] or match["m2"]
    year = match["y1"] or match["y2"]
    try:
        parsed = date(int(year) + 2000 if len(year) == 2 else int(year),
                      int(month) if month.isdigit() else _MONTHS.get(month[:3].lower(), 0),
                      int(match["d1"] or match["d2"]))
    except ValueError:
        raise RowError("INVALID_TIMESTAMP") from None
    if not 1900 <= parsed.year <= 2100:
        raise RowError("INVALID_TIMESTAMP")
    return parsed, match["time"] or ""


def _combine(day: date, clock: str) -> datetime:
    match = _TIME.fullmatch(clock)
    if not match:
        raise RowError("INVALID_TIMESTAMP")
    hour, minute, second = int(match[1]), int(match[2]), int(match[3] or 0)
    if half := (match[4] or "").upper():
        if not 1 <= hour <= 12:
            raise RowError("INVALID_TIMESTAMP")
        hour = hour % 12 + (12 if half == "PM" else 0)
    zone: Any = IST
    if (offset := match[5]) in ("Z", "UTC"):
        offset = "+00:00"
    try:
        if offset and offset != "IST":
            zone = datetime.strptime(offset.replace(":", ""), "%z").tzinfo
        return datetime.combine(day, time(hour, minute, second), zone)
    except ValueError:
        raise RowError("INVALID_TIMESTAMP") from None


def timestamp(day_cell: Any, time_cell: Any = None) -> tuple[datetime, bool]:
    """(time in IST unless the file says otherwise, whether a clock time was given)."""
    if isinstance(day_cell, datetime):
        return day_cell.replace(tzinfo=IST), True
    if isinstance(day_cell, date):
        day, clock = day_cell, ""
    else:
        value = text(day_cell)
        if not value:
            raise RowError("MISSING_TIMESTAMP")
        day, clock = _parse_date(value)
    clock = text(time_cell) or clock
    if not clock:
        return datetime.combine(day, time(), IST), False
    return _combine(day, clock), True


def exact_time(day_cell: Any, time_cell: Any = None) -> datetime:
    value, has_time = timestamp(day_cell, time_cell)
    if not has_time:
        raise RowError("MISSING_TIME")
    return value


_AMOUNT = re.compile(r"(-?)(?:₹|Rs\.?|INR)?\s*(-?)(\d[\d,]*(?:\.\d{1,2})?)\s*(Cr|Dr)?\.?",
                     re.ASCII | re.IGNORECASE)


def amount(cell: Any) -> tuple[Decimal | None, str]:
    """(value or None if blank, 'CR' / 'DR' / '')."""
    value = text(round(cell, 2) if isinstance(cell, float) else cell)
    if value in ("", "-"):
        return None, ""
    match = _AMOUNT.fullmatch(value)
    if not match or len(match[3].replace(",", "").split(".")[0]) > 13:
        raise RowError("INVALID_AMOUNT")
    number = Decimal(match[3].replace(",", ""))
    return -number if match[1] or match[2] else number, (match[4] or "").upper()


def whole_number(cell: Any, maximum: int) -> int:
    value = text(cell).replace(",", "")
    if not re.fullmatch(r"\d{1,19}", value, re.ASCII) or int(value) > maximum:
        raise ValueError
    return int(value)


def ip_address(cell: Any) -> str:
    try:
        address = ipaddress.ip_address(text(cell))
        if getattr(address, "scope_id", None):  # fe80::1%eth0 has no meaning elsewhere
            raise ValueError
        return str(address)
    except ValueError:
        raise RowError("INVALID_IP") from None


# --- Column names ------------------------------------------------------------
def simplify(header: Any) -> str:
    """'Duration (Sec)' -> 'durationsec'"""
    return re.sub(r"[^a-z0-9]", "", text(header).lower())


@dataclass(frozen=True)
class Spec:
    model: type[Base]
    columns: dict[str, str]                 # field -> simplified header names
    required: tuple[tuple[str, ...], ...]   # at least one field of each group
    convert: Callable[["Reader"], dict[str, Any]]


# To support another operator or bank, add its header names here (use simplify()).
_CDR = {
    "msisdn": "targetno targetnumber msisdn target cdrno subscriberno",
    "counterparty": "bpartyno bparty bpartynumber otherparty otherpartyno counterparty oppositeparty",
    "call_type": "calltype direction type calldirection servicetype",
    "day": "calldate date startdate calldatetime datetime starttimestamp",
    "clock": "calltime time starttime callinitiationtime",
    "duration_seconds": "durationsec duration durations callduration durationseconds durationsecs",
    "forwarded_to": "forwardedto divertedto callforwardedto forwardedno",
    "imei": "imei imeino imeinumber",
    "imsi": "imsi imsino imsinumber",
    "first_cell_id": "firstcellid startcell firstcgi firstcell cellid",
    "last_cell_id": "lastcellid endcell lastcgi lastcell",
    "cell_address": "celladdress siteaddress firstcelladdress toweraddress",
    "roaming_circle": "roamingcircle circle roaming",
}
_IPDR = {
    "msisdn": "msisdn mobilenumber mobileno targetno subscriberno",
    "started_at": "sessionstart starttime sessionstarttime startdatetime allocationstart",
    "ended_at": "sessionend endtime sessionendtime enddatetime allocationend",
    "private_ip": "privateip sourceip sourceipaddress privateipaddress",
    "public_ip": "natpublicip publicip translatedip natip publicipaddress",
    "public_port": "natpublicport publicport translatedport natport",
    "destination_ip": "destinationip destip destinationipaddress",
    "destination_port": "destinationport destport",
    "bytes_up": "bytesup uplinkvolume uplinkbytes dataup",
    "bytes_down": "bytesdown downlinkvolume downlinkbytes datadown",
    "imei": "imei imeino imeinumber",
    "imsi": "imsi imsino imsinumber",
    "cell_id": "cellid firstcellid cgi",
}
_CAF = {
    "msisdn": "mobilenumber mobileno msisdn subscriberno phonenumber",
    "subscriber_name": "subscribername customername nameofsubscriber name",
    "guardian_name": "fatherguardianname fathername guardianname fatherhusbandname",
    "date_of_birth": "dateofbirth dob",
    "address": "address permanentaddress localaddress subscriberaddress",
    "alternate_number": "alternatenumber alternateno alternatecontact alternatemobile",
    "email": "email emailid emailaddress",
    "id_proof_type": "idprooftype idtype poitype",
    "id_proof_last4": "idproofnumber idproofno idnumber poinumber aadhaarnumber aadhaarno",
    "operator": "operator serviceprovider tsp",
    "activated_on": "activationdate dateofactivation activatedon",
    "imsi": "imsi imsino imsinumber",
    "iccid": "iccid simnumber simno",
    "point_of_sale": "pointofsale pos posname retailername",
}
_BANK = {
    "day": "txndate transactiondate date trandate txndatetime transactiondatetime postingdate",
    "clock": "txntime transactiontime time",
    "debit": "debit withdrawal withdrawalamt debitamount withdrawals dr",
    "credit": "credit deposit depositamt creditamount deposits cr",
    "amount": "amount txnamount transactionamount amountinr",
    "direction": "drcr crdr type transactiontype txntype debitcredit",
    "balance": "balance closingbalance runningbalance availablebalance",
    "narration": "narration description particulars remarks transactiondetails",
    "channel": "channel mode paymentmode",
    "reference_no": "refno referenceno utr utrno rrn chqrefno transactionid reference",
    "counterparty_name": "counterpartyname beneficiaryname payeename",
    "counterparty_account": "counterpartyac counterpartyaccount beneficiaryaccount beneficiaryac",
    "counterparty_ifsc": "counterpartyifsc beneficiaryifsc",
    "counterparty_upi": "counterpartyupi upiid vpa beneficiaryupi",
    "account_number": "accountnumber accountno acno",
}
_BANK_NOTES = {     # lines above the table, such as "Account Number: 123"
    "account_number": "accountnumber accountno acno acnumber",
    "account_holder": "accountholder accountholdername customername accountname",
    "registered_mobile": "registeredmobile registeredmobileno mobilenumber mobileno",
    "bank_name": "bank bankname",
    "ifsc": "ifsc ifsccode",
}
_ID_NUMBER_HEADERS = set(_CAF["id_proof_last4"].split())


# --- Reading one row ---------------------------------------------------------
class Warnings:
    MESSAGES = {
        "UNREADABLE_VALUE": "Optional value could not be read and was left empty",
        "UNKNOWN_CALL_TYPE": "Call type not recognised; stored as OTHER",
        "PRECISION_LOST": "Number longer than 15 digits stored as a number in Excel; "
                          "its last digits may be wrong",
        "MULTILINE_CELL": "Cell spans several lines; check for a stray quotation mark",
        "DATE_ONLY": "No transaction times in this row; not used for call matching",
        "MASKED_ACCOUNT": "Account number is partly hidden; do not use it to link cases",
        "UNMAPPED_COLUMN": "Column not used, kept in the original row",
        "SHEET_IGNORED": "Another sheet in this workbook was not imported",
        "PAGE_WITHOUT_TEXT": "Page has no text layer and was not read (needs OCR)",
    }

    def __init__(self) -> None:
        self.counts: Counter[tuple[str, str]] = Counter()

    def add(self, code: str, about: str = "") -> None:
        self.counts[code, about] += 1

    def as_list(self) -> list[dict[str, Any]]:
        return [{"code": code, "message": self.MESSAGES[code], "about": about, "count": count}
                for (code, about), count in self.counts.items()]


class Reader:
    """Access to one row by field name."""

    def __init__(self, columns: dict[str, int], notes: dict[str, str], warnings: Warnings) -> None:
        self.columns, self.notes, self.warnings = columns, notes, warnings
        self.cells: list[Any] = []

    def raw(self, name: str) -> Any:
        index = self.columns.get(name)
        return self.cells[index] if index is not None and index < len(self.cells) else None

    def value(self, name: str) -> str | None:
        cell = self.raw(name)
        if isinstance(cell, float) and abs(cell) >= 1e15:
            self.warnings.add("PRECISION_LOST", name)
        return text(cell) or None

    def optional(self, name: str, convert: Callable[..., Any], *args: Any) -> Any:
        if not text(self.raw(name)):
            return None
        try:
            return convert(self.raw(name), *args)
        except (RowError, ValueError):
            self.warnings.add("UNREADABLE_VALUE", name)
            return None

    def many(self, *names: str) -> dict[str, str | None]:
        return {name: self.value(name) for name in names}


def _any_phone(cell: Any) -> str:
    return phone(text(cell), any_party=True)


def _day(cell: Any) -> date:
    return timestamp(cell)[0].date()


_CALL_TYPES = {name: kind for kind, names in {
    CallType.VOICE_IN: "in incoming voicein callin mtc ain incomingcall",
    CallType.VOICE_OUT: "out outgoing voiceout callout moc aout outgoingcall",
    CallType.SMS_IN: "smsin smsmt smt incomingsms",
    CallType.SMS_OUT: "smsout smsmo smo outgoingsms",
    CallType.CALL_FORWARD: "callfwd callforward callforwarding forwarded cfw cf diverted",
}.items() for name in names.split()}


def _duration(cell: Any) -> int:
    value = text(cell)
    if not value:
        return 0
    try:
        if match := re.fullmatch(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})", value, re.ASCII):
            return int(match[1] or 0) * 3600 + int(match[2]) * 60 + int(match[3])
        return whole_number(cell, 2**31 - 1)
    except ValueError:
        raise RowError("INVALID_DURATION") from None


def _convert_cdr(row: Reader) -> dict[str, Any]:
    label = simplify(row.raw("call_type"))
    if (kind := _CALL_TYPES.get(label)) is None:
        kind = CallType.OTHER
        row.warnings.add("UNKNOWN_CALL_TYPE", text(row.raw("call_type")))
    return {
        "started_at": exact_time(row.raw("day"), row.raw("clock")),
        "msisdn": phone(text(row.raw("msisdn"))),
        "counterparty": _any_phone(row.raw("counterparty")),
        "call_type": kind.value,
        "duration_seconds": _duration(row.raw("duration_seconds")),
        "forwarded_to": row.optional("forwarded_to", _any_phone),
        **row.many("imei", "imsi", "first_cell_id", "last_cell_id", "cell_address", "roaming_circle"),
    }


def _convert_ipdr(row: Reader) -> dict[str, Any]:
    started = exact_time(row.raw("started_at"))
    ended = exact_time(row.raw("ended_at")) if text(row.raw("ended_at")) else None
    if ended and ended < started:
        raise RowError("END_BEFORE_START")
    addresses = {name: ip_address(row.raw(name)) if text(row.raw(name)) else None
                 for name in ("private_ip", "public_ip", "destination_ip")}
    if not (addresses["public_ip"] or addresses["destination_ip"]):
        raise RowError("INVALID_IP")
    return {
        "msisdn": phone(text(row.raw("msisdn"))), "started_at": started, "ended_at": ended,
        **addresses,
        **{name: row.optional(name, whole_number, 65535) for name in ("public_port", "destination_port")},
        **{name: row.optional(name, whole_number, 2**63 - 1) for name in ("bytes_up", "bytes_down")},
        **row.many("imei", "imsi", "cell_id"),
    }


def _convert_caf(row: Reader) -> dict[str, Any]:
    number = phone(text(row.raw("msisdn")))
    if not (name := row.value("subscriber_name")):
        raise RowError("MISSING_NAME")
    id_number = re.sub(r"\W", "", text(row.raw("id_proof_last4")))
    return {
        "msisdn": number, "subscriber_name": name,
        "date_of_birth": row.optional("date_of_birth", _day),
        "activated_on": row.optional("activated_on", _day),
        "alternate_number": row.optional("alternate_number", _any_phone),
        "id_proof_last4": id_number[-4:] or None,
        **row.many("guardian_name", "address", "email", "id_proof_type", "operator", "imsi", "iccid",
                   "point_of_sale"),
    }


def _convert_bank(row: Reader) -> dict[str, Any]:
    when, has_time = timestamp(row.raw("day"), row.raw("clock"))
    if "amount" in row.columns:
        value, suffix = amount(row.raw("amount"))
        label = suffix or simplify(row.raw("direction")).upper()
        if value is None or value <= 0:
            raise RowError("INVALID_AMOUNT")
        if label in ("CR", "C", "CREDIT", "DEPOSIT"):
            direction = TxnDirection.CREDIT
        elif label in ("DR", "D", "DEBIT", "WITHDRAWAL"):
            direction = TxnDirection.DEBIT
        else:
            raise RowError("INVALID_DIRECTION")
    else:
        debit, credit = amount(row.raw("debit"))[0] or 0, amount(row.raw("credit"))[0] or 0
        # Exactly one side must be filled (0.00 counts as empty).
        if min(debit, credit) < 0 or bool(debit) == bool(credit):
            raise RowError("INVALID_AMOUNT")
        direction = TxnDirection.DEBIT if debit else TxnDirection.CREDIT
        value = debit or credit
    balance = row.optional("balance", amount)
    if balance:     # an overdrawn balance may be written "500.00 Dr"
        balance = -balance[0] if balance[1] == "DR" and balance[0] else balance[0]
    account = re.sub(r"\s", "", row.value("account_number") or row.notes.get("account_number", ""))
    if re.search(r"[xX*]{2}", account):
        row.warnings.add("MASKED_ACCOUNT", account)
    if not has_time:
        row.warnings.add("DATE_ONLY")
    upi = row.value("counterparty_upi")
    return {
        "txn_at": when, "has_time": has_time, "direction": direction.value, "amount": value,
        "balance": balance, "account_number": account,
        **{name: row.notes.get(name) for name in ("account_holder", "registered_mobile", "bank_name",
                                                  "ifsc")},
        "counterparty_upi": upi.lower() if upi else None,
        **row.many("channel", "reference_no", "narration", "counterparty_name", "counterparty_account",
                   "counterparty_ifsc"),
    }


SPECS = {
    RecordType.CDR: Spec(CdrRecord, _CDR, (("msisdn",), ("counterparty",), ("call_type",), ("day",)),
                         _convert_cdr),
    RecordType.IPDR: Spec(IpdrRecord, _IPDR, (("msisdn",), ("started_at",),
                                              ("public_ip", "destination_ip")), _convert_ipdr),
    RecordType.CAF: Spec(CafRecord, _CAF, (("msisdn",), ("subscriber_name",)), _convert_caf),
    RecordType.BANK_STATEMENT: Spec(BankTransaction, _BANK, (("day",), ("debit", "amount"),
                                                             ("credit", "amount")), _convert_bank),
}
_NAMES = {kind: {name: column for column, names in spec.columns.items() for name in names.split()}
          for kind, spec in SPECS.items()}


# --- Finding the header ------------------------------------------------------
@dataclass
class Header:
    record_type: RecordType
    sheet: Sheet
    index: int                  # position in sheet.rows
    columns: dict[str, int]     # field -> cell position


def find_header(sheets: list[Sheet], allowed: list[RecordType] | None = None) -> Header | None:
    """The row that best matches a known record type, skipping lines above it."""
    best = None
    for sheet in sheets:
        for index, row in enumerate(sheet.rows[:HEADER_SEARCH_ROWS]):
            names = [simplify(c) for c in row.cells]
            for kind in allowed or SPECS:
                columns: dict[str, int] = {}
                for position, name in enumerate(names):
                    if (column := _NAMES[kind].get(name)) and column not in columns:
                        columns[column] = position
                if (all(any(c in columns for c in group) for group in SPECS[kind].required)
                        and (best is None or len(columns) > len(best.columns))):
                    best = Header(kind, sheet, index, columns)
    return best


def detect_record_type(data: bytes, file_format: FileFormat) -> RecordType:
    header = find_header(read_sheets(data, file_format, limit=HEADER_SEARCH_ROWS))
    return header.record_type if header else RecordType.OTHER


def _read_notes(header: Header) -> tuple[dict[str, str], dict[str, dict[str, int | None]]]:
    """Account details printed above a bank statement's table, and where each was."""
    lines = [([text(c) for c in row.cells], {"row": row.number, "page": row.page})
             for row in header.sheet.rows[:header.index]]
    lines += [([line], {"row": None, "page": 1}) for line in header.sheet.notes]
    labels = {name: column for column, names in _BANK_NOTES.items() for name in names.split()}
    notes: dict[str, str] = {}
    places: dict[str, dict[str, int | None]] = {}
    for cells, place in lines:
        for position, cell in enumerate(cells):
            label, _, value = cell.partition(":")
            value = value.strip() or next((c for c in cells[position + 1:] if c), "")
            if value and (column := labels.get(simplify(label))) and column not in notes:
                notes[column], places[column] = value.lstrip(": "), place
    return notes, places


# --- Parsing a file ----------------------------------------------------------
@dataclass
class ParsedFile:
    model: type[Base]
    records: list[dict[str, Any]] = field(default_factory=list)
    rejections: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    note_places: dict[str, dict[str, int | None]] = field(default_factory=dict)

    @property
    def rows_read(self) -> int:
        return len(self.records) + len(self.rejections)


_SPACED_AADHAAR = re.compile(r"\b\d{4}([ -])\d{4}\1(\d{4})\b", re.ASCII)


def _original_cells(cells: list[Any], titles: list[str], is_caf: bool) -> dict[str, str]:
    """The row as written, keyed by its own headings. ID numbers keep only 4 digits."""
    original = {}
    for position, cell in enumerate(cells):
        title = titles[position] if position < len(titles) else f"Column {position + 1}"
        value = text(cell)
        if is_caf:
            if simplify(title) in _ID_NUMBER_HEADERS:
                value = re.sub(r"\w(?=(?:\W*\w){4})", "X", value)
            value = _SPACED_AADHAAR.sub(r"XXXX\1XXXX\1\2", value)
        original[title] = value
    return original


def parse(data: bytes, file_format: FileFormat, record_type: RecordType) -> ParsedFile:
    spec = SPECS[record_type]
    sheets = read_sheets(data, file_format)
    header = find_header(sheets, [record_type])
    if header is None:
        needed = ", ".join(" or ".join(g) for g in spec.required)
        raise ParseFailure(f"No {record_type.value} header row found. Needed columns: {needed}")

    warnings = Warnings()
    sheet = header.sheet
    if file_format in (FileFormat.XLSX, FileFormat.XLS):
        for other in sheets:
            if other is not sheet:
                warnings.add("SHEET_IGNORED", other.name)
    for page in sheet.pages_without_text:
        warnings.add("PAGE_WITHOUT_TEXT", str(page))

    notes, places = _read_notes(header) if record_type is RecordType.BANK_STATEMENT else ({}, {})
    if record_type is RecordType.BANK_STATEMENT:
        if "account_number" not in header.columns and not notes.get("account_number"):
            raise ParseFailure("Account number not found in this statement")
        if mobile := notes.pop("registered_mobile", None):
            try:
                notes["registered_mobile"] = phone(mobile)
            except RowError:
                warnings.add("UNREADABLE_VALUE", "registered_mobile")

    header_cells = [simplify(c) for c in sheet.rows[header.index].cells]
    titles: list[str] = []
    for position, cell in enumerate(sheet.rows[header.index].cells):
        title = text(cell) or f"Column {position + 1}"
        titles.append(title if title not in titles else f"{title} ({position + 1})")
        if position not in header.columns.values() and text(cell):
            warnings.add("UNMAPPED_COLUMN", title)

    result = ParsedFile(spec.model, note_places=places)
    reader = Reader(header.columns, notes, warnings)
    first_multiline = None
    is_caf, is_pdf = record_type is RecordType.CAF, file_format is FileFormat.NATIVE_PDF
    for row in sheet.rows[header.index + 1:]:
        if is_blank(row) or (is_pdf and [simplify(c) for c in row.cells] == header_cells):
            continue    # PDFs repeat the heading on every page
        number = result.rows_read + 1 if is_pdf else row.number
        original = _original_cells(row.cells, titles, is_caf)
        if any(isinstance(c, str) and "\n" in c for c in row.cells) and not is_pdf:
            first_multiline = first_multiline or number
            warnings.add("MULTILINE_CELL", f"first at row {first_multiline}")
        reader.cells = row.cells
        try:
            values = spec.convert(reader)
        except RowError as error:
            result.rejections.append({"row": number, "page": row.page, "reason": str(error),
                                      "cells": original})
            continue
        result.records.append({"source_row": number, "source_page": row.page,
                               "raw_row": json.dumps(original, ensure_ascii=False), **values})
    result.warnings = warnings.as_list()
    return result
