"""Login, inactivity lock, roles and audit log, on a real database."""

import csv
import io

import psycopg
import pytest
from fastapi.routing import iter_route_contexts
from sqlalchemy import create_engine, make_url
from sqlalchemy.orm import Session

from backend.audit import keyed_hash, log_audit_event
from backend.auth.sessions import COOKIE, require_admin, require_io
from backend.db.database import check_database_role, get_engine
from backend.db.models import AuditAction, AuditOutcome, EvidenceFile, User
from backend.main import app
from backend.tests.conftest import (
    PASSWORD, SUPERUSER_URL, TEMPORARY, TEST_DB, browser, code, login,
)

IO_ROUTES = [("GET", "/cases"), ("POST", "/cases"), ("GET", "/cases/1"), ("GET", "/chat/status"),
             ("POST", "/cases/1/scan"), ("POST", "/cases/1/parse"),
             ("GET", "/fs/browse"), ("POST", "/cases/1/generate"), ("GET", "/cases/1/generate/options"),
             ("GET", "/cases/1/documents"), ("GET", "/cases/1/documents/1/download"), ("GET", "/templates"),
             ("POST", "/templates"), ("PUT", "/templates/1"), ("DELETE", "/templates/1"),
             ("GET", "/graph/cross-case"), ("GET", "/cases/1/timeline"), ("GET", "/cases/1/links"),
             ("GET", "/cases/1/analysis/call-to-cash"), ("POST", "/cases/1/chat"), ("GET", "/cases/1/chat"), ("POST", "/cases/1/links")]
ADMIN_ROUTES = [("GET", "/admin/users"), ("POST", "/admin/users"), ("PATCH", "/admin/users/1"),
                ("POST", "/admin/users/1/reset-password"), ("GET", "/admin/audit"),
                ("GET", "/admin/audit/verify"), ("GET", "/admin/audit/export")]

def go_idle(sql, client, minutes: int, seconds: int = 0) -> None:
    sql("UPDATE user_sessions SET last_activity_at = now() - make_interval(mins => %s, secs => %s) "
        "WHERE user_id = %s", minutes, seconds, client.id)


# --- Login -------------------------------------------------------------------
def test_login_uses_bcrypt_and_hashed_tokens(officer, sql):
    stored = sql("SELECT password_hash FROM users WHERE id = %s", officer.id).fetchone()[0]
    assert stored.startswith("$2b$") and PASSWORD not in stored
    token = officer.cookies[COOKIE]
    assert sql("SELECT count(*) FROM user_sessions WHERE token_hash = %s", token).fetchone()[0] == 0
    response = login(browser(), officer.name.upper(), PASSWORD)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_bad_logins_look_the_same_and_unknown_names_are_not_stored(officer, sql):
    wrong = login(browser(), officer.name, "not-the-password")
    unknown = login(browser(), "my-secret-typed-here", "x")
    assert wrong.json() == unknown.json() and code(wrong) == (401, "BAD_CREDENTIALS")
    assert login(browser(), officer.name, "x" * 100).status_code == 401  # over bcrypt's limit
    assert "my-secret" not in str(sql("SELECT audit_logs::text FROM audit_logs").fetchall())


def test_five_failures_block_even_the_right_password(officer, sql):
    for name in (officer.name, "nobody-here"):
        for _ in range(5):
            assert login(browser(), name, "wrong").status_code == 401
        assert code(login(browser(), name, PASSWORD)) == (429, "TOO_MANY_ATTEMPTS")


def test_no_session_is_401(admin):
    for method, path in IO_ROUTES + ADMIN_ROUTES + [("GET", "/auth/me"), ("POST", "/auth/lock")]:
        assert code(browser().request(method, path)) == (401, "NOT_AUTHENTICATED"), path


# --- Inactivity lock ---------------------------------------------------------
def test_30_minute_lock_blocks_until_password(officer, sql):
    go_idle(sql, officer, 29, 50)
    assert officer.get("/cases").status_code == 200            # still active; resets the timer
    go_idle(sql, officer, 30)
    assert code(officer.get("/cases")) == (423, "SESSION_LOCKED")
    assert code(officer.post("/cases/1/generate")) == (423, "SESSION_LOCKED")  # retrying does not help
    assert officer.get("/auth/me").json()["locked"] is True

    assert code(officer.post("/auth/unlock", json={"password": "wrong"})) == (401, "BAD_CREDENTIALS")
    assert officer.get("/cases").status_code == 423
    unlocked = officer.post("/auth/unlock", json={"password": PASSWORD})
    assert unlocked.status_code == 200 and unlocked.json()["locked"] is False
    assert officer.get("/cases").status_code == 200
    events = sql("SELECT action::text, outcome::text FROM audit_logs WHERE user_id = %s "
                 "AND action IN ('SCREEN_LOCK', 'SCREEN_UNLOCK') ORDER BY id", officer.id).fetchall()
    assert events == [("SCREEN_LOCK", "SUCCESS"), ("SCREEN_UNLOCK", "FAILURE"),
                      ("SCREEN_UNLOCK", "SUCCESS")]


def test_polling_me_does_not_keep_the_session_alive(officer, sql):
    go_idle(sql, officer, 20)
    before = officer.get("/auth/me").json()["seconds_until_lock"]
    assert 590 <= before <= 600
    assert officer.get("/auth/me").json()["seconds_until_lock"] <= before


def test_manual_lock_logout_and_expiry(officer, sql):
    assert officer.post("/auth/lock").status_code == 204
    assert officer.get("/cases").status_code == 423
    token = officer.cookies[COOKIE]
    assert officer.post("/auth/logout").status_code == 204
    officer.cookies.set(COOKIE, token)                          # a copied cookie is useless
    assert officer.get("/cases").status_code == 401
    other = browser()
    login(other, officer.name, PASSWORD)
    sql("UPDATE user_sessions SET expires_at = now() WHERE user_id = %s", officer.id)
    assert other.get("/cases").status_code == 401


# --- Roles -------------------------------------------------------------------
def test_admin_gets_403_on_io_routes(admin, sql):
    for method, path in IO_ROUTES:
        assert code(admin.request(method, path)) == (403, "WRONG_ROLE"), path
    route = sql("SELECT details->>'route' FROM audit_logs WHERE action = 'ACCESS_DENIED' "
                "ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert route == "/cases/{case_id}/links"       # the last one tried, without its ID


def test_io_gets_403_on_admin_routes(officer, sql):
    for method, path in ADMIN_ROUTES:
        assert code(officer.request(method, path, json={})) == (403, "WRONG_ROLE"), path
    routes = {r[0] for r in sql("SELECT details->>'route' FROM audit_logs WHERE user_id = %s "
                                "AND action = 'ACCESS_DENIED'", officer.id).fetchall()}
    assert "/admin/users/{user_id}" in routes and "/admin/users/1" not in routes


def test_every_route_has_a_role_guard():
    """Fails if someone adds an endpoint without require_io or require_admin."""
    public = {"/health", "/openapi.json", "/auth/login", "/auth/me", "/auth/lock", "/auth/unlock",
              "/auth/logout", "/auth/change-password"}

    def guards(dependant):
        for child in dependant.dependencies:
            yield child.call
            yield from guards(child)

    checked = set()
    for route in iter_route_contexts(app.routes):
        checked.add(route.path)
        if route.path not in public:
            assert {require_io, require_admin} & set(guards(route.dependant)), route.path
    # Proves the loop really saw the included routers.
    assert set(app.openapi()["paths"]) <= checked


def test_deactivation_and_reset_end_sessions(admin, officer):
    assert admin.post(f"/admin/users/{officer.id}/reset-password",
                      json={"password": TEMPORARY}).status_code == 204
    assert officer.get("/cases").status_code == 401
    assert login(officer, officer.name, TEMPORARY).json()["must_change_password"] is True
    assert admin.patch(f"/admin/users/{officer.id}", json={"is_active": False}).status_code == 200
    assert officer.get("/auth/me").status_code == 401
    assert login(browser(), officer.name, TEMPORARY).status_code == 401
    assert admin.patch(f"/admin/users/{officer.id}", json={"role": "ADMIN"}).status_code == 422
    me = next(u for u in admin.get("/admin/users").json() if u["username"] == "admin1")
    assert code(admin.patch(f"/admin/users/{me['id']}", json={"is_active": False}))[0] == 409


def test_other_websites_are_rejected(officer):
    evil = officer.post("/auth/lock", headers={"Origin": "http://evil.example"})
    assert code(evil) == (403, "BAD_ORIGIN")
    assert officer.get("/health", headers={"Host": "evil.example"}).status_code == 400
    ok = officer.get("/auth/me", headers={"Origin": "http://localhost:5173"})
    assert ok.headers["access-control-allow-credentials"] == "true"


# --- Audit log ---------------------------------------------------------------
def test_audit_helper_stores_ids_and_hashes_only(officer, sql):
    question = "9000010001 யாருடன் பேசினார்?"
    case_id = sql("INSERT INTO cases (owner_id, crime_number, incident_date, station, district, "
                  "evidence_folder_path, output_folder_path) VALUES (%s, 'CR/1', now(), 's', 'd', "
                  "'/ev/1', '/out/1') RETURNING id", officer.id).fetchone()[0]
    file_id = sql("INSERT INTO evidence_files (case_id, relative_path, file_name, size_bytes, "
                  "sha256_hash, status, file_format, scanned_by) VALUES (%s, 'CDR_9000010001.csv', "
                  "'CDR_9000010001.csv', 1, repeat('a', 64), 'READY', 'CSV', %s) RETURNING id",
                  case_id, officer.id).fetchone()[0]
    with Session(get_engine()) as db:
        actor = db.get_one(User, officer.id)
        row = log_audit_event(db, AuditAction.CHAT_QUERY, actor=actor, query_text=question,
                              source_file=db.get_one(EvidenceFile, file_id), model_version="test-model")
        db.commit()
        row_id = row.id
        for details in ({"question": "x"}, {"reason": "free text here"}):
            with pytest.raises(ValueError):
                log_audit_event(db, AuditAction.CHAT_QUERY, actor=actor, details=details)
    stored = sql("SELECT case_id, source_file_id, source_file_sha256, query_hash, model_version, "
                 "computer_name <> '', audit_logs::text FROM audit_logs WHERE id = %s", row_id).fetchone()
    assert stored[:6] == (case_id, file_id, "a" * 64, keyed_hash(question), "test-model", True)
    assert "9000010001" not in stored[6]


def test_app_refuses_a_role_that_can_tamper(database, monkeypatch):
    url = make_url(SUPERUSER_URL).set(drivername="postgresql+psycopg", database=TEST_DB)
    engine = create_engine(url)
    monkeypatch.setattr("backend.db.database.get_engine", lambda: engine)
    with pytest.raises(RuntimeError, match="Connect as app_user"):
        check_database_role()
    engine.dispose()


def test_export_ends_with_count_and_latest_hash(admin, sql):
    response = admin.get("/admin/audit/export")
    assert response.headers["content-type"].startswith("text/csv")
    table = list(csv.reader(io.StringIO(response.text)))
    split = table.index([])
    header, rows, footer = table[0], table[1:split], dict(table[split + 1:])
    count, latest = sql("SELECT count(*), (array_agg(row_hash::text ORDER BY id DESC))[1] "
                        "FROM audit_logs").fetchone()
    assert int(footer["TOTAL_ROWS"]) == len(rows) == count
    assert footer["LATEST_ROW_HASH"] == rows[-1][header.index("row_hash")] == latest
    assert footer["CHAIN_VALID"] == "true"
    assert rows[-1][header.index("action")] == "AUDIT_EXPORT"  # the export records itself


def test_zz_chain_is_valid_after_everything(admin, sql):
    status = admin.get("/admin/audit/verify").json()
    assert status["is_valid"] is True and status["first_bad_id"] is None
    assert status["rows_checked"] == sql("SELECT count(*) FROM audit_logs").fetchone()[0] > 50
    page = admin.get("/admin/audit", params={"limit": 5, "outcome": "DENIED"}).json()
    assert len(page) == 5 and all(r["outcome"] == AuditOutcome.DENIED for r in page)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sql("DELETE FROM audit_logs")
