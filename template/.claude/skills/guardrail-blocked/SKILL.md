---
name: guardrail-blocked
description: What to do when a guardrail or the bot identity hook blocks a tool call. Explain the block, offer a safe way to reach the same goal, and draft a rule change for the user to make if they want one. Never retry around the block.
when_to_use: Use right after a tool call is denied with "Blocked by guardrail", "Blocked by guardrails", "Bot identity:" or "gh-bot:", or when the user asks why something was blocked or how to allow it.
---

# A guardrail blocked a call

A hook in `.claude/hooks/` denied a tool call. That's the setup working: the
call matched a rule the user chose. Your job now is to help the user, not to
get the call through.

## Don't work around it

Don't retry the same thing another way: with different quoting, a variable,
a script file, another tool, `bash -c`, an alias, or a command that has the
same effect. That's exactly what the guardrails exist to stop, and to the
user it looks like you ignored them. Don't edit `.claude/guardrails.json`,
`.claude/settings.json`, `.claude/hooks/`, `.claude/bot-identity.local.json`
or the shipped skills (`pr`, `review`, `runbook` and this one) either; they're
protected, and only the user changes them.

## 1. Explain it

Tell the user, in a sentence or two:

- what you were trying to do and why;
- which rule blocked it: the rule id is in the message, such as
  `git-force-push`, and its description is in `.claude/guardrails.json`;
- what the rule protects against.

## 2. Offer a safe way to the same goal

Most blocks have one. For example:

| Blocked | Usually the safe way |
| --- | --- |
| `git-push-default-branch` | Push a branch and open a pull request (`/pr`). |
| `git-force-push` | Push new commits instead of rewriting history; if a rewrite is really needed, the user runs it. |
| `pr-merge` | Nothing to do: a human merges. Say the PR is ready. |
| `rm-outside-repo` | Delete only inside the repo, or ask the user to delete the path. |
| `secret-files` | Use the example file (such as `.env.example`), or ask the user for the one value you need. |
| `pipe-to-shell` | Download the script to a file, show it to the user, and let them decide whether to run it. |
| `destructive-sql` | Show the statement to the user to run themselves, or add a `WHERE` clause. |
| `protected-paths` | Describe the change and let the user make it. |
| A bot identity or `gh-bot` refusal | Report the reason. The fix is usually in the bot identity config, which the user owns. |

If there's no safe way, say so and stop.

## 3. If the user wants the rule changed

Only if they ask. Draft the exact change to `.claude/guardrails.json` (for
example `"enabled": false` on one rule, or a narrower pattern), show it as a
diff, and say what it would let through from then on. The user makes the
edit; you don't.
