---
name: review
description: Review the current branch, or a pull request, against this repo's CLAUDE.md rules and for bugs. Reports numbered findings, or "no findings @ SHA". Read-only; changes nothing.
argument-hint: "[PR number or branch]"
disable-model-invocation: true
disallowed-tools: Edit, Write, NotebookEdit
---

# /review: review a branch or pull request

Review a change and report what's wrong with it. What to review: $ARGUMENTS

**This is read-only.** Don't edit files, commit, push, switch branches,
check out the PR, or comment on GitHub. Read and report. If the user wants
the findings fixed, they'll ask afterwards.

## 1. Work out what to review

- **A PR number** (such as `42` or `#42`): read it without checking it out:

  ```sh
  gh pr view 42 --json number,title,body,baseRefName,headRefName,headRefOid,url
  gh pr diff 42
  ```

  The SHA you're reviewing is `headRefOid`.
- **A branch name:** compare it with the default branch.
- **Nothing:** review the current branch against the default branch, plus
  any uncommitted changes (`git status`, `git diff`); say if there are any,
  since they aren't part of the SHA.

For a branch, find the default branch with `git ls-remote --symref origin
HEAD`, then:

```sh
git fetch origin <default>
git log --oneline origin/<default>..<branch>
git diff origin/<default>...<branch>
git rev-parse <branch>
```

The last command gives the SHA you're reviewing. If the diff is empty, say
there's nothing to review and stop.

## 2. Gather the rules

Read `CLAUDE.md` at the repo root, any `CLAUDE.md` in the folders the change
touches, and any docs they point to for rules (contributing guides, style
guides). These are the rules the change must follow. Note each rule's file,
so a finding can cite it.

## 3. Review

Read the whole diff, and open the surrounding code where you need context.
Look for:

1. **Broken rules:** anything that goes against `CLAUDE.md`, including its
   "Never" list and its pull request conventions (for example a missing
   runbook or label, if it asks for them).
2. **Bugs:** wrong logic, missed edge cases, error handling that hides
   failures, race conditions, code that can't work on a platform the repo
   supports.
3. **Security:** secrets or credentials in the diff, injection, unsafe file
   or shell handling, permissions widened without need.
4. **Tests:** changed behaviour without a test, or tests that can't fail.
5. **Docs:** docs, comments or help text that the change makes wrong.

Report only real problems you can point to. Skip style preferences the
repo's rules don't ask for, and don't pad the list. Check each finding
against the code before you report it.

## 4. Report

If there are findings, number them, most serious first:

```text
1. <file>:<line>: <what's wrong, and what goes wrong because of it>
   Rule: <CLAUDE.md section, if a rule is broken>
   Fix: <a short suggestion>
2. ...

<n> findings @ <sha>
```

If there are none, reply with exactly one line:

```text
no findings @ <sha>
```

`<sha>` is the full commit SHA you reviewed, so whoever reads the review
knows which commit it covers.
