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
- `install.sh`: `./install.sh [--force] /path/to/repo`. Bash, must run on the
  bash 3.2 that ships with macOS (no `mapfile`, no associative arrays).
- Python: 3.11 (the oldest maintained release) through 3.15, standard
  library only in anything under `template/`. `requires-python` in
  `pyproject.toml` and the CI test matrix record the range; change them
  together.
- `tests/`: pytest. `test_install.py` runs `install.sh` end to end into a
  temporary git repo; `test_guardrails.py` feeds the guardrail hook
  Claude Code's hook JSON, case by case.
- `docs/`: `maintaining.md` (CI and releases), `guardrails.md` (the guardrail
  hook and the `guardrails.json` format) and `runbooks/NNN.md` (one per PR).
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
- "Exactly one release label" and "Runbook for this PR" are the only required
  checks. Keep the `ci.yml` checks green anyway.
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
- Don't rename the "Exactly one release label" or "Runbook for this PR" jobs
  without updating the branch ruleset in the same change.
