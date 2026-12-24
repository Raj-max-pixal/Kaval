"""One error shape for the whole API: {"detail": {"code": ..., "message": ...}}.

The frontend shows its own Tamil/English text based on `code`.
"""

from fastapi import HTTPException


def api_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})
