#!/usr/bin/env python3
"""Optional PirateFace metadata helper for EsprieAether (clean build).

Everything is opt-in through environment variables. With no configuration the
service reports `not_configured` and never fabricates torrent status.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import requests
from flask import Flask, jsonify, request

BASE_DIR = Path(__file__).resolve().parent
VERSION = "3.0.1"
TRACKER_RE = re.compile(r"^https?://[^\s]+$")
HASH_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def _env_path(name: str, default: str) -> Path:
    raw = os.environ.get(name, "").strip()
    candidate = Path(raw).expanduser() if raw else BASE_DIR / default
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    return candidate.resolve()


def _default_config() -> dict:
    return {
        "host": os.environ.get("PIRATEFACE_HOST", "127.0.0.1").strip() or "127.0.0.1",
        "port": int(os.environ.get("PIRATEFACE_PORT", "5006") or "5006"),
        "tracker": os.environ.get("PIRATEFACE_TRACKER", "").strip(),
        "torrent_hash": os.environ.get("PIRATEFACE_TORRENT_HASH", "").strip(),
        "api": os.environ.get("PIRATEFACE_API", "").strip().rstrip("/"),
        "torrent_dir": os.environ.get("PIRATEFACE_TORRENT_DIR", "").strip()
        or str(_env_path("PIRATEFACE_TORRENT_DIR", "data/pirateface_torrents")),
        "models_dir": os.environ.get("PIRATEFACE_MODELS_DIR", "").strip()
        or str(_env_path("PIRATEFACE_MODELS_DIR", "data/ai_models")),
        "allow_download": os.environ.get("PIRATEFACE_ALLOW_DOWNLOAD", "0").strip() == "1",
    }


def _valid_config(cfg: dict) -> bool:
    tracker = str(cfg.get("tracker") or "").strip()
    torrent_hash = str(cfg.get("torrent_hash") or "").strip()
    return bool(TRACKER_RE.match(tracker) and HASH_RE.match(torrent_hash))


def _magnet(cfg: dict, torrent_hash: str | None = None) -> str | None:
    tracker = str(cfg.get("tracker") or "").strip()
    value = (torrent_hash or str(cfg.get("torrent_hash") or "")).strip()
    if not tracker or not HASH_RE.match(value):
        return None
    return f"magnet:?xt=urn:btih:{quote(value, safe='')}&tr={quote(tracker, safe='')}"


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_app(config: dict | None = None) -> Flask:
    cfg = _default_config()
    if config:
        cfg.update(config)
    app = Flask(__name__)
    app.config["PIRATEFACE_CFG"] = cfg

    def status_payload() -> dict:
        configured = _valid_config(cfg)
        payload = {
            "name": "PirateFace Integration",
            "version": VERSION,
            "configured": configured,
            "status": "configured" if configured else "not_configured",
            "tracker": cfg.get("tracker") or None,
            "torrent_hash": cfg.get("torrent_hash") or None,
            "api": cfg.get("api") or None,
            "magnet": _magnet(cfg) if configured else None,
            "models_directory": str(cfg.get("models_dir") or ""),
            "torrent_directory": str(cfg.get("torrent_dir") or ""),
            "transmission_available": bool(shutil.which("transmission-cli")),
        }
        if not configured:
            payload["note"] = (
                "Set valid PIRATEFACE_TRACKER and PIRATEFACE_TORRENT_HASH values to enable metadata."
            )
        return payload

    @app.route("/", methods=["GET"])
    def root():
        return jsonify(
            {
                "name": "EsprieAether PirateFace Integration",
                "version": VERSION,
                "endpoints": ["/health", "/pirateface/status", "/pirateface/download", "/pirateface/verify"],
            }
        )

    @app.route("/health", methods=["GET"])
    def health():
        return jsonify({"status": "ok", "service": "pirateface-integration", "version": VERSION})

    @app.route("/pirateface/status", methods=["GET"])
    def pirateface_status():
        return jsonify(status_payload())

    @app.route("/pirateface/download", methods=["POST"])
    def pirateface_download():
        payload = status_payload()
        if not payload["configured"]:
            return jsonify({"error": "PirateFace is not configured.", "detail": payload.get("note", "")}), 503

        data = request.get_json(silent=True) or {}
        requested_hash = data.get("torrent_hash")
        if isinstance(requested_hash, str) and requested_hash.strip():
            requested_hash = requested_hash.strip()
            if not HASH_RE.match(requested_hash):
                return jsonify({"error": "invalid torrent_hash"}), 400
        else:
            requested_hash = str(cfg.get("torrent_hash") or "")
        magnet = _magnet(cfg, requested_hash)

        if cfg.get("allow_download") and payload["transmission_available"]:
            torrent_dir = Path(cfg["torrent_dir"])
            torrent_dir.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(
                    ["transmission-cli", "-w", str(torrent_dir), str(magnet)],
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
                return jsonify({"status": "started", "magnet": magnet, "directory": str(torrent_dir)})
            except (OSError, subprocess.SubprocessError) as exc:
                return jsonify({"status": "error", "error": type(exc).__name__}), 500

        return jsonify(
            {
                "status": "metadata_only",
                "magnet": magnet,
                "note": "Downloading is disabled. Set PIRATEFACE_ALLOW_DOWNLOAD=1 and install transmission-cli to enable it.",
            }
        )

    @app.route("/pirateface/verify", methods=["POST"])
    def pirateface_verify():
        cfg_status = status_payload()
        if not cfg_status["configured"]:
            return jsonify({"error": "PirateFace is not configured."}), 503
        data = request.get_json(silent=True) or {}
        raw_path = data.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return jsonify({"error": "path required"}), 400

        models_dir = Path(cfg["models_dir"]).resolve()
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = models_dir / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(models_dir)
        except (OSError, ValueError):
            return jsonify({"error": "path must be inside the models directory"}), 403
        if not resolved.is_file():
            return jsonify({"error": "File not found"}), 404

        sha256_hash = _hash_file(resolved)
        api = str(cfg.get("api") or "").strip().rstrip("/")
        if not api:
            return jsonify({"verified": False, "sha256": sha256_hash, "note": "PIRATEFACE_API is not configured."})
        try:
            response = requests.get(f"{api}/verify/{sha256_hash}", timeout=5)
            return jsonify({"verified": response.status_code == 200, "sha256": sha256_hash})
        except requests.RequestException:
            return jsonify({"verified": False, "sha256": sha256_hash, "error": "verification service unavailable"}), 502

    return app


app = create_app()


if __name__ == "__main__":
    cfg = app.config["PIRATEFACE_CFG"]
    print(f"Starting PirateFace integration v{VERSION} on {cfg['host']}:{cfg['port']}")
    app.run(host=cfg["host"], port=cfg["port"], debug=False, threaded=True)
