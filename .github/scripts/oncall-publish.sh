#!/usr/bin/env bash
# Publish the on-call agent's checked result (scripts/oncall_agent.py verify): a pull request from
# an oncall/<run id> branch for a verified fix, an issue labelled needs-human-review for everything
# else. The text comes from fixed templates; the agent's own words go in as a quote, with @-mentions
# defused. The model never sees the token: only the publish job does, and it runs no code from the
# agent's tree. The change arrives as a patch; this script applies it to a fresh checkout of the
# investigated commit, after checking its paths again with scripts/oncall_agent.py from main.
#
# Usage: oncall-publish.sh result.json alert.json change.patch, from the root of a checkout of main.
# Needs GH_TOKEN (contents, pull-requests, issues and actions write), GITHUB_REPOSITORY, GITHUB_RUN_ID,
# GITHUB_SERVER_URL, GITHUB_WORKSPACE and RUNNER_TEMP.
set -euo pipefail

result="${1:?result.json}"
alert_file="${2:?alert.json}"
patch="${3:?change.patch}"
: "${GH_TOKEN:?}" "${GITHUB_REPOSITORY:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_SERVER_URL:?}" "${GITHUB_WORKSPACE:?}" "${RUNNER_TEMP:?}"

decision=$(jq -r '.decision // "issue"' "$result")
alert=$(jq -r '.alert_name // "alert"' "$result" | tr -cd '[:alnum:] ._:%-' | cut -c1-80)
run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
body="$RUNNER_TEMP/oncall-body.md"

jq -r --arg run "$run_url" '
  def quoted: (. // "") | tostring | gsub("@"; "@​") | split("\n") | map("> " + .) | join("\n");
  "## On-call agent: \(.verdict)\n\n" +
  "- Alert: \(.alert_name // "alert")\n" +
  "- Changed files: \(if (.changed_files | length) > 0 and .decision == "pr" then (.changed_files | join(", ")) else "none published" end)\n" +
  "- Check: \(.check // "no code change to check")\n\n" +
  "### Summary\n\n\(.summary | quoted)\n\n" +
  "### Details\n\n\(.details | quoted)\n\n" +
  "---\nWritten by the on-call agent (Gemini) from telemetry and the repository in [this run](\($run)). " +
  "A person reviews and merges; the agent cannot push to main, deploy or read secrets."
' "$result" > "$body"

gh label create oncall --color 5319E7 --description "Opened by the on-call agent" >/dev/null 2>&1 || true
gh label create needs-human-review --color D93F0B --description "The on-call agent could not settle it" >/dev/null 2>&1 || true

if [[ "$decision" == pr ]]; then
  # The same checks as the investigate job, on main's copy of them.
  sha=$(jq -r '(.ref // "") | tostring' "$alert_file")
  if ! printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' || ! git merge-base --is-ancestor "$sha" origin/main; then
    echo "::error::the investigated commit is not a full sha in main" >&2
    exit 1
  fi
  branch="oncall/$GITHUB_RUN_ID"
  git worktree add -q -b "$branch" "$RUNNER_TEMP/publish" "$sha"
  cd "$RUNNER_TEMP/publish"
  git apply --index --whitespace=nowarn "$patch"
  git diff --cached --name-only | python3 "$GITHUB_WORKSPACE/scripts/oncall_agent.py" check-paths
  if [[ "$(git diff --cached --name-only | sort)" != "$(jq -r '.changed_files[]' "$result" | sort)" ]]; then
    echo "::error::the patch does not match the files the investigate job checked" >&2
    exit 1
  fi
  git config user.name "on-call agent"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  git commit -q --no-verify -m "fix(oncall): $alert" -m "On-call agent, run $run_url"
  git push -q "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" "HEAD:refs/heads/$branch"
  gh pr create --base main --head "$branch" --title "On-call: $alert" --body-file "$body" --label oncall
  # A pull request opened with GITHUB_TOKEN starts no workflow on its own; start CI on the branch
  # so the required checks run on its commit.
  gh workflow run ci.yml --ref "$branch"
else
  gh issue create --title "On-call: $alert" --body-file "$body" --label needs-human-review --label oncall
fi
