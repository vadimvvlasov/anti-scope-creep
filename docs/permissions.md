# Agent permissions

What coding agents may do in this repository, what they may not, and what enforces each
rule. The full list of actors and credentials is in
[`security/capability-table.md`](../security/capability-table.md); the pack itself is
described in [agent-extension-pack.md](agent-extension-pack.md).

## The boundary that matters

The local agent (Claude Code) runs in the developer's shell. What keeps production safe
is mostly what is **not** on the machine and what GitHub enforces, not the agent's
instructions:

- Production and dev runtime secrets (database URLs, JWT secret, the deployed Groq key) live in
  the env files on the home server, readable only by the stack user `asc`; the migration URL and
  the Cloudflare token live in GitHub Environments. The agent never reads them. Its limit on the
  server is the developer's SSH access, which it inherits from the shell: see the note below the table.
- `main` accepts changes only through a pull request with green CI (ruleset, GH-1).
- Deploying to prod needs a reviewer on the `prod` environment. A deploy only moves an image
  tag in ghcr; nothing in GitHub can reach the server, which pulls images on its own timer
  ([`self-host.md`](self-host.md)).

## Rules for the local agent

| Rule | Enforced by |
|---|---|
| No AWS CLI (kept from the Lightsail period; the project no longer uses AWS) | `deny: Bash(aws:*)` in `.claude/settings.json`, and the guard hook for compound and wrapped commands (`cd x && aws ...`, `bash -c "aws ..."`, `VAR=x aws`, `command aws`, `/usr/bin/aws`) |
| No merging pull requests, no GitHub secrets or tokens | `deny: Bash(gh pr merge:*)`, `Bash(gh secret:*)`, `Bash(gh auth token:*)`; the hook also stops `gh api .../merge`, `gh api .../secrets`, `gh auth status --show-token` and reading the gh hosts file |
| Does not read or edit `.env` files or keys in `~/.config/*.env` | `deny: Read(./**/.env)`, `Read(~/.config/*.env)`, `Edit(./**/.env)`; the hook covers `.env.*` variants, private keys, Grep with a `.env` glob and shell reads (`cat`, `grep`, `head`) of these files and of key files |
| Does not print the environment | the hook stops `printenv`, a bare `env`, `set` or `export`, `export -p`, `declare -x`, `/proc/*/environ` and `echo $...KEY/TOKEN/SECRET/PASSWORD` |
| May load a key for an eval run without printing it | `set -a; source ~/.config/gemini.env; set +a` is allowed on purpose |
| `git diff` is allowed without a prompt, but only to show changes | `allow: Bash(git diff:*)` is a prefix rule and cannot exclude flags, so the hook stops `--output` (writes a file) and `--no-index` (reads any file) |
| Does not commit secrets or uploaded contracts | the hook checks `git add` arguments and what `git add --dry-run` would stage (`-A`, `.`), the staged files on `git commit`, and the changed tracked files on `git commit -a` (`.env`, `.pdf`, `.docx`, `.doc`) |
| Works on a feature branch, asks before adding a dependency, keeps `openapi.yaml` in sync | `AGENTS.md`; the `main` ruleset; `tests/test_openapi_contract.py` in CI |
| Pushes branches and opens pull requests | allowed: the developer reviews and merges |

The hook is a guardrail against mistakes, not a sandbox: a determined command can get
around a pattern match. It runs in the same process context as the agent and fails open
on input it does not understand. The credentials that are not on the machine are the
real boundary.

**The home server is the exception.** Since the backend moved there (November 2026), the
developer's machine holds an SSH key to the server, and the agent inherits it: an agent
command can reach an account with `sudo`, and from there the env files with the runtime
secrets. No rule stops this today; the agent is told not to read the env files
(`AGENTS.md`), and the hook does not see inside a remote command. To make it a hard boundary,
the developer can deny `Bash(ssh:*)` and `Bash(scp:*)` in `.claude/settings.json`, or keep the
server key in an agent that asks for confirmation (`ssh-add -c`).

## Subagent

`api-contract-reviewer` gets `Read`, `Grep`, `Glob` and `Bash`. Its instructions limit
Bash to `git diff`, `git log`, `git show` and the contract test; the project hook and
deny rules apply to it as to the main session. It never edits files.

## MCP server

- Read-only: three tools, all annotated `readOnlyHint`; nothing creates, deletes or
  starts an analysis.
- Talks only to a local backend unless `ASC_ALLOW_REMOTE=1` is set, so by default the
  agent sees test data from `make up`, not real users' contracts.
- Uses a test account from `ASC_EMAIL` / `ASC_PASSWORD`; the token stays in memory and is
  not logged. The account sees only its own contracts (the API filters by owner).
- Returns findings (quoted clauses, explanations, suggestions) but never the full
  contract text or the email draft. Quoted clauses still reach the agent's model
  provider, which is why prod data is not the default.
- `get_findings` accepts only a contract UUID, so a crafted `contract_id` cannot turn the
  call into a request for another API path.
- The server needs approval, its tool calls do not: `enableAllProjectMcpServers` is off, so
  the developer approves the `anti-scope-creep` server once in `/mcp`. After that
  `.claude/settings.json` allows the three read-only tools by name, without a prompt per call.

## On-call agent

Runs in GitHub Actions (`.github/workflows/on-call.yml`) when Grafana sends an alert, or by hand.

| Rule | Enforced by |
|---|---|
| Reads Grafana only | `ONCALL_GRAFANA_AUTH` is a read-only token (`metrics:read`, `logs:read`, `traces:read`) |
| Its model never sees a GitHub token | two jobs: `investigate` (Gemini key, Grafana read token) has only `contents: read`; `publish` has the write token and no Gemini key. `persist-credentials: false` on both checkouts |
| Code the model wrote never runs next to a write token | `publish` runs only the scripts of `main` and git: it gets the change as a patch artifact, checks its paths again (`oncall_agent.py check-paths`), checks that they match what `verify` checked, and applies it to a fresh `git worktree` of the investigated commit, with `git commit --no-verify` |
| Edits only product code and its tests | `write_file` refuses paths outside `backend/app/`, `backend/tests/`, `frontend/src/` and `prompts.py`; `verify` refuses to publish a change that touches anything else |
| Cannot read secrets or workflows | the tools refuse `.git/`, `.github/`, `.env*`, `*.pem`, `*.key` and anything outside the repository |
| Runs only allowlisted commands | tests are `pytest -q -x <target under tests/>`; search is `git grep`; there is no shell tool |
| Never changes `main` directly | it pushes `oncall/<run id>` and opens a pull request; the `main` ruleset requires a pull request with green CI, and a person merges |
| Needs one repository setting | "Allow GitHub Actions to create and approve pull requests" (Settings, Actions, General) must be on, or the publish step cannot open a pull request (the first run of the drill ended that way). The same setting would let a workflow approve a pull request; the `main` ruleset asks for no approvals and nothing in `on-call.yml` approves or merges |
| Its pull request is looked at before its code runs in CI | GitHub holds the CI run of a pull request opened by a bot (`action_required`) until a person approves it, and the CI run that `oncall-publish.sh` starts on the branch does not count as the checks of the pull request. So the checks that gate the merge run only after a person has seen the diff (`ops/runbook.md`). The run that `oncall-publish.sh` starts does run the agent's code at once, in CI, which holds no secrets |
| Cannot deploy | no `packages: write`, no Neon or Cloudflare credentials in the `oncall` environment, and no access to the server |
| Its secrets stay with `main` | the `oncall` environment deploys only from `main`, so a workflow edited in a pull request cannot read `GEMINI_API_KEY` |
| Investigates only merged code | the alert's `ref` (the deployed commit) must be a commit sha that is an ancestor of `origin/main`; anything else (a branch name, an unknown commit, a commit only on another branch) fails the run before any secret is used. The agent's own scripts always come from `main`; the commit under investigation is a separate `git worktree` |
| Tests of the repository do not see the credentials | in the workflow `pytest`, including tests the model wrote, runs in a throwaway container (`ONCALL_TEST_IMAGE`, pinned by digest) with `--network none`, `--read-only`, `--cap-drop ALL`, the tree mounted read-only and no environment passed in, so it cannot read the agent's process or its key, reach the network or change the tree (`pytest_command` in `scripts/oncall_agent.py`, tested). The venv is built from the merged commit before the model starts. Outside the workflow the tests run in place with the environment minus `GEMINI_*`, `ONCALL_*`, `GH_*`, `GITHUB_TOKEN` and `ACTIONS_*` (`scrubbed_env`) |
| The webhook token cannot push to `main` | the fine-grained token that lets Grafana start the workflow (`repository_dispatch` needs `Contents: write`) is scoped to this repository and expires in 30 days; the `main` ruleset has no bypass, so the token cannot change `main`. It lives only in the Grafana contact point |
| Unsure means a person decides | `needs_human`, a failed check or no verdict becomes an issue labelled `needs-human-review` |

The model is Gemini on the free tier. It receives the alert context (counts, codes, ids, log
messages and span names of the service, which hold no contract text by design and by test,
`backend/tests/test_telemetry_signals.py`) and files of this public repository. What it writes is
posted publicly, so the prompt forbids copying log lines, personal data or keys into it.

## Eval keys

Gemini and Groq eval keys are in `~/.config/*.env` on the developer's machine. The agent
may export them into a command's environment to run the eval (the `eval-run` skill), but
not read or print the files. Only public CUAD and synthetic contracts are sent during
eval runs.
