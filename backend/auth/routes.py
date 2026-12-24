"""/auth: login, logout, lock, unlock, own password."""

from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, select

from backend.audit import log_audit_event
from backend.auth.passwords import MAX_BYTES, MIN_LENGTH, check_password, hash_password, login_key
from backend.auth.sessions import (
    COOKIE, LoadedSession, SessionUser, load_session, lock_session, revoke_sessions, start_session,
)
from backend.db.database import Db
from backend.db.models import AuditAction, User, UserRole
from backend.errors import api_error

router = APIRouter(prefix="/auth", tags=["auth"])


def _fits_bcrypt(password: str) -> str:
    if len(password.encode()) > MAX_BYTES:
        raise ValueError(f"password must be at most {MAX_BYTES} bytes")
    return password


NewPassword = Annotated[str, Field(min_length=MIN_LENGTH), AfterValidator(_fits_bcrypt)]


class LoginIn(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=200)


class UnlockIn(BaseModel):
    password: str = Field(max_length=200)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: NewPassword


class SessionOut(BaseModel):
    username: str
    full_name: str
    role: UserRole
    locked: bool
    seconds_until_lock: int
    must_change_password: bool


def _describe(user: User, seconds_until_lock: int) -> SessionOut:
    return SessionOut(username=user.username, full_name=user.full_name, role=user.role,
                      locked=seconds_until_lock == 0, seconds_until_lock=seconds_until_lock,
                      must_change_password=user.must_change_password)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Db) -> SessionOut:
    username = body.username.strip().lower()
    user = db.scalar(select(User).where(User.username == username))
    if not check_password(db, username, user, body.password, AuditAction.LOGIN):
        raise api_error(401, "BAD_CREDENTIALS", "Wrong username or password.")
    user.last_login_at = func.now()
    start_session(db, user, request, response)
    log_audit_event(db, AuditAction.LOGIN, actor=user, details={"login_key": login_key(username)})
    db.commit()
    return _describe(user, user.inactivity_lock_minutes * 60)


@router.get("/me")
def me(request: Request, db: Db) -> SessionOut:
    """Current session state. Safe to poll: it does NOT reset the inactivity timer."""
    loaded = load_session(db, request)
    return _describe(loaded.user, loaded.seconds_until_lock)


@router.post("/lock", status_code=204)
def lock(request: Request, db: Db) -> None:
    loaded = load_session(db, request)
    if loaded.session.locked_at is None:
        lock_session(db, loaded.session, loaded.user, "MANUAL")


@router.post("/unlock")
def unlock(body: UnlockIn, request: Request, db: Db) -> SessionOut:
    user = load_session(db, request).user
    db.commit()  # release the session row while bcrypt runs
    if not check_password(db, user.username, user, body.password, AuditAction.SCREEN_UNLOCK):
        raise api_error(401, "BAD_CREDENTIALS", "Wrong password.")
    loaded: LoadedSession = load_session(db, request)  # it may have been revoked meanwhile
    loaded.session.locked_at = None
    loaded.session.last_activity_at = func.now()
    log_audit_event(db, AuditAction.SCREEN_UNLOCK, actor=user,
                    details={"login_key": login_key(user.username)})
    db.commit()
    return _describe(user, user.inactivity_lock_minutes * 60)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Db) -> None:
    """Works on a locked session too."""
    loaded = load_session(db, request)
    loaded.session.revoked_at = func.now()
    log_audit_event(db, AuditAction.LOGOUT, actor=loaded.user)
    db.commit()
    response.delete_cookie(COOKIE, path="/")


@router.post("/change-password", status_code=204)
def change_password(body: ChangePasswordIn, current: SessionUser, db: Db) -> None:
    user = db.get_one(User, current.id)
    if not check_password(db, user.username, user, body.current_password, AuditAction.USER_MANAGE):
        raise api_error(401, "BAD_CREDENTIALS", "Wrong current password.")
    if body.new_password == body.current_password:
        raise api_error(422, "SAME_PASSWORD", "Choose a different password.")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    revoke_sessions(db, user.id, except_id=current.session_id)
    log_audit_event(db, AuditAction.USER_MANAGE, actor=user,
                    details={"op": "CHANGE_OWN_PASSWORD", "target_user_id": user.id,
                             "login_key": login_key(user.username)})
    db.commit()
