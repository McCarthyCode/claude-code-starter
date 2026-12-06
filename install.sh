#!/usr/bin/env bash
#
# install.sh: install claude-code-starter into one of your repositories.
#
# Usage:
#   ./install.sh [--dry-run] [--force] /path/to/repo
#
# What it does
#   Puts every file under this starter's template/ folder into the target
#   repository, at the same relative path. For example:
#
#     template/CLAUDE.md              ->  /path/to/repo/CLAUDE.md
#     template/.claude/settings.json  ->  /path/to/repo/.claude/settings.json
#     template/.claude/skills/pr/SKILL.md  ->  /path/to/repo/.claude/skills/pr/SKILL.md
#
#   Hook scripts (anything under .claude/hooks/) are made executable.
#
#   It touches nothing else: no git commands, no network access, and no files
#   in the target that aren't in template/. It writes only inside the target
#   folder. The target itself may be a symlink (it's resolved first), but a
#   symlink inside it on the way to any file it would write, such as a
#   symlinked .claude/ folder or CLAUDE.md, makes it refuse the whole install;
#   see section 5.
#
# Your existing files are safe
#   - A file that's already identical to the template is skipped, so running
#     the script twice is harmless.
#   - Two files are merged rather than copied, because you're likely to have
#     your own: .claude/settings.json and .claude/.gitignore. Your entries,
#     and any other keys, stay as they are; the starter's missing permission
#     rules, hook registrations and ignore patterns are added. A rerun adds
#     nothing twice. If the merge can't be done safely (your settings.json
#     isn't valid JSON, or a key holds an object where the starter has a
#     list), the install is refused, even with --force. installer/merge.py
#     does the merging; its comments give the exact rules. The merged file
#     replaces yours by a rename, keeping its permissions, so a hard link
#     from it to a file outside the repo is never written through.
#   - CLAUDE.md is yours once it exists: the installer never replaces it,
#     even with --force, and says so ("kept"). Compare it with the
#     starter's template/CLAUDE.md to pick up new guidance from a newer
#     release.
#   - Any other file that exists but differs from the template is a
#     "conflict". If there are any conflicts, the script lists them all and
#     exits without changing anything, so a refused install never leaves a
#     half-finished one.
#   - --force replaces conflicting files with the template's version. Commit
#     or back up your own versions first if you want to keep them.
#   - --force never overrides the symlink check: a symlink in the way is
#     always refused, and nothing is changed.
#   - --dry-run prints what an install would create, merge, replace or skip,
#     and any refusal, then exits with the same code the install would,
#     without changing anything.
#
# Upgrading
#   Run a newer starter's install.sh over an older install. The merged files
#   merge: hook registrations an older release made (as listed in
#   installer/previous-hooks.json) are replaced by the new ones rather than
#   doubled, and one you changed yourself is kept as yours. Every other file
#   the new release changed shows
#   up as a conflict, as does any you edited yourself, such as
#   .claude/guardrails.json. Commit first, re-run with --force, then use
#   git diff to put back your own changes to those files. Your CLAUDE.md is
#   kept either way.
#
# Prerequisites
#   python3 3.11 or newer is required: the hooks and the merge need it. A
#   missing openssl or gh only gets a warning, since only the bot identity
#   needs them.
#
# Exit codes
#   0  installed (or already up to date), or a dry run that would install
#   1  refused or failed: python3 missing or too old, bad target, a symlink
#      in the way, conflicts without --force, a merge that can't be done
#      safely, a directory where the template has a file, a broken copy of
#      the starter (template/ missing or empty), or a failed copy (set -e
#      then exits with the failing command's own status, usually 1)
#   2  bad command-line arguments
#
# Portability: this runs on Linux, macOS and Windows via WSL. It sticks to the
# bash 3.2 that ships with macOS (no mapfile, no associative arrays) and to
# tool options that GNU and BSD versions both support.

# Stop on the first failed command (-e), on any use of an unset variable (-u),
# and when any command in a pipeline fails, not just the last one (-o pipefail).
set -euo pipefail

REPO_URL=https://github.com/McCarthyCode/claude-code-starter

usage() {
  echo "Usage: $0 [--dry-run] [--force] /path/to/repo"
}

# ---------------------------------------------------------------------------
# 1. Read the command line: one target folder, plus --force and --dry-run.
# ---------------------------------------------------------------------------
force=0
dry_run=0
target=""
for arg in "$@"; do
  case $arg in
    --force) force=1 ;;
    --dry-run) dry_run=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option: $arg" >&2; usage >&2; exit 2 ;;
    *)
      if [ -n "$target" ]; then
        echo "error: more than one target given" >&2; usage >&2; exit 2
      fi
      target=$arg ;;
  esac
done

if [ -z "$target" ]; then
  usage >&2
  exit 2
fi

# ---------------------------------------------------------------------------
# 2. Check prerequisites before touching anything. python3 is required:
#    the hooks run on it, and so does the settings merge. openssl and gh are
#    only needed for the bot identity, so a missing one is just a warning.
# ---------------------------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 not found. The hooks need Python 3.11 or newer; install it and re-run." >&2
  exit 1
fi
pyver=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)
pymajor=${pyver%%.*}
pyminor=${pyver#*.}
# Anything but "digits.digits" counts as too old.
case "$pymajor" in ''|*[!0-9]*) pymajor=0 ;; esac
case "$pyminor" in ''|*[!0-9]*) pymajor=0; pyminor=0 ;; esac
if [ "$pymajor" -lt 3 ] || { [ "$pymajor" -eq 3 ] && [ "$pyminor" -lt 11 ]; }; then
  echo "error: python3 is ${pyver:-unknown}, and the hooks need 3.11 or newer. Install a newer Python as python3 and re-run." >&2
  exit 1
fi
for tool in openssl gh; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "warning: $tool not found. Only the bot identity needs it; see docs/github-app-setup.md." >&2
  fi
done

if [ ! -d "$target" ]; then
  echo "error: $target is not a directory" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 3. Work out where everything is, as absolute paths with symlinks resolved.
#    "starter" is the folder this script lives in, so the script works from
#    any current directory. Resolving both paths lets the self-install check
#    below catch the same folder reached by different routes.
# ---------------------------------------------------------------------------
starter=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
template="$starter/template"
merger="$starter/installer/merge.py"
target=$(cd "$target" && pwd -P)

if [ ! -d "$template" ] || [ ! -f "$merger" ]; then
  echo "error: $starter is missing template/ or installer/; run install.sh from a full copy of the starter" >&2
  exit 1
fi
# Installing into the starter itself would overwrite its own CLAUDE.md with
# the template's.
if [ "$target" = "$starter" ]; then
  echo "error: refusing to install the starter into itself" >&2
  exit 1
fi
# Not fatal: the files are still useful, but Claude Code reads CLAUDE.md and
# .claude/ from the root of your project, so you probably meant the root.
if [ ! -e "$target/.git" ]; then
  echo "warning: $target is not the root of a git repository" >&2
fi

# ---------------------------------------------------------------------------
# 4. List every file in template/, as paths relative to it (for example
#    ".claude/settings.json"). find -print0 and read -d '' pass names
#    separated by NUL bytes, so names with spaces or newlines survive intact.
#    Sorting keeps the output in the same order on every machine.
# ---------------------------------------------------------------------------
files=()
while IFS= read -r -d '' path; do
  files+=("${path#./}")
done < <(cd "$template" && find . -type f -print0 | LC_ALL=C sort -z)
if [ "${#files[@]}" -eq 0 ]; then
  echo "error: $template has no files to install" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 5. Refuse symlinks in the way, before checking or writing anything else.
#    For every file the template would write, walk its path inside the target
#    one component at a time ("$target/.claude", then
#    "$target/.claude/settings.json") and stop at the first one that doesn't
#    exist yet. If any component that does exist is a symlink, the install is
#    refused, whatever the symlink points at and even with --force.
#
#    Why refuse every symlink rather than only those that lead outside the
#    target? It's the simplest rule that's airtight. Working out where a link
#    really leads means resolving chains of links and ".." components portably
#    (macOS has no realpath or readlink -f), and any mistake there would let a
#    write escape the repo. A plain "is this a symlink?" test (-L) has nothing
#    to get wrong. A symlink that stays inside the repo is rare in the paths
#    the template uses, and is easy to replace with a real folder or file.
#    The target folder itself was already resolved with pwd -P in section 3,
#    so a target reached through a symlink still installs normally.
# ---------------------------------------------------------------------------
symlinks=()
for rel in "${files[@]}"; do
  path=$target
  rest=$rel
  while [ -n "$rest" ]; do
    # Split off the first component: ".claude/settings.json" gives
    # ".claude", leaving "settings.json".
    part=${rest%%/*}
    if [ "$part" = "$rest" ]; then rest=""; else rest=${rest#*/}; fi
    path="$path/$part"
    if [ -L "$path" ]; then
      # Several template files can sit under the same symlinked folder;
      # report it once.
      shown=${path#"$target"/}
      seen=0
      for s in ${symlinks[@]+"${symlinks[@]}"}; do
        if [ "$s" = "$shown" ]; then seen=1; fi
      done
      if [ "$seen" -eq 0 ]; then symlinks+=("$shown"); fi
      break
    fi
    if [ ! -e "$path" ]; then
      break
    fi
  done
done

if [ "${#symlinks[@]}" -gt 0 ]; then
  echo "error: these paths in $target are symlinks, and the installer won't write through them:" >&2
  for rel in "${symlinks[@]}"; do
    echo "  $rel -> $(readlink "$target/$rel")" >&2
  done
  echo "Nothing was changed, and --force doesn't override this. Replace each" >&2
  echo "symlink with a real folder or file (or remove it), then re-run." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 6. Decide what to do with every file before writing anything, so a refused
#    install leaves the target exactly as it was. Each file gets one action,
#    in actions[], at the same index as in files[]:
#      create    it doesn't exist yet
#      skip      it's already byte-for-byte identical (cmp -s), or it's a
#                merged file that already has everything the starter adds
#      merge     a merged file the starter adds to; the merged result waits
#                in $work until section 8
#      keep      CLAUDE.md, when you already have one that differs: it's
#                yours, and never replaced, even with --force
#      conflict  any other file that differs (replaced only with --force)
#    A directory where the template has a file can't be fixed by --force.
#    The merges are computed into a temporary folder outside the target, so
#    a dry run writes nothing in it either.
# ---------------------------------------------------------------------------
work=$(mktemp -d)
tmp=""
trap 'rm -rf "$work"; if [ -n "$tmp" ]; then rm -f "$tmp"; fi' EXIT

actions=()
notes=()
conflicts=()
refusals=()
i=0
for rel in "${files[@]}"; do
  dest="$target/$rel"
  action=create
  note=""
  if [ -d "$dest" ]; then
    echo "error: $dest is a directory; the template has a file there" >&2
    exit 1
  fi
  if [ -e "$dest" ]; then
    if cmp -s "$template/$rel" "$dest"; then
      action=skip
    elif [ "$rel" = CLAUDE.md ]; then
      action=keep
      note="yours, kept even with --force; compare it with $template/CLAUDE.md for new guidance"
    else
      case $rel in
        .claude/settings.json) kind=settings ;;
        .claude/.gitignore) kind=gitignore ;;
        *) kind="" ;;
      esac
      if [ -n "$kind" ]; then
        # The merge prints a summary on stdout, or the reason it refuses
        # on stderr; exit 3 means there's nothing to add.
        status=0
        note=$(python3 -I "$merger" "$kind" "$template/$rel" "$dest" "$work/$i" 2>"$work/$i.err") || status=$?
        case $status in
          0) action=merge ;;
          3) action=skip ;;
          *)
            action=refuse
            note=$(cat "$work/$i.err")
            refusals+=("$rel: $note") ;;
        esac
      else
        action=conflict
        conflicts+=("$rel")
      fi
    fi
  fi
  actions+=("$action")
  notes+=("$note")
  i=$((i + 1))
done

# A root .gitignore that ignores .claude/ or CLAUDE.md would keep the install
# out of git. Warn (in a dry run too), but don't change it: it's yours. This
# catches the usual ways of writing it, not every pattern git understands.
if [ -f "$target/.gitignore" ]; then
  ignored=$(sed 's/[[:space:]]*$//' "$target/.gitignore" \
    | grep -xE '(\*\*/)?/?(\.claude(/|/\*|/\*\*|\*)?|CLAUDE(\.md|\*)|\*\.md)' || true)
  if [ -n "$ignored" ]; then
    echo "warning: your .gitignore ignores the installed files, so they won't be committed:" >&2
    printf '%s\n' "$ignored" | sed 's/^/  /' >&2
    echo "Remove those lines to share the setup with everyone who works on the repo." >&2
  fi
fi

# ---------------------------------------------------------------------------
# 7. Report the plan and stop if anything is refused. A dry run prints every
#    file's action; a real run prints only what it changes, in section 8.
# ---------------------------------------------------------------------------
if [ "$dry_run" -eq 1 ]; then
  echo "Dry run: what installing into $target would do"
  i=0
  for rel in "${files[@]}"; do
    action=${actions[$i]}
    note=${notes[$i]}
    if [ "$action" = conflict ] && [ "$force" -eq 1 ]; then action=replace; fi
    case $action in
      skip)
        if [ -n "$note" ]; then note="nothing to add; $note"; else note="already up to date"; fi ;;
      conflict) note="exists and differs; needs --force" ;;
      replace) note="exists and differs; --force replaces it" ;;
    esac
    if [ -n "$note" ]; then
      printf '  %-9s %s (%s)\n' "$action" "$rel" "$note"
    else
      printf '  %-9s %s\n' "$action" "$rel"
    fi
    i=$((i + 1))
  done
fi

if [ "${#refusals[@]}" -gt 0 ]; then
  echo "error: these files in $target can't be merged safely:" >&2
  for r in "${refusals[@]}"; do
    echo "  $r" >&2
  done
  echo "Nothing was changed, and --force doesn't override this. Fix the file" >&2
  echo "(or move it aside and merge your settings back by hand), then re-run." >&2
  exit 1
fi

if [ "${#conflicts[@]}" -gt 0 ] && [ "$force" -eq 0 ]; then
  echo "error: these files already exist in $target and differ from the template:" >&2
  for rel in "${conflicts[@]}"; do
    echo "  $rel" >&2
  done
  echo "Nothing was changed. Re-run with --force to replace them." >&2
  exit 1
fi

if [ "$dry_run" -eq 1 ]; then
  echo "Nothing was changed (dry run)."
  exit 0
fi

# ---------------------------------------------------------------------------
# 8. Write. Created and replaced files are copied from the template; merged
#    files get the merged result.
# ---------------------------------------------------------------------------
created=0
kept=0
merged=0
replaced=0
unchanged=0
i=0
for rel in "${files[@]}"; do
  src="$template/$rel"
  dest="$target/$rel"
  action=${actions[$i]}
  note=${notes[$i]}
  result="$work/$i"
  i=$((i + 1))
  case $action in
    keep)
      echo "  kept      $rel ($note)"
      kept=$((kept + 1))
      continue ;;
    skip)
      # A merged file can be left as it is and still have something to say,
      # such as a hook registration of yours that was kept.
      if [ -n "$note" ]; then echo "  skipped   $rel (nothing to add; $note)"; fi
      unchanged=$((unchanged + 1))
      continue ;;
    merge)
      # Write the merged result to a new file next to the old one, then
      # rename it over the old one. Writing into the old file instead would
      # also rewrite any file it's hard-linked to, which can be outside the
      # repo; the rename only replaces the name in the repo. cp -p first
      # gives the new file the old one's permissions.
      tmp=$(mktemp "$(dirname "$dest")/.install-merge.XXXXXX")
      cp -p "$dest" "$tmp"
      cat "$result" > "$tmp"
      mv -f "$tmp" "$dest"
      echo "  merged    $rel ($note)"
      merged=$((merged + 1))
      continue ;;
  esac
  # Create any missing parent folders, such as .claude/.
  mkdir -p "$(dirname "$dest")"
  # Delete the old file first, so cp creates a new file rather than
  # rewriting the old one in place. (Section 5 already refused symlinks, so
  # this is belt and braces against one appearing since.)
  rm -f "$dest"
  # Plain cp keeps the template file's permissions (minus your umask), so
  # executable scripts stay executable.
  cp "$src" "$dest"
  if [ "$action" = conflict ]; then
    echo "  replaced  $rel"
    replaced=$((replaced + 1))
  else
    echo "  created   $rel"
    created=$((created + 1))
  fi
done

# ---------------------------------------------------------------------------
# 9. Make the hooks executable. cp keeps the template's mode bits, but a copy
#    of the starter that lost them (a zip download, say) would install hooks
#    Claude Code can't run, so set them explicitly, on skipped files too.
# ---------------------------------------------------------------------------
for rel in "${files[@]}"; do
  case $rel in
    .claude/hooks/*) chmod +x "$target/$rel" ;;
  esac
done

echo "Installed into $target: $created created, $merged merged, $replaced replaced, $kept kept as yours, $unchanged already up to date."

# ---------------------------------------------------------------------------
# 10. Print what to do next.
# ---------------------------------------------------------------------------

cat <<EOF

Next steps:
  1. Fill in CLAUDE.md: replace each TODO with what's true for your repo,
     or ask Claude Code to draft it and review what it writes. If you
     already had one, it was kept: compare it with the starter's
     template/CLAUDE.md and copy over what you want.
  2. Start Claude Code in the repo, or restart it if it's already running
     there, so it loads the hooks. Run /hooks to see them.
  3. Optional: set up the bot identity, so the agent's commits and pull
     requests go out as your own GitHub App:
     $REPO_URL/blob/main/docs/github-app-setup.md
  4. Try /pr on a small change, then /review.
Walkthrough: $REPO_URL/blob/main/docs/walkthrough.md
EOF
