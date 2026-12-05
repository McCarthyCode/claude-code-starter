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
#
#   It touches nothing else: no git commands, no network access, and no files
#   in the target that aren't in template/. It writes only inside the target
#   folder, with one exception: if a folder inside the target (such as
#   .claude/) is itself a symlink, files are written where that symlink points.
#
# Your existing files are safe
#   - A file that's already identical to the template is skipped, so running
#     the script twice is harmless.
#   - A file that exists but differs from the template is a "conflict". If
#     there are any conflicts, the script lists them all and exits without
#     copying anything, so a refused install never leaves a half-finished one.
#   - --force replaces conflicting files with the template's version. Commit
#     or back up your own versions first if you want to keep them.
#   (Merging into an existing .claude/settings.json comes in a later release;
#   for now --force replaces it.)
#
# Exit codes
#   0  installed (or already up to date)
#   1  refused or failed: bad target, conflicts without --force, a directory
#      where the template has a file, a broken copy of the starter (template/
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
# 4. First pass: check every destination before copying anything, so a
#    refused install leaves the target exactly as it was.
#    - A directory where the template has a file can't be fixed by --force.
#    - An existing file is a conflict unless it's byte-for-byte identical
#      (cmp -s). A symlink always counts as a conflict, even if it points at
#      identical content, because it's replaced rather than followed.
# ---------------------------------------------------------------------------
conflicts=()
for rel in "${files[@]}"; do
  dest="$target/$rel"
  if [ -d "$dest" ]; then
    echo "error: $dest is a directory; the template has a file there" >&2
    exit 1
  fi
  if [ -e "$dest" ] || [ -L "$dest" ]; then
    if [ -L "$dest" ] || ! cmp -s "$template/$rel" "$dest"; then
      conflicts+=("$rel")
    fi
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
# 5. Second pass: copy. Identical files are skipped; everything else is
#    created, or replaced when --force was given.
# ---------------------------------------------------------------------------
copied=0
unchanged=0
for rel in "${files[@]}"; do
  src="$template/$rel"
  dest="$target/$rel"
  if [ -f "$dest" ] && [ ! -L "$dest" ] && cmp -s "$src" "$dest"; then
    unchanged=$((unchanged + 1))
    continue
  fi
  # Create any missing parent folders, such as .claude/.
  mkdir -p "$(dirname "$dest")"
  # Delete the old file first. Copying straight onto a symlink would write
  # through it, changing whatever file it points at, possibly outside the repo.
  rm -f "$dest"
  # Plain cp keeps the template file's permissions (minus your umask), so
  # executable scripts stay executable.
  cp "$src" "$dest"
  echo "  $rel"
  copied=$((copied + 1))
done

echo "Installed into $target: $copied copied, $unchanged already up to date."
