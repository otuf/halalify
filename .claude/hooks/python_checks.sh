#!/bin/bash
# Claude Code PostToolUse hook: check Python code inside the "checks" Docker container.
#
# Usage:  python_checks.sh lint    tidies the formatting, then looks for common mistakes
#         python_checks.sh types   checks the types in the edited file (check_types.py)
# Input:  the hook payload as JSON on stdin (.tool_input.file_path is the edited file).
# Output: exit 0 means everything passed. Exit 2 sends the problems on stderr to Claude.
#
# If the check cannot run, for example because Docker is off, that is reported as a
# problem too, so a missing check never looks like a pass.

# Apps launched outside a terminal may not have Docker or Homebrew on their PATH.
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:$HOME/.docker/bin"

# Prints a message for Claude and reports a problem. $1: the message.
fail() {
  printf '%s\n' "$1" >&2
  exit 2
}

# Runs a command in the checks container. $@: the command and its arguments.
# HOST_PROJECT lets check_types.py find the edited file, whose path is the one on the Mac.
in_container() {
  docker compose exec -T -e HOST_PROJECT="$CLAUDE_PROJECT_DIR" checks "$@"
}

payload=$(cat)
file=$(printf '%s' "$payload" | jq -r '.tool_input.file_path // empty') ||
  fail "The Python checks could not read which file was edited."

# Other files can't change the result, so editing them shouldn't need Docker.
case "$file" in
  *.py | */pyproject.toml) ;;
  *) exit 0 ;;
esac

cd "$CLAUDE_PROJECT_DIR" || fail "The Python checks could not open the project folder."

# Start the container if it is stopped. This also builds it the first time.
if [ -z "$(docker compose ps --quiet --status running checks 2>/dev/null)" ]; then
  started=$(docker compose up -d checks 2>&1) ||
    fail "The Python checks did not run, because their container could not start. Is Docker Desktop open?

$started"
fi

case "$1" in
  lint)
    # A file with a syntax error can't be formatted, but the check below reports it.
    in_container ruff format --quiet . 2>/dev/null
    report=$(in_container ruff check --output-format concise . 2>&1) || fail "$report"
    ;;
  types)
    printf '%s' "$payload" | in_container python /project/.claude/hooks/check_types.py || exit 2
    ;;
  *) fail "python_checks.sh needs to be told what to run: lint or types." ;;
esac
