# Maintaining claude-code-starter

How this repo is laid out, tested, changed and released. For using the
starter in your own repo, see the [walkthrough](walkthrough.md).

## What's where

- `template/` is the product: everything `install.sh` puts into a buyer's
  repo, at the same relative path. Anything that lands there must run on
  Python 3.11 to 3.15 with the standard library only, and must not depend
  on anything outside the buyer's repo.
- `install.sh` installs it. It runs on the bash 3.2 that ships with macOS
  and on GNU and BSD tools alike: no `mapfile`, no associative arrays, no
  GNU-only options.
- `installer/merge.py` merges the two files the installer doesn't copy:
  `.claude/settings.json` and `.claude/.gitignore`. Like the template, it's
  standard library only.
- `tests/` is the pytest suite, one file per part of the product:

  | File | What it covers |
  | --- | --- |
  | `test_install.py` | `install.sh` end to end into throwaway git repos: copying, merging, `--dry-run`, `--force`, the symlink guard, prerequisites, upgrades over an older install, and the installed guardrail denying calls. |
  | `test_guardrails.py` | `guardrails.py`, fed Claude Code's `PreToolUse` JSON case by case, against a repo with the template installed. |
  | `test_bot_identity.py` | `bot_identity.py` and `gh-bot` against a mock GitHub API, with a key pair generated at test time. Never commit a key. |
  | `test_skills.py` | The skills' frontmatter against the fields Claude Code documents, and that they name no paths outside the repo. |

- `docs/` holds the user guides (`walkthrough.md`, `guardrails.md`,
  `github-app-setup.md`, `commands.md`), this guide, and `runbooks/`.
- `SECURITY.md` says what's in scope for vulnerability reports. Update it
  when a change ships something security-relevant.

## CI

Every PR to `main` runs these workflows:

| Workflow | Job | Required | What it checks |
| --- | --- | --- | --- |
| `release-label.yml` | **Exactly one release label** | yes | The PR has exactly one of `release:none`, `release:patch`, `release:minor`, `release:major`. |
| `runbook.yml` | **Runbook for this PR** | yes | The PR adds or changes `docs/runbooks/NNN.md`, where NNN is its own number zero-padded to 3 digits (PR 7 → `docs/runbooks/007.md`). |
| `ci.yml` | Tests (ubuntu-latest / macos-latest, Python 3.11 / 3.15) | yes (all 4) | `python -m pytest` on both operating systems at both ends of the supported Python range, including an end-to-end run of `install.sh` into a throwaway git repo. |
| `ci.yml` | Lint shell scripts | yes | `shellcheck` on every tracked `*.sh` file and every tracked file with a `sh` or `bash` shebang. |
| `ci.yml` | Lint workflows | yes | `actionlint` on `.github/workflows/`, at a pinned, checksum-verified version. |

The branch ruleset on `main` requires all 8 checks above, matched by job name:
the label and runbook checks, both lints, and the 4 Tests jobs. It also
requires the branch to be up to date with `main`, a linear history, and every
review conversation resolved. Nobody can bypass it, the owner included.

Renaming any of these jobs, or changing the `ci.yml` test matrix (which
renames the Tests jobs), needs a matching ruleset change by the repo owner in
step with the PR. Otherwise every PR blocks waiting for a check that never
reports.

Every workflow starts from `permissions: {}` and grants each job only what it
needs. Third-party actions are pinned by commit SHA.

### Running the checks locally

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
shellcheck install.sh template/.claude/hooks/gh-bot
actionlint
```

Tests must pass with an empty `HOME` on a clean machine: nothing may depend
on a maintainer's own Claude Code config. Without a local Python that has
pip, run the suite in a container, at both ends of the supported range:

```sh
docker run --rm -v "$PWD:/src" -w /src python:3.11 \
  sh -c 'pip install -q -r requirements-dev.txt && python -m pytest'
```

and the same with `python:3.15`.

## Pull requests

- Branch from `main`, one topic per PR.
- Exactly one release label (see [Releases](#releases)).
- A runbook at `docs/runbooks/NNN.md`, NNN being the PR number zero-padded
  to 3 digits: what changed, how to verify it, how to roll it back. Every PR
  needs one, docs-only PRs included.
- No infrastructure details anywhere: no host or machine names, usernames,
  home paths, App or installation IDs, key paths or tokens. Describe test
  results by platform and toolchain ("Linux, Python 3.11").
- Agents open PRs and push fixes; a maintainer merges.

## Changing the template

- **A new file in `template/`** is installed by the next release. Most files
  are copied, and on an upgrade any file that differs from the buyer's copy
  is a conflict until they pass `--force`, so prefer adding files to editing
  ones buyers are likely to change, such as `guardrails.json`.
- **`template/CLAUDE.md`** only reaches new installs: an existing
  `CLAUDE.md` is the buyer's and is never replaced, even with `--force`.
  The installer points them at the template to compare, so call out new
  guidance in the release notes (the PR title and runbook).
- **`template/.claude/settings.json`** is merged, never copied over an
  existing one. Lists such as `permissions.deny` get missing entries
  appended; a value the buyer already set is kept. Hook registrations go a
  group (matcher plus hooks) at a time. A group exactly as the template has
  it is left alone. A group exactly as an older release had it is replaced
  by the new one, but only if it's listed in `installer/previous-hooks.json`.
  Any other group that runs one of the same commands is the buyer's own
  version, and is kept. So **when you change a hook group in the template
  (its matcher, timeout, command or anything else), add the old group to
  `installer/previous-hooks.json`** under its event. Otherwise upgraded repos
  keep the old group, and with a changed command they run both. A permission
  rule removed from the template also stays in upgraded repos; that's
  harmless for a deny rule, but say so in the runbook.
- **A new merged file** needs a case in `install.sh` (section 6) and in
  `installer/merge.py`, and tests.
- **A guardrail rule**: see [guardrails.md](guardrails.md). Every rule needs
  test cases for what it blocks and for the nearby things it must allow.
- **A skill**: update `docs/commands.md`, the README, and the protected
  paths in `guardrails.json` if it ships as one the agent mustn't edit
  (`test_guardrails.py` checks every shipped skill is protected).
- Update the README's [How releases work](../README.md#how-releases-work)
  list when a change touches what buyers depend on, and label it
  `release:major` if it breaks an existing install.

## Releases

`release.yml` runs on every push to `main` and publishes a GitHub release
tagged `vX.Y.Z`, with GitHub's generated notes since the previous tag.

Each PR's release label decides the bump:

| Label | Use it for | Effect |
| --- | --- | --- |
| `release:major` | Changes that break existing installs | `v1.4.2` → `v2.0.0` |
| `release:minor` | New features | `v1.4.2` → `v1.5.0` |
| `release:patch` | Fixes | `v1.4.2` → `v1.4.3` |
| `release:none` | Docs-only changes to this repo | no release |

- The highest label among every PR merged since the latest tag wins.
- If every one of those PRs is `release:none`, no release is published. Their
  changes ship with the next release that has a patch, minor or major PR behind
  it.
- `release:none` is for this repo's own docs (README, `docs/`). Files under
  `template/` are what buyers install, so a change to them is at least a patch,
  even when they're Markdown.
- A commit pushed straight to `main`, with no PR behind it, counts as a patch,
  so it always cuts a release, even alongside `release:none` PRs.
- To cut a release by hand, run the workflow from the Actions tab and pick
  `patch`, `minor` or `major`; `auto` reads the labels as above.

A `release:none` PR still needs its runbook.
