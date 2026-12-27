# Anti-Scope Creep — Product Specification (MVP)

## Summary

**Anti-Scope Creep** is an English-only web application for freelancers and small businesses. It reviews commercial contracts for six common risks that can lead to unpaid work, payment delays, loss of intellectual property, or disproportionate legal/financial exposure.

The MVP accepts one contract at a time as either:
- a PDF with extractable text,
- a plain-text `.txt` file, or
- pasted plain text.

The system validates the input, stores the extracted contract text and metadata, analyzes the contract asynchronously, stores individual risk findings, computes a contract-level risk summary, and generates a short negotiation email to the client when at least one `high` or `medium` risk is found.

The MVP uses a deterministic stub analyzer so the complete product workflow works end to end before real language-model analysis is introduced.

The MVP frontend also includes a **History Search** screen for natural-language questions over the user's contract history. In the MVP it runs against the frontend mock only; the real backend answers with a stub until the text-to-SQL agent phase (see [History Search](#5-history-search)).

Contract Details is a split-screen viewer: the contract text with findings highlighted in place, next to the risk cards and email. An author badge and a **Methodology & Privacy** dialog explain who built the product and how data is handled. Users can export a **counter-proposal report** (PDF/DOCX); the real backend generates the file, and the mock builds it in mock mode. Paid plans are a [later phase](#pro-tier-and-white-labeled-reports).

This document is also the input prompt for Lovable, which generates the React frontend. Everything the frontend needs (screens, data shapes, API operations, error codes, mock behavior) is specified here.

### Fixed technology decisions

- **Frontend:** React + TypeScript, generated in Lovable.
- **Frontend architecture:** all backend calls go through one service layer module, `src/services/api.ts`, with a real HTTP implementation and a complete mock implementation (see [Frontend architecture](#frontend-architecture-constraints-for-lovable)).
- **API contract:** `openapi.yaml`, derived from the frontend service layer and this specification.
- **Backend:** Python + FastAPI.
- **Dependencies:** `uv`.
- **Tests:** `pytest` (backend), `npm test` (frontend).
- **Database MVP:** in-memory store first, then SQLAlchemy + PostgreSQL.
- **Authentication:** email + password, JWT access token (HS256, 24 hours), one role (`user`).
- **Analysis MVP:** fixed deterministic stub analyzer.
- **Async execution MVP:** FastAPI `BackgroundTasks`, behind an analysis-runner interface, with a stale-analysis rule so a lost task never leaves a contract stuck in `analyzing` (see [Stale analysis rule](#stale-analysis-rule)).
- **Raw uploaded binary:** discarded immediately after text extraction; never persisted.

Hosting, CI/CD, database operations, the LLM provider setup, and the agent/observability layers are described in `docs/architecture.md`. This document stays the source of truth for product behavior; `docs/architecture.md` must not contradict it.

### Product constraints

- English contracts only.
- Maximum uploaded file size: **5 MB** (5,242,880 bytes).
- Maximum request body: **6 MB** for `POST /contracts`, **64 KB** for every other route; checked before authentication (`413 REQUEST_TOO_LARGE`). A contract upload takes one file and at most 5 form fields.
- Maximum PDF length: **50 pages** (`422 PDF_TOO_MANY_PAGES`). Text extraction stops once the text passes the 60,000-character limit.
- Maximum contract text length: **60,000 characters** after extraction/normalization (applies to files and pasted text; about 20 pages). The limit is set by the LLM provider's free-tier token limits, see `docs/architecture.md`.
- No OCR in the MVP; scanned/image-only PDFs are rejected.
- One contract per submission.
- Users see only contracts belonging to their authenticated account.

### Legal positioning

The Upload / Analyze and Contract Details screens and the footer of every exported report must display this disclaimer:

> Anti-Scope Creep uses automated AI analysis to identify potential commercial contract risks and does not constitute professional legal advice.

---

## Users and roles

### User

The MVP has exactly one application role: `user`. A **guest account** is a `user` without email and password, created for one analysis before registering and deleted after 24 hours unless claimed (see [Try before registering](#try-before-registering)).

A user can:
- register with email and password;
- log in and receive a JWT access token;
- log out by removing the token from browser storage;
- create and analyze contracts;
- view only their own contract history and contract details;
- rename their own contracts;
- retry analysis for their own contracts;
- delete their own completed/failed contracts;
- copy generated email drafts to the clipboard;
- export a counter-proposal report (PDF or DOCX) for their own analyzed contracts (mock only in the MVP);
- ask natural-language questions about their own contract history (mock only in the MVP).

There are no team/workspace roles, administrators, reviewers, or shared contracts in the MVP.

### Authentication

- Registration uses `EmailStr`-compatible email validation.
- Email is normalized (trimmed, lower-cased) and unique.
- Password length: **8 to 128 characters**. Login email: at most 254 characters.
- Passwords are stored only as secure password hashes using **bcrypt or Argon2**; never store plaintext passwords. The API never returns password hashes.
- Login issues a JWT access token signed with **HS256**.
- JWT lifetime: **24 hours**.
- Registration also returns an access token, so a new user is logged in immediately.
- No OAuth/social login.
- No email verification.
- No password reset.
- No refresh tokens.
- No token rotation.
- No server-side token revocation.

### Session expiry (global 401 interceptor)

The frontend service layer has one global handler for `401 Unauthorized` responses on protected calls (every call that sends a token). It:
1. clears the stored token;
2. shows the message `Your session has expired. Please log in again.`;
3. redirects to Login.

Failed login attempts (`POST /auth/login` returning `401 INVALID_CREDENTIALS`) are **not** handled by this interceptor; the Login form shows the error inline.

---

## User flows

### 1. Registration and login

1. User opens Login / Register.
2. User registers with email + password, or logs in.
3. Successful authentication returns a JWT access token and the user object.
4. Frontend stores the token in `localStorage` (key `asc_access_token`) and sends it as `Authorization: Bearer <token>` on protected calls.
5. After login or registration, the user is taken to Contract History.
6. On app load with a stored token, the frontend calls `GET /auth/me`; a `401` triggers the session-expiry handler.
7. Logout is client-side only: remove the token and return to Login.

Duplicate registration returns `409 Conflict` with `EMAIL_ALREADY_EXISTS`. The UI shows the message and offers a direct link to Login.

Wrong email or password returns `401` with `INVALID_CREDENTIALS`; the UI shows `Invalid email or password.`

### 2. Upload and automatic analysis

1. User opens Upload / Analyze.
2. User submits exactly one of:
   - a PDF file,
   - a `.txt` file, or
   - pasted text.
3. For pasted text, `title` is required.
4. For a file, `title` is optional and defaults to the original filename.
5. The request is sent as `multipart/form-data` to `POST /contracts`.
6. Backend validates file type, file size, extracted text length, English language, and PDF readability.
7. Backend reads the file in memory, extracts `source_text`, and discards the binary. Only metadata + `source_text` are stored.
8. Backend persists the contract with initial status `uploaded`, immediately changes it to `analyzing`, and schedules analysis with FastAPI `BackgroundTasks`.
9. `POST /contracts` returns `202 Accepted` with the new contract in status `analyzing`.
10. Frontend navigates to Contract Details and polls `GET /contracts/{id}` every **2 seconds**.
11. Polling stops when status becomes `done` or `failed`.
12. Polling also stops when its window ends without `done` or `failed`; see [Frontend polling](#frontend-polling).

### 3. Successful analysis

The analyzer returns zero or more findings plus an email draft when required.

On successful completion:
- findings are stored atomically together with the email draft;
- the one-to-one email draft is stored if at least one `high` or `medium` finding exists;
- if there are zero findings or only `low` findings, `email_draft` is `null`;
- `overall_risk_level` and severity counts are derived dynamically from findings;
- status becomes `done` and `analyzed_at` is updated.

If there are no findings, the UI displays:

> No high-risk clauses detected

### 4. Failed analysis

If risk extraction or email generation fails:
- the new analysis is not committed;
- contract status becomes `failed`;
- previous successful findings/email (from an earlier analysis of the same contract) remain intact;
- the UI shows an actionable error state with a `Retry Analysis` button.

### 5. Retry analysis ("keep until success")

`POST /contracts/{id}/retry` reuses the stored `source_text` and the same contract ID.

- status changes to `analyzing`;
- a new background task is scheduled;
- existing findings and email draft stay in the database, unchanged, while the new analysis runs;
- on success, previous findings/email are atomically replaced by the new result;
- if the new analysis fails, the previous successful results are preserved and status becomes `failed`.

If retry is called while status is `analyzing`, the API returns `409 Conflict` with `ANALYSIS_IN_PROGRESS`.

UI: `Retry Analysis` is shown when status is `failed`. It is not shown while `analyzing` (including after the polling timeout), because the API would reject it with `409`.

### 6. Contract history

1. After login, Contract History is the primary landing page.
2. Contracts are shown newest first (`created_at DESC`).
3. Each row/card shows title, input type, creation date, status, overall risk when done, View Details, and Delete.
4. History is server-side paginated (`page`, `page_size`; default 20, max 50).

### 7. Rename contract

1. User opens Contract Details.
2. User edits the title inline.
3. Frontend sends `PATCH /contracts/{id}` with the new title.
4. Title must be non-empty after trimming and at most **250 characters**.

### 8. Delete contract

A user can permanently delete a contract they own when status is `done` or `failed`.

- Findings and email draft are deleted through cascading foreign keys.
- No soft delete or trash/recovery.
- The UI asks for confirmation in an in-app dialog before deleting.
- Delete while `analyzing` returns `409 Conflict` with `CONTRACT_ANALYSIS_IN_PROGRESS`. The UI disables Delete for `analyzing` contracts and shows the error message if it happens anyway.
- A contract owned by another user is indistinguishable from a missing one: `404 Not Found`.

### 9. History Search (natural-language questions)

1. User opens History Search.
2. User types a question or clicks a quick-prompt chip.
3. Frontend sends `POST /query` with the question.
4. The result shows a short answer, a results table, and (collapsed by default) the SQL that produced it.
5. In the MVP the mock implementation answers from its seed data. The real backend returns `501 FEATURE_NOT_AVAILABLE` until the text-to-SQL agent phase; the UI then shows `History search is coming soon.`

### 10. Export a counter-proposal report

1. On Contract Details with results (`analyzed_at` not null), user picks `Export report` → `PDF` or `DOCX`.
2. Frontend sends `POST /contracts/{id}/export`; the browser downloads the returned file.
3. If the backend answers `501 FEATURE_NOT_AVAILABLE`, the UI shows `Report export is coming soon.` (the MVP backend did; it now generates the file).

---

## Screens

The authenticated app has a top navigation bar with: **History**, **New Analysis**, **History Search**, the author badge, a **Methodology & Privacy** link, the user's email, and **Log out**.

Every screen, including Login / Register, has:
- the **author badge** in the header: `Engineered by Vadim Vlasov | AI Engineer`, with an icon link to LinkedIn (`https://www.linkedin.com/in/vadim-vlasov-181503b6`). The shipped frontend links to no source repository. Links open in a new tab (`rel="noopener noreferrer"`). On narrow screens it may shorten to `Vadim Vlasov`;
- a **footer** with the build version (`sha-<7 hex>` of the deployed commit, `local` in local builds) and a `Methodology & Privacy` link. Both links open the [Methodology & Privacy dialog](#6-methodology--privacy-dialog).

### 1. Login / Register

Purpose: authentication.

Required UI:
- Tabs Register (opened first) and Login; texts in [Login copy](#login-copy).
- Fields: email, password (Register: password min 8 characters, shown as a hint).
- Client-side validation feedback (invalid email, short password).
- `EMAIL_ALREADY_EXISTS`: message plus a link/button that switches to Login.
- `INVALID_CREDENTIALS`: inline `Invalid email or password.`
- Session-expired banner `Your session has expired. Please log in again.` when redirected here by the 401 handler.
- In mock mode, a small hint with the demo credentials (see [Mock seed data](#mock-seed-data)).

No account-management screens (see [Authentication](#authentication)).

### 2. Contract History

Purpose: primary authenticated home/document hub.

Each contract item shows:
- `title`;
- input type: `PDF`, `TXT`, or `Text` (pasted text is identified by an empty `filename`);
- `created_at` (local date/time);
- status badge: `analyzing` (with spinner), `done`, or `failed`;
- overall risk badge (`high` red, `medium` amber, `low` green) when status is `done`;
- View Details;
- Delete (disabled while `analyzing`).

Sorting: `created_at DESC` (newest first), done by the server.

Pagination controls: previous/next plus current page and total pages, driven by `page`, `page_size`, `total_pages`, `total_count` from the API. Default page size 20 (min 1, max 50).

Empty state: `No contracts yet` with a button to New Analysis.

A primary `New Analysis` button is always visible.

No filters or search controls on this screen (questions go to History Search).

### 3. Upload / Analyze

Purpose: submit exactly one contract.

Input options (tabs or segmented control):
- **Upload file:** drag-and-drop area plus file picker; accepts `.pdf` and `.txt`.
- **Paste text:** textarea with a live character counter (`N / 60,000`).

Fields:
- **Goal question**, shown first, above the input options: `What are you doing with this contract?` Four single-tap choices: `Before signing` (`before_signing`), `Negotiating terms` (`negotiating`), `Already signed` (`already_signed`), `Just curious` (`just_curious`). Nothing is preselected; the question may be skipped. It is part of this screen: no extra step, no animation. See [Contract goal](#contract-goal).
- `title` input. Required for pasted text. Optional for files; when empty, the filename is used. Max 250 characters.

Client-side checks before submitting (the server re-validates everything):
- exactly one input source;
- file extension `.pdf` or `.txt`;
- file size ≤ 5 MB;
- pasted text 1–60,000 characters;
- title present for pasted text, ≤ 250 characters.

Helper text lists the limits: `PDF or TXT, up to 5 MB and 60,000 characters. English only. Scanned PDFs are not supported.`

On submit: disable the button, show progress, and on `202` navigate to Contract Details of the new contract. On error, show the error `message` from the API next to the form.

The legal disclaimer must be visible on this screen.

### 4. Contract Details

Purpose: display the result of a single analysis next to the contract text it came from.

Header:
- editable title (inline edit, save on Enter/blur, cancel on Escape);
- input type, created date, `analyzed_at` when present;
- status badge;
- `Export report` menu with `PDF` and `DOCX` (enabled only when `analyzed_at` is not null; see [Export controls](#export-controls));
- Delete button (disabled while `analyzing`).

#### Split layout

- **Left: Contract Reader** — the full `source_text` with findings highlighted. Always shown, whatever the status.
- **Right: Risk panel** — the state panels below, then Risk Summary, Findings, and Client Email.

At **1024 px and wider** the panels sit side by side (left ~55%), each scrolling independently. Below 1024 px they stack, Risk panel first; scroll sync then scrolls the page.

State handling (Risk panel):
- `analyzing`: progress/loading panel `Analyzing contract…` and automatic polling every 2 seconds. When the polling window ends: `Analysis is taking longer than expected` plus `Check again`.
- `failed`: error panel `Analysis failed. Please try again.` plus `Retry Analysis`.
- Per-analyzer texts: [Analysis states and limits](#analysis-states-and-limits).
- `done`: the sections below.

When status is `analyzing` or `failed` but results from an earlier successful analysis exist (`analyzed_at` is not null), the sections below and the highlights are still shown under a notice `Showing results from the previous analysis on <analyzed_at>.`

#### Contract Reader and highlights

- `source_text` is rendered read-only as plain text with line breaks preserved, never as HTML or Markdown.
- A finding with non-null offsets highlights `source_text[start_char:end_char]` (offsets are Unicode code points, see the `Finding` type). Backgrounds: `high` soft red `#FEE2E2`, `medium` soft amber `#FEF3C7`, `low` soft blue `#E0F2FE` (dark mode: darker equivalents, readable contrast). Risk badges keep their own colors.
- Overlapping highlights take the color of the most severe finding.
- A finding with `null` offsets has no highlight; its card notes `Not located in the contract text`.
- Highlights are keyboard-focusable buttons (Enter/Space) labeled `<category label>, <risk level> risk`.
- Filter toggle: `Show all risks` (default) / `High & medium only`. It hides low-risk highlights and low-risk cards together; Risk Summary counts do not change. Not persisted.
- When the filter hides every finding, the Findings list shows `No high- or medium-risk findings. Low-risk findings are hidden by the filter.` instead of an empty list.

#### Scroll sync

- **Clicking a finding card** smoothly scrolls the Contract Reader to its highlight and pulses a border around it for ~1.5 s.
- **Clicking a highlight** smoothly scrolls the Risk panel to its card. On overlaps it picks the most severe finding (ties: first listed).
- The clicked finding is marked selected in both panels; one at a time.
- With `prefers-reduced-motion`: no smooth scroll, a static outline instead of the pulse.

#### Risk Summary

- overall risk level badge;
- high / medium / low finding counts;
- the goal line, when the contract has a `goal` (see [Contract goal](#contract-goal)).

Overall risk is derived, not stored: `high > medium > low`.

#### Findings

Flat list sorted `high -> medium -> low`.

Each finding card shows:
- category label (see [Clause categories](#clause-categories-with-examples));
- risk level badge;
- exact quoted clause text (styled as a quote);
- concise plain-English explanation;
- `Not located in the contract text` when its offsets are `null`.

The proposed counter-clause (`suggested_change`) is not shown on the card; it appears in the exported report.

Multiple findings are allowed in the same category.

If there are no findings: `No high-risk clauses detected`.

#### Client Email

Visible only when `email_draft` is not `null` (at least one `high` or `medium` finding).

Shows:
- subject;
- read-only body (preserve line breaks and bullets);
- `Copy to Clipboard` button, which copies `Subject: <subject>\n\n<body>` and shows a `Copied` toast.

No in-app editing or regeneration.

The email must:
- use a short, polite opening;
- contain one bullet per `high` and `medium` finding, and none for `low` findings;
- explain each issue in plain English;
- propose a constructive contract modification for each issue;
- use neutral wording such as `the agreement` and `the relevant clause`;
- never mention AI analysis, internal risk levels, or numeric scores;
- never invent project or party names.

#### Export controls

- `Export report` (`PDF` / `DOCX`) is disabled with the tooltip `Export is available after the first successful analysis.` while `analyzed_at` is `null`, and shows a spinner while an export runs.
- On success the file downloads under the API's filename. On `501 FEATURE_NOT_AVAILABLE` show `Report export is coming soon.`; on other errors the API `message`.

The legal disclaimer must be visible on this screen.

### 5. History Search

Purpose: ask natural-language questions about the user's own contract history.

Layout:
- question input (1–500 characters) with an `Ask` button; Enter submits;
- quick-prompt chips above the input. Clicking a chip fills the input and submits. Chips:
  - `Which contracts had uncapped liability this month?`
  - `How many high-risk findings did I get in the last 30 days?`
  - `Which contracts have payment terms longer than 30 days?`
  - `List contracts where IP transfers before payment.`
  - `Which contracts allow unlimited revisions?`
- result panel:
  - `answer` as a short paragraph;
  - results table built from `columns` and `rows` (a `contract_id` column, if present, renders the contract title as a link to Contract Details);
  - `Showing first N rows` note when `truncated` is true;
  - collapsible `Show SQL` section with the `sql` string (monospace, read-only);
- empty result: the answer text plus `No matching contracts.`;
- clarification (`sql` is `null`): show only the `answer` text (a clarifying question), no table and no `Show SQL`;
- a session-local list of the last 5 questions below the input (not persisted to the server).

Error states:
- `501 FEATURE_NOT_AVAILABLE`: `History search is coming soon.` with the chips still visible;
- `422 QUERY_NOT_SUPPORTED` / `422 QUERY_TOO_EXPENSIVE`: show the API `message` next to the input, keep the question so the user can rephrase;
- other errors: show the API `message`.

### 6. Methodology & Privacy dialog

Purpose: who built the product, how the analysis works, what happens to contract data. Every statement must be true of the running system.

A modal dialog (a drawer on narrow screens) opened from the header and footer links; closes on Escape, the close button, or a click outside. No API call. Copy:

**About the author**

> Anti-Scope Creep is designed and built by Vadim Vlasov, an ML engineer with five years of production computer vision at Agro Software (fieldstat.ai): field boundary segmentation on Sentinel-2 imagery across five countries, with pipeline stages running on Airflow and AWS. Before that, thirteen years of R&D in in-line inspection of gas pipelines. Now focused on LLM applications: RAG, agents, and evaluation.

followed by the LinkedIn link from the author badge.

**How the analysis works**

> Anti-Scope Creep checks contracts for six risks common in freelance work: scope creep, unlimited revisions, one-sided termination, IP transfer before payment, uncapped liability, and long payment terms.
>
> Three of them relate to clause types in CUAD (Contract Understanding Atticus Dataset), a public dataset of commercial contracts labeled with 41 legal clause categories: uncapped liability and liability caps, termination for convenience, and IP ownership assignment. Scope creep, revisions, and payment terms are additions specific to freelance contracts. Anti-Scope Creep is not evaluated against the CUAD benchmark.
>
> A clause is flagged only when an explicit provision creates the risk. If a clause does not clearly meet a category's threshold, no finding is produced. Severity follows a fixed matrix: for example, payment within 45–60 days is medium risk, and 90 days or more is high risk.
>
> Automated analysis can miss risks or flag them incorrectly. It is not legal advice.

While the MVP stub analyzer is active, this section starts with:

> This version uses a demonstration analyzer that returns the same sample findings for every contract. The rules below describe the analyzer that replaces it.

**Your data**

> - Uploaded files are read in memory. The original PDF or TXT file is discarded right after its text is extracted and is never stored.
> - The extracted contract text is stored in your account so you can return to the results. Only you can see your contracts.
> - Deleting a contract removes its text, findings, and email draft from the application database.
> - Your contract text is not used to train AI models.
> - In this version, contract text is not sent to any third-party AI provider.

The dialog must not claim that contract text is never stored, that it is anonymized, or that the analysis cannot be wrong. The texts that change when the LLM analyzer is enabled are listed in [LLM analyzer (Groq)](#llm-analyzer-groq) and [Local model analyzer](#local-model-analyzer).


### 7. AI data policy page (`/privacy`)

Purpose: the AI data policy, readable without signing in, so every `AI data policy` link (landing footer, Upload / Analyze, the Methodology & Privacy dialog) stays on the site.

- Route `/privacy`, public, no API call. Header with the author badge and a `Log in` link, the footer with the build version.
- The text is the user-facing part of `docs/ai-data-policy.md`, which stays the source; every line of the page is quoted verbatim from it, and a test checks that. It shows the sections for the active analyzer (`Groq`, the local model or the stub), the placeholder rules, what the application stores, and accuracy.
- Links from the dialog close it and open the page.
- Security headers (issue #189): the built site sends a `Content-Security-Policy` (`connect-src` limited to `'self'` and the backend origin, inline scripts only by hash), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` (and `frame-ancestors 'none'`) and `Referrer-Policy: strict-origin-when-cross-origin`, on Cloudflare (`_headers`) and in the compose frontend (nginx).

---

## Data model (with field types and validation limits)

The initial implementation may use an in-memory repository, but the model must match the relational shape below so it can migrate to SQLAlchemy + PostgreSQL without changing product semantics.

### `users`

| Field | Type | Validation / limit | Notes |
|---|---|---|---|
| `id` | UUID | required, unique | Primary key. |
| `email` | string / `EmailStr` | required except for a guest account, normalized, max 254 characters, unique | Login identifier. `null` for a guest account. |
| `password_hash` | string | required except for a guest account, max 255 characters | Bcrypt/Argon2 hash only; never exposed via API. `null` for a guest account. |
| `is_guest` | boolean | required, default `false` | `true` until the guest account is claimed by registering ([Try before registering](#try-before-registering)). |
| `role` | enum | exactly `user` | Single role in MVP. |
| `created_at` | datetime (UTC) | required | Creation timestamp. |

### `contracts`

| Field | Type | Validation / limit | Notes |
|---|---|---|---|
| `id` | UUID | required, unique | Primary key. |
| `user_id` | UUID | required | FK to `users.id`. All reads/writes must enforce ownership. Not exposed via API. |
| `filename` | string | max 255 characters; empty string `""` for pasted text | Original filename; never treated as trusted path data. |
| `title` | string | required, 1–250 characters after trimming | User-editable. File uploads default to filename; pasted text requires user input. |
| `file_type` | enum | `pdf` or `txt` | Pasted text uses `txt`. |
| `file_size` | integer bytes / nullable | `0..5,242,880`; `null` for pasted text | Size of the uploaded file; the file itself is not persisted. |
| `source_text` | text | required, 1–60,000 characters after extraction/normalization | Full extracted/pasted contract text. Returned only in `ContractDetail` (Contract Reader); never in list responses. |
| `status` | enum | `uploaded`, `analyzing`, `done`, `failed` | State machine defined below. |
| `created_at` | datetime (UTC) | required | Creation timestamp. |
| `updated_at` | datetime (UTC) | required | Updated on every contract mutation/status change. |
| `analyzed_at` | datetime (UTC) / nullable | null until first successful analysis; updated on each successful analysis | A failed retry keeps the previous successful timestamp. |
| `analysis_started_at` | datetime (UTC) / nullable | set every time the contract enters `analyzing` | Used by the stale-analysis rule. Not exposed via API. |
| `analysis_run_id` | UUID / nullable | new value every time the contract enters `analyzing` | Identifies the current analysis run; a background task may commit only if it still owns the current run. Not exposed via API. |
| `analysis_resumes` | integer | default `0`; reset to `0` every time the contract enters `analyzing` by an upload or a retry | How many times in a row a start of the backend took the interrupted analysis up again (see [Stale analysis rule](#stale-analysis-rule)). Internal. Not exposed via API. |

| `goal` | enum / nullable | `before_signing`, `negotiating`, `already_signed`, `just_curious`, or `null` | The user's answer to the goal question at upload. `null` when skipped. Never changes after creation, not even on retry. |

#### Contract derived fields (not stored)

Calculated from `risk_findings`:

- `overall_risk_level`: `high` if any high finding; else `medium` if any medium finding; else `low`.
- `high_count`
- `medium_count`
- `low_count`

For a successful analysis with zero findings, `overall_risk_level` is `low` and all counts are zero. Before the first successful analysis (`analyzed_at` is null) there is no risk summary.

### `risk_findings`

| Field | Type | Validation / limit | Notes |
|---|---|---|---|
| `id` | UUID | required, unique | Primary key. |
| `contract_id` | UUID | required | FK to `contracts.id`, cascade on delete. |
| `category` | enum | one of the six category IDs | See Clause categories. |
| `risk_level` | enum | `low`, `medium`, `high` | Must conform to the deterministic severity matrix. |
| `quoted_text` | text | required, 1–10,000 characters | Exact text selected from the analyzed contract content. |
| `explanation` | text | required, 1–2,000 characters | Short, plain-English explanation. |
| `suggested_change` | text | required, 1–2,000 characters | Proposed counter-clause: replacement wording the freelancer can offer for the quoted clause. Same wording rules as the email (neutral, no invented names, no mention of AI or risk levels). Used in the exported report. |
| `start_char` | integer / nullable | `0 ≤ start_char < end_char`; `null` together with `end_char` | Start of the quoted passage in `source_text`. See [Finding offsets](#finding-offsets). |
| `end_char` | integer / nullable | `end_char ≤` length of `source_text`; `null` together with `start_char` | End of the quoted passage (exclusive). |

Multiple findings per category are explicitly allowed.

### `email_drafts`

| Field | Type | Validation / limit | Notes |
|---|---|---|---|
| `id` | UUID | required, unique | Primary key. |
| `contract_id` | UUID | required, unique | One-to-one FK to `contracts.id`, cascade on delete. |
| `subject` | string | required, 1–200 characters | Read-only in MVP UI. |
| `body` | text | required, 1–5,000 characters | Read-only in MVP UI. Plain text; bullets use `- `. |
| `created_at` | datetime (UTC) | required | Creation timestamp. |

An email draft exists only when at least one finding has risk level `high` or `medium`.

### Referential behavior

- `users 1:N contracts`.
- `contracts 1:N risk_findings` with `ON DELETE CASCADE`.
- `contracts 1:1 email_drafts` with `ON DELETE CASCADE`.
- A user may access only rows reachable through their own `user_id`.

### Original uploaded binary

The original PDF/TXT binary is not persisted. The backend:
1. reads the file in memory;
2. validates it;
3. extracts/loads text;
4. discards the raw binary;
5. stores metadata + `source_text` only.

No S3, object storage, or BLOB column is required for MVP.

---

## API data shapes

These are the JSON shapes the frontend works with. They are written as TypeScript types for Lovable; `openapi.yaml` must describe the same shapes.

Conventions:
- All IDs are UUID strings.
- All timestamps are ISO 8601 strings in UTC (e.g. `2026-09-29T10:15:00Z`).
- JSON field names are `snake_case`.
- Nullable fields are always present with `null`, never omitted.

```ts
type RiskLevel = "high" | "medium" | "low";

type ContractStatus = "uploaded" | "analyzing" | "done" | "failed";

type ContractGoal = "before_signing" | "negotiating" | "already_signed" | "just_curious";

type RiskCategory =
  | "scope_creep"
  | "unlimited_revisions"
  | "one_sided_termination"
  | "ip_transfer_before_payment"
  | "uncapped_liability"
  | "unfavorable_payment_terms";

interface User {
  id: string;
  email: string;
  role: "user";
  created_at: string;
}

interface AuthResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;          // seconds, 86400
  user: User;
}

interface RiskSummary {
  overall_risk_level: RiskLevel;
  high_count: number;
  medium_count: number;
  low_count: number;
}

interface ContractSummary {
  id: string;
  title: string;
  filename: string;            // "" for pasted text
  file_type: "pdf" | "txt";
  file_size: number | null;    // null for pasted text
  status: ContractStatus;
  created_at: string;
  updated_at: string;
  analyzed_at: string | null;
  overall_risk_level: RiskLevel | null; // null until first successful analysis
  goal: ContractGoal | null;   // null when the question was skipped
}

interface Finding {
  id: string;
  category: RiskCategory;
  risk_level: RiskLevel;
  quoted_text: string;
  explanation: string;
  suggested_change: string;    // proposed counter-clause, used in the exported report
  start_char: number | null;   // offsets into source_text in Unicode code points;
  end_char: number | null;     // both null when the quote was not located
}

interface EmailDraft {
  id: string;
  subject: string;
  body: string;
  created_at: string;
}

interface ContractDetail extends ContractSummary {
  source_text: string;              // full contract text for the Contract Reader
  risk_summary: RiskSummary | null; // null until first successful analysis
  findings: Finding[];              // sorted high -> medium -> low; [] until first success
  email_draft: EmailDraft | null;
}

interface ContractPage {
  items: ContractSummary[];
  total_count: number;
  page: number;
  page_size: number;
  total_pages: number;         // 0 when total_count is 0
}

interface HistoryQueryResult {
  question: string;
  answer: string;
  sql: string | null;          // null when the question needed clarification
  columns: string[];
  rows: (string | number | null)[][];
  row_count: number;
  truncated: boolean;          // true when the server row limit (100) was hit
}

type ExportFormat = "pdf" | "docx";

interface ExportReportRequest {
  format: ExportFormat;
}

interface ApiError {
  error: {
    code: string;              // UPPER_SNAKE_CASE, see Error handling
    message: string;           // user-friendly, safe to show in the UI
  };
}
```

`ContractDetail` findings, risk summary, and email draft always reflect the **last successful** analysis, whatever the current status is. `source_text` is returned only in `ContractDetail`, never in `ContractSummary` list items. `user_id`, `analysis_started_at`, `analysis_run_id`, and `analysis_resumes` are never returned.

In `HistoryQueryResult`, `sql` is `null` when no query was executed (the question needed clarification); `columns` and `rows` are then empty and `answer` holds the clarifying question.

---

## API operations

Base URL comes from `VITE_API_URL`. All paths below are relative to it. Every path except `POST /auth/register` and `POST /auth/login` requires `Authorization: Bearer <token>`.

| # | Operation | Method + path | Request | Success | Errors |
|---|---|---|---|---|---|
| 1 | Register | `POST /auth/register` | JSON `{ email, password }` | `201` `AuthResponse` | `409 EMAIL_ALREADY_EXISTS`, `422 VALIDATION_ERROR`, `429 TOO_MANY_ATTEMPTS` |
| 2 | Login | `POST /auth/login` | JSON `{ email, password }` | `200` `AuthResponse` | `401 INVALID_CREDENTIALS`, `422 VALIDATION_ERROR`, `429 TOO_MANY_ATTEMPTS` |
| 3 | Current user | `GET /auth/me` | — | `200` `User` | `401 UNAUTHORIZED` |
| 4 | Create + analyze contract | `POST /contracts` | `multipart/form-data`: `file?`, `text?`, `title?`, `goal?` | `202` `ContractDetail` (status `analyzing`) | `422` input/file errors (see table below) |
| 5 | List contracts | `GET /contracts?page=1&page_size=20` | query params | `200` `ContractPage` | `422 VALIDATION_ERROR` |
| 6 | Get contract | `GET /contracts/{id}` | — | `200` `ContractDetail` | `404 CONTRACT_NOT_FOUND` |
| 7 | Rename contract | `PATCH /contracts/{id}` | JSON `{ title }` | `200` `ContractDetail` | `404 CONTRACT_NOT_FOUND`, `422 VALIDATION_ERROR` |
| 8 | Retry analysis | `POST /contracts/{id}/retry` | — | `202` `ContractDetail` (status `analyzing`) | `404 CONTRACT_NOT_FOUND`, `409 ANALYSIS_IN_PROGRESS` |
| 9 | Delete contract | `DELETE /contracts/{id}` | — | `204` no body | `404 CONTRACT_NOT_FOUND`, `409 CONTRACT_ANALYSIS_IN_PROGRESS` |
| 10 | History query | `POST /query` | JSON `{ question }` | `200` `HistoryQueryResult` | `501 FEATURE_NOT_AVAILABLE` (real backend in MVP), `422 VALIDATION_ERROR`, `422 QUERY_NOT_SUPPORTED`, `422 QUERY_TOO_EXPENSIVE` |
| 11 | Export report | `POST /contracts/{id}/export` | JSON `ExportReportRequest` `{ format }` | `200` file (PDF or DOCX) | `404 CONTRACT_NOT_FOUND`, `409 NO_ANALYSIS_RESULTS`, `422 VALIDATION_ERROR`, `501 FEATURE_NOT_AVAILABLE` (real backend in MVP) |

Logout is client-side only and has no API operation.

Any protected operation can also return `401 UNAUTHORIZED`.

### Operation details

**`POST /contracts`**
- Exactly one of `file` or `text` must be present; otherwise `422 INVALID_CONTRACT_INPUT`.
- `file`: `.pdf` or `.txt`, ≤ 5 MB. Extension, MIME type, and file signature are all checked.
- `text`: 1–60,000 characters after normalization.
- `title`: required when `text` is used; optional for `file` (defaults to the filename); 1–250 characters after trimming.
- `goal`: optional; one of the `ContractGoal` values. Any other value returns `422 VALIDATION_ERROR`. An empty field counts as absent. See [Contract goal](#contract-goal).
- The binary is discarded right after text extraction.
- The response is the new contract with `status: "analyzing"`, `analyzed_at: null`, `risk_summary: null`, `findings: []`, `email_draft: null`.

**`GET /contracts`**
- `page`: integer ≥ 1, default 1.
- `page_size`: integer 1–50, default 20.
- Out-of-range values return `422 VALIDATION_ERROR`.
- A `page` beyond `total_pages` returns an empty `items` list.
- Sorted by `created_at DESC`.

**`POST /contracts/{id}/retry`**
- Allowed when status is `done` or `failed`.
- Reuses the stored `source_text`.
- Keeps current findings and email draft until the new analysis succeeds.

**`DELETE /contracts/{id}`**
- Allowed when status is `done` or `failed`.
- Permanently deletes the contract with its findings and email draft.

**`POST /query`**
- `question`: 1–500 characters after trimming.
- MVP real backend: validates auth and input, then returns `501 FEATURE_NOT_AVAILABLE` with message `History search is coming soon.`
- MVP mock: returns a `HistoryQueryResult` built from the mock's own data (see [Mock behavior](#mock-behavior)).
- Later phase: implemented by the guarded text-to-SQL agent; the response shape does not change. This endpoint is the **only** entry point to history querying: the MCP server calls it too (see [Agent/MCP layer](#agentmcp-layer)).

**`POST /contracts/{id}/export`**
- Body: `{ "format": "pdf" | "docx" }`. Unknown fields or another format return `422 VALIDATION_ERROR`.
- Allowed in any status once `analyzed_at` is not null; the report reflects the last successful analysis. Without results: `409 NO_ANALYSIS_RESULTS`.
- Success: `200` with the file as the body (not JSON):
  - `Content-Type: application/pdf` or `application/vnd.openxmlformats-officedocument.wordprocessingml.document`;
  - `Content-Disposition: attachment; filename="<name>"`, where `<name>` is `<title> - Counter-proposal.<pdf|docx>`. In the title part, every character other than ASCII letters, digits, space, `.`, `_`, and `-` is replaced with `_`, and it is cut to 100 characters.
- Errors use the usual JSON envelope.
- Real backend: validates auth, input, and ownership, then generates the file (see [Backend report export](#backend-report-export)). The MVP backend returned `501 FEATURE_NOT_AVAILABLE` with message `Report export is coming soon.`
- MVP mock: builds the file (see [Mock behavior](#mock-behavior)).
- Later phase: the backend generates the file; the request and response do not change (see [Backend report export](#backend-report-export)).

Report content, in order (A4 portrait; the DOCX holds the same content as editable text and tables):
1. **Header:** contract title, `Analyzed <analyzed_at>`, `Exported <export time>`, and the overall risk level. There is no numeric score.
2. **Executive Summary:** a table with one row each for High, Medium, and Low and their finding counts, plus a Total row, followed by the sentence `Overall risk: <High|Medium|Low>.`
3. **Protocol of Disagreements:** a three-column table, one row per `high` and `medium` finding, sorted `high -> medium` and then in findings order:

   | Client's Original Clause | Identified Risk & Explanation | Proposed Counter-Clause |
   |---|---|---|
   | `quoted_text` | category label and risk level (e.g. `Uncapped liability (High)`), then `explanation` | `suggested_change` |

   `low` findings are counted in the summary but not listed, as in the email. Without `high`/`medium` findings, the section says `No clauses require negotiation.`
4. **Client Cover Letter:** the email draft subject and body, line breaks and bullets preserved. Left out when `email_draft` is `null`.

Every page footer shows `Generated by Anti-Scope Creep` and the legal disclaimer.

### Frontend polling

While a contract is `analyzing`, the frontend polls `GET /contracts/{id}` every **2 seconds**.

Polling stops on:
- `done`;
- `failed`;
- the end of the polling window (5 minutes; 15 with the local model);
- leaving the Contract Details screen.

On timeout the UI shows `Analysis is taking longer than expected` and `Check again`, which fetches once and restarts polling if still `analyzing`. A retry starts a new window.

### Ownership behavior

For any contract operation on a contract the authenticated user does not own, return `404 Not Found` with `CONTRACT_NOT_FOUND`, never `403 Forbidden`. The response must be identical to the response for a contract ID that does not exist.

This applies to get, rename, retry, delete, and export. List and history queries only ever include the authenticated user's contracts.

### API implementation constraints

- Use FastAPI request/response schemas with Pydantic validation.
- Generate/maintain `openapi.yaml` from this specification and the frontend service layer.
- Keep the frontend independent of backend implementation details by using the service layer.
- The mock service must reproduce the same response shapes, status codes, error codes, and state transitions as the real API.

---

## Frontend architecture constraints (for Lovable)

### Single service layer

- `src/services/api.ts` is the **only** module that components, pages, and hooks import to talk to the backend. No `fetch`, `axios`, or URL building anywhere else.
- `api.ts` defines:
  - the TypeScript types from [API data shapes](#api-data-shapes);
  - an `ApiClient` interface with one method per API operation (`register`, `login`, `getMe`, `logout`, `createContract`, `listContracts`, `getContract`, `renameContract`, `retryAnalysis`, `deleteContract`, `queryHistory`, `exportReport`);
  - `exportReport(id, format)` resolves to `{ blob: Blob; filename: string }`, the filename taken from `Content-Disposition`; the UI turns it into a download;
  - an `ApiError` class carrying `status`, `code`, and `message` parsed from the error envelope;
  - the HTTP implementation of `ApiClient`;
  - token storage helpers (`localStorage` key `asc_access_token`);
  - the global 401 handler described in [Session expiry](#session-expiry-global-401-interceptor);
  - the exported `api` instance, chosen by environment.
- The mock implementation and its seed data may live in `src/services/mock/`, imported only by `api.ts`.
- Environment variables:
  - `VITE_USE_MOCK` — `true` uses the mock, `false` (default) uses HTTP;
  - `VITE_API_URL` — backend base URL for the HTTP client, e.g. `http://localhost:8000`.
- Provide `.env.example` with both variables.

### Mock behavior

The mock is a complete, realistic, in-memory implementation of `ApiClient`, so the whole frontend runs interactively without a backend.

- Same response shapes, status codes, and error codes as the real API, thrown as `ApiError`.
- Simulated latency of 300–800 ms per call.
- Data lives in memory and resets on page reload; the token persists in `localStorage`. After a reload, a mock token is still accepted for the seeded demo user.
- Auth: register/login with the same validation rules; issues a fake token string; expired/unknown tokens produce `401 UNAUTHORIZED`.
- Ownership: contracts of another user return `404 CONTRACT_NOT_FOUND`.
- Upload validation: exactly one input, `.pdf`/`.txt` extension, ≤ 5 MB, ≤ 60,000 characters, title rules. The mock does not read files: a file's `source_text` is a short sample agreement containing the three stub fixture quotes. Pasted text is stored as typed.
- Analysis simulation: a new or retried contract stays `analyzing` for about 5 seconds, then becomes `done` with the [stub analyzer fixture](#mvp-stub-analyzer). Offsets: first exact occurrence of `quoted_text` in `source_text`, else `null`.
- Export: builds an openable PDF/DOCX with the [report content](#operation-details) as plain text and simple tables, named per the API rule; `409 NO_ANALYSIS_RESULTS` without results. Never `501`.
- Test triggers (mock only), matched in pasted text or filename:
  - `simulate-failure` → analysis ends in `failed`;
  - `simulate-slow` → stays `analyzing` indefinitely, to exercise the 5-minute timeout;
  - `simulate-non-english` → upload rejected with `422 UNSUPPORTED_LANGUAGE`;
  - `simulate-scanned` → upload rejected with `422 PDF_TEXT_EXTRACTION_FAILED`.
- History query test triggers (mock only), matched in the question:
  - `simulate-unsupported` → `422 QUERY_NOT_SUPPORTED`;
  - `simulate-expensive` → `422 QUERY_TOO_EXPENSIVE`;
  - `simulate-clarify` → `200` with `sql: null` and a clarifying question as `answer`.
- Retry and delete return `409` while `analyzing`, exactly like the real API.
- Retry keeps previous findings/email until the new run succeeds; a retry that fails keeps them.
- History query: answers each quick-prompt chip from the current in-memory data (e.g. counts and lists of the user's findings by category and date range), with a plausible `sql` string. For other questions it matches category keywords (`liability`, `payment`, `revision`, `scope`, `termination`, `IP`/`intellectual property`) and time words (`this month`, `last 30 days`); if nothing matches, it returns an empty result with the answer `I could not map this question to your contract history. Try one of the examples.`

### Mock seed data

Demo account: `demo@example.com` / `password123`.

A second account `other@example.com` / `password123` owns one contract, so ownership (`404`) can be tested by pasting its contract ID into the URL.

The demo account starts with **23 contracts**, so pagination is visible at the default page size of 20. Dates are relative to "now" when the mock starts.

| # | Title | Input | Status | Created | Findings | Email |
|---|---|---|---|---|---|---|
| 1 | `Illustration License Agreement.pdf` | PDF | `analyzing` → `done` after ~5 s | now | stub fixture on completion | yes |
| 2 | `Website Redesign Agreement.pdf` | PDF | `done` | 2 days ago | stub fixture (1 high, 1 medium, 1 low) | yes |
| 3 | `Brand Identity SOW.txt` | TXT | `done` | 5 days ago | 1 medium `unfavorable_payment_terms` (Net 45), 1 low `scope_creep` | yes |
| 4 | `Mobile App Maintenance Contract.pdf` | PDF | `done` | 9 days ago | 1 low `one_sided_termination` | no (`null`) |
| 5 | `Copywriting Retainer` | Text | `done` | 12 days ago | none → `No high-risk clauses detected` | no (`null`) |
| 6 | `Consulting Agreement Q3.pdf` | PDF | `failed` | 15 days ago | none (never succeeded) | no |
| 7 | `Video Production Contract.pdf` | PDF | `failed` | 18 days ago | previous success kept: 1 high `ip_transfer_before_payment` | yes |
| 8–23 | Varied realistic titles (e.g. `Logo Design Agreement.pdf`, `SEO Services Contract.txt`, `Data Migration SOW.pdf`) | mixed | `done` | spread over the last 90 days | deterministic mix across all six categories and all levels, including at least two `uncapped_liability` findings this month | when high/medium exist |

All quoted clauses, explanations, and suggested changes in the seed are realistic English contract language, consistent with the category examples below.

Every seeded contract has a realistic `source_text`: a short agreement (parties, scope, fees, term, and signature sections) that contains each of its findings' `quoted_text` verbatim among neutral clauses. Seeded findings therefore always have offsets.

---

## Clause categories with examples

Detection is based on a **strict contractual trigger**: flag a category only when an explicit provision creates that risk. If a clause does not clearly meet the category threshold, produce **no finding** rather than guessing.

| Category ID | UI label |
|---|---|
| `scope_creep` | Scope ambiguity / scope creep |
| `unlimited_revisions` | Unlimited revisions |
| `one_sided_termination` | One-sided termination |
| `ip_transfer_before_payment` | IP transfer before payment |
| `uncapped_liability` | Uncapped liability |
| `unfavorable_payment_terms` | Long / unfavorable payment terms |

### 1. Scope ambiguity / scope creep (`scope_creep`)

**Detect when:**
- scope is open-ended;
- deliverables are undefined;
- additional work can be requested without a defined change-order mechanism.

**High:** open-ended scope + no change-order mechanism.

**Medium:** ambiguous scope, but some boundaries exist.

**Low:** minor vague wording while deliverables are otherwise defined.

**Example:**
> "The contractor will provide the website and any other reasonable services requested by the client."

### 2. Unlimited revisions (`unlimited_revisions`)

**Detect when:**
- revisions are explicitly unlimited;
- revision cycles have no meaningful cap;
- the revision allowance is unusually high or materially ambiguous.

**High:** explicitly unlimited / no meaningful limitation.

**Medium:** ambiguous or unusually high revision cap.

**Low:** minor flexibility beyond a normal revision process.

**Example:**
> "The client may request unlimited revisions until fully satisfied."

### 3. One-sided termination / cancellation (`one_sided_termination`)

**Detect when:**
- the client can terminate immediately without compensation;
- the client has materially stronger termination rights without equivalent freelancer protection;
- completed work is not paid pro rata after termination.

**High:** immediate client termination without compensation.

**Medium:** one-sided termination with notice but limited protection.

**Low:** uneven but otherwise standard termination language.

**Example:**
> "Client may terminate this agreement at any time without notice or further payment."

### 4. IP transfer before payment (`ip_transfer_before_payment`)

**Detect when:** intellectual property ownership transfers before the freelancer receives full payment.

**High:** IP transfers before full payment.

**Medium:** IP transfers on partial/milestone payment.

**Low:** minor timing ambiguity around transfer.

**Example:**
> "All intellectual property rights in the deliverables transfer to Client upon delivery."

### 5. Uncapped liability (`uncapped_liability`)

**Detect when:**
- the agreement explicitly states unlimited liability;
- there is no monetary liability cap where a cap would normally be expected;
- the liability cap is unusually broad/high or major exclusions create materially broader exposure.

**High:** explicit unlimited liability or missing monetary cap.

**Medium:** unusually high cap or major exclusions.

**Low:** minor unfavorable liability wording.

**Example:**
> "Contractor shall be liable for all losses, damages, costs, and claims arising from the services, without limitation."

### 6. Long / unfavorable payment terms (`unfavorable_payment_terms`)

**Detect when:**
- payment period exceeds 30 days;
- payment is conditional/deferred;
- payment depends on an indefinite or client-controlled acceptance event.

**High:** Net 90+, indefinite/conditional payment, or equivalent material payment uncertainty.

**Medium:** Net 45–60.

**Low:** Net 31–44.

**Safe baseline:** Net 30 or less produces **zero findings** for this category.

**Examples:**
> "Invoices are payable within 60 days of receipt."

> "Contractor will be paid when Client receives payment from its customer."

---

## Severity and analysis rules

### Deterministic severity matrix

| Category | High | Medium | Low |
|---|---|---|---|
| Scope ambiguity / scope creep | Open-ended scope + no change-order mechanism | Unpaid changes up to a boundary | Minor vague wording |
| Unlimited revisions | Explicitly unlimited / no meaningful limit | Ambiguous or unusually high cap (6 or more rounds) | Minor flexibility beyond normal process (4–5 rounds, or "reasonable" revisions with no number) |
| Termination | Only the client may terminate without cause, immediately, and work done is not paid | Only the client may terminate without cause, with notice, and work done is not paid | Only the client may terminate without cause and work done is paid; or the freelancer may terminate only under a condition the client controls |
| IP transfer | Transfers before full payment | Transfers on partial milestone | Minor timing ambiguity |
| Uncapped liability | Explicit unlimited liability | Unusually high cap (above 2x the contract value) / major exclusions (the freelancer's indemnification obligations are excluded from the cap) | Minor unfavorable wording |
| Payment terms | Net 90+ / conditional or indefinite payment | Net 45–89 | Net 31–44 |

Rules:
- If the clause does not clearly meet one of the thresholds, **do not create a finding**.
- Risk level is part of the finding and must be one of `low`, `medium`, or `high`.
- Multiple findings may exist in the same category.
- Standard Net 30 or shorter payment terms produce no payment-risk finding.
- Direction: a provision is a risk only when it burdens the freelancer. Its mirror image is not a finding (rights or IP flowing to the freelancer, the freelancer's own termination right, limits on or uncapped obligations of the client).
- Independence: a "not a finding" rule of one category never removes a finding of another category, even in the same passage.

Category clarifications (they refine the matrix above; where they apply, they decide):
- **Scope creep.** `high`: no change-order mechanism, so any extra work can be requested at no charge. `medium`: the freelancer must accept changes or extra work without extra pay up to a boundary (a budget, a number of hours, or a threshold above which a written change request applies). Not a finding: every scope change requires a written change order with its own price; extra work is paid at hourly or time-and-materials rates, and an estimate of the total is not a fixed scope.
- **Unlimited revisions.** Up to 3 revision rounds is a normal process and not a finding; 4–5 rounds is `low`; 6 or more rounds is `medium`; explicitly unlimited revisions or no limit at all is `high`. "Reasonable" revisions without a number are `low`. When the text states a number of rounds, the number alone decides.
- **Termination.** Both parties may terminate without cause (even with different notice periods): not a finding. The freelancer's own right, termination only for breach or insolvency, and a termination fee that compensates the freelancer are not findings either.
- **IP transfer.** A transfer "on creation" includes work-made-for-hire wording and present assignments of all right, title and interest in work conceived or developed by the freelancer, when no payment condition applies; these are `high`, also when only the handover of files waits for payment. Not a finding: transfer upon full payment or of each part once it is invoiced and paid; the freelancer keeping its own pre-existing tools; transfer of existing assets that are not the freelancer's work (licenses, regulatory filings, domain names, contracts).
- **Uncapped liability.** Only the freelancer's exposure counts; a mutual clause counts when the freelancer is a party. Decided in order: (a) a clause that only excludes types of damages (consequential, indirect, lost profits) is not a cap and, whatever its exceptions, never an uncapped-liability finding; (b) `high`: the text states the freelancer's liability is unlimited; (c) `medium`: the freelancer's indemnification, IP-infringement or third-party claims are taken out of the aggregate cap without a separate limit; exceptions only for confidentiality, gross negligence, willful misconduct, fraud, death or personal injury, liability the law does not allow to limit, or amounts the client owes are not findings, nor is an exception with its own cap; (d) `medium`: a fixed cap above 2x the contract value; a cap at or below the fees or up to 2x is not a finding, and when the contract value cannot be determined (time-and-materials, hourly rates, an estimate) the size of a fixed cap is not a finding; (e) a contract with no aggregate cap is not a finding: there is no clause to quote (decided 2026-10-12, matching the eval gold).
- **Payment terms.** "Net N" means payment within N days of the invoice or delivery. Net 45–89 is `medium` (decided 2026-10-12; the matrix had no level for Net 61–89).

### Overall contract risk

Derived from findings using `high > medium > low`:
- at least one high finding => overall `high`;
- otherwise at least one medium finding => overall `medium`;
- otherwise one or more low findings => overall `low`;
- zero findings => overall `low`.

### Email generation rule

Generate exactly one email draft per successful contract result when **at least one `high` or `medium` finding exists**.

Include one bullet for every high and medium finding. Exclude all low findings.

If the result contains zero findings or only low findings, `email_draft` must be `null`.

### Finding offsets

`start_char` and `end_char` locate a finding's passage in `source_text` for the Contract Reader.

- Offsets count **Unicode code points** from the start of `source_text`, 0-based; `end_char` is exclusive. (Python string indices match; JavaScript code must convert from UTF-16 units, e.g. with `Array.from`.)
- They are set when the analysis result is committed and stored with the finding.
- **MVP:** the passage is the first exact occurrence of `quoted_text` in `source_text`, so `source_text[start_char:end_char] == quoted_text`.
- **LLM analyzer:** the passage is the match found by quote verification (see LLM analyzer, Quote verification). The stored `quoted_text` is replaced with that slice, so `source_text[start_char:end_char] == quoted_text` for every stored LLM finding.
- When the quote is not found, both are `null`. The finding is still stored and shown, without a highlight. (In the LLM phase such findings are dropped by quote verification, so `null` offsets come only from the MVP stub.)

### MVP stub analyzer

The MVP analyzer does **not** analyze contract text and does **not** use regex/keyword rules. It always returns the same fixture, so frontend and backend can be tested deterministically. The backend stub and the frontend mock use this exact fixture. The only use of `source_text` is locating the fixture quotes to set offsets (see [Finding offsets](#finding-offsets)).

Findings:

| # | `category` | `risk_level` | `quoted_text` | `explanation` |
|---|---|---|---|---|
| 1 | `uncapped_liability` | `high` | Contractor shall be liable for all losses, damages, costs, and claims arising from the services, without limitation. | You would be responsible for any loss connected to the work with no upper limit, so a single claim could exceed the total contract value. |
| 2 | `unfavorable_payment_terms` | `medium` | Invoices are payable within 60 days of receipt. | Payment can arrive up to two months after you invoice, which is well beyond the common 30-day standard and delays your cash flow. |
| 3 | `unlimited_revisions` | `low` | The Client may request reasonable revisions to the deliverables during the project. | The number of revision rounds is not stated, which leaves some room for extra work, although revisions are limited to what is reasonable. |

`suggested_change` per finding:

| # | `suggested_change` |
|---|---|
| 1 | The Contractor's total liability arising out of or in connection with this Agreement shall not exceed the total fees paid under this Agreement. |
| 2 | Invoices are payable within 30 days of the invoice date. |
| 3 | The Client may request up to two rounds of revisions to each deliverable; further revisions will be billed at the Contractor's hourly rate. |

Email draft:

- `subject`: `Proposed changes to the agreement`
- `body`:

```text
Hello,

Thank you for sending over the agreement. Before signing, I would like to suggest two changes:

- Liability: the relevant clause makes my liability for losses unlimited. I propose capping total liability at the fees paid under the agreement.
- Payment terms: invoices are currently payable within 60 days of receipt. I propose payment within 30 days of the invoice date.

I am happy to discuss these points. Please let me know if these changes work for you.

Best regards
```

---

## Contract status flow

### Allowed states

- `uploaded`
- `analyzing`
- `done`
- `failed`

### Transitions

`uploaded -> analyzing -> done`

`uploaded -> analyzing -> failed`

`failed -> analyzing -> done`

`failed -> analyzing -> failed`

`done -> analyzing -> done`

`done -> analyzing -> failed`

The last two are retries of an already successful analysis.

### State semantics

#### `uploaded`

Initial persisted state during the upload transaction. The backend immediately advances the contract to `analyzing` before returning the create response, so clients normally never see it.

#### `analyzing`

A single background analysis task is active for the contract. Only one active analysis task is allowed per contract. `POST /contracts/{id}/retry` and `DELETE /contracts/{id}` return `409 Conflict` in this state.

Entering `analyzing` (on upload or retry) sets `analysis_started_at` to the current time and `analysis_run_id` to a new UUID.

#### `done`

A complete analysis succeeded, including email generation when required by the findings. For zero/low-only findings, successful completion still produces `done` with `email_draft = null`.

#### `failed`

The analysis workflow failed. Previous successful findings/email, if any, remain preserved.

### Transactional re-analysis rule ("keep until success")

When a background analysis succeeds:
1. generate findings;
2. generate the email draft if required;
3. in one transaction, check that the contract is still `analyzing` with the same `analysis_run_id` the task started with; if not, discard the result and stop;
4. atomically replace previous findings and email draft;
5. set status to `done`;
6. update `analyzed_at`.

When analysis fails:
- do not commit partial new findings;
- do not commit a partial email draft;
- keep previous successful findings/email and `analyzed_at` untouched;
- set status to `failed`, under the same `analysis_run_id` check.

The run check means a task that finishes late (after the stale-analysis rule marked the contract `failed`, or after a newer retry started) can never overwrite newer state.

### Stale analysis rule

A background task can be lost without reporting back, for example when the server instance shuts down mid-analysis. Without a safeguard the contract would stay `analyzing` forever, and retry/delete would be blocked by `409`.

- A contract is **stale** when its status is `analyzing` and `analysis_started_at` is older than `ANALYSIS_STALE_AFTER_SECONDS` (environment variable, default **600**, i.e. 10 minutes).
- The check is lazy: before get, list, rename, retry, and delete read or change a contract, the backend moves any stale contract it touches to `failed`. No scheduler is needed.
- Moving a stale contract to `failed` follows the failure rule: previous successful findings/email and `analyzed_at` stay untouched.
- The frontend needs no special handling: after its 5-minute polling timeout, `Check again` eventually returns `failed`, and `Retry Analysis` becomes available.
- The default is longer than the frontend timeout on purpose: a real LLM analysis of a maximum-size contract may legitimately take several minutes under provider rate limits (see `docs/architecture.md`).

#### Resume after a start (issue #163)

The home server is switched off at night, which loses the background tasks in flight. When the backend starts, no task of its process can be running, so every contract still `analyzing` was left by a process that is gone:

- Each one gets a new `analysis_run_id` and `analysis_started_at` set to the current time, `analysis_resumes` goes up by one, and its analysis runs again. They run one at a time, the one with the oldest `analysis_started_at` first (the local model has one slot). A task of the old run that finishes late commits nothing, by the run check.
- While one runs, the `analysis_started_at` of the ones waiting is set to the current time again, so the stale rule does not fail a contract that is only waiting for its turn. A resumed analysis that hangs still becomes stale as above.
- A contract that was already resumed `ANALYSIS_MAX_RESUMES` times in a row (environment variable, default **3**; `0` turns the resume off) becomes `failed` instead, following the failure rule (previous results and `analyzed_at` stay untouched). A contract that crashes the backend therefore cannot loop. An upload or a retry by the user sets `analysis_resumes` back to `0`.
- This covers only an analysis that had started before the shutdown. While the server is off a request is not accepted and not queued; the visitor is told so by the [Service hours notice](#service-hours-notice).

---

## Error handling

All application, validation, and API errors use the same JSON envelope:

```json
{
  "error": {
    "code": "UPPER_SNAKE_CASE_CODE",
    "message": "User-friendly description."
  }
}
```

Codes are stable upper-snake-case strings; the frontend branches on `code`, never on `message`. Messages are safe to show to end users and never contain stack traces, SQL, or internal details. FastAPI's default validation response is replaced by this envelope.

### Error codes

| Condition | HTTP status | Code | Example message / UI behavior |
|---|---:|---|---|
| Missing/invalid/expired token on a protected call | 401 | `UNAUTHORIZED` | Global handler: clear token, show `Your session has expired. Please log in again.`, redirect to Login. |
| Wrong email or password | 401 | `INVALID_CREDENTIALS` | `Invalid email or password.` shown inline on Login. |
| Invalid request structure/field validation | 422 | `VALIDATION_ERROR` | E.g. `Title is required for pasted text.` |
| Not exactly one of file/text supplied | 422 | `INVALID_CONTRACT_INPUT` | `Provide either a file or pasted text, not both.` |
| Wrong file extension/MIME/signature | 422 | `INVALID_FILE_FORMAT` | `Only PDF and TXT files are supported.` |
| File over 5 MB | 422 | `FILE_TOO_LARGE` | `The file is larger than 5 MB.` |
| Request body over the limit (6 MB for `POST /contracts`, 64 KB elsewhere) | 413 | `REQUEST_TOO_LARGE` | `The request is too large.` |
| PDF over 50 pages | 422 | `PDF_TOO_MANY_PAGES` | `The PDF has more than 50 pages.` |
| Contract text over 60,000 characters | 422 | `CONTRACT_TOO_LARGE` | `The contract text is longer than 60,000 characters.` |
| Password-protected/encrypted PDF | 422 | `ENCRYPTED_PDF_NOT_SUPPORTED` | `Password-protected PDFs are not supported.` |
| Corrupt/unparseable PDF | 422 | `UNPARSEABLE_PDF` | `The PDF could not be read.` |
| Scanned/image-only PDF | 422 | `PDF_TEXT_EXTRACTION_FAILED` | `No text could be extracted. Scanned PDFs are not supported.` |
| Non-English contract | 422 | `UNSUPPORTED_LANGUAGE` | `Only English contracts are supported in the MVP` |
| Text cannot be reliably language-classified | 422 | `LANGUAGE_UNDETERMINED` | `The contract language could not be determined. Please provide more text.` |
| Too many login or registration attempts | 429 | `TOO_MANY_ATTEMPTS` | `Too many attempts. Please wait a few minutes and try again.` See [Authentication rate limits](#authentication-rate-limits). |
| Duplicate registration email | 409 | `EMAIL_ALREADY_EXISTS` | `An account with this email already exists.` plus link to Login. |
| Delete while analyzing | 409 | `CONTRACT_ANALYSIS_IN_PROGRESS` | `This contract cannot be deleted while analysis is running.` |
| Retry while analyzing | 409 | `ANALYSIS_IN_PROGRESS` | `An analysis is already running for this contract.` |
| Upload or retry while another analysis of the user runs | 429 | `ANALYSIS_ALREADY_RUNNING` | `Another analysis is still running. Try again when it finishes.` |
| Upload or retry over the per-user daily limit | 429 | `DAILY_ANALYSIS_LIMIT_REACHED` | `You have reached the limit of 5 analyses in 24 hours. Please try again later.` |
| Guest already started its one analysis | 429 | `GUEST_LIMIT_REACHED` | `Create a free account to analyze another contract.` with a button to Register. See [Try before registering](#try-before-registering). |
| Daily cap of guest analyses reached for the service | 429 | `GUEST_CAPACITY_REACHED` | `Analyses without an account are used up for today. Create a free account to analyze your contract now.` with a button to Register. |
| Contract not owned by user / not found | 404 | `CONTRACT_NOT_FOUND` | `Contract not found.` Never reveals whether another user's contract exists. |
| Unknown path (not an API operation) | 404 | `NOT_FOUND` | `The requested resource does not exist.` |
| HTTP method not supported for the path | 405 | `METHOD_NOT_ALLOWED` | `This method is not allowed for this resource.` |
| Export requested for a contract without a successful analysis | 409 | `NO_ANALYSIS_RESULTS` | `This contract has no analysis results to export yet.` |
| History search not available on the real backend yet | 501 | `FEATURE_NOT_AVAILABLE` | `History search is coming soon.` |
| Report export not available on the real backend yet | 501 | `FEATURE_NOT_AVAILABLE` | `Report export is coming soon.` |
| Question is off-topic, unsafe, or cannot be answered from contract history | 422 | `QUERY_NOT_SUPPORTED` | `This question can't be answered from your contract history. Try rephrasing it.` (text-to-SQL phase; emulated by the mock) |
| Generated query exceeds the cost check or the statement timeout | 422 | `QUERY_TOO_EXPENSIVE` | `This question is too broad. Try narrowing it down, for example to a date range.` (text-to-SQL phase; emulated by the mock) |
| Background analysis failure or stale analysis | — | — | Not an HTTP error: contract status becomes `failed`; the UI shows the failed state with Retry Analysis. |
| Unexpected server error | 500 | `INTERNAL_ERROR` | `Something went wrong. Please try again.` |

### Authentication rate limits

Login and registration are limited, because the backend has no WAF in front of it (issue #129). Over a limit the backend answers `429 TOO_MANY_ATTEMPTS` (see the [error table](#error-codes)).

- **Login:** at most **20** attempts per client IP, and **5** failed attempts per email, in a fixed 15-minute window. Over either limit the attempt is refused before the password is checked, so a locked email is refused even with the right password until the window ends. Successful logins never lock an email.
- **Registration:** at most **5** attempts per client IP in a fixed 1-hour window, counting attempts that fail (for example `EMAIL_ALREADY_EXISTS`).
- An email without an account is counted and answered exactly like one with an account; the message never says whether the email exists.
- The client IP is the last `X-Forwarded-For` entry, set by the proxy in front of the backend (as for the analytics limits), but only when the connection comes from a trusted proxy (`TRUSTED_PROXIES`, CIDRs; empty by default); otherwise, or without the header, the connection's address.
- Counters are in memory per process and reset on restart; the IP and the email are only counted, never stored or logged.
- Server settings `AUTH_LOGIN_PER_IP`, `AUTH_LOGIN_FAILURES_PER_EMAIL`, `AUTH_REGISTER_PER_IP`; `0` turns a limit off. The local Docker stack turns the per-IP limits off, because the e2e tests register many accounts from one address.
- The frontend shows the `message` like any other error on the Login / Register form.
- Known trade-off: anyone who knows an email can lock its login for up to 15 minutes by failing 5 times.

### Validation and normalization

- Trim user-entered title and reject empty results.
- Normalize email before uniqueness checks.
- Validate `.pdf` / `.txt` extension.
- Validate MIME type.
- Validate actual file signature/magic bytes.
- Reject files over 5 MB before extraction.
- Reject password-protected/encrypted PDFs.
- Reject corrupted or unparseable PDFs.
- Extract text before persistence.
- Reject text above 60,000 characters.
- Run lightweight language detection (`langdetect` or equivalent) after extraction/loading.
- Accept only confidently detected English.
- Very short or ambiguous text must be rejected rather than sent to the analyzer.
- Per-user caps protect the shared LLM quota: one analysis running at a time, at most 5 started (upload or retry) in a rolling 24 hours, deleted contracts included. Server settings `ANALYSIS_MAX_RUNNING_PER_USER`, `ANALYSIS_DAILY_LIMIT_PER_USER` (0 = off).

### Atomicity rule

Risk findings and email draft are committed together. If either analysis or required email generation fails, the new result is not committed.

---

## Growth experiments and limits

The product's goal is commercial (owner decision, 2026-11-16). This section covers what ships today to protect capacity and to measure demand, and the planned guest sample. Prices and the paid plan itself are not decided here (see [Pro tier and white-labeled reports](#pro-tier-and-white-labeled-reports)).

### Per-user analysis limits

The limits protect the analyzer's capacity from abuse and overload. They are not the product offer: a freelancer signs a few contracts a year, so marketing copy (the guest sample, the Login screen, the Pro dialog) does not advertise the number of analyses per day.

- At most **1** analysis running at a time per user (`ANALYSIS_MAX_RUNNING_PER_USER`, default `1`).
- At most **5** analyses started in a rolling 24 hours per user (`ANALYSIS_DAILY_LIMIT_PER_USER`, default `5`).
- Both uploads and Retry Analysis count as a start. Starts of contracts that were later deleted still count.
- `0` turns a limit off.
- Over a limit, the upload or retry is rejected with `429` and `ANALYSIS_ALREADY_RUNNING` or `DAILY_ANALYSIS_LIMIT_REACHED` (see [Error codes](#error-codes)); nothing is stored and no analysis starts.
- The check is a soft cap: two requests at the same moment can both pass.
- The values follow the analyzer's capacity and may change when the analyzer changes (the planned local model, #121). Changing them changes only the settings and the error message, not the API.

### Analysis states and limits

What the user is told about the limits, the wait and a failure (issue #119). The frontend knows the active analyzer from its build (`VITE_ANALYZER`, as for the [Methodology & Privacy dialog](#6-methodology--privacy-dialog)); the API does not report a failure reason.

- **Upload / Analyze**, second helper line: `You can start 5 analyses in 24 hours, one at a time. A retry counts as one.`
- **`analyzing`**, under `Analyzing contract…`: the usual time for the active analyzer (table).
- **`failed`**: the probable cause for the active analyzer (table), then `Your contract text is saved. A retry counts as one of your 5 analyses in 24 hours.`, then `Retry Analysis`.
- **A retry rejected with `DAILY_ANALYSIS_LIMIT_REACHED`**: the error `message` in the failed panel with the Pro dialog link, placement `daily_limit`, as on Upload / Analyze. Other retry errors keep the toast.
- **Polling window**: 5 minutes; **15 minutes** with the local model, which runs one analysis at a time and may have to load the model first.

| Analyzer | Analyzing: usual time | Failed: probable cause |
|---|---|---|
| Stub | none | `Analysis failed. Please try again.` |
| Groq | `This usually takes 1–3 minutes.` | `Analysis failed. The shared free AI capacity may be used up for now. Please try again later.` |
| Local model | `This usually takes 2–4 minutes, up to 8 for a long contract, and longer if other analyses are waiting or the model is starting up.` | `Analysis failed. The AI model on our server may be busy or temporarily unavailable. Please try again in a few minutes.` |

The number 5 follows `ANALYSIS_DAILY_LIMIT_PER_USER`; a change of the limit changes these texts too. The local model times come from the eval (`docs/eval.md`, Local model gate) and are updated after the measurements of #121.

### Service hours notice

The backend and the model run on a home server that is switched off at night, and the product is a free test mode (issue #162). While the server is off, the API does not answer at all, and a request made then is not queued. The visitor is told so, and when.

- **Setting:** `VITE_SERVICE_HOURS`, `HH:MM-HH:MM` in UTC (start, then end; the end may be earlier than the start, then the window crosses midnight). Not set or not valid: the texts without hours are used.
- **Where:** a notice line on the landing page (under the header), on Login / Register (under the value line) and on Upload / Analyze (under the limits line). Not on other screens.
- **Hours shown:** `{start}` and `{end}` are the two times in the visitor's browser time zone, 24-hour `HH:MM`. They are filled in after the page loads (the landing page is prerendered, so the server has no visitor time zone); before that the text without hours is shown.
- **Notice, with hours:** `Free test mode. The service runs on our own server and is available from {start} to {end} (your local time). Outside these hours it does not respond; please come back later.`
- **Notice, without hours:** `Free test mode. The service runs on our own server and is not available around the clock. If it does not respond, please come back later.`
- **Network error** (`NETWORK_ERROR`, the call did not reach the server), with hours: `The service is not reachable right now. In the free test mode it is available from {start} to {end} (your local time).`
- **Network error, without hours:** `The service is not reachable right now. In the free test mode it is not available around the clock. Please try again later.`
- Other errors keep their messages. None of the texts promises a time for a result; that waits for the resume-after-start task (#163).

### Login copy

What a first-time visitor reads on Login / Register (issue #127). The page speaks to freelancers and says what they get before asking for an email.

- **Tab:** Register opens first when there is no stored session. Login opens first after the session-expired redirect (with its banner) and with `?tab=login`; `?tab=register` opens Register (the guest sample's call to action). A stored session still goes straight to Contract History.
- **Tagline** under the product name: `For freelancers and independent contractors checking a client's contract.`
- **Value line** under the tagline: `Find the risky clauses in a client's contract, with exact quotes, suggested wording and a ready email to your client. Free to try.`
- **Email note** under the Register email field: `Your email is used only to sign in, and to tell you about Pro if you join its waitlist. No newsletter.` It must stay true: the application sends no email, analytics events never carry it (`docs/analytics.md`), and the waitlist is contacted only as `docs/analytics.md` describes.
- The `See a sample analysis` link (see [Guest sample](#guest-sample)) stays under the card; the `Log in` link of the sample page opens the Login tab.
- No limit wording (owner, 2026-11-16).

### Product analytics events

The frontend sends funnel events to the backend's own `POST /events` (`openapi.yaml`, operation `recordEvent`). The event names, the allowed properties and their values, what is never sent, the spam limits and how the funnel is read are defined in `docs/analytics.md`; that document is the source of truth for analytics and this specification does not repeat its lists.

Product rules that follow from it:

- No login is needed; the endpoint answers `204`, also when an event is dropped by the spam limits.
- Events never carry contract text, titles, file names, findings, email drafts, account emails or tokens.
- Analytics is off in mock mode and unless the build enables it; a failed event request never affects the app.

### Pro demand test

There is no paid plan and nothing is charged. A **Pro** button opens a dialog that measures interest in paying:

- **Placements:** the app header on signed-in pages (`header`), and next to the `DAILY_ANALYSIS_LIMIT_REACHED` error on Upload / Analyze (`daily_limit`).
- **Content:** a title, a monthly price, a list of planned features, and the statement that Pro is not available yet and nothing is charged.
- **Waitlist:** one button joins the waitlist; the dialog closes and a toast confirms that the user will be emailed when Pro launches. The waitlist is the `pro_waitlist_joined` event of a signed-in user; there is no separate table.
- Opening the dialog sends `pro_cta_clicked`, joining sends `pro_waitlist_joined`, both with the placement (and the shown price for the waitlist), as defined in `docs/analytics.md`.

The price, the feature list and the placements are an experiment, set in `frontend/src/lib/pro.ts`, and are expected to change: the paid value is the result (exports and branded reports), not more analyses (#123); the price waits for the demand checks (#122). The current list in `pro.ts` predates #123: it still names more analyses per day and a 150,000-character limit, which this specification does not offer, and #123 replaces it. New placements are added as new `placement` values in `docs/analytics.md`, the frontend and the backend validation together.

### Contract goal

The Upload / Analyze screen asks one optional question, `What are you doing with this contract?`, before the input options. It frames the result and tells us who the visitors are (`docs/analytics.md`).

- **Allowed answers:** `before_signing`, `negotiating`, `already_signed`, `just_curious`. Skipping is allowed and stored as `null`.
- **Stored:** as `contracts.goal`, sent as the optional `goal` field of `POST /contracts`. It is returned in `ContractSummary` and `ContractDetail`. Retry keeps it.
- **What it changes:** only one line in the Risk Summary, a label and nothing else:
  - `before_signing`: `You are reviewing this before signing.`
  - `negotiating`: `You are negotiating the terms.`
  - `already_signed`: `You have already signed this contract.`
  - `just_curious`: `You are just looking.`
  With `null` no line is shown.
- **What it never changes:** the findings prompt, the findings, their severity, the email draft and its wording, the export. Findings and the email do not depend on the goal.
- **Analytics:** the value is sent as the `goal` property of `analysis_started`, a fixed enum and never free text (`docs/analytics.md`).

### Privacy at upload

The safeguards appear where the user decides to upload (issue #126), not only in the Methodology & Privacy dialog. On Upload / Analyze, above the `Analyze contract` button, a short list, every line verbatim from the dialog:

- with an LLM analyzer (Groq or the local model): the first sentence of its `Your data` line (for example `To analyze a contract, its text is processed by an AI model that runs on our own server; it is not sent to a third-party AI provider.`), then `Party names and contact details are replaced with placeholders where detected, but this is not full anonymization.`, then the three lines below, then the `AI data policy` link;
- with the stub analyzer: `In this version, contract text is not sent to any third-party AI provider.`, then the three lines below;
- `Uploaded files are read in memory. The original PDF or TXT file is discarded right after its text is extracted and is never stored.`
- `Your contract text is not used to train AI models.`
- `Deleting a contract removes its text, findings, and email draft from the application database.`

The caveat is never shortened, and the screen makes no claim the dialog does not (for example no retention claim about a provider).

### Guest sample

A public, read-only sample analysis lets a visitor see the output before creating an account.

- **Routes:** `/sample/net-90` (two high findings, an email) and `/sample/clean` (no findings), open without signing in. An unknown sample name shows `This sample does not exist.` with a link to `/sample/net-90`.
- The page shows the Contract Details view (contract text with highlights, risk summary, findings with the filter, email with Copy) for a bundled sample contract.
- The data is static and ships with the frontend (`frontend/public/samples/`): a synthetic contract and the recorded output of the real analyzer (`data/samples/`). The route makes **no backend call** other than `POST /events`.
- Label above the title: `Sample: synthetic contract, analysed by <model>, prompt <prompt version>, <recording date>`, for example `Sample: synthetic contract, analysed by openai/gpt-oss-120b, prompt v6, 2026-10-16`.
- The [legal disclaimer](#legal-positioning) is shown, and the header and footer carry the Methodology & Privacy link.
- `Download PDF` and `Download DOCX` link to the prebuilt reports of the same analysis. They are built ahead of time by the backend report renderer; this is the one exception to reports being generated per request.
- Rename, Delete, Retry Analysis, the status badge and the Pro button are not shown.
- Call to action, under the results: heading `Check your own contract`, text `Create a free account to get the same review of your contract: risky clauses, suggested wording and an email to your client.`, button `Create a free account`, which opens Login on the Register tab (`/login?tab=register`). A `Log in` link sits in the header.
- Links to the sample: `See a sample analysis` under the Login card, and `or see a sample analysis` in the empty Contract History state.
- **The sample page itself takes no input.** A visitor without an account can analyze one contract of their own as described in [Try before registering](#try-before-registering).
- The sample does not mention the per-user limits.

### Try before registering

A visitor can run **one** analysis without an account and see its result before giving an email (issue #167). Outreach (`exp-asc-004`) sends people to the product, and registering before seeing any result is the main reason to leave.

- **Guest session:** `Analyze my contract` on the landing page, and Upload / Analyze opened without a session, start a guest session with `POST /auth/guest`. It creates a **guest account** (no email, no password) and returns an access token like registration, valid 24 hours. The browser keeps it like any token; a browser that already holds a guest token reuses it.
- **What a guest may do:** start one analysis (text or file, same validation and limits as everyone), see its Contract Details (findings, risk summary, email draft with Copy), rename it and delete it. Contract History shows only that contract.
- **What asks for an account:** a second analysis, a retry, `Download PDF` / `Download DOCX`, and the Pro button. Each opens Register with the line `Create a free account to keep this analysis and continue.` The Pro button is not shown to guests.
- **Claim:** registering while holding a guest token turns the guest account into a normal account (`POST /auth/register` with the guest token in `Authorization`): the email and password are set, the contract and its analysis stay, and the new token replaces the guest token. Login into an existing account does not merge a guest account; the guest contract is deleted with the guest account.
- **Limits:**
  - one analysis start per guest account, ever (upload or retry). Over it: `429 GUEST_LIMIT_REACHED`;
  - at most **3** guest accounts per client IP in a rolling 24 hours (`GUEST_SESSIONS_PER_IP`), over it `429 TOO_MANY_ATTEMPTS`; the client IP is found as for the [authentication rate limits](#authentication-rate-limits);
  - at most **10** guest analyses started in a rolling 24 hours for the whole service (`GUEST_DAILY_CAP`), so guests cannot use up the analyzer for registered users. Over it: `429 GUEST_CAPACITY_REACHED`, and the visitor is offered Register;
  - `0` turns a limit off. Guest starts count toward the per-user running limit like any start.
- **Retention:** a guest account that is not claimed is deleted with its contracts, findings and email drafts **24 hours** after it was created. `docs/ai-data-policy.md` states this. The same privacy rules apply to guests: placeholders before the text leaves the backend, no contract text in telemetry.
- **Ownership:** a guest account is a user for every ownership rule; another visitor's guest contract returns `404`.
- **Copy:** the landing page's `Analyze my contract` buttons open Upload / Analyze (`/new-analysis`) instead of Register, and the note under them changes from `Free account` to `No account needed`; the [Guest sample](#guest-sample) stays. Upload / Analyze for a guest shows, under the limits line: `You can analyze one contract without an account. It is deleted after 24 hours unless you create a free account.`
- **Analytics:** no new events. The guest's events carry the browser's anonymous ID; `signup_completed` and `identify` after the claim link them to the account (`docs/analytics.md`).

### Feedback after an analysis

The Contract Details screen asks the owner of a successful analysis for short feedback (issue #179). Outreach asks people to say what the review missed, and the product needs a place for that answer.

- **Where:** a card under the Client Email, only when the contract's status is `done`, heading `How was this review?`. It can be ignored; it never blocks the result, the copy buttons or the export.
- **Questions:**
  1. `Was this review useful?`: `Yes`, `Partly`, `No` (required to send).
  2. `What did it miss or get wrong?`: optional free text, at most **1,000** characters, with the hint `Please don't paste contract text, names or contact details.`
  3. `What would help you most next?`: `The list of risks`, `Replacement wording for the clauses`, `An email to send the client`, `Something else` (optional).
- **Send:** button `Send feedback`. After sending, the card shows `Thank you. This helps us improve the review.` and the answers; `Edit` lets the user change them. One feedback per contract; sending again replaces it.
- **Stored:** table `analysis_feedback`: `contract_id` (primary key, references `contracts`, deleted with the contract), `useful` (`yes` / `partly` / `no`), `wanted_next` (`risks` / `wording` / `email` / `other`, nullable), `comment` (text up to 1,000 characters, nullable), `created_at`, `updated_at`. A successful re-analysis deletes the feedback in the same transaction that replaces the findings, because it described the old result.
- **API:** `PUT /contracts/{id}/feedback` (owner only, `204`; another user's contract `404 CONTRACT_NOT_FOUND`; a contract that is not `done` `409 NO_ANALYSIS_RESULTS`), and `feedback` (the object or `null`) in `ContractDetail`.
- **Who reads it:** only the owner of the product, from the database, with a read-only query; it is never shown to other users and never sent in analytics events. `docs/ai-data-policy.md` lists it.
- **Analytics:** `analysis_completed` when the user first sees a contract in `done` in this browser (once per contract), and `finding_feedback_submitted` on send with `useful` and `wanted_next` only, never the comment (`docs/analytics.md`).
- Guests (see [Try before registering](#try-before-registering)) can send feedback too.

### Landing page

Issue #147 (audit T8), redesigned in #151 from a second Lovable draft. A static page at `/` tells a guest what the product does before asking for an account.

- **Who sees it:** a visitor without a stored session. A stored session still goes straight to Contract History, as today.
- **Static:** the HTML of `/` contains the texts below at build time, so `curl /` and link previews show them; no server-side rendering. The page makes **no backend call** other than `POST /events`. Deep links (`/contracts/<id>`, `/sample/net-90`) keep working on reload: they get the app shell, and an unknown path gets the app's Not Found page.
- **Link preview:** title `Anti-Scope Creep — Find the risky clauses before you sign`, the value line as the description, and an `og:image` (1200×630: the top of this page, with the product name, the heading and the illustrated findings).
- **Header:** product name; links `See a sample` (`/sample/net-90`) and `Log in` (`/login?tab=login`); button `Analyze my contract` (`/login?tab=register`).
- **Hero:**
  - above the heading, the Login tagline: `For freelancers and independent contractors checking a client's contract.`
  - heading: `Find the risky clauses before you sign.`
  - under it, the Login value line: `Find the risky clauses in a client's contract, with exact quotes, suggested wording and a ready email to your client. Free to try.`
  - primary button `Try a free sample` (`/sample/net-90`) with the note `No account needed` under it; secondary button `Analyze my contract` (`/login?tab=register`) with the note `Free account` under it.
  - beside it from tablet width up (under it on a phone), an animated illustration drawn in HTML and CSS: a contract page reviewed clause by clause, where two clauses are highlighted and their finding cards appear, the illustrative scope clause (medium) and `Invoices are payable Net 90.` (high, as in the `net-90` sample), then the suggested wording for the payment clause. It starts when it scrolls into view, is described for screen readers and holds still with reduced motion.
- **Sample analysis**, small label `Sample analysis`, heading `Every finding, with the fix next to it.`; an interactive illustration, no backend call:
  - a short illustrative services agreement with three highlighted clauses; a list of their findings beside it (under it on a phone):
    - `Long / unfavorable payment terms`, high: `Invoices are payable Net 90.`; why it matters `You could wait three months after delivering the work before you are paid.`; suggested wording `Invoices are payable within 14 days of receipt. Contractor may pause work while any invoice is overdue.`
    - `Scope ambiguity / scope creep`, medium: `Contractor will provide any additional services reasonably requested by Client.`; why it matters `The scope of work can expand without additional compensation.`; suggested wording `Additional services outside the agreed scope require a separate written agreement and additional compensation.`
    - `IP transfer before payment`, high: `All intellectual property in the deliverables transfers to Client upon creation.`; why it matters `The client would own your work even if the invoice is never paid.`; suggested wording `Intellectual property in the deliverables transfers to Client upon receipt of full payment.`
  - choosing a finding (in the list or on its clause) shows its quote, why it matters and the suggested wording with a `Copy` button;
  - a second tab `Email draft` shows an illustrative email that asks for the three changes, with a `Copy` button;
  - under it: `An illustrative example. The full sample analysis shows real output.`
  - then a button `Open the full sample analysis` (`/sample/net-90`) with the note `No account needed` under it.
- **What you get**, heading `What you get`, three items:
  - `Risky clauses, quoted` — `Each finding quotes the clause from your contract, explains the risk in plain English and rates it high, medium or low.`
  - `Wording to propose` — `For each risky clause, replacement wording you can offer your client, in a PDF or DOCX report.`
  - `An email to your client` — `A polite draft that asks for the changes. Copy it and send it from your own email.`
- **What it checks:** small label `What it checks`, heading `Six common traps in freelance contracts`, then the six UI labels of [Clause categories](#clause-categories-with-examples), each with one line:
  - `Scope ambiguity / scope creep` — `Vague deliverables let the work grow while the fee stays the same.`
  - `Unlimited revisions` — `No cap on rounds means no clear end to the project.`
  - `One-sided termination` — `Only the client can walk away, sometimes without paying for work already done.`
  - `IP transfer before payment` — `The client owns your work before you have been paid for it.`
  - `Uncapped liability` — `What you could owe has no upper limit, whatever the project is worth.`
  - `Long / unfavorable payment terms` — `Long payment windows and missing late-payment terms delay your income.`
- **How it works**, heading `How it works`, three steps: `Upload a PDF or paste the text of an English contract.`, `Wait a few minutes while the AI reads it.`, `Review the findings and send the email.`
- **Privacy:** small label `Privacy`, heading `Your contract stays private`, then the [Privacy at upload](#privacy-at-upload) list for the active analyzer, verbatim, caveat included, and the Methodology & Privacy link.
- **Closing call to action:** heading `Don't sign a contract you haven't checked.`, buttons `Try a free sample` (`/sample/net-90`) and `Analyze my contract` (`/login?tab=register`).
- **Footer:** product name with the line `Contract review for freelancers and independent contractors.`; links `See a sample`, `Log in`, `Methodology & Privacy`, `AI data policy` (the `/privacy` page); the [legal disclaimer](#legal-positioning); the version tag.
- **Not on the page:** accuracy percentages, testimonials, customer logos, the per-user limits, prices or Pro. Every claim describes what the app does today.
- **Analytics:** no new events. The existing `pageview` of `/` carries the UTM parameters, and the funnel compares `/` → `signup_completed` per `utm_source` (`docs/analytics.md`).
- Layout works from 390 px wide; the design follows the app (`frontend/src/styles.css`, shadcn/ui components).

---

## Out of scope for the MVP

### Authentication and user management

- OAuth/social login.
- Email verification.
- Password reset.
- Refresh tokens.
- Token rotation.
- Server-side logout/revocation.
- Teams, workspaces, multi-tenant collaboration, or shared contracts.
- Additional roles beyond `user`.

### Document processing

- OCR.
- Scanned/image-only PDF analysis.
- Non-English contracts.
- Multi-file or batch uploads.
- Original binary file retention.
- In-app contract text editing.
- Downloading or reconstructing the original contract file (the counter-proposal report is a separate document).

### Analysis and negotiation features

- Real LLM analysis in the MVP.
- Contract comparison.
- Redlining or tracked changes in the contract file (the report proposes replacement wording per clause only).
- Automatic rewriting of the whole contract.
- In-app email editing.
- Email draft regeneration endpoints.
- Multiple email draft versions/history.
- Lawyer review workflows.
- Professional legal advice.
- Additional clause categories beyond the six MVP categories.
- Report generation on the real backend (the mock builds reports in the MVP).

### Plans and billing

- Free/Pro plans and payments. The per-user analysis limits do ship, as protection, not as a plan (see [Growth experiments and limits](#growth-experiments-and-limits)).
- White-labeled reports (custom logo, custom header text, removing the default footer).

See [Pro tier and white-labeled reports](#pro-tier-and-white-labeled-reports).

### History and analytics

- Filters and search controls on the Contract History screen.
- Saved searches or persisted query history.
- Charts/statistics dashboards beyond the risk summary shown for a contract.
- A working natural-language backend: in the MVP, History Search works only against the frontend mock; the real `POST /query` returns `501`.

### Advanced AI/agent features

- Groq LLM analyzer.
- CUAD/LoRA classifier.
- Text-to-SQL history agent (backend).
- LangGraph router.
- Custom MCP server and `query_risk_history` tool.
- On-call agent.
- Agent memory or multi-agent orchestration.

### Infrastructure and operations

Deferred until the core application works end to end locally:
- Docker containerization.
- Cloud deployment of the backend (container service).
- CI/CD automation.
- OpenTelemetry.
- Grafana dashboards.
- Production hardening.
- External object storage.
- Distributed job queues such as Redis/Celery.

---

## Later phases

### LLM analyzer (Groq)

Replace the fixed stub analyzer with an LLM-backed analyzer using the **Groq API**. The model is configured by environment variable; model choice, free-tier limits, and chunk sizes are in `docs/architecture.md`.

Requirements:
- Input: persisted `source_text`.
- **Pseudonymization:** the text sent to the provider is pseudonymized `source_text`, never the raw text (see below).
- **Untrusted input:** the contract is usually written by the other party, so its text is data, not instructions. It is sent between `<contract>` and `</contract>`, and those tags inside the text are neutralized so it cannot close the frame early. The findings prompt tells the model to ignore instructions inside the contract and never to propose a concession by the freelancer in `suggested_change`; the email prompt does the same for the issues it receives. The eval includes prompt-injection cases (suppression, downgrade, a malicious suggested change).
- Output: structured JSON only.
- Validate output with Pydantic before persistence.
- Output must contain zero or more findings using the six MVP categories and the deterministic severity matrix.
- **Quote verification:** placeholders in each `quoted_text` are first restored to the original values; the restored quote must then occur in `source_text` after normalizing whitespace and quote/dash characters. Two tolerant matches follow, both only for quotes the model shortened, never for changed wording: (1) a quote with an ellipsis (`...` or `…`) matches when every part (at least 4 words each) occurs in order and close together, from the start of the first part to the end of the last; (2) a quote of 8 to 200 words (longer quotes need an exact or normalized match, to bound the matching time) matches a passage that contains all of its words in order plus at most 2 omitted words, when no omitted word is a number, a digit or a word that changes the meaning (negations such as "not", "without", "except"; quantifiers such as "unlimited", "any", "each", "only"). A word the model added or replaced never matches. A finding whose quote is not found, that contains a placeholder that cannot be restored, or that fails validation (an unknown category, a field over its length limit before or after placeholders are restored) is dropped (and logged with the reason), not persisted. Dropping a finding does not fail the analysis.
- Long contracts are analyzed in chunks that fit the provider's per-request and per-minute token limits; findings from all chunks are merged, exact duplicate quotes are removed, and findings in the same category that report the same contract term are merged into one (the first finding is kept).
- The email is generated after quote verification, from the final set of `high` and `medium` findings, as structured data validated before commit. It is generated from pseudonymized findings, and placeholders are restored before it is stored. If the answer contains a placeholder that cannot be restored, the email request is repeated once; a second such answer fails the analysis.
- Provider rate-limit responses are retried with backoff inside the task. When retries are exhausted, or on failed validation or other provider errors, the analysis fails with the same transactional failure behavior as the MVP.
- The frontend API contract remains unchanged.
- Before this analyzer is enabled, the Upload / Analyze screen must also state that contract text is sent to a third-party AI provider for analysis, and `docs/ai-data-policy.md` must describe what is sent, to whom, and what is stored (the full list: [Privacy at upload](#privacy-at-upload)).
- Each finding also gets a `suggested_change` (the proposed counter-clause), generated as structured data with the findings and validated the same way. Placeholders in it are restored before it is stored. Offsets come from quote verification (see [Finding offsets](#finding-offsets)).
- When this analyzer is enabled, the [Methodology & Privacy dialog](#6-methodology--privacy-dialog) changes: the demonstration-analyzer notice is removed; `How the analysis works` adds `Every quoted clause is checked against your contract text, and findings whose quote cannot be found are dropped.`; and in `Your data` the line `In this version, contract text is not sent to any third-party AI provider.` is replaced with `To analyze a contract, its text is sent to Groq, a third-party AI provider. Party names and contact details are replaced with placeholders where detected, but this is not full anonymization. See the AI data policy for what the provider retains.` The dialog links to the published AI data policy.

Pseudonymization rules:
- Replaced with stable placeholders: names of the parties and signatories (taken from the preamble, party definitions, and signature block), email addresses, phone numbers, URLs, bank account / IBAN numbers, tax or company registration IDs, and street addresses that follow a label (`Address:`, `located at`, `residing at`, `principal place of business at`). Placeholders are typed and numbered, e.g. `[PARTY_A]`, `[PERSON_1]`, `[EMAIL_1]`, `[ADDRESS_1]`.
- Not replaced: monetary amounts, payment periods, durations, dates, percentages, and liability caps. The severity matrix depends on them.
- One mapping per analysis run, shared by all chunks and the email request, so the same value always gets the same placeholder.
- Bracketed tokens that are already in the contract (a template field such as `[CLIENT_NAME]`, or a planted `[PARTY_A]`) are kept as they are and restore to themselves; new placeholders skip their names.
- The mapping exists only in memory for the duration of the background task. It is never persisted, logged, or attached to traces.
- Detection is best-effort (rule-based) and may miss values. `docs/ai-data-policy.md` must say so, and the UI notice must not claim the text is anonymized.

The LLM prompt must explicitly encode:
- strict contractual-trigger rule;
- six allowed categories;
- severity matrix;
- no-finding rule when thresholds are not clearly met;
- exact quoted clause requirement;
- copy placeholders such as `[PARTY_A]` verbatim, never invent or expand them;
- concise plain-English explanations;
- one `suggested_change` per finding: replacement wording for the quoted clause, following the email wording rules;
- negotiation email rules.

### Local model analyzer

The same LLM analyzer, run by a model on the project's own server instead of Groq (`ANALYZER=local`; model and server setup in `docs/self-host.md`, section 8). It is enabled only after it passes the held-out eval gate written in `docs/eval.md` before the run (passed 2026-11-17).

- Everything in [LLM analyzer (Groq)](#llm-analyzer-groq) applies unchanged: the same prompts, untrusted-input framing, structured output, validation, quote verification, chunking, email rule and transactional failure. Pseudonymization also stays, although the text no longer leaves the server.
- Contract text is not sent to any third party. `docs/ai-data-policy.md` must say which analyzer is active and, for this one, that the text is processed on the project's server and not sent to a third-party AI provider.
- The server runs one analysis at a time; others wait in its queue. A request that gets no answer within its timeout fails the analysis instead of being repeated. The stale-analysis limit for this analyzer is set long enough to cover a queued analysis (`docs/self-host.md`).
- When this analyzer is enabled, the [Methodology & Privacy dialog](#6-methodology--privacy-dialog) changes as for Groq, except the `Your data` line, which becomes `To analyze a contract, its text is processed by an AI model that runs on our own server; it is not sent to a third-party AI provider. Party names and contact details are replaced with placeholders where detected, but this is not full anonymization. See the AI data policy for details.` The Upload / Analyze screen shows its first sentence with a link to the AI data policy.

### CUAD / LoRA classifier (stretch goal)

Built only if time remains after the core phases (see `docs/architecture.md`, Decisions).

Introduce a small fine-tuned **LoRA classifier** trained on the CUAD legal dataset. Its main job is to preselect candidate clauses so that only those are sent to the LLM analyzer, which reduces token use.

Goals:
- score clause/category candidates;
- extend or improve risk-category detection;
- keep the public API schema unchanged;
- preserve the six-category MVP contract as the initial supported target;
- add additional categories only as an intentional product expansion after the MVP.

The classifier must remain behind a backend analyzer interface so the frontend does not depend on model implementation details.

### Text-to-SQL history agent with guardrails

Implement `POST /query` on the backend, replacing the `501` stub. The frontend History Search screen and the `HistoryQueryResult` shape stay unchanged.

Example question:

> Which contracts had uncapped liability this month?

Flow inside `POST /query`, implemented as a **LangGraph** graph:
1. **Router** classifies the question as `history_query`, `needs_clarification`, or `not_supported` (off-topic, unsafe, or asking for data outside the user's contract history).
   - `needs_clarification` → `200` with `sql: null` and a clarifying question as `answer`.
   - `not_supported` → `422 QUERY_NOT_SUPPORTED`.
2. **SQL generation** translates a `history_query` into one SQL statement over the allowed views (below).
3. **Guardrails** validate and execute it (below). A rejected statement → `422 QUERY_NOT_SUPPORTED`; a statement over the cost check or the timeout → `422 QUERY_TOO_EXPENSIVE`.
4. **Answer** writes a short answer based only on the returned rows.

Guardrails, applied in this order. The first three are enforced by the database. Read-only access and the timeout hold even if every application check is bypassed; user isolation additionally relies on guardrail 5 blocking `set_config`:
1. **Read-only role.** Queries run as a dedicated database role (`agent_readonly`) that can only `SELECT`, and only from the allowed views.
2. **User isolation.** The allowed views (or row-level security policies behind them) filter every row by the current user, taken from a transaction-local setting that the backend sets from the authenticated JWT (`SET LOCAL app.user_id = ...`). The generated SQL never supplies the user ID, so a query cannot reach another user's rows.
3. **Statement timeout** of 5 seconds on the role.
4. **Single SELECT.** The SQL is parsed into a syntax tree before execution; exactly one `SELECT` statement is allowed. Multiple statements, DDL/DML, writes, and locking clauses are rejected.
5. **Allowlist.** Only the allowed views may be referenced, and only allowlisted functions may be called (aggregates, date/time, and string functions). Everything else is rejected, including system catalogs (`pg_catalog`, `information_schema`), `set_config` and `current_setting` (which could change the isolation setting), `pg_sleep`, `dblink`, and file or large-object functions.
6. **Row limit.** A `LIMIT` of at most 100 is enforced (added or lowered); hitting it sets `truncated: true`.
7. **Cost check.** `EXPLAIN` estimated cost above a configured threshold is rejected before execution.

Allowed views expose only non-sensitive history fields: contract `id`, `title`, `file_type`, `status`, `created_at`, `analyzed_at`, and finding `category`, `risk_level`, `quoted_text`. They never expose `source_text`, users' emails, or password hashes.

The question text and query results are sent to the LLM provider; this is covered by `docs/ai-data-policy.md`.

Rows are pseudonymized before the Answer step:
- each contract `title` is replaced with `[CONTRACT_n]`, since titles often name the client;
- `quoted_text` goes through the same pseudonymization rules as the analyzer, with party names taken from that contract's `source_text` (read by the backend, not by the agent role);
- placeholders in the answer are restored before the response is returned;
- the mapping is per request, in memory only;
- the router and SQL-generation steps receive only the question and the view schema, never rows.

The question itself is sent as typed, since SQL generation may need the names it contains (e.g. a title search). The History Search screen states this.

### Agent/MCP layer

Add a custom MCP server with exactly one tool: `query_risk_history(question: str)`.

- The MCP server is a **thin client of `POST /query`**. It holds no database credentials and runs no SQL itself, so all guardrails and user isolation stay in one place on the backend.
- It authenticates as one user with that user's access token, supplied through an environment variable when the MCP server is started.
- The tool returns the `HistoryQueryResult` as structured data. `401` and `422` errors are returned to the MCP client as tool errors with the API `message`.
- Transport: stdio (local MCP clients such as Claude Code or Claude Desktop).

The agent layer must preserve:
- authenticated user isolation;
- read-only database access;
- single-SELECT enforcement;
- server-side result limits.

### Backend report export

Implement `POST /contracts/{id}/export` on the backend, replacing the `501` stub. The request, the response, the [report content](#operation-details), and the frontend do not change.

- The file is generated in memory per request and streamed back; it is never stored.
- Libraries (approved 2026-10-06): `fpdf2` for PDF, with DejaVu Sans embedded so that non-Latin-1 characters render, and `python-docx` for DOCX.
- Generation is synchronous. A contract is at most 60,000 characters, so a report stays small.

### Pro tier and white-labeled reports

A paid plan on top of the MVP, specified in full before it is built. Intended split:

- **Free:** interactive analysis, the split-screen viewer, copying the email draft.
- **Pro:** unlimited PDF/DOCX report exports, and white-labeled reports: a custom freelancer/agency logo, custom header text, and no default `Generated by Anti-Scope Creep` footer. The legal disclaimer stays in every report.

Open points to settle in that specification: the payment provider; how a user's plan is stored and exposed (e.g. a `plan` field on `User`); whether Free keeps a limited number of exports; the error code for a gated export; and logo upload limits (format, size, dimensions). `ExportReportRequest` will gain optional branding fields; existing requests stay valid.

### Deployment

After the local MVP is stable:
- containerize the backend with Docker;
- add CI/CD with separate dev and prod environments;
- deploy the backend to an AWS Lightsail container service and the frontend to Cloudflare (Workers static assets), with Neon Postgres as the database;
- keep environment-specific configuration and secrets outside source control;
- add production hardening after functional MVP validation.

Details: `docs/architecture.md`.

### Observability

After deployment work:
- instrument backend operations with **OpenTelemetry**;
- capture traces for upload, extraction, analysis, database operations, and failures;
- expose operational dashboards and alerts in **Grafana**;
- monitor analysis latency, failure rates, stale analyses, API errors, and background-task failures;
- preserve application-level error codes for correlation with traces/logs;
- keep contract content (source text, prompts, model output, quotes, query rows) out of traces, logs, and metrics (details in `docs/architecture.md`).

### On-call agent

An on-call agent (a tool-calling loop on Gemini in GitHub Actions) reacts to Grafana alerts: it gathers logs, traces, and recent commits, reproduces the failure, and either opens a pull request with a minimal fix and passing tests, or explains why the alert is a false positive. It never commits to `main`, never deploys, and never changes infrastructure. Boundaries are documented in `docs/permissions.md`; the design is in `docs/architecture.md`.

---

## Implementation acceptance criteria

The work that implements and extends this specification is tracked as public issues, each with its own
acceptance criteria: [GitHub Issues](https://github.com/vadimvvlasov/anti-scope-creep/issues). How tasks,
agents and pull requests fit together: [`ai-workflow.md`](ai-workflow.md).

The MVP is complete when all of the following are true:

1. A new user can register and log in with email/password and receive a 24-hour HS256 JWT.
2. Protected endpoints enforce authenticated ownership with `user_id` and return `404` for contracts owned by other users.
3. A user can submit exactly one PDF, `.txt`, or pasted-text contract via `multipart/form-data`.
4. File size (5 MB) and text length (60,000 characters) limits are enforced exactly as specified.
5. PDFs are rejected when encrypted, corrupted, unparseable, or image-only.
6. Non-English and language-undetermined text is rejected before analysis.
7. Upload creates a contract, discards the binary, and transitions the contract to `analyzing` automatically.
8. The frontend polls every 2 seconds and stops at `done`, `failed`, or the 5-minute timeout.
9. The deterministic stub analyzer returns the fixture defined in this specification.
10. Findings are persisted with category, severity, exact quote, and explanation.
11. Multiple findings per category are supported.
12. Overall risk and severity counts are derived from findings, not stored redundantly.
13. An email draft is created only when at least one `high` or `medium` finding exists, and it contains bullets for those findings only.
14. Low-only and zero-finding analyses produce `email_draft = null`.
15. Analysis and email persistence are atomic.
16. Retries keep the previous findings/email until the new analysis succeeds; failed retries preserve them.
17. A contract stuck in `analyzing` longer than `ANALYSIS_STALE_AFTER_SECONDS` becomes `failed` on its next read or change, keeping previous results; a task that finishes after its run was superseded commits nothing. When the backend starts, a contract left in `analyzing` by a shutdown runs again (oldest first, one at a time), at most `ANALYSIS_MAX_RESUMES` times in a row (default 3), then it becomes `failed`.
18. A user can rename a contract up to 250 characters.
19. A user can permanently delete a done/failed contract; cascading findings/email are deleted.
20. Delete and retry return `409` during `analyzing`.
21. Contract History is server-side paginated (`page_size` max 50) and sorted newest first.
22. A `401` on any protected call clears the token, shows the session-expired message, and redirects to Login.
23. All API calls go through `src/services/api.ts`; the five screens (Login / Register, Contract History, Upload / Analyze, Contract Details, History Search) work fully against the mock, and the first four also work against the real API.
24. History Search shows quick-prompt chips, answers from mock data in mock mode (including the clarification and `422` cases), and shows `History search is coming soon.` on the real backend's `501`.
25. All backend errors use the standardized `{ "error": { "code", "message" } }` envelope.
26. The frontend shows the required legal disclaimer on Upload / Analyze and Contract Details.
27. The Client Email section has a working `Copy to Clipboard` button.
28. `openapi.yaml` describes the frontend-facing API contract without exposing backend implementation details.
29. `ContractDetail` includes `source_text`; every finding includes `suggested_change` and offsets that are either both `null` or a valid code-point range whose slice of `source_text` equals `quoted_text`.
30. Contract Details shows the split layout: the Contract Reader with severity-colored highlights, the Risk panel with cards and email, scroll sync in both directions, the `Show all risks` / `High & medium only` filter, and the stacked layout below 1024 px.
31. Every screen shows the author badge and a footer; the Methodology & Privacy dialog opens from both and contains only the accurate copy specified here.
32. Against the mock, `Export report` downloads an openable PDF and DOCX with the header, Executive Summary, Protocol of Disagreements, and Client Cover Letter; it is disabled without results. Against the real backend it shows `Report export is coming soon.` on `501`.
