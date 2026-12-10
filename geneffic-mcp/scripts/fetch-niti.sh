#!/usr/bin/env bash
# Checks out Niti at the pinned NITI_REV into .niti/ (or $NITI_HOME).
# The wrapper reads Niti's synthetic sample office and tax rules from there.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
rev="$(tr -d '[:space:]' < "$here/NITI_REV")"
dest="${NITI_HOME:-$here/.niti}"
url="${NITI_REPO:-https://github.com/atharhive/niti.git}"
if [ ! -d "$dest/.git" ]; then
  git init -q "$dest"
  git -C "$dest" remote add origin "$url"
fi
if [ "$(git -C "$dest" rev-parse -q --verify HEAD 2>/dev/null || true)" != "$rev" ]; then
  git -C "$dest" fetch -q --depth 1 origin "$rev"
  git -C "$dest" checkout -q --detach FETCH_HEAD
fi
echo "Niti $rev at $dest"
