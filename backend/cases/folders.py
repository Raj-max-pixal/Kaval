"""GET /fs/browse, and the one check that decides which folders may be opened."""

import os
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel

from backend.audit import log_audit_event
from backend.auth.sessions import IoUser
from backend.config import get_settings
from backend.db.database import Db
from backend.db.models import AuditAction, AuditOutcome
from backend.errors import api_error

router = APIRouter(prefix="/fs", tags=["cases"])


class PathNotAllowed(Exception):
    pass


def _in_roots(path: Path) -> bool:
    return any(path.is_relative_to(root) for root in get_settings().evidence_roots)


def resolve_folder(raw: str) -> Path:
    """Checked twice: as text before touching the disk (so a Windows network path is
    never contacted), then again after following links."""
    if "\0" in raw:
        raise PathNotAllowed
    path = Path(os.path.normpath(raw))
    if not path.is_absolute() or not _in_roots(path):
        raise PathNotAllowed
    real = path.resolve()
    if not _in_roots(real):
        raise PathNotAllowed
    return real


def allowed_folder(raw: str) -> Path:
    """An existing folder inside an approved root, or an API error."""
    try:
        path = resolve_folder(raw)
    except PathNotAllowed:
        raise api_error(403, "PATH_NOT_ALLOWED", "This folder is outside the approved folders.") from None
    if not path.is_dir():
        raise api_error(404, "FOLDER_NOT_FOUND", "This folder does not exist.")
    return path


class FolderOut(BaseModel):
    name: str
    path: str


class BrowseOut(BaseModel):
    path: str | None        # null: this is the list of approved roots
    parent: str | None      # null: go back to the list of roots
    can_link: bool          # may be used as a case folder (a root itself may not)
    folders: list[FolderOut]
    file_count: int


@router.get("/browse")
def browse(user: IoUser, db: Db, path: str | None = None) -> BrowseOut:
    """Folders only. Without `path`, lists the approved roots."""
    roots = get_settings().evidence_roots
    if path is None:
        return BrowseOut(path=None, parent=None, can_link=False, file_count=0, folders=[
            FolderOut(name=r.name or str(r), path=str(r)) for r in roots if r.is_dir()])
    try:
        resolve_folder(path)
    except PathNotAllowed:
        log_audit_event(db, AuditAction.ACCESS_DENIED, actor=user, outcome=AuditOutcome.DENIED,
                        details={"reason": "PATH_NOT_ALLOWED", "route": "/fs/browse"})
        db.commit()
    folder = allowed_folder(path)
    folders, file_count = [], 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if _in_roots(Path(entry.path).resolve()):
                        folders.append(FolderOut(name=entry.name.encode("utf-8", "replace").decode(),
                                                 path=entry.path.encode("utf-8", "replace").decode()))
                else:
                    file_count += 1
    except OSError:
        raise api_error(403, "FOLDER_NOT_READABLE", "Windows or Linux refused to open this folder.") from None
    is_root = folder in roots
    return BrowseOut(path=str(folder), parent=None if is_root else str(folder.parent),
                     can_link=not is_root, file_count=file_count,
                     folders=sorted(folders, key=lambda f: f.name.lower()))
