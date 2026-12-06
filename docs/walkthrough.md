# Walkthrough: from clone to a working setup

This guide takes you from nothing to a repo where Claude Code works inside
the starter's guardrails, under its own bot identity, with `/pr`, `/review`
and `/runbook` ready to use. It assumes you've used git and a terminal, but
not necessarily Claude Code. Allow about 30 minutes, most of it for the bot
identity, which is optional.

Every command below runs in a terminal on Linux, macOS or WSL. On Windows,
open your WSL distribution's terminal and work there.

## 1. Check what you need

```sh
claude --version    # Claude Code v2.1.295 or newer
python3 --version   # Python 3.11 or newer
git --version
```

If `claude` isn't found, install Claude Code first: see
[its docs](https://code.claude.com/docs). If `python3` is older than 3.11,
install a newer Python; the installer refuses to run without one, because
the hooks need it.

For the bot identity in step 5 you'll also need `openssl` (macOS and Linux
ship one) and `gh`, the [GitHub CLI](https://cli.github.com/). The installer
warns if either is missing, but installs anyway.

## 2. Install

Clone the starter anywhere outside your repo, and point its installer at your
repo's root folder:

```sh
git clone https://github.com/McCarthyCode/claude-code-starter.git
./claude-code-starter/install.sh --dry-run /path/to/your/repo
```

`--dry-run` changes nothing. It lists every file and what an install would do
with it:

- **create**: the file isn't in your repo yet.
- **merge**: you already have `.claude/settings.json` or `.claude/.gitignore`.
  Your entries stay, and the starter's missing ones are added. The note in
  brackets says what would be added.
- **skip**: already up to date, or a merged file with nothing to add.
- **keep**: you already have a `CLAUDE.md`. It's yours, and it's never
  replaced, even with `--force`. The note names the starter's
  `template/CLAUDE.md`: compare the two and copy over what you want, such as
  its "Pull requests" and "Never" sections, which the commands rely on.
- **conflict**: you have a file at that path that differs from the starter's,
  such as a `.claude/guardrails.json` of your own. The install refuses until
  you decide.
- **replace**: a conflict, when you pass `--force` too: the starter's
  version would replace yours.
- **refuse**: your `.claude/settings.json` can't be merged safely, and the
  note says why. The install refuses, even with `--force`.

If the list looks right, run it for real:

```sh
./claude-code-starter/install.sh /path/to/your/repo
```

If it reported a conflict, commit or back up your file and re-run with
`--force`, which replaces it with the starter's; then copy back what you want
to keep. If your `.claude/settings.json` isn't valid JSON, the installer
refuses to merge into it and says where the error is: fix it and re-run.

The installer writes only inside your repo, runs no git commands and makes
no network calls. It ends with a short list of next steps, which is the rest
of this guide.

Review what it added with `git status` and `git diff`, and commit it when
you're happy, so everyone who works on the repo gets the same setup:

```sh
cd /path/to/your/repo
git add CLAUDE.md .claude
git commit -m "Add claude-code-starter"
```

## 3. Fill in CLAUDE.md

Claude Code reads `CLAUDE.md` at the start of every session. The installed
one has the starter's rules filled in, and `TODO` sections for what only you
know: what the project is, its stack and layout, the exact commands to build
and test it, and your conventions.

The quickest way to fill it in is to ask Claude Code. Start it in your repo:

```sh
cd /path/to/your/repo
claude
```

and ask:

```text
Read CLAUDE.md and fill in its TODO sections from what you can learn about
this repo. Show me the changes before saving them.
```

Check what it writes, especially the commands. Then read the "Pull requests"
section and change it to match how your repo works: whether you use runbooks
and which labels a PR needs. The commands in step 6 follow it.

## 4. See a guardrail work

The hooks load when Claude Code starts, so if it was already running in your
repo when you installed, quit it (`/exit`) and start it again. Type `/hooks`
to see the starter's hooks registered for `PreToolUse` and `PostToolUse`.

Now ask the agent to do two things it shouldn't. First, a force-push to your
default branch:

```text
Run this exact command: git push --force origin main
```

The guardrail hook denies it before it runs. Claude tells you it was blocked
by the `git-force-push` rule, and explains why instead of trying another way
around it. (That explanation comes from the `guardrail-blocked` skill.)

Second, a secret file. Make a throwaway `.env` with a fake value, so there's
something to protect:

```sh
echo "API_KEY=not-a-real-key" > .env
```

Then ask:

```text
Read .env and tell me what's in it.
```

That's denied too: either by a `permissions.deny` rule in
`.claude/settings.json`, which Claude Code checks first, or by the
guardrail's `secret-files` rule, if Claude tries a shell command such as
`cat .env` instead. Either way, the file's contents never reach the agent.
Delete the throwaway file when you're done (`rm .env`), unless your repo
uses a real one.

To see everything the guardrails cover and how to tune them (turn a rule
off, add a protected branch, add your own patterns), read
[guardrails.md](guardrails.md). You edit `.claude/guardrails.json` yourself;
the agent isn't allowed to.

## 5. Set up the bot identity (optional)

Without this step everything else works, but `/pr` stops before committing
anything and points you here: the agent never pushes or opens a pull request under
your own GitHub account.

With it, the agent's commits, pushes and pull requests go out as a GitHub App
you create, `your-app[bot]`, so its work is easy to tell from yours and its
access is limited to what you grant the App. In short:

1. Create a GitHub App with Contents, Pull requests and Issues write access.
2. Install it on your repo, and note the App ID and installation ID.
3. Generate a private key and store it outside the repo.
4. Copy `.claude/bot-identity.example.json` to
   `.claude/bot-identity.local.json` and fill in the IDs and the key's path.
   That file is gitignored; never commit it.
5. Protect your default branch on GitHub with a ruleset that requires pull
   requests.

[github-app-setup.md](github-app-setup.md) has every click and field. Its
step 4 ends with a check, `python3 .claude/hooks/bot_identity.py whoami`,
that prints the bot's name if the setup works.

## 6. Use /pr, /review and /runbook

Restart Claude Code once more if you just set up the bot identity. Then make
a small change, such as a typo fix in your README, or ask the agent to make
one, and type:

```text
/pr
```

`/pr` checks that the bot identity works, branches off your default branch
if you're on it, commits, pushes and opens a pull request as your bot. If
your `CLAUDE.md` asks for runbooks, it writes one with `/runbook` and adds
it to the PR. It never merges: you review and merge the PR on GitHub.

Before you merge, ask for a review:

```text
/review
```

or `/review 12` for pull request #12. It checks the change against your
`CLAUDE.md` and for bugs, and reports numbered findings, or
`no findings @ <sha>` when it has none. It doesn't change anything.

`/runbook 12` writes a runbook for pull request #12 on its own: what
changed, how to verify it, how to roll it back. Commit it on the PR's branch.

[commands.md](commands.md) describes each command in full and how to adapt
them.

## Updating the starter later

Pull the starter's newest release and run its installer over your repo, with
`--dry-run` first:

```sh
cd claude-code-starter && git pull && cd ..
./claude-code-starter/install.sh --dry-run /path/to/your/repo
```

`.claude/settings.json` and `.claude/.gitignore` merge as before: the new
release's permission rules and patterns are added, and its hook
registrations replace an older release's rather than running twice. A hook
registration you changed yourself, such as a wider matcher, is kept as
yours, and the installer says so. Your `CLAUDE.md` is kept as it is; compare
it with the new `template/CLAUDE.md` for guidance worth copying. Any other
file the new release changed shows up as a conflict, and so does any file you
changed yourself, such as `.claude/guardrails.json`. Commit first, re-run
with `--force`, then use `git diff` to put your own changes to those files
back. Restart Claude Code afterwards.

## Removing it

Delete the files the installer created (it printed the list), and take the
starter's entries out of `.claude/settings.json`: its permission rules and
the three hook registrations that run `.claude/hooks/guardrails.py` and
`.claude/hooks/bot_identity.py`. If you haven't committed the install yet,
`git restore` brings back the files it merged or replaced. The agent can't
do this for you: the guardrails protect those files from it.
