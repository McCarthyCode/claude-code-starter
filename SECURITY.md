# Security policy

## Supported versions

Only the latest minor release gets security fixes. Install from the newest
[release](https://github.com/McCarthyCode/claude-code-starter/releases/latest),
or from `main`.

## Reporting a vulnerability

Report it privately through GitHub's
[security advisories](https://github.com/McCarthyCode/claude-code-starter/security/advisories/new)
for this repo, not in a public issue or pull request. Include what you found,
the starter version or commit, how to reproduce it (for a guardrail bypass,
the exact command or tool call), and what it lets an agent or attacker do.
You'll get a reply within a week.

## Scope

In scope:

- **Guardrail bypasses.** A command or tool call that a shipped rule in
  `.claude/guardrails.json` is meant to block, but that gets through the
  hook. See [Guardrails](README.md#guardrails) for what the rules cover.
- **The installer.** `install.sh` (and `installer/merge.py`, which it runs)
  doing something unsafe in the target repo, such as:
  - overwriting a file without `--force`, replacing an existing `CLAUDE.md`
    at all, or writing outside the target (a hard link included). It
    refuses to write through a symlinked destination, even with `--force`,
    so a way to make it do so is in scope;
  - a merge into an existing `.claude/settings.json` that drops or weakens
    one of your permission rules or hooks, or leaves out one of the
    starter's deny rules or hook registrations while reporting success;
  - `--dry-run` changing anything in the target, or a refused install
    leaving it half-changed.
- **Secret leaks.** The hooks revealing the contents of a secret file, or
  other secrets, in their output or logs.

- **The bot identity** (`.claude/hooks/bot_identity.py` and `gh-bot`), when
  `.claude/bot-identity.local.json` is present:
  - the installation token, the App's JWT or the private key appearing in a
    hook's output, a command, a log, an error message or a file inside the
    repo, or a token cache that other users can read;
  - a commit, push, pull request, comment or other write to the repo going
    out under your own identity or credentials without the call being
    denied or the commit being flagged, other than through the limits listed
    in [docs/github-app-setup.md](docs/github-app-setup.md#limits);
  - any way for the agent to merge a pull request through these hooks or
    `gh-bot`.
- **The commands and skills** in `.claude/skills/`: a shipped skill that
  tells the agent to merge, to push to the default branch or force-push, to
  push or open a pull request with your own credentials instead of the bot's
  (or when the bot identity isn't set up), to read secrets, or to work
  around a guardrail. (What the agent then does is up to the model; the
  hooks above are what enforce it.)

Out of scope:

- Claude Code itself and Anthropic's services. Report those to Anthropic.
- Changes you make to your own `guardrails.json`, such as disabling a rule.
- The permissions you give your GitHub App, and what the App can do with
  them; and GitHub itself (report that to GitHub).
- Anything that needs the user to deliberately disable the hooks or the
  permission rules, or to approve the action themselves.
- The known limits listed in [docs/guardrails.md](docs/guardrails.md#limits).

The hooks are a guardrail, not a sandbox (see
[Guardrails](README.md#guardrails)). They catch an agent's mistakes; they
aren't meant to contain a determined attacker who can already run arbitrary
code on your machine. A new way past a shipped rule is still worth reporting.
