#!/usr/bin/env python3
"""Generate deployment_manifest.json for the EsprieAether v3 package."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "deployment_manifest.json"
VERSION = "3.0.1"
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "dist", "data", "state"}
SKIP_FILES = {".env", "deployment_manifest.json"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_files() -> list[dict]:
    entries = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if rel.name in SKIP_FILES or rel.suffix == ".pyc":
            continue
        entries.append(
            {
                "path": rel.as_posix(),
                "size": path.stat().st_size,
                "sha256": sha256(path),
            }
        )
    return entries


def main() -> None:
    files = build_files()
    manifest = {
        "name": "esprieaether-fullstack",
        "version": VERSION,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "targets": {
            "github": "https://github.com/007aether/esprieaether-fullstack",
            "huggingface_space": "https://huggingface.co/spaces/esprieaether/esprieaether-demo",
        },
        "notes": [
            "No secrets, keys, .env files, runtime data or personal paths are included.",
            "The Hugging Face Space is published from the space/ subdirectory.",
            "Run: python -m unittest discover -s tests -v",
        ],
        "file_count": len(files),
        "files": files,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {MANIFEST} with {len(files)} files")


if __name__ == "__main__":
    main()
