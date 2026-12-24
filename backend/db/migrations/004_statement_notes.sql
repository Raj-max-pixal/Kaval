-- 004: where the account details above a bank statement's table were found, so an
-- identity link can cite the exact "Registered Mobile" line.
-- Run once as a PostgreSQL superuser, after 003:
--     psql -U postgres -d kavalan -f backend/db/migrations/004_statement_notes.sql
BEGIN;
SET LOCAL ROLE kavalan_owner;

ALTER TABLE import_summaries
    ADD COLUMN statement_notes jsonb NOT NULL DEFAULT '{}'
        CHECK (jsonb_typeof(statement_notes) = 'object');  -- {"registered_mobile": {"row": 5, "page": null}}

COMMIT;
