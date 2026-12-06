#!/usr/bin/env python3
"""Bot identity for Claude Code: the agent's git and GitHub writes go out
under your own GitHub App's bot, not your personal account.

It does nothing until the repo has .claude/bot-identity.local.json (see
docs/github-app-setup.md in the starter). With that file present:

- PreToolUse (Bash): finds the git and gh calls in the command, the way the
  guardrail hook parses commands. If any of them writes to this repo, it
  prepends a few lines to the command (Claude Code's "updatedInput") so the
  whole call runs as the bot:
    - commits, merges, rebases, tags: GIT_AUTHOR_*/GIT_COMMITTER_* set to the
      bot. This needs no token, so it fails open: if the bot's identity can't
      be worked out, the commit goes ahead and the PostToolUse check below
      tells the agent to fix it.
    - git push and gh writes: an installation token, read at run time from
      the cache (never written into the command), handed to gh as GH_TOKEN
      and to git through a credential helper, with SSH GitHub URLs rewritten
      to HTTPS so the push can't fall back to your SSH key. This fails
      closed: if no token can be minted, or the push would go somewhere the
      token can't cover, the call is denied with the reason.
    - gh pr merge and API merges: denied. A human merges.
- PostToolUse (Bash): if HEAD of this repo moved during the call and the new
  commit isn't by the bot, tells the agent to amend it before pushing.

Subcommands (the hooks run "pre" and "post"; gh-bot uses the others):
  bot_identity.py pre | post      the hooks; JSON on stdin
  bot_identity.py token           print an installation token (cached)
  bot_identity.py check-gh ARGS   exit 1, with a reason, if gh ARGS would merge
  bot_identity.py credential get  git credential helper (reads GH_TOKEN)
  bot_identity.py whoami          print the bot's commit name and email

The token never goes into a command, a hook output or a log; this script
prints it only from "token", whose output gh-bot and the injected command
capture into GH_TOKEN. Token minting signs a JWT with the `openssl` command
line tool (OpenSSL or LibreSSL), because the hooks use the standard library
only.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True  # no __pycache__ in the repo's .claude/hooks
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guardrails as g  # noqa: E402  (the shell parser lives there)

MIN_PYTHON = (3, 11)
CONFIG_REL = os.path.join(".claude", "bot-identity.local.json")
API_URL = "https://api.github.com"
# Tests point this at a local mock server. Leave it unset.
API_URL_ENV = "BOT_IDENTITY_API_URL"
REFRESH_MARGIN = 600  # re-mint when the cached token has under 10 minutes left
HTTP_TIMEOUT = 10
CALL_MAX_AGE = 3600
MAX_DEPTH = 8

COMMIT_MAKERS = {"commit", "merge", "rebase", "cherry-pick", "revert", "am",
                 "pull", "tag", "notes", "stash", "commit-tree"}
GIT_READS = g.GIT_BUILTINS | {"show-branch", "ls-remote", "help", "version",
                              "check-ref-format", "interpret-trailers", "var"}
GH_LOCAL = {"auth", "alias", "config", "completion", "help", "version",
            "browse", "search", "status", "extension"}
GH_READ_ACTIONS = {"view", "list", "ls", "status", "diff", "checks", "watch",
                   "download", "checkout", "clone", "verify", "help"}
# Merges, and GraphQL mutations that write straight to a branch.
MERGE_RE = re.compile(r"pulls/[^/\s]+/merge\b|/merges\b|mergePullRequest|"
                      r"enablePullRequestAutoMerge|mergeBranch|updateRefs?\b|"
                      r"createCommitOnBranch")
# git config keys that decide which credentials a push uses.
CRED_CONFIG_RE = re.compile(r"^(url\..+|credential(\..+)?\.\w+|http(\..+)?\.\w+|"
                            r"core\.sshcommand|core\.askpass|remote\..+\.(push)?url|"
                            r"include(if\..+)?\.path)$", re.IGNORECASE)
CRED_ENV = {"GIT_SSH", "GIT_SSH_COMMAND", "GIT_ASKPASS", "SSH_ASKPASS",
            "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
            "GIT_CONFIG", "GH_HOST", "GH_ENTERPRISE_TOKEN", "GITHUB_TOKEN",
            "GH_TOKEN", "GH_CONFIG_DIR"}
GIT_CONFIG_ENV_RE = re.compile(r"^GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)$")
GH_CRED_ENV = {"GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_CONFIG_DIR",
               "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
GIT_LOCATION_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"}
ENV_CLEARED = "*"  # stands for env -i, sudo and friends: the whole environment
SSH_GITHUB = ("git@github.com:", "ssh://git@github.com/", "ssh://github.com/",
              "git+ssh://git@github.com/", "ssh+git://git@github.com/",
              "git://github.com/")


class ConfigError(Exception):
    """bot-identity.local.json exists but can't be used."""


class MintError(Exception):
    """No installation token. The message never contains a secret."""


# ---------------------------------------------------------------------------
# Where things are
# ---------------------------------------------------------------------------


def hooks_project():
    """The repo this copy of the script was installed into."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def run_git(args, cwd, env=None):
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                             timeout=g.GIT_TIMEOUT, check=False,
                             env={**(env or os.environ), "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def common_dir(path):
    """The repo's shared .git folder (the same for all its worktrees), or None."""
    if not path or not os.path.isdir(path):
        return None
    out = run_git(["rev-parse", "--git-common-dir"], path)
    return os.path.realpath(os.path.join(path, out)) if out else None


def toplevel(path):
    if not path or not os.path.isdir(path):
        return None
    out = run_git(["rev-parse", "--show-toplevel"], path)
    return os.path.realpath(out) if out else None


def config_path(project):
    """The config file for this project: in the project folder, or, for a
    linked worktree (where the gitignored file isn't checked out), in the
    main worktree. None when there's none, which turns the hooks off."""
    first = os.path.join(project, CONFIG_REL)
    if os.path.lexists(first):
        return first
    common = common_dir(project)
    if common and os.path.basename(common) == ".git":
        main = os.path.join(os.path.dirname(common), CONFIG_REL)
        if os.path.lexists(main):
            return main
    return None


def api_url():
    return (os.environ.get(API_URL_ENV) or API_URL).rstrip("/")


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "claude-code-starter", "bot-identity")


def secure_dir(path):
    """Create path as a private folder (0700) and return it, or None if it
    exists but isn't ours or can't be made private."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
        if not os.path.isdir(path) or os.path.islink(path) or st.st_uid != os.getuid():
            return None
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
        return path
    except OSError:
        return None


def read_private(path):
    """A file's JSON, if it's a regular file we own that nobody else can
    read; otherwise None."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None
        with os.fdopen(fd, encoding="utf-8") as f:
            fd = None
            return json.load(f)
    except (OSError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)


def write_private(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _id(value, name, rel):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip():
        raise ConfigError(f'{rel}: "{name}" must be a number or a non-empty string')
    return str(value).strip()


def load_config(path, project):
    rel = os.path.relpath(path, project) if path.startswith(project) else path
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError(f"{rel} could not be read as JSON ({type(e).__name__})") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{rel} must be a JSON object")
    known = {"app_id", "installation_id", "private_key_path", "bot_login", "bot_user_id"}
    extra = sorted(k for k in data if k not in known and not k.startswith("_"))
    if extra:
        raise ConfigError(f'{rel} has unknown keys: {", ".join(extra)}')
    for key in ("app_id", "installation_id", "private_key_path"):
        if key not in data:
            raise ConfigError(f'{rel} has no "{key}"')
    cfg = {
        "app_id": _id(data["app_id"], "app_id", rel),
        "installation_id": _id(data["installation_id"], "installation_id", rel),
    }
    if not cfg["installation_id"].isdigit():
        raise ConfigError(f'{rel}: "installation_id" must be a number')
    key = data["private_key_path"]
    if not isinstance(key, str) or not key.strip():
        raise ConfigError(f'{rel}: "private_key_path" must be a path')
    key = os.path.expanduser(os.path.expandvars(key.strip()))
    if not os.path.isabs(key):
        raise ConfigError(f'{rel}: "private_key_path" must be absolute (or start with ~/)')
    cfg["private_key_path"] = key
    has_login, has_id = "bot_login" in data, "bot_user_id" in data
    if has_login != has_id:
        raise ConfigError(f'{rel}: give both "bot_login" and "bot_user_id", or neither')
    if has_login:
        login = data["bot_login"]
        if not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9-]+\[bot\]", login):
            raise ConfigError(f'{rel}: "bot_login" must look like "your-app[bot]"')
        uid = _id(data["bot_user_id"], "bot_user_id", rel)
        if not uid.isdigit():
            raise ConfigError(f'{rel}: "bot_user_id" must be a number')
        cfg["bot_login"], cfg["bot_user_id"] = login, uid
    return cfg


def key_inside_repo(cfg, project):
    key = os.path.realpath(cfg["private_key_path"])
    roots = {os.path.realpath(project)}
    common = common_dir(project)
    if common and os.path.basename(common) == ".git":
        roots.add(os.path.dirname(common))
    return any(g.within(key, r) for r in roots)


# ---------------------------------------------------------------------------
# Tokens and identity
# ---------------------------------------------------------------------------


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(cfg):
    key = cfg["private_key_path"]
    if not os.path.isfile(key):
        raise MintError(f"the private key file {key} doesn't exist")
    now = int(time.time())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {"iat": now - 60, "exp": now + 540,
              "iss": int(cfg["app_id"]) if cfg["app_id"].isdigit() else cfg["app_id"]}
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode()
    try:
        out = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key],
                             input=signing_input, capture_output=True, timeout=10, check=False)
    except FileNotFoundError:
        raise MintError("the openssl command isn't installed (it signs the App's JWT)") from None
    except (OSError, subprocess.SubprocessError) as e:
        raise MintError(f"openssl failed to run ({type(e).__name__})") from None
    if out.returncode != 0 or not out.stdout:
        first = out.stderr.decode(errors="replace").strip().splitlines()[:1]
        raise MintError(f"openssl couldn't sign with the key at {key}"
                        + (f" ({first[0][:200]})" if first else ""))
    return f"{header}.{payload}.{_b64(out.stdout)}"


def api(method, path, bearer):
    req = urllib.request.Request(
        api_url() + path, method=method, data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {bearer}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "claude-code-starter-bot-identity"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            message = str(json.load(e).get("message", ""))[:200]
        except (ValueError, AttributeError, OSError):
            message = ""
        raise MintError(f"GitHub answered {method} {path} with HTTP {e.code}"
                        + (f" ({message})" if message else "")) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", None) or type(e).__name__
        raise MintError(f"couldn't reach GitHub for {method} {path} ({reason})") from None


def cache_file(cfg, kind):
    key = f"{api_url()}\n{cfg['app_id']}\n{cfg['installation_id']}"
    name = hashlib.sha256(key.encode()).hexdigest()[:24]
    return os.path.join(cache_dir(), f"{name}.{kind}.json")


def parse_expiry(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def token(cfg):
    """A valid installation token, from the cache or freshly minted.
    Raises MintError, whose message never contains the token."""
    path = cache_file(cfg, "token")
    cached = read_private(path)
    if isinstance(cached, dict) and isinstance(cached.get("token"), str) \
            and isinstance(cached.get("expires"), (int, float)) \
            and cached["expires"] - time.time() > REFRESH_MARGIN:
        return cached["token"]
    body = api("POST", f"/app/installations/{cfg['installation_id']}/access_tokens", app_jwt(cfg))
    tok = body.get("token") if isinstance(body, dict) else None
    if not isinstance(tok, str) or not tok:
        raise MintError("GitHub's answer had no token in it")
    try:
        expires = parse_expiry(body["expires_at"])
    except (KeyError, TypeError, ValueError):
        expires = time.time() + 3000
    if secure_dir(cache_dir()):
        write_private(path, {"token": tok, "expires": expires})
    return tok


def identity(cfg):
    """(name, email) for commits: from the config, from the cache, or worked
    out from the App's slug and the bot user's ID."""
    if "bot_login" in cfg:
        login, uid = cfg["bot_login"], cfg["bot_user_id"]
    else:
        path = cache_file(cfg, "identity")
        cached = read_private(path)
        if isinstance(cached, dict) and isinstance(cached.get("login"), str) \
                and str(cached.get("id", "")).isdigit():
            login, uid = cached["login"], str(cached["id"])
        else:
            app = api("GET", "/app", app_jwt(cfg))
            slug = app.get("slug") if isinstance(app, dict) else None
            if not isinstance(slug, str) or not slug:
                raise MintError("GitHub's answer for the App had no slug")
            login = f"{slug}[bot]"
            user = api("GET", "/users/" + urllib.parse.quote(login), token(cfg))
            uid = str(user.get("id", "")) if isinstance(user, dict) else ""
            if not uid.isdigit():
                raise MintError(f"GitHub's answer for {login} had no user ID")
            if secure_dir(cache_dir()):
                write_private(path, {"login": login, "id": int(uid)})
    return login, f"{uid}+{login}@users.noreply.github.com"


# ---------------------------------------------------------------------------
# Finding git and gh calls in a command
# ---------------------------------------------------------------------------


class Op:
    """One git or gh call that writes. kind: commit, push, gh, merge,
    opaque (something that might write, that the hook can't see into) or
    refuse (denied outright, with detail as the reason)."""

    def __init__(self, kind, where, detail, slug=None):
        self.kind = kind
        self.where = where  # a folder, or None if unknown
        self.slug = slug  # owner/repo for gh -R and API paths
        self.detail = detail


class Scan:
    def __init__(self, project, cwd, env):
        variables = dict(env)
        variables.setdefault("HOME", os.path.expanduser("~"))
        self.ctx = g.Context([], project, cwd, variables)
        self.ctx.vars["PWD"] = cwd
        self.ops = []
        self.unset = set()  # variables the command unsets, anywhere in it

    def add(self, kind, where, detail, slug=None):
        self.ops.append(Op(kind, where, detail, slug))


def scan_script(text, ctx, scan, depth):
    if depth > MAX_DEPTH:
        scan.add("opaque", ctx.cwd, "commands nested too deeply to follow")
        return
    try:
        pipelines = g.parse(text)
    except g.ParseError as e:
        if re.search(r"\b(git|gh)\b", text):
            scan.add("refuse", ctx.cwd, f"the command could not be parsed ({e}), so the "
                     "bot identity hook can't tell what its git or gh calls do")
        return
    for pipeline in pipelines:
        for cmd in pipeline:
            scan_command(cmd, ctx, scan, depth)


def assigned_values(cmd, ctx):
    out = {}
    for name, w in cmd.assigns:
        r = g.resolve(w, ctx.vars)
        out[name] = None if r.unknown else r.text
    return out


ENV_OPTS_WITH_VALUE = {"-C", "--chdir", "-P", "-a", "--argv0"}


def note_unsets(resolved, scan):
    """Record what env -u, env -i, sudo and doas take out of the environment
    of the command they run (the bot's GH_TOKEN and git config among it).
    A name the hook can't resolve counts as clearing everything.

    Returns, for an env command, the index of the word where the command it
    runs starts (env's own option parsing, which the guardrails' unwrapping
    doesn't fully follow), or None."""
    texts = [r.text for r in resolved]

    def drop(k):
        scan.unset.add(ENV_CLEARED if resolved[k].unknown else texts[k])

    def drop_name(k, name):
        scan.unset.add(ENV_CLEARED if resolved[k].unknown else name)

    for i, t in enumerate(texts):
        name = g.name_of(t)
        if name in ("sudo", "doas"):
            scan.unset.add(ENV_CLEARED)
        elif name == "env":
            k = i + 1
            while k < len(texts):
                w = texts[k]
                if w in ("-u", "--unset") and k + 1 < len(texts):
                    drop(k + 1)
                    k += 2
                    continue
                if w in ENV_OPTS_WITH_VALUE:
                    k += 2
                    continue
                if w.startswith("--unset="):
                    drop_name(k, w.split("=", 1)[1])
                elif w in ("--ignore-environment", "-"):
                    scan.unset.add(ENV_CLEARED)
                elif w.startswith("-") and not w.startswith("--") and w[1:2] not in ("C", "P", "a"):
                    # A cluster of short options, such as -iu NAME or -uNAME.
                    # (-Cdir, -Ppath and -aname carry a value instead.)
                    flags = w[1:]
                    if "u" in flags:
                        rest = flags[flags.index("u") + 1:]
                        if rest:
                            drop_name(k, rest)
                        elif k + 1 < len(texts):
                            drop(k + 1)
                            k += 1
                    if "i" in flags.split("u", 1)[0]:
                        scan.unset.add(ENV_CLEARED)
                elif not (w.startswith("-") or g.ASSIGN_RE.match(w)):
                    break
                k += 1
            return k
        elif not g.ASSIGN_RE.match(t) and name not in g.WRAPPERS:
            return None
    return None


def changed_env(names, scan, patterns):
    """The first variable among names, or that the command unsets, that
    matches: a set of names or a regex."""
    for n in sorted(set(names) | scan.unset):
        if n == ENV_CLEARED:
            return "a cleared environment (env -i, sudo)"
        if (isinstance(patterns, set) and n in patterns) or \
                (not isinstance(patterns, set) and patterns.match(n)):
            return n
    return None


def scan_command(cmd, ctx, scan, depth):
    for body in g.command_subs(cmd):
        scan_script(body, ctx.child(), scan, depth + 1)
    if not cmd.words:
        for name, value in assigned_values(cmd, ctx).items():
            ctx.assigned.add(name)
            if value is None:
                ctx.vars.pop(name, None)
            else:
                ctx.vars[name] = value
        return
    texts = [g.resolve(w, ctx.vars).text for w in cmd.words]
    start = note_unsets([g.resolve(w, ctx.vars) for w in cmd.words], scan)
    if start is not None and any(
            t in ("-S", "--split-string") or t.startswith(("-S", "--split-string="))
            for t in texts[1:start]):
        if re.search(r"\b(git|gh)\b", " ".join(texts)):
            scan.add("opaque", ctx.cwd, "env -S")
        return
    if start is not None:
        # Run what env runs, with env's VAR=value words as assignments.
        inner = g.Command()
        inner.assigns = list(cmd.assigns)
        inner.redirs = cmd.redirs
        for w, t in zip(cmd.words[:start], texts[:start]):
            m = g.ASSIGN_RE.match(t)
            if m and not t.startswith("-"):
                value = g.Word()
                value.add("q", t[m.end():])
                inner.assigns.append((m.group(1), value))
        inner.words = cmd.words[start:]
        if inner.words:
            scan_command(inner, ctx, scan, depth)
        return
    try:
        eff = g.effective(cmd, ctx, depth)
    except g.Blocked as e:
        if re.search(r"\b(git|gh)\b", " ".join(texts)):
            scan.add("opaque", ctx.cwd, e.detail)
        return
    if eff is None:
        return
    name, args, _, env_names = eff
    env_values = assigned_values(cmd, ctx)
    words = [a.text for a in args]
    if name == "unset":
        for a in args:
            if a.unknown:
                scan.unset.add(ENV_CLEARED)
            elif not a.text.startswith("-"):
                scan.unset.add(a.text)
    elif name in ("export", "declare", "local", "readonly", "typeset"):
        # export -n NAME and declare/typeset +x NAME keep the variable but
        # stop passing it to commands: as good as unset for git and gh.
        flags = [a.text for a in args if a.text[:1] in ("-", "+")]
        unexports = (name == "export" and any(f.startswith("-") and "n" in f for f in flags)) \
            or (name in ("declare", "typeset", "local") and any(f.startswith("+") and "x" in f
                                                                   for f in flags))
        if unexports:
            for a in args:
                if a.unknown:
                    scan.unset.add(ENV_CLEARED)
                elif a.text[:1] not in ("-", "+"):
                    scan.unset.add(a.text.split("=", 1)[0])
        for a in args:
            m = g.ASSIGN_RE.match(a.text)
            if m:
                ctx.assigned.add(m.group(1))
                if a.unknown:
                    ctx.vars.pop(m.group(1), None)
                else:
                    ctx.vars[m.group(1)] = a.text[m.end():]
    elif name == "cd":
        targets = [a for a in args if not a.text.startswith("-")]
        if not targets:
            ctx.cwd = ctx.vars.get("HOME")
        elif targets[0].unknown or (ctx.cwd is None and not os.path.isabs(targets[0].text)):
            ctx.cwd = None
        else:
            ctx.cwd = os.path.normpath(ctx.abspath(targets[0].text))
    elif name in g.SHELLS:
        for i, t in enumerate(words):
            if t.startswith("-") and not t.startswith("--") and "c" in t[1:]:
                if i + 1 < len(args):
                    scan_script(args[i + 1].text, ctx.child(), scan, depth + 1)
                return
            if not t.startswith(("-", "+")):
                break
        for r in cmd.redirs:
            if r.op in ("<<", "<<-") and r.body is not None:
                scan_script(r.body, ctx.child(), scan, depth + 1)
            elif r.op == "<<<":
                scan_script(g.resolve(r.target, ctx.vars).text, ctx.child(), scan, depth + 1)
    elif name == "eval":
        scan_script(" ".join(words), ctx.child(), scan, depth + 1)
    elif name == "git":
        scan_git(args, env_names, env_values, ctx, scan, depth)
    elif name in ("gh", "gh-bot"):
        scan_gh(name, args, env_values, ctx, scan, depth)


def scan_git(args, env_names, env_values, ctx, scan, depth, alias_depth=0):
    cwd = ctx.cwd
    located = False  # --git-dir, --work-tree or GIT_DIR in play
    cred_config = []  # -c keys that change push credentials
    i = 0
    while i < len(args):
        t = args[i].text
        if t in g.GIT_OPTS_WITH_VALUE and i + 1 < len(args):
            value = args[i + 1]
            if t == "-C":
                if value.unknown or (cwd is None and not os.path.isabs(value.text)):
                    cwd = None
                else:
                    cwd = os.path.normpath(os.path.join(cwd or "/", value.text))
            elif t in ("--git-dir", "--work-tree"):
                located = True
            elif t in ("-c", "--config-env"):
                key = value.text.split("=", 1)[0]
                if value.unknown or CRED_CONFIG_RE.match(key):
                    cred_config.append(value.text)
            i += 2
        elif t.startswith(("--git-dir=", "--work-tree=")):
            located = True
            i += 1
        elif t.startswith("--config-env="):
            if CRED_CONFIG_RE.match(t.split("=", 2)[1]):
                cred_config.append(t)
            i += 1
        elif t.startswith("-"):
            i += 1
        else:
            break
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    names = set(env_names) | ctx.assigned
    located = located or bool(names & GIT_LOCATION_ENV)

    if sub.unknown:
        kind = "opaque"
    elif sub.text == "push":
        kind = "push"
    elif sub.text in COMMIT_MAKERS:
        kind = "commit"
    elif sub.text == "submodule" and any(a.text == "foreach" for a in rest):
        kind = "opaque"
    elif sub.text in GIT_READS:
        return
    else:
        expansion = None
        if alias_depth < 5 and cwd and os.path.isdir(cwd):
            expansion = run_git(["config", "--get", f"alias.{sub.text}"], cwd)
        if expansion is None:
            kind = "opaque"  # an external git-* command, such as git lfs
        elif expansion.startswith("!"):
            sub_ctx = ctx.child()
            sub_ctx.cwd = cwd
            scan_script(expansion[1:] + " " + " ".join(g.shell_quote(a.text) for a in rest),
                        sub_ctx, scan, depth + 1)
            return
        else:
            try:
                parts = g.split_simple(expansion)
            except g.ParseError:
                parts = None
            if parts is None:
                scan.add("opaque", cwd, f"git alias {sub.text}")
                return
            scan_git(args[:i] + [g.Resolved(p) for p in parts] + rest, env_names,
                     env_values, ctx, scan, depth, alias_depth + 1)
            return

    detail = f"git {sub.text}"
    if located:
        scan.add("refuse", cwd, f"`{detail}` with --git-dir, --work-tree or GIT_DIR. "
                 "The bot identity hook only follows the repo you're in: cd into it "
                 "(or use git -C <folder>) instead")
        return
    if kind in ("push", "opaque"):
        names = set(env_names) | ctx.assigned
        cred_env = changed_env(names, scan, CRED_ENV) or changed_env(names, scan, GIT_CONFIG_ENV_RE)
        if cred_config or cred_env:
            what = cred_config[0] if cred_config else cred_env
            scan.add("refuse", cwd, f"`{detail}` sets {what}, which changes the credentials "
                     "a push uses, so the bot identity can't vouch for it. Drop it and push again")
            return
    op = Op(kind, cwd, detail)
    if kind == "push":
        op.remote = push_remote(rest)
    scan.ops.append(op)


def push_remote(rest):
    """The remote a git push names: a Resolved, or None for the default."""
    k = 0
    while k < len(rest):
        t = rest[k].text
        if t == "--":
            return rest[k + 1] if k + 1 < len(rest) else None
        if t.startswith("--repo="):
            return g.Resolved(t.split("=", 1)[1], rest[k].unknown)
        if t == "--repo" and k + 1 < len(rest):
            return rest[k + 1]
        if t in ("--receive-pack", "--exec", "--push-option") or (
                t.startswith("-") and not t.startswith("--") and t.endswith("o")):
            k += 2
            continue
        if not t.startswith("-"):
            return rest[k]
        k += 1
    return None


def scan_gh(name, args, env_values, ctx, scan, depth, alias_depth=0):
    words = [a.text for a in args]
    slug = None
    for j, w in enumerate(words):
        if w in ("-R", "--repo") and j + 1 < len(words):
            slug = words[j + 1]
        elif w.startswith("--repo="):
            slug = w.split("=", 1)[1]
    if slug is None and "GH_REPO" in env_values:
        slug = env_values["GH_REPO"] or "?"
    elif slug is None and "GH_REPO" in ctx.vars and "GH_REPO" in ctx.assigned:
        slug = ctx.vars["GH_REPO"]
    seq = g.gh_positional(words, 2)
    problem = merge_problem(words, ctx.cwd or ctx.project)
    if problem:
        kind = "merge" if problem.startswith("`") else "refuse"
        scan.add(kind, ctx.cwd, problem)
        return
    if name == "gh-bot":
        return  # gh-bot brings its own token and its own merge check
    if not seq or seq[0] in GH_LOCAL:
        return
    cred_env = changed_env(set(env_values) | ctx.assigned, scan, GH_CRED_ENV)
    if cred_env:
        scan.add("refuse", ctx.cwd, f"`gh {' '.join(seq)}` with {cred_env} changed, which "
                 "would make gh use another login than the bot's. Drop it and run gh again")
        return
    if any(a.unknown and not a.text.startswith("-") for a in args[:3]):
        scan.add("gh", ctx.cwd, "gh " + " ".join(words[:2]), slug)
        return
    if seq[0] == "api":
        contents = api_file_contents(words, ctx.cwd or ctx.project) or []
        if not api_writes(words, contents):
            return
        path = api_path(words)
        m = re.match(r"/?repos/([^/]+)/([^/?#]+)", path)
        if m:
            slug = f"{m.group(1)}/{m.group(2)}"
        problem = default_branch_write(words, path, ctx.project)
        if problem:
            scan.add("merge", ctx.cwd, problem)
            return
        scan.add("gh", ctx.cwd, f"gh api {path}".strip(), slug)
        return
    if seq[0] in g.GH_BUILTINS:
        action = seq[1] if len(seq) > 1 else None
        if action is None or action in GH_READ_ACTIONS:
            return
        scan.add("gh", ctx.cwd, f"gh {seq[0]} {action}", slug)
        return
    expansion = None
    if alias_depth < 5:
        cwd = ctx.cwd if ctx.cwd and os.path.isdir(ctx.cwd) else ctx.project
        expansion = g.gh_aliases(cwd).get(seq[0])
    if expansion and expansion.startswith("!"):
        scan_script(expansion[1:], ctx.child(), scan, depth + 1)
    elif expansion:
        try:
            parts = g.split_simple(expansion)
        except g.ParseError:
            scan.add("gh", ctx.cwd, f"gh {seq[0]}", slug)
            return
        k = words.index(seq[0])
        scan_gh(name, args[:k] + [g.Resolved(p) for p in parts] + args[k + 1:],
                env_values, ctx, scan, depth, alias_depth + 1)
    else:
        scan.add("gh", ctx.cwd, f"gh {seq[0]}", slug)  # an extension: assume it writes


def api_path(words):
    rest = words[words.index("api") + 1:] if "api" in words else []
    skip = False
    for w in rest:
        if skip:
            skip = False
        elif w in ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input",
                   "-H", "--header", "-q", "--jq", "-t", "--template", "--hostname",
                   "--cache", "-p", "--preview"):
            skip = True
        elif not w.startswith("-"):
            return w
    return ""


def api_file_contents(words, cwd):
    """The files a gh api call sends (--input FILE, -F key=@FILE), read; or
    None if one can't be read (stdin, missing, unreadable)."""
    files = []
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        if t == "--input" and nxt is not None:
            files.append(nxt)
        elif t.startswith("--input="):
            files.append(t.split("=", 1)[1])
        elif t in ("-F", "--field") and nxt is not None and re.match(r"^[^=]+=@", nxt):
            files.append(nxt.split("=@", 1)[1])
        elif t.startswith("--field=") and "=@" in t[8:]:
            files.append(t[8:].split("=@", 1)[1])
    out = []
    for f in files:
        if f == "-":
            return None
        try:
            with open(os.path.join(cwd, os.path.expanduser(f)), encoding="utf-8",
                      errors="replace") as fh:
                out.append(fh.read(1 << 20))
        except OSError:
            return None
    return out


def merge_problem(words, cwd):
    """A reason to refuse a gh (or gh-bot) call that would merge, or None.
    Reasons starting with a backtick are merges; others are files the check
    couldn't read."""
    seq = g.gh_positional(words, 2)
    if seq == ["pr", "merge"]:
        return "`gh pr merge` would merge a pull request"
    if seq[:1] != ["api"]:
        return None
    if any(MERGE_RE.search(w) for w in words):
        return "`gh api` call would merge, or write to a branch directly"
    contents = api_file_contents(words, cwd)
    if contents is None:
        return ("the gh api call sends a file or stdin that the hook can't read to check "
                "for a merge. Pass the query or fields inline")
    if any(MERGE_RE.search(c) for c in contents):
        return "`gh api` call sends a file that would merge, or write to a branch directly"
    return None


def default_branches(project):
    out = run_git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], project)
    if out and out.startswith("origin/"):
        return {out[len("origin/"):]}
    return {"main", "master"}


def field_value(words, key):
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if t in ("-f", "-F", "--field", "--raw-field") and nxt.startswith(key + "="):
            return nxt.split("=", 1)[1]
        for opt in ("--field=", "--raw-field="):
            if t.startswith(opt + key + "="):
                return t.split("=", 2)[2]
    return None


def default_branch_write(words, path, project):
    """A reason to refuse a gh api write straight to the default branch:
    moving its ref, or a contents API write to it."""
    method = api_method(words)
    m = re.match(r"/?repos/[^/]+/[^/]+/(.*)$", path)
    if not m or method in ("GET", "HEAD"):
        return None
    rest = m.group(1).split("?", 1)[0]
    defaults = default_branches(project)
    ref = re.match(r"git/refs/heads/(.+)$", rest)
    if ref and ref.group(1) in defaults:
        return (f"`gh api -X {method} {path}` would move the default branch directly; "
                "changes reach it through pull requests")
    if rest.startswith("contents/") and method in ("PUT", "DELETE"):
        branch = field_value(words, "branch")
        if branch is None or branch in defaults:
            return (f"`gh api -X {method} {path}` would commit to the default branch "
                    "directly; pass -f branch=<feature-branch> and open a pull request")
    return None


def api_method(words):
    method = None
    fields = False
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if t in ("-X", "--method"):
            method = nxt.upper()
        elif t.startswith("--method="):
            method = t.split("=", 1)[1].upper()
        elif t.startswith("-X") and len(t) > 2:
            method = t[2:].upper()
        elif t in ("-f", "-F", "--field", "--raw-field", "--input") or \
                t.startswith(("--field=", "--raw-field=", "--input=")):
            fields = True
    return method or ("POST" if fields else "GET")


def api_writes(words, contents=()):
    """Whether a gh api call sends anything but a GET, or a GraphQL mutation."""
    method = None
    fields = False
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if t in ("-X", "--method"):
            method = nxt.upper()
        elif t.startswith("--method="):
            method = t.split("=", 1)[1].upper()
        elif t.startswith("-X") and len(t) > 2:
            method = t[2:].upper()
        elif t in ("-f", "-F", "--field", "--raw-field", "--input") or \
                t.startswith(("--field=", "--raw-field=", "--input=")):
            fields = True
    if api_path(words) == "graphql":
        return any(re.search(r"\bmutation\b", w, re.IGNORECASE) for w in [*words, *contents])
    if method is None:
        method = "POST" if fields else "GET"
    return method not in ("GET", "HEAD")


# ---------------------------------------------------------------------------
# Scope: which calls are this repo's
# ---------------------------------------------------------------------------


def github_slugs(path):
    slugs = set()
    out = run_git(["remote", "-v"], path) or ""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", parts[1])
            if m:
                slugs.add(f"{m.group(1)}/{m.group(2)}".lower())
    return slugs


def in_project(op, project_common, project_slugs):
    """True, False, or None when the hook can't tell (treated as this repo's,
    so it gets the bot identity)."""
    if op.slug:
        if op.slug == "?" or not project_slugs:
            return None
        slug = re.sub(r"^(https?://)?github\.com/", "", op.slug.lower())
        return slug.removesuffix(".git").strip("/") in project_slugs
    if op.where is None or not os.path.isdir(op.where):
        return None
    common = common_dir(op.where)
    if common is None:
        return None
    if common == project_common:
        return True
    # Another clone of the same GitHub repo is this repo too.
    return bool(project_slugs and github_slugs(op.where) & project_slugs)


# ---------------------------------------------------------------------------
# Push targets
# ---------------------------------------------------------------------------


def push_urls(op, env):
    """The URLs a push would go to, with the bot's URL rewrites applied, or
    an error string."""
    cwd = op.where
    if cwd is None or not os.path.isdir(cwd):
        return "the hook can't tell which folder the push runs in. Run it from the repo, in a separate command"
    remote = op.remote
    if remote is not None and remote.unknown:
        return "the push names its remote with a variable. Name the remote explicitly"
    if remote is None:
        branch = run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd) or ""
        name = None
        if branch:
            name = run_git(["config", "--get", f"branch.{branch}.pushRemote"], cwd)
        name = name or run_git(["config", "--get", "remote.pushDefault"], cwd)
        if not name and branch:
            name = run_git(["config", "--get", f"branch.{branch}.remote"], cwd)
        remote = g.Resolved(name or "origin")
    text = remote.text
    if "/" in text or ":" in text or text.startswith("."):
        out = run_git(["ls-remote", "--get-url", text], cwd, env)
        return [out] if out else [text]
    out = run_git(["remote", "get-url", "--push", "--all", text], cwd, env)
    if out is None:
        return []  # no such remote: git push will fail by itself
    return out.splitlines()


def push_url_problem(url):
    if url.startswith("https://github.com/"):
        return None
    if url.startswith("file://") or url.startswith("/") or url.startswith("."):
        return None  # a local repo: nothing goes over the network
    return (f"`{url}`, even after the bot's rewrites to https://github.com/, so the push "
            "would use the user's own credentials (an SSH host alias, another host, "
            "credentials in the URL, or a url.*.insteadOf that the rewrite can't undo). "
            "Point the remote at https://github.com/ or git@github.com:, or ask the user to push")


# ---------------------------------------------------------------------------
# The prefix that makes a call run as the bot
# ---------------------------------------------------------------------------


def git_config_env(entries):
    env = {"GIT_CONFIG_COUNT": str(len(entries))}
    for n, (key, value) in enumerate(entries):
        env[f"GIT_CONFIG_KEY_{n}"] = key
        env[f"GIT_CONFIG_VALUE_{n}"] = value
    return env


def self_command(*args):
    return " ".join(shlex.quote(a) for a in (sys.executable, os.path.realpath(__file__), *args))


def config_entries(with_token):
    entries = [("commit.gpgsign", "false"), ("tag.gpgsign", "false")]
    if with_token:
        entries += [
            ("credential.helper", ""),  # drop your own helpers for this call
            ("credential.helper", "!" + self_command("credential")),
            ("http.extraHeader", ""),
            ("http.https://github.com/.extraHeader", ""),
        ]
        entries += [("url.https://github.com/.insteadOf", u) for u in SSH_GITHUB]
        # pushInsteadOf wins over insteadOf for pushes, so a global
        # url.git@github.com:.insteadOf=https://github.com/ can't send the
        # push back to SSH.
        entries += [("url.https://github.com/.pushInsteadOf", u)
                    for u in ("https://github.com/",) + SSH_GITHUB]
    return entries


def build_prefix(name, email, with_token):
    lines = ["# Bot identity: added by .claude/hooks/bot_identity.py"]
    if name:
        lines.append("export " + " ".join(f"{k}={shlex.quote(v)}" for k, v in (
            ("GIT_AUTHOR_NAME", name), ("GIT_AUTHOR_EMAIL", email),
            ("GIT_COMMITTER_NAME", name), ("GIT_COMMITTER_EMAIL", email))))
    if with_token:
        lines.append(f"GH_TOKEN=$({self_command('token')}) || "
                     "{ echo 'Bot identity: no installation token, so nothing was run' >&2; exit 97; }")
        lines.append("unset GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN")
        lines.append("export GH_TOKEN GH_HOST=github.com GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never")
    env = git_config_env(config_entries(with_token))
    lines.append("export " + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": "Bot identity: " + reason}}


def call_file(call_id):
    return os.path.join(cache_dir(), "calls", re.sub(r"[^\w-]", "_", call_id)[:100] + ".json")


def head(path):
    return run_git(["rev-parse", "--verify", "--quiet", "HEAD"], path) or ""


def record_call(call_id, dirs):
    if not call_id:
        return
    base = secure_dir(os.path.join(cache_dir(), "calls"))
    if not base or not secure_dir(cache_dir()):
        return
    heads = {}
    for d in dirs:
        top = toplevel(d)
        if top:
            heads[top] = head(top)
    write_private(call_file(call_id), {"start": time.time(), "heads": heads})
    try:
        cutoff = time.time() - CALL_MAX_AGE
        for entry in os.scandir(base):
            if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                os.unlink(entry.path)
    except OSError:
        pass


def pre_hook(payload, env):
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command")
    if payload.get("tool_name") != "Bash" or not isinstance(command, str):
        return None
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    project = os.path.realpath(env.get("CLAUDE_PROJECT_DIR") or hooks_project())
    path = config_path(project)
    if path is None:
        return None  # no config: bot identity is off for this repo
    cwd = os.path.realpath(cwd or project)
    call_id = payload.get("tool_use_id") if isinstance(payload.get("tool_use_id"), str) else ""
    project_common = common_dir(project)

    scan = Scan(project, cwd, env)
    if re.search(r"git|gh", command):
        scan_script(command, scan.ctx, scan, 0)
    project_slugs = github_slugs(project) if scan.ops else set()
    ours, others = [], []
    for op in scan.ops:
        (others if in_project(op, project_common, project_slugs) is False else ours).append(op)

    dirs = {op.where for op in ours if op.where and os.path.isdir(op.where)}
    if common_dir(cwd) == project_common:
        dirs.add(cwd)
    record_call(call_id, sorted(dirs))
    for op in scan.ops:
        if op.kind == "merge":
            return deny(f"refused: {op.detail}. The agent never merges; a human does. "
                        "Say the PR is ready and stop.")
    if not ours:
        return None
    for op in ours:
        if op.kind == "refuse":
            return deny(op.detail + ".")
    if others:
        names = sorted({o.detail for o in others})
        return deny("this call writes both to this repo and to another one "
                    f"({', '.join(names)}). The bot identity covers this repo only, "
                    "so run each repo's commands in a separate call.")

    try:
        cfg = load_config(path, project)
    except ConfigError as e:
        return deny(f"{e}. Fix it (see docs/github-app-setup.md in claude-code-starter), "
                    "or ask the user to; until then, git writes and gh writes are refused.")
    needs_token = any(op.kind in ("push", "gh", "opaque") for op in ours)
    pushes = [op for op in ours if op.kind in ("push", "opaque")]

    name = email = None
    identity_error = None
    try:
        if key_inside_repo(cfg, project):
            raise MintError("the private key is inside the repo. Move it outside the "
                            "repo and update private_key_path")
        name, email = identity(cfg)
    except MintError as e:
        identity_error = str(e)

    if needs_token:
        if identity_error:
            return deny(f"couldn't work out the bot's identity ({identity_error}), so "
                        "this push or gh write would go out as the user. Refused. Ask "
                        "the user to check .claude/bot-identity.local.json.")
        try:
            token(cfg)
        except MintError as e:
            return deny(f"couldn't get an installation token ({e}), so this push or gh "
                        "write would go out as the user. Refused. Ask the user to check "
                        ".claude/bot-identity.local.json and the GitHub App.")
        cfg_env = {**os.environ, **git_config_env(config_entries(True))}
        for op in pushes:
            if op.kind != "push":
                continue
            urls = push_urls(op, cfg_env)
            if isinstance(urls, str):
                return deny(f"{op.detail}: {urls}.")
            for url in urls:
                problem = push_url_problem(url)
                if problem:
                    return deny(f"{op.detail} would go to {problem}.")
                header = run_git(["config", "--get-urlmatch", "http.extraheader", url],
                                 op.where, cfg_env) if url.startswith("https://") else None
                if header:
                    return deny(f"{op.detail}: git config sets an http.*.extraHeader for "
                                f"{url}, which would send the user's own credentials with "
                                "the push. Ask the user to remove it (it's often left by "
                                "actions/checkout).")
    elif identity_error:
        return None  # commits fail open; the PostToolUse check flags them

    updated = dict(tool_input)
    updated["command"] = build_prefix(name, email, needs_token) + command
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}


def post_hook(payload, env):
    if payload.get("tool_name") != "Bash":
        return None
    project = os.path.realpath(env.get("CLAUDE_PROJECT_DIR") or hooks_project())
    path = config_path(project)
    if path is None:
        return None
    call_id = payload.get("tool_use_id") if isinstance(payload.get("tool_use_id"), str) else ""
    record = read_private(call_file(call_id)) if call_id else None
    if call_id:
        try:
            os.unlink(call_file(call_id))
        except OSError:
            pass
    if not isinstance(record, dict) or not isinstance(record.get("heads"), dict):
        return None
    try:
        cfg = load_config(path, project)
        _, email = identity(cfg)
    except (ConfigError, MintError):
        email = None
    start = float(record.get("start", 0))
    problems = []
    for top, before in sorted(record["heads"].items()):
        now = head(top)
        if not now or now == before:
            continue
        fmt = run_git(["log", "-1", "--format=%h%x00%ct%x00%an%x00%ae%x00%ce"], top)
        if not fmt:
            continue
        sha, ctime, an, ae, ce = fmt.split("\x00")
        if int(ctime) < start - 5:
            continue  # HEAD moved to an older commit (a checkout), not a new one
        if email is None or ae != email or ce != email:
            problems.append(f"- {top}: HEAD {sha} is by {an} <{ae}>")
    if not problems:
        return None
    if email is None:
        why = ("The bot's identity couldn't be worked out (check "
               ".claude/bot-identity.local.json; adding bot_login and bot_user_id "
               "avoids the lookup), so the commit kept the user's identity.")
    else:
        why = f"It should be by the bot, <{email}>."
    reason = ("BOT IDENTITY: this call made a commit that isn't the bot's.\n"
              + "\n".join(problems) + "\n" + why + "\n"
              "Before pushing, fix it with `git commit --amend --reset-author --no-edit` "
              "(the hook sets the bot's identity for that call) and check `git log -1 "
              "--format='%an <%ae>'`. If the commit is someone else's work that you "
              "rebased or cherry-picked, leave it and tell the user.")
    return {"decision": "block", "reason": reason}


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def credential(argv):
    """git credential helper: hands GH_TOKEN to git for https://github.com
    only. Reads it from the environment the injected command set up."""
    if argv[:1] != ["get"]:
        return 0
    attrs = {}
    for line in sys.stdin.read().splitlines():
        key, sep, value = line.partition("=")
        if sep:
            attrs[key] = value
    tok = os.environ.get("GH_TOKEN", "")
    if attrs.get("protocol") == "https" and attrs.get("host") == "github.com" and tok:
        sys.stdout.write(f"username=x-access-token\npassword={tok}\n")
    return 0


def cli_config():
    project = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or hooks_project())
    path = config_path(project)
    if path is None:
        raise ConfigError(f"no {CONFIG_REL} in {project}, so there's no bot identity "
                          "to use (see docs/github-app-setup.md in claude-code-starter)")
    cfg = load_config(path, project)
    if key_inside_repo(cfg, project):
        raise ConfigError("the private key is inside the repo; move it outside and "
                          "update private_key_path")
    return cfg


def main(argv):
    if sys.version_info < MIN_PYTHON:
        sys.stderr.write("bot_identity.py needs Python 3.11 or newer.\n")
        return 2
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd in ("pre", "post"):
        raw = sys.stdin.read()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            if cmd == "pre" and re.search(r"\b(git|gh)\b", raw):
                print(json.dumps(deny("the hook input is not valid JSON; refusing a git or gh call.")))
            return 0
        try:
            out = pre_hook(payload, dict(os.environ)) if cmd == "pre" else post_hook(payload, dict(os.environ))
        except Exception as e:  # noqa: BLE001 - fail closed on git and gh calls
            command = str((payload.get("tool_input") or {}).get("command", ""))
            if cmd == "pre" and re.search(r"\b(git|gh)\b", command):
                out = deny(f"the hook failed unexpectedly ({type(e).__name__}), so it "
                           "refuses git and gh calls. Ask the user to look at it.")
            else:
                sys.stderr.write(f"bot_identity.py {cmd}: {type(e).__name__}\n")
                return 1
        if out:
            print(json.dumps(out))
        return 0
    if cmd == "credential":
        return credential(argv[2:])
    if cmd in ("token", "whoami"):
        try:
            cfg = cli_config()
            if cmd == "token":
                tok = token(cfg)
                sys.stdout.write(tok + "\n")
            else:
                print("\t".join(identity(cfg)))
        except (ConfigError, MintError) as e:
            sys.stderr.write(f"bot identity: {e}\n")
            return 1
        return 0
    if cmd == "check-gh":
        args = argv[2:]
        if args[:1] == ["--"]:
            args = args[1:]
        problem = merge_problem(args, os.getcwd())
        if problem is None and g.gh_positional(args, 1) == ["api"]:
            project = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or hooks_project())
            problem = default_branch_write(args, api_path(args), project)
        if problem:
            sys.stderr.write(f"gh-bot: refusing: {problem}. A human merges every pull "
                             "request.\n")
            return 1
        return 0
    sys.stderr.write(__doc__.split("\n\n")[3] + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
