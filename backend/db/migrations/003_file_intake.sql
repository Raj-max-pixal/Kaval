-- 003: file format and presence, recorded by the folder scanner.
-- Run once as a PostgreSQL superuser, after 002:
--     psql -U postgres -d kavalan -f backend/db/migrations/003_file_intake.sql
BEGIN;

GRANT CREATE ON SCHEMA public TO kavalan_owner;
SET LOCAL ROLE kavalan_owner;

CREATE TYPE file_format AS ENUM ('CSV', 'TEXT', 'XLSX', 'XLS', 'NATIVE_PDF', 'SCANNED_PDF',
                                 'IMAGE', 'EMPTY', 'UNSUPPORTED');

ALTER TABLE evidence_files
    ADD COLUMN file_format file_format NOT NULL,
    -- False when the latest scan no longer found these exact bytes at this path.
    ADD COLUMN is_present  boolean     NOT NULL DEFAULT true;

GRANT UPDATE (is_present) ON evidence_files TO app_user;

RESET ROLE;
REVOKE CREATE ON SCHEMA public FROM kavalan_owner;

COMMIT;
