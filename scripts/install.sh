#!/usr/bin/env sh
# Install BinaryGit for the current user (macOS / Linux; no root needed).
#
#   sh scripts/install.sh [--source PATH|WHEEL] [--configure-git] [--formats LIST] [--with-parquet]
#   sh scripts/install.sh --uninstall
#
# Creates a private Python environment in ~/.local/share/binarygit, links the
# `binarygit` command into ~/.local/bin and, with --configure-git, registers the
# diff / merge drivers in the global Git configuration.  Run again to upgrade.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
source_spec=$(dirname "$here")
prefix="${XDG_DATA_HOME:-$HOME/.local/share}/binarygit"
bindir="$HOME/.local/bin"
configure=0
formats="excel,word,powerpoint"
parquet=0
uninstall=0

while [ $# -gt 0 ]; do
  case "$1" in
    --source) source_spec=$2; shift 2 ;;
    --prefix) prefix=$2; shift 2 ;;
    --configure-git) configure=1; shift ;;
    --formats) formats=$2; shift 2 ;;
    --with-parquet) parquet=1; shift ;;
    --uninstall) uninstall=1; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

venv="$prefix/venv"
if [ "$uninstall" = 1 ]; then
  if [ -x "$venv/bin/binarygit" ]; then "$venv/bin/binarygit" uninstall --global || true; fi
  rm -f "$bindir/binarygit"
  rm -rf "$prefix"
  echo "BinaryGit removed. Repository .gitattributes files were left as they are."
  exit 0
fi

python=""
for c in python3.13 python3.12 python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
    python=$c; break
  fi
done
if [ -z "$python" ]; then
  echo "Python 3.12 or newer is required (or use the standalone binarygit-*.zip)." >&2
  exit 1
fi

echo "Installing BinaryGit into $prefix ..."
mkdir -p "$prefix" "$bindir"
[ -x "$venv/bin/python" ] || "$python" -m venv "$venv"
"$venv/bin/python" -m pip install --upgrade --quiet pip
spec=$source_spec
[ "$parquet" = 1 ] && spec="$source_spec[parquet]"
"$venv/bin/python" -m pip install --upgrade --quiet "$spec"
ln -sf "$venv/bin/binarygit" "$bindir/binarygit"

if [ "$configure" = 1 ]; then
  "$venv/bin/binarygit" install --global --formats "$formats"
fi
"$venv/bin/binarygit" --version
case ":$PATH:" in
  *":$bindir:"*) ;;
  *) echo "Note: add $bindir to your PATH (e.g. in ~/.profile)." ;;
esac
echo "Done. Try: binarygit serve   (GUI)   or   binarygit install   (inside a repository)"
