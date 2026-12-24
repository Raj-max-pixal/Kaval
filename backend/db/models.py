"""SQLAlchemy 2.0 models for Kavalan CoWork.

schema.sql plus migrations/ are the source of truth. They also hold the triggers, CHECK constraints,
indexes and grants, so never call Base.metadata.create_all(): it would create
tables without the audit protection.

Connect as the non-owner role:
    postgresql+psycopg://app_user:<password>@localhost:5432/kavalan
"""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, INET, JSONB
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    declared_attr,
    mapped_column,
    relationship,
)


# --- Enums (member names equal the PostgreSQL labels) ------------------------
class UserRole(str, enum.Enum):
    IO = "IO"
    ADMIN = "ADMIN"


class CaseStatus(str, enum.Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


class RecordType(str, enum.Enum):
    CDR = "CDR"
    IPDR = "IPDR"
    CAF = "CAF"
    BANK_STATEMENT = "BANK_STATEMENT"
    OTHER = "OTHER"


class FileStatus(str, enum.Enum):
    READY = "READY"
    NEEDS_OCR = "NEEDS_OCR"
    UNSUPPORTED = "UNSUPPORTED"
    PARSED = "PARSED"
    FAILED = "FAILED"


class FileFormat(str, enum.Enum):
    CSV = "CSV"
    TEXT = "TEXT"
    XLSX = "XLSX"
    XLS = "XLS"
    NATIVE_PDF = "NATIVE_PDF"
    SCANNED_PDF = "SCANNED_PDF"
    IMAGE = "IMAGE"
    EMPTY = "EMPTY"
    UNSUPPORTED = "UNSUPPORTED"


class CallType(str, enum.Enum):
    VOICE_IN = "VOICE_IN"
    VOICE_OUT = "VOICE_OUT"
    SMS_IN = "SMS_IN"
    SMS_OUT = "SMS_OUT"
    CALL_FORWARD = "CALL_FORWARD"
    OTHER = "OTHER"


class TxnDirection(str, enum.Enum):
    CREDIT = "CREDIT"
    DEBIT = "DEBIT"


class LinkSource(str, enum.Enum):
    CAF_KYC = "CAF_KYC"
    UPI_MATCH = "UPI_MATCH"
    IO_CONFIRMED = "IO_CONFIRMED"


class ChatRole(str, enum.Enum):
    USER = "USER"
    ASSISTANT = "ASSISTANT"


class ChatLanguage(str, enum.Enum):
    TA = "TA"
    EN = "EN"
    TANGLISH = "TANGLISH"


class DocumentType(str, enum.Enum):
    REPORT = "REPORT"
    TELECOM_LETTER = "TELECOM_LETTER"
    BANK_LETTER = "BANK_LETTER"
    EMAIL_DRAFT = "EMAIL_DRAFT"


class DocumentFormat(str, enum.Enum):
    PDF = "PDF"
    DOCX = "DOCX"
    TXT = "TXT"


class AuditOutcome(str, enum.Enum):
    SUCCESS = "SUCCESS"
    DENIED = "DENIED"
    FAILURE = "FAILURE"


class AuditAction(str, enum.Enum):
    LOGIN = "LOGIN"
    LOGOUT = "LOGOUT"
    SCREEN_LOCK = "SCREEN_LOCK"
    SCREEN_UNLOCK = "SCREEN_UNLOCK"
    USER_MANAGE = "USER_MANAGE"
    ACCESS_DENIED = "ACCESS_DENIED"
    CASE_CREATE = "CASE_CREATE"
    CASE_ACCESS = "CASE_ACCESS"
    CASE_UPDATE = "CASE_UPDATE"
    FOLDER_SCAN = "FOLDER_SCAN"
    PARSE = "PARSE"
    LINK_CREATE = "LINK_CREATE"
    LINK_REJECT = "LINK_REJECT"
    CHAT_QUERY = "CHAT_QUERY"
    DOC_GENERATE = "DOC_GENERATE"
    TEMPLATE_SAVE = "TEMPLATE_SAVE"
    EXPORT = "EXPORT"
    AUDIT_VIEW = "AUDIT_VIEW"
    AUDIT_EXPORT = "AUDIT_EXPORT"
    ANONYMIZE = "ANONYMIZE"


def _pg_enum(cls: type[enum.Enum], name: str) -> ENUM:
    return ENUM(cls, name=name, create_type=False)


BigInt = Annotated[int, "bigint"]  # IDs and byte counts
JsonList = list[Any]
JsonDict = dict[str, Any]
IpAddress = IPv4Address | IPv6Address


class Base(DeclarativeBase):
    type_annotation_map = {
        int: Integer,
        BigInt: BigInteger,
        str: Text,
        datetime: DateTime(timezone=True),
        Decimal: Numeric(15, 2),
        JsonList: JSONB,
        JsonDict: JSONB,
        IpAddress: INET,
        UserRole: _pg_enum(UserRole, "user_role"),
        CaseStatus: _pg_enum(CaseStatus, "case_status"),
        RecordType: _pg_enum(RecordType, "record_type"),
        FileStatus: _pg_enum(FileStatus, "file_status"),
        FileFormat: _pg_enum(FileFormat, "file_format"),
        CallType: _pg_enum(CallType, "call_type"),
        TxnDirection: _pg_enum(TxnDirection, "txn_direction"),
        LinkSource: _pg_enum(LinkSource, "link_source"),
        ChatRole: _pg_enum(ChatRole, "chat_role"),
        ChatLanguage: _pg_enum(ChatLanguage, "chat_language"),
        DocumentType: _pg_enum(DocumentType, "document_type"),
        DocumentFormat: _pg_enum(DocumentFormat, "document_format"),
        AuditOutcome: _pg_enum(AuditOutcome, "audit_outcome"),
        AuditAction: _pg_enum(AuditAction, "audit_action"),
    }


class IdMixin:
    id: Mapped[BigInt] = mapped_column(Identity(always=True), primary_key=True)


# --- Users and cases ---------------------------------------------------------
class User(IdMixin, Base):
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(unique=True)  # lowercase
    full_name: Mapped[str]
    role: Mapped[UserRole]
    password_hash: Mapped[str]  # bcrypt
    inactivity_lock_minutes: Mapped[int] = mapped_column(server_default=text("30"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    must_change_password: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_login_at: Mapped[datetime | None]

    cases: Mapped[list[Case]] = relationship(back_populates="owner")


class UserSession(IdMixin, Base):
    """Server-side login session (migrations/002_auth_sessions.sql)."""

    __tablename__ = "user_sessions"

    user_id: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    token_hash: Mapped[str] = mapped_column(unique=True)
    computer_name: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_activity_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    locked_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class Case(IdMixin, Base):
    __tablename__ = "cases"
    __table_args__ = (UniqueConstraint("crime_number", "station", "district"),)

    owner_id: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    crime_number: Mapped[str]
    incident_date: Mapped[date]
    station: Mapped[str]
    district: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    evidence_folder_path: Mapped[str]  # locked once files have been scanned
    output_folder_path: Mapped[str]
    status: Mapped[CaseStatus] = mapped_column(server_default="OPEN")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    owner: Mapped[User] = relationship(back_populates="cases")
    files: Mapped[list[EvidenceFile]] = relationship(back_populates="case")


# --- Evidence intake ---------------------------------------------------------
class EvidenceFile(IdMixin, Base):
    __tablename__ = "evidence_files"
    __table_args__ = (
        UniqueConstraint("case_id", "relative_path", "sha256_hash"),
        UniqueConstraint("id", "case_id"),
    )

    case_id: Mapped[BigInt] = mapped_column(ForeignKey("cases.id"))
    relative_path: Mapped[str]
    file_name: Mapped[str]
    size_bytes: Mapped[BigInt]
    sha256_hash: Mapped[str]
    record_type: Mapped[RecordType] = mapped_column(server_default="OTHER")
    status: Mapped[FileStatus]
    status_reason: Mapped[str | None]
    file_format: Mapped[FileFormat]
    is_present: Mapped[bool] = mapped_column(server_default=text("true"))
    scanned_by: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    scanned_at: Mapped[datetime] = mapped_column(server_default=func.now())
    confirmed_by: Mapped[BigInt | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None]

    case: Mapped[Case] = relationship(back_populates="files")


class FromFileMixin(IdMixin):
    """Belongs to one evidence file; the composite FK keeps case_id consistent."""

    case_id: Mapped[BigInt]
    file_id: Mapped[BigInt]

    @declared_attr
    def file(cls) -> Mapped[EvidenceFile]:
        return relationship(EvidenceFile)


def _file_fk() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["file_id", "case_id"], ["evidence_files.id", "evidence_files.case_id"]
    )


class ImportSummary(FromFileMixin, Base):
    __tablename__ = "import_summaries"
    __table_args__ = (UniqueConstraint("file_id", "attempt"), _file_fk())

    attempt: Mapped[int] = mapped_column(server_default=text("1"))
    rows_read: Mapped[int]
    rows_imported: Mapped[int]
    rows_rejected: Mapped[int]
    rejections: Mapped[JsonList] = mapped_column(server_default="[]")  # [{"row", "reason"}]
    warnings: Mapped[JsonList] = mapped_column(server_default="[]")
    statement_notes: Mapped[JsonDict] = mapped_column(server_default="{}")
    parser_version: Mapped[str]
    imported_by: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


# --- Parsed records ----------------------------------------------------------
class SourceRowMixin(FromFileMixin):
    """Citation lineage. Parser rules are in schema.sql, section 5."""

    source_row: Mapped[int]
    source_page: Mapped[int | None]
    raw_row: Mapped[JsonDict]

    @declared_attr.directive
    def __table_args__(cls) -> tuple[Any, ...]:
        return (UniqueConstraint("file_id", "source_row"), _file_fk())


class CdrRecord(SourceRowMixin, Base):
    __tablename__ = "cdr_records"

    msisdn: Mapped[str]
    counterparty: Mapped[str]
    call_type: Mapped[CallType]
    started_at: Mapped[datetime]
    duration_seconds: Mapped[int] = mapped_column(server_default=text("0"))
    forwarded_to: Mapped[str | None]
    imei: Mapped[str | None]
    imsi: Mapped[str | None]
    first_cell_id: Mapped[str | None]
    last_cell_id: Mapped[str | None]
    cell_address: Mapped[str | None]
    roaming_circle: Mapped[str | None]


class IpdrRecord(SourceRowMixin, Base):
    __tablename__ = "ipdr_records"

    msisdn: Mapped[str]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    private_ip: Mapped[IpAddress | None]
    public_ip: Mapped[IpAddress | None]
    public_port: Mapped[int | None]
    destination_ip: Mapped[IpAddress | None]
    destination_port: Mapped[int | None]
    bytes_up: Mapped[BigInt | None]
    bytes_down: Mapped[BigInt | None]
    imei: Mapped[str | None]
    imsi: Mapped[str | None]
    cell_id: Mapped[str | None]


class CafRecord(SourceRowMixin, Base):
    __tablename__ = "caf_records"

    msisdn: Mapped[str]
    subscriber_name: Mapped[str]
    guardian_name: Mapped[str | None]
    date_of_birth: Mapped[date | None]
    address: Mapped[str | None]
    alternate_number: Mapped[str | None]
    email: Mapped[str | None]
    id_proof_type: Mapped[str | None]
    id_proof_last4: Mapped[str | None]
    operator: Mapped[str | None]
    activated_on: Mapped[date | None]
    imsi: Mapped[str | None]
    iccid: Mapped[str | None]
    point_of_sale: Mapped[str | None]


class BankTransaction(SourceRowMixin, Base):
    __tablename__ = "bank_transactions"

    account_number: Mapped[str]
    account_holder: Mapped[str | None]
    registered_mobile: Mapped[str | None]
    bank_name: Mapped[str | None]
    ifsc: Mapped[str | None]
    txn_at: Mapped[datetime]
    has_time: Mapped[bool]  # False: date only, do not match to calls by the minute
    direction: Mapped[TxnDirection]
    amount: Mapped[Decimal]
    balance: Mapped[Decimal | None]
    channel: Mapped[str | None]
    reference_no: Mapped[str | None]
    narration: Mapped[str | None]
    counterparty_name: Mapped[str | None]
    counterparty_account: Mapped[str | None]
    counterparty_ifsc: Mapped[str | None]
    counterparty_upi: Mapped[str | None]


# --- Identity links ----------------------------------------------------------
class PhoneAccountLink(IdMixin, Base):
    """The only allowed bridge between calls and transactions."""

    __tablename__ = "phone_account_links"

    case_id: Mapped[BigInt] = mapped_column(ForeignKey("cases.id"))
    phone_number: Mapped[str]
    bank_account: Mapped[str | None]
    upi_id: Mapped[str | None]  # lowercase
    link_source: Mapped[LinkSource]
    confidence: Mapped[Decimal] = mapped_column(Numeric(3, 2))  # 0.00 to 1.00
    citations: Mapped[JsonList] = mapped_column(server_default="[]")
    confirmed_by: Mapped[BigInt | None] = mapped_column(ForeignKey("users.id"))
    notes: Mapped[str | None]
    is_rejected: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


# --- Chat and documents ------------------------------------------------------
class ChatMessage(IdMixin, Base):
    """Always filter by case_id, and only for the case owner."""

    __tablename__ = "chat_messages"

    case_id: Mapped[BigInt] = mapped_column(ForeignKey("cases.id"))
    user_id: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    role: Mapped[ChatRole]
    language: Mapped[ChatLanguage | None]
    content: Mapped[str]
    citations: Mapped[JsonList] = mapped_column(server_default="[]")
    tool_calls: Mapped[JsonList] = mapped_column(server_default="[]")
    model_version: Mapped[str | None]  # required for ASSISTANT rows
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DocumentTemplate(IdMixin, Base):
    """Private to its owner. Editing inserts version + 1; only is_archived is ever updated."""

    __tablename__ = "document_templates"
    __table_args__ = (UniqueConstraint("owner_id", "name", "version"),)

    owner_id: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str]
    version: Mapped[int]
    document_type: Mapped[DocumentType]
    language: Mapped[str]  # EN or TA
    subject: Mapped[str | None]
    body: Mapped[str]
    is_archived: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class GeneratedDocument(IdMixin, Base):
    """Regenerating inserts version + 1; rows are never updated."""

    __tablename__ = "generated_documents"
    __table_args__ = (UniqueConstraint("case_id", "document_key", "version", "format"),)

    case_id: Mapped[BigInt] = mapped_column(ForeignKey("cases.id"))
    document_key: Mapped[str]
    version: Mapped[int]
    document_type: Mapped[DocumentType]
    format: Mapped[DocumentFormat]
    title: Mapped[str]
    output_path: Mapped[str]
    sha256_hash: Mapped[str]
    source_files: Mapped[JsonList] = mapped_column(server_default="[]")  # reports only
    template_id: Mapped[BigInt | None] = mapped_column(ForeignKey("document_templates.id"))
    language: Mapped[str] = mapped_column(server_default="EN")  # EN, TA or BOTH
    fields: Mapped[JsonDict] = mapped_column(server_default="{}")  # values printed in it
    model_version: Mapped[str | None]
    generated_by: Mapped[BigInt] = mapped_column(ForeignKey("users.id"))
    generated_at: Mapped[datetime] = mapped_column(server_default=func.now())


# --- Audit trail -------------------------------------------------------------
class AuditLog(Base):
    """Append-only. id, occurred_at, prev_hash and row_hash are set by a trigger.

    Admin can read this table: never store chat text, file names or case data.
    """

    __tablename__ = "audit_logs"

    id: Mapped[BigInt] = mapped_column(primary_key=True, server_default=FetchedValue())
    occurred_at: Mapped[datetime] = mapped_column(server_default=FetchedValue())
    user_id: Mapped[BigInt | None] = mapped_column(ForeignKey("users.id"))
    username: Mapped[str]
    user_role: Mapped[UserRole | None]
    computer_name: Mapped[str]
    action: Mapped[AuditAction]
    outcome: Mapped[AuditOutcome] = mapped_column(server_default="SUCCESS")
    case_id: Mapped[BigInt | None] = mapped_column(ForeignKey("cases.id"))
    source_file_id: Mapped[BigInt | None] = mapped_column(ForeignKey("evidence_files.id"))
    source_file_sha256: Mapped[str | None]
    document_id: Mapped[BigInt | None] = mapped_column(ForeignKey("generated_documents.id"))
    query_hash: Mapped[str | None]
    model_version: Mapped[str | None]
    details: Mapped[JsonDict] = mapped_column(server_default="{}")
    prev_hash: Mapped[str] = mapped_column(unique=True, server_default=FetchedValue())
    row_hash: Mapped[str] = mapped_column(unique=True, server_default=FetchedValue())
