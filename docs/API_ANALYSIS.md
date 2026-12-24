# Analysis, timeline and cross-case graph API

IO only; Admin gets 403. Login and the error format are in [API_AUTH.md](API_AUTH.md), cases in [API_CASES.md](API_CASES.md).
Another officer's case returns 404 `CASE_NOT_FOUND`.

## Rules for every screen

- Every response has `tool`, `case_id`, `parameters` (the thresholds used) and `notice`. **Always show `notice.en` or `notice.ta`** beside results.
- Times are IST ISO strings (`2026-06-14T10:55:20+05:30`). Money is a string (`"100000.00"`): do not calculate with it in JavaScript.
- Counts are exact. When a flag ending in `_cut` is true, only the start of that list was sent, so show "showing first N of {count}".
- Call results are grouped under `targets`, one per CDR phone number. **Never add targets together**: a call between two targets is in both CDRs.
- When two files overlap, the same event is counted once.

Citations come in two shapes. Show each one as "file name, row N":

```json
{"case_id": 1, "file_id": 2, "file_name": "bank_mule_account_june.csv", "source_row": 20, "source_page": null}
{"case_id": 1, "file_id": 4, "file_name": "cdr_suspect_june.csv", "row_count": 60, "rows": [22, 36, 52], "rows_cut": false}
```

The first is one record. The second covers many rows of one file. `source_page` is set only for PDFs. `file_id` matches `GET /cases/{id}/files`, which has the SHA-256.

## Events

The same three shapes are used everywhere. `id` is stable, so use it as the React key.

| `kind` | `id` | Fields besides `id`, `kind`, `at`, `has_time`, `citation` |
|---|---|---|
| `CALL` | `CDR:279` | `call_type`, `msisdn` (CDR target), `counterparty`, `duration_seconds`, `forwarded_to` |
| `TRANSACTION` | `BANK:37` | `date`, `direction` (`CREDIT`/`DEBIT`), `amount`, `account_number`, `account_holder`, `channel`, `counterparty_name`, `counterparty_account`, `counterparty_upi`, `reference_no` |
| `IP_SESSION` | `IPDR:115` | `ended_at`, `msisdn`, `public_ip`, `public_port`, `destination_ip`, `destination_port` |

**Date-only bank rows** have `has_time: false` and `at: null`. Show `date` with a "time not in statement" label, never 00:00.

## Analysis tools

All are `GET /cases/{id}/analysis/...`.

| Path | Query (default) | Result |
|---|---|---|
| `top-contacts` | `limit` (5) | `targets[]`: `target`, `voice_calls`, `contacts[]` |
| `busiest-days` | `limit` (5) | `targets[]`: `days[]` with `date`, `voice_calls`, `citations` |
| `night-calls` | `start_hour` (2), `end_hour` (4) | `targets[]`: `count`, `by_date`, `items[]` (calls). The end hour is not included. 22 to 5 crosses midnight. |
| `first-last-calls` | `contact` (none) | `targets[]`: `first`, `last` (calls) |
| `unique-vs-repeat` | | `targets[]`: `contacts` (number of people), `one_time` and `repeat`, each `{count, items[], items_cut}` |
| `activity-spikes` | | `targets[]`: `period`, `daily_average`, `threshold`, `spikes[]` (same shape as `days[]`) |
| `call-forwarding` | | `targets[]`: `count`, `items[]` (calls with `forwarded_to`) |
| `rapid-transfers` | `window_minutes` (30) | `count`, `items[]`, `date_only_rows_not_checked` |
| `round-amounts` | | `count`, `items[]` (transactions) |
| `call-to-cash` | `window_minutes` (15) | see below |
| `profile` | `entity` (required) | see below |

A contact is `{phone, calls, total_seconds, first_call, last_call, citations}`.
A rapid transfer is `{account_number, credit_amount, debited_amount, share_percent, minutes_to_last_debit, credit, debits[]}`.
Bad input returns 422 (`SAME_HOURS`, `INVALID_PHONE`).

### Profile

`entity` can be a phone number, bank account, UPI ID, IMEI or IP address. Encode it with `encodeURIComponent`.
The response has `found` and `profiles[]`, each with `type`, `value` and these sections:

| `type` | Sections |
|---|---|
| `PHONE` | `subscribers`, `as_target`, `in_other_cdrs`, `devices_in_cdr`, `devices_in_ipdr`, `public_ips`, `links` |
| `BANK_ACCOUNT` | `own_statement`, `in_other_statements`, `rapid_transfers`, `links` |
| `UPI` | `in_statements`, `links` |
| `IMEI` | `phones_in_cdr`, `phones_in_ipdr` |
| `IP` | `used_by`, `contacted_by` |

`not_in_records` names the empty sections. Show those as "not in this case's records". When `found` is false, say "Not found in this case's records".

## Identity links

A link says which phone goes with which account or UPI ID. Call-to-Cash works only through links. They are suggested after every parse.

| Endpoint | Body |
|---|---|
| `GET /cases/{id}/links` | |
| `POST /cases/{id}/links` | `{phone_number, bank_account?, upi_id?, notes?}`: add one by hand (201) |
| `POST /cases/{id}/links/{link_id}/confirm` | `{notes?}` (send `{}` if empty) |
| `POST /cases/{id}/links/{link_id}/reject` | |
| `POST /cases/{id}/links/suggest` | Only for cases parsed before this version |

All five return the full list:

```json
{"links": [{"id": 1, "phone_number": "9000010001", "bank_account": "900100200301", "upi_id": null,
  "status": "SUGGESTED", "confidence": 0.9,
  "basis": [{"source": "CAF_KYC", "confidence": 0.9, "notes": null, "citations": []}]}]}
```

- `status`: `SUGGESTED` (used, but label it "not confirmed"), `CONFIRMED`, `REJECTED` (never used, never suggested again). Confirming a rejected link restores it.
- `basis[].source`: `CAF_KYC` (the bank's registered mobile is in the CAF), `UPI_MATCH` (the UPI ID contains the number), `IO_CONFIRMED`.
- `confidence` is a rough order of trust, not a probability. Do not show it as "90% certain".
- After any change, reload the timeline and Call-to-Cash.
- Errors: 422 `ACCOUNT_OR_UPI_NEEDED`, `INVALID_PHONE`, `NOT_IN_RECORDS` (both ends must appear in this case's files), 404 `LINK_NOT_FOUND`.

## Call-to-Cash

`GET /cases/{id}/analysis/call-to-cash` lists transactions with a voice call of a **linked** phone within 15 minutes either side.

```json
{"count": 8, "matches_cut": false, "date_only_rows_not_matched": 25,
 "matches": [{
   "transaction": {"id": "BANK:37", "at": "2026-06-14T10:55:20+05:30", "amount": "100000.00"},
   "linked_phones": [{"side": "ACCOUNT", "phone_number": "9000010001", "status": "SUGGESTED", "confidence": 0.9}],
   "calls": [{"id": "CDR:279", "minutes_from_transaction": -13.83}],
   "ip_sessions": [{"id": "IPDR:115", "public_ip": "203.0.113.77", "public_port": 9606}]}]}
```

(Events are shortened here; the real ones have every field.)

- `minutes_from_transaction`: negative means the call started before the transaction.
- `side`: whose phone it is, `ACCOUNT` (statement holder) or `COUNTERPARTY`.
- `ip_sessions`: that phone's internet sessions open at the moment of the transaction.
- Show `date_only_rows_not_matched` as "25 transactions have no time and could not be checked".

## Timeline

`GET /cases/{id}/timeline` returns calls, IP sessions and transactions in time order: `{events: [], next_cursor}`.

| Query | Default | |
|---|---|---|
| `date_from`, `date_to` | | `YYYY-MM-DD`, both included |
| `kind` | all | `TRANSACTION`, `CALL`, `IP_SESSION`. Repeat it for several: `kind=CALL&kind=TRANSACTION` |
| `phone` | | That phone's calls and sessions, plus transactions linked to it |
| `matched_only` | false | Only Call-to-Cash events. A good first view. |
| `limit` | 500 | 1 to 2000 |
| `cursor` | | `next_cursor` from the last page, URL-encoded, with the same filters. `null` means the end. |

Transactions also carry `linked_phones` and `related_ids`, for example `["CDR:279", "CDR:281", "IPDR:115"]`.
**When the officer clicks a transaction, highlight the events with those IDs.** With other filters on, some may not be loaded, so take the details from `call-to-cash`, where `transaction.id` is the same.
Date-only transactions come first on their day and always have empty `related_ids`.

## Cross-case graph

`GET /graph/cross-case` uses only the signed-in officer's own cases. `?include_harmless=true` adds the harmless overlaps.

```json
{"nodes": [
   {"id": "case:1", "type": "CASE", "label": "CR/104/2026", "case_id": 1, "station": "...", "district": "..."},
   {"id": "ip:203.0.113.77", "type": "IP", "label": "203.0.113.77", "strength": "WEAK",
    "reason": "IP_NEEDS_PORT_AND_TIME", "explanation": "...", "case_ids": [1, 2]}],
 "edges": [
   {"id": "case:1|ip:203.0.113.77", "source": "case:1", "target": "ip:203.0.113.77", "strength": "WEAK",
    "found_in": [{"field": "public_ip", "sha256_hash": "...", "case_id": 1, "file_id": 5,
                  "file_name": "ipdr_suspect_june.xlsx", "row_count": 3, "rows": [120, 121, 149], "rows_cut": false}],
    "sessions_to_confirm": [{"msisdn": "9000010001", "public_port": 9606, "from": "...", "to": "...", "citation": {}}],
    "sessions_cut": false}],
 "shared_count": 4, "shared_cut": false, "harmless_hidden": 2}
```

An edge always joins a case to an identifier. For react-force-graph, pass `{nodes, links: edges}`. For Cytoscape, wrap each item as `{data: item}`.
Node types: `CASE`, `PHONE`, `IMEI`, `IMSI`, `BANK_ACCOUNT`, `UPI`, `EMAIL`, `IP`.

| `strength` | `reason` | Suggested look |
|---|---|---|
| `STRONG` | `EXACT_IDENTIFIER` | Solid line |
| `WEAK` | `IP_NEEDS_PORT_AND_TIME`, `SHARED_DESTINATION`, `PARTLY_HIDDEN_ACCOUNT` | Dashed line, "weak evidence" label |
| `HARMLESS` | `SMS_SENDER_ID`, `DNS_SERVER`, `PLACEHOLDER_VALUE` | Grey, hidden by default |

- Show `explanation` when a node is clicked, and `found_in` when an edge is clicked.
- `sessions_to_confirm` is on `IP_NEEDS_PORT_AND_TIME` edges: the port and time the operator needs to name the subscriber.
- At most 200 identifiers are sent, strongest first. When `shared_cut` is true, show "200 of {shared_count}".
- Say "2 harmless overlaps hidden" using `harmless_hidden`, with a button to show them.
