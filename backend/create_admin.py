"""Create the first Admin account:  python -m backend.create_admin

Works only while no Admin exists. After that, use POST /admin/users.
"""

import getpass
import sys

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.admin.routes import UserCreate
from backend.audit import log_audit_event
from backend.auth.passwords import MIN_LENGTH, hash_password
from backend.db.database import check_database_role, get_engine
from backend.db.models import AuditAction, User, UserRole


def create_first_admin(db: Session, username: str, full_name: str, password: str) -> None:
    if db.scalar(select(User.id).where(User.role == UserRole.ADMIN).limit(1)):
        raise ValueError("An Admin already exists. Ask them to create your account.")
    data = UserCreate(username=username, full_name=full_name, role=UserRole.ADMIN, password=password)
    user = User(username=data.username, full_name=data.full_name, role=data.role,
                password_hash=hash_password(data.password))
    db.add(user)
    db.flush()
    log_audit_event(db, AuditAction.USER_MANAGE, actor=None, actor_name="(setup)",
                    details={"op": "CREATE_FIRST_ADMIN", "target_user_id": user.id})
    db.commit()


def main() -> None:
    check_database_role()
    username = input("Username (lowercase): ").strip()
    full_name = input("Full name: ").strip()
    password = getpass.getpass(f"Password (at least {MIN_LENGTH} characters): ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    try:
        with Session(get_engine()) as db:
            create_first_admin(db, username, full_name, password)
    except ValidationError as error:
        sys.exit("\n".join(f"{e['loc'][0]}: {e['msg']}" for e in error.errors()))
    except ValueError as error:
        sys.exit(str(error))
    print(f"Admin '{username}' created.")


if __name__ == "__main__":
    main()
