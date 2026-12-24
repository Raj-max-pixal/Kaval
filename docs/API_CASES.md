# Cases and file intake API

IO only; Admin gets 403. Cookies, error format and login are described in [API_AUTH.md](API_AUTH.md).
An officer sees only their own cases. Anyone else's case returns 404 `CASE_NOT_FOUND`.

## Screen flow

1. Pick a folder with `GET /fs/browse`, then create the case with `POST /cases`.
2. `POST /cases/{id}/scan` fills the inventory table. Nothing is parsed.
3. The officer corrects any wrong record type: `PATCH /cases/{id}/files/{file_id}`.
4. The officer ticks files (only where `can_parse` is true) and presses **Parse selected files**: `POST /cases/{id}/parse`.
5. Show each result. Open the rejected rows with `GET /cases/{id}/files/{file_id}/imports`.

## Folders

`GET /fs/browse` lists the approved folders. `GET /fs/browse?path=...` opens one; pass back a `path` you received, URL-encoded.

```json
{"path": "D:/CaseEvidence", "parent": null, "can_link": false, "file_count": 0,
 "folders": [{"name": "case_1", "path": "D:/CaseEvidence/case_1"}]}
```

- Enable "Use this folder" only when `can_link` is true.
- `parent: null` means "back" goes to the list of approved folders.
- Errors: 403 `PATH_NOT_ALLOWED`, 403 `FOLDER_NOT_READABLE`, 404 `FOLDER_NOT_FOUND`.

## Cases

| Endpoint | Body | Returns |
|---|---|---|
| `GET /cases` | | List of cases, newest first |
| `POST /cases` | `{crime_number, incident_date, station, district, description?, evidence_folder_path}` | 201, case |
| `GET /cases/{id}` | | Case (writes a `CASE_ACCESS` audit row) |
| `PUT /cases/{id}` | same as POST without the folder | Case |

A case has the fields above plus `id`, `status`, `output_folder_path`, `created_at`, `files_total` and `files_parsed`. Dates are `YYYY-MM-DD`. The server creates the output folder, and the evidence folder cannot be changed later.

Errors when creating: 409 `CASE_EXISTS` (same crime number at that station), 409 `FOLDER_IN_USE` (another of the officer's cases uses it), 422 `CHOOSE_CASE_FOLDER` (an approved root itself was chosen).

## Files

| Endpoint | Body | Returns |
|---|---|---|
| `POST /cases/{id}/scan` | | `{new_files, skipped: [{path, reason}], files: [File]}` |
| `GET /cases/{id}/files` | | List of files, without scanning again |
| `PATCH /cases/{id}/files/{file_id}` | `{record_type}` | File. 409 `CANNOT_CHANGE_TYPE` once parsed |

```json
{"id": 4, "relative_path": "cdr_suspect_june.csv", "file_name": "cdr_suspect_june.csv",
 "size_bytes": 99783, "sha256_hash": "...", "file_format": "CSV", "record_type": "CDR",
 "status": "READY", "status_reason": null, "is_present": true, "scanned_at": "...",
 "confirmed_at": null, "can_parse": true, "blocked_code": null}
```

- `file_format`: `CSV`, `TEXT`, `XLSX`, `XLS`, `NATIVE_PDF`, `SCANNED_PDF`, `IMAGE`, `EMPTY`, `UNSUPPORTED`
- `record_type`: `CDR`, `IPDR`, `CAF`, `BANK_STATEMENT`, `OTHER`
- `status`: `READY`, `NEEDS_OCR`, `UNSUPPORTED`, `PARSED`, `FAILED`. An empty file is `UNSUPPORTED` with format `EMPTY`.
- Show `skipped` as a warning: those items (links, files Windows refused to open) could not be read at all.

| `blocked_code` | Meaning |
|---|---|
| `CHOOSE_RECORD_TYPE` | Type not recognised; the officer must choose it |
| `ALREADY_PARSED` | Done |
| `NOT_READABLE` | Needs OCR or unsupported; see `status_reason` |
| `FILE_MISSING` | No longer in the folder |
| `DUPLICATE_FILE` | An identical copy is already parsed |
| `EARLIER_VERSION_PARSED` | The file changed after it was parsed. Show this prominently |

## Parsing

`POST /cases/{id}/parse` with `{"file_ids": [4, 5], "confirmed": true}`. Send it only after the officer presses the button. It answers when all files are done, so show a spinner: a 100,000-row file takes a few seconds.

```json
[{"file_id": 4, "file_name": "cdr_suspect_june.csv", "outcome": "PARSED", "code": null, "message": null,
  "summary": {"attempt": 1, "rows_read": 674, "rows_imported": 670, "rows_rejected": 4,
              "rejected_by_reason": {"INVALID_PHONE": 2, "INVALID_TIMESTAMP": 1, "MISSING_TIMESTAMP": 1},
              "warnings": [{"code": "...", "message": "...", "about": "...", "count": 1}],
              "parser_version": "1.0", "created_at": "..."}}]
```

- `outcome`: `PARSED`; `FAILED` (nothing imported, see `message`; the officer can correct the type and retry); `SKIPPED` (`code` is a `blocked_code`, or `FILE_CHANGED` if the file was modified after the scan).
- `GET /cases/{id}/files/{file_id}/imports` returns every attempt, newest first, with `rejections`: `[{"row": 29, "page": null, "reason": "INVALID_PHONE", "cells": {"B Party No": "90000ABC12"}}]`. `row` is the row number shown in Excel; for PDFs it is the record's order in the file, with its `page`.

Rejection reasons: `MISSING_TIMESTAMP`, `INVALID_TIMESTAMP`, `MISSING_TIME`, `INVALID_PHONE`, `INVALID_IP`, `INVALID_AMOUNT`, `INVALID_DURATION`, `INVALID_DIRECTION`, `END_BEFORE_START`, `MISSING_NAME`.
