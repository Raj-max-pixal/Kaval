-- 005: officers' own document templates, and what each generated document was made from.
-- Run once as a PostgreSQL superuser, after 004:
--     psql -U postgres -d kavalan -f backend/db/migrations/005_document_templates.sql
BEGIN;

GRANT CREATE ON SCHEMA public TO kavalan_owner;
SET LOCAL ROLE kavalan_owner;

ALTER TYPE audit_action ADD VALUE 'TEMPLATE_SAVE' AFTER 'DOC_GENERATE';

-- Private to the officer who saved it. Editing inserts version + 1, so an old
-- document can always be traced to the exact text it was made from.
CREATE TABLE document_templates (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id      bigint        NOT NULL REFERENCES users(id),
    name          text          NOT NULL CHECK (name <> ''),
    version       integer       NOT NULL CHECK (version >= 1),
    document_type document_type NOT NULL,
    language      text          NOT NULL CHECK (language IN ('EN', 'TA')),
    subject       text,                                 -- NULL: use the standard subject
    body          text          NOT NULL CHECK (body <> ''),   -- fields are written {{operator}}
    is_archived   boolean       NOT NULL DEFAULT false,
    created_at    timestamptz   NOT NULL DEFAULT now(),
    UNIQUE (owner_id, name, version)
);

ALTER TABLE generated_documents
    ADD COLUMN template_id bigint REFERENCES document_templates(id),
    ADD COLUMN language    text   NOT NULL DEFAULT 'EN' CHECK (language IN ('EN', 'TA', 'BOTH')),
    ADD COLUMN fields      jsonb  NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(fields) = 'object');  -- values printed in it

GRANT SELECT, INSERT ON document_templates TO app_user;
GRANT UPDATE (is_archived) ON document_templates TO app_user;     -- text is never changed in place

RESET ROLE;
REVOKE CREATE ON SCHEMA public FROM kavalan_owner;

COMMIT;
