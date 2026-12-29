"""
Claude Code PreToolUse hook: ask the user before any command that runs "git commit".

It reads the whole command, so a commit is found wherever it appears: after "&&", on a
later line, inside "bash -c", or behind options such as "git -C folder commit".

When it finds one, it answers "ask". Claude Code then shows the user a permission prompt,
even in auto mode. Any other command is left to the normal permission rules.

Text that only mentions "git commit", such as a search, may also trigger the prompt. That
is deliberate, because an extra question is safer than an unapproved commit.
"""

import json
import re
import sys

# One word of a command, which may contain quoted parts with spaces.
WORD: str = r"""(?:"[^"]*"|'[^']*'|\\.|[^\s"'\\;&|])+"""

# "git", then any options such as "-C folder" or "--no-pager", then "commit".
COMMIT: re.Pattern[str] = re.compile(
    rf"\bgit(?:\.exe)?(?:\s+(?:(?:-[Cc]|--(?:git-dir|work-tree|namespace|exec-path|config-env))\s+{WORD}|-{WORD}))*"
    r"\s+commit(?![\w-])"
)


def runs_git_commit(command: str) -> bool:
    """
    Decide whether a command runs "git commit" anywhere inside it.

    Parameters:
        command: The full text of the command.

    Returns:
        True if the command contains a git commit.
    """
    # A backslash at the end of a line continues the same command on the next line.
    joined: str = command.replace("\\\n", " ")
    # The shell ignores quotes and backslashes in names, so "g\it 'commit'" also commits.
    unquoted: str = re.sub(r"[\"'\\]", "", joined)
    return bool(COMMIT.search(joined) or COMMIT.search(unquoted))


def main() -> None:
    """
    Read the hook input and ask for permission if the command makes a commit.

    Returns:
        Nothing. The decision is printed as JSON for Claude Code to read.
    """
    payload: dict[str, dict[str, str]] = json.load(sys.stdin)
    if not runs_git_commit(payload["tool_input"]["command"]):
        return
    decision: dict[str, dict[str, str]] = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": "This command makes a git commit. Allow it?",
        }
    }
    print(json.dumps(decision))


if __name__ == "__main__":
    # If the command can't be checked, block it instead of letting a commit through.
    try:
        main()
    except Exception as error:  # noqa: BLE001
        print(f"Commit check failed, so the command was blocked: {error!r}", file=sys.stderr)
        sys.exit(2)
