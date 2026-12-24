"""Creates, stores and reads back documents.

Files are only ever added: a new version gets a new name, files are opened in "create,
fail if it exists" mode, and every download is checked against the stored SHA-256.
"""

import hashlib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.analysis.common import IST
from backend.audit import log_audit_event
from backend.config import get_settings
from backend.db.models import (
    AuditAction, AuditOutcome, Case, DocumentFormat, DocumentTemplate, DocumentType, EvidenceFile, GeneratedDocument, User,
)
from backend.docs import content, render
from backend.docs.content import Block, Stamp, plain_text
from backend.docs.fields import LEFT_IN_TEXT, Resolved, resolve
from backend.docs.wording import DISCLAIMER, say
from backend.errors import api_error
from backend.ingestion.intake import case_files, lock_case

MODEL_VERSION = "kavalan-templates-1"       # fixed templates: no language model writes any of this
PDF_MISSING = ("PDF files cannot be made on this computer: the Pango libraries that WeasyPrint needs are missing. "
               "See 'PDF on Windows' in README.md. DOCX and TXT work without them.")


# --- Rules about content -----------------------------------------------------
def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).casefold()


def _check_letter(db: Session, case: Case, text: str) -> None:
    """FR-4.3: no source file names, no hashes and no report disclaimer outside reports."""
    text, found = _squash(text), []
    for f in db.scalars(select(EvidenceFile).where(EvidenceFile.case_id == case.id)):
        if "." in f.file_name and _squash(f.file_name) in text:
            found.append("SOURCE_FILE_NAME")
    if re.search(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", text):
        found.append("FILE_HASH")
    if _squash(DISCLAIMER).rstrip(".") in text:
        found.append("REPORT_DISCLAIMER")
    if found:
        raise api_error(422, "NOT_ALLOWED_IN_LETTER", "Letters and emails must not contain source file names, file hashes "
                                                      "or the report disclaimer: " + ", ".join(dict.fromkeys(found)))


# --- Where files go ----------------------------------------------------------
def output_folder(case: Case) -> Path:
    """The case's own output folder, checked again each time: never inside any evidence folder."""
    folder = Path(case.output_folder_path)
    real = folder.resolve()
    evidence = [Path(case.evidence_folder_path).resolve(), *get_settings().evidence_roots]
    if real != folder or any(real.is_relative_to(e) or e.is_relative_to(real) for e in evidence):
        raise api_error(409, "OUTPUT_FOLDER_UNSAFE", "The output folder is a link or overlaps an evidence folder.")
    try:
        real.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise api_error(503, "OUTPUT_NOT_WRITABLE", "The output folder cannot be written to.") from None
    return real


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]
    # Tamil names have no a-z letters, so tell them apart by a short hash.
    return slug if slug and text.isascii() else f"{slug}-{hashlib.sha256(text.encode()).hexdigest()[:8]}".strip("-")


def _key(document_type: DocumentType, found: Resolved, language: str) -> str:
    """The same key again means a new version of the same document."""
    if document_type is DocumentType.REPORT:
        return f"report_{language.lower()}"
    about = found.values.get("operator") or found.values.get("account_number") or found.values["bank_name"]
    prefix = {DocumentType.TELECOM_LETTER: "letter_telecom", DocumentType.BANK_LETTER: "letter_bank"}.get(
        document_type, f"email_{found.kind.lower()}")
    return f"{prefix}_{_slug(about)}_{language.lower()}"


def _write_new(path: Path, data: bytes) -> str:
    """Never replaces a file. The hash is taken from what is really on the disk."""
    with open(path, "xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- Generate ----------------------------------------------------------------
def generate(db: Session, case: Case, user: User, document_type: DocumentType, *, recipient_type: str | None = None,
             language: str = "EN", formats: list[DocumentFormat] | None = None, typed: dict[str, Any] | None = None,
             template: DocumentTemplate | None = None) -> dict[str, Any]:
    """Commits. Raises before writing anything if a field is missing or not allowed."""
    is_email, is_report = document_type is DocumentType.EMAIL_DRAFT, document_type is DocumentType.REPORT
    allowed = [DocumentFormat.TXT] if is_email else [DocumentFormat.PDF, DocumentFormat.DOCX]
    formats = list(dict.fromkeys(formats or allowed))
    if not set(formats) <= set(allowed):
        raise api_error(422, "INVALID_FORMAT", "Reports and letters are PDF or DOCX; email drafts are TXT.")
    if template:
        language = template.language
    found = resolve(db, case, user, document_type, recipient_type, typed or {}, template)
    if DocumentFormat.PDF in formats and not render.pdf_ready():
        formats.remove(DocumentFormat.PDF)
        if not formats:
            raise api_error(503, "PDF_NOT_AVAILABLE", PDF_MISSING)
        found.warnings.append({"code": "PDF_NOT_AVAILABLE", "value": PDF_MISSING})

    folder = output_folder(case)
    lock_case(db, case)     # one version number at a time
    files = case_files(db, case)
    if is_report and not files:
        raise api_error(422, "NO_SOURCE_FILES", "Scan the case folder first: a report must list its source files.")
    key = _key(document_type, found, language)
    version = (db.scalar(select(func.max(GeneratedDocument.version)).where(
        GeneratedDocument.case_id == case.id, GeneratedDocument.document_key == key)) or 0) + 1
    while any((folder / f"{key}_v{version}.{f.value.lower()}").exists() for f in allowed):
        version += 1        # a file left behind by a crash is never overwritten

    now = datetime.now(IST).replace(microsecond=0)
    stamp = Stamp(user.username, f"{now:%d-%m-%Y %H:%M:%S} IST", version)
    blocks: list[Block] = []
    for one in ("TA", "EN") if language == "BOTH" else (language,):
        if blocks:
            blocks.append(Block("break"))
        if is_report:
            blocks += content.report(db, case, files, found, template, one, stamp)
        else:
            blocks += (content.email if is_email else content.letter)(found, template, one, stamp)
    first = "TA" if language == "BOTH" else language
    title = (f"{say('report_title', first)} – {case.crime_number}" if is_report else content.subject(found, template, first))
    if not is_report:
        whole = plain_text(blocks) + title
        _check_letter(db, case, whole)
        if left := LEFT_IN_TEXT.search(whole):
            raise api_error(422, "PLACEHOLDER_LEFT", f"This text still has an unfilled part: {left[0][:60]}")
    footer = say("footer", first, crime_number=case.crime_number, username=user.username, at=stamp.at, version=version)
    source_files = [{"file_id": f.id, "file_name": f.file_name, "sha256": f.sha256_hash} for f in files] if is_report else []

    written: list[Path] = []
    try:
        rows = []
        for f in formats:
            data = (render.txt(blocks) if f is DocumentFormat.TXT else
                    getattr(render, f.value.lower())(blocks, title, footer, user.username, language, now))
            path = folder / f"{key}_v{version}.{f.value.lower()}"
            sha256 = _write_new(path, data)
            written.append(path)
            rows.append(GeneratedDocument(
                case_id=case.id, document_key=key, version=version, document_type=document_type, format=f, title=title,
                output_path=str(path), sha256_hash=sha256, source_files=source_files, model_version=MODEL_VERSION,
                template_id=template and template.id, language=language, generated_by=user.id, generated_at=now,
                fields={k: found.values[k] for k in found.sources}))
        db.add_all(rows)
        db.flush()
        for row in rows:
            log_audit_event(db, AuditAction.DOC_GENERATE, actor=user, case_id=case.id, document_id=row.id,
                            model_version=MODEL_VERSION, details=_details(row))
        db.commit()
    except BaseException as error:
        db.rollback()
        for path in written:        # only files made by this very call
            path.unlink(missing_ok=True)
        if isinstance(error, OSError):
            raise api_error(503, "OUTPUT_NOT_WRITABLE", "The document could not be saved.") from None
        raise
    return {"documents": [describe(r, user.username, version) for r in rows], "warnings": found.warnings,
            "fields": [{"name": k, "value": found.values[k], "source": s} for k, s in found.sources.items()]}


def _details(row: GeneratedDocument) -> dict[str, Any]:
    return {"op": row.document_type.value, "format": row.format.value, "version": row.version, "doc_sha256": row.sha256_hash}


def describe(row: GeneratedDocument, username: str, latest: int) -> dict[str, Any]:
    return {"id": row.id, "case_id": row.case_id, "document_key": row.document_key, "document_type": row.document_type.value,
            "format": row.format.value, "version": row.version, "is_latest": row.version == latest, "title": row.title,
            "language": row.language, "file_name": Path(row.output_path).name, "sha256_hash": row.sha256_hash,
            "template_id": row.template_id, "model_version": row.model_version, "generated_by": username,
            "generated_at": row.generated_at.astimezone(IST).isoformat(), "fields": row.fields,
            "download_url": f"/cases/{row.case_id}/documents/{row.id}/download"}


# --- Read back ---------------------------------------------------------------
def list_documents(db: Session, case: Case) -> list[dict[str, Any]]:
    rows = db.execute(select(GeneratedDocument, User.username).join(User, User.id == GeneratedDocument.generated_by)
                      .where(GeneratedDocument.case_id == case.id).order_by(GeneratedDocument.id.desc())).all()
    latest: dict[str, int] = {}
    for row, _ in rows:
        latest[row.document_key] = max(row.version, latest.get(row.document_key, 0))
    return [describe(row, name, latest[row.document_key]) for row, name in rows]


def read_document(db: Session, case: Case, user: User, document_id: int) -> tuple[GeneratedDocument, bytes]:
    """The exact bytes that were generated, or an error if the file was changed or removed."""
    row = db.get(GeneratedDocument, document_id)
    if row is None or row.case_id != case.id:
        raise api_error(404, "DOCUMENT_NOT_FOUND", "No such document in this case.")
    try:
        data = Path(row.output_path).read_bytes()
        reason = None if hashlib.sha256(data).hexdigest() == row.sha256_hash else "DOCUMENT_CHANGED"
    except OSError:
        data, reason = b"", "DOCUMENT_FILE_MISSING"
    log_audit_event(db, AuditAction.EXPORT, actor=user, case_id=case.id, document_id=row.id, model_version=row.model_version,
                    outcome=AuditOutcome.FAILURE if reason else AuditOutcome.SUCCESS,
                    details={**_details(row), **({"reason": reason} if reason else {})})
    db.commit()
    if reason:
        raise api_error(409, reason, {
            "DOCUMENT_CHANGED": "This file was changed after it was generated, so it is not served. Generate a new version.",
            "DOCUMENT_FILE_MISSING": "This file is no longer in the output folder. Generate a new version."}[reason])
    return row, data
