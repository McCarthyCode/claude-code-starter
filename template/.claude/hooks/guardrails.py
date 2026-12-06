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
        self.unquoted_expansion = False  # subject to word splitting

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
    resolved, whether it has a live glob character, and whether its last
    path component (the command name, if it is one) is known."""

    def __init__(self, text, unknown=False, has_glob=False, name_known=True):
        self.text = text
        self.unknown = unknown
        self.has_glob = has_glob
        self.name_known = name_known
        self.unknown_end = 0  # where the last unresolved part ends in text

    def __repr__(self):
        return f"Resolved({self.text!r})"


def resolve(word, variables, depth=0):
    """Expand a word to one Resolved. Brace expansion is not applied here;
    see resolve_all."""
    out = []
    unknown = False
    has_glob = False
    unknown_end = 0
    for kind, text in word.parts:
        if kind == "q":
            out.append(text)
        elif kind == "u":
            out.append(text)
            has_glob = has_glob or any(c in GLOB_CHARS for c in text)
        elif kind == "var" and text in variables:
            out.append(variables[text])
        else:
            value = static_eval(text, variables, depth) if kind == "sub" else None
            if value is not None:
                out.append(value)
            else:
                out.append("$(...)" if kind == "sub" else "${" + text + "}")
                unknown = True
                unknown_end = sum(len(x) for x in out)
    joined = "".join(out)
    name_known = not unknown or joined.rfind("/") >= unknown_end
    r = Resolved(joined, unknown, has_glob, name_known)
    r.unknown_end = unknown_end
    return r


def resolve_all(word, variables):
    """Expand a word the way the shell would, brace expansion included, so
    {/,x} becomes two words."""
    r = resolve(word, variables)
    texts = [r.text]
    if any(kind == "u" and "{" in text for kind, text in word.parts):
        texts = expand_braces(r.text)
    if word.unquoted_expansion and not r.unknown:
        texts = [piece for t in texts for piece in t.split()]
    if texts == [r.text]:
        return [r]
    return [Resolved(t, r.unknown, r.has_glob or any(c in GLOB_CHARS for c in t), r.name_known)
            for t in texts]


SEQ_RE = re.compile(r"^(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(\.\.-?\d+)?$")
MAX_BRACE_WORDS = 256


def expand_braces(text):
    start = 0
    while True:
        i = text.find("{", start)
        if i < 0:
            return [text]
        depth = 0
        commas = []
        j = i
        while j < len(text):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            elif text[j] == "," and depth == 1:
                commas.append(j)
            j += 1
        if j >= len(text):
            return [text]
        inner = text[i + 1:j]
        prefix, suffix = text[:i], text[j + 1:]
        if commas:
            bounds = [i] + commas + [j]
            alts = [text[a + 1:b] for a, b in zip(bounds, bounds[1:])]
        elif SEQ_RE.match(inner):
            lo, hi = inner.split("..")[:2]
            if lo.lstrip("-").isdigit() and hi.lstrip("-").isdigit():
                a, b = int(lo), int(hi)
                step = 1 if b >= a else -1
                alts = [str(n) for n in range(a, b + step, step)][:MAX_BRACE_WORDS]
            elif not lo.lstrip("-").isdigit() and not hi.lstrip("-").isdigit():
                a, b = ord(lo), ord(hi)
                step = 1 if b >= a else -1
                alts = [chr(n) for n in range(a, b + step, step)]
            else:
                start = i + 1
                continue
        else:
            start = i + 1
            continue
        results = []
        for alt in alts:
            for t in expand_braces(prefix + alt + suffix):
                results.append(t)
                if len(results) >= MAX_BRACE_WORDS:
                    return results
        return results


def static_eval(script, variables, depth=0):
    """The output of a substitution that is only echo/printf of known words,
    such as $(echo rm); otherwise None."""
    if depth > 4:
        return None
    try:
        pipelines = parse(script)
    except ParseError:
        return None
    if len(pipelines) != 1 or len(pipelines[0]) != 1:
        return None
    cmd = pipelines[0][0]
    if cmd.redirs or cmd.assigns or not cmd.words:
        return None
    words = [resolve(w, variables, depth + 1) for w in cmd.words]
    if any(w.unknown for w in words):
        return None
    name, args = words[0].text, [w.text for w in words[1:]]
    if name == "pwd" and all(a in ("-L", "-P") for a in args):
        return variables.get("PWD") if "-P" not in args else (
            os.path.realpath(variables["PWD"]) if "PWD" in variables else None)
    if name == "echo":
        while args and args[0] in ("-n", "-e", "-E", "-ne", "-en"):
            args = args[1:]
        return " ".join(args)
    if name == "printf" and len(args) == 1 and "%" not in args[0] and "\\" not in args[0]:
        return args[0]
    return None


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
                w.unquoted_expansion = True
            elif c == "$":
                self.read_dollar(w, quoted=False)
                w.unquoted_expansion = True
            elif c == "~" and self.i == start:
                j = self.i + 1
                while j < self.n and s[j] not in "/ \t\r\n;&|()<>":
                    j += 1
                user = s[self.i + 1:j]
                w.add("var", "HOME" if not user else "PWD" if user == "+" else "~" + user)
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
                    "fallback_default_branches", "allow_outside"):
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
        self.base_vars = dict(variables)  # the hook's own environment
        self.assigned = set()  # variables set by the command itself
        self.head_moved = False  # an earlier part switched branches
        self.head_branch = None  # and to this one, if known

    def child(self):
        c = Context(self.rules, self.project, self.cwd, dict(self.vars))
        c.base_vars = self.base_vars
        c.assigned = set(self.assigned)
        c.head_moved = self.head_moved
        c.head_branch = self.head_branch
        return c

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


def is_secret(path, rule):
    """secret_match on the path and, if it is a symlink, on its target."""
    if secret_match(path, rule):
        return True
    try:
        target = os.path.realpath(path)
    except (OSError, ValueError):
        return False
    return target != path and secret_match(target, rule)


def secret_samples(rule):
    """Example file names for each name-only secret pattern, to test globs
    (such as a Grep glob) against."""
    samples = []
    for p in rule["patterns"]:
        if "/" in p:
            continue
        name = p.lower()
        for fill in ("x", ""):
            sample = re.sub(r"\[[^]]*\]", "x", name).replace("*", fill).replace("?", "x")
            if sample and not any(fnmatch.fnmatchcase(sample, a.lower().rsplit("/", 1)[-1])
                                  for a in rule.get("allow", [])):
                samples.append(sample)
    return samples


ORDINARY_FILES = ("readme.md", "main.py", "index.js", "notes.txt", "makefile")


def glob_may_match_secret(pattern, rule):
    """Whether a glob is aimed at secret files: it matches one of them but
    no ordinary file name. A catch-all such as "*" is left to the
    permissions layer and the search tool's own hidden-file rules."""
    for alt in expand_braces(pattern):
        name = alt.replace(os.sep, "/").rstrip("/").rsplit("/", 1)[-1].lower()
        if not name or any(fnmatch.fnmatchcase(f, name) for f in ORDINARY_FILES):
            continue
        if secret_match(alt, rule):
            return True
        if any(fnmatch.fnmatchcase(sample, name) for sample in secret_samples(rule)):
            return True
    return False


def protected_match(path, ctx, rule, ancestors=False):
    """Whether path is protected. With ancestors, also whether it is a folder
    that holds a protected path inside the project (such as .claude/), other
    than the project root itself."""
    rel = fold(to_posix_rel(real(path), ctx.project))
    if any(fnmatch.fnmatchcase(rel, fold(p)) for p in rule["patterns"]):
        return True
    if not ancestors or rel in ("/", "/.") or rel.startswith("/.."):
        return False
    for p in rule["patterns"]:
        p = fold(p)
        if p.endswith("/*"):
            p = p[:-2]
        if p.startswith("/") and not any(c in GLOB_CHARS for c in p):
            if p == rel or p.startswith(rel.rstrip("/") + "/"):
                return True
    return False


def check_protected_write(path_text, ctx, how, ancestors=False):
    for rule in ctx.active("protected_paths"):
        if protected_match(ctx.abspath(path_text), ctx, rule, ancestors):
            what = "a protected path" if not ancestors else "a protected path, or a folder holding one"
            block(rule, f"{how} `{path_text}`, which is {what}")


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
    from_stdin, env_names) or None when nothing runs."""
    words = [r for w in cmd.words for r in resolve_all(w, ctx.vars)]
    env_names = [name for name, _ in cmd.assigns]
    from_stdin = False
    while words:
        if not words[0].name_known:
            raise Blocked(None, f"the command name `{words[0].text}` comes from a variable or command substitution the hook can't resolve. Spell the command out")
        name = name_of(words[0].text)
        if name == "env":
            i = 1
            while i < len(words):
                t = words[i].text
                m = ASSIGN_RE.match(t)
                if m:
                    env_names.append(m.group(1))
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
        return name, words[1:], from_stdin, env_names
    return None


def check_command(cmd, ctx, depth):
    for body in command_subs(cmd):
        analyze_script(body, ctx.child(), depth + 1)

    check_redirects(cmd, ctx, depth)

    if not cmd.words:
        for name, w in cmd.assigns:
            value = resolve(w, ctx.vars)
            ctx.assigned.add(name)
            if value.unknown:
                ctx.vars.pop(name, None)
            else:
                ctx.vars[name] = value.text
        return None

    eff = effective(cmd, ctx, depth)
    if eff is None:
        return None
    name, args, from_stdin, env_names = eff
    check_substituted_download(name, cmd, ctx, depth)

    for rule in ctx.active("command_regex"):
        line = " ".join([name] + [a.text for a in args])
        if rule["_re"].search(line):
            block(rule, f"`{line}` matches the pattern {rule['pattern']!r}")

    if name in ("export", "declare", "local", "readonly", "typeset"):
        for a in args:
            m = ASSIGN_RE.match(a.text)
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
        elif targets[0].unknown:
            ctx.cwd = None
        elif ctx.cwd is None and not os.path.isabs(targets[0].text):
            ctx.cwd = None
        else:
            ctx.cwd = os.path.normpath(ctx.abspath(targets[0].text))
        if ctx.cwd is None:
            ctx.vars.pop("PWD", None)
        else:
            ctx.vars["PWD"] = ctx.cwd
    elif name in SHELLS:
        check_shell(cmd, args, ctx, depth)
    elif name == "eval":
        analyze_script(" ".join(a.text for a in args), ctx.child(), depth + 1)
    elif name == "rm":
        check_rm(args, from_stdin, ctx)
    elif name == "git":
        check_git(args, env_names, ctx, depth)
    elif name == "gh":
        check_gh(args, ctx, depth)

    check_pr_merge_api(name, args, ctx)
    check_secret_args(name, args, ctx)
    check_write_args(name, args, ctx)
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
                if is_secret(ctx.abspath(target.text), rule):
                    block(rule, f"reading `{target.text}` through a `<` redirect; it looks like a secret file")
        if r.op in (">", ">>", ">|", "<>", ">&"):
            check_target(target, ctx, "writing to")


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
        check_target(a, ctx, "deleting", ancestors=True)
        if (a.text.endswith("/") or a.text.endswith("/.")) and not a.unknown:
            check_protected_write(os.path.realpath(ctx.abspath(a.text)), ctx, "deleting", ancestors=True)
        if a.has_glob and not a.unknown:
            for match in sorted(glob.glob(ctx.abspath(a.text)))[:500]:
                check_protected_write(match, ctx, "deleting", ancestors=True)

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
                everything = k == len(parts) - 1 and not parts[k].strip("*.?")
                roots = [fold(r) for r in outside_roots(rule, ctx)]
                if within(base, ctx.project):
                    if fold(base) == fold(ctx.project) and everything:
                        block(rule, f"`rm -r {a.text}` would delete everything in the project root")
                elif not (allowed_outside(base, rule, ctx) or (fold(base) in roots and not everything)):
                    block(rule, f"`rm -r {a.text}` would delete outside the project ({ctx.project}). If it really should go, ask the user to delete it")
                matches = glob.glob(full)
            else:
                matches = [full]
            home = ctx.vars.get("HOME")
            follow = a.text.endswith("/") or a.text.endswith("/.")
            for m in matches:
                # rm follows a symlink named with a trailing slash ("link/")
                # and deletes what it points at.
                p = os.path.realpath(m) if follow else real(m)
                if fold(p) == fold(ctx.project):
                    block(rule, f"`rm -r {a.text}` would delete the project root ({ctx.project})")
                if within(ctx.project, p):
                    block(rule, f"`rm -r {a.text}` would delete `{p}`, which contains the project")
                if home and within(os.path.realpath(home), p):
                    block(rule, f"`rm -r {a.text}` would delete `{p}`, your home folder or a folder holding it")
                if not within(p, ctx.project) and not allowed_outside(p, rule, ctx):
                    block(rule, f"`rm -r {a.text}` would delete `{p}`, which is outside the project ({ctx.project}). If it really should go, ask the user to delete it")


def outside_roots(rule, ctx):
    roots = []
    for entry in rule.get("allow_outside", []):
        word = Lexer(entry).read_word()
        r = resolve(word, ctx.base_vars)
        if r.unknown or not r.text or not os.path.isabs(r.text):
            continue
        roots.append(os.path.realpath(r.text))
    return roots


def allowed_outside(path, rule, ctx):
    """Whether path is strictly inside one of the rule's allow_outside
    folders (temporary folders, by default). The folders themselves stay
    protected."""
    path = fold(path)
    return any(within(path, root) and path != fold(root) for root in outside_roots(rule, ctx))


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


GIT_BUILTINS = {
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch",
    "bundle", "cat-file", "check-attr", "check-ignore", "checkout",
    "cherry", "cherry-pick", "clean", "clone", "commit", "commit-tree",
    "config", "count-objects", "describe", "diff", "diff-files",
    "diff-index", "diff-tree", "difftool", "fetch", "for-each-ref",
    "format-patch", "fsck", "gc", "grep", "hash-object", "help", "init",
    "log", "ls-files", "ls-remote", "ls-tree", "maintenance", "merge",
    "merge-base", "mergetool", "mv", "name-rev", "notes", "prune", "pull",
    "push", "range-diff", "rebase", "reflog", "remote", "repack", "replace",
    "reset", "restore", "rev-list", "rev-parse", "revert", "rm", "shortlog",
    "show", "show-ref", "sparse-checkout", "stash", "status", "submodule",
    "switch", "symbolic-ref", "tag", "update-index", "update-ref", "var",
    "verify-commit", "verify-tag", "version", "whatchanged", "worktree",
}
PUSH_CONFIG_RE = re.compile(
    r"^(alias\..+|remote\..+\.(push|pushurl|mirror|url)|remote\.pushdefault"
    r"|push\..+|branch\..+\.(remote|merge|pushremote))$",
    re.IGNORECASE,
)
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                       "--super-prefix", "--config-env", "--exec-path"}


def git_rules(ctx):
    return ctx.active("git_force_push") + ctx.active("git_push_default_branch")


def check_git(args, env_names, ctx, depth, alias_depth=0):
    cwd = ctx.cwd if ctx.cwd is not None else ctx.project
    rules = git_rules(ctx)
    i = 0
    while i < len(args):
        t = args[i].text
        if t in GIT_OPTS_WITH_VALUE and i + 1 < len(args):
            value = args[i + 1]
            if t == "-C":
                cwd = os.path.join(cwd, value.text)
            if t in ("-c", "--config-env"):
                key = value.text.split("=", 1)[0]
                if value.unknown or PUSH_CONFIG_RE.match(key):
                    for rule in rules[:1]:
                        block(rule, f"`git {t} {value.text}` sets git config that changes what push or an alias does")
            i += 2
        elif t.startswith("--config-env="):
            key = t.split("=", 2)[1]
            if PUSH_CONFIG_RE.match(key):
                for rule in rules[:1]:
                    block(rule, f"`git {t}` sets git config that changes what push or an alias does")
            i += 1
        elif t.startswith("-"):
            i += 1
        else:
            break
    if i >= len(args):
        return
    cwd_known = os.path.isdir(cwd)
    if not cwd_known:
        cwd = ctx.project
    sub = args[i].text
    rest = args[i + 1:]
    env_config = [n for n in env_names if n.startswith("GIT_CONFIG")]
    env_config += [n for n in ctx.assigned if n.startswith("GIT_CONFIG")]

    if args[i].unknown:
        for rule in rules[:1]:
            block(rule, f"`git {sub}`: the subcommand comes from a variable or substitution the hook can't resolve")

    if sub not in GIT_BUILTINS:
        if env_config:
            for rule in rules[:1]:
                block(rule, f"`git {sub}` with {env_config[0]} set; the hook can't tell what the command runs")
        expansion = run_git(["config", "--get", f"alias.{sub}"], cwd) if alias_depth < 5 else None
        if expansion:
            if expansion.startswith("!"):
                analyze_script(expansion[1:] + " " + " ".join(shell_quote(a.text) for a in rest),
                               ctx.child(), depth + 1)
                return
            try:
                words = split_simple(expansion)
            except ParseError:
                words = None
            if words is None:
                raise Blocked(None, f"the git alias `{sub}` could not be parsed")
            check_git(args[:i] + [Resolved(w) for w in words] + rest, env_names, ctx, depth, alias_depth + 1)
        return

    if sub == "config":
        reads = {"--get", "--get-all", "--get-regexp", "--list", "-l", "get", "list",
                 "--get-urlmatch", "--show-origin", "--name-only"}
        if not any(a.text in reads for a in rest):
            for a in rest:
                if a.text in ("-e", "--edit", "edit") or (a.unknown and not a.text.startswith("-")) \
                        or PUSH_CONFIG_RE.match(a.text.split("=", 1)[0]):
                    for rule in rules[:1]:
                        block(rule, f"`git config {a.text}` changes git config that controls push or aliases. Ask the user to change it")
        return

    if sub in ("switch", "checkout", "bisect") or (
            sub == "rebase" and len(git_rebase_positional(rest)) > 1):
        ctx.head_moved = True
        ctx.head_branch = new_head_branch(sub, rest)

    if sub in ("checkout", "restore", "rm", "mv"):
        check_git_paths(sub, rest, ctx)
        return

    if sub != "push":
        return
    if env_config:
        for rule in rules[:1]:
            block(rule, f"`git push` with {env_config[0]} set; the hook can't tell what it would push")

    force = all_branches = delete = tags = False
    positional = []
    k = 0
    while k < len(rest):
        t = rest[k].text
        if t == "--":
            positional.extend(rest[k + 1:])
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
            positional.append(rest[k])
        k += 1

    remote = positional[0].text if positional else None
    specs = positional[1:]

    for rule in ctx.active("git_force_push"):
        if force or any(s.text.startswith("+") for s in specs):
            block(rule, "`git push` with --force, --force-with-lease, --mirror or a +refspec rewrites remote history")

    rules = ctx.active("git_push_default_branch")
    if not rules:
        return
    current = None

    def current_branch():
        nonlocal current
        if ctx.head_moved:
            return ctx.head_branch
        if not cwd_known:
            return None  # a folder that doesn't exist yet, such as a new worktree
        if current is None:
            current = run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd) or ""
        return current or None

    dsts = []
    if not specs and not tags and not all_branches:
        dsts.append(current_branch())
    for spec in specs:
        if spec.unknown:
            dsts.append(None)
            continue
        s = spec.text.lstrip("+")
        if delete:
            dst = s
        elif ":" in s:
            src, dst = s.split(":", 1)
            dst = dst or src
        else:
            dst = s
        if dst in ("HEAD", "@"):
            dst = current_branch()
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
                block(rule, "`git push` whose destination branch the hook can't determine (a detached HEAD, a branch switched earlier in the same command, or a variable). Name the branch to push explicitly, in a separate command")
            if dst in protected:
                block(rule, f"`git push` would update `{dst}`, the default branch, directly. Push a feature branch and open a pull request")


def git_rebase_positional(rest):
    out = []
    skip = False
    for a in rest:
        if skip:
            skip = False
        elif a.text in ("--onto", "-s", "--strategy", "-X", "--strategy-option", "-x", "--exec"):
            skip = True
        elif not a.text.startswith("-"):
            out.append(a)
    return out


def new_head_branch(sub, rest):
    """The branch a switch, checkout or two-argument rebase moves to, if
    the hook can tell."""
    if sub == "rebase":
        pos = git_rebase_positional(rest)
        return None if pos[-1].unknown else pos[-1].text
    if sub not in ("switch", "checkout"):
        return None
    words = [a.text for a in rest]
    if any(a.unknown for a in rest) or "--detach" in words or "-d" in words or "--" in words:
        return None
    for i, w in enumerate(words):
        if w in ("-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan") and i + 1 < len(words):
            return words[i + 1]
    pos = [w for w in words if not w.startswith("-")]
    return pos[0] if len(pos) == 1 else None


def check_git_paths(sub, rest, ctx):
    """git checkout/restore/rm/mv on protected paths, or restoring the whole
    tree from another commit (which would bring back old guardrails)."""
    if not ctx.active("protected_paths"):
        return
    words = [a.text for a in rest]
    treeish = False
    paths = []
    if "--" in words:
        cut = words.index("--")
        before = [a for a in rest[:cut] if not a.text.startswith("-")]
        paths = rest[cut + 1:]
        treeish = sub == "checkout" and bool(before)
    else:
        paths = [a for a in rest if not a.text.startswith("-")]
        if sub == "checkout" and len(paths) > 1:
            treeish = True
            paths = paths[1:]
    if sub == "restore":
        treeish = any(w in ("-s", "--source") or w.startswith("--source=") or
                      (w.startswith("-s") and len(w) > 2) for w in words)
        skip = {i + 1 for i, w in enumerate(words) if w in ("-s", "--source")}
        paths = [a for i, a in enumerate(rest) if i not in skip and not a.text.startswith("-")]
    for a in paths:
        text = a.text
        if text.startswith(":/") or text.startswith(":(top)"):
            text = ctx.project + "/" + text.split(")", 1)[-1].lstrip(":/")
        if a.unknown:
            for rule in ctx.active("protected_paths"):
                block(rule, f"`git {sub} {a.text}`: the path uses a variable or substitution the hook can't resolve")
        check_protected_write(text, ctx, f"`git {sub}` of", ancestors=True)
        if treeish:
            full = real(ctx.abspath(text))
            if within(ctx.project, full) or (a.has_glob and any(c in GLOB_CHARS for c in text)):
                for rule in ctx.active("protected_paths"):
                    block(rule, f"`git {sub}` restoring `{a.text}` from another commit would overwrite protected files such as the guardrails")


def shell_quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def split_simple(text):
    """Split a git alias into words, with shell-style quoting."""
    out = []
    for pipeline in parse(text):
        for cmd in pipeline:
            out.extend(resolve(w, {}).text for w in cmd.words)
    return out


GH_BUILTINS = {
    "agent-task", "alias", "api", "attestation", "auth", "browse", "cache",
    "codespace", "completion", "config", "copilot", "extension", "gist",
    "gpg-key", "help", "issue", "label", "org", "pr", "preview", "project",
    "release", "repo", "ruleset", "run", "search", "secret", "ssh-key",
    "status", "variable", "version", "workflow",
}


def gh_aliases(cwd):
    try:
        out = subprocess.run(
            ["gh", "alias", "list"], cwd=cwd, capture_output=True, text=True,
            timeout=GIT_TIMEOUT, check=False,
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    aliases = {}
    for line in out.stdout.splitlines():
        name, sep, expansion = line.partition(":")
        if sep and name.strip() and not name.startswith(" "):
            aliases[name.strip()] = expansion.strip().strip("'\"")
    return aliases


def gh_positional(words, limit):
    takes_value = {"-R", "--repo", "--hostname"}
    i = 0
    seq = []
    while i < len(words) and len(seq) < limit:
        t = words[i]
        if t in takes_value:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        seq.append(t)
        i += 1
    return seq


def check_gh(args, ctx, depth, alias_depth=0):
    rules = ctx.active("pr_merge")
    if not rules:
        return
    rule = rules[0]
    words = [a.text for a in args]
    seq = gh_positional(words, 2)
    if seq == ["pr", "merge"]:
        block(rule, "`gh pr merge` merges a pull request; merging is for a human")
    if seq[:1] == ["alias"] and seq[1:2] == ["import"]:
        block(rule, "`gh alias import` defines aliases the hook can't inspect")
    if seq[:1] == ["alias"] and seq[1:2] == ["set"]:
        pos = gh_positional(words, 4)
        expansion = pos[3] if len(pos) > 3 else ""
        shell = any(w in ("-s", "--shell") for w in words) or expansion.startswith("!")
        if shell:
            analyze_script(expansion.lstrip("!"), ctx.child(), depth + 1)
        elif expansion:
            try:
                parts = split_simple(expansion)
            except ParseError:
                raise Blocked(None, "the gh alias could not be parsed") from None
            sub_args = [Resolved(p) for p in parts]
            check_gh(sub_args, ctx, depth, alias_depth + 1)
            check_pr_merge_api("gh", sub_args, ctx)
        return
    if seq and seq[0] not in GH_BUILTINS and alias_depth < 5:
        cwd = ctx.cwd if ctx.cwd is not None and os.path.isdir(ctx.cwd) else ctx.project
        expansion = gh_aliases(cwd).get(seq[0])
        if expansion:
            if expansion.startswith("!"):
                analyze_script(expansion[1:], ctx.child(), depth + 1)
                return
            try:
                parts = split_simple(expansion)
            except ParseError:
                raise Blocked(None, f"the gh alias `{seq[0]}` could not be parsed") from None
            k = words.index(seq[0])
            sub_args = args[:k] + [Resolved(p) for p in parts] + args[k + 1:]
            check_gh(sub_args, ctx, depth, alias_depth + 1)
            check_pr_merge_api("gh", sub_args, ctx)


def read_small(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(1 << 20)
    except OSError:
        return None


def check_pr_merge_api(name, args, ctx):
    if name not in ("gh", "curl", "wget", "http", "https", "xh"):
        return
    if name == "gh" and not (args and args[0].text == "api"):
        return
    words = [a.text for a in args]
    method = None
    files = []
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if t in ("-X", "--method", "--request"):
            method = nxt.upper()
        elif t.upper().startswith(("--METHOD=", "--REQUEST=")):
            method = t.split("=", 1)[1].upper()
        elif t.startswith("-X") and len(t) > 2:
            method = t[2:].upper()
        if t in ("--input", "-T", "--upload-file") and nxt:
            files.append(nxt)
        value = t.split("=", 1)[1] if "=" in t else t
        if value.startswith("@") and len(value) > 1:
            files.append(value[1:])
    for rule in ctx.active("pr_merge"):
        if method == "GET":
            continue
        for t in words:
            if rule["_re"].search(t):
                block(rule, f"`{name}` call to `{t[:120]}` would merge; merging is for a human")
        for f in files:
            content = read_small(ctx.abspath(f)) if f != "-" else None
            if content is None:
                if name == "gh" or any("api.github.com" in w or "graphql" in w for w in words):
                    block(rule, f"`{name}` sends `{f}`, which the hook can't read to check for a merge")
            elif rule["_re"].search(content):
                block(rule, f"`{name}` sends `{f}`, which would merge; merging is for a human")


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
            for c in list(candidates):
                if c.startswith("@"):
                    candidates.add(c[1:])
            paths = set()
            for c in candidates:
                if not c:
                    continue
                paths.add(ctx.abspath(c))
                if a.has_glob and not a.unknown:
                    paths.update(sorted(glob.glob(ctx.abspath(c)))[:500])
            for p in paths:
                if is_secret(p, rule):
                    block(rule, f"`{name}` with `{t}`, which looks like a secret file. Secret files stay unread; use an example file such as .env.example, or ask the user")


# Short options of cp, mv, install, ln and rsync that take a value. (-t is
# handled on its own.)
COPY_SHORT_VALUE = {
    "cp": "S", "mv": "S", "ln": "S", "install": "gmoS",
    "rsync": "efBTM@",
}
# GNU long options of cp, mv, install and ln, which accept any unambiguous
# prefix (--targ, --par): "=" marks one that takes a value as the next word
# when written without "=". Options whose value is optional only take one
# with "=", so they're listed bare.
GNU_LONG = {
    "cp": ["archive", "attributes-only", "backup", "copy-contents", "context",
           "debug", "dereference", "force", "interactive", "keep-directory-symlink",
           "link", "no-clobber", "no-dereference", "no-preserve=",
           "no-target-directory", "one-file-system", "parents", "preserve",
           "recursive", "reflink", "remove-destination", "sparse=",
           "strip-trailing-slashes", "suffix=", "symbolic-link",
           "target-directory=", "update", "verbose", "help", "version"],
    "mv": ["backup", "context", "debug", "exchange", "force", "interactive",
           "no-clobber", "no-copy", "no-target-directory",
           "strip-trailing-slashes", "suffix=", "target-directory=", "update",
           "verbose", "help", "version"],
    "install": ["backup", "compare", "context", "debug", "directory", "group=",
                "mode=", "no-target-directory", "owner=", "preserve-context",
                "preserve-timestamps", "strip", "strip-program=", "suffix=",
                "target-directory=", "verbose", "help", "version"],
    "ln": ["backup", "directory", "force", "interactive", "logical",
           "no-dereference", "no-target-directory", "physical", "relative",
           "suffix=", "symbolic", "target-directory=", "verbose", "help",
           "version"],
}
# rsync's long options that take a value as the next word. rsync doesn't
# accept abbreviations.
RSYNC_LONG_VALUE = {
    "--rsh", "--filter", "--exclude", "--include", "--exclude-from",
    "--include-from", "--temp-dir", "--partial-dir", "--compare-dest",
    "--copy-dest", "--link-dest", "--backup-dir", "--suffix", "--chmod",
    "--chown", "--usermap", "--groupmap", "--block-size", "--max-size",
    "--min-size", "--max-delete", "--timeout", "--contimeout", "--log-file",
    "--log-file-format", "--out-format", "--password-file", "--bwlimit",
    "--port", "--sockopts", "--rsync-path", "--remote-option",
    "--modify-window", "--checksum-choice", "--compress-choice",
    "--compress-level", "--iconv", "--info", "--debug", "--skip-compress",
    "--stop-after", "--stop-at", "--write-batch", "--only-write-batch",
    "--read-batch", "--protocol", "--outbuf", "--address", "--copy-as",
    "--checksum-seed", "--max-alloc", "--early-input",
}


def long_option(name, opt):
    """A long option as the command reads it: ("--name", takes_value). GNU
    tools take an exact name or a unique prefix; an ambiguous prefix is an
    error, so nothing gets written, and it comes back as itself."""
    if name == "rsync":
        return opt, opt in RSYNC_LONG_VALUE
    table = GNU_LONG.get(name, [])
    bare = opt[2:]
    exact = [o for o in table if o.rstrip("=") == bare]
    found = exact or [o for o in table if o.startswith(bare)]
    if len(found) != 1:
        return opt, False
    return "--" + found[0].rstrip("="), found[0].endswith("=")


class CopyArgs:
    """cp, mv, install, ln or rsync arguments: the sources, the destination,
    whether the destination is named as a folder (-t), whether it is named
    as the final path (-T, which merges a folder source into it), and whether each source keeps its path under
    the destination (rsync -R, cp --parents)."""

    def __init__(self, name, args):
        self.sources = []
        self.dest = None
        self.into_dir = False
        self.no_target = False
        self.keep_path = False
        self.files_from = False
        rsync = name == "rsync"
        short_value = COPY_SHORT_VALUE.get(name, "")
        pos = []
        end = False
        i = 0
        while i < len(args):
            a = args[i]
            t = a.text
            i += 1
            if end or t == "-" or not t.startswith("-"):
                pos.append(a)
            elif t == "--":
                end = True
            elif t.startswith("--"):
                opt, eq, value = t.partition("=")
                opt, takes_value = long_option(name, opt)
                if not rsync and opt == "--target-directory":
                    if not eq and i < len(args):
                        a, value = args[i], args[i].text
                        i += 1
                    self.dest = Resolved(value, a.unknown, a.has_glob)
                    self.into_dir = True
                elif not rsync and opt == "--no-target-directory":
                    self.no_target = True
                elif (rsync and opt == "--relative") or (not rsync and opt == "--parents"):
                    self.keep_path = True
                elif rsync and opt == "--files-from":
                    self.files_from = True
                    i += 0 if eq else 1
                elif takes_value and not eq:
                    i += 1
            else:
                flags = t[1:]
                for j, c in enumerate(flags):
                    if not rsync and c == "t":
                        value = flags[j + 1:]
                        if value:
                            self.dest = Resolved(value, a.unknown, a.has_glob)
                        elif i < len(args):
                            self.dest = args[i]
                            i += 1
                        self.into_dir = True
                        break
                    if not rsync and c == "T":
                        self.no_target = True
                    elif rsync and c == "R":
                        self.keep_path = True
                    elif c in short_value:
                        if not flags[j + 1:]:
                            i += 1
                        break
        if self.dest is None:
            self.dest = pos[-1] if len(pos) > 1 else None
            self.sources = pos[:-1]
        else:
            self.sources = pos


def landing_paths(name, copy, ctx):
    """Where cp, mv, install, ln or rsync put each source when the
    destination is a folder: `cp -r x/pr .claude/skills/` writes
    .claude/skills/pr. rsync with a trailing "/" on the source (and any of
    them with "src/.") copies what's inside it instead, so each entry inside
    counts. With rsync -R or cp --parents a source keeps its path under the
    destination (for rsync, the part after a "/./"), and that whole path
    counts."""
    dest = copy.dest
    if dest is None:
        return []
    full = ctx.abspath(dest.text)
    if not (copy.no_target or copy.into_dir or dest.unknown
            or dest.text.endswith("/") or os.path.isdir(full)):
        return []

    def at(rel):
        if not dest.unknown:
            return Resolved(os.path.normpath(os.path.join(full, rel)))
        # Keep the unresolved prefix as it is, for check_target.
        base = dest.text.rstrip("/")
        r = Resolved(base + "/" + rel, True)
        r.unknown_end = min(dest.unknown_end, len(base))
        return r

    if copy.files_from:
        # The sources are listed in a file, so anything under the destination
        # may change.
        return [at(".")]
    texts = []
    for src in copy.sources:
        if src.unknown:
            continue
        if src.has_glob:
            base = ctx.cwd if ctx.cwd is not None else ctx.project
            texts += sorted(glob.glob(src.text, root_dir=None if os.path.isabs(src.text) else base))[:500]
        else:
            texts.append(src.text)
    landed = []
    for text in texts:
        if copy.no_target:
            # -T: the destination is the copy itself, so a folder's entries
            # land straight inside it (as with "src/.").
            if os.path.isdir(ctx.abspath(text)):
                text = text.rstrip("/") + "/."
            else:
                continue
        if copy.keep_path:
            rel = text.split("/./")[-1] if name == "rsync" and "/./" in text else text
            rel = rel.split(":", 1)[-1] if name == "rsync" and ":" in rel.split("/")[0] else rel
            rel = rel.lstrip("/")
            landed.append(at(rel if rel else "."))
            continue
        if text.endswith("/.") or (name == "rsync" and text.endswith("/")):
            try:
                names = sorted(os.listdir(ctx.abspath(text)))[:500]
            except OSError:
                names = []
        else:
            names = [os.path.basename(os.path.normpath(text))]
        landed += [at(n) for n in names if n not in ("", ".", "..")]
    return landed


def check_files_from(dest, ctx):
    """rsync --files-from copies paths listed in a file, which the hook can't
    see, so the destination may not hold a protected path at any depth (the
    project root included)."""
    rel = fold(to_posix_rel(os.path.realpath(ctx.abspath(dest.text)), ctx.project))
    if rel.startswith("/.."):
        return
    rel = "" if rel == "/." else rel.rstrip("/")
    for rule in ctx.active("protected_paths"):
        for p in rule["patterns"]:
            bare = fold(p[:-2] if p.endswith("/*") else p)
            if not any(c in GLOB_CHARS for c in bare) and (bare == rel or bare.startswith(rel + "/")):
                block(rule, f"`rsync --files-from` into `{dest.text}`, which holds a protected path; the hook can't see the list of files")


def check_target(a, ctx, how, ancestors=False):
    """check_protected_write on a resolved word. If part of the word couldn't
    be resolved, such as `"$(mktemp -d)/.claude/hooks/x"`, the part after it
    is checked as the end of a path: a protected path can't hide behind an
    unknown prefix."""
    check_protected_write(a.text, ctx, how, ancestors)
    if not a.unknown:
        return
    tail = fold(a.text[getattr(a, "unknown_end", 0):].replace(os.sep, "/"))
    if not tail.startswith("/"):
        return
    for rule in ctx.active("protected_paths"):
        for p in rule["patterns"]:
            p = fold(p)
            hit = fnmatch.fnmatchcase(tail, "*" + p)
            if not hit and ancestors:
                bare = p[:-2] if p.endswith("/*") else p
                if not any(c in GLOB_CHARS for c in bare):
                    hit = bare.startswith(tail.rstrip("/") + "/") and tail.rstrip("/") != ""
                    hit = hit or tail.rstrip("/").endswith(bare)
            if hit:
                block(rule, f"{how} `{a.text}`, which can be a protected path (the hook can't resolve all of it)")


def check_write_args(name, args, ctx):
    if not ctx.active("protected_paths"):
        return
    words = [a.text for a in args]
    pos = [a for a in args if not a.text.startswith("-")]
    targets = []  # written to
    moved = []  # written, deleted or changed, so their parents count too
    if name in ("tee", "truncate"):
        targets = pos
    elif name in ("touch", "chmod", "chown", "chgrp", "setfacl", "chattr", "xattr", "unlink", "shred"):
        moved = pos[1:] if name in ("chmod", "chown", "chgrp", "setfacl", "chattr") else pos
    elif name in ("cp", "mv", "install", "ln", "rsync"):
        copy = CopyArgs(name, args)
        targets = [copy.dest] if copy.dest is not None else []
        if name == "mv" or (name == "rsync" and "--remove-source-files" in words):
            moved = list(copy.sources)
        moved += landing_paths(name, copy, ctx)
        if copy.files_from and copy.dest is not None and not copy.dest.unknown:
            check_files_from(copy.dest, ctx)
    elif name == "sed" and any(w.startswith("-i") or w.startswith("--in-place") for w in words):
        has_e = any(w in ("-e", "-f", "--expression", "--file") for w in words)
        targets = pos if has_e else pos[1:]
    elif name in ("perl", "ruby") and any(w.startswith("-") and not w.startswith("--") and "i" in w for w in words):
        has_e = any(w.startswith("-") and not w.startswith("--") and "e" in w for w in words)
        targets = pos if has_e else pos[1:]
    elif name == "dd":
        targets = [Resolved(a.text[3:], a.unknown, a.has_glob) for a in args if a.text.startswith("of=")]
    elif name == "curl":
        targets = [args[i + 1] for i, w in enumerate(words[:-1]) if w in ("-o", "--output")]
    elif name == "wget":
        targets = [args[i + 1] for i, w in enumerate(words[:-1]) if w in ("-O", "--output-document")]
        targets += [Resolved(w.split("=", 1)[1]) for w in words if w.startswith("--output-document=")]
    # --output=<file> and --output <file>, as git diff/log and many tools take.
    targets += [Resolved(w.split("=", 1)[1], a.unknown) for w, a in zip(words, args) if w.startswith("--output=")]
    if name not in ("curl",):
        targets += [args[i + 1] for i, w in enumerate(words[:-1]) if w == "--output"]
    for a in targets:
        check_target(a, ctx, f"`{name}` writing to")
    for a in moved:
        check_target(a, ctx, f"`{name}` changing", ancestors=True)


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


def sql_code(text):
    """SQL with comments and string literals removed, so a WHERE inside a
    comment doesn't count and a keyword inside a string doesn't match."""
    out = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        elif text[i] == "'":
            j = i + 1
            while j < n:
                if text[j] == "'" and text.startswith("''", j):
                    j += 2
                elif text[j] == "'":
                    break
                else:
                    j += 1
            i = j + 1
            out.append("''")
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def check_pipeline(pipeline, effs, ctx, depth):
    names = [e[0] if e else None for e in effs]
    for rule in ctx.active("pipe_to_shell"):
        downloaders = set(rule.get("downloaders", []))

        def runs_stdin(m):
            return m and (is_interpreter(m, rule) or m in ("source", "."))

        for i, n in enumerate(names):
            if n in downloaders and any(runs_stdin(m) for m in names[i + 1:]):
                block(rule, f"`{n} ... | {next(m for m in names[i + 1:] if runs_stdin(m))}` runs downloaded code without review. Download it to a file, read it, then run it")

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
            m = rule["_re"].search(sql_code(t))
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
            path = "."
        if not isinstance(path, str):
            raise Blocked(None, f"the {tool} call has no {key}")
        hint = "Secret files stay unread; use an example file such as .env.example, or ask the user"
        for rule in ctx.active("secret_files"):
            full = ctx.abspath(path)
            if is_secret(full, rule):
                block(rule, f"{tool} of `{path}`, which looks like a secret file. {hint}")
            if tool == "Grep":
                if any(c in GLOB_CHARS for c in path):
                    if glob_may_match_secret(path, rule) or any(
                            is_secret(m, rule) for m in glob.glob(full)[:500]):
                        block(rule, f"Grep over `{path}`, which can match a secret file. {hint}")
                pattern = tool_input.get("glob")
                if isinstance(pattern, str) and glob_may_match_secret(pattern, rule):
                    block(rule, f"Grep with glob `{pattern}`, which can match a secret file. {hint}")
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
