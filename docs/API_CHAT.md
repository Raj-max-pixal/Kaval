# Chat API

IO only; Admin gets 403. Login and the error format are in [API_AUTH.md](API_AUTH.md), citations in [API_ANALYSIS.md](API_ANALYSIS.md).
Another officer's case returns 404 `CASE_NOT_FOUND`.

The language model only chooses which analysis to run. Every sentence comes from a fixed template, and every number comes from PostgreSQL.

## Endpoints

| Endpoint | Body or query | Returns |
|---|---|---|
| `GET /chat/status` | | `{ready, mock, model, model_version, problem}` |
| `POST /cases/{id}/chat` | `{message, language?}` | 201 `{notice, question, answer}` |
| `GET /cases/{id}/chat` | `?before_id=&limit=` (50, max 200) | `{notice, messages: [], has_more}`, oldest first |

- `message`: 1 to 1000 characters. `language`: `EN`, `TA` or `TANGLISH`. Leave it out to answer in the officer's own language.
- For older messages, pass the `id` of the first message you have as `before_id`.
- Always show `notice.en` or `notice.ta` near the chat.

**Answers can take a while.** With `qwen2.5:7b` on a 4-core CPU without a GPU, most took 3 to 12 seconds and the first took about 30. Show a "checking the records" state, block a second send, and set the browser timeout above 3 minutes.

## A message

```json
{"id": 12, "role": "ASSISTANT", "language": "EN", "kind": "ANSWER",
 "content": "Top 5 contacts of 9000010001 (537 voice calls in total):\n1. 9000010002: 60 calls, 172 min 3 sec [1]",
 "citations": [{"n": 1, "case_id": 1, "file_id": 4, "file_name": "cdr_suspect_june.csv",
                "row_count": 60, "rows": [22, 36, 52], "rows_cut": false}],
 "tool_calls": [{"tool": "top_contacts", "arguments": {"phone": "9000010001", "limit": 5}, "kind": "ANSWER"}],
 "model_version": "qwen2.5:7b@547435acedbb", "created_at": "2026-12-24T09:30:00+00:00"}
```

- `role`: `USER` or `ASSISTANT`. A user message has `kind: null` and no citations.
- `content` is plain text with line breaks. Show it with `white-space: pre-wrap`. **Never insert it as HTML**: it contains names from evidence files.
- `[1]` in the text is the citation with `n: 1`. Make it clickable. Both citation shapes from API_ANALYSIS.md are used (`source_row` for one row, `rows` for many). An unread file has `row_count: 0`.
- A citation can point to another of the officer's own cases, so check its `case_id`.
- `tool_calls` tells you what was run, so you can add an "Open full list" button (table below).

### Opening the full list

An answer lists at most 20 items. The full data is at these endpoints of [API_ANALYSIS.md](API_ANALYSIS.md):

| `tool` | Endpoint |
|---|---|
| `top_contacts`, `busiest_days`, `night_calls` | `analysis/top-contacts`, `analysis/busiest-days`, `analysis/night-calls` |
| `first_last_calls`, `unique_vs_repeat_contacts`, `activity_spikes` | `analysis/first-last-calls`, `analysis/unique-vs-repeat`, `analysis/activity-spikes` |
| `call_forwarding_indicators`, `rapid_transfers`, `round_amount_transfers` | `analysis/call-forwarding`, `analysis/rapid-transfers`, `analysis/round-amounts` |
| `call_to_cash`, `suspect_profile` | `analysis/call-to-cash`, `analysis/profile` |
| `timeline`, `identity_links`, `cross_case_graph` | `timeline`, `links`, `/graph/cross-case` |

`start_hour`, `end_hour`, `window_minutes`, `limit`, `contact` and `entity` have the same names there; `date_from`, `date_to` and `phone` work on the timeline. Other filters, such as `phone` for night calls, were applied by the chat: pick that phone from `targets`.
`calls_between`, `money_counterparties`, `account_balance`, `case_records`, `next_steps`, `not_in_records`, `legal_provisions` and `none` have no separate screen.
`create_document` is described in [API_DOCS.md](API_DOCS.md). It runs only on a clear request such as "create case summary report", and needs no model.

### `kind`

| `kind` | Meaning | Suggested look |
|---|---|---|
| `ANSWER` | From the records. "0 found" is also an answer and cites what was checked. | Normal |
| `NOT_IN_RECORDS` | The records cannot answer this: wrong period, no such file, or something such as WhatsApp messages | Grey "Not available" label |
| `NEXT_STEPS` | Suggested next steps, each with the rows that show the gap | Checklist |
| `LEGAL` | Law sections. Sent only when the officer asked for them. | Amber "Advisory" label. The stamp is also in the text; do not remove it. |
| `NEEDS_DETAIL` | Something is missing from the question. For `create_document`, open the form | Normal |
| `DOCUMENT` | A report, letter or email draft was created | Download buttons, see [API_DOCS.md](API_DOCS.md) |
| `DOCUMENT_FAILED` | The document could not be created; the text says why | Normal |
| `NOT_UNDERSTOOD` | No matching check. Nothing was guessed. | Show sample questions |

When an answer has two parts, `kind` is that of the first. Each entry in `tool_calls` has its own.

## Errors

| Status and code | Show |
|---|---|
| 503 `OLLAMA_NOT_RUNNING` | "Start Ollama", with a retry button |
| 503 `MODEL_NOT_INSTALLED`, `MODEL_IS_REMOTE` | Ask the Admin to check the model setting |
| 503 `MODEL_FAILED` | Retry button |
| 422 | The message is empty or too long |

After a 503 the question is not saved, so keep it in the input box. The same codes appear as `problem` in `GET /chat/status`. Refusals, law questions and document requests do not use the model, so they work even when Ollama is off. So do all the analysis screens.

## Follow-up questions

The last 5 questions of the **same case** are used, so "what about between 10 PM and 6 AM?" or "who is that number?" works. Nothing carries over to another case. The answer always states the number, dates and times it used. If part of a question was not used, the answer ends with "Note: this part of the question was not applied".

## Sample questions for the empty screen

- How many calls did 9000010001 make between 2 AM and 4 AM?
- வங்கிப் பரிமாற்றங்களுக்கு அருகில் நடந்த அழைப்புகள் எவை?
- Panam credit aagi 30 minutes kulla debit aana transactions kaattu.
- What should I do next?
- Create case summary report

## Working without a model

Set `OLLAMA_MOCK=true` in `.env` and restart. Tools are then chosen by keywords, `model_version` is `mock-keywords-1`, and `GET /chat/status` returns `mock: true`. Show a "test mode" label when it is true. Data, citations and wording are exactly as in live mode, but fewer ways of asking are understood.

## Audit

Each question writes one `CHAT_QUERY` row: an HMAC-SHA-256 of the text, the model version and the tool names. The Admin never sees the text.
