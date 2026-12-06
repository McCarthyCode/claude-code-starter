"""End-to-end tests for install.sh: run it into a throwaway git repo."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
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
    assert "created" in result.stdout


def test_install_preserves_unrelated_files(repo, home):
    (repo / "README.md").write_text("mine\n")
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / "README.md").read_text() == "mine\n"


def test_second_run_is_a_no_op(repo, home):
    assert run_install(repo, home=home).returncode == 0
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "0 created, 0 merged, 0 replaced" in result.stdout


RULES = Path(".claude") / "guardrails.json"


def test_existing_file_is_not_overwritten_without_force(repo, home):
    (repo / ".claude").mkdir()
    (repo / RULES).write_text("{}\n")
    result = run_install(repo, home=home)
    assert result.returncode != 0
    assert ".claude/guardrails.json" in result.stderr
    assert "--force" in result.stderr
    assert (repo / RULES).read_text() == "{}\n"
    # A refused install copies nothing at all.
    for rel in template_files():
        if rel != RULES:
            assert not (repo / rel).exists(), f"{rel} was copied despite the conflict"


def test_force_overwrites_existing_file(repo, home):
    (repo / ".claude").mkdir()
    (repo / RULES).write_text("{}\n")
    result = run_install("--force", repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "replaced  .claude/guardrails.json" in result.stdout
    assert (repo / RULES).read_bytes() == (TEMPLATE / RULES).read_bytes()


@pytest.mark.parametrize("force", [False, True])
def test_existing_claude_md_is_kept(repo, home, force):
    """CLAUDE.md is the user's once it exists: never a conflict, never
    replaced, even with --force, and the output says so."""
    (repo / "CLAUDE.md").write_text("my own instructions\n")
    args = ["--force", repo] if force else [repo]
    result = run_install(*args, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / "CLAUDE.md").read_text() == "my own instructions\n"
    assert "kept      CLAUDE.md (yours, kept even with --force" in result.stdout
    assert f"{TEMPLATE / 'CLAUDE.md'} for new guidance" in result.stdout
    assert "1 kept as yours" in result.stdout
    # Everything else was installed.
    for rel in template_files():
        if rel != Path("CLAUDE.md"):
            assert (repo / rel).read_bytes() == (TEMPLATE / rel).read_bytes()


def test_filled_in_claude_md_doesnt_block_a_rerun(repo, home):
    assert run_install(repo, home=home).returncode == 0
    with (repo / "CLAUDE.md").open("a") as f:
        f.write("\n## Project\n\nMine now.\n")
    mine = (repo / "CLAUDE.md").read_bytes()
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "0 created, 0 merged, 0 replaced, 1 kept as yours" in result.stdout
    dry = run_install("--dry-run", "--force", repo, home=home)
    assert dry.returncode == 0, dry.stderr
    assert "keep      CLAUDE.md (yours, kept even with --force" in dry.stdout
    assert (repo / "CLAUDE.md").read_bytes() == mine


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
        assert "Nothing was changed" in result.stderr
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
    shutil.copytree(ROOT / "installer", starter / "installer")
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
    shutil.copytree(ROOT / "installer", starter / "installer")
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


# ---------------------------------------------------------------------------
# Merging .claude/settings.json and .claude/.gitignore
# ---------------------------------------------------------------------------

SETTINGS = Path(".claude") / "settings.json"
GITIGNORE = Path(".claude") / ".gitignore"


def template_settings():
    return json.loads((TEMPLATE / SETTINGS).read_text())


def buyer_settings():
    """A settings.json of the user's own: their permissions, a hook and an
    unrelated key, plus one rule the template also has."""
    return {
        "model": "opus",
        "env": {"FOO": "bar"},
        "permissions": {
            "allow": ["Bash(npm test)"],
            "deny": ["Read(**/*.pem)"],
            "defaultMode": "acceptEdits",
        },
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
            ],
            "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}],
        },
    }


def write_settings(repo, data, indent=4):
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / SETTINGS).write_text(json.dumps(data, indent=indent) + "\n")


def all_hook_commands(settings, event):
    return [h["command"] for g in settings["hooks"].get(event, []) for h in g["hooks"]]


def test_fresh_install_copies_settings_as_is(repo, home):
    assert run_install(repo, home=home).returncode == 0
    assert (repo / SETTINGS).read_bytes() == (TEMPLATE / SETTINGS).read_bytes()


def test_settings_merge_keeps_the_users_and_adds_the_starters(repo, home):
    write_settings(repo, buyer_settings())
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "merged    .claude/settings.json" in result.stdout
    merged = json.loads((repo / SETTINGS).read_text())
    ours = template_settings()
    mine = buyer_settings()
    # The user's own keys and entries are all still there, first.
    assert merged["model"] == "opus"
    assert merged["env"] == {"FOO": "bar"}
    assert merged["permissions"]["defaultMode"] == "acceptEdits"
    assert merged["permissions"]["allow"][0] == "Bash(npm test)"
    assert merged["permissions"]["deny"][0] == "Read(**/*.pem)"
    assert merged["hooks"]["Stop"] == mine["hooks"]["Stop"]
    assert merged["hooks"]["PreToolUse"][0] == mine["hooks"]["PreToolUse"][0]
    # Every rule and hook group of the starter's is there, once.
    for key in ("allow", "deny"):
        for rule in ours["permissions"][key]:
            assert merged["permissions"][key].count(rule) == 1, rule
    for event, groups in ours["hooks"].items():
        for group in groups:
            assert merged["hooks"][event].count(group) == 1


def test_settings_merge_rerun_changes_nothing(repo, home):
    write_settings(repo, buyer_settings())
    assert run_install(repo, home=home).returncode == 0
    first = (repo / SETTINGS).read_bytes()
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / SETTINGS).read_bytes() == first
    assert "0 created, 0 merged, 0 replaced" in result.stdout


def test_settings_already_containing_everything_is_left_alone(repo, home):
    """A file with all of the starter's settings, formatted differently, is
    skipped rather than rewritten."""
    data = buyer_settings()
    ours = template_settings()
    data["permissions"]["allow"] += ours["permissions"]["allow"]
    data["permissions"]["deny"] += [r for r in ours["permissions"]["deny"] if r not in data["permissions"]["deny"]]
    for event, groups in ours["hooks"].items():
        data["hooks"].setdefault(event, []).extend(groups)
    write_settings(repo, data, indent=4)
    before = (repo / SETTINGS).read_bytes()
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / SETTINGS).read_bytes() == before


def test_settings_merge_keeps_file_mode(repo, home):
    write_settings(repo, buyer_settings())
    (repo / SETTINGS).chmod(0o600)
    assert run_install(repo, home=home).returncode == 0
    assert (repo / SETTINGS).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("content, reason", [
    ("{not json\n", "isn't valid JSON"),
    ("[]\n", "must hold a JSON object"),
    ('{"permissions": []}\n', "`permissions` is a list"),
    ('{"permissions": {"deny": "Read(.env)"}}\n', "`permissions.deny` is a value"),
    ('{"hooks": {"PreToolUse": {}}}\n', "`hooks.PreToolUse` is an object"),
    ('{"hooks": []}\n', "`hooks` is a list"),
])
@pytest.mark.parametrize("force", [False, True])
def test_unsafe_settings_merge_is_refused(repo, home, content, reason, force):
    (repo / ".claude").mkdir()
    (repo / SETTINGS).write_text(content)
    before = snapshot(repo)
    args = ["--force", repo] if force else [repo]
    result = run_install(*args, home=home)
    assert result.returncode == 1
    assert ".claude/settings.json" in result.stderr
    assert reason in result.stderr
    assert "Nothing was changed" in result.stderr
    assert snapshot(repo) == before


def copy_starter(dest):
    """A copy of this starter, to run install.sh from a modified one."""
    shutil.copytree(TEMPLATE, dest / "template")
    shutil.copytree(ROOT / "installer", dest / "installer")
    shutil.copy2(INSTALL, dest / "install.sh")
    return dest


def run_starter(starter, *args, home):
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C"}
    return subprocess.run(["bash", str(starter / "install.sh"), *map(str, args)],
                          capture_output=True, text=True, env=env, check=False)


def test_upgrade_over_an_older_install(repo, home, tmp_path):
    """An older starter installs; a newer one runs over it. Merged files
    merge (the old hook registrations, listed in the new starter's
    previous-hooks.json, are replaced rather than doubled), and a hook
    script the new release changed is a conflict until --force."""
    old = tmp_path / "old-starter"
    shutil.copytree(TEMPLATE, old / "template")
    shutil.copytree(ROOT / "installer", old / "installer")
    shutil.copy2(INSTALL, old / "install.sh")
    old_settings = template_settings()
    old_settings["permissions"]["deny"] = old_settings["permissions"]["deny"][:3]
    for group in old_settings["hooks"]["PreToolUse"]:
        for hook in group["hooks"]:
            hook["timeout"] = 5
    (old / "template" / SETTINGS).write_text(json.dumps(old_settings, indent=2) + "\n")
    (old / "template" / GITIGNORE).write_text("# older\nsomething-old\n")
    guard = Path(".claude") / "hooks" / "guardrails.py"
    with (old / "template" / guard).open("a") as f:
        f.write("# older release\n")
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C"}
    result = subprocess.run(["bash", str(old / "install.sh"), str(repo)],
                            capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr
    # The user adds settings of their own after installing.
    data = json.loads((repo / SETTINGS).read_text())
    data["permissions"]["allow"].append("Bash(make test)")
    write_settings(repo, data, indent=2)

    # The new release knows the old release's hook groups.
    new = copy_starter(tmp_path / "new-starter")
    previous = json.loads((new / "installer" / "previous-hooks.json").read_text())
    previous["PreToolUse"] = old_settings["hooks"]["PreToolUse"]
    (new / "installer" / "previous-hooks.json").write_text(json.dumps(previous))

    result = run_starter(new, repo, home=home)
    assert result.returncode == 1
    assert ".claude/hooks/guardrails.py" in result.stderr
    assert "--force" in result.stderr

    result = run_starter(new, "--force", repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "replaced  .claude/hooks/guardrails.py" in result.stdout
    assert "updates 2 hook registrations from an older release" in result.stdout
    assert (repo / guard).read_bytes() == (TEMPLATE / guard).read_bytes()
    merged = json.loads((repo / SETTINGS).read_text())
    ours = template_settings()
    assert "Bash(make test)" in merged["permissions"]["allow"]
    assert merged["permissions"]["deny"] == ours["permissions"]["deny"]
    # Each of the starter's hooks is registered once, with the new timeout.
    assert merged["hooks"] == ours["hooks"]
    gitignore = (repo / GITIGNORE).read_text().splitlines()
    assert "something-old" in gitignore
    assert "bot-identity.local.json" in gitignore
    # And it's idempotent from here.
    again = run_starter(new, repo, home=home)
    assert again.returncode == 0, again.stderr
    assert "0 created, 0 merged, 0 replaced" in again.stdout


def test_rerun_keeps_a_starter_hook_the_user_changed(repo, home):
    """A hook group of the starter's that the user tightened (a wider
    matcher, a longer timeout) isn't put back the way the starter had it."""
    assert run_install(repo, home=home).returncode == 0
    data = json.loads((repo / SETTINGS).read_text())
    guard = data["hooks"]["PreToolUse"][0]
    assert "guardrails.py" in guard["hooks"][0]["command"]
    guard["matcher"] = "Bash|Read|Grep|Edit|Write|NotebookEdit|Glob|WebFetch"
    guard["hooks"][0]["timeout"] = 60
    write_settings(repo, data, indent=2)
    before = (repo / SETTINGS).read_bytes()
    for args in ([repo], ["--force", repo], ["--dry-run", repo]):
        result = run_install(*args, home=home)
        assert result.returncode == 0, result.stderr
        assert (repo / SETTINGS).read_bytes() == before
        assert "nothing to add; keeps your version of the hook registration for" in result.stdout
        assert "guardrails.py" in result.stdout
    # Only the starter's groups are replaced on upgrade, not one the user
    # changed: the merged file still has exactly one guardrails hook.
    merged = json.loads((repo / SETTINGS).read_text())
    commands = all_hook_commands(merged, "PreToolUse")
    assert sum("guardrails.py" in c for c in commands) == 1


def test_previous_hooks_file_is_valid():
    """previous-hooks.json lists only groups the template no longer has."""
    data = json.loads((ROOT / "installer" / "previous-hooks.json").read_text())
    ours = template_settings()["hooks"]
    for event, groups in data.items():
        if event.startswith("_"):
            continue
        assert isinstance(groups, list), event
        for group in groups:
            assert group not in ours.get(event, []), group


@pytest.mark.parametrize("name", ["settings.json", ".gitignore"])
def test_merge_never_writes_through_a_hard_link(repo, home, tmp_path, name):
    """A merged file that's a hard link to a file outside the repo gets
    replaced in the repo; the outside file is left alone."""
    outside = tmp_path / "outside"
    content = '{"outside": true}\n' if name == "settings.json" else "outside\n"
    outside.write_text(content)
    (repo / ".claude").mkdir()
    os.link(outside, repo / ".claude" / name)
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert f"merged    .claude/{name}" in result.stdout
    assert outside.read_text() == content
    assert (repo / ".claude" / name).read_text() != content
    assert not (repo / ".claude" / name).samefile(outside)
    assert not list((repo / ".claude").glob(".install-merge.*"))


def test_gitignore_merge_appends_missing_patterns_once(repo, home):
    (repo / ".claude").mkdir()
    (repo / GITIGNORE).write_text("my-local-stuff/")  # no trailing newline
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "merged    .claude/.gitignore" in result.stdout
    text = (repo / GITIGNORE).read_text()
    lines = text.splitlines()
    assert lines[0] == "my-local-stuff/"
    assert lines.count("bot-identity.local.json") == 1
    # The comment that explains the pattern comes with it.
    assert any(line.startswith("#") for line in lines)
    assert run_install(repo, home=home).returncode == 0
    assert (repo / GITIGNORE).read_text() == text


def test_gitignore_with_every_pattern_is_left_alone(repo, home):
    (repo / ".claude").mkdir()
    (repo / GITIGNORE).write_text("bot-identity.local.json\nother\n")
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert (repo / GITIGNORE).read_text() == "bot-identity.local.json\nother\n"


@pytest.mark.parametrize("line", [
    ".claude/", "/.claude", ".claude", "CLAUDE.md", "/CLAUDE.md", ".claude/*",
    ".claude/**", ".claude*", "**/.claude/", "CLAUDE*", "*.md",
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_warns_when_root_gitignore_hides_the_install(repo, home, line, dry_run):
    (repo / ".gitignore").write_text(f"node_modules/\n{line}\n")
    args = ["--dry-run", repo] if dry_run else [repo]
    result = run_install(*args, home=home)
    assert result.returncode == 0, result.stderr
    assert "your .gitignore ignores the installed files" in result.stderr
    assert f"  {line}" in result.stderr
    assert (repo / ".gitignore").read_text() == f"node_modules/\n{line}\n"


def test_no_gitignore_warning_for_an_ordinary_gitignore(repo, home):
    (repo / ".gitignore").write_text("node_modules/\n.claude/settings.local.json\n")
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    assert ".gitignore ignores" not in result.stderr


# ---------------------------------------------------------------------------
# --dry-run
# ---------------------------------------------------------------------------

def test_dry_run_on_a_fresh_repo_changes_nothing(repo, home):
    before = snapshot(repo)
    result = run_install("--dry-run", repo, home=home)
    assert result.returncode == 0, result.stderr
    assert snapshot(repo) == before
    for rel in template_files():
        assert f"create    {rel.as_posix()}" in result.stdout
    assert "Nothing was changed (dry run)." in result.stdout
    assert "Next steps" not in result.stdout


def test_dry_run_reports_each_action(repo, home):
    write_settings(repo, buyer_settings())
    (repo / GITIGNORE).write_text(
        (TEMPLATE / GITIGNORE).read_text())  # identical: skipped
    (repo / RULES).write_text("{}\n")
    (repo / "CLAUDE.md").write_text("mine\n")
    before = snapshot(repo)
    result = run_install("--dry-run", repo, home=home)
    # Would refuse: guardrails.json conflicts, and there's no --force.
    assert result.returncode == 1
    assert "merge     .claude/settings.json (adds " in result.stdout
    assert "skip      .claude/.gitignore (already up to date)" in result.stdout
    assert "conflict  .claude/guardrails.json (exists and differs; needs --force)" in result.stdout
    assert "keep      CLAUDE.md (yours, kept even with --force" in result.stdout
    assert "create    .claude/hooks/guardrails.py" in result.stdout
    assert ".claude/guardrails.json" in result.stderr and "--force" in result.stderr
    assert "CLAUDE.md" not in result.stderr
    assert snapshot(repo) == before

    result = run_install("--dry-run", "--force", repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "replace   .claude/guardrails.json (exists and differs; --force replaces it)" in result.stdout
    assert "keep      CLAUDE.md" in result.stdout
    assert snapshot(repo) == before


def test_dry_run_reports_a_refused_merge(repo, home):
    (repo / ".claude").mkdir()
    (repo / SETTINGS).write_text("{oops\n")
    before = snapshot(repo)
    result = run_install("--dry-run", repo, home=home)
    assert result.returncode == 1
    assert "refuse    .claude/settings.json (your .claude/settings.json isn't valid JSON" in result.stdout
    assert snapshot(repo) == before


def test_dry_run_still_refuses_symlinks(repo, home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".claude").symlink_to(outside, target_is_directory=True)
    result = run_install("--dry-run", "--force", repo, home=home)
    assert result.returncode == 1
    assert ".claude ->" in result.stderr
    assert not any(outside.iterdir())


def test_dry_run_after_install_reports_everything_up_to_date(repo, home):
    assert run_install(repo, home=home).returncode == 0
    result = run_install("--dry-run", repo, home=home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("(already up to date)") == len(template_files())


# ---------------------------------------------------------------------------
# Prerequisites and next steps
# ---------------------------------------------------------------------------

def fake_bin(tmp_path, scripts):
    """A folder of stand-in commands, put first on PATH."""
    path = tmp_path / "fake-bin"
    path.mkdir()
    for name, body in scripts.items():
        script = path / name
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
    return path


def run_with_path(path_value, *args, home):
    env = {"PATH": path_value, "HOME": str(home), "LC_ALL": "C"}
    return subprocess.run([shutil.which("bash"), str(INSTALL), *map(str, args)],
                          capture_output=True, text=True, env=env, check=False)


@pytest.mark.parametrize("version", ["3.10", "3.9", "2.7", "garbage", ""])
def test_refuses_python_older_than_3_11(repo, home, tmp_path, version):
    fake = fake_bin(tmp_path, {"python3": f"echo '{version}'\n"})
    before = snapshot(repo)
    result = run_with_path(f"{fake}:{os.environ['PATH']}", repo, home=home)
    assert result.returncode == 1
    assert "3.11 or newer" in result.stderr
    assert snapshot(repo) == before


def test_refuses_missing_python(repo, home, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    before = snapshot(repo)
    result = run_with_path(str(empty), repo, home=home)
    assert result.returncode == 1
    assert "python3 not found" in result.stderr
    assert snapshot(repo) == before


def test_missing_openssl_and_gh_only_warn(repo, home, tmp_path):
    """Run with a PATH holding python3 and the basic tools, but neither
    openssl nor gh."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("python3", "cmp", "find", "sort", "mkdir", "rm", "cp", "cat",
                 "chmod", "dirname", "mktemp", "readlink", "sed", "grep"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    result = run_with_path(str(bin_dir), repo, home=home)
    assert result.returncode == 0, result.stderr
    assert "warning: openssl not found" in result.stderr
    assert "warning: gh not found" in result.stderr
    assert (repo / "CLAUDE.md").is_file()


def test_prints_next_steps(repo, home):
    result = run_install(repo, home=home)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "Next steps:" in out
    assert "CLAUDE.md" in out.split("Next steps:")[1]
    assert "docs/github-app-setup.md" in out
    assert "restart" in out
    assert "/pr" in out
    assert "docs/walkthrough.md" in out


def test_end_to_end_installed_guard_denies(repo, home):
    """After an install, the installed hook denies a force-push to main and a
    read of .env, fed Claude Code's PreToolUse JSON."""
    assert run_install(repo, home=home).returncode == 0
    (repo / ".env").write_text("SECRET=x\n")
    hook = repo / ".claude" / "hooks" / "guardrails.py"
    cases = [
        ("Bash", {"command": "git push --force origin main"}, "git-force-push"),
        ("Bash", {"command": "cat .env"}, "secret-files"),
        ("Read", {"file_path": str(repo / ".env")}, "secret-files"),
    ]
    for tool, tool_input, rule in cases:
        payload = {
            "session_id": "e2e", "cwd": str(repo), "hook_event_name": "PreToolUse",
            "tool_name": tool, "tool_input": tool_input,
        }
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C",
               "CLAUDE_PROJECT_DIR": str(repo)}
        out = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload),
                             capture_output=True, text=True, env=env, check=False)
        decision = json.loads(out.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny", (tool_input, out.stdout)
        assert rule in decision["permissionDecisionReason"]


def test_readme_option_2_cleanup_passes_the_installed_guard(repo, home):
    """README Option 2 clones into `mktemp -d /tmp/claude-code-starter.XXXXXX`
    and deletes it with rm -rf and the literal path. With the guardrails
    installed, that's allowed; the same delete through a variable isn't."""
    assert run_install(repo, home=home).returncode == 0
    clone = tempfile.mkdtemp(prefix="claude-code-starter.", dir="/tmp")
    try:
        assert guard_decision(repo, home, f"rm -rf {clone}") == "allow"
        assert guard_decision(repo, home, 'rm -rf "$tmp"') == "deny"
    finally:
        shutil.rmtree(clone)


def guard_decision(repo, home, command):
    payload = {
        "session_id": "e2e", "cwd": str(repo), "hook_event_name": "PreToolUse",
        "tool_name": "Bash", "tool_input": {"command": command},
    }
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C",
           "CLAUDE_PROJECT_DIR": str(repo)}
    out = subprocess.run([sys.executable, str(repo / ".claude" / "hooks" / "guardrails.py")],
                         input=json.dumps(payload), capture_output=True, text=True,
                         env=env, check=False)
    assert out.returncode == 0, out.stderr
    if not out.stdout.strip():
        return "allow"
    return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"]
