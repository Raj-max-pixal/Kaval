<p align="center">
  <img src="docs/images/banner.gif" alt="Kavalan CoWork: offline investigation assistant for police officers" width="100%">
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL 16" src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white">
  <img alt="Ollama, qwen2.5 7B" src="https://img.shields.io/badge/Ollama-qwen2.5%3A7b-1f3a5c">
  <img alt="302 tests" src="https://img.shields.io/badge/tests-302-25603b">
  <img alt="No cloud calls" src="https://img.shields.io/badge/cloud%20calls-0-a3271d">
</p>

<p align="center">
  <a href="#see-it-work">Demo</a> ·
  <a href="#what-it-does">Features</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#api-guides">API</a> ·
  <a href="#contributor">Contributor</a>
</p>

<p align="center">Built by <a href="https://github.com/Raj-max-pixal"><b>Raj-max-pixal</b></a></p>

**Kavalan CoWork** (காவலன், "guardian") helps police Investigating Officers read call records, internet records, subscriber forms and bank statements. An officer asks in **Tamil, English or Tanglish** and gets an answer that names the exact file and row behind it. Everything runs on one computer, with no internet.

## The problem

In a cyber fraud case, the evidence arrives as separate files from telecom operators and banks. An officer has to match thousands of rows by hand to answer simple questions: who called whom, when did the money move, and has this phone appeared before?

General AI chatbots do not fit this work. Case data must not leave the station, and an invented number can ruin a case.

## See it work

These animations replay real answers from the backend on the demo case. All people, numbers and accounts are invented.

### Ask in your own language

Red numbers are citations. When the records cannot answer, it says so and does not guess.

<img src="docs/images/chat.gif" alt="Questions in Tanglish, Tamil and English. Two are answered with cited rows, and a question about WhatsApp messages is answered with: not available in the records." width="100%">

### Find what connects two cases

<img src="docs/images/cross-case.gif" alt="Cases CR/104/2026 and CR/119/2026 share a handset, a bank account and a phone number as strong links, and a public IP address as a weak link." width="100%">

### Prepare the paperwork

<img src="docs/images/documents.gif" alt="A request for a telecom notice first asks for the officer's rank and reply address, then creates PDF and DOCX files." width="100%">

Real pages made by the backend. Click one to open the PDF.

<table>
  <tr>
    <td width="33%"><a href="docs/samples/report_en_v1.pdf"><img src="docs/images/report-english.png" alt="First page of the investigation report in English"></a></td>
    <td width="33%"><a href="docs/samples/report_ta_v1.pdf"><img src="docs/images/report-tamil.png" alt="First page of the investigation report in Tamil"></a></td>
    <td width="33%"><a href="docs/samples/letter_telecom_demo-telecom_both_v1.pdf"><img src="docs/images/letter-tamil.png" alt="Letter to a telecom operator in Tamil"></a></td>
  </tr>
  <tr>
    <td align="center">Report in English</td>
    <td align="center">Report in Tamil</td>
    <td align="center">Letter to a telecom operator</td>
  </tr>
</table>

All samples: [report in English](docs/samples/report_en_v1.pdf) · [report in Tamil](docs/samples/report_ta_v1.pdf) · [bilingual telecom letter](docs/samples/letter_telecom_demo-telecom_both_v1.pdf) · [bank letter (DOCX)](docs/samples/letter_bank_900100200301_en_v1.docx) · [email draft](docs/samples/email_bank_900100200301_en_v1.txt)

## What it does

| Area | Features |
|---|---|
| **Evidence intake** | Read-only folder scan, SHA-256 of every file, CSV and Excel parsing only after the officer confirms, and a list of unreadable rows |
| **Call analysis** | Top contacts, night calls, busiest days, activity spikes, first and last calls, call forwarding |
| **Money trail** | Quick transfers, round amounts, who paid and who was paid, balances |
| **Joined evidence** | Calls close to transfers, phone-to-account links, one timeline, a profile of any number |
| **Across cases** | Shared handsets, accounts, phones and IPs in the officer's own cases, marked strong or weak |
| **Next steps** | Missing records found from the data, such as a statement that ends before a known payment |
| **Documents** | Investigation reports, telecom and bank letters, and email drafts in Tamil, English or both, as PDF, DOCX or TXT |
| **Accountability** | IO and Admin roles, screen lock, and a tamper-evident audit log |

## How it works

```mermaid
flowchart LR
    A[Evidence folder<br/>read-only] -->|scan and hash| B[Officer confirms files]
    B --> C[(PostgreSQL)]
    Q[Question in Tamil,<br/>English or Tanglish] --> L[Local model<br/>picks a check]
    L --> T[Fixed analysis tools]
    C --> T
    T --> R[Answer from templates<br/>with file and row]
    T --> D[Reports, letters,<br/>email drafts]
    R --> U[Audit log<br/>hash-chained]
    D --> U
```

**The model never writes an answer.** It only picks which check to run. PostgreSQL and Python work out the numbers, and fixed templates write the sentences. The model therefore cannot invent an amount, change a date or drop a citation.

| Risk | What stops it |
|---|---|
| Invented facts | The model cannot write answers or SQL. Questions the records cannot answer get "not available" |
| Evidence tampering | Files are opened read-only and hashed. Generated files never go into the evidence folder |
| Data leaks | No cloud services. The Admin cannot open cases, and one officer cannot see another's |
| Altered documents | Every document is hashed and versioned. A changed file is refused at download |
| Altered logs | Each audit entry carries the hash of the one before it. The app's database user cannot delete entries |
| Wrong legal advice | Law sections appear only when asked, marked as advisory until the Legal Cell verifies them |
| Blank official letters | If a required field is missing, nothing is created and the officer is asked for it |

Findings are **indicators to verify, not conclusions of guilt**.

## Checked results

- **302 automated tests** cover the analysis, privacy rules, citations, documents and roles. The demo evidence comes with an [answer key](evidence_demo), and results are compared with it.
- **50 of 51** test questions were sent to the right check by `qwen2.5:7b` running locally.
- On a case with **100,000 calls**, a report took about 9 seconds.

## Quick start

You need Python, PostgreSQL 16 and, for chat, [Ollama](https://ollama.com). Run everything from this folder.

**1. Install and create the database**

```bash
pip install -r requirements.txt

createdb -U postgres kavalan
psql -U postgres -d kavalan -f backend/db/schema.sql
psql -U postgres -d kavalan -f backend/db/migrations/002_auth_sessions.sql
psql -U postgres -d kavalan -f backend/db/migrations/003_file_intake.sql
psql -U postgres -d kavalan -f backend/db/migrations/004_statement_notes.sql
psql -U postgres -d kavalan -f backend/db/migrations/005_document_templates.sql
psql -U postgres -d kavalan -c "\password app_user"
```

If your database already exists, run only the migrations you have not run yet.

**2. Set up and start**

```bash
cp .env.example .env              # then fill in the password and the HMAC secret
python -m backend.create_admin    # first Admin account
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

**3. Download the model once, while online**

```bash
ollama pull qwen2.5:7b
```

After that, no internet is needed. To use another model, change `OLLAMA_MODEL` in `.env`. To run without a model, set `OLLAMA_MOCK=true`.

<details>
<summary><b>PDF files on Windows and Ubuntu</b></summary>

WeasyPrint needs the Pango libraries. Without them everything else works, and reports and letters are made as DOCX only.

On Windows:

1. Install [MSYS2](https://www.msys2.org/#installation) with the default options.
2. In the "MSYS2 UCRT64" shell: `pacman -S mingw-w64-ucrt-x86_64-pango`
3. Restart the backend and check: `python -m weasyprint --info`

If the libraries are still not found, run `set WEASYPRINT_DLL_DIRECTORIES=C:\msys64\ucrt64\bin` before starting the backend.

On Ubuntu: `sudo apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0`.

The Tamil and Latin fonts for PDFs are in `backend/docs/fonts` (SIL Open Font License). DOCX files use Nirmala UI, which Windows includes.
</details>

<details>
<summary><b>Run the tests</b></summary>

Tests use a temporary `kavalan_test` database, which is deleted afterwards:

```bash
export KAVALAN_TEST_SUPERUSER_URL="postgresql://postgres:<password>@localhost:5432/postgres"
python -m pytest backend/tests
```
</details>

## Try the demo case

The files are in [`evidence_demo`](evidence_demo). To make them again, run `python backend/data_gen.py`. To use other folders, set `KAVALAN_EVIDENCE_ROOTS` in `.env`.

After creating a case, scanning its folder and confirming the files, ask:

| Ask | Shows |
|---|---|
| `Top 5 contacts of 9000010001` | Call analysis with citations |
| `வங்கிப் பரிமாற்றங்களுக்கு அருகில் நடந்த அழைப்புகள் எவை?` | Calls matched to transfers |
| `Panam credit aagi 30 minutes kulla debit aana transactions kaattu` | Money moved out quickly |
| `What did they say on WhatsApp?` | No guessing |
| `What should I do next?` | Missing records |
| `create case summary report` | PDF and DOCX report |

## API guides

| Guide | Covers |
|---|---|
| [Login and Admin](docs/API_AUTH.md) | Sessions, roles, screen lock, audit log |
| [Cases and files](docs/API_CASES.md) | Case management, scanning, parsing |
| [Analysis](docs/API_ANALYSIS.md) | Analysis tools, timeline, cross-case graph |
| [Chat](docs/API_CHAT.md) | Questions, citations, answer types |
| [Documents](docs/API_DOCS.md) | Reports, letters, drafts, templates |

## Project structure

```text
backend/
  auth/  admin/      Login, roles, sessions, user management
  cases/  ingestion/ Cases, read-only scanner, parsers
  analysis/          Call, bank, timeline and cross-case checks
  chat/              Question routing, answer templates, citations
  docs/              Reports, letters, email drafts, fonts
  db/                Schema, migrations, models
  tests/             Automated tests
docs/                API guides, images, sample documents
evidence_demo/       Invented evidence with an answer key
```

## Status and limits

- This repository holds the backend and its API. The React frontend is a separate part that uses the API guides above.
- Scanned PDFs, images and phone backups are listed and hashed, but not read.
- Before real use, a Tamil speaker should review `backend/docs/wording.py`, and the Legal Cell should review `backend/chat/legal.py`.

## Contributor

<table><tr><td align="center">
  <a href="https://github.com/Raj-max-pixal">
    <img src="https://github.com/Raj-max-pixal.png?size=120" width="96" alt="Raj-max-pixal"><br><b>Raj-max-pixal</b>
  </a>
</td></tr></table>
