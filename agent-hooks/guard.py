#!/usr/bin/env python3
"""PreToolUse guard for coding agents (Claude Code hook protocol, standard library only).

Reads the tool call as JSON on stdin. Exit 0 lets it run; exit 2 blocks it and the
message on stderr goes back to the agent. Blocks:

- reading or editing secret files: `.env` files (not `.env.example`), keys in
  `~/.config/*.env`, private keys, the gh hosts file; Grep with a glob for them;
- shell commands that print secrets: reading those files or a key file, `printenv`, a bare
  `env`, `set` or `export`, `export -p`, `declare -x`, `/proc/*/environ`, echoing a variable
  named like a key or token;
- commands that hold credentials the agent must not use (AG-1): the AWS CLI (also behind
  `bash -c`, `VAR=x`, `command`, `sudo` or a full path), merging a pull request (`gh pr merge`,
  `gh api .../merge`), `gh secret`, `gh auth token`, `gh auth status --show-token`,
  GitHub secrets through `gh api`;
- `git diff --output` (writes a file) and `git diff --no-index` (reads any file);
- `git add` of, or `git commit` (also `-a`) with, secret files or uploaded contract files
  (`.pdf`, `.docx`, `.doc`).

This is a guardrail against mistakes, not a sandbox: a determined command can get around
a pattern match. Permissions in `.claude/settings.json` and the credentials that are not
on the machine at all are the real boundary (docs/permissions.md).
"""

import json
import re
import shlex
import subprocess
import sys
from pathlib import PurePath

KEY_FILE = r"(?<![\w-])id_(?:rsa|ed25519|ecdsa|dsa)|\.pem|gh/hosts\.ya?ml"
SECRET_FILE = re.compile(rf"(^|/)\.env(\.[\w-]+)?$|(^|/)\.config/[\w.-]+\.env$|(?:{KEY_FILE})$")
SAFE_FILE = re.compile(r"(^|/)\.env\.example$")
# A secret file named anywhere in a shell command or a glob.
SECRET_IN_COMMAND = re.compile(r"(?<![\w.-])(?:\S*/)?\.env(?:\.(?!example\b)[\w-]+)?(?![\w.-])|\.config/[\w.-]+\.env\b")
KEY_IN_COMMAND = re.compile(rf"(?:{KEY_FILE})(?![\w.-])")
SECRET_GLOB = re.compile(rf"\.env(?!\.example)|{KEY_FILE}")
# Loading a key into the environment without printing it is allowed (the eval needs it).
LOAD_ONLY = re.compile(r"^\s*(?:set -a;?\s*)?(?:source|\.)\s+\S+\s*(?:;\s*set \+a)?\s*$")
# Where a command word can start: after a separator, `$(`, `bash -c "` or `eval`, then any
# number of `VAR=x`, wrappers (`command`, `sudo`, `env`, ...) and their flags, then a path.
COMMAND_WORD = r"(?:^|[;&|(`\n]|\$\(|-c\s+[\"']?|\beval\s+[\"']?)\s*(?:(?:\w+=\S*|command|exec|sudo|env|nohup|time|-\S+)\s+)*(?:\S*/)?"
PRINTS_ENV = re.compile(
    r"(?:^|[;&|(]\s*)(?:printenv\b|(?:env|set)\s*(?:$|[;&|)])|(?:export|declare|typeset)\s*(?:-[px]\w*\s*)?(?:$|[;&|)]))"
    r"|/proc/\S*/environ\b|\becho\b[^;&|]*\$\{?\w*(?:KEY|TOKEN|SECRET|PASSWORD)",
    re.I,
)
FORBIDDEN = (
    (re.compile(COMMAND_WORD + r"aws(?:\s|$|[\"'])"), "the AWS CLI is reserved for the developer (AG-1)"),
    (re.compile(r"\bgh\s+pr\s+merge\b|\bgh\s+api\b[^;&|]*(?:/merge\b|mergePullRequest)"),
     "merging pull requests is reserved for the developer (AG-1)"),
    (re.compile(r"\bgh\s+secret\b|\bgh\s+auth\s+token\b|\bgh\s+auth\s+status\b[^;&|]*(?:--show-token|\s-t\b)"
                r"|\bgh\s+api\b[^;&|]*secrets"), "GitHub secrets and tokens are off limits (AG-1)"),
    (re.compile(r"\bgit\b[^;&|]*?\bdiff\b[^;&|]*--(?:output|no-index)\b"),
     "`git diff --output` writes files and `--no-index` reads files outside the repository"),
)
CONTRACT_FILE = re.compile(r"\.(pdf|docx?)$", re.I)


def check(call: dict) -> str | None:
    """The reason to block this tool call, or None to allow it."""
    tool, args = call.get("tool_name", ""), call.get("tool_input") or {}
    if tool == "Bash":
        return check_command(str(args.get("command", "")))
    for key in ("file_path", "path", "notebook_path"):
        if key in args and is_secret_file(str(args[key])):
            return f"{args[key]} holds secrets; agents do not read or edit it"
    if tool == "Grep" and SECRET_GLOB.search(str(args.get("glob", ""))):
        return f"the glob {args['glob']} matches secret files; agents do not read them"
    return None


def is_secret_file(path: str) -> bool:
    path = PurePath(path).as_posix()
    return bool(SECRET_FILE.search(path)) and not SAFE_FILE.search(path)


def check_command(command: str) -> str | None:
    for pattern, reason in FORBIDDEN:
        if pattern.search(command):
            return reason
    if PRINTS_ENV.search(command):
        return "this command can print secrets from the environment"
    if KEY_IN_COMMAND.search(command):
        return "this command names a private key or the gh token file"
    for part in re.split(r"&&|\|\||;|\n", command):
        if SECRET_IN_COMMAND.search(part) and not LOAD_ONLY.match(part):
            return "this command reads a secret file; load it with `set -a; source <file>; set +a` instead"
    return check_git(command)


def check_git(command: str) -> str | None:
    """`git add` and `git commit` that would put secret or contract files into git."""
    for added in re.findall(r"\bgit\s+add\b([^;&|]*)", command):
        reason = check_staged(files_to_add(added))
        if reason:
            return reason.replace("staged", "adding", 1)
    committed = re.search(r"\bgit\s+commit\b([^;&|]*)", command)
    if committed:
        return check_staged(files_to_commit(committed.group(1)))
    return None


def check_staged(files: list[str]) -> str | None:
    secrets = [f for f in files if is_secret_file(f)]
    contracts = [f for f in files if CONTRACT_FILE.search(f)]
    if secrets:
        return f"staged secret files: {', '.join(secrets)}"
    if contracts:
        return f"staged contract files (uploads stay out of git): {', '.join(contracts)}"
    return None


def split_args(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def files_to_add(text: str) -> list[str]:
    """The paths `git add <args>` names, and what it would stage (`-A`, `.`, a folder)."""
    args = split_args(text)
    would_add = git_lines(["add", "--dry-run", *args])
    return args + [re.sub(r"^add '(.*)'$", r"\1", line) for line in would_add]


def files_to_commit(text: str) -> list[str]:
    """Staged files, plus the changed tracked files that `git commit -a` would stage."""
    args = split_args(text)
    commit_all = any(a == "--all" or re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", a) for a in args)
    staged = git_lines(["diff", "--cached", "--name-only"])
    return staged + (git_lines(["diff", "--name-only"]) if commit_all else [])


def git_lines(args: list[str]) -> list[str]:
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return result.stdout.splitlines()


def main() -> int:
    try:
        call = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0  # not a tool call this hook understands
    reason = check(call)
    if reason:
        print(f"Blocked by agent-hooks/guard.py: {reason}. See docs/permissions.md.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
