#!/usr/bin/env bash
# EsprieAether Fullstack v3 - local packaging and deployment helper.
# Usage: ./scripts/deploy.sh [check|run|package|github|hf]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
VERSION="3.0.1"
DIST_DIR="$ROOT/dist"

die() {
  echo "error: $*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing required command: $1"
}

cmd_check() {
  cd "$ROOT"
  require_cmd python
  python -m py_compile revenue_api_v3.py pirateface_integration.py
  python -m unittest discover -s tests -v
  echo "OK: checks passed"
}

cmd_run() {
  cd "$ROOT"
  exec python revenue_api_v3.py
}

cmd_package() {
  require_cmd tar
  mkdir -p "$DIST_DIR"
  local archive="$DIST_DIR/esprieaether-v3-${VERSION}.tar.gz"
  tar -czf "$archive" \
    --exclude='.git' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='.venv' \
    --exclude='venv' \
    --exclude='.env' \
    --exclude='data' \
    --exclude='state' \
    --exclude='dist' \
    -C "$ROOT" .
  echo "Created $archive"
  if command -v zip >/dev/null 2>&1; then
    local zipfile="$DIST_DIR/esprieaether-v3-${VERSION}.zip"
    (cd "$ROOT" && zip -qr "$zipfile" . -x '.git/*' '__pycache__/*' '*.pyc' '.venv/*' 'venv/*' '.env' 'data/*' 'state/*' 'dist/*')
    echo "Created $zipfile"
  fi
}

cmd_github() {
  cd "$ROOT"
  require_cmd git
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not a git repository; run git init first"
  [ -z "$(git status --porcelain)" ] || die "working tree is dirty; commit your changes first"
  git remote get-url origin >/dev/null 2>&1 || die "no 'origin' remote configured"
  git push -u origin HEAD
  echo "Pushed $(git rev-parse --abbrev-ref HEAD) to origin"
}

cmd_hf() {
  local space="${HF_SPACE:-esprieaether/esprieaether-demo}"
  local cli=""
  if command -v hf >/dev/null 2>&1; then
    cli="hf"
  elif command -v huggingface-cli >/dev/null 2>&1; then
    cli="huggingface-cli"
  else
    die "Hugging Face CLI not found; install huggingface_hub[cli] and run hf auth login"
  fi
  [ -d "$ROOT/space" ] || die "space/ directory not found"
  "$cli" upload "$space" "$ROOT/space" . --repo-type space
  echo "Uploaded space/ to $space"
}

case "${1:-help}" in
  check) cmd_check ;;
  run) cmd_run ;;
  package) cmd_package ;;
  github) cmd_github ;;
  hf) cmd_hf ;;
  *)
    echo "Usage: $0 [check|run|package|github|hf]"
    echo "  check    run py_compile and unittest suite"
    echo "  run      start revenue_api_v3.py locally"
    echo "  package  build dist/esprieaether-v3-${VERSION}.tar.gz (+ zip if available)"
    echo "  github   push the clean current branch to origin"
    echo "  hf       upload space/ to HF Space (default: esprieaether/esprieaether-demo)"
    exit 1
    ;;
esac
