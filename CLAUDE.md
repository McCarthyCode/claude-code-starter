# CLAUDE.md

Instructions for working on claude-code-starter itself. (The `CLAUDE.md` that
buyers get is `template/CLAUDE.md`; don't confuse the two.)

## What this repo is

A public, drop-in Claude Code setup: guardrail hooks, a bring-your-own GitHub
App bot identity, slash commands and skills, and a `CLAUDE.md` template,
installed into another repo with one command (`install.sh`).

## Layout

- `template/`: everything `install.sh` copies into a target repo. This is the
  product. Paths inside it mirror where the files land (`template/.claude/...`
  becomes `<repo>/.claude/...`).
- `install.sh`: `./install.sh [--dry-run] [--force] /path/to/repo`. Bash,
  must run on the bash 3.2 that ships with macOS (no `mapfile`, no
  associative arrays) and on BSD tools.
- `installer/merge.py`: merges `.claude/settings.json` and
  `.claude/.gitignore` into a repo that already has them; `install.sh` runs
  it. Standard library only, like `template/`. When a hook group in
  `template/.claude/settings.json` changes, add the old group to
  `installer/previous-hooks.json` (see `docs/maintaining.md`).
- Python: 3.11 (the oldest maintained release) through 3.15, standard
  library only in anything under `template/` and `installer/`.
  `requires-python` in `pyproject.toml` and the CI test matrix record the
  range; change them together.
- `tests/`: pytest. `test_install.py` runs `install.sh` end to end into a
  temporary git repo; `test_guardrails.py` feeds the guardrail hook
  Claude Code's hook JSON, case by case; `test_bot_identity.py` runs the bot
  identity hooks and `gh-bot` against a mock GitHub API, with a key pair
  generated at test time (never commit a key); `test_skills.py` checks the
  skills' frontmatter against the fields Claude Code documents, and that
  they name no paths outside the repo.
- `docs/`: `walkthrough.md` (clone to a working setup), `maintaining.md`
  (layout, CI, changing the template, releases), `guardrails.md` (the
  guardrail hook and the `guardrails.json` format), `github-app-setup.md`
  (the bot identity), `commands.md` (the slash commands and skills) and
  `runbooks/NNN.md` (one per PR).
- `SECURITY.md`: supported versions, private reporting, and scope. Update its
  scope when a PR ships something security-relevant.
- `.github/workflows/`: `ci.yml` (pytest, shellcheck, actionlint),
  `release-label.yml`, `runbook.yml` and `release.yml`.

## Commands

```sh
python -m pip install -r requirements-dev.txt   # once
python -m pytest                                # all tests
shellcheck install.sh                           # and any other shell script
actionlint                                      # workflow lint
```

## The starter must stand on its own

Nothing in this repo may depend on, import or reference files outside it: no
paths under a home directory, no personal Claude Code config, no hooks or
tools that only exist on one maintainer's machine. Tests must pass on a clean
CI runner with an empty `HOME`. If you have personal instructions for working
here, put them in `CLAUDE.local.md`, which is gitignored.

## Pull requests

- Branch from `main`; one topic per PR.
- **Exactly one release label**: `release:none` (docs only, no release),
  `release:patch`, `release:minor` or `release:major`. See
  `docs/maintaining.md` ("Releases").
- **A runbook** at `docs/runbooks/NNN.md`, where NNN is the PR number
  zero-padded to 3 digits (PR 7 → `007.md`): what changed, how to verify it,
  and how to roll it back. Docs-only PRs need one too.
- **All 8 checks are required** on `main`: "Exactly one release label",
  "Runbook for this PR", "Lint shell scripts", "Lint workflows" and the 4
  "Tests (<os>, Python <version>)" jobs. The ruleset also requires a branch
  that's up to date with `main`, linear history and resolved conversations,
  with no bypass. See `docs/maintaining.md` ("CI").
- **Agents never merge.** Open the PR, push fixes, and stop; a maintainer
  merges.
- **No infrastructure details** in code, docs, commits or PR text: no host or
  machine names, usernames, home paths, App or installation IDs, key paths or
  tokens. Describe test results by platform and toolchain (for example "Linux,
  Python 3.11").

## Workflows

- Start every workflow from `permissions: {}` and give each job the least it
  needs.
- Pin third-party actions by commit SHA, with the version in a comment.
- The ruleset matches required checks by job name. Don't rename a job or
  change the `ci.yml` test matrix without a matching ruleset change by the
  repo owner; flag it in the PR.
