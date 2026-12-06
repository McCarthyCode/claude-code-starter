# Commands and skills

The starter installs three slash commands and one example skill into
`.claude/skills/`. Claude Code picks them up when it starts in your repo.

| Command | What it does | Changes anything? |
| --- | --- | --- |
| `/pr [what it's about]` | Branches off the default branch if you're on it, commits, pushes and opens a pull request as your [bot](github-app-setup.md), then adds a runbook if your repo uses them. | Yes: commits, pushes, opens a PR. Never merges. |
| `/runbook [PR number]` | Writes `docs/runbooks/NNN.md` for the PR: what changed, how to verify it, how to roll it back. | Writes one file; doesn't commit. |
| `/review [PR number or branch]` | Reviews the current branch, or a PR, against your `CLAUDE.md` rules and for bugs, and reports numbered findings or `no findings @ <sha>`. | No: read-only. |

And one skill that Claude uses on its own:

| Skill | When Claude uses it |
| --- | --- |
| `guardrail-blocked` | Right after a [guardrail](guardrails.md), the bot identity hook or `gh-bot` denies a call: it explains the block, offers a safe way to the same goal, and drafts a rule change for you to make if you want one, instead of retrying around the block. |

## Why skills, not `.claude/commands/`

Claude Code has merged custom commands into skills: a file at
`.claude/commands/pr.md` and one at `.claude/skills/pr/SKILL.md` both give you
`/pr`. Its [docs](https://code.claude.com/docs/en/skills) recommend skills for
new work, since a skill is a folder that can hold supporting files next to
`SKILL.md`. So all four ship as skills. A command you can type is a skill
with `disable-model-invocation: true` in its frontmatter, so Claude only runs
it when you ask: `/pr` and `/review` are set that way. `/runbook` isn't, so
that `/pr` can use it.

`/review` replaces Claude Code's built-in `/review` (an alias of its bundled
`/code-review`) in this repo. `/code-review` still runs the built-in one. If
you'd rather keep the built-in `/review`, rename the folder and the `name:`
field, for example to `rules-review`.

## /pr and the bot identity

`/pr` is built on the [bot identity](github-app-setup.md):

- It starts with `python3 .claude/hooks/bot_identity.py whoami`, for the
  bot's commit name and email, and `.claude/hooks/gh-bot repo view`, which
  needs a working token and the App installed on the repo. If either fails
  (no `.claude/bot-identity.local.json`, a broken config, a bad key, the App
  not installed, no token), `/pr` stops **before committing or pushing anything**, says why, and points
  you to the setup guide. It never falls back to your own GitHub account. If
  you then ask it to just commit, it commits on a branch under your own name
  and leaves pushing and the PR to you.
- It commits with a plain `git commit` (the hook sets the bot as author) and
  checks the author before pushing.
- The push goes through the bot identity hook, which gives it the bot's
  token or denies it.
- It opens the PR with `.claude/hooks/gh-bot pr create`, which refuses to
  run without the bot's token, rather than plain `gh`.
- It never merges, never pushes to the default branch and never
  force-pushes. The guardrails and the bot identity hook deny those anyway.

## Adapting them to your repo

The commands read the "Pull requests" section of your `CLAUDE.md`, so most
changes go there rather than into the skills:

- **Runbooks** are optional. `/pr` writes one when `CLAUDE.md` asks for them
  or `docs/runbooks/` exists, at `docs/runbooks/NNN.md` (the PR number
  zero-padded to 3 digits) unless `CLAUDE.md` names another path. Delete the
  runbook line from `CLAUDE.md` to turn them off.
- **Labels** are optional. `/pr` adds only the labels `CLAUDE.md` names, such
  as a release label; by default, none.
- **Branch names and commit style** come from your `CLAUDE.md` and your
  history.
- **Review rules** are your `CLAUDE.md`: `/review` checks the change against
  it, including the "Never" list.

To change what a command does, edit its `SKILL.md`; it's plain Markdown with
a short YAML header. You edit it, not the agent: the [guardrails](guardrails.md)
protect the four shipped skill folders, so the agent can't rewrite `/pr` or
`/review` (or delete them, or copy another folder over them) and change what
it's told to do. Skills you add stay editable by the agent unless you protect
them too, with two lines in `protected-paths` (see
[docs/guardrails.md](guardrails.md#path-patterns)). To add your own command, make
`.claude/skills/<name>/SKILL.md` with at least a `description`; see
`guardrail-blocked` for a skill Claude uses on its own, and the Claude Code
[skills docs](https://code.claude.com/docs/en/skills) for every field.
