#!/usr/bin/env bash
#
# Put your commits on main, but only after CI has passed on them.
#
# It pushes your latest commit to a temporary branch called "ship", waits for CI to
# finish, and moves main to that same commit if everything passed. If CI fails, main is
# left alone. GitHub enforces this too: it refuses any commit that CI hasn't passed.
#
# Usage, from the main branch, after committing:
#     git ship
#
# One-time setup:
#     git config alias.ship '!scripts/ship.sh'

set -euo pipefail

if [ "$(git branch --show-current)" != "main" ]; then
  echo "Switch to main first: git switch main" >&2
  exit 1
fi

git fetch --quiet origin main
# Remember the exact commit, so anything committed while CI runs is not shipped untested.
sha=$(git rev-parse HEAD)

if [ "$sha" = "$(git rev-parse origin/main)" ]; then
  echo "Nothing to ship: main on GitHub already has your latest commit."
  exit 0
fi
if ! git merge-base --is-ancestor origin/main "$sha"; then
  echo "GitHub has commits you don't have yet. Run: git pull --rebase" >&2
  exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
  echo "Note: you have uncommitted changes. They will not be shipped."
fi

echo "Shipping these commits:"
git --no-pager log --oneline "origin/main..$sha"

# The ship branch is only a waiting room, so replacing what a failed attempt left is safe.
git push --quiet --force origin "$sha:refs/heads/ship"

# GitHub takes a few seconds to start the run.
run=""
for _ in $(seq 1 20); do
  run=$(gh run list --workflow ci.yml --branch ship --commit "$sha" --limit 1 \
    --json databaseId --jq '.[0].databaseId // empty')
  [ -n "$run" ] && break
  sleep 3
done
if [ -z "$run" ]; then
  echo "CI didn't start, so main was not changed. Try git ship again." >&2
  exit 1
fi

echo "Waiting for CI (about 90 seconds): $(gh run view "$run" --json url --jq .url)"
if ! gh run watch "$run" --interval 5 --exit-status >/dev/null; then
  echo "CI did not pass, so main was not changed. These jobs need a look:" >&2
  gh run view "$run" --json jobs \
    --jq '.jobs[] | select(.conclusion != "success") | "  - \(.name): \(.conclusion)"' >&2
  echo "To see why: gh run view $run --log-failed" >&2
  echo "Fix it, commit, and run git ship again." >&2
  echo "If it was only a network glitch: gh run rerun $run --failed, then git ship." >&2
  exit 1
fi

git push --quiet origin "$sha:refs/heads/main"
git push --quiet origin --delete ship || echo "Couldn't delete the ship branch. That's harmless."
echo "CI passed. Your commits are on main."
