"""Real disposable fixture commits retain required identity and Git failures."""

from collections.abc import Callable
from pathlib import Path
import subprocess

import pytest

from tests.git_support import (
    assert_fixture_checkout,
    commit_fixture,
    fixture_git,
    fixture_git_environment,
)
from tests.test_isolated_feature_stop import (
    _create_local_release_remote,
    _resolve_local_release_tag,
)


@pytest.mark.parametrize("checked", [False, True])
def test_fixture_commit_failure_is_not_a_false_commit(tmp_path: Path, checked: bool) -> None:
    fixture_git(tmp_path, "init", "--quiet")
    arguments = (tmp_path, "--invalid-fixture-commit-option")
    if checked:
        with pytest.raises(subprocess.CalledProcessError) as captured:
            commit_fixture(*arguments)
        assert captured.value.returncode != 0
        assert "invalid-fixture-commit-option" in captured.value.stderr
    else:
        failed = commit_fixture(*arguments, check=False)
        assert failed.returncode != 0
        assert "invalid-fixture-commit-option" in failed.stderr
    head = fixture_git(tmp_path, "rev-parse", "--verify", "HEAD", check=False)
    assert head.returncode != 0
    assert fixture_git(tmp_path, "config", "user.email").stdout.strip() == "unclesaurus@proton.me"


def _hostile_developer_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Callable[[], None]]:
    """Point every inherited repository variable at a stand-in developer checkout.

    Returns the checkout and a check that its config, index, refs and HEAD are
    exactly as they were, as a Git hook running pytest would leave them.
    """
    developer = tmp_path / "developer"
    developer.mkdir()
    fixture_git(developer, "init", "--quiet")
    (developer / "work.txt").write_text("uncommitted developer work\n")
    fixture_git(developer, "add", "work.txt")
    fixture_git(
        developer, "-c", "user.name=Developer", "-c", "user.email=developer@example.invalid",
        "-c", "core.hooksPath=/dev/null", "commit", "--quiet", "-m", "developer commit",
    )
    git_dir = developer / ".git"

    def snapshot() -> tuple[bytes, bytes, str, str]:
        refs = fixture_git(developer, "for-each-ref", "--format=%(refname) %(objectname)")
        head = fixture_git(developer, "rev-parse", "HEAD")
        return (
            (git_dir / "config").read_bytes(), (git_dir / "index").read_bytes(),
            refs.stdout, head.stdout,
        )

    before = snapshot()
    monkeypatch.setenv("GIT_DIR", str(git_dir))
    monkeypatch.setenv("GIT_WORK_TREE", str(developer))
    monkeypatch.setenv("GIT_INDEX_FILE", str(git_dir / "index"))

    def assert_untouched() -> None:
        assert snapshot() == before

    return developer, assert_untouched


def test_fixture_git_environment_drops_every_inherited_git_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                 "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_PARAMETERS", "GIT_AUTHOR_EMAIL"):
        monkeypatch.setenv(name, "hostile")
    environment = fixture_git_environment(tmp_path / "checkout")
    assert [name for name in environment if name.upper().startswith("GIT_")] == [
        "GIT_CEILING_DIRECTORIES",
    ]
    assert environment["GIT_CEILING_DIRECTORIES"] == str(tmp_path.resolve())


def test_fixture_commit_ignores_an_inherited_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, assert_untouched = _hostile_developer_repository(tmp_path, monkeypatch)
    checkout = tmp_path / "fixture"
    checkout.mkdir()
    fixture_git(checkout, "init", "--quiet")
    (checkout / "fixture.txt").write_text("fixture\n")
    fixture_git(checkout, "add", "fixture.txt")
    commit_fixture(checkout, "--quiet", "-m", "fixture commit")

    assert_untouched()
    assert fixture_git(checkout, "log", "--format=%s").stdout.splitlines() == ["fixture commit"]
    assert fixture_git(checkout, "ls-files").stdout.splitlines() == ["fixture.txt"]


def test_fixture_commit_refuses_a_path_that_is_not_its_own_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    developer, assert_untouched = _hostile_developer_repository(tmp_path, monkeypatch)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name)
    nested = developer / "not-a-checkout"
    nested.mkdir()

    with pytest.raises(AssertionError, match="not its own Git checkout"):
        assert_fixture_checkout(nested)
    with pytest.raises(AssertionError, match="not its own Git checkout"):
        commit_fixture(nested, "--allow-empty", "--quiet", "-m", "stray fixture commit")

    assert_untouched()


def test_release_remote_fixture_ignores_an_inherited_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, assert_untouched = _hostile_developer_repository(tmp_path, monkeypatch)
    fixtures = tmp_path / "release"
    fixtures.mkdir()

    source, verifier, tag = _create_local_release_remote(fixtures)
    resolved = _resolve_local_release_tag(verifier, tag)

    assert_untouched()
    assert resolved == fixture_git(source, "rev-parse", "HEAD").stdout.strip()
