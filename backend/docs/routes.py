"""Document endpoints. Admin gets 403; another officer's case is a 404."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.audit import log_audit_event
from backend.auth.sessions import IoUser
from backend.cases.routes import DbId, OwnCase, ShortText
from backend.db.database import Db
from backend.db.models import AuditAction, DocumentFormat, DocumentTemplate, DocumentType, User
from backend.docs import render, service
from backend.docs.fields import (
    FROM_CASE, LEFT_IN_TEMPLATE, OPTIONAL, RECORDS, REQUIRED, TOKEN, bank_facts, describe, remembered,
    telecom_facts, template_fields,
)
from backend.docs.wording import say
from backend.errors import api_error

router = APIRouter(tags=["documents"])
TemplateId = Annotated[int, PathParam(ge=1, le=2**63 - 1)]
MEDIA = {DocumentFormat.PDF: "application/pdf", DocumentFormat.TXT: "text/plain; charset=utf-8",
         DocumentFormat.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}

TAKEN = "You already have a template with this name. Edit it, or choose another name."


# --- Generate ----------------------------------------------------------------
class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: DocumentType
    recipient_type: Literal["TELECOM", "BANK"] | None = None        # EMAIL_DRAFT only
    language: Literal["EN", "TA", "BOTH"] = "EN"                    # a template has its own language
    formats: list[DocumentFormat] | None = Field(default=None, max_length=3)
    template_id: DbId | None = None
    fields: dict[Annotated[str, Field(max_length=60)], str | int | list[str]] = Field(default={}, max_length=60)


def own_template(db: Session, user: User, template_id: int) -> DocumentTemplate:
    row = db.get(DocumentTemplate, template_id)
    if row is None or row.owner_id != user.id or row.is_archived:
        raise api_error(404, "TEMPLATE_NOT_FOUND", "No such template.")
    return row


@router.get("/cases/{case_id}/generate/options")
def options(case: OwnCase, user: IoUser, db: Db) -> dict[str, Any]:
    """What the form can offer: numbers and accounts of this case with what is missing for each."""
    ready = render.pdf_ready()
    records = [{"value": r, "label": {"en": say(r, "EN"), "ta": say(r, "TA")}} for kind in RECORDS.values() for r in kind]
    return {"pdf_ready": ready, "pdf_problem": None if ready else service.PDF_MISSING,
            "phones": telecom_facts(db, case), "accounts": bank_facts(db, case), "records": records,
            "remembered": remembered(db, user.id),
            "fields": {kind: [{**describe(n), "required": n in REQUIRED[kind]} for n in (*REQUIRED[kind], *OPTIONAL[kind])]
                       for kind in REQUIRED}}


@router.post("/cases/{case_id}/generate", status_code=201)
def generate(body: GenerateIn, case: OwnCase, user: IoUser, db: Db) -> dict[str, Any]:
    template = own_template(db, user, body.template_id) if body.template_id else None
    if template and template.document_type is not body.document_type:
        raise api_error(422, "WRONG_TEMPLATE_TYPE", "This template is for another type of document.")
    return service.generate(db, case, db.get_one(User, user.id), body.document_type, recipient_type=body.recipient_type,
                            language=body.language, formats=body.formats, typed=body.fields, template=template)


@router.get("/cases/{case_id}/documents")
def documents(case: OwnCase, db: Db) -> list[dict[str, Any]]:
    """Every version ever made, newest first."""
    return service.list_documents(db, case)


@router.get("/cases/{case_id}/documents/{document_id}/download", response_class=Response)
def download(document_id: TemplateId, case: OwnCase, user: IoUser, db: Db) -> Response:
    row, data = service.read_document(db, case, user, document_id)
    name = service.describe(row, "", 0)["file_name"]        # a-z, 0-9, - and _ only
    return Response(data, media_type=MEDIA[row.format], headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Document-SHA256": row.sha256_hash})


# --- Templates ---------------------------------------------------------------
class TemplateText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Literal["EN", "TA"]
    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(max_length=20_000)

    @field_validator("subject", "body")
    @classmethod
    def _readable(cls, value: str | None) -> str | None:
        value = (value or "").replace("\r\n", "\n").strip()
        if any(c < " " and c not in "\n\t" for c in value):
            raise ValueError("control characters are not allowed")
        # {{ Bank Name }} and {{bank_name}} are the same field.
        return TOKEN.sub(lambda m: "{{" + "_".join(m[1].lower().split()) + "}}", value) or None


class TemplateIn(TemplateText):
    name: ShortText
    document_type: DocumentType


class TemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    version: int
    document_type: DocumentType
    language: str
    subject: str | None
    body: str
    created_at: datetime
    fields: list[dict[str, Any]] = []       # what the template uses


def _out(row: DocumentTemplate) -> TemplateOut:
    out = TemplateOut.model_validate(row)
    out.fields = [{**describe(n), "from_case": n in FROM_CASE} for n in template_fields(row.subject, row.body)]
    return out


def _check_text(document_type: DocumentType, text: TemplateText) -> None:
    whole = f"{text.subject or ''}\n{text.body or ''}"
    if not text.body:
        raise api_error(422, "TEMPLATE_EMPTY", "Write the text of the template.")
    names = template_fields(whole)
    if bad := [n for n in names if not n.isascii() or not n.isidentifier() or len(n) > 40]:
        raise api_error(422, "BAD_FIELD_NAME", f"Use English letters, digits and _ in field names: {bad[0][:60]}")
    if "recipient_type" in names:
        raise api_error(422, "BAD_FIELD_NAME", "recipient_type cannot be used in a template.")
    others = {"REPORT": (*REQUIRED["TELECOM"], *REQUIRED["BANK"], *OPTIONAL["BANK"]),
              "TELECOM_LETTER": ("bank_name", "account_number"), "BANK_LETTER": ("operator", "phone_numbers"),
              "EMAIL_DRAFT": ()}[document_type.value]
    if bad := [n for n in names if n in others and n != "officer_rank"]:
        raise api_error(422, "BAD_FIELD_NAME", f"This field does not belong in this type of document: {bad[0]}")
    if left := LEFT_IN_TEMPLATE.search(TOKEN.sub("", whole)):
        raise api_error(422, "UNMARKED_PLACEHOLDER", f"Write blanks as {{{{field_name}}}}, not like this: {left[0][:60]}")
    if document_type is not DocumentType.REPORT and service._squash(service.DISCLAIMER).rstrip(".") in service._squash(whole):
        raise api_error(422, "NOT_ALLOWED_IN_LETTER", "The report disclaimer must not be used in letters or emails.")


def _save(db: Session, user: User, name: str, document_type: DocumentType, version: int, text: TemplateText) -> TemplateOut:
    _check_text(document_type, text)
    row = DocumentTemplate(owner_id=user.id, name=name, version=version, document_type=document_type, language=text.language,
                           subject=text.subject, body=text.body)
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise api_error(409, "TEMPLATE_EXISTS", TAKEN) from None
    log_audit_event(db, AuditAction.TEMPLATE_SAVE, actor=user, details={"op": document_type.value, "version": version})
    db.commit()
    db.refresh(row)
    return _out(row)


@router.get("/templates")
def list_templates(user: IoUser, db: Db) -> list[TemplateOut]:
    """The latest version of each of the officer's own templates."""
    return [_out(r) for r in latest_templates(db, user.id)]


def latest_templates(db: Session, user_id: int) -> list[DocumentTemplate]:
    return list(db.scalars(select(DocumentTemplate).where(
        DocumentTemplate.owner_id == user_id, DocumentTemplate.is_archived.is_(False))
        .ext(distinct_on(DocumentTemplate.name)).order_by(DocumentTemplate.name, DocumentTemplate.version.desc())))


@router.post("/templates", status_code=201)
def create_template(body: TemplateIn, user: IoUser, db: Db) -> TemplateOut:
    old = list(db.scalars(select(DocumentTemplate).where(DocumentTemplate.owner_id == user.id, DocumentTemplate.name == body.name)))
    if any(not t.is_archived for t in old):
        raise api_error(409, "TEMPLATE_EXISTS", TAKEN)
    return _save(db, user, body.name, body.document_type, max((t.version for t in old), default=0) + 1, body)


@router.put("/templates/{template_id}")
def edit_template(template_id: TemplateId, body: TemplateText, user: IoUser, db: Db) -> TemplateOut:
    """Saves version + 1 with a new id. The earlier text is kept."""
    old = own_template(db, user, template_id)
    latest = db.scalar(select(func.max(DocumentTemplate.version)).where(
        DocumentTemplate.owner_id == user.id, DocumentTemplate.name == old.name))
    if old.version != latest:
        raise api_error(409, "TEMPLATE_CHANGED", "This template has a newer version. Open that one.")
    return _save(db, user, old.name, old.document_type, latest + 1, body)


@router.delete("/templates/{template_id}", status_code=204)
def archive_template(template_id: TemplateId, user: IoUser, db: Db) -> None:
    """Hides every version. Nothing is deleted, so old documents can still be traced."""
    row = own_template(db, user, template_id)
    db.execute(update(DocumentTemplate).where(DocumentTemplate.owner_id == user.id, DocumentTemplate.name == row.name)
               .values(is_archived=True))
    log_audit_event(db, AuditAction.TEMPLATE_SAVE, actor=user, details={"op": "ARCHIVE", "version": row.version})
    db.commit()
