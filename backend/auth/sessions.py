"""Server-side sessions, the inactivity lock, and the role guards.

Every protected endpoint uses exactly one of these dependencies:
    require_io      case work (chat, parse, generate, cases)
    require_admin   user management and audit log
    require_user    either role
"""

import hashlib
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from backend.audit import COMPUTER_NAME, log_audit_event
from backend.config import get_settings
from backend.db.database import Db
from backend.db.models import AuditAction, AuditOutcome, User, UserRole, UserSession
from backend.errors import api_error

COOKIE = "kavalan_session"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, user: User, request: Request, response: Response) -> None:
    """Create a session and its cookie. Any session this browser had is ended."""
    if old := request.cookies.get(COOKIE):
        db.execute(update(UserSession)
                   .where(UserSession.token_hash == _hash(old), UserSession.revoked_at.is_(None))
                   .values(revoked_at=func.now()))
    settings, token = get_settings(), secrets.token_urlsafe(32)
    db.add(UserSession(
        user_id=user.id, token_hash=_hash(token), computer_name=COMPUTER_NAME,
        expires_at=func.now() + text("make_interval(hours => :hours)").bindparams(
            hours=settings.session_hours)))
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                        secure=settings.cookie_secure, path="/")


def revoke_sessions(db: Session, user_id: int, except_id: int | None = None) -> None:
    query = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    if except_id is not None:
        query = query.where(UserSession.id != except_id)
    db.execute(query.values(revoked_at=func.now()))


@dataclass
class LoadedSession:
    session: UserSession
    user: User
    seconds_until_lock: int  # 0 when locked


def load_session(db: Session, request: Request) -> LoadedSession:
    """Find the caller's session and lock it if it has been idle too long.

    Uses the database clock. Does not count as activity and does not commit
    unless it applies the lock.
    """
    idle = func.extract("epoch", func.now() - UserSession.last_activity_at)
    row = None
    if token := request.cookies.get(COOKIE):
        row = db.execute(
            select(UserSession, User, idle)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.token_hash == _hash(token), UserSession.revoked_at.is_(None),
                   UserSession.expires_at > func.now(), User.is_active)
            .with_for_update(of=UserSession)
        ).one_or_none()
    if row is None:
        raise api_error(401, "NOT_AUTHENTICATED", "Please log in.")

    session, user, idle_seconds = row
    remaining = user.inactivity_lock_minutes * 60 - int(idle_seconds)
    if session.locked_at is None and remaining <= 0:
        lock_session(db, session, user, "INACTIVITY")
    return LoadedSession(session, user, 0 if session.locked_at else remaining)


def lock_session(db: Session, session: UserSession, user: User, reason: str) -> None:
    session.locked_at = func.now()
    log_audit_event(db, AuditAction.SCREEN_LOCK, actor=user, details={"reason": reason})
    db.commit()
    db.refresh(session)


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    role: UserRole
    session_id: int


def require_session(request: Request, db: Db) -> CurrentUser:
    """A valid, unlocked session. Counts as activity. Role is not checked."""
    loaded = load_session(db, request)
    if loaded.session.locked_at is not None:
        raise api_error(423, "SESSION_LOCKED", "Locked after inactivity. Enter your password.")
    loaded.session.last_activity_at = func.now()
    db.commit()
    user = loaded.user
    request.state.must_change_password = user.must_change_password
    return CurrentUser(user.id, user.username, user.role, loaded.session.id)


SessionUser = Annotated[CurrentUser, Depends(require_session)]


def require_user(request: Request, user: SessionUser) -> CurrentUser:
    if request.state.must_change_password:
        raise api_error(403, "PASSWORD_CHANGE_REQUIRED", "Set your own password first.")
    return user


def _check_role(request: Request, db: Session, user: CurrentUser, role: UserRole) -> CurrentUser:
    if user.role is not role:
        # The route template, not the real URL, which could contain case data.
        log_audit_event(db, AuditAction.ACCESS_DENIED, actor=user, outcome=AuditOutcome.DENIED,
                        details={"method": request.method, "route": request.scope["route"].path,
                                 "required_role": role.value})
        db.commit()
        raise api_error(403, "WRONG_ROLE", f"This action is only for the {role.value} role.")
    return user


def require_io(request: Request, db: Db,
               user: Annotated[CurrentUser, Depends(require_user)]) -> CurrentUser:
    return _check_role(request, db, user, UserRole.IO)


def require_admin(request: Request, db: Db,
                  user: Annotated[CurrentUser, Depends(require_user)]) -> CurrentUser:
    return _check_role(request, db, user, UserRole.ADMIN)


IoUser = Annotated[CurrentUser, Depends(require_io)]
AdminUser = Annotated[CurrentUser, Depends(require_admin)]
