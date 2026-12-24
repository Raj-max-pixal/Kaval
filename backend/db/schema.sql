-- =============================================================================
-- Kavalan CoWork: PostgreSQL schema (source of truth; models.py mirrors it)
--
-- WHO RUNS WHAT
--   1. A PostgreSQL superuser runs THIS FILE once, on a new empty database:
--          createdb -U postgres kavalan
--          psql -U postgres -d kavalan -f backend/db/schema.sql
--   2. The superuser sets the app password (never stored in this file):
--          psql -U postgres -d kavalan -c "\password app_user"
--   3. FastAPI ALWAYS connects as the non-owner role:
--          postgresql+psycopg://app_user:<password>@localhost:5432/kavalan
--      Never put the postgres or kavalan_owner role in the app's config.
--
-- Everything runs in one transaction: if any statement fails, nothing is kept.
-- =============================================================================
BEGIN;

-- ---------------------------------------------------------------------------
-- 1. Roles
--    kavalan_owner : owns every object, cannot log in.
--    app_user      : what FastAPI uses. Owns nothing, so it cannot ALTER, DROP
--                    or disable a trigger.
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kavalan_owner') THEN
        CREATE ROLE kavalan_owner;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
        CREATE ROLE app_user;
    END IF;
END $$;

ALTER ROLE kavalan_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER ROLE app_user      LOGIN   NOSUPERUSER NOCREATEDB NOCREATEROLE;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO kavalan_owner;
GRANT USAGE ON SCHEMA public TO app_user;

-- From here on, objects are created by (and belong to) kavalan_owner.
SET LOCAL ROLE kavalan_owner;

-- ---------------------------------------------------------------------------
-- 2. Types
-- ---------------------------------------------------------------------------
CREATE TYPE user_role       AS ENUM ('IO', 'ADMIN');
CREATE TYPE case_status     AS ENUM ('OPEN', 'CLOSED');
CREATE TYPE record_type     AS ENUM ('CDR', 'IPDR', 'CAF', 'BANK_STATEMENT', 'OTHER');
CREATE TYPE file_status     AS ENUM ('READY', 'NEEDS_OCR', 'UNSUPPORTED', 'PARSED', 'FAILED');
CREATE TYPE call_type       AS ENUM ('VOICE_IN', 'VOICE_OUT', 'SMS_IN', 'SMS_OUT', 'CALL_FORWARD', 'OTHER');
CREATE TYPE txn_direction   AS ENUM ('CREDIT', 'DEBIT');
CREATE TYPE link_source     AS ENUM ('CAF_KYC', 'UPI_MATCH', 'IO_CONFIRMED');
CREATE TYPE chat_role       AS ENUM ('USER', 'ASSISTANT');
CREATE TYPE chat_language   AS ENUM ('TA', 'EN', 'TANGLISH');
CREATE TYPE document_type   AS ENUM ('REPORT', 'TELECOM_LETTER', 'BANK_LETTER', 'EMAIL_DRAFT');
CREATE TYPE document_format AS ENUM ('PDF', 'DOCX', 'TXT');
CREATE TYPE audit_outcome   AS ENUM ('SUCCESS', 'DENIED', 'FAILURE');
CREATE TYPE audit_action    AS ENUM (
    'LOGIN', 'LOGOUT', 'SCREEN_LOCK', 'USER_MANAGE', 'ACCESS_DENIED',
    'CASE_CREATE', 'CASE_ACCESS', 'CASE_UPDATE', 'FOLDER_SCAN', 'PARSE',
    'LINK_CREATE', 'LINK_REJECT', 'CHAT_QUERY', 'DOC_GENERATE', 'EXPORT',
    'AUDIT_VIEW', 'AUDIT_EXPORT', 'ANONYMIZE'
);

-- Lowercase hex SHA-256, exactly as Python's hashlib .hexdigest() returns it.
CREATE DOMAIN sha256_hex AS text CHECK (VALUE ~ '^[0-9a-f]{64}$');

-- Makes Windows and POSIX paths comparable: 'C:\Cases\A\' -> 'c:/cases/a/'
CREATE FUNCTION path_key(p text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT
SET search_path = pg_catalog
AS $$ SELECT rtrim(replace(lower(p), '\', '/'), '/') || '/' $$;

-- ---------------------------------------------------------------------------
-- 3. Users and cases
-- ---------------------------------------------------------------------------
-- Users are deactivated, never deleted, so audit history keeps its subject.
CREATE TABLE users (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username                text        NOT NULL UNIQUE
                                        CHECK (username = lower(username) AND username ~ '^\S{3,64}$'),
    full_name               text        NOT NULL,
    role                    user_role   NOT NULL,
    password_hash           text        NOT NULL
                                        CHECK (password_hash ~ '^\$2[aby]\$\d{2}\$.{53}$'),  -- bcrypt only
    inactivity_lock_minutes integer     NOT NULL DEFAULT 30
                                        CHECK (inactivity_lock_minutes BETWEEN 1 AND 30),
    is_active               boolean     NOT NULL DEFAULT true,
    created_at              timestamptz NOT NULL DEFAULT now(),
    last_login_at           timestamptz
);

-- FastAPI must check that evidence_folder_path is under an approved root.
CREATE TABLE cases (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id             bigint      NOT NULL REFERENCES users(id),
    crime_number         text        NOT NULL,
    incident_date        date        NOT NULL,
    station              text        NOT NULL,
    district             text        NOT NULL,
    description          text        NOT NULL DEFAULT '',
    evidence_folder_path text        NOT NULL,
    output_folder_path   text        NOT NULL,
    status               case_status NOT NULL DEFAULT 'OPEN',
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (crime_number, station, district),
    -- Neither folder may be the same as, or sit inside, the other.
    CONSTRAINT ck_cases_folders_separate CHECK (
        NOT starts_with(path_key(output_folder_path), path_key(evidence_folder_path))
        AND NOT starts_with(path_key(evidence_folder_path), path_key(output_folder_path))
    )
);
CREATE INDEX ix_cases_owner ON cases (owner_id);
CREATE UNIQUE INDEX uq_cases_output_folder ON cases (path_key(output_folder_path));

-- ---------------------------------------------------------------------------
-- 4. Evidence intake
-- ---------------------------------------------------------------------------
-- A file whose bytes change gets a NEW row; the earlier hash is never replaced.
CREATE TABLE evidence_files (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id         bigint      NOT NULL REFERENCES cases(id),
    relative_path   text        NOT NULL,              -- relative to the evidence folder
    file_name       text        NOT NULL,
    size_bytes      bigint      NOT NULL CHECK (size_bytes >= 0),
    sha256_hash     sha256_hex  NOT NULL,              -- raw bytes, hashed BEFORE any parsing
    record_type     record_type NOT NULL DEFAULT 'OTHER',
    status          file_status NOT NULL,
    status_reason   text,                              -- e.g. 'Scanned PDF, no text layer'
    scanned_by      bigint      NOT NULL REFERENCES users(id),
    scanned_at      timestamptz NOT NULL DEFAULT now(),
    confirmed_by    bigint      REFERENCES users(id),  -- the IO who approved parsing
    confirmed_at    timestamptz,
    UNIQUE (case_id, relative_path, sha256_hash),
    UNIQUE (id, case_id),                              -- target of the composite FKs below
    CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL)),
    CONSTRAINT ck_files_parse_needs_confirmation
        CHECK (status <> 'PARSED' OR confirmed_by IS NOT NULL)
);
CREATE INDEX ix_files_sha256 ON evidence_files (sha256_hash);

-- Once evidence has been scanned, a case cannot be pointed at another folder.
CREATE FUNCTION lock_case_evidence_folder() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF NEW.evidence_folder_path IS DISTINCT FROM OLD.evidence_folder_path
       AND EXISTS (SELECT 1 FROM public.evidence_files WHERE case_id = OLD.id) THEN
        RAISE EXCEPTION 'case % already has scanned evidence; its folder cannot be changed', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_cases_lock_folder BEFORE UPDATE ON cases
    FOR EACH ROW EXECUTE FUNCTION lock_case_evidence_folder();

-- One row per parse attempt, so a retry keeps the earlier result.
CREATE TABLE import_summaries (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id        bigint      NOT NULL,
    file_id        bigint      NOT NULL,
    attempt        integer     NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    rows_read      integer     NOT NULL CHECK (rows_read >= 0),
    rows_imported  integer     NOT NULL CHECK (rows_imported >= 0),
    rows_rejected  integer     NOT NULL CHECK (rows_rejected >= 0),
    rejections     jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(rejections) = 'array'), -- [{"row": 17, "reason": "..."}]
    warnings       jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(warnings) = 'array'),
    parser_version text        NOT NULL,
    imported_by    bigint      NOT NULL REFERENCES users(id),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (file_id, attempt),
    CHECK (rows_read = rows_imported + rows_rejected),
    FOREIGN KEY (file_id, case_id) REFERENCES evidence_files (id, case_id)
);

-- ---------------------------------------------------------------------------
-- 5. Parsed records
--
-- Every table carries case_id + file_id + source_row for citations. The
-- composite FK makes it impossible to cite a file from a different case.
--
-- Rules for the parsers:
--   * source_row  = 1-based row in the original file, counting the header, so it
--                   matches what the officer sees in Excel. For PDFs, a running
--                   record number across the file, with source_page also set.
--   * raw_row     = original cell values, for showing the cited row. Mask Aadhaar
--                   numbers to the last 4 digits before storing.
--   * phones      = digits only; Indian numbers as 10 digits, without 91 or 0.
--                   SMS sender IDs such as 'AD-HDFCBK' are kept as they are.
--   * timestamps  = attach Asia/Kolkata when the source has no zone. Night-call
--                   queries must use: started_at AT TIME ZONE 'Asia/Kolkata'
-- ---------------------------------------------------------------------------
CREATE TABLE cdr_records (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id          bigint      NOT NULL,
    file_id          bigint      NOT NULL,
    source_row       integer     NOT NULL CHECK (source_row >= 1),
    source_page      integer     CHECK (source_page >= 1),
    raw_row          jsonb       NOT NULL,
    msisdn           text        NOT NULL,     -- the number this CDR was issued for
    counterparty     text        NOT NULL,     -- the other party
    call_type        call_type   NOT NULL,
    started_at       timestamptz NOT NULL,
    duration_seconds integer     NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
    forwarded_to     text,
    imei             text,
    imsi             text,
    first_cell_id    text,
    last_cell_id     text,
    cell_address     text,
    roaming_circle   text,
    UNIQUE (file_id, source_row),
    FOREIGN KEY (file_id, case_id) REFERENCES evidence_files (id, case_id)
);
CREATE INDEX ix_cdr_case_time    ON cdr_records (case_id, started_at);
CREATE INDEX ix_cdr_msisdn       ON cdr_records (msisdn, case_id);
CREATE INDEX ix_cdr_counterparty ON cdr_records (counterparty, case_id);
CREATE INDEX ix_cdr_imei         ON cdr_records (imei, case_id) WHERE imei IS NOT NULL;

CREATE TABLE ipdr_records (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id          bigint      NOT NULL,
    file_id          bigint      NOT NULL,
    source_row       integer     NOT NULL CHECK (source_row >= 1),
    source_page      integer     CHECK (source_page >= 1),
    raw_row          jsonb       NOT NULL,
    msisdn           text        NOT NULL,
    started_at       timestamptz NOT NULL,
    ended_at         timestamptz CHECK (ended_at >= started_at),
    private_ip       inet,
    public_ip        inet,                     -- often shared (CGNAT): match with port + time
    public_port      integer     CHECK (public_port BETWEEN 0 AND 65535),
    destination_ip   inet,
    destination_port integer     CHECK (destination_port BETWEEN 0 AND 65535),
    bytes_up         bigint      CHECK (bytes_up >= 0),
    bytes_down       bigint      CHECK (bytes_down >= 0),
    imei             text,
    imsi             text,
    cell_id          text,
    UNIQUE (file_id, source_row),
    FOREIGN KEY (file_id, case_id) REFERENCES evidence_files (id, case_id)
);
CREATE INDEX ix_ipdr_case_time      ON ipdr_records (case_id, started_at);
CREATE INDEX ix_ipdr_msisdn         ON ipdr_records (msisdn, case_id);
CREATE INDEX ix_ipdr_public_ip      ON ipdr_records (public_ip, case_id) WHERE public_ip IS NOT NULL;
CREATE INDEX ix_ipdr_destination_ip ON ipdr_records (destination_ip, case_id) WHERE destination_ip IS NOT NULL;
CREATE INDEX ix_ipdr_imei           ON ipdr_records (imei, case_id) WHERE imei IS NOT NULL;

CREATE TABLE caf_records (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id          bigint      NOT NULL,
    file_id          bigint      NOT NULL,
    source_row       integer     NOT NULL CHECK (source_row >= 1),
    source_page      integer     CHECK (source_page >= 1),
    raw_row          jsonb       NOT NULL,
    msisdn           text        NOT NULL,
    subscriber_name  text        NOT NULL,
    guardian_name    text,
    date_of_birth    date,
    address          text,
    alternate_number text,
    email            text,
    id_proof_type    text,
    id_proof_last4   text        CHECK (length(id_proof_last4) <= 4),
    operator         text,
    activated_on     date,
    imsi             text,
    iccid            text,
    point_of_sale    text,
    UNIQUE (file_id, source_row),
    FOREIGN KEY (file_id, case_id) REFERENCES evidence_files (id, case_id)
);
CREATE INDEX ix_caf_case      ON caf_records (case_id);
CREATE INDEX ix_caf_msisdn    ON caf_records (msisdn, case_id);
CREATE INDEX ix_caf_alternate ON caf_records (alternate_number, case_id) WHERE alternate_number IS NOT NULL;

CREATE TABLE bank_transactions (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id              bigint        NOT NULL,
    file_id              bigint        NOT NULL,
    source_row           integer       NOT NULL CHECK (source_row >= 1),
    source_page          integer       CHECK (source_page >= 1),
    raw_row              jsonb         NOT NULL,
    account_number       text          NOT NULL,
    account_holder       text,
    registered_mobile    text,                  -- KYC mobile from the statement header
    bank_name            text,
    ifsc                 text,
    txn_at               timestamptz   NOT NULL,
    -- Many statements print only a date. When false, txn_at is midnight IST and
    -- the row must NOT be used for minute-level Call-to-Cash matching.
    has_time             boolean       NOT NULL,
    direction            txn_direction NOT NULL,
    amount               numeric(15,2) NOT NULL CHECK (amount > 0),
    balance              numeric(15,2),
    channel              text,                  -- UPI, IMPS, NEFT, RTGS, ATM, ...
    reference_no         text,                  -- UTR / RRN
    narration            text,
    counterparty_name    text,
    counterparty_account text,
    counterparty_ifsc    text,
    counterparty_upi     text,
    UNIQUE (file_id, source_row),
    FOREIGN KEY (file_id, case_id) REFERENCES evidence_files (id, case_id)
);
CREATE INDEX ix_bank_case_time    ON bank_transactions (case_id, txn_at);
CREATE INDEX ix_bank_account      ON bank_transactions (account_number, case_id);
CREATE INDEX ix_bank_cp_account   ON bank_transactions (counterparty_account, case_id) WHERE counterparty_account IS NOT NULL;
CREATE INDEX ix_bank_cp_upi       ON bank_transactions (counterparty_upi, case_id) WHERE counterparty_upi IS NOT NULL;
CREATE INDEX ix_bank_reference_no ON bank_transactions (reference_no) WHERE reference_no IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 6. Identity links
--    Call-to-Cash joins calls to transactions THROUGH this table, never on
--    timestamps alone. An IO confirming a machine-made link adds a second,
--    IO_CONFIRMED row, so the original basis for the link is preserved.
-- ---------------------------------------------------------------------------
CREATE TABLE phone_account_links (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id      bigint       NOT NULL REFERENCES cases(id),
    phone_number text         NOT NULL CHECK (phone_number ~ '^\d{10,15}$'),
    bank_account text,
    upi_id       text         CHECK (upi_id = lower(upi_id)),
    link_source  link_source  NOT NULL,
    confidence   numeric(3,2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    citations    jsonb        NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(citations) = 'array'), -- [{"file_id": 3, "row": 12}]
    confirmed_by bigint       REFERENCES users(id),
    notes        text,
    is_rejected  boolean      NOT NULL DEFAULT false,   -- IO dismissed this link
    created_at   timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT ck_links_has_target CHECK (num_nonnulls(bank_account, upi_id) >= 1),
    CONSTRAINT ck_links_has_basis CHECK (
        CASE WHEN link_source = 'IO_CONFIRMED' THEN confirmed_by IS NOT NULL
             ELSE confirmed_by IS NULL AND citations <> '[]'::jsonb END
    )
);
CREATE UNIQUE INDEX uq_links ON phone_account_links
    (case_id, phone_number, coalesce(bank_account, ''), coalesce(upi_id, ''), link_source);
CREATE INDEX ix_links_account ON phone_account_links (bank_account, case_id) WHERE bank_account IS NOT NULL;
CREATE INDEX ix_links_upi     ON phone_account_links (upi_id, case_id) WHERE upi_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 7. Chat and generated documents (append-only for app_user, see grants)
-- ---------------------------------------------------------------------------
-- Raw chat text lives ONLY here. Every read must filter by case_id and be
-- limited to the case owner; no Admin endpoint may query this table.
CREATE TABLE chat_messages (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id       bigint        NOT NULL REFERENCES cases(id),
    user_id       bigint        NOT NULL REFERENCES users(id),
    role          chat_role     NOT NULL,
    language      chat_language,
    content       text          NOT NULL,
    citations     jsonb         NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(citations) = 'array'), -- [{"case_id": 1, "file_id": 3, "row": 12, "page": null}]
    tool_calls    jsonb         NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(tool_calls) = 'array'), -- tools and parameters behind the answer
    model_version text,
    created_at    timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT ck_chat_model CHECK (role <> 'ASSISTANT' OR model_version IS NOT NULL)
);
CREATE INDEX ix_chat_case ON chat_messages (case_id, id);

-- document_key names one logical document ('telecom-letter-airtel').
-- Regenerating it inserts version + 1 with a new output_path.
CREATE TABLE generated_documents (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id       bigint          NOT NULL REFERENCES cases(id),
    document_key  text            NOT NULL,
    version       integer         NOT NULL CHECK (version >= 1),
    document_type document_type   NOT NULL,
    format        document_format NOT NULL,
    title         text            NOT NULL,
    output_path   text            NOT NULL,
    sha256_hash   sha256_hex      NOT NULL,
    source_files  jsonb           NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(source_files) = 'array'), -- [{"file_id": 3, "file_name": "...", "sha256": "..."}]
    model_version text,
    generated_by  bigint          NOT NULL REFERENCES users(id),
    generated_at  timestamptz     NOT NULL DEFAULT now(),
    UNIQUE (case_id, document_key, version, format)
);
CREATE UNIQUE INDEX uq_documents_output_path ON generated_documents (path_key(output_path));

-- ---------------------------------------------------------------------------
-- 8. Audit trail: append-only and hash-chained
--
-- PRIVACY: Admin can read this table, so it holds no chat text and no file names
-- (names such as 'CDR_98xxxxxxxx.csv' reveal case data). Use IDs and hashes.
-- `details` is for counts and flags only.
--
-- query_hash: prefer HMAC-SHA-256 with a local secret key over plain SHA-256.
-- Short questions about a phone number can be guessed and checked against a
-- plain hash. Both are 64 hex characters, so the column is the same.
-- ---------------------------------------------------------------------------
CREATE TABLE audit_logs (
    id                 bigint        PRIMARY KEY,      -- set by trigger, gapless
    occurred_at        timestamptz   NOT NULL,         -- set by trigger
    user_id            bigint        REFERENCES users(id),  -- NULL for an unknown login name
    username           text          NOT NULL,
    user_role          user_role,
    computer_name      text          NOT NULL,
    action             audit_action  NOT NULL,
    outcome            audit_outcome NOT NULL DEFAULT 'SUCCESS',
    case_id            bigint        REFERENCES cases(id),
    source_file_id     bigint        REFERENCES evidence_files(id),
    source_file_sha256 sha256_hex,
    document_id        bigint        REFERENCES generated_documents(id),
    query_hash         sha256_hex,
    model_version      text,
    details            jsonb         NOT NULL DEFAULT '{}',
    prev_hash          sha256_hex    NOT NULL UNIQUE,  -- set by trigger; UNIQUE prevents forks
    row_hash           sha256_hex    NOT NULL UNIQUE,  -- set by trigger
    CONSTRAINT ck_audit_chat_has_hash CHECK (action <> 'CHAT_QUERY' OR query_hash IS NOT NULL),
    -- Safety net for obvious mistakes; the backend must still whitelist details.
    CONSTRAINT ck_audit_no_raw_text CHECK (
        jsonb_typeof(details) = 'object'
        AND NOT details ?| ARRAY['query', 'question', 'prompt', 'message', 'text',
                                 'content', 'answer', 'response', 'file_name']
    )
);
CREATE INDEX ix_audit_time ON audit_logs (occurred_at);
CREATE INDEX ix_audit_user ON audit_logs (user_id, occurred_at);
CREATE INDEX ix_audit_case ON audit_logs (case_id, occurred_at);

-- The one definition of a row's hash, used for both writing and verifying.
CREATE FUNCTION audit_row_digest(r audit_logs) RETURNS text
LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array(
        r.id,
        to_char(r.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'),
        r.user_id, r.username, r.user_role, r.computer_name, r.action, r.outcome,
        r.case_id, r.source_file_id, r.source_file_sha256, r.document_id,
        r.query_hash, r.model_version, r.details, r.prev_hash
    )::text, 'UTF8')), 'hex')
$$;

-- Computed inside the database, so the app cannot supply its own id, time or hash.
-- The lock lasts until commit: write audit rows in a short transaction.
CREATE FUNCTION audit_logs_chain() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    last_id   bigint;
    last_hash text;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('kavalan.audit_logs'));
    SELECT id, row_hash INTO last_id, last_hash
      FROM public.audit_logs ORDER BY id DESC LIMIT 1;

    NEW.id          := coalesce(last_id, 0) + 1;
    NEW.occurred_at := clock_timestamp();
    NEW.prev_hash   := coalesce(last_hash, repeat('0', 64));
    NEW.row_hash    := public.audit_row_digest(NEW);
    RETURN NEW;
END $$;

CREATE FUNCTION audit_logs_block_change() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only: % is blocked', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER trg_audit_chain BEFORE INSERT ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION audit_logs_chain();
-- Statement-level, so it also fires when no row matches.
CREATE TRIGGER trg_audit_no_change BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_block_change();
CREATE TRIGGER trg_audit_no_truncate BEFORE TRUNCATE ON audit_logs
    FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_block_change();

-- ALWAYS: these also fire under session_replication_role = 'replica'.
ALTER TABLE audit_logs ENABLE ALWAYS TRIGGER trg_audit_chain;
ALTER TABLE audit_logs ENABLE ALWAYS TRIGGER trg_audit_no_change;
ALTER TABLE audit_logs ENABLE ALWAYS TRIGGER trg_audit_no_truncate;

-- SELECT * FROM verify_audit_chain();
-- Detects edited, removed or reordered rows. It cannot see that the NEWEST rows
-- were cut off, or that a superuser rebuilt the whole chain. To catch those,
-- compare against a (rows_checked, head_hash) pair recorded outside this
-- database, for example printed on each exported audit report.
CREATE FUNCTION verify_audit_chain()
RETURNS TABLE (is_valid boolean, rows_checked bigint, first_bad_id bigint, head_hash text)
LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH chain AS (
        SELECT a.id, a.row_hash,
               a.id = row_number() OVER w
               AND a.prev_hash = coalesce(lag(a.row_hash) OVER w, repeat('0', 64))
               AND a.row_hash = public.audit_row_digest(a) AS ok
          FROM public.audit_logs a
        WINDOW w AS (ORDER BY a.id)
    )
    SELECT coalesce(bool_and(ok), true),
           count(*),
           min(id) FILTER (WHERE NOT ok),
           (SELECT c.row_hash::text FROM chain c ORDER BY c.id DESC LIMIT 1)
      FROM chain
$$;

-- ---------------------------------------------------------------------------
-- 9. Grants for app_user (the NON-OWNER role FastAPI connects as)
--    No DELETE and no TRUNCATE on any table. UPDATE only on listed columns.
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO app_user;

GRANT UPDATE (full_name, role, password_hash, inactivity_lock_minutes, is_active, last_login_at)
    ON users TO app_user;
GRANT UPDATE (crime_number, incident_date, station, district, description,
              evidence_folder_path, status)
    ON cases TO app_user;
GRANT UPDATE (record_type, status, status_reason, confirmed_by, confirmed_at)
    ON evidence_files TO app_user;               -- sha256_hash is not updatable
GRANT UPDATE (is_rejected, notes) ON phone_account_links TO app_user;

-- audit_logs: INSERT and SELECT only. Stated explicitly in case grants above change.
REVOKE ALL ON audit_logs FROM app_user;
GRANT SELECT, INSERT ON audit_logs TO app_user;

RESET ROLE;
REVOKE CREATE ON SCHEMA public FROM kavalan_owner;

COMMIT;
