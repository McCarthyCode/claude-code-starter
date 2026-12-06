# Claude Code Starter

[![CI](https://img.shields.io/github/actions/workflow/status/McCarthyCode/claude-code-starter/ci.yml?branch=main&label=CI)](https://github.com/McCarthyCode/claude-code-starter/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/actions/workflow/status/McCarthyCode/claude-code-starter/release.yml?branch=main&label=release)](https://github.com/McCarthyCode/claude-code-starter/actions/workflows/release.yml)
[![latest](https://img.shields.io/github/v/release/McCarthyCode/claude-code-starter?sort=semver&label=latest)](https://github.com/McCarthyCode/claude-code-starter/releases/latest)
[![license](https://img.shields.io/github/license/McCarthyCode/claude-code-starter?label=license)](LICENSE.txt)
[![platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20WSL-lightgrey)](#supported-platforms)
[![python](https://img.shields.io/badge/python-3.11%2B-blue?logo=python&logoColor=white)](#requirements)

A drop-in [Claude Code](https://claude.com/claude-code) setup for your
repository. Clone it, run one command, and your agent works inside safe limits:

- **Guardrail hooks** that block risky commands before they run: force-pushing
  to the default branch, deleting outside the repo, reading secret files, piping
  downloads into a shell, and more. You can tune every pattern.
- **A bot identity you bring yourself.** Commits and pull requests the agent
  makes go out under your own GitHub App, not your personal account, and never
  get merged by the agent.
- **Slash commands and skills** for opening a PR, writing its runbook and
  reviewing a change.
- **A `CLAUDE.md` template** that tells the agent how your project works.

## Requirements

- [Claude Code](https://claude.com/claude-code) v2.1.295 or newer. Older
  versions run the hooks, but a hook that crashes, times out or can't start
  lets the call through instead of blocking it.
- `python3` 3.11 or newer, for the hooks. They use the standard library only,
  so there's nothing to `pip install`.
- `git` and `bash`.
- For the [bot identity](#bot-identity) only: the `openssl` command (OpenSSL
  or LibreSSL; macOS and Linux ship one), and `gh` if the agent opens PRs.

## Install

### Option 1: quickstart

Clone the starter, then run one command, pointing it at the root of your
repo:

```sh
git clone https://github.com/McCarthyCode/claude-code-starter.git
./claude-code-starter/install.sh /path/to/your/repo
```

Then restart Claude Code in your repo and fill in `CLAUDE.md`; the installer
prints the next steps. [docs/walkthrough.md](docs/walkthrough.md) takes you
from here to a working setup, step by step: trying a guardrail, setting up
the bot identity, and your first `/pr`.

What the installer does, whichever way you run it:

- **Creates** the files under `template/` in your repo, at the same paths,
  and makes the hooks executable.
- **Merges** `.claude/settings.json` and `.claude/.gitignore` if you already
  have them: your permissions, hooks and other settings stay, and the
  starter's missing permission rules, hook registrations and ignore patterns
  are added, once. A starter hook registration you changed is kept as
  yours. If your `settings.json` can't be merged safely (it isn't
  valid JSON, say), it refuses and says why.
- **Keeps your `CLAUDE.md`** if you already have one, even with `--force`,
  and says so. Compare it with the starter's `template/CLAUDE.md` to pick up
  its guidance.
- **Refuses** to overwrite any other file you already have that differs,
  such as a `.claude/guardrails.json` you tuned, and lists them all without
  changing anything. Re-run with `--force` to replace them.
- **Writes only inside your repo.** If a folder or file it would write to
  there (such as `.claude/`) is a symlink, it refuses and changes nothing,
  even with `--force`. It runs no git commands and makes no network calls.
- **Checks prerequisites** first: it stops if `python3` is missing or older
  than 3.11, and warns if `openssl` or `gh` is missing (only the bot
  identity needs them).

`--dry-run` prints what it would create, merge, replace or skip, and any
refusal, and changes nothing. Running it again is harmless, and running a
newer release over an older install upgrades it: see
[Updating](docs/walkthrough.md#updating-the-starter-later).

### Option 2: let Claude Code do it

Start Claude Code in your repo and paste this prompt. It has Claude read the
installer and preview the install before running it, stop and ask you
before overwriting anything, and leave committing to you. Depending on your
permission settings, Claude Code also asks before each command it runs.

```text
Install claude-code-starter (https://github.com/McCarthyCode/claude-code-starter)
into this repository:

1. Make a temporary folder with `mktemp -d /tmp/claude-code-starter.XXXXXX`
   and note the path it prints. Clone the starter into it with
   `git clone --depth 1`.
2. Read install.sh from that clone in full. Then run it with `--dry-run`
   and the root of this repo (`git rev-parse --show-toplevel`) as its
   argument, and tell me in a few lines what it will create, merge and skip.
3. Run that install.sh again without --dry-run. Don't pass --force.
4. If it reports conflicts, it changes nothing. Show me each conflicting
   file and how it differs from the starter's version, then ask me whether
   to re-run with --force. Only pass --force if I say yes.
5. If the installer kept my existing CLAUDE.md, compare it with
   template/CLAUDE.md in the clone and propose the sections worth adding,
   especially "Pull requests" and "Never". Otherwise, read the CLAUDE.md
   that was installed and offer to fill in its TODO sections from what you
   can learn about this repo. Either way, ask before editing it.
6. Show me what changed with `git status`. Then delete the temporary folder
   with `rm -rf` followed by the exact path from step 1, written out in
   full rather than in a shell variable. If a guardrail still blocks that,
   tell me the path and I'll delete it. Don't commit or push anything;
   I'll review and commit myself. Remind me to restart Claude Code so the
   hooks load.
```

Step 6 is written for the guardrails: once they're active, `rm -r` outside
the repo is allowed only inside a temporary folder such as `/tmp`, and only
with a path the hook can read, not a variable it can't resolve.

To undo an install before you commit: `install.sh` prints every file it
created, merged or replaced. Delete the ones it created, and use
`git restore <file>` to bring back a tracked file it merged or replaced.

## Guardrails

`template/.claude/hooks/guardrails.py` is a `PreToolUse` hook. Claude Code runs
it before every Bash, Read, Grep, Edit, Write and NotebookEdit call, and it
denies the call, telling the agent which rule blocked it and why, when the
call would:

- run `rm -r` on anything outside the repo (temporary folders excepted), or
  on the repo root, `~` or `/`;
- force-push, or push straight to the default branch (detected from the
  remote, not assumed to be `main`);
- merge a pull request or branch, with `gh pr merge`, a gh alias or the
  GitHub API;
- read `.env` files (but not `.env.example`), private keys, or credentials
  files, with the Read tool or a shell command such as `cat`, `source` or `cp`;
- pipe a download into a shell (`curl ... | sh`, `sh -c "$(curl ...)"`,
  `bash <(wget ...)`);
- send `DROP DATABASE`, `DROP TABLE`, `TRUNCATE` or a `DELETE` with no `WHERE`
  to `psql`, `mysql` or `sqlite3`;
- write inside `.git/`, or change the guardrails, the Claude Code settings,
  the bot identity config or the shipped skills themselves;
- read the [bot identity](#bot-identity)'s token from its cache or print it
  with `bot_identity.py token`.

Bash commands are split the way a shell would split them, so the checks also
see commands joined with newlines, `&&`, `||`, `;` or `|`, inside `$( )`,
backticks, `bash -c`, `eval` and heredocs, behind `sudo`, `env` or quoting
tricks, through brace expansion, and through git and gh aliases.

**Tuning.** The rules live in `.claude/guardrails.json` in your repo: turn one
off with `"enabled": false`, add secret-file patterns or extra protected
branches, or add your own `command_regex` rules. See
[docs/guardrails.md](docs/guardrails.md) for the format. The agent can't edit
that file itself; you do.

**It fails closed.** If `guardrails.json` is missing or malformed, if a command
can't be parsed, or if the hook itself breaks, the call is denied with a
message saying why.

**Limits.** Hooks are a guardrail, not a sandbox. They stop an agent from
making a costly mistake; they won't stop a determined user, and a shell trick
the parser doesn't model (a script written to disk and then run, an encoded
payload, an alias) can get past them. That's why the starter layers them:
`permissions.deny` rules in `.claude/settings.json` block the most sensitive
reads before the hook even runs, and the hook catches what those rules can't
express. Keep reviewing what the agent does.

## Bot identity

Bring your own GitHub App, and the agent's commits, pushes, pull requests,
comments and labels go out as the App's bot (`your-app[bot]`), never as your
personal account. Create the App, install it on your repos, and put its IDs
and key path in `.claude/bot-identity.local.json` (gitignored); without that
file, nothing changes. [docs/github-app-setup.md](docs/github-app-setup.md)
walks through it.

The hooks in `.claude/hooks/bot_identity.py` work like this:

- Before a Bash call that commits, the commit author is set to the bot. If
  that can't be done, the commit goes ahead, and the check after the call
  tells the agent to amend it before pushing.
- Before a push or a gh write, the call gets a short-lived installation
  token. If there's no token, or the push would use your own credentials
  (an SSH host alias, say), the call is denied. The token never appears in
  the command or in any output.
- Merges, and the common API calls that write straight to a branch, are
  refused; a ruleset on GitHub is the real backstop (see the setup doc).

`.claude/hooks/gh-bot` runs `gh` as the bot without relying on the hook,
and refuses to run if it can't. See the setup doc for the limits: the hook
sees only the commands in the Bash call, not what a script runs.

## Commands and skills

The starter adds three slash commands and one example skill, under
`.claude/skills/`:

- **`/pr`** branches off the default branch if you're on it, commits, pushes
  and opens a pull request as your bot, with a runbook if your repo uses
  them. Without a working [bot identity](#bot-identity) it stops before
  committing and says why; it never opens the PR under your own account, and
  never merges.
- **`/runbook`** writes `docs/runbooks/NNN.md` for the current PR: what
  changed, how to verify it, how to roll it back.
- **`/review`** reviews the current branch or a PR against your `CLAUDE.md`
  rules and for bugs, and reports numbered findings or `no findings @ <sha>`.
  It's read-only.
- **`guardrail-blocked`**, a skill Claude uses on its own when a guardrail
  denies a call: explain the block and offer a safe alternative, instead of
  retrying around it.

Runbooks and PR labels are optional: the commands follow the "Pull requests"
section of your `CLAUDE.md`. See [docs/commands.md](docs/commands.md).

## Supported platforms

- **Linux** and **macOS** are supported. CI tests every change on Ubuntu and
  macOS.
- **Windows via [WSL](https://learn.microsoft.com/windows/wsl/)** is
  supported: run Claude Code and the installer inside your WSL distribution.
- **Native Windows isn't supported.** There, Claude Code runs hooks through Git
  Bash, with different Python launchers, paths and line endings, which the hooks
  don't handle yet. Native support may come in a later release if there's
  demand.

## Layout

```
.
├── template/                          what install.sh copies into your repo
│   ├── CLAUDE.md                      instructions for the agent, filled in for your project
│   └── .claude/                       settings, hooks and skills
│       ├── settings.json              permission rules and hook registrations
│       ├── guardrails.json            the guardrail rules, yours to tune
│       ├── bot-identity.example.json  copy to bot-identity.local.json for the bot
│       ├── hooks/                     guardrails.py, bot_identity.py, gh-bot
│       └── skills/                    /pr, /runbook, /review and guardrail-blocked
├── install.sh                         ./install.sh [--dry-run] [--force] /path/to/repo
├── installer/                         merge.py, which merges settings.json and .gitignore
│                                      for install.sh, and previous-hooks.json
├── tests/                             pytest suite, including an end-to-end install test
├── docs/                              the walkthrough, and guides for using and maintaining
│                                      the starter
└── .github/workflows/                 CI and release automation
```

## How releases work

Versions follow [Semantic Versioning 2.0.0](https://semver.org/):

> Given a version number MAJOR.MINOR.PATCH, increment the:
>
> 1. MAJOR version when you make incompatible API changes
> 2. MINOR version when you add functionality in a backward compatible manner
> 3. PATCH version when you make backward compatible bug fixes
>
> Additional labels for pre-release and build metadata are available as
> extensions to the MAJOR.MINOR.PATCH format.

Here the "API" is what your repo depends on once the starter is installed:

- the files `install.sh` installs and where they land (`CLAUDE.md`,
  `.claude/settings.json`, `.claude/guardrails.json`, `.claude/hooks/`,
  `.claude/skills/`), and the names of the commands and skills;
- the `guardrails.json` format (see [docs/guardrails.md](docs/guardrails.md));
- the hook registrations and permission rules in `.claude/settings.json`;
- `install.sh`'s command line and flags (`--force`, `--dry-run`), and which
  files it merges rather than copies;
- the [requirements](#requirements) an install depends on: the oldest
  supported `python3` (3.11) and Claude Code version (v2.1.295). Raising
  either one is a breaking change;
- the bot identity config format (`.claude/bot-identity.local.json`; see
  [docs/github-app-setup.md](docs/github-app-setup.md)).

This repo doesn't use pre-release or build labels. While the version is
`0.x`, the starter is still taking shape, and as semver allows for `0.y.z`,
a minor release may break things; from `1.0.0` on, only a major release will.

Every pull request to `main` carries exactly one release label:
`release:patch`, `release:minor`, `release:major`, or `release:none` for a
change to this repo's own docs. On each push to `main`, the Release workflow
bumps the latest `vX.Y.Z` tag by the highest label among the PRs merged since
that tag and publishes a GitHub release with generated notes. If they're all
`release:none`, nothing is released, and those changes go out with the next
release. [docs/maintaining.md](docs/maintaining.md#releases) has the details,
including how to release by hand.

Tags, and the "latest" badge above, read `vX.Y.Z`, for example `v0.2.0`. The
version itself is `X.Y.Z`; as the
[semver FAQ](https://semver.org/#is-v123-a-semantic-version) puts it, "v1.2.3"
is not a semantic version, but prefixing one with `v` is a common way to show
it's a version number in a tag name.

## Security

To report a vulnerability, such as a way past a guardrail, see
[SECURITY.md](SECURITY.md). Please don't open a public issue.

## Contributing

See [CLAUDE.md](CLAUDE.md) for how this repo is worked on, and
[docs/maintaining.md](docs/maintaining.md) for CI and releases.

## License

[MIT](LICENSE.txt)
