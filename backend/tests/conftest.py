"""Tests run on a throwaway database, kavalan_test, on your local PostgreSQL.

They connect as app_user with the password in KAVALAN_DATABASE_URL (.env). A
superuser connection is needed only to create the database:

    KAVALAN_TEST_SUPERUSER_URL=postgresql://postgres:<password>@localhost:5432/postgres
"""

import hashlib
import itertools
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import make_url

DB_DIR = Path(__file__).resolve().parents[1] / "db"
TEST_DB = "kavalan_test"
SUPERUSER_URL = os.environ.get("KAVALAN_TEST_SUPERUSER_URL",
                               "postgresql://postgres@localhost:5432/postgres")

# Must happen before the app is imported: main.py reads the settings.
os.environ.setdefault("KAVALAN_HMAC_SECRET", secrets.token_hex(32))
os.environ["KAVALAN_BCRYPT_ROUNDS"] = "4"
DEMO = Path(__file__).resolve().parents[2] / "evidence_demo"
SCRATCH = Path(tempfile.mkdtemp(prefix="kavalan_test_")).resolve()
EVIDENCE, OUTPUT = SCRATCH / "evidence", SCRATCH / "output"
EVIDENCE.mkdir()
os.environ["KAVALAN_EVIDENCE_ROOTS"] = json.dumps([DEMO.as_posix(), EVIDENCE.as_posix()])
os.environ["KAVALAN_OUTPUT_ROOT"] = str(OUTPUT)
from backend.config import get_settings  # noqa: E402

_url = make_url(get_settings().database_url.get_secret_value()).set(database=TEST_DB)
os.environ["KAVALAN_DATABASE_URL"] = _url.render_as_string(hide_password=False)
get_settings.cache_clear()


def superuser(database: str = TEST_DB) -> psycopg.Connection:
    return psycopg.connect(SUPERUSER_URL, dbname=database, autocommit=True)


@pytest.fixture(scope="session")
def database():
    with superuser("postgres") as connection:
        connection.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        connection.execute(f"CREATE DATABASE {TEST_DB}")
    with superuser() as connection:
        for script in [DB_DIR / "schema.sql", *sorted((DB_DIR / "migrations").glob("*.sql"))]:
            connection.execute(script.read_text(encoding="utf-8"))
    yield
    get_engine().dispose()
    with superuser("postgres") as connection:
        connection.execute(f"DROP DATABASE {TEST_DB} WITH (FORCE)")
    shutil.rmtree(SCRATCH, ignore_errors=True)


@pytest.fixture
def sql(database):
    """Run a query as the superuser, to look behind the app or move time."""
    with superuser() as connection:
        yield lambda query, *args: connection.execute(query, args)


# --- Signed-in clients -------------------------------------------------------
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.create_admin import create_first_admin  # noqa: E402
from backend.db.database import get_engine  # noqa: E402
from backend.main import app  # noqa: E402

TEMPORARY, PASSWORD, ADMIN_PASSWORD = "temporary-pass-1", "officer-pass-22", "admin-password-1"
_number = itertools.count(1)


def browser() -> TestClient:
    return TestClient(app, base_url="http://localhost")


def login(client: TestClient, username: str, password: str):
    return client.post("/auth/login", json={"username": username, "password": password})


def code(response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


@pytest.fixture(scope="session")
def admin(database):
    with Session(get_engine()) as db:
        create_first_admin(db, "admin1", "Test Admin", ADMIN_PASSWORD)
        with pytest.raises(ValueError, match="already exists"):
            create_first_admin(db, "admin2", "Second", ADMIN_PASSWORD)
    with TestClient(app, base_url="http://localhost") as client:  # runs the startup role check
        assert login(client, "admin1", ADMIN_PASSWORD).status_code == 200
        yield client


def new_officer(admin) -> TestClient:
    """A new IO who has already replaced the temporary password."""
    name = f"officer{next(_number)}"
    created = admin.post("/admin/users", json={"username": name, "full_name": "Test IO",
                                               "role": "IO", "password": TEMPORARY})
    assert created.status_code == 201
    client = browser()
    assert login(client, name, TEMPORARY).json()["must_change_password"] is True
    assert code(client.get("/cases")) == (403, "PASSWORD_CHANGE_REQUIRED")
    changed = client.post("/auth/change-password",
                          json={"current_password": TEMPORARY, "new_password": PASSWORD})
    assert changed.status_code == 204
    client.name, client.id = name, created.json()["id"]
    return client


@pytest.fixture
def officer(admin):
    return new_officer(admin)


# --- Demo evidence -----------------------------------------------------------
def snapshot(folder):
    """Names, sizes, modification times and content of everything in a folder."""
    return {str(p.relative_to(folder)): (p.stat().st_size, p.stat().st_mtime_ns,
                                         hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.rglob("*") if p.is_file()}


@pytest.fixture(scope="session")
def key():
    path = DEMO / "answer_key.json"
    if not path.exists():
        pytest.fail("evidence_demo is missing. Run: python backend/data_gen.py")
    return json.loads(path.read_text(encoding="utf-8"))


def _import_case(officer, expected, folder):
    """Create the case, scan it, check nothing was parsed, then parse every READY file."""
    before = snapshot(folder)
    case = officer.post("/cases", json={
        **{k: expected[k] for k in ("crime_number", "incident_date", "station", "district", "description")},
        "evidence_folder_path": str(folder)}).json()
    url = f"/cases/{case['id']}"
    scanned = officer.post(url + "/scan").json()
    assert all(not officer.get(f"{url}/files/{f['id']}/imports").json() for f in scanned["files"])
    assert officer.get(url).json()["files_parsed"] == 0

    ready = [f["id"] for f in scanned["files"] if f["can_parse"]]
    results = officer.post(url + "/parse", json={"file_ids": ready, "confirmed": True}).json()
    assert snapshot(folder) == before, "the evidence folder was changed"
    return {"case_id": case["id"], "officer": officer, "url": url, "expected": expected,
            "files": {f["file_name"]: f for f in scanned["files"]},
            "results": {r["file_name"]: r for r in results}}


@pytest.fixture(scope="session")
def demo(key, admin):
    """Both demo cases, imported by one officer. Tests must not change them."""
    officer = new_officer(admin)
    return {name: _import_case(officer, expected, DEMO / name) for name, expected in key["cases"].items()}
