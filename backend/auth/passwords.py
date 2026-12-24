"""bcrypt hashing and password checks with a failed-attempt limit."""

from functools import lru_cache

import bcrypt
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from backend.audit import keyed_hash, log_audit_event
from backend.config import get_settings
from backend.db.models import AuditAction, AuditLog, AuditOutcome, User
from backend.errors import api_error

MIN_LENGTH = 12
MAX_BYTES = 72  # bcrypt ignores or rejects anything longer


def hash_password(password: str) -> str:
    rounds = get_settings().bcrypt_rounds
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    raw = password.encode()
    return len(raw) <= MAX_BYTES and bcrypt.checkpw(raw, password_hash.encode())


@lru_cache
def _dummy_hash() -> str:
    return hash_password("no such user")


def login_key(username: str) -> str:
    return keyed_hash("login:" + username)


def check_password(db: Session, username: str, user: User | None, password: str,
                   action: AuditAction) -> bool:
    """Check a password; audit and commit every failure. Raises 429 when over the limit.

    Unknown usernames take the same time and hit the same limit as real ones. They
    are not written to the audit log, because people sometimes type their password
    into the username box.
    """
    settings, key = get_settings(), login_key(username)
    # One attempt at a time per username, so parallel guesses cannot beat the limit.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))

    window = text("make_interval(mins => :minutes)").bindparams(
        minutes=settings.failed_login_window_minutes)
    attempts = (AuditLog.occurred_at > func.now() - window,
                AuditLog.details["login_key"].astext == key)
    last_success = (select(func.coalesce(func.max(AuditLog.id), 0))
                    .where(*attempts, AuditLog.outcome == AuditOutcome.SUCCESS).scalar_subquery())
    failures = db.scalar(select(func.count()).select_from(AuditLog).where(
        *attempts, AuditLog.outcome == AuditOutcome.FAILURE, AuditLog.id > last_success))

    if failures >= settings.max_failed_logins:
        log_audit_event(db, action, actor=user, outcome=AuditOutcome.DENIED,
                        details={"reason": "TOO_MANY_ATTEMPTS"})
        db.commit()
        raise api_error(429, "TOO_MANY_ATTEMPTS",
                        f"Too many failed attempts. Try again in "
                        f"{settings.failed_login_window_minutes} minutes.")

    correct = verify_password(password, user.password_hash if user else _dummy_hash())
    if user and user.is_active and correct:
        return True
    log_audit_event(db, action, actor=user, outcome=AuditOutcome.FAILURE,
                    details={"login_key": key, "reason": "BAD_CREDENTIALS"})
    db.commit()
    return False
