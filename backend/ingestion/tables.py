"""Turn raw file bytes into numbered rows of cells. Knows nothing about cases.

Everything here works on bytes already read into memory, so nothing in this
module can touch the evidence folder.
"""

import csv
import io
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import PurePath
from typing import Any

import pdfplumber
from python_calamine import CalamineWorkbook

from backend.db.models import FileFormat, FileStatus

MAX_UNZIPPED_BYTES = 2 * 1024**3
TABLE_FORMATS = {FileFormat.CSV, FileFormat.TEXT, FileFormat.XLSX, FileFormat.XLS,
                 FileFormat.NATIVE_PDF}
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"II*\x00", b"MM\x00*", b"BM", b"GIF8")
_DAMAGED = "File is damaged or password-protected"


class ParseFailure(Exception):
    """The whole file cannot be used. The message is shown to the officer."""


@dataclass
class Row:
    number: int             # row as shown in Excel; for PDFs, order within the file
    cells: list[Any]
    page: int | None = None


@dataclass
class Sheet:
    name: str
    rows: list[Row]
    notes: list[str] = field(default_factory=list)          # page text outside any table (PDF)
    pages_without_text: list[int] = field(default_factory=list)


def text(cell: Any) -> str:
    """A cell as clean text. Excel stores whole numbers as 9000010001.0."""
    if cell is None:
        return ""
    if isinstance(cell, str):
        return " ".join(cell.split())
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    if isinstance(cell, (datetime, date, time)):
        return cell.isoformat(" ") if isinstance(cell, datetime) else cell.isoformat()
    return str(cell)


def is_blank(row: Row) -> bool:
    return not any(text(c) for c in row.cells)


# --- Format ------------------------------------------------------------------
def detect_format(data: bytes, name: str) -> tuple[FileFormat, FileStatus, str | None]:
    """Decide from the content, not the extension: extensions are often wrong."""
    if not data:
        return FileFormat.EMPTY, FileStatus.UNSUPPORTED, "File is empty (0 bytes)"
    if data.startswith(_IMAGE_MAGIC) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return FileFormat.IMAGE, FileStatus.NEEDS_OCR, "Image file: text must be read by OCR"
    if b"%PDF-" in data[:1024]:
        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                has_text = any(page.extract_text().strip() for page in pdf.pages)
        except Exception:   # pdfminer raises many unrelated types on bad files
            return FileFormat.UNSUPPORTED, FileStatus.UNSUPPORTED, _DAMAGED
        if has_text:
            return FileFormat.NATIVE_PDF, FileStatus.READY, None
        return FileFormat.SCANNED_PDF, FileStatus.NEEDS_OCR, "PDF has no text layer"

    kind = None
    if data.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if "xl/workbook.xml" in archive.namelist():
                    kind = FileFormat.XLSX
                    if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED_BYTES:
                        return FileFormat.UNSUPPORTED, FileStatus.UNSUPPORTED, "Workbook is too large"
        except zipfile.BadZipFile:
            return FileFormat.UNSUPPORTED, FileStatus.UNSUPPORTED, _DAMAGED
    elif data.startswith(b"\xd0\xcf\x11\xe0") and name.lower().endswith((".xls", ".xlsx")):
        kind = FileFormat.XLS
    if kind:
        try:
            CalamineWorkbook.from_filelike(io.BytesIO(data))
        except Exception:
            return FileFormat.UNSUPPORTED, FileStatus.UNSUPPORTED, _DAMAGED
        return kind, FileStatus.READY, None

    is_utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    if not data.startswith(b"PK") and (is_utf16 or b"\0" not in data[:65536]):
        extension = PurePath(name).suffix.lower()
        return (FileFormat.CSV if extension == ".csv" else FileFormat.TEXT), FileStatus.READY, None
    return FileFormat.UNSUPPORTED, FileStatus.UNSUPPORTED, "File type not supported"


# --- Rows --------------------------------------------------------------------
def read_sheets(data: bytes, file_format: FileFormat, limit: int | None = None) -> list[Sheet]:
    """Every non-empty sheet. `limit` reads only the first rows (or first PDF pages)."""
    try:
        if file_format in (FileFormat.XLSX, FileFormat.XLS):
            sheets = _read_workbook(data, limit)
        elif file_format is FileFormat.NATIVE_PDF:
            sheets = [_read_pdf(data, limit)]
        elif file_format in (FileFormat.CSV, FileFormat.TEXT):
            sheets = _read_text(data, limit)
        else:
            raise ParseFailure("This file type cannot be parsed")
    except ParseFailure:
        raise
    except Exception as error:
        raise ParseFailure(_DAMAGED) from error
    return [s for s in sheets if s.notes or any(not is_blank(r) for r in s.rows)]


def _read_workbook(data: bytes, limit: int | None) -> list[Sheet]:
    book = CalamineWorkbook.from_filelike(io.BytesIO(data))
    return [Sheet(name, [Row(n, cells) for n, cells in enumerate(
                book.get_sheet_by_name(name).to_python(skip_empty_area=False, nrows=limit), 1)])
            for name in book.sheet_names]


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        decoded = data.decode("utf-16")
    else:
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = data.decode("cp1252", errors="replace")
    return decoded.replace("\0", "\ufffd")  # PostgreSQL cannot store NUL


def _read_text(data: bytes, limit: int | None) -> list[Sheet]:
    """One candidate per delimiter; the caller keeps the one with a known header.

    Rows are CSV records counted from 1 with blank lines included, as in Excel.
    """
    decoded = _decode(data)
    sheets = []
    for delimiter in ",\t;|":
        if delimiter != "," and delimiter not in decoded:
            continue
        rows = []
        for number, cells in enumerate(csv.reader(io.StringIO(decoded, newline=""),
                                                  delimiter=delimiter), 1):
            rows.append(Row(number, cells))
            if limit and number >= limit:
                break
        sheets.append(Sheet(delimiter, rows))
    return sheets


def _read_pdf(data: bytes, limit: int | None) -> Sheet:
    """Ruled tables only. Guessing columns from spacing could misplace an amount."""
    sheet = Sheet("PDF", [])
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages[:3 if limit else None]:
            words = page.extract_text()
            if not words.strip():
                sheet.pages_without_text.append(page.page_number)
            if page.page_number == 1:
                sheet.notes = words.splitlines()
            for table in page.extract_tables():
                for cells in table:
                    sheet.rows.append(Row(len(sheet.rows) + 1, cells, page.page_number))
            page.close()    # frees memory on long statements
    return sheet
