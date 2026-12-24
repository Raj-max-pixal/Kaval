"""/admin: user management and the audit log. Admin only; no case data."""

import csv
import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Text, cast, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.audit import log_audit_event
from backend.auth.passwords import hash_password
from backend.auth.routes import NewPassword
from backend.auth.sessions import AdminUser, require_admin, revoke_sessions
from backend.db.database import Db, get_engine
from backend.db.models import AuditAction, AuditLog, AuditOutcome, User, UserRole
from backend.errors import api_error

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


# --- Users -------------------------------------------------------------------
class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    full_name: str
    role: UserRole
    is_active: bool
    must_change_password: bool
    inactivity_lock_minutes: int
    created_at: datetime
    last_login_at: datetime | None


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{2,63}$")
    full_name: str = Field(min_length=1, max_length=200)
    role: UserRole
    password: NewPassword  # temporary: the user must change it at first login
    inactivity_lock_minutes: int = Field(default=30, ge=1, le=30)


class UserUpdate(BaseModel):
    """Role cannot be changed: create a separate account instead."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    is_active: bool | None = None
    inactivity_lock_minutes: int | None = Field(default=None, ge=1, le=30)


class PasswordReset(BaseModel):
    password: NewPassword


def _get_user(db: Session, user_id: int) -> User:
    if user := db.get(User, user_id):
        return user
    raise api_error(404, "USER_NOT_FOUND", "No such user.")


@router.get("/users")
def list_users(db: Db) -> list[UserOut]:
    return db.scalars(select(User).order_by(User.id)).all()


@router.post("/users", status_code=201)
def create_user(body: UserCreate, admin: AdminUser, db: Db) -> UserOut:
    user = User(username=body.username, full_name=body.full_name, role=body.role,
                password_hash=hash_password(body.password), must_change_password=True,
                inactivity_lock_minutes=body.inactivity_lock_minutes)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise api_error(409, "USERNAME_TAKEN", "That username already exists.") from None
    log_audit_event(db, AuditAction.USER_MANAGE, actor=admin,
                    details={"op": "CREATE_" + body.role.value, "target_user_id": user.id})
    db.commit()
    db.refresh(user)
    return user


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, admin: AdminUser, db: Db) -> UserOut:
    user = _get_user(db, user_id)
    if body.is_active is False and user.id == admin.id:
        raise api_error(409, "CANNOT_DEACTIVATE_SELF", "Another Admin must deactivate you.")
    for name, value in body.model_dump(exclude_none=True).items():
        setattr(user, name, value)
    if body.is_active is False:
        revoke_sessions(db, user.id)
    op = {True: "ACTIVATE", False: "DEACTIVATE", None: "UPDATE"}[body.is_active]
    log_audit_event(db, AuditAction.USER_MANAGE, actor=admin,
                    details={"op": op, "target_user_id": user.id})
    db.commit()
    return user


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(user_id: int, body: PasswordReset, admin: AdminUser, db: Db) -> None:
    user = _get_user(db, user_id)
    user.password_hash = hash_password(body.password)
    user.must_change_password = True
    revoke_sessions(db, user.id)
    log_audit_event(db, AuditAction.USER_MANAGE, actor=admin,
                    details={"op": "RESET_PASSWORD", "target_user_id": user.id})
    db.commit()


# --- Audit log ---------------------------------------------------------------
class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, protected_namespaces=())

    id: int
    occurred_at: datetime
    user_id: int | None
    username: str
    user_role: UserRole | None
    computer_name: str
    action: AuditAction
    outcome: AuditOutcome
    case_id: int | None
    source_file_id: int | None
    source_file_sha256: str | None
    document_id: int | None
    query_hash: str | None
    model_version: str | None
    details: dict
    prev_hash: str
    row_hash: str


class ChainStatus(BaseModel):
    is_valid: bool
    rows_checked: int
    first_bad_id: int | None
    head_hash: str | None


def _verify_chain(db: Session) -> ChainStatus:
    row = db.execute(text("SELECT * FROM verify_audit_chain()")).one()
    return ChainStatus(**row._mapping)


@router.get("/audit")
def list_audit(admin: AdminUser, db: Db, action: AuditAction | None = None,
               outcome: AuditOutcome | None = None, user_id: int | None = None,
               before_id: int | None = None,
               limit: int = Query(default=100, ge=1, le=500)) -> list[AuditOut]:
    """Newest first. For the next page, pass the last id you received as before_id."""
    log_audit_event(db, AuditAction.AUDIT_VIEW, actor=admin)
    db.commit()
    query = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    for column, value in ((AuditLog.action, action), (AuditLog.outcome, outcome),
                          (AuditLog.user_id, user_id)):
        if value is not None:
            query = query.where(column == value)
    if before_id is not None:
        query = query.where(AuditLog.id < before_id)
    return db.scalars(query).all()


@router.get("/audit/verify")
def verify_audit(db: Db) -> ChainStatus:
    return _verify_chain(db)


def _csv_safe(value: object) -> object:
    """Stop spreadsheets from running a cell that looks like a formula."""
    return "'" + value if isinstance(value, str) and value[:1] in "=+-@\t\r" and value else value


@router.get("/audit/export", response_class=Response,
            responses={200: {"content": {"text/csv": {}}}})
def export_audit(admin: AdminUser, db: Db) -> Response:
    """CSV of the whole log, ending with the row count and latest hash.

    Keep exports outside this machine. A later log with fewer rows, or a different
    hash at the same row number, proves that rows were cut off or rewritten.
    """
    log_audit_event(db, AuditAction.AUDIT_EXPORT, actor=admin, details={"format": "CSV"})
    db.commit()

    columns = [cast(c, Text) if c.name == "details" else c for c in AuditLog.__table__.columns]
    # One snapshot, so rows, count, hash and chain check all describe the same log.
    with Session(get_engine().execution_options(isolation_level="REPEATABLE READ")) as snapshot:
        rows = snapshot.execute(select(*columns).order_by(AuditLog.id)).all()
        chain = _verify_chain(snapshot)

    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow([c.name for c in AuditLog.__table__.columns])
    for row in rows:
        writer.writerow([_csv_safe(
            v.astimezone(timezone.utc).isoformat() if isinstance(v, datetime)
            else getattr(v, "value", v)) for v in row])
    now = datetime.now(timezone.utc)
    writer.writerows([
        [],
        ["TOTAL_ROWS", len(rows)],
        ["LATEST_ROW_HASH", rows[-1].row_hash],
        ["CHAIN_VALID", str(chain.is_valid).lower()],
        ["FIRST_BAD_ID", chain.first_bad_id or ""],
        ["EXPORTED_BY", admin.username],
        ["EXPORTED_AT", now.isoformat()],
    ])
    return Response(out.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="kavalan_audit_{now:%Y%m%dT%H%M%SZ}.csv"'})
