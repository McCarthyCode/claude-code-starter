# Maintaining claude-code-starter

How this repo checks and releases itself. A later release expands this guide.

## CI

Every PR to `main` runs these workflows:

| Workflow | Job | Required | What it checks |
| --- | --- | --- | --- |
| `release-label.yml` | **Exactly one release label** | yes | The PR has exactly one of `release:none`, `release:patch`, `release:minor`, `release:major`. |
| `runbook.yml` | **Runbook for this PR** | yes | The PR adds or changes `docs/runbooks/NNN.md`, where NNN is its own number zero-padded to 3 digits (PR 7 → `docs/runbooks/007.md`). |
| `ci.yml` | Tests (ubuntu-latest / macos-latest, Python 3.11 / 3.15) | no | `python -m pytest` on both operating systems at both ends of the supported Python range, including an end-to-end run of `install.sh` into a throwaway git repo. |
| `ci.yml` | Lint shell scripts | no | `shellcheck` on every tracked `*.sh` file and every tracked file with a `sh` or `bash` shebang. |
| `ci.yml` | Lint workflows | no | `actionlint` on `.github/workflows/`, at a pinned, checksum-verified version. |

The branch ruleset on `main` requires only the two checks marked "yes", by job
name. The `ci.yml` checks are advisory: a red one should still be fixed before
merging, but it doesn't block the merge button. If you rename either required
job, update the ruleset in the same change, or every PR blocks waiting for a
check that never reports.

Every workflow starts from `permissions: {}` and grants each job only what it
needs. Third-party actions are pinned by commit SHA.

### Running the checks locally

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
shellcheck install.sh
actionlint
```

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
