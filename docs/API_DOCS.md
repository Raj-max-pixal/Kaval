# Documents API

IO only; Admin gets 403 `WRONG_ROLE`. Another officer's case returns 404 `CASE_NOT_FOUND`. Login and the error format are in [API_AUTH.md](API_AUTH.md).

No language model writes any of this text. Wording is fixed or comes from the officer's own template, and values come from PostgreSQL or from the officer. Nothing is ever sent.

## Endpoints

| Endpoint | Body | Returns |
|---|---|---|
| `GET /cases/{id}/generate/options` | | What the form can offer (below) |
| `POST /cases/{id}/generate` | below | 201 `{documents, warnings, fields}` |
| `GET /cases/{id}/documents` | | Every version, newest first |
| `GET /cases/{id}/documents/{doc}/download` | | The file, with its hash in `X-Document-SHA256` |
| `GET /templates` | | The officer's own templates, latest versions |
| `POST /templates` | `{name, document_type, language, subject?, body}` | 201 template |
| `PUT /templates/{id}` | `{language, subject?, body}` | Template with version + 1 **and a new `id`** |
| `DELETE /templates/{id}` | | 204. Hidden, not deleted |

## Generate

```json
{"document_type": "BANK_LETTER", "language": "EN",
 "fields": {"officer_rank": "Inspector of Police", "reply_to": "cyber.ps@example.com"}}
```

| Key | Values |
|---|---|
| `document_type` | `REPORT`, `TELECOM_LETTER`, `BANK_LETTER`, `EMAIL_DRAFT` |
| `recipient_type` | `TELECOM` or `BANK`. For `EMAIL_DRAFT` only |
| `language` | `EN` (default), `TA`, or `BOTH` (Tamil pages, then English) |
| `formats` | `["PDF", "DOCX"]` (default) or one of them. Emails are always `["TXT"]` |
| `template_id` | Optional |
| `fields` | Only what the officer typed or changed |

### The form flow

1. Send the request with what you have. An empty `fields` is fine.
2. If something is missing, the answer is 422 and **nothing is created**:

```json
{"detail": {"code": "MISSING_FIELDS", "message": "Some details are needed first.",
  "fields": [{"name": "phone_numbers", "type": "PHONES", "label": {"en": "Mobile numbers", "ta": "கைபேசி எண்கள்"},
              "choices": [{"value": "9000010002", "label": "9000010002 · Demo Telecom"}]}]}}
```

3. Show one input for each entry, add the answers to `fields`, and send again. `choices` are suggestions from the case.

`INVALID_FIELDS` has the same shape, and each entry also has a `reason`: `INVALID_PHONE`, `INVALID_DATE`, `INVALID_NUMBER`, `INVALID_CHOICE`, `BEFORE_START`, `UNKNOWN_FIELD` and so on. Values such as `TBD` count as missing; `[NAME]` and `____` are invalid.

### Fields

| Field | Letters to | Notes |
|---|---|---|
| `operator`, `phone_numbers` | Telecom | Filled in when the CAF names the operator |
| `bank_name`, `account_number` | Bank | Filled in when one account has a clear gap |
| `records_requested` | Both | Telecom: `CDR`, `CAF`, `IPDR`. Bank: `STATEMENT`, `KYC`. See `records` in the options |
| `period_from`, `period_to` | Both | `YYYY-MM-DD`. Filled in from the records |
| `officer_rank`, `reply_to` | Both | Asked once, then remembered from the officer's last document |
| `recipient_address`, `recipient_email`, `reference_no`, `reply_within_days`, `legal_basis` | Both | Optional. `legal_basis` is printed exactly as typed. **The app never fills it in**; label it "check with the Legal Cell" |

Reports need no fields. Case number, station, district and dates come from the case and cannot be sent in `fields`; a gap there gives `CASE_DETAILS_INCOMPLETE`.

### The answer

```json
{"documents": [{"id": 7, "document_type": "BANK_LETTER", "format": "PDF", "version": 1, "is_latest": true,
   "title": "Case CR/104/2026: request for bank account records", "file_name": "letter_bank_900100200301_en_v1.pdf",
   "sha256_hash": "…", "download_url": "/cases/1/documents/7/download"}],
 "fields": [{"name": "period_from", "value": "2026-06-30", "source": "RECORDS"}],
 "warnings": [{"code": "BANK_DIFFERS_FROM_STATEMENT", "value": "Demo Bank"}]}
```

- Show `fields` so the officer can check them. `source`: `RECORDS`, `OFFICER` or `PREVIOUS_DOCUMENT`. To change one, send it in `fields`; this makes a new version.
- The document **has been created** even when there are warnings. Show them in amber:

| Warning | Meaning |
|---|---|
| `PHONE_NOT_IN_RECORDS`, `ACCOUNT_NOT_IN_RECORDS` | Not found in this case. Check the number. |
| `OPERATOR_DIFFERS_FROM_CAF`, `BANK_DIFFERS_FROM_STATEMENT` | `value` is what the records say |
| `PDF_NOT_AVAILABLE` | Only DOCX was made |

A report on a very large case can take 10 to 20 seconds. Show a "creating" state and block a second click.

## Versions and download

Every request makes a new version of that document (`v1`, `v2`, …). PDF and DOCX from one request share a version. Older files are never changed. Mark `is_latest: false` as "older version".

Use `download_url` for the download. The file is hashed again first: 409 `DOCUMENT_CHANGED` means it was edited or damaged after it was made, 409 `DOCUMENT_FILE_MISSING` that it is gone. In both cases, offer to generate a new version. For emails, load the text and offer a "Copy" button. There is no send function.

## Options

`{pdf_ready, pdf_problem, phones, accounts, records, remembered, fields}`

- If `pdf_ready` is false, disable PDF and show `pdf_problem`.
- `phones`: `{phone, operator, needs}`. `accounts`: `{account, bank_name, reason, needs, period_from, period_to}`; those with a gap come first. Use these for "Ask the bank" buttons.
- `fields`: for `TELECOM` and `BANK`, every field with `name`, `type`, `label` and `required`.

## Templates

The officer writes blanks as `{{field_name}}`:

```json
{"name": "Hold request", "document_type": "BANK_LETTER", "language": "EN", "subject": "Hold on {{account_number}}",
 "body": "Please place a hold on {{account_number}} at {{branch_name}}.\n\nCase {{crime_number}}."}
```

- A template replaces the subject and the body text. Letterhead, case number, user, time and signature are still added. In a report it adds the officer's text; findings, source files, hashes and the disclaimer stay.
- Names from the tables above and `crime_number`, `incident_date`, `station`, `district` are filled in from the case (`from_case: true` in the template's `fields`). For any other name, such as `branch_name`, the officer is asked through `MISSING_FIELDS`.
- Blanks written as `[NAME]`, `____` or `....` are refused with 422 `UNMARKED_PLACEHOLDER`.
- Templates are private to the officer.

## Asking in the chat

`POST /cases/{id}/chat` with "generate notice to Airtel", "create case summary report" or "வங்கிக்கு கடிதம் தயார் செய்" runs the same code. The entry in `tool_calls` has `tool: "create_document"`:

| `kind` | `arguments` | Show |
|---|---|---|
| `DOCUMENT` | `documents: [{id, format, version, file_name, download_url}]`, `warnings` | Download buttons |
| `NEEDS_DETAIL` | `missing: ["phone_numbers"]`, `request` | "Fill in details": open the form with `request` already filled in |
| `DOCUMENT_FAILED` | `problem` (an error code) | The text |

`request` has the shape of the generate body. If `missing` contains `recipient_type`, ask "telecom or bank?" first: `document_type` is then `null` for a letter.

## Errors

| Status and code | Show |
|---|---|
| 422 `MISSING_FIELDS`, `INVALID_FIELDS` | The form, as above |
| 422 `CASE_DETAILS_INCOMPLETE` | Link to the case details |
| 422 `NO_SOURCE_FILES` | "Scan the case folder first" |
| 422 `NOT_ALLOWED_IN_LETTER` | A letter must not name source files or hashes, or carry the report disclaimer |
| 422 `PLACEHOLDER_LEFT`, `UNMARKED_PLACEHOLDER`, `BAD_FIELD_NAME`, `TEMPLATE_EMPTY` | `message`, next to the text |
| 422 `INVALID_FORMAT`, `WRONG_TEMPLATE_TYPE` | `message` |
| 409 `TEMPLATE_EXISTS`, `TEMPLATE_CHANGED` | `message`, then reload the templates |
| 404 `TEMPLATE_NOT_FOUND`, `DOCUMENT_NOT_FOUND` | Reload the list |
| 503 `PDF_NOT_AVAILABLE` | Offer DOCX |
| 409 `OUTPUT_FOLDER_UNSAFE`, 503 `OUTPUT_NOT_WRITABLE` | Ask the Admin to check the output folder |

## Audit

Each file writes one `DOC_GENERATE` row, and each download one `EXPORT` row, with the document's SHA-256, version, format and `model_version` (`kavalan-templates-1`). Saving a template writes `TEMPLATE_SAVE`. No names, text or field values are logged.
