"""Static checks on the slash commands and skills the template ships.

What a skill makes the agent do can't be unit-tested; these tests check what
can be: that every file has frontmatter Claude Code reads, with only the
fields its docs list, and that nothing in them points outside the repo.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "template"
SKILLS = TEMPLATE / ".claude" / "skills"
COMMANDS = TEMPLATE / ".claude" / "commands"

# The frontmatter fields Claude Code documents for skills
# (https://code.claude.com/docs/en/skills). Command files in
# .claude/commands/ take the same fields except name and paths.
SKILL_FIELDS = {
    "name", "description", "when_to_use", "argument-hint", "arguments",
    "disable-model-invocation", "user-invocable", "allowed-tools",
    "disallowed-tools", "model", "effort", "context", "agent", "background",
    "hooks", "paths", "shell", "metadata", "license", "compatibility",
}
COMMAND_FIELDS = SKILL_FIELDS - {"name", "paths"}
BOOLEAN_FIELDS = {"disable-model-invocation", "user-invocable", "background"}
# The listing truncates description plus when_to_use at this many characters.
MAX_DESCRIPTION = 1536

# The commands the starter documents, and its example skill.
EXPECTED_SKILLS = {"pr", "runbook", "review", "guardrail-blocked"}


def skill_files():
    return sorted(SKILLS.glob("*/SKILL.md"))


def command_files():
    return sorted(COMMANDS.glob("*.md")) if COMMANDS.is_dir() else []


def all_files():
    return skill_files() + command_files()


def ids(paths):
    return [str(p.relative_to(TEMPLATE)) for p in paths]


def parse_frontmatter(path):
    """Return (fields, body). Supports the flat `key: value` subset the
    template uses; anything else fails the test rather than being guessed."""
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")
    assert lines[0] == "---", f"{path}: frontmatter must start on the first line"
    try:
        end = lines.index("---", 1)
    except ValueError:
        pytest.fail(f"{path}: frontmatter has no closing ---")
    fields = {}
    for line in lines[1:end]:
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*): (.+)", line)
        assert m, f"{path}: unsupported frontmatter line {line!r}"
        key, value = m.groups()
        assert key not in fields, f"{path}: {key} given twice"
        if value.startswith('"'):
            assert re.fullmatch(r'"[^"\\]*"', value), f"{path}: bad quoted value for {key}"
            value = value[1:-1]
        else:
            # Plain YAML scalars: these would end the value or start a
            # different YAML type, so they'd need quoting.
            assert not re.match(r"[\[\]{}>|*&!%@`'\"#,?:-]", value), \
                f"{path}: {key} needs quoting"
            assert ": " not in value and " #" not in value, f"{path}: {key} needs quoting"
        fields[key] = value
    return fields, "\n".join(lines[end + 1:])


def test_expected_skills_ship():
    assert {p.parent.name for p in skill_files()} == EXPECTED_SKILLS


@pytest.mark.parametrize("path", all_files(), ids=ids(all_files()))
def test_frontmatter(path):
    fields, body = parse_frontmatter(path)
    if path.name == "SKILL.md":
        allowed = SKILL_FIELDS
        # name matches the folder, so /name is what the docs and README say.
        assert fields.get("name") == path.parent.name
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fields["name"])
    else:
        allowed = COMMAND_FIELDS
    assert set(fields) <= allowed, f"unknown fields: {set(fields) - allowed}"
    check_common(fields, body)


def check_common(fields, body):
    assert fields.get("description"), "description is required"
    listing = fields["description"] + fields.get("when_to_use", "")
    assert len(listing) <= MAX_DESCRIPTION
    # Angle brackets show up escaped in the skill listing.
    assert "<" not in listing and ">" not in listing
    for key in BOOLEAN_FIELDS & set(fields):
        assert fields[key] in ("true", "false"), f"{key} must be true or false"
    assert body.strip(), "the body is empty"


def test_side_effect_commands_are_user_invoked_only():
    """/pr pushes and opens a PR, and /review is only on request: Claude
    must not run either on its own."""
    for name in ("pr", "review"):
        fields, _ = parse_frontmatter(SKILLS / name / "SKILL.md")
        assert fields.get("disable-model-invocation") == "true", name


# Paths outside the repo: home folders, absolute system paths, parent folders.
OUTSIDE = re.compile(
    r"~/|\$HOME|\$\{HOME\}|/home/|/Users/|/root/|[A-Za-z]:\\|\.\./"
    r"|(?<![\w.`/-])/(?:etc|tmp|var|opt|usr|private|mnt)/"
)


@pytest.mark.parametrize("path", all_files(), ids=ids(all_files()))
def test_no_paths_outside_the_repo(path):
    text = path.read_text(encoding="utf-8")
    found = OUTSIDE.findall(text)
    assert not found, f"{path} references paths outside the repo: {found}"


@pytest.mark.parametrize("path", all_files() + [TEMPLATE / "CLAUDE.md"],
                         ids=ids(all_files() + [TEMPLATE / "CLAUDE.md"]))
def test_referenced_starter_files_exist(path):
    """Every .claude/ file a skill or the CLAUDE.md template names ships in
    the template (the user's own bot-identity.local.json excepted)."""
    text = path.read_text(encoding="utf-8")
    refs = set(re.findall(r"\.claude/[\w./-]*[\w-]", text))
    optional = {".claude/bot-identity.local.json", ".claude/settings.local.json"}
    for ref in sorted(refs - optional):
        assert (TEMPLATE / ref).exists(), f"{path} names {ref}, which the template doesn't ship"


@pytest.mark.parametrize("path", all_files(), ids=ids(all_files()))
def test_skills_never_merge(path):
    """No skill tells the agent to merge. The words may appear only in
    refusals ("Never merge", "Don't run `gh pr merge`")."""
    for line in path.read_text(encoding="utf-8").splitlines():
        if re.search(r"\bpr merge\b", line):
            assert re.search(r"[Dd]on't|[Nn]ever|not", line), line


@pytest.mark.parametrize("text", [
    "no frontmatter\n",
    "\n---\nname: x\n---\nbody\n",
    "---\nname: x\nbody\n",
    "---\ndescription: a: b\n---\nbody\n",
    "---\ndescription: [a]\n---\nbody\n",
    "---\nallowed-tools:\n  - Bash\n---\nbody\n",
])
def test_frontmatter_checker_rejects_bad_files(tmp_path, text):
    """The checker above fails on frontmatter it can't vouch for."""
    path = tmp_path / "SKILL.md"
    path.write_text(text)
    with pytest.raises(BaseException):
        parse_frontmatter(path)
