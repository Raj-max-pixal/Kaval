"""Saves scans and parses to the database, with their audit rows."""

from collections import Counter
from collections.abc import Iterable
from typing import Any

import psycopg
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.audit import Actor, log_audit_event
from backend.cases.folders import allowed_folder
from backend.db.models import (
    AuditAction, AuditOutcome, Case, EvidenceFile, FileStatus, ImportSummary, RecordType,
)
from backend.ingestion.parsers import PARSER_VERSION, ParsedFile, parse
from backend.ingestion.scanner import ScanResult, is_inside, read_evidence, scan_folder
from backend.ingestion.tables import ParseFailure

BLOCKED = {
    "ALREADY_PARSED": "Already parsed",
    "NOT_READABLE": "This file cannot be parsed",
    "FILE_MISSING": "No longer in the folder. Scan again",
    "FILE_CHANGED": "File has changed since it was scanned. Scan again",
    "CHOOSE_RECORD_TYPE": "Choose the record type first",
    "DUPLICATE_FILE": "An identical copy of this file is already parsed",
    "EARLIER_VERSION_PARSED": "An earlier version of this file is already parsed",
}


def lock_case(db: Session, case: Case) -> None:
    """One scan or parse at a time per case, until commit."""
    db.execute(select(Case.id).where(Case.id == case.id).with_for_update(key_share=True))


def case_files(db: Session, case: Case) -> list[EvidenceFile]:
    return list(db.scalars(select(EvidenceFile).where(EvidenceFile.case_id == case.id)
                           .order_by(EvidenceFile.relative_path, EvidenceFile.id)
                           .execution_options(populate_existing=True)))


def blocked_reason(file: EvidenceFile, files: Iterable[EvidenceFile]) -> str | None:
    """Why this file cannot be parsed now, or None. Parsing the same calls or
    transactions twice would double every count, so copies are blocked."""
    if file.status is FileStatus.PARSED:
        return "ALREADY_PARSED"
    if file.status not in (FileStatus.READY, FileStatus.FAILED):
        return "NOT_READABLE"
    if not file.is_present:
        return "FILE_MISSING"
    for other in files:
        if other.status is FileStatus.PARSED:
            if other.sha256_hash == file.sha256_hash:
                return "DUPLICATE_FILE"
            if other.relative_path == file.relative_path:
                return "EARLIER_VERSION_PARSED"
    if file.record_type is RecordType.OTHER:
        return "CHOOSE_RECORD_TYPE"
    return None


# --- Scan --------------------------------------------------------------------
def scan_case(db: Session, case: Case, actor: Actor) -> tuple[ScanResult, int]:
    """Returns the scan and how many files are new. Never parses."""
    result = scan_folder(allowed_folder(case.evidence_folder_path))

    lock_case(db, case)
    known = {(f.relative_path, f.sha256_hash): f for f in case_files(db, case)}
    found = {(f.relative_path, f.sha256_hash) for f in result.files}
    for key, file in known.items():
        file.is_present = key in found
    new = [EvidenceFile(case_id=case.id, scanned_by=actor.id, **vars(f))
           for f in result.files if (f.relative_path, f.sha256_hash) not in known]
    db.add_all(new)
    db.flush()
    for file in new:
        log_audit_event(db, AuditAction.FOLDER_SCAN, actor=actor, source_file=file)
    log_audit_event(db, AuditAction.FOLDER_SCAN, actor=actor, case_id=case.id, details={
        "files_found": len(result.files), "files_new": len(new), "files_skipped": len(result.skipped)})
    db.commit()
    return result, len(new)


# --- Parse -------------------------------------------------------------------
def _copy_records(db: Session, file: EvidenceFile, parsed: ParsedFile) -> None:
    """COPY is many times faster than INSERT for a 100,000-row CDR."""
    names = list(parsed.records[0])
    columns = psycopg.sql.SQL(", ").join(map(psycopg.sql.Identifier, ["case_id", "file_id", *names]))
    statement = psycopg.sql.SQL("COPY {} ({}) FROM STDIN").format(
        psycopg.sql.Identifier(parsed.model.__tablename__), columns)
    with db.connection().connection.cursor() as cursor, cursor.copy(statement) as copy:
        for record in parsed.records:
            copy.write_row((file.case_id, file.id, *record.values()))


def parse_file(db: Session, case: Case, file_id: int, actor: Actor) -> dict[str, Any]:
    """Parse one confirmed file in its own transaction."""
    folder = allowed_folder(case.evidence_folder_path)
    lock_case(db, case)
    files = case_files(db, case)
    file = next(f for f in files if f.id == file_id)

    data, reason = None, blocked_reason(file, files)
    if reason is None:
        path = folder / file.relative_path
        try:
            if not is_inside(path, folder):
                raise FileNotFoundError
            sha256, _, data = read_evidence(path)
        except OSError:
            reason = "FILE_MISSING"
        else:
            if sha256 != file.sha256_hash or data is None:
                reason = "FILE_CHANGED"
    if reason:
        log_audit_event(db, AuditAction.PARSE, actor=actor, source_file=file,
                        outcome=AuditOutcome.FAILURE, details={"reason": reason})
        db.commit()
        return {"file": file, "outcome": "SKIPPED", "code": reason, "message": BLOCKED[reason],
                "summary": None}

    parsed, failure = None, None
    try:
        parsed = parse(data, file.file_format, file.record_type)
        if not parsed.records:
            failure = "No usable rows in this file"
        else:
            with db.begin_nested():     # undone alone if PostgreSQL refuses a value
                _copy_records(db, file, parsed)
    except ParseFailure as error:
        failure = str(error)
    except psycopg.Error:
        failure = "The database refused a value in this file"

    attempts = db.scalar(select(func.count()).where(ImportSummary.file_id == file.id))
    counted = parsed is not None and (failure is None or not parsed.records)
    summary = ImportSummary(
        case_id=case.id, file_id=file.id, attempt=attempts + 1, imported_by=actor.id,
        rows_read=parsed.rows_read if counted else 0,
        rows_imported=len(parsed.records) if counted else 0,
        rows_rejected=len(parsed.rejections) if counted else 0,
        rejections=parsed.rejections if counted else [],
        warnings=(parsed.warnings if parsed else [])
        + ([{"code": "FILE_FAILED", "message": failure, "about": "", "count": 1}] if failure else []),
        statement_notes=parsed.note_places if parsed else {}, parser_version=PARSER_VERSION)
    db.add(summary)
    file.status = FileStatus.FAILED if failure else FileStatus.PARSED
    file.status_reason = failure
    file.confirmed_by, file.confirmed_at = actor.id, func.now()
    db.flush()
    log_audit_event(db, AuditAction.PARSE, actor=actor, source_file=file,
                    outcome=AuditOutcome.FAILURE if failure else AuditOutcome.SUCCESS,
                    details={"record_type": file.record_type.value, "rows_read": summary.rows_read,
                             "rows_imported": summary.rows_imported,
                             "rows_rejected": summary.rows_rejected})
    db.commit()
    return {"file": file, "outcome": "FAILED" if failure else "PARSED",
            "code": "FILE_FAILED" if failure else None, "message": failure, "summary": summary}


def count_reasons(summary: ImportSummary) -> dict[str, int]:
    return dict(Counter(r["reason"] for r in summary.rejections))
