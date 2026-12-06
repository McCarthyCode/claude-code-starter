# Guardrails

How the guardrail hook works, and how to tune `.claude/guardrails.json`. For
a summary, see "Guardrails" in the [README](../README.md).

## How it runs

`.claude/settings.json` registers the guardrail hook as a `PreToolUse` hook
for the Bash, Read, Grep, Edit, Write and NotebookEdit tools (next to the
[bot identity](github-app-setup.md) hooks, which only change git and gh
calls):

```json
"command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/guardrails.py\""
```

`$CLAUDE_PROJECT_DIR` is the project root, so the hook works from any working
folder. Claude Code sends the tool call as JSON on stdin. The hook loads
`.claude/guardrails.json` from the project root and checks the call against
every enabled rule:

- **Allowed:** it prints nothing and exits 0. The call then goes through Claude
  Code's normal permission checks, so the hook never approves anything on its
  own.
- **Denied:** it prints a `PreToolUse` decision and exits 0:

  ```json
  {
    "hookSpecificOutput": {
      "hookEventName": "PreToolUse",
      "permissionDecision": "deny",
      "permissionDecisionReason": "Blocked by guardrail `git-force-push`: ..."
    }
  }
  ```

  Claude sees the reason: the rule's id, what was blocked, the rule's
  description, and an instruction to ask you rather than work around it.

### Failing closed

Claude Code treats a hook that exits with any non-zero code other than 2 as a
non-blocking error and lets the call through, so failing closed has to be
explicit:

- `guardrails.json` missing, not valid JSON, or not in the format below:
  every guarded call is denied, with a reason that says what's wrong.
- A Bash command the hook can't parse (an unterminated quote, say), or one
  that nests shells and substitutions more than 8 levels deep: denied.
- Hook input that isn't the expected JSON, a Python older than 3.11, or any
  unexpected error in the hook: it writes the error to stderr and exits 2,
  which blocks the call.
- The hook registration sets `"onFailure": "block"`, so a timeout or a hook
  that can't start (no `python3` on `PATH`, for example) also blocks. This
  needs Claude Code v2.1.295 or newer. On older versions those failures are
  non-blocking, so the call goes through unchecked; everything above still
  fails closed.

The agent can't fix a broken `guardrails.json` itself, because the file is
protected (see `protected-paths` below); you do.

## The rules file

```json
{
  "version": 1,
  "rules": [
    {
      "id": "git-force-push",
      "check": "git_force_push",
      "description": "No force-pushing: ..."
    }
  ]
}
```

Every rule has:

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | A unique name, shown in the deny reason. |
| `check` | yes | Which built-in check runs this rule (table below). |
| `description` | yes | Why the rule exists. Shown to the agent when it denies. |
| `enabled` | no | `false` turns the rule off. Defaults to `true`. |

plus the fields its check uses. Unknown checks, duplicate ids, bad regular
expressions and wrongly typed fields are all errors, and an error fails
closed.

### Checks

| `check` | What it blocks | Fields |
| --- | --- | --- |
| `rm_outside_repo` | `rm -r` (any spelling of `-r`/`-R`/`--recursive`) whose target is outside the project, is the project root or a folder holding it, is your home folder or one holding it, or is a glob that matches everything in the root (`rm -rf *`). Also denied: targets the hook can't resolve (an unknown `$VAR`, `$(...)`) and targets from `xargs`. A target named with a trailing slash (`link/`) is checked where the symlink points, since `rm` follows it. Paths strictly inside an `allow_outside` folder are allowed, but never the folder itself or everything in it (`rm -rf /tmp/*`). `$TMPDIR` there is read from the hook's own environment, so a command can't move it. | `allow_outside`: folders the agent may delete inside, by default the temporary folders (`/tmp`, `/private/tmp`, `/var/tmp`, `$TMPDIR`). Set it to `[]` to keep `rm -r` inside the project only. |
| `git_force_push` | `git push` with `-f`, `--force`, `--force-with-lease`, `--mirror`, or a `+refspec`. Also git config that changes what push or an alias does: `git -c` or `--config-env` with `alias.*`, `push.*`, `remote.*.push`/`pushurl`/`url`, `branch.*.remote`/`merge`; the same keys through `git config`; `GIT_CONFIG_*` variables on a push or an alias; and a git subcommand the hook can't resolve. | none |
| `git_push_default_branch` | `git push` that updates the default branch: an explicit refspec (`main`, `HEAD:main`, `x:refs/heads/main`, `--delete main`), `--all`, or a plain `git push` while on it. Earlier `git switch`, `checkout` and two-argument `rebase` in the same command are followed, so `git switch main && git push` is caught. A destination the hook can't resolve (`HEAD:$DEST`, a detached HEAD, or a switch to a branch it can't name) is denied too. The default branch is read from `refs/remotes/<remote>/HEAD`. | `protected_branches`: more branch names to protect. `fallback_default_branches`: used when the remote's HEAD isn't known (default `["main", "master"]`). |
| `pr_merge` | `gh pr merge`, `gh alias set`/`import` of an alias that merges, existing gh aliases that expand to a merge, and `gh api`/`curl`/`wget` calls whose arguments, or `@file`/`--input` payloads, match `pattern`, unless the last method given is `GET`. A payload file the hook can't read is denied. | `pattern`: a regex, by default the REST PR merge and branch merge (`/merges`) endpoints and the GraphQL merge mutations. |
| `secret_files` | The Read tool on a secret file, or a symlink to one; Grep with a secret `path`, or a `path` or `glob` aimed at secret files (`.env`, `*.env*`, `*.{env,pem}`, but not a catch-all like `*`); a shell command with a secret file as an argument (including `--opt=file`, `rev:file` and `@file` forms, brace expansions, and globs, which are expanded); a `<` redirect from one. | `patterns`, `allow`, `safe_commands` (below). |
| `pipe_to_shell` | A downloader piped into an interpreter, `source` or `.` later in the same pipeline, and an interpreter, `eval` or `source` given a `$( )`, backtick or `<( )` substitution that runs a downloader. | `downloaders`: command names. `interpreters`: command-name globs (`python*`). |
| `destructive_sql` | When a pipeline mentions one of `clients` (as the command, or as an argument, as in `docker exec db psql`), any argument, heredoc or here-string in it that matches `pattern` once SQL comments and string literals are removed (so `-- WHERE` doesn't count, and `'drop table'` in a string doesn't match). | `clients`, `pattern`, `ignore_case`. |
| `protected_paths` | Edit, Write and NotebookEdit on a protected path, and shell writes to one: `>`/`>>` redirects, `tee`, `cp`/`mv`/`install`/`ln`/`rsync` destinations (when the destination is a folder, also where each source lands in it: `cp -r x/pr .claude/skills/` writes `.claude/skills/pr`; the folder can be named with `-t` in any spelling, abbreviated long options such as `--targ` included; with `-T` a folder source merges into the destination, so each entry in it lands there; and with `rsync -R` or `cp --parents` the source's whole path counts; `rsync --files-from` may not copy into a folder that holds a protected path), `sed -i`, `perl -i`, `truncate`, `dd of=`, `curl -o`, `wget -O`, and any `--output=<file>` (as `git diff` takes). `rm`, `mv` sources, `touch`, `chmod`/`chown`, and `git rm`/`mv`/`checkout`/`restore` are denied on a protected path or a folder holding one (`rm -rf .claude`), and `git checkout <commit> -- .` or `git restore --source=<commit> .` on the whole tree, which would bring back old guardrails. `$(pwd)`, `` `pwd` `` and `~+` are resolved like `$PWD`, and when part of a path can't be resolved (`"$(mktemp -d)/../.claude/hooks/x"`) the rest of it is still checked against the patterns. | `patterns` (below). |
| `command_regex` | Any command, after unwrapping `sudo`/`env`/`command` and the like, whose normalized text (`name arg1 arg2 ...`) matches `pattern`. Use it for your own rules. | `pattern`, `ignore_case`. |

### Path patterns

`secret_files` patterns are case-insensitive globs. A pattern with no `/`
matches the file name (`.env.*`, `id_rsa*`). A pattern with a `/` matches the
whole absolute path, and its `*` crosses folders (`*/.aws/credentials`).
`allow` patterns win over `patterns`, which is how `.env.example` and `*.pub`
stay readable.

`safe_commands` lists commands that may name a secret file because they don't
read it: `ls`, `rm`, `echo`, `git add` and so on. An entry is a command name,
or a command and its first argument (`git check-ignore`).

`protected_paths` patterns are matched against the path relative to the
project root, with a leading `/`, and `*` crosses folders. So
`/.claude/guardrails.json` is that one file, `*/.git/*` is anything inside any
`.git` folder (the project's, a submodule's, or one outside the project), and
`*/.git` is the folder itself.

The shipped skills (`/pr`, `/review`, `/runbook` and `guardrail-blocked`) are
protected the same way, with two patterns each: `/.claude/skills/pr` for the
folder and `/.claude/skills/pr/*` for everything in it. The rest of
`.claude/skills/` stays writable, so the agent can make and change skills of
your own. To protect one of yours too, add the same two lines for it:

```json
"/.claude/skills/deploy",
"/.claude/skills/deploy/*"
```

### Examples

Turn a rule off:

```json
{ "id": "destructive-sql", "check": "destructive_sql", "enabled": false, ... }
```

Protect a release branch too:

```json
"protected_branches": ["release"]
```

Treat `config/secrets.yml` as a secret:

```json
"patterns": [".env", "...", "*/config/secrets.yml"]
```

Add your own rule (the shipped file has this one, disabled):

```json
{
  "id": "no-npm-publish",
  "check": "command_regex",
  "description": "Publishing to npm is done by CI, not by the agent.",
  "pattern": "^npm publish\\b"
}
```

## What the parser handles

The hook splits a Bash command the way a shell would and checks each command
on its own:

- commands joined with newlines, `;`, `&&`, `||`, `|` and `&`, and grouped
  with `( )`, `{ }`, `if`, `for` and `while`;
- `$( )`, backticks and `<( )`, including inside double quotes and unquoted
  heredocs;
- `bash -c`, `sh -c` (and `-lc` and friends), `eval`, `env -S`, scripts fed
  to a shell through a heredoc, a here-string or `echo ... |`;
- prefixes: `VAR=value`, `env`, `sudo`, `doas`, `command`, `exec`, `nohup`,
  `nice`, `timeout`, `xargs` and others;
- quoting: `r''m`, `"rm"`, `\rm`, `$'\x72m'`, `/bin/rm`;
- brace expansion (`rm -rf {/,x}` is `rm -rf / x`) and word splitting of
  unquoted expansions (`x="rm -rf /"; $x`);
- variables set earlier in the same command (`x=/; rm -rf $x`), `~`, `$HOME`,
  `$(echo ...)` substitutions, and `cd` (so `cd / && rm -rf tmp` is caught);
- git and gh aliases, both those defined in the command and those already in
  your config.

A command name the hook can't resolve (`$CMD -rf /`) is denied. A path whose
last part is literal, such as `"$(git rev-parse --show-toplevel)/scripts/x.sh"`,
is fine.

## Limits

This is a guardrail, not a sandbox. Known gaps include:

- A script written to a file and then run (`echo 'rm -rf /' > x.sh; sh x.sh`).
- Encoded or computed commands (`echo cm0gLXJmIC8= | base64 -d | sh`).
- Shell aliases and functions defined outside the command.
- History rewrites that change the working tree wholesale, such as
  `git reset --hard <old commit>`, which could bring back an older
  `guardrails.json`.
- Archives unpacked into a protected folder (`tar -x -C .claude/skills`,
  `unzip -d`).
- A write target whose unresolved part covers the protected part, such as
  `"$(cat dir.txt)/SKILL.md"` where the file holds `.claude/skills/pr`.
- Programs that delete or read files themselves (`find / -delete`,
  `python -c "..."`, a build tool), and recursive reads such as `grep -r` over
  a folder that holds a `.env`.
- `cd` inside a subshell is treated as if it persisted, which errs toward
  blocking but isn't exact.

The `permissions.deny` rules in `.claude/settings.json` are a second layer for
the most sensitive reads, and Claude Code's own permission prompts are a third.
If you find a way past a rule that it is meant to catch, please report it as
described in [SECURITY.md](../SECURITY.md).
