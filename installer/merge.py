"""Merge the starter's files into ones the user already has.

install.sh runs this for the files it merges rather than copies:

    python3 -I installer/merge.py settings TEMPLATE DEST OUT
    python3 -I installer/merge.py gitignore TEMPLATE DEST OUT

TEMPLATE is the starter's version, DEST the user's existing file, which this
script only reads. If the starter has something to add, the merged result is
written to OUT. A one-line summary of the change, or of what was kept as the
user had it, is printed.

Exit codes
  0  merged: OUT holds the new file
  3  nothing to add: DEST already has everything (OUT isn't written)
  1  refused: the merge can't be done safely; the reason is on stderr

Standard library only, Python 3.11 or newer.
"""

import copy
import json
import os
import sys

UNCHANGED = 3


class Refuse(Exception):
    """A merge that can't be done safely. The message says why."""


def read_text(path, name):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError:
        raise Refuse(f"{name} isn't UTF-8 text") from None


# ---------------------------------------------------------------------------
# .claude/settings.json
# ---------------------------------------------------------------------------

def load_settings(path, name):
    text = read_text(path, name)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise Refuse(f"{name} isn't valid JSON (line {e.lineno}, column {e.colno}: {e.msg})") from None
    if not isinstance(data, dict):
        raise Refuse(f"{name} must hold a JSON object ({{...}}), but holds {a(data)}")
    return data


def kind(value):
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "list"
    return "value"


def a(value):
    """The kind of value, with its article: "an object", "a list"."""
    k = kind(value)
    return ("an " if k == "object" else "a ") + k


class SettingsMerge:
    """Adds the starter's settings to the user's, keeping everything of theirs.

    - Objects are merged key by key.
    - Lists (such as permissions.allow and permissions.deny) get the starter's
      entries that are missing, appended in the starter's order.
    - A plain value the user already set (a string, number or boolean) is
      kept, even if the starter's differs.
    - Hook registrations, one group (matcher plus hooks) at a time:
      - already there, exactly: left alone, so a rerun adds nothing;
      - a group exactly as an older release of the starter registered it
        (listed in previous-hooks.json, next to this file): replaced in
        place by the new one, so an upgrade doesn't run the hook twice;
      - any other group of the user's that runs one of the same commands:
        the user changed the starter's registration (a wider matcher, a
        longer timeout), so theirs is kept and the summary says so;
      - otherwise the starter's group is appended.
    - An object where the starter has a list, or the other way round, can't
      be merged: the whole merge is refused.
    """

    def __init__(self, previous_hooks):
        self.previous_hooks = previous_hooks
        self.hooks_kept = []
        self.permission_rules = 0
        self.hooks_added = 0
        self.hooks_updated = 0
        self.other_added = []
        self.kept = []

    def merge(self, ours, theirs):
        merged = copy.deepcopy(theirs)
        for key, value in ours.items():
            if key == "hooks":
                self.merge_hooks(merged, value)
            else:
                self.merge_value(merged, key, value, key)
        return merged

    def merge_value(self, container, key, value, path):
        if key not in container:
            container[key] = copy.deepcopy(value)
            self.count_added(path, value)
            return
        existing = container[key]
        if kind(existing) != kind(value):
            raise Refuse(
                f"`{path}` is {a(existing)} in your settings.json, but "
                f"{a(value)} in the starter's, so they can't be merged")
        if isinstance(value, dict):
            for k, v in value.items():
                self.merge_value(existing, k, v, f"{path}.{k}")
        elif isinstance(value, list):
            for item in value:
                if item not in existing:
                    existing.append(copy.deepcopy(item))
                    self.count_added(path, [item])
        elif existing != value:
            self.kept.append(path)

    def count_added(self, path, value):
        if path == "permissions" or path.startswith("permissions."):
            self.permission_rules += count_leaves(value)
        else:
            self.other_added.append(path)

    def merge_hooks(self, merged, ours):
        if "hooks" not in merged:
            merged["hooks"] = {}
        hooks = merged["hooks"]
        if not isinstance(hooks, dict) or not isinstance(ours, dict):
            raise Refuse(
                f"`hooks` is {a(hooks)} in your settings.json, but an "
                f"object in the starter's, so they can't be merged")
        for event, groups in ours.items():
            if event not in hooks:
                hooks[event] = []
            existing = hooks[event]
            if not isinstance(existing, list):
                raise Refuse(
                    f"`hooks.{event}` is {a(existing)} in your settings.json, "
                    f"but a list in the starter's, so they can't be merged")
            previous = self.previous_hooks.get(event, [])
            for group in groups:
                if group in existing:
                    continue
                n = len(group.get("hooks", []))
                old = next((i for i, g in enumerate(existing)
                            if g in previous and same_commands(g, group)), None)
                if old is not None:
                    existing[old] = copy.deepcopy(group)
                    self.hooks_updated += n
                    continue
                commands = commands_of(group)
                if any(commands & commands_of(g) for g in existing):
                    self.hooks_kept.extend(sorted(c for c in commands if c))
                    continue
                existing.append(copy.deepcopy(group))
                self.hooks_added += n

    def summary(self):
        parts = []
        if self.permission_rules:
            parts.append(plural(self.permission_rules, "permission rule"))
        if self.hooks_added:
            parts.append(plural(self.hooks_added, "hook registration"))
        if self.other_added:
            parts.append(", ".join(f"`{p}`" for p in self.other_added))
        text = "adds " + " and ".join(parts) if parts else ""
        if self.hooks_updated:
            text += ("; " if text else "") + "updates " + plural(
                self.hooks_updated, "hook registration") + " from an older release"
        if self.hooks_kept:
            text += ("; " if text else "") + "keeps your version of the hook registration for " + ", ".join(
                f"`{c}`" for c in self.hooks_kept)
        if self.kept:
            text += ("; " if text else "") + "keeps your value for " + ", ".join(
                f"`{p}`" for p in self.kept)
        return text


def commands_of(group):
    """The commands a hook group runs."""
    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
        return set()
    return {h.get("command") for h in group["hooks"] if isinstance(h, dict)} - {None}


def same_commands(a, b):
    return commands_of(a) == commands_of(b)


def load_previous_hooks():
    """Hook groups older releases of the starter registered, by event."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "previous-hooks.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise Refuse(f"the starter's installer/previous-hooks.json can't be read: {e}") from None
    return {event: groups for event, groups in data.items() if not event.startswith("_")}


def count_leaves(value):
    if isinstance(value, dict):
        return sum(count_leaves(v) for v in value.values())
    if isinstance(value, list):
        return len(value)
    return 1


def plural(n, noun):
    return f"{n} {noun}" + ("s" if n != 1 else "")


def merge_settings(template, dest, out):
    ours = load_settings(template, "the starter's settings.json")
    theirs = load_settings(dest, "your .claude/settings.json")
    m = SettingsMerge(load_previous_hooks())
    merged = m.merge(ours, theirs)
    if merged == theirs:
        return False, m.summary()
    with open(out, "w", encoding="utf-8") as f:
        f.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
    return True, m.summary()


# ---------------------------------------------------------------------------
# .claude/.gitignore
# ---------------------------------------------------------------------------

def merge_gitignore(template, dest, out):
    """Append the starter's patterns that the user's file lacks, each with
    the comment lines just above it in the starter's file."""
    ours = read_text(template, "the starter's .gitignore").splitlines()
    text = read_text(dest, "your .claude/.gitignore")
    have = {line.strip() for line in text.splitlines()}
    block = []
    comments = []
    added = 0
    for line in ours:
        stripped = line.strip()
        if not stripped:
            comments = []
        elif stripped.startswith("#"):
            comments.append(line)
        else:
            if stripped not in have:
                block.extend(comments)
                block.append(line)
                added += 1
            comments = []
    if not added:
        return False, ""
    if text and not text.endswith("\n"):
        text += "\n"
    if text.strip():
        text += "\n"
    with open(out, "w", encoding="utf-8") as f:
        f.write(text + "\n".join(block) + "\n")
    return True, "adds " + plural(added, "pattern")


def main(argv):
    if len(argv) != 5 or argv[1] not in ("settings", "gitignore"):
        print("usage: merge.py settings|gitignore TEMPLATE DEST OUT", file=sys.stderr)
        return 2
    _, what, template, dest, out = argv
    merge = merge_settings if what == "settings" else merge_gitignore
    try:
        changed, summary = merge(template, dest, out)
    except Refuse as e:
        print(e, file=sys.stderr)
        return 1
    except OSError as e:
        print(f"can't read or write: {e}", file=sys.stderr)
        return 1
    if summary:
        print(summary)
    return 0 if changed else UNCHANGED


if __name__ == "__main__":
    sys.exit(main(sys.argv))
