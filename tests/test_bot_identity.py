"""Tests for template/.claude/hooks/bot_identity.py and gh-bot.

The hooks run as subprocesses, the way Claude Code runs them, against a
throwaway git repo with the template's .claude/ folder installed. GitHub is a
local mock server (BOT_IDENTITY_API_URL points the hook at it) that checks the
App JWT's RS256 signature with a key pair generated for the test run; no key
is ever committed. Every hook and gh-bot run is checked for the token in its
output.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_CLAUDE = ROOT / "template" / ".claude"
HOOK_REL = Path(".claude") / "hooks" / "bot_identity.py"
GH_BOT_REL = Path(".claude") / "hooks" / "gh-bot"
TOKEN = "ghs_TestInstallationToken0123456789abcdef"
APP_ID = "123"
INSTALLATION_ID = "456"
BOT_NAME = "test-app[bot]"
BOT_EMAIL = "424242+test-app[bot]@users.noreply.github.com"


def git(*args, cwd, env=None, check=True):
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True,
                          text=True, env=env)


# --- a key pair and a mock GitHub ------------------------------------------


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    d = tmp_path_factory.mktemp("keys")
    key, pub = d / "app.private-key.pem", d / "app.public.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
    subprocess.run(["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(pub)],
                   check=True, capture_output=True)
    return key, pub


def b64decode(text):
    import base64
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class MockGitHub:
    def __init__(self, pub, workdir):
        self.pub = pub
        self.workdir = workdir
        self.fail = False
        self.ttl = 3600
        self.mints = 0
        self.requests = []
        self.bad_jwts = 0
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self, method):
                mock.requests.append((method, self.path))
                auth = self.headers.get("Authorization", "")
                if mock.fail:
                    return self.reply(500, {"message": "mock failure"})
                if method == "POST" and self.path == f"/app/installations/{INSTALLATION_ID}/access_tokens":
                    if not mock.jwt_ok(auth):
                        mock.bad_jwts += 1
                        return self.reply(401, {"message": "bad JWT"})
                    mock.mints += 1
                    expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + mock.ttl))
                    return self.reply(201, {"token": TOKEN, "expires_at": expires})
                if method == "GET" and self.path == "/app":
                    if not mock.jwt_ok(auth):
                        return self.reply(401, {"message": "bad JWT"})
                    return self.reply(200, {"slug": "test-app", "id": int(APP_ID)})
                if method == "GET" and self.path == "/users/test-app%5Bbot%5D":
                    if auth != f"Bearer {TOKEN}":
                        return self.reply(401, {"message": "bad token"})
                    return self.reply(200, {"login": BOT_NAME, "id": 424242})
                return self.reply(404, {"message": "Not Found"})

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def jwt_ok(self, auth):
        if not auth.startswith("Bearer "):
            return False
        parts = auth[7:].split(".")
        if len(parts) != 3:
            return False
        header = json.loads(b64decode(parts[0]))
        claims = json.loads(b64decode(parts[1]))
        if header.get("alg") != "RS256" or str(claims.get("iss")) != APP_ID:
            return False
        if not claims["iat"] <= time.time() <= claims["exp"] or claims["exp"] - claims["iat"] > 600:
            return False
        sig = self.workdir / f"sig-{threading.get_ident()}"
        sig.write_bytes(b64decode(parts[2]))
        out = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(self.pub), "-signature", str(sig)],
            input=f"{parts[0]}.{parts[1]}".encode(), capture_output=True)
        return out.returncode == 0

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def github(keys, tmp_path):
    mock = MockGitHub(keys[1], tmp_path)
    yield mock
    mock.close()


# --- a project with the template installed ---------------------------------


class Env:
    def __init__(self, tmp_path, key, github):
        self.github = github
        self.key = key
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.cache = self.home / ".cache"
        (self.home / ".gitconfig").write_text(
            "[user]\n\tname = Human\n\temail = human@example.com\n"
            "[init]\n\tdefaultBranch = main\n")
        self.project = (tmp_path / "project")
        self.project.mkdir()
        self.project = self.project.resolve()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "LC_ALL": "C",
            "XDG_CACHE_HOME": str(self.cache),
            "CLAUDE_PROJECT_DIR": str(self.project),
            "BOT_IDENTITY_API_URL": github.url,
        }
        git("init", "-q", "-b", "feature", cwd=self.project, env=self.env)
        git("remote", "add", "origin", "https://github.com/acme/widgets.git",
            cwd=self.project, env=self.env)
        shutil.copytree(TEMPLATE_CLAUDE, self.project / ".claude")
        self.write_config()

    @property
    def config_file(self):
        return self.project / ".claude" / "bot-identity.local.json"

    def write_config(self, **changes):
        cfg = {"app_id": APP_ID, "installation_id": INSTALLATION_ID,
               "private_key_path": str(self.key),
               "bot_login": BOT_NAME, "bot_user_id": 424242}
        cfg.update(changes)
        cfg = {k: v for k, v in cfg.items() if v is not None}
        self.config_file.write_text(json.dumps(cfg))

    def run(self, args, *, stdin="", cwd=None, extra_env=None):
        result = subprocess.run(args, input=stdin, capture_output=True, text=True,
                                cwd=str(cwd or self.project),
                                env={**self.env, **(extra_env or {})}, timeout=60)
        assert TOKEN not in result.stdout and TOKEN not in result.stderr, "token leaked"
        return result

    def hook(self, event, command, *, cwd=None, call_id="toolu_1"):
        payload = {
            "session_id": "test-session",
            "cwd": str(cwd or self.project),
            "hook_event_name": "PostToolUse" if event == "post" else "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command, "description": "test"},
            "tool_use_id": call_id,
        }
        if event == "post":
            payload["tool_response"] = {"stdout": "", "stderr": ""}
        result = self.run([sys.executable, str(self.project / HOOK_REL), event],
                          stdin=json.dumps(payload), cwd=cwd)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else None

    def shell(self, command, *, cwd=None, extra_env=None):
        """Run a command the way the Bash tool would, after the hook."""
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True,
                              cwd=str(cwd or self.project),
                              env={**self.env, **(extra_env or {})}, timeout=60)

    def author(self, repo=None):
        return git("log", "-1", "--format=%an <%ae>|%cn <%ce>", cwd=repo or self.project,
                   env=self.env).stdout.strip()


@pytest.fixture
def e(tmp_path, keys, github):
    return Env(tmp_path, keys[0], github)


def updated(out):
    assert out is not None, "expected the hook to rewrite the command"
    hso = out["hookSpecificOutput"]
    assert "permissionDecision" not in hso, hso
    return hso["updatedInput"]["command"]


def denied(out):
    assert out is not None, "expected a deny"
    hso = out["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny", hso
    assert hso["permissionDecisionReason"].startswith("Bot identity: ")
    return hso["permissionDecisionReason"]


BOT = f"{BOT_NAME} <{BOT_EMAIL}>"


# --- config present and absent ----------------------------------------------


def test_no_config_means_no_change(e):
    e.config_file.unlink()
    for command in ("git commit -m x", "git push origin feature", "gh pr create --fill",
                    "gh pr merge 1"):
        assert e.hook("pre", command) is None
    git("commit", "--allow-empty", "-q", "-m", "x", cwd=e.project, env=e.env)
    assert e.hook("post", "git commit -m x") is None
    assert e.github.requests == []


def test_config_in_main_worktree_covers_linked_worktrees(e):
    git("commit", "--allow-empty", "-q", "-m", "init", cwd=e.project, env=e.env)
    wt = e.project / ".claude" / "worktrees" / "topic"
    git("worktree", "add", "-q", "-b", "topic", str(wt), cwd=e.project, env=e.env)
    command = updated(e.hook("pre", "git commit --allow-empty -m x", cwd=wt))
    assert e.shell(command, cwd=wt).returncode == 0
    assert e.author(wt) == f"{BOT}|{BOT}"


@pytest.mark.parametrize("content, message", [
    ("{", "could not be read as JSON"),
    ('{"app_id": 1}', 'has no "installation_id"'),
    ('{"app_id": 1, "installation_id": 2, "private_key_path": "k.pem"}', "must be absolute"),
    ('{"app_id": 1, "installation_id": 2, "private_key_path": "/k", "bot_login": "x[bot]"}',
     "give both"),
    ('{"app_id": 1, "installation_id": 2, "private_key_path": "/k", "typo": 1}', "unknown keys"),
])
def test_broken_config_refuses_writes(e, content, message):
    e.config_file.write_text(content)
    assert message in denied(e.hook("pre", "git commit -m x"))
    assert message in denied(e.hook("pre", "git push origin feature"))
    assert e.hook("pre", "git status && git log -1") is None


def test_reads_are_left_alone(e):
    for command in ("git status", "git log --oneline", "git diff", "git fetch origin",
                    "gh pr view 1", "gh pr list", "gh pr checks 3", "gh issue view 2",
                    "gh run watch 5", "gh api repos/acme/widgets/pulls",
                    "gh api graphql -f query='query { viewer { login } }'", "gh auth status",
                    "ls -la", "echo gh git"):
        assert e.hook("pre", command) is None, command
    assert e.github.requests == []


# --- commits: author injection, failing open --------------------------------


@pytest.mark.parametrize("command", [
    "git commit --allow-empty -m x",
    "git add -A && git commit --allow-empty -m 'two words'",
    "bash -c 'git commit --allow-empty -m x'",
    "echo start; git commit --allow-empty -m x",
])
def test_commit_runs_as_the_bot(e, command):
    new = updated(e.hook("pre", command))
    assert new.endswith(command)
    assert "GH_TOKEN" not in new  # a commit needs no token
    result = e.shell(new)
    assert result.returncode == 0, result.stderr
    assert e.author() == f"{BOT}|{BOT}"
    assert e.github.mints == 0


def test_signing_is_turned_off_for_bot_commits(e):
    (e.home / ".gitconfig").write_text((e.home / ".gitconfig").read_text()
                                       + "[commit]\n\tgpgsign = true\n")
    new = updated(e.hook("pre", "git commit --allow-empty -m x"))
    result = e.shell(new)
    assert result.returncode == 0, result.stderr


def test_git_dash_c_commit_from_outside(e, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    command = f"git -C {e.project} commit --allow-empty -m x"
    new = updated(e.hook("pre", command, cwd=outside))
    assert e.shell(new, cwd=outside).returncode == 0
    assert e.author() == f"{BOT}|{BOT}"
    # The verifier follows -C too.
    e.hook("pre", command, cwd=outside, call_id="toolu_2")
    git("commit", "--allow-empty", "-q", "-m", "human", cwd=e.project, env=e.env)
    assert e.hook("post", command, cwd=outside, call_id="toolu_2")["decision"] == "block"


def test_cd_then_commit(e, tmp_path):
    new = updated(e.hook("pre", f"cd {e.project} && git commit --allow-empty -m x", cwd=tmp_path))
    assert e.shell(new, cwd=tmp_path).returncode == 0
    assert e.author() == f"{BOT}|{BOT}"


@pytest.mark.parametrize("command", [
    "git --git-dir=.git commit -m x",
    "git --work-tree . commit -m x",
    "GIT_DIR=.git git commit -m x",
])
def test_git_dir_is_refused(e, command):
    assert "cd into it" in denied(e.hook("pre", command))


def test_other_repos_are_left_alone(e, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    git("init", "-q", cwd=other, env=e.env)
    assert e.hook("pre", f"git -C {other} commit --allow-empty -m x") is None
    assert e.hook("pre", "git commit --allow-empty -m x", cwd=other) is None
    assert e.hook("pre", "gh -R someone/else issue create -t x -b y") is None


def test_mixed_repos_are_refused(e, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    git("init", "-q", cwd=other, env=e.env)
    reason = denied(e.hook("pre", f"git -C {other} commit -m a && git commit -m b"))
    assert "separate call" in reason
    reason = denied(e.hook("pre", "gh pr create --fill && gh -R someone/else issue create -t x"))
    assert "separate call" in reason


def test_identity_is_looked_up_when_not_configured(e):
    e.write_config(bot_login=None, bot_user_id=None)
    new = updated(e.hook("pre", "git commit --allow-empty -m x"))
    assert e.shell(new).returncode == 0
    assert e.author() == f"{BOT}|{BOT}"
    # Cached: a second call asks GitHub nothing.
    before = len(e.github.requests)
    updated(e.hook("pre", "git commit --allow-empty -m y", call_id="toolu_2"))
    assert len(e.github.requests) == before
    assert e.github.bad_jwts == 0


def test_commit_fails_open_when_identity_unknown(e):
    e.write_config(bot_login=None, bot_user_id=None)
    e.github.fail = True
    assert e.hook("pre", "git commit --allow-empty -m x") is None
    git("commit", "--allow-empty", "-q", "-m", "x", cwd=e.project, env=e.env)
    out = e.hook("post", "git commit --allow-empty -m x")
    assert out["decision"] == "block"
    assert "identity couldn't be worked out" in out["reason"]


# --- the PostToolUse verifier ------------------------------------------------


def test_verifier_catches_a_human_commit(e):
    assert e.hook("pre", "make commit") is None  # a script the hook can't see into
    git("commit", "--allow-empty", "-q", "-m", "x", cwd=e.project, env=e.env)
    out = e.hook("post", "make commit")
    assert out["decision"] == "block"
    assert "git commit --amend --reset-author --no-edit" in out["reason"]
    assert "Human <human@example.com>" in out["reason"]


def test_verifier_is_quiet_for_bot_commits_and_no_commits(e):
    command = "git commit --allow-empty -m x"
    assert e.shell(updated(e.hook("pre", command))).returncode == 0
    assert e.hook("post", command) is None
    # A human commit made before the call isn't this call's doing.
    git("commit", "--allow-empty", "-q", "-m", "human", cwd=e.project, env=e.env)
    e.hook("pre", "git status", call_id="toolu_2")
    assert e.hook("post", "git status", call_id="toolu_2") is None
    # No record from the PreToolUse hook: nothing to compare, so no guess.
    assert e.hook("post", "git status", call_id="toolu_never_seen") is None


def test_verifier_ignores_checking_out_an_older_commit(e):
    git("commit", "--allow-empty", "-q", "-m", "one", cwd=e.project, env=e.env)
    git("branch", "old", cwd=e.project, env=e.env)
    time.sleep(6)
    git("commit", "--allow-empty", "-q", "-m", "two", cwd=e.project, env=e.env)
    e.hook("pre", "git switch old")
    git("switch", "-q", "old", cwd=e.project, env=e.env)
    assert e.hook("post", "git switch old") is None


# --- pushes and gh writes: token, failing closed ------------------------------


def test_push_gets_the_token_without_it_in_the_command(e):
    new = updated(e.hook("pre", "git push origin feature"))
    assert TOKEN not in new
    assert "GH_TOKEN=$(" in new
    new = new.removesuffix("git push origin feature")  # just the prefix
    assert e.github.mints == 1 and e.github.bad_jwts == 0
    # What git would get from its credential helpers in that call: the bot's
    # token, even though the user has a helper of their own.
    (e.home / ".gitconfig").write_text(
        (e.home / ".gitconfig").read_text()
        + '[credential "https://github.com"]\n\thelper = "!f() { echo password=HUMAN; }; f"\n')
    fill = new + "printf 'protocol=https\\nhost=github.com\\n\\n' | git credential fill\n"
    result = e.shell(fill)
    assert result.returncode == 0, result.stderr
    assert f"password={TOKEN}" in result.stdout
    assert "HUMAN" not in result.stdout
    # ...and never for another host.
    other = new + "printf 'protocol=https\\nhost=example.com\\n\\n' | git credential fill\n"
    result = e.shell(other)
    assert TOKEN not in result.stdout and "HUMAN" not in result.stdout


def test_ssh_github_remote_is_rewritten_to_https(e):
    git("remote", "set-url", "origin", "git@github.com:acme/widgets.git", cwd=e.project, env=e.env)
    new = updated(e.hook("pre", "git push origin feature")).removesuffix("git push origin feature")
    result = e.shell(new + "git remote get-url --push origin\n")
    assert result.stdout.strip() == "https://github.com/acme/widgets.git"


@pytest.mark.parametrize("url", [
    "github-work:acme/widgets.git",
    "https://gitlab.com/acme/widgets.git",
    "https://someone@github.com.evil.example/acme/widgets.git",
])
def test_push_to_a_url_the_token_cant_cover_is_refused(e, url):
    git("remote", "set-url", "origin", url, cwd=e.project, env=e.env)
    assert "own credentials" in denied(e.hook("pre", "git push origin feature"))
    assert "own credentials" in denied(e.hook("pre", "git push"))


@pytest.mark.parametrize("command", [
    "git -c credential.helper= push origin feature",
    "git -c url.git@github.com:.insteadOf=https://github.com/ push origin feature",
    "GIT_SSH_COMMAND='ssh -i k' git push origin feature",
    "GH_TOKEN=x git push origin feature",
])
def test_push_with_credential_overrides_is_refused(e, command):
    assert "credentials" in denied(e.hook("pre", command))


@pytest.mark.parametrize("command", [
    "git push origin feature",
    "git push",
    "bash -c 'git push origin feature'",
    "gh pr create --fill",
    "gh issue comment 3 --body hi",
    "gh label create bug",
    "gh pr edit 4 --add-label release:minor",
    "gh api repos/acme/widgets/issues -f title=x",
    "gh api -X DELETE repos/acme/widgets/labels/bug",
    "gh api graphql -f query='mutation { addStar(input: {}) { clientMutationId } }'",
    "gh some-extension",
])
def test_writes_fail_closed_when_no_token(e, command):
    e.github.fail = True
    reason = denied(e.hook("pre", command))
    assert "installation token" in reason and "HTTP 500" in reason


@pytest.mark.parametrize("command", [
    "git push origin feature",
    "gh pr create --fill",
    "gh -R ACME/Widgets pr create --fill",
    "gh pr create --repo github.com/acme/widgets --fill",
    "env -C . gh pr create --fill",
    "env FOO=1 git push origin feature",
    "export FOO=1; declare -x BAR=2; gh pr create --fill",
    "gh api repos/acme/widgets/issues -f title=x",
])
def test_writes_get_the_token(e, command):
    new = updated(e.hook("pre", command))
    assert "GH_TOKEN=$(" in new and TOKEN not in new


def test_git_alias_for_push_gets_the_token(e):
    git("config", "alias.p", "push", cwd=e.project, env=e.env)
    assert "GH_TOKEN=$(" in updated(e.hook("pre", "git p origin feature"))


def test_missing_key_fails_closed(e, tmp_path):
    e.write_config(private_key_path=str(tmp_path / "nope.pem"))
    assert "doesn't exist" in denied(e.hook("pre", "git push origin feature"))


def test_key_inside_repo_is_refused(e):
    shutil.copy(e.key, e.project / "app.pem")
    e.write_config(private_key_path=str(e.project / "app.pem"))
    assert "inside the repo" in denied(e.hook("pre", "gh pr create --fill"))


def test_wrong_key_fails_closed(e, tmp_path):
    other = tmp_path / "other.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(other), "2048"], check=True, capture_output=True)
    e.write_config(private_key_path=str(other))
    assert "HTTP 401" in denied(e.hook("pre", "git push origin feature"))


def test_token_fetch_failing_at_run_time_stops_the_call(e):
    new = updated(e.hook("pre", "git push origin feature"))
    e.config_file.unlink()
    result = e.shell(new.replace("git push origin feature", "echo SHOULD-NOT-RUN"))
    assert result.returncode == 97
    assert "SHOULD-NOT-RUN" not in result.stdout


@pytest.mark.parametrize("command", [
    "unset GH_TOKEN; gh pr create --fill",
    "env -u GH_TOKEN gh pr create --fill",
    "env --unset=GH_TOKEN gh pr create --fill",
    "env -i PATH=/usr/bin gh pr create --fill",
    "sudo gh pr create --fill",
    "GH_TOKEN= gh pr create --fill",
    "GH_CONFIG_DIR=/x gh pr create --fill",
    "GH_HOST=example.com gh pr create --fill",
    "export GH_TOKEN=x; gh issue comment 3 --body hi",
    "export -n GH_TOKEN; gh pr create --fill",
    "declare +x GH_TOKEN; gh pr create --fill",
    "typeset +x GH_TOKEN; gh pr create --fill",
    'unset "$1"; gh pr create --fill',
    "env -C . -u GH_TOKEN gh pr create --fill",
    "env -vu GH_TOKEN gh pr create --fill",
    "env -uGH_TOKEN gh pr create --fill",
    "env -iv gh pr create --fill",
    "env -v -u GH_TOKEN -- gh pr create --fill",
    "env GH_TOKEN= gh pr create --fill",
    "nice env -u GH_TOKEN gh pr create --fill",
])
def test_gh_with_credential_overrides_is_refused(e, command):
    assert "another login" in denied(e.hook("pre", command))


@pytest.mark.parametrize("command", [
    "GIT_CONFIG_COUNT=0 git push origin feature",
    "export GIT_CONFIG_COUNT=0; git push origin feature",
    "unset GIT_CONFIG_COUNT; git push origin feature",
    "env -u GIT_CONFIG_COUNT git push origin feature",
    "env -i PATH=/usr/bin git push origin feature",
    "GIT_CONFIG_KEY_7=url.git@github.com:.insteadOf GIT_CONFIG_VALUE_7=https://github.com/ "
    "git push origin feature",
    "unset GH_TOKEN; git push origin feature",
    "export -n GIT_CONFIG_COUNT; git push origin feature",
    "typeset +x GIT_CONFIG_COUNT; git push origin feature",
    'env -u "$V" git push origin feature',
])
def test_push_with_git_config_env_overrides_is_refused(e, command):
    assert "credentials" in denied(e.hook("pre", command))


def test_github_extraheader_is_cleared_or_refused(e):
    git("config", "http.https://github.com/.extraheader", "AUTHORIZATION: basic human",
        cwd=e.project, env=e.env)
    new = updated(e.hook("pre", "git push origin feature")).removesuffix("git push origin feature")
    result = e.shell(new + "git config --get-urlmatch http.extraheader "
                     "https://github.com/acme/widgets.git\n")
    assert result.stdout.strip() == ""
    # A more specific one survives the reset, so the push is refused.
    git("config", "http.https://github.com/acme/widgets.git.extraheader", "X: human",
        cwd=e.project, env=e.env)
    assert "extraHeader" in denied(e.hook("pre", "git push origin feature", call_id="toolu_2"))


def test_global_insteadof_to_ssh_is_undone_for_pushes(e):
    (e.home / ".gitconfig").write_text((e.home / ".gitconfig").read_text()
                                       + '[url "git@github.com:"]\n\tinsteadOf = https://github.com/\n')
    new = updated(e.hook("pre", "git push origin feature")).removesuffix("git push origin feature")
    result = e.shell(new + "git remote get-url --push origin\n")
    assert result.stdout.strip() == "https://github.com/acme/widgets.git"


def test_another_clone_of_the_same_repo_counts(e, tmp_path):
    clone = tmp_path / "clone"
    clone.mkdir()
    git("init", "-q", "-b", "feature", cwd=clone, env=e.env)
    git("remote", "add", "origin", "git@github.com:Acme/Widgets.git", cwd=clone, env=e.env)
    new = updated(e.hook("pre", f"git -C {clone} commit --allow-empty -m x"))
    assert e.shell(new).returncode == 0
    assert e.author(clone) == f"{BOT}|{BOT}"
    assert "GH_TOKEN=$(" in updated(e.hook("pre", f"cd {clone} && git push", call_id="toolu_2"))
    assert "GH_TOKEN=$(" in updated(e.hook("pre", f"cd {clone} && gh pr create --fill",
                                           call_id="toolu_3"))


# --- merges -------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "gh pr merge 5 --squash",
    "gh -R acme/widgets pr merge 5",
    "gh api -X PUT repos/acme/widgets/pulls/5/merge",
    "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
    ".claude/hooks/gh-bot pr merge 5",
])
def test_merges_are_refused(e, command):
    assert "never merges" in denied(e.hook("pre", command))


def test_merge_in_a_file_is_refused(e):
    (e.project / "m.graphql").write_text(
        'mutation { mergePullRequest(input: {pullRequestId: "x"}) { clientMutationId } }\n')
    (e.project / "q.graphql").write_text("query { viewer { login } }\n")
    (e.project / "c.graphql").write_text("mutation { addStar(input: {}) { clientMutationId } }\n")
    assert "never merges" in denied(e.hook("pre", "gh api graphql -F query=@m.graphql"))
    assert "never merges" in denied(e.hook("pre", "gh api -X PUT repos/acme/widgets/pulls/1/x "
                                                  "--input m.graphql"))
    assert "can't read" in denied(e.hook("pre", "gh api graphql -F query=@missing.graphql"))
    assert "can't read" in denied(e.hook("pre", "gh api graphql --input -"))
    assert e.hook("pre", "gh api graphql -F query=@q.graphql") is None
    assert "GH_TOKEN=$(" in updated(e.hook("pre", "gh api graphql -F query=@c.graphql"))


@pytest.mark.parametrize("command", [
    "gh api graphql -f query='mutation { updateRef(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { createCommitOnBranch(input: {}) { commit { oid } } }'",
    "gh api -X PATCH repos/acme/widgets/git/refs/heads/main -f sha=abc",
    "gh api -X DELETE repos/acme/widgets/git/refs/heads/master",
    "gh api -X PUT repos/acme/widgets/contents/x.txt -f message=m -f content=eA==",
    "gh api -X PUT repos/acme/widgets/contents/x.txt -f message=m -f branch=main",
])
def test_api_writes_to_the_default_branch_are_refused(e, command):
    reason = denied(e.hook("pre", command))
    assert "default branch" in reason or "branch directly" in reason


def test_api_writes_to_a_feature_branch_get_the_token(e):
    command = "gh api -X PUT repos/acme/widgets/contents/x.txt -f message=m -f branch=feature"
    assert "GH_TOKEN=$(" in updated(e.hook("pre", command))
    command = "gh api -X PATCH repos/acme/widgets/git/refs/heads/feature -f sha=abc"
    assert "GH_TOKEN=$(" in updated(e.hook("pre", command))


# --- the token cache ------------------------------------------------------------


def cache_files(e):
    base = e.cache / "claude-code-starter" / "bot-identity"
    return base, sorted(base.glob("*.token.json"))


def test_token_is_cached_privately_outside_the_repo(e):
    updated(e.hook("pre", "git push origin feature"))
    updated(e.hook("pre", "gh pr create --fill", call_id="toolu_2"))
    assert e.github.mints == 1
    base, files = cache_files(e)
    assert len(files) == 1
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert not any(TOKEN in p.read_text(errors="ignore")
                   for p in e.project.rglob("*") if p.is_file() and ".git" not in p.parts)


def test_token_near_expiry_is_reminted(e):
    updated(e.hook("pre", "git push origin feature"))
    _, files = cache_files(e)
    data = json.loads(files[0].read_text())
    data["expires"] = time.time() + 120  # inside the refresh margin
    files[0].write_text(json.dumps(data))
    updated(e.hook("pre", "git push origin feature", call_id="toolu_2"))
    assert e.github.mints == 2


def test_cache_readable_by_others_is_ignored(e):
    updated(e.hook("pre", "git push origin feature"))
    _, files = cache_files(e)
    files[0].chmod(0o644)
    updated(e.hook("pre", "git push origin feature", call_id="toolu_2"))
    assert e.github.mints == 2
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600


def test_token_subcommand_uses_the_cache(e):
    hook = str(e.project / HOOK_REL)
    first = subprocess.run([sys.executable, hook, "token"], capture_output=True, text=True,
                           env=e.env, cwd=str(e.project))
    assert first.returncode == 0 and first.stdout.strip() == TOKEN
    assert TOKEN not in first.stderr
    subprocess.run([sys.executable, hook, "token"], capture_output=True, env=e.env, check=True)
    assert e.github.mints == 1


def test_credential_helper_only_answers_github_https(e):
    hook = str(e.project / HOOK_REL)

    def ask(text):
        return subprocess.run([sys.executable, hook, "credential", "get"], input=text,
                              capture_output=True, text=True,
                              env={**e.env, "GH_TOKEN": TOKEN}).stdout

    assert f"password={TOKEN}" in ask("protocol=https\nhost=github.com\n")
    assert ask("protocol=http\nhost=github.com\n") == ""
    assert ask("protocol=https\nhost=github.com.evil.example\n") == ""
    assert ask("protocol=https\nhost=gitlab.com\n") == ""


# --- gh-bot ---------------------------------------------------------------------


@pytest.fixture
def fake_gh(e, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "gh-call.json"
    script = bin_dir / "gh"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"json.dump({{'args': sys.argv[1:], 'GH_TOKEN': os.environ.get('GH_TOKEN'),\n"
        "           'GITHUB_TOKEN': os.environ.get('GITHUB_TOKEN'),\n"
        "           'GH_HOST': os.environ.get('GH_HOST')},\n"
        f"          open({str(record)!r}, 'w'))\n")
    script.chmod(0o755)
    env = {"PATH": f"{bin_dir}{os.pathsep}{e.env['PATH']}", "GITHUB_TOKEN": "human-token"}
    return record, env


def test_gh_bot_runs_gh_with_the_bot_token(e, fake_gh):
    record, env = fake_gh
    result = e.run([str(e.project / GH_BOT_REL), "pr", "create", "--title", "x y"], extra_env=env)
    assert result.returncode == 0, result.stderr
    call = json.loads(record.read_text())
    assert call == {"args": ["pr", "create", "--title", "x y"], "GH_TOKEN": TOKEN,
                    "GITHUB_TOKEN": None, "GH_HOST": "github.com"}


@pytest.mark.parametrize("args", [
    ["pr", "merge", "5"],
    ["-R", "acme/widgets", "pr", "merge", "5"],
    ["api", "-X", "PUT", "repos/acme/widgets/pulls/5/merge"],
    ["api", "-X", "PATCH", "repos/acme/widgets/git/refs/heads/main", "-f", "sha=abc"],
])
def test_gh_bot_refuses_to_merge(e, fake_gh, args):
    record, env = fake_gh
    result = e.run([str(e.project / GH_BOT_REL), *args], extra_env=env)
    assert result.returncode == 1 and "refusing" in result.stderr
    assert not record.exists()


def test_gh_bot_fails_closed(e, fake_gh):
    record, env = fake_gh
    e.github.fail = True
    result = e.run([str(e.project / GH_BOT_REL), "pr", "create"], extra_env=env)
    assert result.returncode == 1 and "gh was not run" in result.stderr
    assert not record.exists()
    e.github.fail = False
    e.config_file.unlink()
    result = e.run([str(e.project / GH_BOT_REL), "pr", "create"], extra_env=env)
    assert result.returncode == 1 and "bot-identity.local.json" in result.stderr
    assert not record.exists()


# --- wiring ---------------------------------------------------------------------


def test_settings_register_both_hooks_beside_guardrails():
    settings = json.loads((TEMPLATE_CLAUDE / "settings.json").read_text())
    pre = settings["hooks"]["PreToolUse"]
    commands = [h["command"] for entry in pre for h in entry["hooks"]]
    assert any("guardrails.py" in c for c in commands)
    assert any("bot_identity.py\" pre" in c for c in commands)
    post = [h["command"] for entry in settings["hooks"]["PostToolUse"] for h in entry["hooks"]]
    assert any("bot_identity.py\" post" in c for c in post)


def test_example_config_is_valid_and_the_real_one_is_ignored(e):
    example = json.loads((TEMPLATE_CLAUDE / "bot-identity.example.json").read_text())
    assert {"app_id", "installation_id", "private_key_path"} <= set(example)
    assert git("check-ignore", "-q", ".claude/bot-identity.local.json", cwd=e.project,
               env=e.env, check=False).returncode == 0
    assert git("check-ignore", "-q", ".claude/bot-identity.example.json", cwd=e.project,
               env=e.env, check=False).returncode == 1


def test_hooks_write_no_bytecode_into_the_repo(e):
    e.hook("pre", "git commit -m x")
    assert not (e.project / ".claude" / "hooks" / "__pycache__").exists()
