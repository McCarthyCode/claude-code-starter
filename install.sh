#!/usr/bin/env bash
# Installs the starter into a repository by copying everything under template/
# into it, keeping each file's path.
#
# Usage: ./install.sh [--force] /path/to/repo
#
# An existing file that differs from the template is a conflict. Without
# --force, the script lists every conflict and copies nothing; with --force it
# replaces them. Files already identical to the template are left alone, so a
# second run is safe. (Merging into an existing .claude/settings.json comes in a
# later release; for now --force replaces it.)
#
# Works with the bash 3.2 that ships with macOS.
set -euo pipefail

usage() {
  echo "Usage: $0 [--force] /path/to/repo"
}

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

starter=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
template="$starter/template"
target=$(cd "$target" && pwd -P)

if [ ! -d "$template" ]; then
  echo "error: $template not found; run install.sh from a full copy of the starter" >&2
  exit 1
fi
if [ "$target" = "$starter" ]; then
  echo "error: refusing to install the starter into itself" >&2
  exit 1
fi
if [ ! -e "$target/.git" ]; then
  echo "warning: $target is not the root of a git repository" >&2
fi

# Every template file, as a path relative to template/.
files=()
while IFS= read -r -d '' path; do
  files+=("${path#./}")
done < <(cd "$template" && find . -type f -print0 | LC_ALL=C sort -z)
if [ "${#files[@]}" -eq 0 ]; then
  echo "error: $template has no files to install" >&2
  exit 1
fi

# First pass: find conflicts, so a refused install changes nothing.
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

# Second pass: copy.
copied=0
unchanged=0
for rel in "${files[@]}"; do
  src="$template/$rel"
  dest="$target/$rel"
  if [ -f "$dest" ] && [ ! -L "$dest" ] && cmp -s "$src" "$dest"; then
    unchanged=$((unchanged + 1))
    continue
  fi
  mkdir -p "$(dirname "$dest")"
  # Remove first so a symlink is replaced, not written through.
  rm -f "$dest"
  cp "$src" "$dest"
  echo "  $rel"
  copied=$((copied + 1))
done

echo "Installed into $target: $copied copied, $unchanged already up to date."
