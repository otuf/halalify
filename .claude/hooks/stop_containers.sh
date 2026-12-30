#!/bin/bash
# Claude Code SessionEnd hook: stop this project's Docker containers after /clear.
#
# Input:  none needed. .claude/settings.json runs this only when the reason is "clear".
# Output: exit 0 means the containers are stopped, or that Docker was not running. Exit 1
#         shows the problem to the user. This kind of hook can never block /clear.
#
# It uses "stop" and not "down", so the containers are kept and start again quickly. The
# imported products are safe either way, because they are in a separate volume.

# Apps launched outside a terminal may not have Docker on their PATH.
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:$HOME/.docker/bin"

# Without this folder, Docker Compose could act on a different project.
cd "$CLAUDE_PROJECT_DIR" || exit 1

# If Docker is off, then nothing is running and there is nothing to stop.
docker info >/dev/null 2>&1 || exit 0

if ! report=$(docker compose stop 2>&1); then
  printf 'The containers could not be stopped after /clear:\n%s\n' "$report" >&2
  exit 1
fi
