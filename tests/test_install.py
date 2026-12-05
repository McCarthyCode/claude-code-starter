"""End-to-end tests for install.sh: run it into a throwaway git repo."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"
TEMPLATE = ROOT / "template"


def template_files():
    """Every file under template/, as paths relative to it."""
    return sorted(p.relative_to(TEMPLATE) for p in TEMPLATE.rglob("*") if p.is_file())


def run_install(*args, home):
    # An empty HOME proves the installer needs nothing from the user's own
    # Claude Code config.
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C"}
    return subprocess.run(
        ["bash", str(INSTALL), *map(str, args)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    if shutil.which("git"):
        subprocess.run(["git", "init", "-q", str(path)], check=True)
    else:
        (path / ".git").mkdir()
    return path


def test_template_is_not_empty():
    assert template_files(), "template/ must contain at least one file"


def test_install_copies_every_template_file(repo, home):
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    for rel in template_files():
        dest = repo / rel
        assert dest.is_file(), f"{rel} was not installed"
        assert dest.read_bytes() == (TEMPLATE / rel).read_bytes()
    assert "copied" in result.stdout


def test_install_preserves_unrelated_files(repo, home):
    (repo / "README.md").write_text("mine\n")
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / "README.md").read_text() == "mine\n"


def test_second_run_is_a_no_op(repo, home):
    assert run_install(repo, home=home).returncode == 0
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "0 copied" in result.stdout


def test_existing_file_is_not_overwritten_without_force(repo, home):
    (repo / "CLAUDE.md").write_text("my own instructions\n")
    result = run_install(repo, home=home)
    assert result.returncode != 0
    assert "CLAUDE.md" in result.stderr
    assert "--force" in result.stderr
    assert (repo / "CLAUDE.md").read_text() == "my own instructions\n"
    # A refused install copies nothing at all.
    for rel in template_files():
        if rel != Path("CLAUDE.md"):
            assert not (repo / rel).exists(), f"{rel} was copied despite the conflict"


def test_force_overwrites_existing_file(repo, home):
    (repo / "CLAUDE.md").write_text("my own instructions\n")
    result = run_install("--force", repo, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / "CLAUDE.md").read_bytes() == (TEMPLATE / "CLAUDE.md").read_bytes()


def test_force_replaces_a_symlink_instead_of_writing_through_it(repo, home, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("outside the repo\n")
    (repo / "CLAUDE.md").symlink_to(outside)
    assert run_install(repo, home=home).returncode != 0
    result = run_install(repo, "--force", home=home)
    assert result.returncode == 0, result.stderr
    assert not (repo / "CLAUDE.md").is_symlink()
    assert outside.read_text() == "outside the repo\n"


def test_refuses_missing_target(tmp_path, home):
    result = run_install(tmp_path / "does-not-exist", home=home)
    assert result.returncode != 0
    assert "not a directory" in result.stderr


def test_refuses_file_target(tmp_path, home):
    target = tmp_path / "a-file"
    target.write_text("")
    result = run_install(target, home=home)
    assert result.returncode != 0
    assert "not a directory" in result.stderr


def test_refuses_to_install_into_the_starter_itself(home):
    result = run_install(ROOT, home=home)
    assert result.returncode != 0
    assert "into itself" in result.stderr


def test_no_arguments_prints_usage(home):
    result = run_install(home=home)
    assert result.returncode == 2
    assert "Usage:" in result.stderr


@pytest.mark.parametrize("args", [["--bogus"], ["a", "b"]])
def test_bad_arguments_exit_2(args, home):
    result = run_install(*args, home=home)
    assert result.returncode == 2
    assert "Usage:" in result.stderr


def test_help(home):
    result = run_install("--help", home=home)
    assert result.returncode == 0
    assert "Usage:" in result.stdout
