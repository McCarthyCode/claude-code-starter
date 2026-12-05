#!/usr/bin/env python3
"""Claude Code PreToolUse guardrail hook.

Claude Code runs this before every Bash, Read, Edit, Write, NotebookEdit and
Grep call (see .claude/settings.json). It reads the call as JSON on stdin,
checks it against the rules in .claude/guardrails.json, and either:

- prints nothing and exits 0, so the call goes through Claude Code's normal
  permission checks, or
- prints a PreToolUse "deny" decision as JSON and exits 0. Claude sees the
  reason, which names the rule and says what was blocked and why.

It fails closed. If guardrails.json is missing or malformed, or a Bash command
can't be parsed, it denies with a message saying so. If anything else goes
wrong, it writes the error to stderr and exits 2, which Claude Code treats as
a block. (Any other non-zero exit would let the call through.)

Bash commands are split into their parts the way a shell would: commands
joined with newlines, ;, &&, || or |, $( ) and backticks, bash -c, sh -c and
eval strings, heredocs and here-strings, env/sudo/command prefixes, and
quoting tricks such as r''m or \\rm. Each part is checked on its own.

This is a guardrail, not a sandbox: a determined user or a shell trick it
doesn't model can still get past it. See "Guardrails" in the starter's README.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import codecs
import fnmatch
import glob
import json
import os
import re
import subprocess
import sys

MIN_PYTHON = (3, 11)
CONFIG_REL = os.path.join(".claude", "guardrails.json")
MAX_DEPTH = 8
GIT_TIMEOUT = 5
CASE_INSENSITIVE_PATHS = sys.platform == "darwin"

KNOWN_CHECKS = {
    "rm_outside_repo",
    "git_force_push",
    "git_push_default_branch",
    "pr_merge",
    "secret_files",
    "pipe_to_shell",
    "destructive_sql",
    "protected_paths",
    "command_regex",
}

SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish"}
KEYWORDS = {
    "if", "then", "else", "elif", "fi", "do", "done", "while", "until",
    "for", "case", "esac", "select", "function", "{", "}", "!", "time",
    "coproc",
}
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\+?=")
REDIR_RE = re.compile(r"(\d+|&)?(<<<|<<-|<<|<>|<&|>>|>&|>\||<|>)")
OPERATORS = ("&&", "||", ";;", "|&", ";", "|", "&", "(", ")")
GLOB_CHARS = set("*?[")

# Wrappers that run the rest of their arguments as a command, and the options
# of theirs that take a separate value.
WRAPPERS = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-U", "-r", "-t", "-D", "-R", "-T"},
    "doas": {"-u", "-C"},
    "command": set(),
    "builtin": set(),
    "exec": {"-a"},
    "nohup": set(),
    "time": set(),
    "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"},
    "stdbuf": {"-i", "-o", "-e"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "unbuffer": set(),
    "busybox": set(),
    "caffeinate": set(),
    "xargs": {"-I", "-i", "-n", "-P", "-L", "-l", "-d", "-E", "-e", "-s", "-a",
              "--max-args", "--max-procs", "--delimiter", "--arg-file"},
}


class ParseError(Exception):
    """The command isn't valid shell, as far as this hook can tell."""


class ConfigError(Exception):
    """guardrails.json is missing or malformed."""


class Blocked(Exception):
    def __init__(self, rule, detail):
        super().__init__(detail)
        self.rule = rule
        self.detail = detail


# ---------------------------------------------------------------------------
# Shell lexing and parsing
# ---------------------------------------------------------------------------


class Word:
    """One shell word, as parts: ("q", text) quoted literal, ("u", text)
    unquoted literal (glob characters are live), ("var", name) a parameter
    expansion, ("sub", script) a command or process substitution."""

    def __init__(self):
        self.parts = []

    def add(self, kind, text):
        if kind in ("q", "u") and self.parts and self.parts[-1][0] == kind:
            self.parts[-1] = (kind, self.parts[-1][1] + text)
        else:
            self.parts.append((kind, text))

    def literal(self):
        """The word's text if it is a plain unquoted literal, else None."""
        if len(self.parts) == 1 and self.parts[0][0] == "u":
            return self.parts[0][1]
        return None

    def subs(self):
        return [text for kind, text in self.parts if kind == "sub"]


class Resolved:
    """A word after expansion: its text, whether part of it couldn't be
    resolved, and whether it has a live glob character."""

    def __init__(self, text, unknown, has_glob):
        self.text = text
        self.unknown = unknown
        self.has_glob = has_glob

    def __repr__(self):
        return f"Resolved({self.text!r})"


def resolve(word, variables):
    out = []
    unknown = False
    has_glob = False
    for kind, text in word.parts:
        if kind == "q":
            out.append(text)
        elif kind == "u":
            out.append(text)
            has_glob = has_glob or any(c in GLOB_CHARS for c in text)
        elif kind == "var":
            if text in variables:
                out.append(variables[text])
            else:
                out.append("${" + text + "}")
                unknown = True
        else:
            out.append("$(...)")
            unknown = True
    return Resolved("".join(out), unknown, has_glob)


class Redirect:
    def __init__(self, fd, op, target):
        self.fd = fd
        self.op = op
        self.target = target  # Word
        self.body = None  # heredoc body
        self.quoted = False  # heredoc delimiter was quoted
        self.delim = ""


class Lexer:
    def __init__(self, text):
        self.s = text
        self.i = 0
        self.n = len(text)
        self.tokens = []
        self.pending = []  # heredocs waiting for their body

    def run(self):
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            if c in " \t\r":
                self.i += 1
            elif s.startswith("\\\n", self.i):
                self.i += 2
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = self.n if j < 0 else j
            elif c == "\n":
                self.tokens.append(("op", "\n"))
                self.i += 1
                self.read_heredocs()
            elif c in "<>" and s.startswith("(", self.i + 1):
                self.tokens.append(("word", self.read_word()))
            elif self.redirect():
                pass
            elif c in ";&|()":
                for op in OPERATORS:
                    if s.startswith(op, self.i):
                        self.tokens.append(("op", op))
                        self.i += len(op)
                        break
            else:
                self.tokens.append(("word", self.read_word()))
        for redir in self.pending:
            redir.body = ""
        return self.tokens

    def redirect(self):
        m = REDIR_RE.match(self.s, self.i)
        if not m:
            return False
        # A digit prefix belongs to the redirect only when it touches it.
        self.i = m.end()
        fd, op = m.group(1), m.group(2)
        while self.i < self.n and self.s[self.i] in " \t":
            self.i += 1
        if self.i >= self.n or self.s[self.i] in "\n;&|()<>":
            raise ParseError(f"redirect {op} has no target")
        target = self.read_word()
        redir = Redirect(fd, op, target)
        if op in ("<<", "<<-"):
            redir.quoted = any(kind == "q" for kind, _ in target.parts)
            redir.delim = "".join(text for _, text in target.parts)
            self.pending.append(redir)
        self.tokens.append(("redir", redir))
        return True

    def read_heredocs(self):
        s = self.s
        for redir in self.pending:
            lines = []
            while self.i < self.n:
                j = s.find("\n", self.i)
                line = s[self.i:] if j < 0 else s[self.i:j]
                self.i = self.n if j < 0 else j + 1
                check = line.lstrip("\t") if redir.op == "<<-" else line
                if check == redir.delim:
                    break
                lines.append(line)
            redir.body = "\n".join(lines)
        self.pending = []

    def read_word(self):
        s = self.s
        w = Word()
        start = self.i
        while self.i < self.n:
            c = s[self.i]
            if c in " \t\r\n;&|()":
                break
            if c in "<>":
                if s.startswith("(", self.i + 1):
                    body, self.i = self.match_paren(self.i + 2)
                    w.add("sub", body)
                    continue
                break
            if c == "\\":
                if self.i + 1 >= self.n:
                    self.i += 1
                elif s[self.i + 1] == "\n":
                    self.i += 2
                else:
                    w.add("q", s[self.i + 1])
                    self.i += 2
            elif c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ParseError("unterminated single quote")
                w.add("q", s[self.i + 1:j])
                self.i = j + 1
            elif c == '"':
                self.read_dquote(w)
            elif c == "`":
                w.add("sub", self.read_backtick())
            elif c == "$":
                self.read_dollar(w, quoted=False)
            elif c == "~" and self.i == start:
                j = self.i + 1
                while j < self.n and s[j] not in "/ \t\r\n;&|()<>":
                    j += 1
                user = s[self.i + 1:j]
                w.add("var", "HOME" if not user else "~" + user)
                self.i = j
            else:
                w.add("u", c)
                self.i += 1
        return w

    def read_dquote(self, w):
        s = self.s
        self.i += 1
        w.add("q", "")
        while True:
            if self.i >= self.n:
                raise ParseError("unterminated double quote")
            c = s[self.i]
            if c == '"':
                self.i += 1
                return
            if c == "\\" and self.i + 1 < self.n:
                nxt = s[self.i + 1]
                if nxt == "\n":
                    self.i += 2
                elif nxt in '$`"\\':
                    w.add("q", nxt)
                    self.i += 2
                else:
                    w.add("q", "\\")
                    self.i += 1
            elif c == "`":
                w.add("sub", self.read_backtick())
            elif c == "$":
                self.read_dollar(w, quoted=True)
            else:
                w.add("q", c)
                self.i += 1

    def read_backtick(self):
        s = self.s
        j = self.i + 1
        out = []
        while j < self.n and s[j] != "`":
            if s[j] == "\\" and j + 1 < self.n and s[j + 1] in "`$\\":
                out.append(s[j + 1])
                j += 2
            else:
                out.append(s[j])
                j += 1
        if j >= self.n:
            raise ParseError("unterminated backtick")
        self.i = j + 1
        return "".join(out)

    def read_dollar(self, w, quoted):
        s = self.s
        i = self.i
        nxt = s[i + 1] if i + 1 < self.n else ""
        if nxt == "'" and not quoted:
            j = i + 2
            while j < self.n and s[j] != "'":
                j += 2 if s[j] == "\\" else 1
            if j >= self.n:
                raise ParseError("unterminated $'...' string")
            body = s[i + 2:j]
            try:
                text = codecs.decode(body.encode("latin-1", "backslashreplace"),
                                     "unicode_escape")
            except (UnicodeError, ValueError):
                text = body
            w.add("q", text)
            self.i = j + 1
        elif nxt == '"' and not quoted:
            self.i += 1
            self.read_dquote(w)
        elif s.startswith("((", i + 1):
            body, self.i = self.match_paren(i + 2)
            w.add("var", "$(" + body + ")")
            for inner in scan_expansions(body):
                w.add("sub", inner)
        elif nxt == "(":
            body, self.i = self.match_paren(i + 2)
            w.add("sub", body)
        elif nxt == "{":
            depth = 1
            j = i + 2
            while j < self.n and depth:
                if s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                j += 1
            if depth:
                raise ParseError("unterminated ${...}")
            inner = s[i + 2:j - 1]
            w.add("var", inner)
            if "$(" in inner or "`" in inner:
                w.add("sub", inner)
            self.i = j
        else:
            m = NAME_RE.match(s, i + 1)
            if m:
                w.add("var", m.group(0))
                self.i = m.end()
            elif nxt and nxt in "0123456789@*#?$!-":
                w.add("var", nxt)
                self.i = i + 2
            else:
                w.add("q" if quoted else "u", "$")
                self.i = i + 1

    def match_paren(self, i):
        """From just after an opening "(", find its match. Returns the text
        between and the index after the closing ")"."""
        s = self.s
        depth = 1
        j = i
        while j < self.n:
            c = s[j]
            if c == "\\":
                j += 2
                continue
            if c == "'":
                k = s.find("'", j + 1)
                if k < 0:
                    raise ParseError("unterminated single quote")
                j = k + 1
                continue
            if c == '"':
                k = j + 1
                while k < self.n and s[k] != '"':
                    k += 2 if s[k] == "\\" else 1
                j = k + 1
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return s[i:j], j + 1
            j += 1
        raise ParseError("unterminated $( or (")


def scan_expansions(text):
    """Command substitutions in text that the shell expands, as in an
    unquoted heredoc body."""
    lexer = Lexer(text)
    found = []
    while lexer.i < lexer.n:
        c = text[lexer.i]
        if c == "\\":
            lexer.i += 2
        elif c == "`":
            found.append(lexer.read_backtick())
        elif text.startswith("$(", lexer.i):
            if text.startswith("$((", lexer.i):
                body, lexer.i = lexer.match_paren(lexer.i + 2)
                found.extend(scan_expansions(body))
            else:
                body, lexer.i = lexer.match_paren(lexer.i + 2)
                found.append(body)
        else:
            lexer.i += 1
    return found


class Command:
    def __init__(self):
        self.assigns = []  # (name, Word)
        self.words = []
        self.redirs = []

    def empty(self):
        return not (self.assigns or self.words or self.redirs)


def parse(text):
    """Split a script into pipelines (lists of Commands)."""
    tokens = Lexer(text).run()
    pipelines = []
    pipe = []
    cmd = Command()

    def end_command():
        nonlocal cmd
        if not cmd.empty():
            pipe.append(cmd)
        cmd = Command()

    def end_pipeline():
        nonlocal pipe
        end_command()
        if pipe:
            pipelines.append(pipe)
        pipe = []

    for kind, value in tokens:
        if kind == "word":
            if not cmd.words:
                first = value.parts[0] if value.parts else None
                if first and first[0] == "u":
                    m = ASSIGN_RE.match(first[1])
                    if m:
                        rest = Word()
                        if first[1][m.end():]:
                            rest.add("u", first[1][m.end():])
                        for part in value.parts[1:]:
                            rest.add(*part)
                        cmd.assigns.append((m.group(1), rest))
                        continue
                if value.literal() in KEYWORDS:
                    continue
            cmd.words.append(value)
        elif kind == "redir":
            cmd.redirs.append(value)
        elif value in ("|", "|&"):
            end_command()
        else:
            end_pipeline()
    end_pipeline()
    return pipelines


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def fold(path):
    return path.casefold() if CASE_INSENSITIVE_PATHS else path


def real(path):
    """Absolute, normalized path with symlinks resolved in its parent
    folders. The last part is kept as is, so a symlink itself is named, not
    its target."""
    path = os.path.normpath(os.path.abspath(path))
    parent, name = os.path.split(path)
    if not name:
        return path
    return os.path.join(os.path.realpath(parent), name)


def within(path, root):
    path, root = fold(path), fold(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def to_posix_rel(path, root):
    rel = os.path.relpath(path, root)
    return "/" + rel.replace(os.sep, "/")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def load_config(project):
    path = os.path.join(project, CONFIG_REL)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise ConfigError(f"{CONFIG_REL} not found in the project") from None
    except (OSError, ValueError) as e:
        raise ConfigError(f"{CONFIG_REL} could not be read as JSON: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise ConfigError(f'{CONFIG_REL} must be an object with a "rules" list')
    rules = []
    seen = set()
    for n, rule in enumerate(data["rules"], 1):
        where = f"{CONFIG_REL} rule {n}"
        if not isinstance(rule, dict):
            raise ConfigError(f"{where} is not an object")
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            raise ConfigError(f'{where} has no "id"')
        where = f"{CONFIG_REL} rule {rid!r}"
        if rid in seen:
            raise ConfigError(f"{where} appears twice")
        seen.add(rid)
        if not isinstance(rule.get("description"), str):
            raise ConfigError(f'{where} has no "description"')
        if rule.get("check") not in KNOWN_CHECKS:
            raise ConfigError(f'{where} has unknown "check" {rule.get("check")!r}')
        if not isinstance(rule.get("enabled", True), bool):
            raise ConfigError(f'{where}: "enabled" must be true or false')
        compiled = dict(rule)
        for key in ("pattern",):
            if key in rule:
                if not isinstance(rule[key], str):
                    raise ConfigError(f'{where}: "{key}" must be a string')
                flags = re.IGNORECASE if rule.get("ignore_case") else 0
                try:
                    compiled["_re"] = re.compile(rule[key], flags)
                except re.error as e:
                    raise ConfigError(f'{where}: bad "pattern": {e}') from None
        for key in ("patterns", "allow", "safe_commands", "downloaders",
                    "interpreters", "clients", "protected_branches",
                    "fallback_default_branches"):
            if key in rule and not (
                isinstance(rule[key], list)
                and all(isinstance(x, str) for x in rule[key])
            ):
                raise ConfigError(f'{where}: "{key}" must be a list of strings')
        needs_pattern = rule["check"] in ("command_regex", "destructive_sql", "pr_merge")
        if needs_pattern and "_re" not in compiled:
            raise ConfigError(f'{where} needs a "pattern"')
        if rule["check"] in ("secret_files", "protected_paths") and "patterns" not in rule:
            raise ConfigError(f'{where} needs "patterns"')
        if rule.get("enabled", True):
            rules.append(compiled)
    return rules


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


class Context:
    def __init__(self, rules, project, cwd, variables):
        self.rules = rules
        self.project = project
        self.cwd = cwd
        self.vars = variables

    def child(self):
        return Context(self.rules, self.project, self.cwd, dict(self.vars))

    def active(self, check):
        return [r for r in self.rules if r["check"] == check]

    def abspath(self, text):
        if os.path.isabs(text):
            return text
        base = self.cwd if self.cwd is not None else self.project
        return os.path.join(base, text)


def block(rule, detail):
    raise Blocked(rule, detail)


def name_of(text):
    return os.path.basename(text)


def is_interpreter(name, rule):
    pats = rule.get("interpreters", sorted(SHELLS))
    return any(fnmatch.fnmatchcase(name, p) for p in pats)


def secret_match(path, rule):
    """Whether path names a secret file under this rule's patterns. A pattern
    with no "/" matches the file name; one with "/" matches the whole
    absolute path ("*" crosses folders)."""
    path = path.replace(os.sep, "/")
    lowered = path.lower()
    base = lowered.rsplit("/", 1)[-1]

    def hit(pattern):
        pattern = pattern.lower()
        if "/" in pattern:
            return fnmatch.fnmatchcase(lowered, pattern)
        return fnmatch.fnmatchcase(base, pattern)

    if any(hit(p) for p in rule.get("allow", [])):
        return False
    return any(hit(p) for p in rule["patterns"])


def protected_match(path, ctx, rule):
    rel = fold(to_posix_rel(real(path), ctx.project))
    return any(fnmatch.fnmatchcase(rel, fold(p)) for p in rule["patterns"])


def check_protected_write(path_text, ctx, how):
    for rule in ctx.active("protected_paths"):
        if protected_match(ctx.abspath(path_text), ctx, rule):
            block(rule, f"{how} `{path_text}`, which is a protected path")


def analyze_script(text, ctx, depth):
    if depth > MAX_DEPTH:
        raise Blocked(None, "the command nests shells or substitutions too deeply to check")
    try:
        pipelines = parse(text)
    except ParseError as e:
        raise Blocked(None, f"the command could not be parsed ({e})") from None
    for pipeline in pipelines:
        effs = []
        for cmd in pipeline:
            effs.append(check_command(cmd, ctx, depth))
        check_pipeline(pipeline, effs, ctx, depth)


def command_subs(cmd):
    for _, w in cmd.assigns:
        yield from w.subs()
    for w in cmd.words:
        yield from w.subs()
    for r in cmd.redirs:
        yield from r.target.subs()
        if r.body is not None and not r.quoted:
            yield from scan_expansions(r.body)


def effective(cmd, ctx, depth):
    """Unwrap sudo/env/command/xargs and friends. Returns (name, args,
    from_stdin) or None when nothing runs."""
    words = [resolve(w, ctx.vars) for w in cmd.words]
    from_stdin = False
    while words:
        name = name_of(words[0].text)
        if name == "env":
            i = 1
            while i < len(words):
                t = words[i].text
                if t in ("-S", "--split-string") and i + 1 < len(words):
                    analyze_script(words[i + 1].text, ctx.child(), depth + 1)
                    i += 2
                elif t.startswith("-S") and len(t) > 2:
                    analyze_script(t[2:], ctx.child(), depth + 1)
                    i += 1
                elif t.startswith("--split-string="):
                    analyze_script(t.split("=", 1)[1], ctx.child(), depth + 1)
                    i += 1
                elif t in ("-u", "--unset", "-C", "--chdir"):
                    i += 2
                elif t.startswith("-") or ASSIGN_RE.match(t):
                    i += 1
                else:
                    break
            words = words[i:]
            continue
        if name in WRAPPERS:
            if name == "command" and any(w.text in ("-v", "-V") for w in words[1:2]):
                return None
            takes_value = WRAPPERS[name]
            i = 1
            while i < len(words):
                t = words[i].text
                if t == "--":
                    i += 1
                    break
                if not t.startswith("-") or t == "-":
                    break
                i += 2 if t in takes_value else 1
            if name == "timeout" and i < len(words):
                i += 1  # the duration
            if name == "xargs":
                from_stdin = True
            words = words[i:]
            continue
        return name, words[1:], from_stdin
    return None


def check_command(cmd, ctx, depth):
    for body in command_subs(cmd):
        analyze_script(body, ctx.child(), depth + 1)

    check_redirects(cmd, ctx, depth)

    if not cmd.words:
        for name, w in cmd.assigns:
            value = resolve(w, ctx.vars)
            if value.unknown:
                ctx.vars.pop(name, None)
            else:
                ctx.vars[name] = value.text
        return None

    eff = effective(cmd, ctx, depth)
    if eff is None:
        return None
    name, args, from_stdin = eff

    for rule in ctx.active("command_regex"):
        line = " ".join([name] + [a.text for a in args])
        if rule["_re"].search(line):
            block(rule, f"`{line}` matches the pattern {rule['pattern']!r}")

    if name in ("export", "declare", "local", "readonly", "typeset"):
        for a in args:
            m = ASSIGN_RE.match(a.text)
            if m:
                if a.unknown:
                    ctx.vars.pop(m.group(1), None)
                else:
                    ctx.vars[m.group(1)] = a.text[m.end():]
    elif name == "cd":
        targets = [a for a in args if not a.text.startswith("-")]
        if not targets:
            ctx.cwd = ctx.vars.get("HOME")
        elif targets[0].unknown:
            ctx.cwd = None
        elif ctx.cwd is None and not os.path.isabs(targets[0].text):
            ctx.cwd = None
        else:
            ctx.cwd = os.path.normpath(ctx.abspath(targets[0].text))
    elif name in SHELLS:
        check_shell(cmd, args, ctx, depth)
    elif name == "eval":
        analyze_script(" ".join(a.text for a in args), ctx.child(), depth + 1)
    elif name == "rm":
        check_rm(args, from_stdin, ctx)
    elif name == "git":
        check_git(args, ctx)
    elif name == "gh":
        check_gh(args, ctx)

    check_pr_merge_api(name, args, ctx)
    check_secret_args(name, args, ctx)
    check_write_args(name, args, ctx)
    check_substituted_download(name, cmd, ctx, depth)
    return name, args


def check_shell(cmd, args, ctx, depth):
    """bash -c "...", and scripts fed to a shell on stdin."""
    for i, a in enumerate(args):
        t = a.text
        if t.startswith("-") and not t.startswith("--") and "c" in t[1:]:
            rest = [x for x in args[i + 1:]]
            if rest:
                analyze_script(rest[0].text, ctx.child(), depth + 1)
            return
        if not t.startswith("-") and not t.startswith("+"):
            break
    for r in cmd.redirs:
        if r.op in ("<<", "<<-") and r.body is not None:
            analyze_script(r.body, ctx.child(), depth + 1)
        elif r.op == "<<<":
            analyze_script(resolve(r.target, ctx.vars).text, ctx.child(), depth + 1)


def check_redirects(cmd, ctx, depth):
    for r in cmd.redirs:
        if r.op in ("<<", "<<-", "<<<"):
            continue
        target = resolve(r.target, ctx.vars)
        if r.op in (">&", "<&") and (target.text.isdigit() or target.text == "-"):
            continue
        if r.op in ("<", "<>"):
            for rule in ctx.active("secret_files"):
                if secret_match(ctx.abspath(target.text), rule):
                    block(rule, f"reading `{target.text}` through a `<` redirect; it looks like a secret file")
        if r.op in (">", ">>", ">|", "<>", ">&"):
            check_protected_write(target.text, ctx, "writing to")


def check_rm(args, from_stdin, ctx):
    rules = ctx.active("rm_outside_repo")
    recursive = False
    targets = []
    end = False
    for a in args:
        t = a.text
        if not end and t == "--":
            end = True
        elif not end and t.startswith("--"):
            recursive = recursive or t == "--recursive"
        elif not end and t.startswith("-") and len(t) > 1:
            recursive = recursive or "r" in t or "R" in t
        else:
            targets.append(a)

    for a in targets:
        check_protected_write(a.text, ctx, "deleting")
        if a.has_glob and not a.unknown:
            for match in sorted(glob.glob(ctx.abspath(a.text)))[:500]:
                check_protected_write(match, ctx, "deleting")

    if not recursive:
        return
    for rule in rules:
        if from_stdin:
            block(rule, "`rm -r` with targets from xargs/stdin; the hook can't see what it would delete")
        for a in targets:
            if a.unknown:
                block(rule, f"`rm -r {a.text}`: the target uses a variable or command substitution the hook can't resolve. Use a literal path inside the project")
            if not a.text:
                continue
            if ctx.cwd is None and not os.path.isabs(a.text):
                block(rule, f"`rm -r {a.text}` after a `cd` the hook couldn't follow. Use a path relative to the project or an absolute one")
            full = os.path.normpath(ctx.abspath(a.text))
            if a.has_glob:
                parts = full.split(os.sep)
                k = next(i for i, p in enumerate(parts) if any(c in GLOB_CHARS for c in p))
                base = real(os.sep.join(parts[:k]) or os.sep)
                if not within(base, ctx.project):
                    block(rule, f"`rm -r {a.text}` would delete outside the project ({ctx.project})")
                if fold(base) == fold(ctx.project) and k == len(parts) - 1 and not parts[k].strip("*.?"):
                    block(rule, f"`rm -r {a.text}` would delete everything in the project root")
                matches = glob.glob(full)
            else:
                matches = [full]
            for m in matches:
                p = real(m)
                if fold(p) == fold(ctx.project):
                    block(rule, f"`rm -r {a.text}` would delete the project root ({ctx.project})")
                if not within(p, ctx.project):
                    block(rule, f"`rm -r {a.text}` would delete `{p}`, which is outside the project ({ctx.project})")


def run_git(args, cwd):
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            timeout=GIT_TIMEOUT, check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip()


def default_branches(remote, cwd, rule):
    if not remote or "/" in remote or ":" in remote:
        remote = "origin"
    branches = set(rule.get("protected_branches", []))
    head = run_git(["symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD"], cwd)
    if head and head.startswith(remote + "/"):
        branches.add(head[len(remote) + 1:])
    else:
        branches.update(rule.get("fallback_default_branches", ["main", "master"]))
    return branches


def check_git(args, ctx):
    cwd = ctx.cwd if ctx.cwd is not None else ctx.project
    i = 0
    while i < len(args):
        t = args[i].text
        if t == "-C" and i + 1 < len(args):
            cwd = os.path.join(cwd, args[i + 1].text)
            i += 2
        elif t in ("-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"):
            i += 2
        elif t.startswith("-"):
            i += 1
        else:
            break
    if i >= len(args) or args[i].text != "push":
        return
    if not os.path.isdir(cwd):
        cwd = ctx.project

    force = all_branches = delete = tags = False
    positional = []
    rest = args[i + 1:]
    k = 0
    while k < len(rest):
        t = rest[k].text
        if t == "--":
            positional.extend(a.text for a in rest[k + 1:])
            break
        if t.startswith("--"):
            opt = t.split("=", 1)[0]
            if opt in ("--force", "--force-with-lease", "--mirror"):
                force = True
            if opt in ("--all", "--branches", "--mirror"):
                all_branches = True
            if opt == "--delete":
                delete = True
            if opt == "--tags":
                tags = True
            if opt in ("--repo", "--receive-pack", "--exec", "--push-option") and "=" not in t:
                k += 1
        elif t.startswith("-") and len(t) > 1:
            flags = t[1:]
            force = force or "f" in flags
            delete = delete or "d" in flags
            if flags.endswith("o"):
                k += 1
        else:
            positional.append(t)
        k += 1

    remote = positional[0] if positional else None
    specs = positional[1:]

    for rule in ctx.active("git_force_push"):
        if force or any(s.startswith("+") for s in specs):
            block(rule, "`git push` with --force, --force-with-lease, --mirror or a +refspec rewrites remote history")

    rules = ctx.active("git_push_default_branch")
    if not rules:
        return
    current = None

    def current_branch():
        nonlocal current
        if current is None:
            current = run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd) or ""
        return current

    dsts = []
    if not specs and not tags and not all_branches:
        dsts.append(current_branch() or None)
    for spec in specs:
        s = spec.lstrip("+")
        if delete:
            dst = s
        elif ":" in s:
            src, dst = s.split(":", 1)
            dst = dst or src
        else:
            dst = s
        if dst in ("HEAD", "@"):
            dst = current_branch() or None
        elif dst and dst.startswith("refs/heads/"):
            dst = dst[len("refs/heads/"):]
        elif dst and dst.startswith("refs/"):
            continue
        dsts.append(dst)

    for rule in rules:
        protected = default_branches(remote, cwd, rule)
        if all_branches:
            block(rule, "`git push --all` would push the default branch directly")
        for dst in dsts:
            if dst is None:
                block(rule, "`git push` from a detached HEAD or an unknown branch; the hook can't tell whether it targets the default branch. Name the branch to push")
            if dst in protected:
                block(rule, f"`git push` would update `{dst}`, the default branch, directly. Push a feature branch and open a pull request")


def check_gh(args, ctx):
    rules = ctx.active("pr_merge")
    if not rules:
        return
    words = [a.text for a in args]
    takes_value = {"-R", "--repo", "--hostname"}
    i = 0
    seq = []
    while i < len(words) and len(seq) < 2:
        t = words[i]
        if t in takes_value:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        seq.append(t)
        i += 1
    if seq == ["pr", "merge"]:
        block(rules[0], "`gh pr merge` merges a pull request; merging is for a human")


def check_pr_merge_api(name, args, ctx):
    if name not in ("gh", "curl", "wget", "http", "https", "xh"):
        return
    if name == "gh" and not (args and args[0].text == "api"):
        return
    words = [a.text for a in args]
    explicit_get = False
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if (t in ("-X", "--method", "--request") and nxt.upper() == "GET") or \
                t.upper() in ("-XGET", "--METHOD=GET", "--REQUEST=GET"):
            explicit_get = True
    for rule in ctx.active("pr_merge"):
        for t in words:
            if rule["_re"].search(t) and not explicit_get:
                block(rule, f"`{name}` call to `{t[:120]}` would merge a pull request; merging is for a human")


def check_secret_args(name, args, ctx):
    for rule in ctx.active("secret_files"):
        safe = rule.get("safe_commands", [])
        sub = next((a.text for a in args if not a.text.startswith("-")), "")
        if name in safe or f"{name} {sub}" in safe:
            continue
        texts = [a for a in args]
        if name in ("grep", "egrep", "fgrep", "rg", "ag"):
            has_e = any(a.text in ("-e", "-f", "--regexp", "--file") or a.text.startswith(("--regexp=", "--file=")) for a in args)
            if not has_e:
                pos = [a for a in args if not a.text.startswith("-")]
                if pos:
                    texts = [a for a in args if a is not pos[0]]
        if name in ("cp", "mv", "install", "ln", "rsync", "scp"):
            pos = [a for a in args if not a.text.startswith("-")]
            if len(pos) > 1:
                texts = [a for a in args if a is not pos[-1]]
        for a in texts:
            t = a.text
            candidates = {t}
            if "=" in t:
                candidates.add(t.split("=", 1)[1])
            if ":" in t:
                candidates.add(t.rsplit(":", 1)[1])
            paths = set()
            for c in candidates:
                if not c:
                    continue
                paths.add(ctx.abspath(c))
                if a.has_glob and not a.unknown:
                    paths.update(sorted(glob.glob(ctx.abspath(c)))[:500])
            for p in paths:
                if secret_match(p, rule):
                    block(rule, f"`{name}` with `{t}`, which looks like a secret file. Secret files stay unread; use an example file such as .env.example, or ask the user")


def check_write_args(name, args, ctx):
    if not ctx.active("protected_paths"):
        return
    pos = [a for a in args if not a.text.startswith("-")]
    targets = []
    if name == "tee" or name == "truncate":
        targets = pos
    elif name in ("cp", "mv", "install", "ln", "rsync"):
        t_opt = [args[i + 1] for i, a in enumerate(args[:-1]) if a.text in ("-t", "--target-directory")]
        targets = t_opt or pos[-1:]
    elif name == "sed" and any(a.text.startswith("-i") or a.text.startswith("--in-place") for a in args):
        has_e = any(a.text in ("-e", "-f", "--expression", "--file") for a in args)
        targets = pos if has_e else pos[1:]
    elif name == "dd":
        targets = [type(a)(a.text[3:], a.unknown, a.has_glob) for a in args if a.text.startswith("of=")]
    for a in targets:
        check_protected_write(a.text, ctx, f"`{name}` writing to")


def runs_downloader(text, ctx, depth, rule):
    """Whether a script, or anything it substitutes, runs a downloader."""
    if depth > MAX_DEPTH:
        return True
    try:
        pipelines = parse(text)
    except ParseError:
        return True
    downloaders = set(rule.get("downloaders", []))
    for pipeline in pipelines:
        for cmd in pipeline:
            for body in command_subs(cmd):
                if runs_downloader(body, ctx, depth + 1, rule):
                    return True
            try:
                eff = effective(cmd, ctx.child(), depth + 1)
            except Blocked:
                eff = None
            if eff and eff[0] in downloaders:
                return True
    return False


def check_substituted_download(name, cmd, ctx, depth):
    """sh -c "$(curl ...)", bash <(curl ...), eval "$(wget ...)"."""
    for rule in ctx.active("pipe_to_shell"):
        if not (is_interpreter(name, rule) or name in ("eval", "source", ".")):
            continue
        bodies = []
        for w in cmd.words:
            bodies.extend(w.subs())
        for r in cmd.redirs:
            bodies.extend(r.target.subs())
        for body in bodies:
            if runs_downloader(body, ctx, depth + 1, rule):
                block(rule, f"`{name}` would run code downloaded by a command substitution. Download the script to a file, read it, then run it")


def check_pipeline(pipeline, effs, ctx, depth):
    names = [e[0] if e else None for e in effs]
    for rule in ctx.active("pipe_to_shell"):
        downloaders = set(rule.get("downloaders", []))
        for i, n in enumerate(names):
            if n in downloaders and any(m and is_interpreter(m, rule) for m in names[i + 1:]):
                block(rule, f"`{n} ... | {next(m for m in names[i + 1:] if m and is_interpreter(m, rule))}` runs downloaded code without review. Download it to a file, read it, then run it")

    # echo "rm -rf /" | bash: check the text a shell reads from the pipe.
    for j, n in enumerate(names):
        if n in SHELLS and effs[j] and not any(a.text.startswith("-") and "c" in a.text for a in effs[j][1]):
            for k in range(j):
                if names[k] in ("echo", "printf"):
                    analyze_script(" ".join(a.text for a in effs[k][1] if not a.text.startswith("-")), ctx.child(), depth + 1)
                for r in pipeline[k].redirs:
                    if r.op in ("<<", "<<-") and r.body is not None:
                        analyze_script(r.body, ctx.child(), depth + 1)
                    elif r.op == "<<<":
                        analyze_script(resolve(r.target, ctx.vars).text, ctx.child(), depth + 1)

    for rule in ctx.active("destructive_sql"):
        clients = set(rule.get("clients", []))
        involved = any(
            name_of(resolve(w, ctx.vars).text) in clients
            for cmd in pipeline for w in cmd.words
        )
        if not involved:
            continue
        texts = []
        for cmd in pipeline:
            texts.extend(resolve(w, ctx.vars).text for w in cmd.words)
            for r in cmd.redirs:
                if r.body is not None:
                    texts.append(r.body)
                elif r.op == "<<<":
                    texts.append(resolve(r.target, ctx.vars).text)
        for t in texts:
            m = rule["_re"].search(t)
            if m:
                block(rule, f"destructive SQL (`{m.group(0).strip()}`) sent to a database client. Run it yourself if you mean it")


# ---------------------------------------------------------------------------
# Tool calls
# ---------------------------------------------------------------------------


def check_tool(tool, tool_input, ctx):
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise Blocked(None, "the Bash call has no command string")
        analyze_script(command, ctx, 0)
        return
    if tool in ("Read", "Grep"):
        key = "file_path" if tool == "Read" else "path"
        path = tool_input.get(key)
        if path is None and tool == "Grep":
            return
        if not isinstance(path, str):
            raise Blocked(None, f"the {tool} call has no {key}")
        for rule in ctx.active("secret_files"):
            if secret_match(ctx.abspath(path), rule):
                block(rule, f"{tool} of `{path}`, which looks like a secret file. Secret files stay unread; use an example file such as .env.example, or ask the user")
        return
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        key = "notebook_path" if tool == "NotebookEdit" else "file_path"
        path = tool_input.get(key)
        if not isinstance(path, str):
            raise Blocked(None, f"the {tool} call has no {key}")
        check_protected_write(path, ctx, f"{tool} of")


def deny_output(reason):
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    })


def reason_for(e):
    if e.rule is None:
        return (f"Blocked by guardrails: {e.detail}. The guardrail hook fails "
                "closed when it can't check a call. Rewrite the command more "
                "simply, or ask the user to run it.")
    return (f"Blocked by guardrail `{e.rule['id']}`: {e.detail}. "
            f"Rule: {e.rule['description']} Don't try to work around this; "
            "if the action is really needed, ask the user to do it or to "
            "change .claude/guardrails.json.")


def decide(payload, env):
    """Returns a deny reason, or None to allow."""
    if not isinstance(payload, dict):
        return "Blocked by guardrails: the hook input is not a JSON object."
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool, str) or not isinstance(tool_input, dict):
        return "Blocked by guardrails: the hook input has no tool_name or tool_input."
    if tool not in ("Bash", "Read", "Grep", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        return None

    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    project = env.get("CLAUDE_PROJECT_DIR") or cwd or os.getcwd()
    project = os.path.realpath(project)
    try:
        rules = load_config(project)
    except ConfigError as e:
        return (f"Blocked by guardrails: {e}. Every guarded call is denied "
                "until the file is fixed. Ask the user to restore it (the "
                "starter's template/.claude/guardrails.json).")
    variables = dict(env)
    variables.setdefault("HOME", os.path.expanduser("~"))
    ctx = Context(rules, project, os.path.realpath(cwd or project), variables)
    ctx.vars["PWD"] = ctx.cwd
    try:
        check_tool(tool, tool_input, ctx)
    except Blocked as e:
        return reason_for(e)
    return None


def main():
    if sys.version_info < MIN_PYTHON:
        sys.stderr.write("guardrails.py needs Python 3.11 or newer; blocking the call.\n")
        return 2
    try:
        payload = json.loads(sys.stdin.read())
    except ValueError as e:
        sys.stderr.write(f"Blocked by guardrails: the hook input is not valid JSON ({e}).\n")
        return 2
    reason = decide(payload, dict(os.environ))
    if reason:
        sys.stdout.write(deny_output(reason) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - fail closed on anything unexpected
        sys.stderr.write(f"Blocked by guardrails: the hook failed unexpectedly "
                         f"({type(e).__name__}: {e}). It fails closed.\n")
        sys.exit(2)
