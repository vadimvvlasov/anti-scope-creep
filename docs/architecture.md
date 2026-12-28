# Anti-Scope Creep — Architecture

This document describes how Anti-Scope Creep is built, hosted, deployed, and operated. Product behavior (screens, data model, API, status flow, error codes) is defined in `docs/spec.md`, which wins if the two ever disagree.

Target: **the lowest hosting cost**: free tiers everywhere, and the backend on the owner's own server (until November 2026 it ran on AWS Lightsail, see [Decisions](#decisions)). Free-tier numbers below were checked on 2026-09-29 and change often; re-check them before relying on them (see [Facts to re-verify](#facts-to-re-verify)).

---

## 1. System overview

```mermaid
flowchart LR
    U["Browser"] --> FE["React SPA<br/>Cloudflare Workers<br/>static assets"]
    FE -->|"HTTPS + JWT<br/>src/services/api.ts"| TS["Tailscale Funnel<br/>sidecar node"]
    TS -->|"HTTP, compose network"| BE["FastAPI container<br/>home server"]
    BE -->|"pooled connection"| DB[("Neon Postgres")]
    BE -->|"analysis"| LLM["Groq API"]
    BE -->|"OTLP"| OBS["Grafana Cloud<br/>metrics, logs, traces"]
    MCP["MCP server<br/>3 read-only tools"] -->|"REST API + login"| BE
    OBS -->|"alert webhook"| GH["GitHub Actions<br/>on-call agent"]
    GH -->|"pull request"| REPO["GitHub repo"]
```

| Component | Technology | Hosting | Notes |
|---|---|---|---|
| Frontend | React + TypeScript (Lovable) | Cloudflare Workers static assets (`frontend/wrangler.jsonc`) | Static SPA. All API calls in `src/services/api.ts`; full mock for backend-free runs. TanStack Start SPA mode, build output `frontend/.output/public`; the shell is `index.html`, and `not_found_handling: single-page-application` serves it for deep links. No Worker script: requests to static assets are free and unlimited. URLs: `anti-scope-creep.vadimvlasov.workers.dev` (prod), `anti-scope-creep-dev.vadimvlasov.workers.dev` (dev). Cloudflare Pages was the first plan; Wrangler now delegates new Pages projects to Workers. |
| API contract | `openapi.yaml` | repo | Contract between frontend and backend. |
| Backend | Python, FastAPI, `uv`, `pytest` | Home server, Docker Compose (`compose.server.yaml`) | One Docker image; per environment a compose project with the backend (512 MB, 1 CPU) and a Tailscale sidecar that makes it public through Funnel. See [`self-host.md`](self-host.md). |
| Database | PostgreSQL, SQLAlchemy, Alembic | Neon | Built-in PgBouncer pooling, branches for dev/prod. |
| LLM | Groq API | Groq cloud | Stub analyzer in Phase 1; Groq from the LLM phase. |
| Agents | Gemini tool-calling loop (on-call); LangGraph (planned, #86) | on-call agent in GitHub Actions; the text-to-SQL graph would run inside the backend | The on-call agent exists (section 5). The text-to-SQL graph behind `POST /query` is planned: the route answers `501` today. |
| MCP server | FastMCP, stdio | user's machine | Thin read-only client of the REST API (three tools, section 5). |
| Observability | OpenTelemetry → Grafana Cloud | Grafana Cloud free tier | Managed Prometheus-compatible metrics, Loki, Tempo. |
| CI/CD | GitHub Actions | GitHub | Deploys move an image tag in ghcr; the server pulls it. No credentials for the server in GitHub. |
| Images | Docker | GitHub Container Registry (public) | See [Container registry](#container-registry). |

---

## 2. Contract analysis flow

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant BE as FastAPI
    participant DB as Neon
    participant AN as Analyzer (stub / Groq)
    FE->>BE: POST /contracts (multipart)
    BE->>BE: validate, extract text, discard binary
    BE->>DB: insert contract (uploaded -> analyzing, run_id, started_at)
    BE-->>FE: 202 ContractDetail (analyzing)
    BE->>AN: background task (run_id)
    loop every 2 s, up to 5 min
        FE->>BE: GET /contracts/{id}
        BE->>DB: read (+ stale check)
        BE-->>FE: ContractDetail
    end
    AN->>DB: one transaction: check run_id, replace findings + email, status done
```

Rules that matter for the infrastructure (full definitions in `docs/spec.md`):
- **Keep until success:** a retry replaces findings and email only when it succeeds.
- **Run check:** a task commits only if the contract is still `analyzing` with the task's `analysis_run_id`.
- **Stale analysis rule:** an `analyzing` contract older than `ANALYSIS_STALE_AFTER_SECONDS` (default 600) becomes `failed` on its next read or change. This is the safety net for lost background tasks.
- **A stale run stops:** before each chunk and each email attempt the analyzer asks the store whether its run is still current (`analyzing` under its run id); if the contract was marked stale, retried or deleted it stops without writing and without failing the newer state (outcome `superseded`). One LLM call has a time budget of `ANALYSIS_STALE_AFTER_SECONDS` minus the request timeout (Groq 60 s, local `LOCAL_TIMEOUT`) minus 60 s: no new attempt starts after it, so one call ends before the stale limit. A stale limit too short for that fails the start of the backend. Quote matching is bounded too: the fuzzy match runs only for quotes up to 200 words, and the pseudonymizer's name pattern takes at most 8 words.
- **Resume after a start:** the home server is switched off at night, which loses the tasks in flight. At the start of the backend every contract still `analyzing` (no task of this process can be running yet) gets a new `analysis_run_id` and a fresh `analysis_started_at`, and runs again, the oldest first and one at a time (the local model has one slot). While one runs, the clocks of the ones waiting are restarted, so the stale rule does not fail a contract that is only waiting its turn; a run that hangs still goes stale as before. `contracts.analysis_resumes` counts the resumes in a row: at `ANALYSIS_MAX_RESUMES` (default 3, `0` turns the resume off) the contract goes to `failed` instead, so one that crashes the backend cannot loop; a start by the user resets the count. What is promised: an analysis started before a shutdown is finished after the next start. A request made while the server is off is not queued: the frontend says so (`docs/spec.md`, "Service hours notice").

### Background work in an always-on container

FastAPI `BackgroundTasks` run in the same process after the response is sent. The backend container runs all the time: CPU is not throttled between requests and nothing scales it to zero, so in-process tasks run normally after the `202` response. A container can still be replaced (a new image, a crash, a server reboot), and the stale rule covers that. The same held on AWS Lightsail, where the backend ran until November 2026.

**Decision:** in-process `BackgroundTasks` plus the stale rule. The analysis runner sits behind an interface (`AnalysisRunner.schedule(contract_id, run_id)`), so it can be swapped for a task queue (for example, SQS with a worker container in the same deployment) if tasks get lost too often. That swap changes no public API.

**Cost.** None beyond the server's own power and internet: Tailscale Funnel is on every plan, including the free one, and both environments run all the time. The price is availability: one machine on a home connection, no second host, so a power or internet outage takes the backend down (the frontend on Cloudflare stays up). Funnel traffic also has bandwidth limits that cannot be configured, which is fine at this scale.

Server settings: one compose project per environment (`asc-prod`, `asc-dev`), the backend read-only with all capabilities dropped, 512 MB and 1 CPU (the image was tuned for 512 MB on Lightsail Nano, see `HASH_CONCURRENCY` in `app/auth.py`), a health check on `GET /health` (no database query, so Neon can scale to zero), the port bound to `127.0.0.1` only. Public HTTPS comes from the environment's own Tailscale node (`https://asc-<env>.<tailnet>.ts.net`), which terminates TLS and proxies to the backend over the compose network. Containers cannot reach the home LAN. Details and the steps: [`self-host.md`](self-host.md).

---

## 3. Database (Neon)

### Connections

| Use | Endpoint | Settings |
|---|---|---|
| Application (`DATABASE_URL`) | **pooled** (`-pooler` host, PgBouncer transaction mode) | Disable server-side prepared statements (psycopg 3: `prepare_threshold=None`); `pool_pre_ping=True` because Neon suspends idle compute; small pool (`pool_size=5`). |
| Text-to-SQL agent (`AGENT_DATABASE_URL`) | pooled | Role `agent_readonly`; every query in an explicit transaction. |
| Migrations (`MIGRATIONS_DATABASE_URL`) | **direct** (no pooler) | Alembic needs session-level features that PgBouncer transaction mode does not provide. |
| CI tests | Postgres service container in GitHub Actions | No Neon usage in CI. |

Local development uses a single Postgres container (`docker run ... postgres:16`); unit tests may use in-memory SQLite where no Postgres-specific behavior is involved.

### Environments

- Neon branch `production` → prod.
- Neon branch `dev` → dev (branched from `production`, can be reset).
- Region: AWS `eu-central-1` (Frankfurt). It was the same region as the backend on Lightsail; the backend now runs on a home server, so each query crosses the internet instead of staying inside one AWS region.

### Roles and isolation for the text-to-SQL agent

```sql
-- views run with the owner's privileges; agent_readonly never touches base tables
CREATE VIEW agent_contracts WITH (security_barrier) AS
  SELECT id, title, file_type, status, created_at, analyzed_at
  FROM contracts
  WHERE user_id = current_setting('app.user_id', true)::uuid;

CREATE VIEW agent_findings WITH (security_barrier) AS
  SELECT f.contract_id, f.category, f.risk_level, f.quoted_text
  FROM risk_findings f
  JOIN contracts c ON c.id = f.contract_id
  WHERE c.user_id = current_setting('app.user_id', true)::uuid;

CREATE ROLE agent_readonly LOGIN PASSWORD '...';
GRANT SELECT ON agent_contracts, agent_findings TO agent_readonly;
ALTER ROLE agent_readonly SET statement_timeout = '5s';
```

Per query, the backend runs `BEGIN; SET LOCAL app.user_id = '<id from JWT>'; <validated SELECT>; COMMIT;`. `SET LOCAL` is transaction-scoped, so it is safe with PgBouncer transaction pooling. If the setting is missing, `current_setting(..., true)` returns `NULL` and the views return no rows, so the default is to fail closed.

These objects are created by an Alembic migration; the role password comes from a secret.

---

## 4. LLM (Groq)

### Model choice

Groq removed `llama-3.3-70b-versatile` and `llama-3.1-8b-instant` from its free and developer tiers on 2026-08-16. The free tier now serves `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, and `qwen/qwen3.8-27b` (checked 2026-10-05).

**Decision: one model for everything, `openai/gpt-oss-120b`** (`GROQ_MODEL`), used for contract analysis, the email, and all text-to-SQL steps.

- Free-tier limits for `gpt-oss-120b`, `gpt-oss-20b` and `qwen/qwen3.8-27b` are the same: **30 requests/min, 1,000 requests/day, 8,000 tokens/min, 200,000 tokens/day**.
- With equal limits, `gpt-oss-120b` stays the choice: it is the largest of the three. `qwen/qwen3.8-27b` replaced `qwen3-32b` and has not been benchmarked for this project; compare it in the Phase 3 eval if quality is a problem.
- It is a reasoning model: request `reasoning_effort: "medium"` (`GROQ_REASONING_EFFORT`). Phase 3 started on `"low"` to keep reasoning tokens out of the per-minute budget; the eval moved production to `"medium"`, which cut false alarms on the freelance set from 6 to 3 for about 19% more tokens (`docs/eval.md`, Providers).
- Trade-off: analysis and history queries share one quota of 200,000 tokens/day. The limiter below covers both.
- Limits are counted per model inside the organization (checked 2026-10-06: a request to `gpt-oss-20b` did not lower the `gpt-oss-120b` counter). So `gpt-oss-20b` can serve as a fallback when the daily quota of `gpt-oss-120b` runs out; same provider, same ZDR and data policy. Its quality has not been measured yet.
- The dev, prod and local keys are separate for revoking and accounting, not for quota: all keys of the organization share the same limits.
- The daily token limit is a rolling bucket, not a counter reset at midnight: it refills at about 139 tokens/min (200,000 / 1,440), about 8,300 tokens/hour. The response headers show only the per-minute token budget and the daily requests; the daily token state is visible only in a `429` ("tokens per day (TPD): Limit 200000, Used …, Requested …", seen 2026-10-14). An eval run draws from the same bucket as prod, so Groq eval runs go in portions of about 100,000 tokens with hours in between, never right before a demo.

### Consequences for analysis

- The product limit is **60,000 characters** (about 20 pages at about 2,900 characters per page, the CUAD average; typical freelance contracts and SOWs are 3–10 pages, an MSA with its SOW fits with room to spare). Raised from 30,000 on 2026-10-11: at 30,000 only 238 of the 510 CUAD contracts (47%) fit, and only 14 with an Uncapped Liability clause; at 60,000, 365 (72%) and 55. Above that, time per contract is the constraint (below), not the model context (131K tokens).
- A long contract cannot go in one request: its tokens plus the prompt and the output exceed 8,000 tokens/min.
- **Chunking:** split `source_text` on paragraph boundaries into chunks of up to about 12,000 characters (about 3,000 tokens). With the system prompt (about 1,500 tokens) and structured output including reasoning (up to about 2,000 tokens), one request stays near 6,500 tokens: one chunk per minute at most.
- Measured with `gpt-oss-120b`: 30,000 characters (3 chunks plus the email) take about 11,000 tokens and 2.5 minutes; a 55,000-character CUAD contract (5 chunks plus the email) about 19,000 tokens and 3 minutes. A maximum-size contract is therefore about 21,000 tokens and **about 3.5 minutes**, inside the frontend's 5-minute polling window. Two maximum-size analyses at once share the per-minute budget and take about 7 minutes: the UI shows `Analysis is taking longer than expected`, and `ANALYSIS_STALE_AFTER_SECONDS` (600) still leaves room. 100,000 characters would take 6 minutes or more for one contract.
- Daily budget: about 9 maximum-size contracts per day, or many more short ones (a 3,000-character contract is about 2,000 tokens), minus history queries. Enough for development and a demo.
- A token-bucket limiter in the backend spaces requests below the per-minute limit; `429` responses are retried with exponential backoff (up to 5 attempts, honoring `retry-after`). When retries are exhausted, the analysis fails with the normal failure rule.
- Output cap: `max_completion_tokens` is 2,000 per request, reasoning included. An answer cut at the cap (`finish_reason: "length"`) is unfinished JSON: it is never parsed, so the cap cannot silently drop findings. It is asked again once with 4,000; a second cut fails the analysis. On Groq free the retry of a full chunk is about 8,500 tokens, above the 8,000 tokens/min limit: the limiter waits for a full bucket and the provider decides whether to accept it; a rejection fails the analysis as before. The eval cache records each call's output tokens, budget and finish reason, so cuts show up in the numbers.
- Invalid generation: a `400` "Failed to validate JSON" (`json_validate_failed`) means one generation broke the schema. It is asked again once; a second one fails the analysis. Seen once in the first eval (1 of 12 contracts), and the repeat succeeded. Every other `400`, such as a schema outside the strict subset, fails at once, because asking again cannot fix it. The `failed_generation` field (model output with contract text) never reaches logs or exceptions.
- Structured output is validated with Pydantic; quotes are verified against `source_text` (spec: Quote verification). The email is generated in a final request from the verified `high` and `medium` findings.

If the limits still hurt: use the CUAD/LoRA classifier to preselect candidate clauses and send only those to the LLM, or move to a paid Groq tier.

### Local model (`ANALYZER=local`)

The self-hosted environments run the same analyzer (same prompts, same client) on a local OpenAI-compatible server: the standalone `strata-glimmer` container with Muse Glimmer 1.5 30B (`UD-Q4_K_XL`, `q8_0` KV cache, 512K context), model id `muse-glimmer-1.5-30b` (`LOCAL_MODEL`, the default). Setup: [`self-host.md`](self-host.md), section 8.

- **Whole contract, not 12,000-character chunks:** `LOCAL_CHUNK_CHARS` (default 60,000, the product limit) sends a contract up to that size in one request; a longer one is still split on paragraph boundaries at that size. The Groq limits above do not apply to a local server, and the chunks were the cause of the false alarms that failed the eval gate: an indemnity cap or a payment term in another chunk was not seen. With the whole contract Glimmer passed the gate in 19.5-38.1 s per contract against 24.4-63.8 s for Qwen4 and 123.4-219.0 s for Bonsai 2 27B ([`eval.md`](eval.md), "Muse Glimmer 1.5 30B"). Groq and Gemini keep 12,000.
- The server reports a context of 524,288 tokens (`n_ctx`; `/props`, checked 2026-12-20) and used 21,310 MiB of the 24 GB VRAM after load; the longest request in the eval had 15,224 prompt tokens.

### Data policy

Contract text and history-query results are sent to Groq. Before the Groq analyzer is enabled, `docs/ai-data-policy.md` describes what is sent, to whom, retention on the provider side, and what the app stores. The Upload / Analyze screen states that text is sent to a third-party AI provider (spec requirement).

- **Pseudonymization before every Groq call** (spec: Pseudonymization rules). A rule-based `Pseudonymizer` (regex plus party names from the preamble and signature block) sits between the analyzer / text-to-SQL Answer step and the Groq client. It returns the pseudonymized text and an in-memory mapping, and restores placeholders in the model output before quote verification. No NER library in the MVP; Presidio or spaCy is a new dependency to discuss first.
- **Zero Data Retention.** By default Groq does not retain inference data, but may keep it for up to 30 days for reliability troubleshooting and abuse monitoring. Enable ZDR in the Groq console (Settings → Data Controls) for the project's organization before the Groq analyzer is enabled in any environment. It is an account setting, not code: record the date it was enabled in `docs/ai-data-policy.md`.
- **Location.** Groq stores customer data in Google Cloud buckets in the United States. `docs/ai-data-policy.md` states this.

---

## 5. Agent layer

### Text-to-SQL graph (behind `POST /query`)

**Status: planned ([#86](https://github.com/vadimvvlasov/anti-scope-creep/issues/86)).** `POST /query` answers `501 FEATURE_NOT_AVAILABLE` today; this section is the design the issue implements.

The router classifies the **question**; uploads never go through it, since they have their own endpoint and screen.

```mermaid
flowchart TD
    Q["POST /query<br/>question + JWT"] --> R{"router"}
    R -->|"needs_clarification"| C["200: clarifying question<br/>sql = null"]
    R -->|"not_supported"| X["422 QUERY_NOT_SUPPORTED"]
    R -->|"history_query"| S["generate SQL<br/>over agent_* views"]
    S --> G1["parse: exactly one SELECT"]
    G1 --> G2["allowlist: agent_* views,<br/>allowlisted functions only"]
    G2 --> G3["enforce LIMIT 100"]
    G3 --> G4["EXPLAIN cost check"]
    G4 --> E[("execute as agent_readonly<br/>SET LOCAL app.user_id<br/>statement_timeout 5s")]
    E --> A["answer from rows"]
    A --> OK["200 HistoryQueryResult"]
    G1 -->|"reject"| X
    G2 -->|"reject"| X
    G4 -->|"too costly"| T["422 QUERY_TOO_EXPENSIVE"]
    E -->|"timeout"| T
```

Security layers, strongest first:
1. **Database role** `agent_readonly`: `SELECT` on two views only. A bypassed application check still cannot write or read base tables.
2. **User isolation** in the views via `SET LOCAL app.user_id`: the generated SQL never carries a user ID. This, not the parser, protects users from each other.
3. **Statement timeout** 5 s on the role.
4. **Parser checks** (SQL syntax tree): single `SELECT`, allowlisted relations and functions, no locking clauses. The function allowlist matters for isolation: `SELECT set_config('app.user_id', ...)` is a valid single `SELECT` that would rewrite the user setting, so `set_config` and `current_setting` must never be callable. Using an allowlist rather than a denylist keeps new or overlooked functions out by default.
5. **LIMIT** 100 and **EXPLAIN** cost threshold.

The main threat is **prompt injection**: a question, or a quoted clause in the data, trying to steer the model. Layers 1 and 3 hold no matter what SQL the model produces. Layer 2 holds as long as the function allowlist in layer 4 blocks `set_config`. It is worth testing whether `EXECUTE` on `set_config` can be revoked for `agent_readonly` on Neon; if it can, isolation stops depending on the parser.

Tests for this layer include adversarial SQL: multiple statements, writes, catalog access, `set_config`, `pg_sleep`, and a query that tries to read another user's contracts.

### MCP server

- Three read-only tools in `mcp-server/server.py`: `service_status`, `list_contracts`, `get_findings`.
- A thin HTTP client of the REST API; configured with `ASC_API_URL` (a local backend only, unless `ASC_ALLOW_REMOTE=1`) and `ASC_EMAIL` and `ASC_PASSWORD` of a test account; it logs in and keeps the token in memory.
- Planned with the text-to-SQL agent (#86): a `query_risk_history(question)` tool over `POST /query`.
- No database credentials, no SQL, no guardrail code.
- Transport: stdio, for local clients (Claude Code, Claude Desktop).

### On-call agent

```mermaid
flowchart TD
    AL["Grafana alert"] -->|"webhook -> repository_dispatch"| WF["GitHub Actions: on-call.yml"]
    WF --> GC["gather context:<br/>Loki logs, Tempo traces, git log"]
    GC --> RP["reproduce with tests"]
    RP --> CL{"real bug?"}
    CL -->|"yes"| FX["minimal fix + run tests"]
    CL -->|"no / unsure"| FP["explain false positive,<br/>label needs-human-review"]
    FX --> PR["open PR on oncall/* branch"]
    FP --> IS["comment on issue"]
```

How it is built (`.github/workflows/on-call.yml`):
- `scripts/oncall_gather.py` queries Prometheus, Loki and Tempo with read-only credentials and writes one Markdown file: the alert, counts by outcome and code, error and warning log lines, traces with errors (for an error span: the exception type and the last frames of its traceback, from the span's exception event), the latest commits. Every value is cut and cleaned, and the file says on top that it is data, not instructions. Nothing of it goes to the public job log.
- `scripts/oncall_agent.py` is a tool-calling loop on Gemini (free tier, `gemini-3.5-flash-lite`, through the OpenAI-compatible endpoint), with the system prompt in `ops/on-call-prompt.md`. Its tools: read, list and search the repository; replace a file under `backend/app/`, `backend/tests/` or `frontend/src/` (not `prompts.py`); run backend pytest on a target under `tests/`; `finish` with `fix`, `false_positive` or `needs_human`. The loop has a budget of 40 turns. The model is told when 4 turns and when 1 turn are left, and on the last 2 turns `finish` is the only tool it is offered, so a fix written late still gets a verdict. Both came from the drill of 2026-10-21: one run wrote its fix on its last of 24 turns and ended without a verdict; another ignored the warnings and kept reading files up to turn 40, because its context did not name the exception (now it does, see above).
- The model never gets a GitHub token: the workflow has two jobs. `investigate` holds the Gemini key and the Grafana read token with `contents: read` only, and runs the backend tests, including any the model wrote, in a container with no network, no credentials and a read-only tree. `publish` holds the write token, runs no code from the agent's tree, checks the patch's paths again and applies it to a fresh checkout. `verify` turns a fix into a pull request only if every changed file is in the allowed paths and the whole backend suite passes; anything else becomes an issue labelled `needs-human-review`. `.github/scripts/oncall-publish.sh` writes both from fixed templates, quotes the agent's text and defuses `@`-mentions, then starts CI on the branch (a pull request opened with `GITHUB_TOKEN` starts no workflow by itself).
- **Which code it investigates.** `repository_dispatch` always runs the workflow file of `main`, but the fault is in what was deployed. The alert therefore carries `ref`: the `service_version` label of the series that fired (`sha-<short sha>`, the image tag). The workflow strips `sha-`, requires a hex commit id that is an ancestor of `origin/main` (code that passed a pull request and the required checks; a branch name, an unknown commit or a commit only on another branch fails the run before any secret is used), and checks that commit out into a separate `git worktree`. The agent's scripts and prompt always come from `main`, so an old commit is investigated by the current agent. A fix branch starts from the deployed commit; the pull request to `main` is what a person reviews. A manual run takes the same value as the `ref` input (empty means `main`).

Boundaries (enforced by workflow permissions, and documented in `docs/permissions.md`):
- Write access only to `oncall/*` branches, pull requests, and issues. Never pushes to `main`.
- The workflow has no deploy credentials, no Neon access and no access to the server; it reads Grafana with a read-only token.
- If classification is unsure, the default is "explain + needs human review", never a silent fix.
- Merging and promoting to prod stay human. The chain was run end to end on a planned fault on 2026-10-21 (alert, email, webhook, agent, fix pull request, review, merge): [`ops/diagnosis/2026-10-21-oncall-drill.md`](../ops/diagnosis/2026-10-21-oncall-drill.md).
- Telemetry is untrusted input: log lines carry request paths anyone can send. The prompt says so, the agent has no network besides the model API, and a fix still needs a person to merge it.

---

## 6. Observability

- **Instrumentation:** OpenTelemetry SDK in the backend, with auto-instrumentation for FastAPI and HTTPX (the Groq client), a query tracer on SQLAlchemy engine events (one `db SELECT` span per query with the dialect and the operation only: `opentelemetry-instrumentation-sqlalchemy` refuses sqlalchemy 2.1 and records the SQL text), plus manual spans for extraction, each analysis chunk, quote verification, and the text-to-SQL graph nodes.
- **Export:** OTLP over HTTP directly to the Grafana Cloud OTLP gateway, with no collector sidecar. Pull scraping would need a public metrics endpoint on the container service, so push is simpler. Flush exporters on `SIGTERM`, when a deployment replaces the container.
- **Logs:** structured JSON to stdout, with `trace_id`, `contract_id`, and error `code`. They go to the container's log on the server (`docker compose logs`, kept up to 30 MB per container) and to Loki through OTLP logs.
- **No contract content in telemetry.** Grafana Cloud is another third party. Spans, span attributes, span events, and logs never contain `source_text`, prompts, model responses, `quoted_text`, history-query rows, or the pseudonymization mapping. HTTPX instrumentation must not record request or response bodies. Only sizes, counts, IDs, model name, token usage, and error codes are recorded. A test asserts that a fixture contract's text does not appear in exported spans or logs.
  - **Exceptions carry where, not what.** An exception message can hold contract text (a title, a clause that a handler put into it). The manual spans record only the exception type. The FastAPI server span and the OpenTelemetry log handler used to record the full message and traceback (found on 2026-10-21 in the trace of the on-call drill); `ExceptionScrubber` (a span processor that runs before the exporter) and `ScrubbedLoggingHandler` now export the exception type and the traceback frames (`file:line in function`, no source lines, no message), and a span status `Type: message` is cut to `Type`. The JSON log on stdout, the operator's own, keeps the whole traceback. Tests: `backend/tests/test_telemetry_exceptions.py`.
- **Metrics:**
  - `analyses_total{outcome=done|failed|stale|superseded|resumed}` (`superseded`: a newer run replaced this one; `resumed`: a start of the backend took an interrupted analysis up again, and the run counts again under its own outcome; leave both out of the failure rate: the alert rules already filter `done|failed|stale`)
  - `analysis_duration_seconds{outcome}`
  - `llm_requests_total{model,status=ok|rate_limited|server_error|network_error|invalid_json|client_error}` (one per HTTP attempt), `llm_tokens_total{model,kind=input|output}`, `llm_rate_limited_total{model}`
  - `llm_request_duration_seconds{model}` (one chunk or the email request: shows whether a slow analysis is the model or the queue in front of it)
  - `llm_output_truncated_total{model,retried=true|false}`: answers cut at `max_completion_tokens` (`finish_reason: "length"`, section 4); `true` when a retry follows, `false` when the cut was final, so `retried="false"` is the alert
  - `llm_cost_usd_total{model}`: not implemented yet; it needs a paid tier with a price per model
  - `findings_dropped_total{reason=quote_not_found|placeholder_not_restored|invalid_finding|invalid_after_restore}`
  - `api_errors_total{code}` (the error envelope's code, upper case, for example `CONTRACT_NOT_FOUND`)
  - All of our own counters are created with the value 0 at startup (`init_series`) and flushed at once. A counter that first appears with a value has no earlier sample, and Prometheus `increase()` reads its first events as nothing (seen on dev: `UNAUTHORIZED=3` gave an increase of 0). The instrumentation's own series (`http_server_duration_milliseconds_count` by status code) are created lazily and have this flaw, so alerts use our counters, for example `api_errors_total{code="INTERNAL_ERROR"}` for 5xx, not the HTTP histogram.
  - `history_queries_total{route,outcome}`: not implemented yet, `POST /query` answers `501` until the text-to-SQL agent exists
- **Manual spans:** `contract.extract` (file type, bytes, characters), `analysis.run` (contract id), and inside it `analysis.pseudonymize`, one `analysis.chunk` per chunk, `analysis.verify_quotes` (findings returned and kept), `analysis.email`, and `llm.complete_json` around every model call (model, schema, token counts, finish reason). A failed span carries the exception type or a short code (`analysis_failed`), never the message. The background analysis runs inside the request's trace, so one `trace_id` covers upload, queries and analysis.
- **Alerts:**
  - **Implemented** (two rules in `ops/grafana/alert-rules.yaml`): analysis failure rate > 20 % over 15 minutes (at least 3 analyses in the window), and any 5xx (`api_errors_total{code="INTERNAL_ERROR"}`);
  - **Planned, not built:** any `stale` outcome; p95 `GET /contracts/{id}` latency > 2 s; LLM daily budget (on Groq free, `llm_tokens_total` over the last 24 h above 80 % of the 200,000 tokens/day quota, so analyses do not start failing at the end of the day without warning; on a paid tier, a budget alert in the provider's billing console instead); any truncated answer that failed after its retry.
- **Who gets an alert:** two contact points in Grafana. The on-call agent gets the webhook (see On-call agent); a person gets an email (or Telegram) for every alert at the same time. The agent never replaces the human notification: it can misclassify, and only a person merges and promotes.
- **Local stack before Grafana Cloud:** the `grafana/otel-lgtm` image (Grafana, Prometheus, Loki and Tempo with an OTLP endpoint in one container) as an optional service in `compose.yaml`. Instrumentation, dashboards and alert rules are checked locally on all three signals without spending the cloud free-tier limits; switching to Grafana Cloud changes only `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS`.
- **Health:** `GET /health` returns `200` without touching the database; `GET /health/ready` checks the database. `GET /version` returns the image tag (`APP_VERSION`, `sha-<short-sha>`, `local` for untagged builds). These are operational endpoints, listed in `openapi.yaml` but not used by the frontend; the frontend footer shows its own build tag, which comes from the same commit.

Grafana Cloud free tier (metrics, logs, traces with limited retention) is enough for this project.

---

## 7. CI/CD and environments

```mermaid
flowchart LR
    PR["pull request"] --> CI["ci.yml:<br/>backend tests + Postgres,<br/>frontend tests + build,<br/>e2e, Semgrep"]
    M["push to main"] --> CI2["ci.yml"] --> DEV["deploy-dev.yml:<br/>image sha-tag -> ghcr,<br/>migrate Neon dev,<br/>move :dev, wait for /version,<br/>Workers dev, smoke test"]
    WD["workflow_dispatch<br/>(tag, approval)"] --> PROD["promote-prod.yml:<br/>same image,<br/>migrate Neon production,<br/>move :prod, wait for /version,<br/>Workers prod, smoke test"]
    DEV -.->|":dev tag"| SRV["home server:<br/>asc-pull.timer,<br/>pull + up every 5 min"]
    PROD -.->|":prod tag"| SRV
```

### Workflows

All workflows use GitHub-hosted runners, which are free for public repositories. A self-hosted runner saves nothing here and exposes the machine to workflows triggered from forks. That is also why the deploy is pull-based: the server pulls images on its own timer, and nothing in GitHub can reach it.

1. **`ci.yml`** (pull requests and pushes):
   - backend: `uv sync`, linter if configured, `uv run pytest` against a Postgres service container;
   - frontend: `npm ci`, `npm test`, `npm run build`;
   - end-to-end: Playwright against backend + Postgres + built frontend (integration-testing criterion);
   - Semgrep scan, with results saved as a workflow artifact.
2. **`deploy-dev.yml`** (after CI passes on `main`):
   - build the image once, only on `main`: tag it with the full commit SHA (the alias `sha-<short-sha>` is written once; `sha-<short-sha>` is also baked in as `APP_VERSION`), push it to `ghcr.io` and pass its digest on;
   - `alembic upgrade head` on the Neon `dev` branch (direct endpoint), run with the same image;
   - point the `:dev` tag at that image (`docker buildx imagetools create`, no rebuild); the server's timer pulls it within 5 minutes, and the workflow polls `GET /version` on `BACKEND_URL` until it reports the new tag (`scripts/wait_version.py`, up to 10 minutes);
   - build the frontend with `BACKEND_URL` as `VITE_API_URL` and deploy it to the Cloudflare Worker `anti-scope-creep-dev` (`wrangler deploy --env dev`);
   - smoke test: `GET /health/ready`, `GET /version` equals the image's `APP_VERSION`, register + upload + poll with the stub.
3. **`promote-prod.yml`** (`workflow_dispatch` with an optional image tag, GitHub Environment `prod` with a required reviewer; an empty tag means the head commit of the last successful `deploy-dev` run):
   - reuses the **same image** tested in dev;
   - migrations on the Neon `production` branch;
   - points the `:prod` tag at it and waits until the server runs it;
   - builds the frontend with the prod `BACKEND_URL` as `VITE_API_URL` (the frontend is rebuilt per environment because Vite inlines env vars at build time) and deploys it to the Cloudflare Worker `anti-scope-creep` (`wrangler deploy`);
   - smoke test.

   Before the approval gate, a job checks that the tag is `sha-<short-sha>` or a full SHA of a commit on `main`, that the image exists in ghcr and that its revision label equals the full SHA; the deploy then uses the image digest. Both deploy workflows share the steps after the image build through the reusable workflow **`deploy.yml`** (migrate, move the tag, wait, frontend Worker, smoke test).
4. **`on-call.yml`** (`repository_dispatch` from Grafana): see [On-call agent](#on-call-agent).

Migrations run **before** the new revision takes traffic, so they must be backward-compatible with the running revision (add columns first, remove them in a later release).

### Container registry

The image is a public package on `ghcr.io` (the repository is public too), so the server pulls it without a login. If it ever has to be private, the server logs in with a read-only token ([`self-host.md`](self-host.md), section 4). The environment tags `:dev` and `:prod` are the deploy: the workflows move them, the server follows them.

### Authentication to clouds

- GitHub → ghcr: the job's own `GITHUB_TOKEN` with `packages: write`, to move the environment tags. Nothing else: GitHub holds no credentials for the server.
- GitHub → Neon: `MIGRATIONS_DATABASE_URL` per environment, for Alembic from the runner.
- Until November 2026, GitHub → AWS: OIDC identity provider `token.actions.githubusercontent.com` and one IAM role per GitHub Environment, which only this repository could assume. The trust policies match GitHub's immutable subject claim (`repo:vadimvvlasov@48059972/anti-scope-creep@1393514697:environment:<env>`): repositories created after 2026-07-15 get it by default, and it keeps a recreated repository with the same name from assuming the roles. `asc-github-deploy-dev` (environment `dev`) could create, deploy to and delete container services, because dev was ephemeral. `asc-github-deploy-prod` (environment `prod`) could only create and read deployments. No IAM access keys were stored in GitHub. The AWS account is closed; the roles went with it.
- GitHub → Cloudflare: API token limited to Workers Scripts edit on this account, stored as an environment secret.

---

## 8. Configuration and secrets

| Variable | Where | Secret | Purpose |
|---|---|---|---|
| `DATABASE_URL` | backend | yes | Pooled Neon URL (app role). |
| `AGENT_DATABASE_URL` | backend | yes | Pooled Neon URL (`agent_readonly`). |
| `MIGRATIONS_DATABASE_URL` | CI deploy jobs | yes | Direct Neon URL for Alembic. |
| `JWT_SECRET` | backend | yes | HS256 signing key. |
| `GROQ_API_KEY` | backend | yes | Groq access. |
| `GROQ_MODEL` | backend | no | Model ID, default `openai/gpt-oss-120b`. |
| `GROQ_REASONING_EFFORT` | backend | no | `low`, `medium` (default) or `high`. |
| `ANALYZER` | backend | no | `stub`, `groq` or `local`. |
| `LOCAL_API_URL`, `LOCAL_API_KEY` | backend | key yes | The local model server (`ANALYZER=local`, `self-host.md` section 8). |
| `LOCAL_MODEL` | backend | no | Default `muse-glimmer-1.5-30b`. |
| `LOCAL_CHUNK_CHARS` | backend | no | Default 60,000: a contract up to this size goes to the local model in one request. |
| `ANALYSIS_STALE_AFTER_SECONDS` | backend | no | Default 600. |
| `ANALYSIS_MAX_RESUMES` | backend | no | Default 3: how many times in a row a start of the backend takes up an interrupted analysis again; `0` turns it off. |
| `CORS_ORIGINS` | backend | no | Comma-separated exact origins (the `workers.dev` frontend of the environment, `http://localhost:5173`). No wildcards. |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` | backend | headers yes | Grafana Cloud OTLP. |
| `VITE_API_URL`, `VITE_USE_MOCK` | frontend build | no | See spec. |
| `ASC_API_URL`, `ASC_EMAIL`, `ASC_PASSWORD`, `ASC_ALLOW_REMOTE` | MCP server | password yes | MCP thin client of a test account on a local backend. |

- Runtime secrets (`DATABASE_URL`, `JWT_SECRET`, `GROQ_API_KEY`, the OTLP headers, the Tailscale auth key) live in one env file per environment on the server, mode 600, owned by the stack user, outside the repository clone (`.env.server.example` lists them). Anyone with root or `docker` group access on the server can read them, so that access stays with the owner. GitHub Environments hold only what the workflows use: `MIGRATIONS_DATABASE_URL` and the Cloudflare token.
- `.env.example` in `backend/` and `frontend/` lists every variable with placeholder values; `.env` is git-ignored.

---

## 9. Security notes

- JWT in `localStorage` is readable by injected scripts. Accepted for the MVP. Mitigated by a strict Content-Security-Policy in the `_headers` file of the static assets and by never rendering contract text as HTML.
- CORS: an explicit origin list and the `Authorization` header allowed; credentials mode is not needed, since tokens are not cookies.
- Uploads: 5 MB limit checked before extraction; extension, MIME, and magic bytes checked; PDFs parsed in memory with no disk writes.
- Ownership: every contract query filters by `user_id`; other users' contracts return `404`.
- Deterministic scan: Semgrep in CI. AI-assisted audit: the reviewer subagent's output on real PRs is kept as an artifact.
- `docs/permissions.md`: what each agent (coding agents, on-call agent, text-to-SQL agent, MCP server) may and may not do.
- `docs/ai-data-policy.md`: which data goes to which LLM provider.

---

## 10. Phases and course rubric

### Recommended build order

| Phase | Scope | Result |
|---|---|---|
| 1 | Lovable frontend + mock, `openapi.yaml`, FastAPI in-memory, then SQLAlchemy + Postgres | Full product locally with the stub analyzer |
| 2 | Docker, CI/CD, Neon, AWS Lightsail (a home server since November 2026), Cloudflare Workers static assets, dev/prod | Deployed MVP |
| 3 | Groq analyzer (chunking, quote verification, data policy) | Real findings |
| 4 | OpenTelemetry, Grafana Cloud, alerts, on-call agent | Observable system + diagnosis artifact |
| 5 | Text-to-SQL graph behind `/query`, MCP server | History Search works on the real backend |
| 6 | Agent extension pack, security artifacts, README reproducibility | Submission-ready |
| Stretch | CUAD/LoRA classifier + MLflow | Clause preselection before the LLM |

Deadlines: Project 1 on 2026-10-27 (00:00 CET), Project 2 on 2026-11-17 (the same project, the
same criteria). The Project 1 submission has phases 1 to 4, the MCP server of phase 5 and the agent
pack; the text-to-SQL graph behind `/query`, the rest of phase 5, is planned for Project 2
([#86](https://github.com/vadimvvlasov/anti-scope-creep/issues/86)).

This order moves the Groq analyzer ahead of LoRA: it is cheaper to build, makes the product real sooner, and the free-tier limits it exposes give LoRA a concrete purpose (preselection).

### Project 1 submission

The final rubric of the course (published on 2026-10-16) scores observability, alerting on user impact
and an on-call agent as criteria 10 to 12, up to 5 of the 24 points. So phase 4 was done in full before
the submission, not cut down to a runbook as first planned: OpenTelemetry in the backend, a Grafana Cloud
dashboard and two alert rules, and the on-call agent, rehearsed once end to end on a planned fault
([`ops/diagnosis/2026-10-21-oncall-drill.md`](../ops/diagnosis/2026-10-21-oncall-drill.md)).

### Rubric coverage

The 12 criteria of the course rubric, the evidence for each and what is open: [`rubric.md`](rubric.md).

## Decisions

Decided on 2026-09-29; backend hosting changed on 2026-10-04 and again on 2026-11-15; the LLM provider plan on 2026-10-12. No open decisions right now.

| Topic | Decision | Revisit when |
|---|---|---|
| Maximum contract length | 60,000 characters, all phases (raised from 30,000 on 2026-10-11 for CUAD coverage, see section 4) | Moving prod to Gemini: 150,000 characters for Gemini, 60,000 for Groq |
| LLM model | One Groq model, `openai/gpt-oss-120b`, for analysis and text-to-SQL in dev and prod. The eval also runs Gemini 3.5 Flash-Lite. After the Project 1 submission prod moves to Gemini on a paid tier: the free tier forbids confidential data and serving users in the EEA, Switzerland or the UK ([terms](https://ai.google.dev/gemini-api/terms)) | Project 1 is submitted (2026-10-27), or Groq changes free-tier models or limits |
| CUAD/LoRA + MLflow | **Stretch goal**, built only after phases 1–6. Role: preselect candidate clauses before the LLM | Core phases are done before the capstone deadline |
| Background execution | In-process `BackgroundTasks` in an always-on container, plus the stale-analysis rule. A task queue is the fallback behind the runner interface | Analyses are regularly lost (stale outcomes in metrics) |
| Backend hosting | The owner's home server: Docker Compose, one Tailscale sidecar with Funnel per environment, images pulled by a timer ([`self-host.md`](self-host.md)). Decided on 2026-11-15, after the AWS account was found closed on 2026-11-13 (the nightly `dev-down` run failed to assume its role). Before that: AWS Lightsail container services (Nano, `eu-central-1`) on Free Tier credits, from 2026-10-04; Google Cloud Run was the first choice, but a Google Cloud billing account could not be created (`OR_BACR2_59`). Cloudflare Tunnel was considered instead of Funnel and rejected: it needs a domain of one's own, and TLS ends at Cloudflare | The home server's availability is not enough for real users, or Funnel's bandwidth limits are hit |

## Facts to re-verify

Checked on 2026-09-29; the Tailscale rows on 2026-11-16. Groq rows re-checked on 2026-10-06 at the start of the LLM phase (limits per model, ZDR enabled for the organization); the rolling daily token bucket observed on 2026-10-14.

| Fact | Source |
|---|---|
| Groq free models and limits; Llama removal on 2026-08-16 | https://console.groq.com/docs/rate-limits, https://console.groq.com/docs/deprecations |
| Groq data retention (none by default, up to 30 days for reliability/abuse), ZDR, US storage | https://console.groq.com/docs/your-data |
| Tailscale Funnel is available on all plans; ports 443, 8443 and 10000 only; TLS ends on the node, the relays do not decrypt; bandwidth limits that cannot be configured; needs MagicDNS, HTTPS certificates and the `funnel` node attribute | https://tailscale.com/kb/1223/funnel |
| Tailscale free Personal plan: up to 6 users, unlimited user devices | https://tailscale.com/pricing |
| Neon free tier (storage, compute hours, branches, scale-to-zero) | https://neon.com/pricing |
| Grafana Cloud free tier limits and retention | https://grafana.com/pricing |
| Cloudflare Workers static assets: requests to static assets are free and unlimited | https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/ |
