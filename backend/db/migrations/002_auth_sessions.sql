-- 002: server-side sessions for login and the inactivity lock.
-- Run once as a PostgreSQL superuser, after schema.sql:
--     psql -U postgres -d kavalan -f backend/db/migrations/002_auth_sessions.sql
BEGIN;

GRANT CREATE ON SCHEMA public TO kavalan_owner;
SET LOCAL ROLE kavalan_owner;

ALTER TYPE audit_action ADD VALUE 'SCREEN_UNLOCK' AFTER 'SCREEN_LOCK';

-- True after an Admin sets a password, so the Admin never keeps a working one.
ALTER TABLE users ADD COLUMN must_change_password boolean NOT NULL DEFAULT false;

CREATE TABLE user_sessions (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          bigint      NOT NULL REFERENCES users(id),
    token_hash       sha256_hex  NOT NULL UNIQUE,   -- the token itself is never stored
    computer_name    text        NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    last_activity_at timestamptz NOT NULL DEFAULT now(),
    expires_at       timestamptz NOT NULL,
    locked_at        timestamptz,                   -- set: password needed to continue
    revoked_at       timestamptz                    -- set: logged out for good
);
CREATE INDEX ix_sessions_user ON user_sessions (user_id) WHERE revoked_at IS NULL;

GRANT SELECT, INSERT ON user_sessions TO app_user;
GRANT UPDATE (last_activity_at, locked_at, revoked_at) ON user_sessions TO app_user;
GRANT UPDATE (must_change_password) ON users TO app_user;

RESET ROLE;
REVOKE CREATE ON SCHEMA public FROM kavalan_owner;

COMMIT;
