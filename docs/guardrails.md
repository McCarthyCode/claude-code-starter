# Guardrails

How the guardrail hook works, and how to tune `.claude/guardrails.json`. For
a summary, see "Guardrails" in the [README](../README.md).

## How it runs

`.claude/settings.json` registers one `PreToolUse` hook for the Bash, Read,
Grep, Edit, Write and NotebookEdit tools:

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
  that can't start (no `python3` on `PATH`, for example) also blocks.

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
| `rm_outside_repo` | `rm -r` (any spelling of `-r`/`-R`/`--recursive`) whose target is outside the project, is the project root, or is a glob that matches everything in the root (`rm -rf *`). Also denied: targets the hook can't resolve (an unknown `$VAR`, `$(...)`) and targets from `xargs`. | none |
| `git_force_push` | `git push` with `-f`, `--force`, `--force-with-lease`, `--mirror`, or a `+refspec`. | none |
| `git_push_default_branch` | `git push` that updates the default branch: an explicit refspec (`main`, `HEAD:main`, `x:refs/heads/main`, `--delete main`), `--all`, or a plain `git push` while on it. The default branch is read from `refs/remotes/<remote>/HEAD`. | `protected_branches`: more branch names to protect. `fallback_default_branches`: used when the remote's HEAD isn't known (default `["main", "master"]`). |
| `pr_merge` | `gh pr merge`, and `gh api`/`curl`/`wget` calls whose arguments match `pattern`, unless the method is explicitly `GET`. | `pattern`: a regex, by default the REST merge endpoint and the GraphQL merge mutations. |
| `secret_files` | The Read tool, or a Grep path, on a secret file; a shell command with a secret file as an argument (including `--opt=file` and `rev:file` forms, and globs, which are expanded); a `<` redirect from one. | `patterns`, `allow`, `safe_commands` (below). |
| `pipe_to_shell` | A downloader piped into an interpreter later in the same pipeline, and an interpreter, `eval` or `source` given a `$( )`, backtick or `<( )` substitution that runs a downloader. | `downloaders`: command names. `interpreters`: command-name globs (`python*`). |
| `destructive_sql` | When a pipeline mentions one of `clients` (as the command, or as an argument, as in `docker exec db psql`), any argument, heredoc or here-string in it that matches `pattern`. | `clients`, `pattern`, `ignore_case`. |
| `protected_paths` | Edit, Write and NotebookEdit on a protected path, and shell writes to one: `>`/`>>` redirects, `tee`, `cp`/`mv`/`install`/`ln`/`rsync` destinations, `sed -i`, `truncate`, `dd of=`, and `rm` of any kind. | `patterns` (below). |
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
- variables set earlier in the same command (`x=/; rm -rf $x`), `~`, `$HOME`,
  and `cd` (so `cd / && rm -rf tmp` is caught).

## Limits

This is a guardrail, not a sandbox. Known gaps include:

- A script written to a file and then run (`echo 'rm -rf /' > x.sh; sh x.sh`).
- Encoded or computed commands (`echo cm0gLXJmIC8= | base64 -d | sh`).
- Aliases and shell functions defined outside the command.
- Programs that delete or read files themselves (`find / -delete`,
  `python -c "..."`, a build tool), and recursive reads such as `grep -r` over
  a folder that holds a `.env`.
- `cd` inside a subshell is treated as if it persisted, which errs toward
  blocking but isn't exact.

The `permissions.deny` rules in `.claude/settings.json` are a second layer for
the most sensitive reads, and Claude Code's own permission prompts are a third.
If you find a way past a rule that it is meant to catch, please report it as
described in [SECURITY.md](../SECURITY.md).
