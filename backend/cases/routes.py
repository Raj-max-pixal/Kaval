"""/cases: create and open cases, scan the evidence folder, parse chosen files.

Every /cases/{case_id} endpoint uses OwnCase, which is what stops an officer from
reaching another officer's case.
"""

import re
import secrets
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.analysis.links import suggest_links
from backend.audit import log_audit_event
from backend.auth.sessions import IoUser
from backend.cases.folders import allowed_folder
from backend.config import get_settings
from backend.db.database import Db
from backend.db.models import (
    AuditAction, AuditOutcome, Case, CaseStatus, EvidenceFile, FileFormat, FileStatus, ImportSummary,
    RecordType,
)
from backend.errors import api_error
from backend.ingestion.intake import (
    blocked_reason, case_files, count_reasons, lock_case, parse_file, scan_case,
)

router = APIRouter(prefix="/cases", tags=["cases"])

DbId = Annotated[int, Field(ge=1, le=2**63 - 1)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200,
                                             pattern=r"^[^\x00-\x1f]+$")]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=10_000,
                                            pattern=r"^[^\x00]*$")]


def own_case(case_id: Annotated[int, PathParam(ge=1, le=2**63 - 1)], user: IoUser, db: Db) -> Case:
    """The case, only if this officer created it. Otherwise 404, the same as a case
    that does not exist, so case numbers cannot be probed."""
    case = db.get(Case, case_id)
    if case is not None and case.owner_id == user.id:
        return case
    if case is not None:
        log_audit_event(db, AuditAction.ACCESS_DENIED, actor=user, outcome=AuditOutcome.DENIED,
                        case_id=case.id, details={"reason": "NOT_CASE_OWNER"})
        db.commit()
    raise api_error(404, "CASE_NOT_FOUND", "No such case.")


OwnCase = Annotated[Case, Depends(own_case)]


# --- Cases -------------------------------------------------------------------
class CaseDetails(BaseModel):
    crime_number: ShortText
    incident_date: date
    station: ShortText
    district: ShortText
    description: LongText = ""

    @field_validator("incident_date")
    @classmethod
    def _not_in_future(cls, value: date) -> date:
        if value > date.today():
            raise ValueError("incident date is in the future")
        return value


class CaseCreate(CaseDetails):
    evidence_folder_path: str = Field(max_length=4096)


class CaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    crime_number: str
    incident_date: date
    station: str
    district: str
    description: str
    status: CaseStatus
    evidence_folder_path: str
    output_folder_path: str
    created_at: datetime
    files_total: int = 0
    files_parsed: int = 0


def _describe_cases(db: Session, cases: list[Case]) -> list[CaseOut]:
    counts = {row[0]: row[1:] for row in db.execute(
        select(EvidenceFile.case_id, func.count(),
               func.count().filter(EvidenceFile.status == FileStatus.PARSED))
        .where(EvidenceFile.case_id.in_([c.id for c in cases])).group_by(EvidenceFile.case_id))}
    result = []
    for case in cases:
        out = CaseOut.model_validate(case)
        out.files_total, out.files_parsed = counts.get(case.id, (0, 0))
        result.append(out)
    return result


def _save(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise api_error(409, "CASE_EXISTS",
                        "This crime number is already registered for this station.") from None


@router.post("", status_code=201)
def create_case(body: CaseCreate, user: IoUser, db: Db) -> CaseOut:
    folder = allowed_folder(body.evidence_folder_path)
    if folder in get_settings().evidence_roots:
        raise api_error(422, "CHOOSE_CASE_FOLDER", "Choose a case folder inside the approved folder.")
    # The same evidence in two cases would create false links between them.
    for other in db.scalars(select(Case.evidence_folder_path).where(Case.owner_id == user.id)):
        if folder.is_relative_to(other) or Path(other).is_relative_to(folder):
            raise api_error(409, "FOLDER_IN_USE", "Another of your cases already uses this folder.")

    slug = re.sub(r"[^A-Za-z0-9]+", "-", body.crime_number).strip("-")[:50] or "case"
    output = get_settings().output_root / f"{slug}_{secrets.token_hex(4)}"
    case = Case(owner_id=user.id, evidence_folder_path=str(folder), output_folder_path=str(output),
                **body.model_dump(exclude={"evidence_folder_path"}))
    db.add(case)
    _save(db)
    output.mkdir(parents=True)
    log_audit_event(db, AuditAction.CASE_CREATE, actor=user, case_id=case.id)
    db.commit()
    db.refresh(case)
    return CaseOut.model_validate(case)


@router.get("")
def list_cases(user: IoUser, db: Db) -> list[CaseOut]:
    """Only the officer's own cases, newest first."""
    return _describe_cases(db, list(db.scalars(
        select(Case).where(Case.owner_id == user.id).order_by(Case.id.desc()))))


@router.get("/{case_id}")
def open_case(case: OwnCase, user: IoUser, db: Db) -> CaseOut:
    log_audit_event(db, AuditAction.CASE_ACCESS, actor=user, case_id=case.id)
    db.commit()
    return _describe_cases(db, [case])[0]


@router.put("/{case_id}")
def update_case(body: CaseDetails, case: OwnCase, user: IoUser, db: Db) -> CaseOut:
    """Correct the case details. The evidence folder cannot be changed."""
    for name, value in body.model_dump().items():
        setattr(case, name, value)
    _save(db)
    log_audit_event(db, AuditAction.CASE_UPDATE, actor=user, case_id=case.id)
    db.commit()
    return _describe_cases(db, [case])[0]


# --- Files -------------------------------------------------------------------
class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    relative_path: str
    file_name: str
    size_bytes: int
    sha256_hash: str
    file_format: FileFormat
    record_type: RecordType
    status: FileStatus
    status_reason: str | None
    is_present: bool
    scanned_at: datetime
    confirmed_at: datetime | None
    can_parse: bool = False
    blocked_code: str | None = None     # why can_parse is false


class ScanOut(BaseModel):
    new_files: int
    skipped: list[dict[str, str]]
    files: list[FileOut]


def _describe_files(files: list[EvidenceFile]) -> list[FileOut]:
    result = []
    for file in files:
        out = FileOut.model_validate(file)
        out.blocked_code = blocked_reason(file, files)
        out.can_parse = out.blocked_code is None
        result.append(out)
    return result


def own_file(file_id: Annotated[int, PathParam(ge=1, le=2**63 - 1)], case: OwnCase,
             db: Db) -> EvidenceFile:
    file = db.get(EvidenceFile, file_id)
    if file is None or file.case_id != case.id:
        raise api_error(404, "FILE_NOT_FOUND", "No such file in this case.")
    return file


OwnFile = Annotated[EvidenceFile, Depends(own_file)]


@router.post("/{case_id}/scan")
def scan(case: OwnCase, user: IoUser, db: Db) -> ScanOut:
    """Hash and identify every file. Changes nothing in the folder and parses nothing."""
    result, new_files = scan_case(db, case, user)
    return ScanOut(new_files=new_files, skipped=result.skipped,
                   files=_describe_files(case_files(db, case)))


@router.get("/{case_id}/files")
def list_files(case: OwnCase, db: Db) -> list[FileOut]:
    return _describe_files(case_files(db, case))


class RecordTypeIn(BaseModel):
    record_type: RecordType


@router.patch("/{case_id}/files/{file_id}")
def correct_record_type(body: RecordTypeIn, case: OwnCase, file: OwnFile, user: IoUser,
                        db: Db) -> FileOut:
    lock_case(db, case)
    db.refresh(file)
    if file.status not in (FileStatus.READY, FileStatus.FAILED):
        raise api_error(409, "CANNOT_CHANGE_TYPE", "Only files that are not parsed yet can be changed.")
    file.record_type, file.status, file.status_reason = body.record_type, FileStatus.READY, None
    db.flush()
    log_audit_event(db, AuditAction.CASE_UPDATE, actor=user, source_file=file,
                    details={"op": "SET_RECORD_TYPE", "record_type": body.record_type.value})
    db.commit()
    files = case_files(db, case)
    return _describe_files(files)[files.index(file)]


# --- Parse -------------------------------------------------------------------
class ParseIn(BaseModel):
    file_ids: Annotated[list[DbId], Field(min_length=1, max_length=100)]
    confirmed: Literal[True]    # the officer pressed "Parse selected files"


class SummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attempt: int
    rows_read: int
    rows_imported: int
    rows_rejected: int
    rejected_by_reason: dict[str, int] = {}
    warnings: list[dict]
    parser_version: str
    created_at: datetime


class SummaryDetail(SummaryOut):
    rejections: list[dict]


class ParseResult(BaseModel):
    file_id: int
    file_name: str
    outcome: Literal["PARSED", "FAILED", "SKIPPED"]
    code: str | None
    message: str | None
    summary: SummaryOut | None


def _summary(row: ImportSummary, kind: type[SummaryOut] = SummaryOut) -> SummaryOut:
    out = kind.model_validate(row)
    out.rejected_by_reason = count_reasons(row)
    return out


@router.post("/{case_id}/parse")
def parse_files(body: ParseIn, case: OwnCase, user: IoUser, db: Db) -> list[ParseResult]:
    """Parse only the listed files. Each file succeeds or fails on its own."""
    file_ids = list(dict.fromkeys(body.file_ids))
    known = set(db.scalars(select(EvidenceFile.id).where(EvidenceFile.case_id == case.id)))
    if not known.issuperset(file_ids):
        raise api_error(404, "FILE_NOT_FOUND", "No such file in this case.")
    results = []
    for file_id in file_ids:
        done = parse_file(db, case, file_id, user)
        results.append(ParseResult(
            file_id=file_id, file_name=done["file"].file_name, outcome=done["outcome"],
            code=done["code"], message=done["message"],
            summary=_summary(done["summary"]) if done["summary"] else None))
    if any(r.outcome == "PARSED" for r in results):
        suggest_links(db, case.id, user)
    return results


@router.get("/{case_id}/files/{file_id}/imports")
def list_imports(file: OwnFile, db: Db) -> list[SummaryDetail]:
    """Every parse attempt, newest first, with each rejected row and its original cells."""
    rows = db.scalars(select(ImportSummary).where(ImportSummary.file_id == file.id)
                      .order_by(ImportSummary.attempt.desc()))
    return [_summary(row, SummaryDetail) for row in rows]
