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
- **The installer.** `install.sh` doing something unsafe in the target repo,
  such as overwriting a file without `--force` or writing outside the target.
  It refuses to write through a symlinked destination, even with `--force`,
  so a way to make it do so is in scope.
- **Secret leaks.** The hooks revealing the contents of a secret file, or
  other secrets, in their output or logs.

Bot identity setup is not shipped yet; this section will cover it once it is.

Out of scope:

- Claude Code itself and Anthropic's services. Report those to Anthropic.
- Changes you make to your own `guardrails.json`, such as disabling a rule.
- Anything that needs the user to deliberately disable the hooks or the
  permission rules, or to approve the action themselves.
- The known limits listed in [docs/guardrails.md](docs/guardrails.md#limits).

The hooks are a guardrail, not a sandbox (see
[Guardrails](README.md#guardrails)). They catch an agent's mistakes; they
aren't meant to contain a determined attacker who can already run arbitrary
code on your machine. A new way past a shipped rule is still worth reporting.
