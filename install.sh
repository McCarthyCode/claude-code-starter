#!/usr/bin/env bash
#
# install.sh: install claude-code-starter into one of your repositories.
#
# Usage:
#   ./install.sh [--force] /path/to/repo
#
# What it does
#   Copies every file under this starter's template/ folder into the target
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
#   see section 4.
#
# Your existing files are safe
#   - A file that's already identical to the template is skipped, so running
#     the script twice is harmless.
#   - A file that exists but differs from the template is a "conflict". If
#     there are any conflicts, the script lists them all and exits without
#     copying anything, so a refused install never leaves a half-finished one.
#   - --force replaces conflicting files with the template's version. Commit
#     or back up your own versions first if you want to keep them.
#   - --force never overrides the symlink check: a symlink in the way is
#     always refused, and nothing is copied.
#   (Merging into an existing .claude/settings.json comes in a later release;
#   for now --force replaces it.)
#
# Exit codes
#   0  installed (or already up to date)
#   1  refused or failed: bad target, a symlink in the way, conflicts without
#      --force, a directory where the template has a file, a broken copy of the starter (template/
#      missing or empty), or a failed copy (set -e then exits with the failing
#      command's own status, usually 1)
#   2  bad command-line arguments
#
# Portability: this runs on Linux, macOS and Windows via WSL. It sticks to the
# bash 3.2 that ships with macOS (no mapfile, no associative arrays) and to
# tool options that GNU and BSD versions both support.

# Stop on the first failed command (-e), on any use of an unset variable (-u),
# and when any command in a pipeline fails, not just the last one (-o pipefail).
set -euo pipefail

usage() {
  echo "Usage: $0 [--force] /path/to/repo"
}

# ---------------------------------------------------------------------------
# 1. Read the command line: one target folder, plus an optional --force.
# ---------------------------------------------------------------------------
force=0
target=""
for arg in "$@"; do
  case $arg in
    --force) force=1 ;;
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
if [ ! -d "$target" ]; then
  echo "error: $target is not a directory" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 2. Work out where everything is, as absolute paths with symlinks resolved.
#    "starter" is the folder this script lives in, so the script works from
#    any current directory. Resolving both paths lets the self-install check
#    below catch the same folder reached by different routes.
# ---------------------------------------------------------------------------
starter=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
template="$starter/template"
target=$(cd "$target" && pwd -P)

if [ ! -d "$template" ]; then
  echo "error: $template not found; run install.sh from a full copy of the starter" >&2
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
# 3. List every file in template/, as paths relative to it (for example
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
# 4. Refuse symlinks in the way, before checking or copying anything else.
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
#    The target folder itself was already resolved with pwd -P in section 2,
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
  echo "Nothing was copied, and --force doesn't override this. Replace each" >&2
  echo "symlink with a real folder or file (or remove it), then re-run." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 5. Check every destination for conflicts before copying anything, so a
#    refused install leaves the target exactly as it was.
#    - A directory where the template has a file can't be fixed by --force.
#    - An existing file is a conflict unless it's byte-for-byte identical
#      (cmp -s).
# ---------------------------------------------------------------------------
conflicts=()
for rel in "${files[@]}"; do
  dest="$target/$rel"
  if [ -d "$dest" ]; then
    echo "error: $dest is a directory; the template has a file there" >&2
    exit 1
  fi
  if [ -e "$dest" ] && ! cmp -s "$template/$rel" "$dest"; then
    conflicts+=("$rel")
  fi
done

if [ "${#conflicts[@]}" -gt 0 ] && [ "$force" -eq 0 ]; then
  echo "error: these files already exist in $target and differ from the template:" >&2
  for rel in "${conflicts[@]}"; do
    echo "  $rel" >&2
  done
  echo "Nothing was copied. Re-run with --force to replace them." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 6. Copy. Identical files are skipped; everything else is
#    created, or replaced when --force was given.
# ---------------------------------------------------------------------------
copied=0
unchanged=0
for rel in "${files[@]}"; do
  src="$template/$rel"
  dest="$target/$rel"
  if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
    unchanged=$((unchanged + 1))
    continue
  fi
  # Create any missing parent folders, such as .claude/.
  mkdir -p "$(dirname "$dest")"
  # Delete the old file first, so cp creates a new file rather than
  # rewriting the old one in place. (Section 4 already refused symlinks, so
  # this is belt and braces against one appearing since.)
  rm -f "$dest"
  # Plain cp keeps the template file's permissions (minus your umask), so
  # executable scripts stay executable.
  cp "$src" "$dest"
  echo "  $rel"
  copied=$((copied + 1))
done

# ---------------------------------------------------------------------------
# 7. Make the hooks executable. cp keeps the template's mode bits, but a copy
#    of the starter that lost them (a zip download, say) would install hooks
#    Claude Code can't run, so set them explicitly, on skipped files too.
# ---------------------------------------------------------------------------
for rel in "${files[@]}"; do
  case $rel in
    .claude/hooks/*) chmod +x "$target/$rel" ;;
  esac
done

echo "Installed into $target: $copied copied, $unchanged already up to date."
