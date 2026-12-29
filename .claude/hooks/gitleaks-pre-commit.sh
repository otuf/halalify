#!/bin/bash
# Claude Code PreToolUse hook: scan for hardcoded secrets before a git commit.
#
# Input:  the hook payload as JSON on stdin (.tool_input.command is the command).
# Output: exit 0 lets the command run. Exit 2 blocks it, and stderr goes to Claude.
#
# The hook runs before the command does. For "git add . && git commit", nothing is
# staged yet, so scanning only the staged files would miss the secret. We therefore
# scan twice: what is staged now, and what would be staged after "git add -A".
# If a scan cannot run, the commit is blocked rather than let through unchecked.

# Apps launched outside a terminal may not have Homebrew on their PATH.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"

# Prints a message for Claude and blocks the command. $1: the message.
block() {
  printf '%s\n' "$1" >&2
  exit 2
}

# Scans the staged changes of the current index with gitleaks.
# Secrets are redacted so they never end up in the chat or its logs.
# Returns 0 if clean, 3 if secrets were found, anything else on failure.
scan() {
  gitleaks git . --staged --no-banner --no-color --redact --verbose --exit-code 3 2>&1
}

payload=$(cat)
command=$(printf '%s' "$payload" | jq -r '.tool_input.command // empty' | tr '\n' ' ') ||
  block "Secret scan could not read the command, so it was blocked."

# Only git commits need a scan. Everything else goes straight through.
printf '%s' "$command" | grep -Eq 'git[^;&|]*[[:space:]]commit([^[:alnum:]_-]|$)' || exit 0

command -v gitleaks >/dev/null ||
  block "Commit blocked: gitleaks is not installed. Install it with: brew install gitleaks"
cd "$CLAUDE_PROJECT_DIR" || block "Commit blocked: could not open the project folder to scan it."

# "git add -f" can stage ignored files such as .env, which the scan below skips.
if printf '%s' "$command" | grep -Eq 'git[^;&|]*[[:space:]]add[^;&|]*[[:space:]](-[[:alpha:]]*f|--force)'; then
  block "Commit blocked: run 'git add -f' on its own first, so the files can be scanned before the commit."
fi

# Scan 1: what is staged right now.
report=$(scan)
status=$?

# Scan 2: everything that could be staged. A temporary index and object folder keep
# the real staging area untouched and stop secrets being copied into .git.
if [ "$status" -eq 0 ]; then
  tmp=$(mktemp -d) || block "Commit blocked: could not create a temporary folder for the secret scan."
  trap 'rm -rf "$tmp"' EXIT
  git_dir=$(git rev-parse --absolute-git-dir) || block "Commit blocked: this is not a git repository."
  mkdir "$tmp/objects"
  if [ -f "$git_dir/index" ]; then cp "$git_dir/index" "$tmp/index"; fi
  export GIT_INDEX_FILE="$tmp/index"
  export GIT_OBJECT_DIRECTORY="$tmp/objects"
  export GIT_ALTERNATE_OBJECT_DIRECTORIES="$git_dir/objects"
  git add -A 2>/dev/null || block "Commit blocked: could not prepare the files for the secret scan."
  report=$(scan)
  status=$?
fi

case "$status" in
  0) exit 0 ;;
  3) block "Commit blocked: gitleaks found possible hardcoded secrets.

$report

Tell the user which file, line and rule were flagged, and stop. Do not retry the commit, work around this check or add an ignore rule unless the user decides to." ;;
  *) block "Commit blocked: the gitleaks scan failed, so nothing was checked.

$report" ;;
esac
