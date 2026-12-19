"""Disposable Git fixtures that cannot reach the developer's own repository."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

FIXTURE_IDENTITY = {"user.name": "UncleSaurus", "user.email": "unclesaurus@proton.me"}


def fixture_git_environment(directory: Path) -> dict[str, str]:
    """Return the environment for Git in one test-owned directory.

    Every inherited ``GIT_*`` variable is dropped, so ``GIT_DIR``,
    ``GIT_WORK_TREE``, ``GIT_INDEX_FILE`` or a hook's environment cannot send
    the command to another repository. ``GIT_CEILING_DIRECTORIES`` stops
    repository discovery at the directory's parent, so a directory that is not
    its own repository is never resolved to one above it.
    """
    environment = {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith("GIT_")
    }
    environment["GIT_CEILING_DIRECTORIES"] = str(Path(directory).resolve().parent)
    return environment


def fixture_git(
    directory: Path, *arguments: str, check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run one Git command in a test-owned directory with a scrubbed environment."""
    return subprocess.run(
        ["git", "-C", str(directory), *arguments],
        check=check, capture_output=True, text=True,
        env=fixture_git_environment(directory),
    )


def assert_fixture_checkout(checkout: Path) -> None:
    """Fail unless Git resolves ``checkout`` to the root of its own repository."""
    resolved = fixture_git(checkout, "rev-parse", "--show-toplevel", check=False)
    assert resolved.returncode == 0, (
        f"fixture path is not its own Git checkout: {checkout}: {resolved.stderr.strip()}"
    )
    toplevel = Path(resolved.stdout.strip()).resolve()
    assert toplevel == Path(checkout).resolve(), (
        f"fixture Git resolved {checkout} to another repository: {toplevel}"
    )


def commit_fixture(
    checkout: Path, *arguments: str, check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Commit in a test-owned repository after verifying its actual identity."""
    assert_fixture_checkout(checkout)
    for option, value in FIXTURE_IDENTITY.items():
        fixture_git(checkout, "config", "--local", option, value)
        actual = fixture_git(checkout, "config", option).stdout.strip()
        assert actual == value
    original = fixture_git(
        checkout, "-c", "core.hooksPath=/dev/null", "commit", *arguments, check=check,
    )
    if original.returncode == 0:
        identity = fixture_git(
            checkout, "log", "-1", "--format=%an <%ae>%n%cn <%ce>",
        ).stdout.splitlines()
        expected = f"{FIXTURE_IDENTITY['user.name']} <{FIXTURE_IDENTITY['user.email']}>"
        assert identity == [expected, expected]
    return original
