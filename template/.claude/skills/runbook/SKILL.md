---
name: runbook
description: Write the runbook for the current pull request at docs/runbooks/NNN.md (NNN is the PR number, zero-padded to 3 digits) covering what changed, how to verify it and how to roll it back. Writes the file only; doesn't commit or push.
argument-hint: "[PR number]"
---

# /runbook: write the runbook for a pull request

A runbook tells whoever reviews, merges or later reverts a pull request what
it changed, how to check it works, and how to undo it. Write one for this PR.
PR number, if given: $ARGUMENTS

## 1. Find the PR and where its runbook goes

- **The number.** Use the number given above. If there isn't one, look up
  the open PR for the current branch:

  ```sh
  gh pr view --json number,baseRefName,url
  ```

  (A read, so plain `gh` is fine; `.claude/hooks/gh-bot pr view ...` works
  too.) If there's no PR yet, or `gh` isn't available, ask the user for the
  number. Don't guess it: a runbook under the wrong number is worse than
  none.
- **The path.** If `CLAUDE.md` gives a runbook path, use it. Otherwise use
  `docs/runbooks/NNN.md`, where NNN is the PR number zero-padded to 3 digits:
  PR 7 is `007.md`, PR 55 is `055.md`, PR 123 is `123.md`, and PR 1234 is
  `1234.md`.
- If the file already exists, update it rather than start over: keep what's
  still true and fix what isn't.

## 2. Read the change

Find the base branch (from the PR, or the remote's default branch with
`git ls-remote --symref origin HEAD`), then read everything the PR changes:

```sh
git fetch origin <base>
git log --oneline origin/<base>..HEAD
git diff origin/<base>...HEAD
```

Also read the PR description if there is one, and any earlier runbooks in
the same folder, to match their style.

## 3. Write it

Use these three sections. Be specific to this change, and keep it short: a
small PR gets a small runbook.

```markdown
# Runbook: PR <number>, <short title>

## What changed

What the PR changes and why, grouped by area. Name the files, commands,
settings, migrations or behaviour that changed, and anything that changes for
users or other developers.

## How to verify

Numbered steps someone else can follow: the checks CI runs, the commands to
run locally, and what to look for by hand. Say what was tested by platform
and toolchain (for example "Linux, Node 22").

## Rollback

How to undo it: usually reverting the PR's commit in a new PR. Mention
anything a plain revert doesn't undo, such as data migrations, config or
secrets set elsewhere, released versions or messages already sent, and how to
handle each.
```

Never put secrets, tokens, host or machine names, usernames or home paths in
a runbook; it's committed with the PR. Use placeholders instead.

## 4. Finish

Write the file, then tell the user its path and summarize it in a line or
two. Don't commit or push it yourself unless you're running as part of `/pr`
or the user asks.
