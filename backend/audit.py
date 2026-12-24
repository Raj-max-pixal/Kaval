"""The only way application code writes to audit_logs.

Admin can read the audit log, so it never receives chat text or file names. The
helper takes the real objects and stores only IDs and hashes from them.
"""

import hashlib
import hmac
import re
import socket
import unicodedata
from typing import Protocol

from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.db.models import AuditAction, AuditLog, AuditOutcome, EvidenceFile, UserRole

COMPUTER_NAME = socket.gethostname()

# Counts, flags and codes only. Add a key here only if it can never hold case data.
ALLOWED_DETAILS = {
    "op", "reason", "method", "route", "required_role", "target_user_id", "login_key",
    "rows_read", "rows_imported", "rows_rejected", "files_found", "files_new", "files_skipped", "record_type", "chain_valid", "version", "format",
    "doc_sha256",
}
_SAFE_TEXT = re.compile(r"[\w./{}:-]{1,200}", re.ASCII)


class Actor(Protocol):
    id: int
    username: str
    role: UserRole


def keyed_hash(value: str) -> str:
    """HMAC-SHA-256 with the local secret, as 64 hex characters.

    Text is NFC-normalised first, so the same Tamil sentence always hashes alike.
    """
    key = get_settings().hmac_secret.get_secret_value().encode()
    return hmac.new(key, unicodedata.normalize("NFC", value).encode(), hashlib.sha256).hexdigest()


def log_audit_event(
    db: Session,
    action: AuditAction,
    *,
    actor: Actor | None,
    actor_name: str = "(unknown)",
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
    case_id: int | None = None,
    source_file: EvidenceFile | None = None,
    document_id: int | None = None,
    query_text: str | None = None,
    model_version: str | None = None,
    details: dict[str, int | bool | str] | None = None,
) -> AuditLog:
    """Add one audit row in the caller's transaction. The caller must commit.

    Sharing the transaction means an action and its audit row are saved together
    or not at all. The insert locks the hash chain until commit, so call this
    last and commit straight after (never hold it open during an LLM call).
    """
    details = details or {}
    for name, value in details.items():
        if name not in ALLOWED_DETAILS:
            raise ValueError(f"audit detail '{name}' is not allowed")
        if isinstance(value, str) and not _SAFE_TEXT.fullmatch(value):
            raise ValueError(f"audit detail '{name}' must be a short code, not free text")
    if source_file is not None:
        if case_id not in (None, source_file.case_id):
            raise ValueError("source_file belongs to a different case")
        case_id = source_file.case_id

    row = AuditLog(
        user_id=actor.id if actor else None,
        username=actor.username if actor else actor_name,
        user_role=actor.role if actor else None,
        computer_name=COMPUTER_NAME,
        action=action,
        outcome=outcome,
        case_id=case_id,
        source_file_id=source_file.id if source_file else None,
        source_file_sha256=source_file.sha256_hash if source_file else None,
        document_id=document_id,
        query_hash=keyed_hash(query_text) if query_text is not None else None,
        model_version=model_version,
        details=details,
    )
    db.add(row)
    db.flush()
    return row
