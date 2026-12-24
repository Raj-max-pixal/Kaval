"""Read-only inventory of an evidence folder.

The only file operation in the whole ingestion package is `open(path, "rb")`, in
read_evidence(). Nothing here writes, renames, deletes or follows links.
"""

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from backend.config import get_settings
from backend.db.models import FileFormat, FileStatus, RecordType
from backend.ingestion.parsers import detect_record_type
from backend.ingestion.tables import ParseFailure, detect_format


@dataclass
class ScannedFile:
    relative_path: str
    file_name: str
    size_bytes: int
    sha256_hash: str
    file_format: FileFormat
    record_type: RecordType
    status: FileStatus
    status_reason: str | None


@dataclass
class ScanResult:
    files: list[ScannedFile] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)  # could not even be hashed


def read_evidence(path: Path) -> tuple[str, int, bytes | None]:
    """(SHA-256, size, bytes). Bytes are None when the file is over the size limit.

    The hash and the parser use the same bytes from a single read, so a file cannot
    change between being hashed and being parsed.
    """
    limit = get_settings().max_file_mb * 1024 * 1024
    digest, size, chunks = hashlib.sha256(), 0, []
    with open(path, "rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
            if size <= limit:
                chunks.append(chunk)
            else:
                chunks.clear()
    return digest.hexdigest(), size, b"".join(chunks) if size <= limit else None


def is_inside(path: Path, folder: Path) -> bool:
    """False for links and shortcuts that lead out of the folder."""
    return path.resolve().is_relative_to(folder)


def scan_file(path: Path, relative_path: str) -> ScannedFile:
    sha256, size, data = read_evidence(path)    # hashed before anything looks inside
    record_type = RecordType.OTHER
    if data is None:
        file_format, status = FileFormat.UNSUPPORTED, FileStatus.UNSUPPORTED
        reason: str | None = f"File is larger than {get_settings().max_file_mb} MB"
    else:
        file_format, status, reason = detect_format(data, path.name)
        if status is FileStatus.READY:
            try:
                record_type = detect_record_type(data, file_format)
            except ParseFailure as error:
                status, reason = FileStatus.UNSUPPORTED, str(error)
            else:
                if record_type is RecordType.OTHER:
                    reason = "Record type not recognised: choose it before parsing"
    return ScannedFile(relative_path, path.name, size, sha256, file_format, record_type, status, reason)


def scan_folder(folder: Path) -> ScanResult:
    result = ScanResult()

    def skip(path: str | Path, reason: str) -> None:
        shown = os.path.relpath(path, folder).encode("utf-8", "replace").decode()
        result.skipped.append({"path": shown, "reason": reason})

    def on_error(error: OSError) -> None:
        skip(error.filename, "Folder cannot be opened")

    for parent, folders, names in os.walk(folder, onerror=on_error, followlinks=False):
        for name in list(folders):
            if not is_inside(Path(parent, name), folder) or os.path.islink(os.path.join(parent, name)):
                folders.remove(name)
                skip(Path(parent, name), "Link to another folder: not followed")
        folders.sort()
        for name in sorted(names):
            path = Path(parent, name)
            relative = path.relative_to(folder).as_posix()
            try:
                relative.encode("utf-8")
            except UnicodeEncodeError:
                skip(path, "File name is not valid text")
                continue
            if path.is_symlink() or not path.is_file() or not is_inside(path, folder):
                skip(path, "Link or special file: not followed")
                continue
            try:
                result.files.append(scan_file(path, relative))
            except OSError:
                skip(path, "File cannot be opened")
    return result
