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


def snapshot(path):
    """Every entry under path (symlinks not followed), with file contents."""
    entries = {}
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            full = Path(dirpath, name)
            rel = full.relative_to(path)
            if full.is_symlink():
                entries[rel] = ("link", os.readlink(full))
            elif full.is_file():
                entries[rel] = ("file", full.read_bytes())
            else:
                entries[rel] = ("dir", None)
    return entries


def test_refuses_symlinked_claude_folder_pointing_outside(repo, home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".claude").symlink_to(outside, target_is_directory=True)
    before_repo, before_outside = snapshot(repo), snapshot(outside)
    for args in ([repo], ["--force", repo]):
        result = run_install(*args, home=home)
        assert result.returncode == 1
        assert f".claude -> {outside}" in result.stderr
        assert "Nothing was copied" in result.stderr
        # Nothing written in either place.
        assert snapshot(repo) == before_repo
        assert snapshot(outside) == before_outside


def test_symlinked_folder_is_reported_once(repo, home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".claude").symlink_to(outside, target_is_directory=True)
    result = run_install(repo, home=home)
    assert result.stderr.count(".claude ->") == 1


@pytest.mark.parametrize("force", [False, True])
def test_refuses_symlinked_destination_file(repo, home, tmp_path, force):
    outside = tmp_path / "outside.md"
    outside.write_text("outside the repo\n")
    (repo / "CLAUDE.md").symlink_to(outside)
    before = snapshot(repo)
    args = ["--force", repo] if force else [repo]
    result = run_install(*args, home=home)
    assert result.returncode == 1
    assert f"CLAUDE.md -> {outside}" in result.stderr
    assert snapshot(repo) == before
    assert (repo / "CLAUDE.md").is_symlink()
    assert outside.read_text() == "outside the repo\n"


def test_refuses_symlink_even_when_it_points_inside_the_repo(repo, home):
    (repo / "real-claude").mkdir()
    (repo / ".claude").symlink_to("real-claude", target_is_directory=True)
    before = snapshot(repo)
    result = run_install(repo, home=home)
    assert result.returncode == 1
    assert ".claude -> real-claude" in result.stderr
    assert snapshot(repo) == before


def test_refuses_nested_symlinked_folder(home, tmp_path):
    """A symlink deeper than the top level of the target is refused too."""
    # Point the installer at a template copy with a nested file, so the test
    # doesn't depend on what the real template contains.
    starter = tmp_path / "starter"
    shutil.copytree(TEMPLATE, starter / "template")
    shutil.copy2(INSTALL, starter / "install.sh")
    nested = starter / "template" / ".claude" / "hooks" / "example.sh"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_text("#!/bin/sh\n")
    repo = tmp_path / "nested-repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".claude").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".claude" / "hooks").symlink_to(outside, target_is_directory=True)
    before_repo, before_outside = snapshot(repo), snapshot(outside)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C"}
    for args in ([repo], ["--force", repo]):
        result = subprocess.run(
            ["bash", str(starter / "install.sh"), *map(str, args)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert result.returncode == 1
        assert f".claude/hooks -> {outside}" in result.stderr
        assert snapshot(repo) == before_repo
        assert snapshot(outside) == before_outside


def test_target_reached_through_a_symlink_installs_normally(repo, home, tmp_path):
    link = tmp_path / "link-to-repo"
    link.symlink_to(repo, target_is_directory=True)
    result = run_install(link, home=home)
    assert result.returncode == 0, result.stderr
    for rel in template_files():
        dest = repo / rel
        assert dest.is_file() and not dest.is_symlink(), f"{rel} was not installed"
        assert dest.read_bytes() == (TEMPLATE / rel).read_bytes()
    assert link.is_symlink()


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


def test_hooks_are_installed_executable(repo, home, tmp_path):
    hooks = [rel for rel in template_files() if rel.parts[:2] == (".claude", "hooks")]
    assert hooks, "the template should ship at least one hook"
    # Even from a copy of the starter whose hooks lost their execute bit.
    starter = tmp_path / "starter"
    shutil.copytree(ROOT / "template", starter / "template")
    shutil.copy2(INSTALL, starter / "install.sh")
    for rel in hooks:
        (starter / "template" / rel).chmod(0o644)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C"}
    result = subprocess.run(
        ["bash", str(starter / "install.sh"), str(repo)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert result.returncode == 0, result.stderr
    for rel in hooks:
        assert os.access(repo / rel, os.X_OK), f"{rel} is not executable"
