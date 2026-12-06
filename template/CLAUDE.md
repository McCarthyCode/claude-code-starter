# CLAUDE.md

<!--
From claude-code-starter. Claude Code reads this file at the start of every
session, so it's where you tell the agent how your project works.

How to fill it in:
- Replace every TODO with what's true for your repo, and delete sections
  that don't apply. Short and specific beats long and general: write the
  exact commands, not "run the tests".
- Write rules as instructions ("Run X before pushing", "Never edit Y").
  Say why when it isn't obvious; the agent follows a reason better than a
  bare rule.
- Keep it current. When the agent gets something wrong, add the rule here.
- Personal notes that shouldn't be committed go in CLAUDE.local.md
  (add it to your .gitignore).
- You can ask Claude Code to fill this in from what it can learn about the
  repo. Review what it writes.
-->

## Project

TODO: what this repo is and who uses it, in two or three sentences.

## Stack

TODO: languages and versions, frameworks, databases, and the platforms you
support. For example:

- Python 3.12, FastAPI, PostgreSQL 16
- Runs on Linux; developed on Linux and macOS

## Layout

TODO: the folders that matter and what lives in each. For example:

- `src/`: the application
- `tests/`: pytest; mirrors `src/`
- `docs/`: user docs

## Commands

TODO: the exact commands, from the repo root. For example:

```sh
make install     # install dependencies
make test        # run every test
make lint        # lint and type-check
make run         # start the app locally
```

Run the tests and the linter before you commit.

## Conventions

TODO: how code is written here. For example:

- Code style: what the formatter and linter enforce, and anything they don't.
- Tests: where they go, and what every change needs.
- Branch names: for example `fix-login-timeout`.
- Commit messages: for example an imperative subject under 72 characters.

## Pull requests

`/pr` opens pull requests, `/runbook` writes their runbooks and `/review`
reviews them, following this section. Change it to match how your repo
works; every line but the last is optional.

- Base branch: the remote's default branch.
- Runbooks: every PR gets one at `docs/runbooks/NNN.md`, where NNN is the PR
  number zero-padded to 3 digits. (Delete this line if you don't use
  runbooks; `/pr` then skips them unless `docs/runbooks/` exists.)
- Labels: none. (Or, for example: "exactly one of `release:patch`,
  `release:minor`, `release:major` or `release:none`".)
- Agents never merge. Open the PR, push fixes, and stop; a human merges.

## Never

TODO: add your own. These come with the starter:

- Never merge a pull request, push to the default branch or force-push.
- Never read or print secrets: `.env` files, keys, tokens, credentials.
- Never work around a guardrail. If one blocks a call, explain it and ask.
- Never push or open a PR under the user's own GitHub account when the bot
  identity isn't working; stop and say so.
- Never edit `.claude/settings.json`, `.claude/guardrails.json`,
  `.claude/hooks/`, `.claude/bot-identity.local.json` or the shipped skills
  in `.claude/skills/` (`pr`, `review`, `runbook`, `guardrail-blocked`); a
  human does.

## Agent setup

This repo uses [claude-code-starter](https://github.com/McCarthyCode/claude-code-starter):

- **Guardrails:** `.claude/hooks/guardrails.py` checks every Bash, Read,
  Grep, Edit, Write and NotebookEdit call against the rules in
  `.claude/guardrails.json` and denies the risky ones. The
  `guardrail-blocked` skill says what to do when that happens.
- **Bot identity:** when `.claude/bot-identity.local.json` is set up,
  commits, pushes and `gh` writes go out as the repo's GitHub App bot. Use
  `.claude/hooks/gh-bot` instead of `gh` for every GitHub write.
- **Commands:** `/pr`, `/runbook` and `/review`, in `.claude/skills/`.
