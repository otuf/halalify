"""
Claude Code PostToolUse hook: require type annotations in edited Python files.

It runs three checks on the file that was just edited:
  1. Ruff's ANN rules find missing parameter and return types.
  2. Mypy confirms that the types are correct.
  3. A small check of our own finds new variables without a type, because neither
     Ruff nor Mypy reports those.

Checks 1 and 2 cover the whole file. Check 3 only covers lines changed since the last
commit, so older variables are left alone until someone edits them.

Exit code 0 means everything passed. Exit code 2 sends the problems back to Claude.

python_checks.sh runs this inside the "checks" Docker container.

CI runs check 3 by itself on every file changed since a given commit, because it runs
Ruff and Mypy separately:
    python .claude/hooks/check_types.py --since HEAD^1
"""

import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

PROJECT: Path = Path(__file__).resolve().parents[2]
BACKEND: Path = PROJECT / "backend"
SKIPPED_FOLDERS: set[str] = {".venv", "migrations"}

type Function = ast.FunctionDef | ast.AsyncFunctionDef
type Scope = ast.Module | ast.ClassDef | Function


def run(command: list[str | Path]) -> subprocess.CompletedProcess[str]:
    """
    Run a command from the backend folder and capture what it prints.

    Parameters:
        command: The program to run, followed by its arguments.

    Returns:
        The finished process, including its exit code and output.
    """
    return subprocess.run(command, cwd=BACKEND, capture_output=True, text=True, check=False)


def local_path(file_path: str) -> Path:
    """
    Turn a file path from the Mac into the path of the same file in the container.

    Claude Code names files by where they are on the Mac, but the container has the project
    in a different folder. HOST_PROJECT, set by python_checks.sh, is the folder on the Mac.

    Parameters:
        file_path: The path that Claude Code sent.

    Returns:
        The path to open here. It is unchanged if HOST_PROJECT is not set, or if the file
        is outside the project.
    """
    path: Path = Path(file_path)
    host_project: str | None = os.environ.get("HOST_PROJECT")
    if host_project and path.is_relative_to(host_project):
        path = PROJECT / path.relative_to(host_project)
    return path.resolve()


def changed_lines(path: Path, base: str) -> set[int] | None:
    """
    Find which lines of a file are new or changed since a commit.

    Parameters:
        path: The file to compare with git.
        base: The commit to compare with, such as "HEAD" for the last one.

    Returns:
        The changed line numbers, or None if the file did not exist in that commit,
        which means that every line in it is new.
    """
    if run(
        ["git", "cat-file", "-e", f"{base}:./{path.relative_to(BACKEND, walk_up=True)}"]
    ).returncode:
        return None
    diff: str = run(["git", "diff", "--no-ext-diff", "--no-color", "-U0", base, "--", path]).stdout
    lines: set[int] = set()
    # Each "@@ -a,b +c,d @@" header says that d lines starting at line c are new.
    for start, count in re.findall(r"^@@ .*?\+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        first: int = int(start)
        lines.update(range(first, first + int(count or 1)))
    return lines


def statements(scope: Scope) -> Iterator[ast.AST]:
    """
    Walk through the code in one scope without entering nested functions or classes.

    Parameters:
        scope: The module, class or function to look through.

    Returns:
        Every piece of code that belongs directly to that scope, in reading order.
    """
    waiting: list[ast.AST] = list(reversed(scope.body))
    while waiting:
        node: ast.AST = waiting.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            waiting.extend(reversed(list(ast.iter_child_nodes(node))))


def target_name(target: ast.expr) -> str | None:
    """
    Get the name of the variable that an assignment creates.

    Parameters:
        target: The left-hand side of an assignment.

    Returns:
        "name" or "self.name", or None for anything that cannot carry its own type,
        such as an unpacked tuple or a dictionary key.
    """
    if isinstance(target, ast.Name):
        return target.id
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
    ):
        return f"self.{target.attr}"
    return None


def is_exempt(node: ast.Assign, scope: Scope) -> bool:
    """
    Decide whether an assignment in a class body should be left without a type.

    Django reads model fields, serializer fields and Meta options itself, and adding a
    type to an enum member can stop it from being a member.

    Parameters:
        node: The assignment to look at.
        scope: The module, class or function that contains it.

    Returns:
        True if the assignment does not need a type.
    """
    if not isinstance(scope, ast.ClassDef):
        return False
    bases: str = " ".join(ast.unparse(base) for base in scope.bases)
    if scope.name == "Meta" or re.search(r"(Enum|Choices|Flag)\b", bases):
        return True
    is_field: bool = isinstance(node.value, ast.Call) and bool(
        re.match(r"(models|serializers)\.\w+(Field|Key|Serializer)$", ast.unparse(node.value.func))
    )
    return is_field


def known_names(scope: Scope, tree: ast.Module) -> set[str]:
    """
    Collect names in a scope that already have a type or cannot be given one.

    Parameters:
        scope: The module, class or function to look through.
        tree: The whole file, used to find attributes that are typed elsewhere.

    Returns:
        The names that should not be reported.
    """
    names: set[str] = {"__all__"}
    if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
        arguments: ast.arguments = scope.args
        every: list[ast.arg | None] = [
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            arguments.vararg,
            arguments.kwarg,
        ]
        names.update(argument.arg for argument in every if argument)
    for node in statements(scope):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            names.update(node.names)
    # An attribute can be typed in the class body or in another method of the class.
    for owner in ast.walk(tree):
        if isinstance(owner, ast.ClassDef) and scope in ast.walk(owner):
            for node in ast.walk(owner):
                if isinstance(node, ast.AnnAssign):
                    name: str | None = target_name(node.target)
                    if name:
                        names.add(name if name.startswith("self.") else f"self.{name}")
    return names


def untyped_variables(path: Path, base: str) -> list[str]:
    """
    Find new variables in a file that were created without a type.

    Only the first assignment of a variable needs a type, so later ones are ignored.

    Parameters:
        path: The Python file to check.
        base: The commit to compare with. Only lines changed since then are checked.

    Returns:
        One message for each variable that is missing a type.
    """
    tree: ast.Module = ast.parse(path.read_text())
    changed: set[int] | None = changed_lines(path, base)
    scopes: list[Scope] = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    problems: list[tuple[int, str]] = []
    for scope in scopes:
        seen: set[str] = known_names(scope, tree)
        for node in statements(scope):
            if not isinstance(node, ast.Assign) or is_exempt(node, scope):
                continue
            for target in node.targets:
                name: str | None = target_name(target)
                if name is None or name in seen:
                    continue
                seen.add(name)
                if changed is None or target.lineno in changed:
                    problems.append((target.lineno, name))
    return [
        f"{path.relative_to(PROJECT)}:{line}: variable `{name}` has no type. Write `{name}: SomeType = ...`"
        for line, name in sorted(problems)
    ]


def check_since(base: str) -> int:
    """
    Check every Python file changed since a commit for new variables without a type.

    Parameters:
        base: The commit to compare with.

    Returns:
        0 if every new variable has a type, or 2 if some do not.
    """
    listing: subprocess.CompletedProcess[str] = run(
        [
            "git",
            "diff",
            "--name-only",
            "--no-relative",
            "--diff-filter=d",
            base,
            "--",
            f"{PROJECT}/*.py",
        ]
    )
    if listing.returncode:
        raise RuntimeError(listing.stderr.strip())
    problems: list[str] = []
    for name in listing.stdout.splitlines():
        if not SKIPPED_FOLDERS.intersection(Path(name).parts):
            problems.extend(untyped_variables(PROJECT / name, base))
    if problems:
        print("Variables without a type\n" + "\n".join(problems), file=sys.stderr)
        return 2
    print("Every new variable has a type.")
    return 0


def main() -> int:
    """
    Check the file named in the hook input and report any missing or wrong types.

    Returns:
        0 if the file passes or does not need checking, or 2 if there are problems.
    """
    payload: dict[str, dict[str, str]] = json.load(sys.stdin)
    path: Path = local_path(payload.get("tool_input", {}).get("file_path", ""))
    if path.suffix != ".py" or not path.is_file() or not path.is_relative_to(PROJECT):
        return 0
    if SKIPPED_FOLDERS.intersection(path.relative_to(PROJECT).parts):
        return 0

    config: Path = BACKEND / "pyproject.toml"
    ruff: subprocess.CompletedProcess[str] = run(
        [
            "ruff",
            "check",
            "--config",
            config,
            "--select",
            "ANN",
            "--output-format",
            "concise",
            path,
        ]
    )
    if ruff.returncode:
        print(f"Ruff: missing type annotations\n{ruff.stdout}{ruff.stderr}", file=sys.stderr)

    # "silent" keeps the report to this file instead of every file it imports.
    mypy: subprocess.CompletedProcess[str] = run(
        ["mypy", "--disallow-untyped-defs", "--follow-imports=silent", path]
    )
    if mypy.returncode:
        print(f"Mypy: missing or incorrect types\n{mypy.stdout}{mypy.stderr}", file=sys.stderr)

    # Ruff and Mypy already report files that Python cannot read.
    variables: list[str] = []
    try:
        variables = untyped_variables(path, "HEAD")
    except SyntaxError as error:
        variables = [f"{path.relative_to(PROJECT)}:{error.lineno}: syntax error: {error.msg}"]
    if variables:
        print("Variables without a type\n" + "\n".join(variables), file=sys.stderr)

    if ruff.returncode or mypy.returncode or variables:
        print("\nFix these now, before doing anything else.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    # Any crash must also reach Claude, instead of looking like a pass.
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--since":
            sys.exit(check_since(sys.argv[2]))
        sys.exit(main())
    except Exception as error:  # noqa: BLE001
        print(f"The type check could not run: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(2)
