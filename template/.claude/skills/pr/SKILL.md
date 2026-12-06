---
name: pr
description: Open a pull request for the current work as the repo's GitHub App bot. Branches off the default branch if needed, commits, pushes, opens the PR through .claude/hooks/gh-bot and adds a runbook if this repo uses them. Never merges.
argument-hint: "[what the PR is about]"
disable-model-invocation: true
---

# /pr: open a pull request as the bot

Open a pull request for the work in this repo. The PR's title and summary
come from the changes themselves and from this note, if any: $ARGUMENTS

Follow the steps in order. Stop and tell the user at the first step that
fails; don't work around a failure.

## Rules for the whole command

- **Never merge.** Don't run `gh pr merge` (with any flag, `--auto`
  included), merge through the API, or push to the default branch. A human
  merges every pull request. If the user asks you to, say no and explain.
- **Never fall back to the user's own GitHub account.** Every push and every
  `gh` write in this command goes out as the bot. If the bot identity can't
  be used, stop; don't retry with plain `gh`, another remote, an SSH URL or
  any other credentials.
- Run each git and gh command on its own, directly in the Bash tool, from
  the repo root. Don't wrap them in scripts, `make` targets or `python3 -c`:
  the bot identity hook only sees commands it can parse.
- If a guardrail or the bot identity hook denies a call, show the user the
  reason and stop.

## 1. Check the bot identity

Run these two commands, one at a time:

```sh
python3 .claude/hooks/bot_identity.py whoami
.claude/hooks/gh-bot repo view --json nameWithOwner
```

The first prints the bot's commit name and email; remember both, since the
commit must carry them. The second proves the bot can get a token and that
its App is installed on this repo (`whoami` alone doesn't: it can answer from
the config or a cache without asking GitHub).

- **Both succeed:** the bot identity works. Go on.
- **Either fails** (no `.claude/bot-identity.local.json`, a broken config, a
  bad key, the App not installed, or no token): stop here, before committing
  or pushing anything, and tell the user in plain words:
  - the bot identity isn't working, with the error it printed;
  - that without it, `/pr` won't push or open a pull request, because both
    would go out under their own GitHub account;
  - how to fix it: set up the bot identity (the claude-code-starter docs,
    `docs/github-app-setup.md`, walk through it), then run `/pr` again;
  - that they can push and open the PR themselves instead.

  If the user then asks you to just commit, commit on a branch (steps 2 to 4,
  skipping step 4's author check and amend) and stop there: say the commit
  carries their own name, and leave pushing and the PR to them.

## 2. Get onto a branch

1. Find the default branch from the remote, not by assuming `main`:

   ```sh
   git ls-remote --symref origin HEAD
   ```

   It's the name after `refs/heads/` on the `ref:` line.
2. Find the current branch with `git branch --show-current`. Empty output
   means a detached HEAD.
3. If you're on the default branch or on a detached HEAD, create a new branch
   from where you are. Uncommitted changes come with it:

   ```sh
   git switch -c <branch>
   ```

   Name the branch the way `CLAUDE.md` says. If it says nothing, use a short
   kebab-case summary of the change, such as `fix-login-timeout`. If
   `git status` says the local default branch was ahead of the remote, tell
   the user those commits are in this PR too, and don't reset anything.
4. Otherwise stay on the current branch.

## 3. Check what goes in

Run `git status` and `git diff` (and `git diff --staged`) and read the
changes.

- Leave out anything that doesn't belong in this PR: unrelated edits, build
  output, logs, local config. If you're unsure about a file, ask.
- Never commit secrets: `.env` files, keys, tokens, credentials. If you see
  one, stop and tell the user.
- If there's nothing to commit and no commits ahead of the default branch,
  there's nothing to open a PR for: say so and stop.

## 4. Commit

Stage the files by name (`git add <file> ...`, not `git add -A`), then
commit with a message in this repo's style (see `CLAUDE.md` and
`git log --oneline -10`). Use a plain `git commit`; the bot identity hook
sets the author. Then check it:

```sh
git log -1 --format='%an <%ae>'
```

It must match the name and email from step 1 (unless the user asked you to
just commit after step 1 failed; then skip this check). If it doesn't, or the hook
asked you to amend, run `git commit --amend --reset-author --no-edit` and
check again. If it still doesn't match, stop and tell the user. Don't push a
commit with the wrong author.

## 5. Push

```sh
git push -u origin <branch>
```

The bot identity hook gives this push the bot's token, and denies it if it
can't. If it's denied, report the reason and stop. Never push to the default
branch, and never force-push.

## 6. Open the pull request

Check first whether this branch already has one:

```sh
.claude/hooks/gh-bot pr view --json number,url,state
```

If an open PR exists, the push in step 5 updated it: skip to step 7 with its
number.

Otherwise open one with `gh-bot`, never plain `gh`:

```sh
.claude/hooks/gh-bot pr create --base <default branch> --head <branch> \
  --title "<title>" --body-file - <<'EOF'
<body>
EOF
```

- **Title:** short and specific, in the repo's style.
- **Body:** what changed and why, how it was tested (by platform and
  toolchain, such as "Linux, Python 3.12"), and anything a reviewer should
  look at. No secrets, host names, usernames or home paths.
- **Labels:** only if `CLAUDE.md` tells you which ones to use (for example
  a release label). Add them with `--label <name>`. If it doesn't, add none.
- Open it ready for review unless the user asked for a draft (`--draft`).

If `gh-bot` refuses or fails, report its message and stop. Don't try plain
`gh`.

## 7. Add the runbook, if this repo uses them

This repo uses runbooks if `CLAUDE.md` says so or `docs/runbooks/` exists.
If it doesn't, skip this step.

Now that the PR has a number, write its runbook by following
`.claude/skills/runbook/SKILL.md` for that number. Commit it (and check the
author, as in step 4) and push again, as in step 5.

## 8. Report

Tell the user:

- the PR's URL and number, its branch and its base;
- the head commit (`git rev-parse --short HEAD`) and that its author is the
  bot;
- the labels and the runbook path, if any;
- that the PR is waiting for review and for a human to merge it. Don't offer
  to merge.
