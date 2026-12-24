"""Database engine and the per-request session."""

from collections.abc import Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from backend.config import get_settings


@lru_cache
def get_engine() -> Engine:
    # hide_parameters: chat text and case data must never reach an error log.
    return create_engine(get_settings().database_url.get_secret_value(), pool_pre_ping=True,
                         hide_parameters=True)


def get_db() -> Iterator[Session]:
    """Endpoints commit explicitly; anything uncommitted is rolled back."""
    with Session(get_engine(), expire_on_commit=False) as db:
        yield db


Db = Annotated[Session, Depends(get_db)]


def check_database_role() -> None:
    """Refuse to start if the app's DB role could tamper with audit_logs."""
    with get_engine().connect() as connection:
        role, unsafe = connection.execute(text("""
            SELECT current_user,
                   r.rolsuper
                   OR pg_has_role(current_user, c.relowner, 'MEMBER')
                   OR has_table_privilege('audit_logs', 'UPDATE, DELETE, TRUNCATE')
              FROM pg_roles r, pg_class c
             WHERE r.rolname = current_user AND c.oid = 'audit_logs'::regclass
        """)).one()
    if unsafe:
        raise RuntimeError(f"Database role '{role}' can modify audit_logs. Connect as app_user.")
