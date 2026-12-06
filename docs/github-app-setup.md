# Bot identity: set up your GitHub App

With a GitHub App of your own, the commits, pushes, pull requests, comments
and labels your Claude Code agent makes go out as the App's bot
(`your-app[bot]`), not as your personal account. You can tell its work from
yours at a glance, and its access is limited to what you grant the App.

Until you add the config file described below, the bot identity hooks do
nothing, and the agent works as you, exactly as before.

## Requirements

- Everything in the README's Requirements, plus the `openssl` command line
  tool. The hook signs the App's token request (an RS256 JWT) with it, since
  the hooks use Python's standard library only. Linux distributions ship
  OpenSSL; macOS ships LibreSSL as `openssl`; both work.
- `gh`, the GitHub CLI, if your agent opens pull requests or comments.
- The repo on github.com (GitHub Enterprise Server isn't supported).

## 1. Create the App

1. Go to **GitHub → Settings → Developer settings → GitHub Apps → New GitHub
   App** (for an organization: the organization's **Settings → Developer
   settings → GitHub Apps**).
2. **GitHub App name**: anything, such as `yourname-claude-agent`. The bot's
   login will be that name in lowercase with `[bot]` appended.
3. **Homepage URL**: any URL, such as your repo's.
4. **Webhook**: untick **Active**. The bot identity doesn't use webhooks.
5. **Repository permissions**, the minimum:

   | Permission    | Access         | Why                                       |
   |---------------|----------------|-------------------------------------------|
   | Contents      | Read and write | push branches                             |
   | Pull requests | Read and write | open and update PRs, label them           |
   | Issues        | Read and write | comment, label, open issues               |
   | Metadata      | Read-only      | required by GitHub for every App          |
   | Workflows     | Read and write | **only** if the agent edits `.github/workflows/` |

   Leave everything else at **No access**. Without Workflows, GitHub rejects
   a push that changes a workflow file, which is a reasonable default.

   Contents: write lets the App write to any branch through the API, so
   GitHub is the real backstop for your default branch: protect it with a
   ruleset that requires pull requests, with no bypass for the App (see
   step 5).
6. **Where can this GitHub App be installed?** **Only on this account**.
7. **Create GitHub App**. Note the **App ID** at the top of the App's page.

## 2. Install it on your repos

On the App's page, **Install App**, pick your account, choose **Only select
repositories**, and pick the repos the agent works in. After installing, the
browser is on a page whose URL ends in `/installations/<number>`: that number
is the **installation ID**. (You can find it again under **Settings →
Applications → Installed GitHub Apps → Configure**.)

## 3. Make a private key and store it outside the repo

On the App's page, under **Private keys**, **Generate a private key**. Your
browser downloads a `.pem` file. Move it somewhere private, outside every
repo, and make it readable by you only:

```sh
mkdir -p ~/.config/github-apps
mv ~/Downloads/your-app.*.private-key.pem ~/.config/github-apps/your-app.private-key.pem
chmod 600 ~/.config/github-apps/your-app.private-key.pem
```

The hook refuses a key inside the repo. Anyone with this key can act as the
App on every repo it's installed on, so treat it like a password; if it
leaks, delete it on the App's page and generate a new one.

## 4. Fill in the config

In your repo, copy `.claude/bot-identity.example.json` to
`.claude/bot-identity.local.json` and fill it in:

```json
{
  "app_id": "123456",
  "installation_id": "12345678",
  "private_key_path": "~/.config/github-apps/your-app.private-key.pem",
  "bot_login": "your-app[bot]",
  "bot_user_id": "987654321"
}
```

- `private_key_path` must be absolute or start with `~/`.
- `bot_login` and `bot_user_id` set the commit author. They're optional:
  leave both out and the hook looks them up from the App once and caches
  them. To fill them in yourself, the user ID is public:
  `gh api 'users/your-app[bot]' --jq .id`.
- The file is gitignored (the starter installs `.claude/.gitignore` for it)
  and the guardrails stop the agent from editing or deleting it. It holds no
  secret, only IDs and a path, but it's per clone. In a linked `git
  worktree`, the hooks read the main checkout's copy.

Check it, without printing any token:

```sh
python3 .claude/hooks/bot_identity.py whoami
# your-app[bot]	987654321+your-app[bot]@users.noreply.github.com
```

Then start Claude Code and ask the agent to make a commit on a branch and
push it. `git log -1 --format='%an <%ae>'` should show the bot, and so should
the push on GitHub.

## 5. Protect the default branch

The hooks refuse merges and the common API calls that write straight to the
default branch, and the guardrails refuse pushes to it, but they are
guardrails on your machine and can't know every API that writes to a branch. On
GitHub, add a ruleset for the default branch (**Settings → Rules → Rulesets →
New branch ruleset**, target the default branch) that requires a pull request
before merging, and don't add the App to its bypass list. Then nothing the bot
does can land on the default branch without a human merging it.

## How it works

`.claude/settings.json` registers `bot_identity.py` as a `PreToolUse` and a
`PostToolUse` hook for Bash, next to the guardrails.

- **Before each Bash call**, the hook parses the command the same way the
  guardrail hook does (pipes, `&&`, `$( )`, `bash -c`, `cd`, `git -C <dir>`,
  git and gh aliases) and finds the git and gh calls that write to this repo.
  If there are any, it adds a few lines in front of the command, so that
  whole call runs as the bot:
  - **Commits** (and merges, rebases, tags, notes): `GIT_AUTHOR_*` and
    `GIT_COMMITTER_*` are set to the bot, and commit signing is off for the
    call, since your signing key isn't the bot's. This needs no token, so it
    **fails open**: if the bot's identity can't be worked out, the commit goes
    ahead and the check below catches it.
  - **Pushes and gh writes** (anything but reads such as `gh pr view`, `gh pr
    list` or a `gh api` GET): an installation token goes to gh as `GH_TOKEN`
    and to git through a credential helper that only answers for
    `https://github.com`. Your own credential helpers and any github.com
    `http.extraHeader` are switched off for the call, and `git@github.com:`
    remotes are rewritten to HTTPS, so a push can't fall back to your SSH key
    or your stored credentials. This **fails closed**: the call is denied,
    with the reason, if the token can't be minted, if the push would go
    somewhere the token doesn't cover (an SSH host alias, another host), or
    if the command changes the environment or git config those protections
    rely on (`unset GH_TOKEN`, `env -u`, `env -i`, `sudo`,
    `GIT_CONFIG_COUNT`, `git -c credential.helper=...`, `GIT_SSH_COMMAND`
    and the like).
  - **Merges** (`gh pr merge`, the merge REST and GraphQL calls, including a
    query in a file) are denied, and so are the common API writes straight
    to a branch: moving the default branch's ref or a contents API write to
    it over REST, and the `updateRef`, `updateRefs` and
    `createCommitOnBranch` GraphQL mutations on any branch. The guardrails
    deny merges and pushes to the default branch too; the agent never
    merges. For everything else, the ruleset in step 5 is the backstop.
  - Another local clone of the same GitHub repo counts as this repo.
- **After each Bash call**, if this repo's HEAD moved to a new commit that
  isn't the bot's, the hook tells the agent to amend it
  (`git commit --amend --reset-author --no-edit`) before pushing.

The token is never written into the command, a hook's output or a log. The
added lines read it at run time, from a cache at
`~/.cache/claude-code-starter/bot-identity/` (or under `$XDG_CACHE_HOME`): a
folder only you can open, holding a file only you can read. Tokens last an
hour; the hook mints a new one when the cached one has under 10 minutes left.

### gh-bot

`.claude/hooks/gh-bot` runs `gh` with the bot's token without relying on the
hook:

```sh
.claude/hooks/gh-bot pr create --title "Fix the build" --body-file body.md
```

It fails closed (no config or no token: gh doesn't run) and refuses to merge.
Use it in scripts, or tell your agent to use it for every gh write if you
want a path that doesn't depend on the hook parsing the command.

## Limits

- **It covers what it can see.** The hook only sees git and gh calls in
  the Bash command itself. Anything else that writes to GitHub runs with
  your own credentials: a script, a Makefile or `python3 -c` that pushes,
  `find ... -exec git push`, other clients such as `hub`, and direct API
  calls such as `curl` with a token. (`gh auth token` would print *your*
  token, as would `gh auth status --show-token`; the guardrails deny both,
  but other ways to read your credentials exist.) Commits made that way are still caught by the after-call check.
  Run pushes and gh writes directly, or through `gh-bot`, and keep your own
  credentials out of the agent's reach where you can.
- **One repo per call.** A call that writes to this repo and another one is
  denied; run them separately. Writes to other repos are left alone (their
  own config, if any, applies there).
- **`--git-dir`, `--work-tree` and `GIT_DIR`** are refused for writes; `cd`
  into the repo or use `git -C <folder>`.
- **The token is in that call's environment.** An agent that deliberately
  prints `$GH_TOKEN` in a call that pushes will see it. The guardrails deny
  the other easy routes (reading a token cache file, running
  `bot_identity.py token` itself), but this one stays, and so does a
  recursive search of the cache's parent folder (`grep -r ~/.cache`). It's the bot's token,
  scoped to the App's permissions and repos, and expires within an hour,
  which is another reason to keep the App's permissions minimal.
- **Commands you run yourself** (with `!` in Claude Code, or in your own
  terminal) don't go through hooks and use your identity, as they should.

## Turning it off

Delete `.claude/bot-identity.local.json`. To revoke the bot's access, uninstall
the App or delete its private key on GitHub.

## Troubleshooting

- **"couldn't get an installation token (... HTTP 401 ...)"**: the App ID
  doesn't match the key, the key was deleted on GitHub, or this machine's
  clock is off by more than a minute (the App's token request is only valid
  for a few minutes from the local time).
- **"HTTP 404"**: the installation ID is wrong, or the App was uninstalled.
- **"the openssl command isn't installed"**: install OpenSSL (or LibreSSL).
- **"... even after the bot's rewrites to https://github.com/"**: the remote
  uses an SSH host alias from `~/.ssh/config` (such as `github-work:`), or a
  `remote.<name>.pushurl` that a `url.*.insteadOf` in your git config turns
  into an SSH URL. Point it at github.com:
  `git remote set-url origin https://github.com/owner/repo.git` (and remove
  any `pushurl`).
- **"sets an http.*.extraHeader"**: the repo's git config has an
  authorization header for GitHub, often left by `actions/checkout`. Remove
  it with `git config --unset-all http.https://github.com/.extraheader`.
- **A push is rejected for a workflow file**: give the App the Workflows
  permission, or push that change yourself.
