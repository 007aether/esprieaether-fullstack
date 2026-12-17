#!/usr/bin/env python3
"""EsprieAether Revenue API v3 (clean build).

A small, self-hosted OpenAI-compatible proxy with application-level usage
accounting and Prometheus metrics. It does not process real payments.

Safety defaults:
- binds to 127.0.0.1 only (override with HOST, e.g. inside a container)
- admin endpoints (/stats, /metrics) require ADMIN_TOKEN off-loopback
- secrets are read from the environment or a key file, never hardcoded
- optional PirateFace metadata is disabled unless explicitly configured
"""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import requests
from flask import Flask, g, jsonify, request, send_from_directory
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

BASE_DIR = Path(__file__).resolve().parent
VERSION = "3.0.1"
ADMIN_TOKEN_HEADER = "X-Admin-Token"

DEFAULT_PRICING = {
    "input_token": 0.0000001,
    "output_token": 0.0000002,
    "base_fee": 0.01,
    "max_free_tokens": 1000,
}

PLAN_OPTIONS = {
    "free": {"price": 0.0, "tokens": 1000, "name": "Free Tier"},
    "pro": {"price": 4.99, "tokens": 50000, "name": "Pro Tier"},
    "enterprise": {"price": 29.99, "tokens": 500000, "name": "Enterprise"},
}

REQUEST_COUNT = Counter(
    "revenue_api_requests_total", "Total requests", ["endpoint", "method", "status"]
)
REVENUE_GAUGE = Gauge("revenue_api_total_revenue", "Total revenue recorded")
REQUESTS_GAUGE = Gauge("revenue_api_total_requests", "Total requests processed")
USERS_GAUGE = Gauge("revenue_api_active_users", "Active users count")
REQUEST_DURATION = Histogram(
    "revenue_api_request_duration_seconds", "Request duration"
)


def _env_path(name: str, default: str) -> Path:
    raw = os.environ.get(name, "").strip()
    candidate = Path(raw).expanduser() if raw else BASE_DIR / default
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    return candidate.resolve()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _load_default_config() -> dict:
    return {
        "host": os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1",
        "port": _env_int("PORT", 5005),
        "free_llmapi_url": (
            os.environ.get("FREELLMAPI_URL", "").strip()
            or os.environ.get("FRELLMAPI_URL", "").strip()
            or "http://127.0.0.1:31415/v1/chat/completions"
        ),
        "free_llmapi_key": os.environ.get("FREELLMAPI_API_KEY", "").strip(),
        "free_llmapi_key_file": str(_env_path("FREELLMAPI_KEY_FILE", "state/freellmapi.key")),
        "revenue_db": str(_env_path("REVENUE_DB", "data/revenue_tracking.json")),
        "admin_token": os.environ.get("ADMIN_TOKEN", "").strip(),
        "upstream_timeout": _env_float("UPSTREAM_TIMEOUT", 30.0),
        "trust_proxy": os.environ.get("TRUST_PROXY", "0").strip() == "1",
        "public_base_url": os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/"),
        "free_tier_enabled": os.environ.get("FREE_TIER_ENABLED", "1").strip() != "0",
        "pricing": dict(DEFAULT_PRICING),
        "pirateface_tracker": os.environ.get("PIRATEFACE_TRACKER", "").strip(),
        "pirateface_hash": os.environ.get("PIRATEFACE_TORRENT_HASH", "").strip(),
        "pirateface_api": os.environ.get("PIRATEFACE_API", "").strip(),
    }


def _empty_db() -> dict:
    return {
        "users": {},
        "transactions": [],
        "stats": {"total_revenue": 0.0, "total_requests": 0},
    }


def _normalize_db(data: object) -> dict:
    if not isinstance(data, dict):
        return _empty_db()
    users = data.get("users")
    transactions = data.get("transactions")
    stats = data.get("stats")
    db = _empty_db()
    if isinstance(users, dict):
        db["users"] = users
    if isinstance(transactions, list):
        db["transactions"] = transactions
    if isinstance(stats, dict):
        db["stats"]["total_revenue"] = float(stats.get("total_revenue", 0.0) or 0.0)
        db["stats"]["total_requests"] = int(stats.get("total_requests", 0) or 0)
    return db


def _load_db(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return _normalize_db(json.load(handle))
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        return _empty_db()


def _save_db(path: Path, db: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(db, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(tmp, path)


def read_api_key(cfg: dict) -> str:
    """Read the FreeLLMAPI key from env or a key file. Never logs the value."""
    inline = (cfg.get("free_llmapi_key") or "").strip()
    if inline:
        return inline
    path = Path(cfg.get("free_llmapi_key_file") or "")
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not content:
        return ""
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("openAiApiKey:"):
            return line.split(":", 1)[1].strip()
    return content


def _safe_endpoint(url: str) -> str:
    """Drop any userinfo from a URL before exposing it in a status response."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return f"{parsed.scheme}://{host}{parsed.path}" if parsed.scheme else parsed.path
    except ValueError:
        return ""


def _calculate_cost(cfg: dict, input_tokens: int, output_tokens: int) -> float:
    pricing = cfg["pricing"]
    cost = (
        pricing["base_fee"]
        + input_tokens * pricing["input_token"]
        + output_tokens * pricing["output_token"]
    )
    return round(float(cost), 6)


def _pirateface_payload(cfg: dict) -> dict:
    tracker = (cfg.get("pirateface_tracker") or "").strip()
    torrent_hash = (cfg.get("pirateface_hash") or "").strip()
    api = (cfg.get("pirateface_api") or "").strip()
    configured = bool(tracker and torrent_hash)
    payload = {
        "configured": configured,
        "status": "configured" if configured else "not_configured",
        "tracker": tracker or None,
        "torrent_hash": torrent_hash or None,
        "api": api or None,
    }
    if configured:
        payload["magnet"] = (
            f"magnet:?xt=urn:btih:{quote(torrent_hash, safe='')}"
            f"&tr={quote(tracker, safe='')}"
        )
    else:
        payload["note"] = (
            "Set PIRATEFACE_TRACKER and PIRATEFACE_TORRENT_HASH to enable metadata."
        )
    return payload


def create_app(config: dict | None = None) -> Flask:
    cfg = _load_default_config()
    if config:
        cfg.update(config)

    app = Flask(__name__, static_folder=None)
    app.config["ESPRIE_CFG"] = cfg
    db_lock = threading.Lock()

    def db_path() -> Path:
        return Path(cfg["revenue_db"])

    def get_user_id() -> str:
        api_key = request.headers.get("X-API-Key", "").strip()
        if api_key:
            source = api_key
        else:
            forwarded = ""
            if cfg.get("trust_proxy"):
                forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            source = forwarded or request.remote_addr or "unknown"
        import hashlib

        return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]

    def record_usage(user_id: str, input_tokens: int, output_tokens: int, cost: float):
        now = datetime.now(timezone.utc).isoformat()
        month = now[:7]
        with db_lock:
            db = _load_db(db_path())
            user = db["users"].setdefault(
                user_id,
                {"monthly_tokens": 0, "paid": False, "subscription": None},
            )
            if user.get("month") != month:
                user["monthly_tokens"] = 0
                user["month"] = month
            user["monthly_tokens"] = int(user.get("monthly_tokens", 0)) + int(
                input_tokens + output_tokens
            )
            user.setdefault("usage_history", []).append(
                {
                    "timestamp": now,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cost": cost,
                }
            )
            db["transactions"].append(
                {
                    "user_id": user_id,
                    "timestamp": now,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cost": cost,
                }
            )
            db["stats"]["total_revenue"] = round(
                float(db["stats"].get("total_revenue", 0.0)) + cost, 6
            )
            db["stats"]["total_requests"] = int(db["stats"].get("total_requests", 0)) + 1
            _save_db(db_path(), db)
            summary = {
                "user_monthly_tokens": user["monthly_tokens"],
                "total_revenue": db["stats"]["total_revenue"],
                "total_requests": db["stats"]["total_requests"],
            }
        return summary

    def update_metrics(db: dict | None = None) -> None:
        if db is None:
            with db_lock:
                db = _load_db(db_path())
        REVENUE_GAUGE.set(float(db["stats"].get("total_revenue", 0.0)))
        REQUESTS_GAUGE.set(int(db["stats"].get("total_requests", 0)))
        USERS_GAUGE.set(len(db["users"]))

    def admin_error():
        expected = (cfg.get("admin_token") or "").strip()
        provided = request.headers.get(ADMIN_TOKEN_HEADER, "").strip()
        if not provided:
            auth = request.headers.get("Authorization", "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if expected:
            if not provided or not hmac.compare_digest(provided, expected):
                return (
                    jsonify(
                        {
                            "error": "unauthorized",
                            "detail": "A valid admin token is required.",
                        }
                    ),
                    401,
                )
            return None
        if (request.remote_addr or "") not in {"127.0.0.1", "::1"}:
            return (
                jsonify(
                    {
                        "error": "forbidden",
                        "detail": "ADMIN_TOKEN is not configured; admin endpoints are restricted to loopback.",
                    }
                ),
                403,
            )
        return None

    @app.before_request
    def before_request():
        g.start_time = time.time()

    @app.after_request
    def after_request(response):
        duration = time.time() - g.get("start_time", time.time())
        REQUEST_DURATION.observe(duration)
        REQUEST_COUNT.labels(
            endpoint=request.endpoint or "unknown",
            method=request.method,
            status=str(response.status_code),
        ).inc()
        if request.endpoint in {"stats", "billing", "usage", "pirateface", "metrics"}:
            update_metrics()
        return response

    @app.route("/", methods=["GET"])
    def root():
        return jsonify(
            {
                "name": "EsprieAether Revenue API",
                "version": VERSION,
                "endpoints": [
                    "/health",
                    "/status",
                    "/dashboard",
                    "/widget",
                    "/api/chat",
                    "/billing",
                    "/billing/invite",
                    "/usage",
                    "/pirateface",
                ],
                "admin_endpoints": ["/stats", "/metrics"],
                "pricing": cfg["pricing"],
                "dashboard": "/dashboard",
                "status": "operational",
            }
        )

    @app.route("/health", methods=["GET"])
    def health():
        return jsonify(
            {
                "status": "ok",
                "service": "revenue-api",
                "version": VERSION,
                "port": cfg["port"],
            }
        )

    @app.route("/status", methods=["GET"])
    def status():
        key_configured = bool(read_api_key(cfg))
        return jsonify(
            {
                "status": "ok",
                "service": "revenue-api",
                "version": VERSION,
                "llm_endpoint": _safe_endpoint(cfg["free_llmapi_url"]),
                "llm_key_configured": key_configured,
                "admin_auth_configured": bool(cfg.get("admin_token")),
                "free_tier_enabled": bool(cfg.get("free_tier_enabled")),
                "free_tokens_per_month": cfg["pricing"]["max_free_tokens"],
                "pricing": cfg["pricing"],
                "pirateface": {"configured": bool(_pirateface_configured(cfg))},
            }
        )

    def _pirateface_configured(c: dict) -> bool:
        return bool(
            (c.get("pirateface_tracker") or "").strip()
            and (c.get("pirateface_hash") or "").strip()
        )

    @app.route("/dashboard", methods=["GET"])
    def dashboard():
        return send_from_directory(str(BASE_DIR), "production_dashboard.html")

    @app.route("/widget", methods=["GET"])
    def widget():
        return send_from_directory(str(BASE_DIR), "dashboard_widget.html")

    @app.route("/metrics", methods=["GET"])
    def metrics():
        denied = admin_error()
        if denied is not None:
            return denied
        return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}

    @app.route("/billing", methods=["GET"])
    def billing():
        user_id = get_user_id()
        with db_lock:
            db = _load_db(db_path())
        user = db["users"].get(user_id, {})
        monthly_tokens = int(user.get("monthly_tokens", 0))
        return jsonify(
            {
                "user_id": user_id,
                "monthly_tokens": monthly_tokens,
                "free_tokens_remaining": max(
                    0, int(cfg["pricing"]["max_free_tokens"]) - monthly_tokens
                ),
                "account_balance": 0.0,
                "subscription_tier": user.get("subscription") or "free",
                "billing_note": "Usage accounting only; no payment processor is connected.",
            }
        )

    @app.route("/billing/invite", methods=["GET"])
    def billing_invite():
        plan_key = request.args.get("plan", "free")
        plan_info = PLAN_OPTIONS.get(plan_key, PLAN_OPTIONS["free"])
        ref = request.args.get("ref", "esprieaether").strip()
        if not ref or len(ref) > 64:
            ref = "esprieaether"
        base = cfg.get("public_base_url") or request.host_url.rstrip("/")
        invite_url = (
            f"{base}/billing?plan={quote(plan_key)}"
            f"&tokens={plan_info['tokens']}&ref={quote(ref)}"
        )
        return jsonify(
            {
                "invite_url": invite_url,
                "plan": dict(plan_info),
                "status": "quote_only",
                "note": "No checkout or payment processing is included in this build.",
            }
        )

    @app.route("/usage", methods=["GET"])
    def usage():
        user_id = get_user_id()
        with db_lock:
            db = _load_db(db_path())
        user = db["users"].get(user_id, {})
        history = user.get("usage_history", [])
        if not isinstance(history, list):
            history = []
        total_cost = sum(
            float(item.get("cost", 0.0)) for item in history if isinstance(item, dict)
        )
        return jsonify(
            {
                "user_id": user_id,
                "usage_history": history[-10:],
                "total_spent": round(total_cost, 6),
            }
        )

    @app.route("/api/chat", methods=["POST"])
    def chat():
        data = request.get_json(silent=True) or {}
        message = data.get("message")
        model = data.get("model", "auto")
        if not isinstance(message, str) or not message.strip():
            return jsonify({"error": "message required"}), 400
        message = message.strip()
        if len(message) > 8000:
            return jsonify({"error": "message too long (max 8000 characters)"}), 413
        if not isinstance(model, str) or not model.strip():
            model = "auto"
        model = model.strip()
        if len(model) > 100:
            return jsonify({"error": "model name too long"}), 400

        user_id = get_user_id()
        with db_lock:
            db = _load_db(db_path())
        user = db["users"].get(user_id, {})
        used_tokens = int(user.get("monthly_tokens", 0))
        if cfg.get("free_tier_enabled") and used_tokens >= int(
            cfg["pricing"]["max_free_tokens"]
        ):
            return (
                jsonify(
                    {
                        "error": "Free tier limit reached.",
                        "upgrade_info": "/billing/invite",
                    }
                ),
                429,
            )

        key = read_api_key(cfg)
        upstream = str(cfg["free_llmapi_url"])
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if not key and (urlparse(upstream).hostname or "") not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            return (
                jsonify(
                    {
                        "error": "FreeLLMAPI key is not configured.",
                        "detail": "Set FREELLMAPI_API_KEY or FREELLMAPI_KEY_FILE.",
                    }
                ),
                503,
            )

        payload = {"model": model, "messages": [{"role": "user", "content": message}]}
        try:
            resp = requests.post(
                upstream,
                headers=headers,
                json=payload,
                timeout=float(cfg.get("upstream_timeout", 30.0)),
            )
            resp.raise_for_status()
            result = resp.json()
            if not isinstance(result, dict):
                raise ValueError("upstream returned a non-object response")
        except (requests.RequestException, ValueError):
            return (
                jsonify(
                    {
                        "error": "upstream LLM request failed",
                        "endpoint": _safe_endpoint(upstream),
                    }
                ),
                502,
            )

        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        content = ""
        try:
            content = result["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            content = ""
        input_tokens = int(usage.get("prompt_tokens") or (len(message) // 4 + 50))
        output_tokens = int(
            usage.get("completion_tokens")
            or (len(content) // 4 + 50 if isinstance(content, str) else 50)
        )
        cost = _calculate_cost(cfg, input_tokens, output_tokens)
        summary = record_usage(user_id, input_tokens, output_tokens, cost)

        result["billing"] = {
            "user_id": user_id[:8] + "...",
            "input_tokens_est": input_tokens,
            "output_tokens_est": output_tokens,
            "cost": cost,
            "total_revenue": summary["total_revenue"],
            "monthly_tokens": summary["user_monthly_tokens"],
        }
        return jsonify(result), 200

    @app.route("/pirateface", methods=["GET"])
    def pirateface():
        return jsonify(_pirateface_payload(cfg))

    @app.route("/pirateface/download", methods=["POST"])
    def pirateface_download():
        payload = _pirateface_payload(cfg)
        if not payload.get("configured"):
            return (
                jsonify(
                    {
                        "error": "PirateFace is not configured.",
                        "detail": payload.get("note", ""),
                    }
                ),
                503,
            )
        data = request.get_json(silent=True) or {}
        requested_hash = data.get("torrent_hash")
        if isinstance(requested_hash, str) and requested_hash.strip():
            tracker = payload["tracker"]
            torrent_hash = requested_hash.strip()
            payload = {
                "configured": True,
                "status": "metadata_only",
                "tracker": tracker,
                "torrent_hash": torrent_hash,
                "magnet": f"magnet:?xt=urn:btih:{quote(torrent_hash, safe='')}&tr={quote(tracker, safe='')}",
            }
        else:
            payload = dict(payload)
        payload["status"] = "metadata_only"
        payload["note"] = (
            "This service returns metadata only; it does not download or seed torrents."
        )
        return jsonify(payload)

    @app.route("/stats", methods=["GET"])
    def stats():
        denied = admin_error()
        if denied is not None:
            return denied
        with db_lock:
            db = _load_db(db_path())
        return jsonify(
            {
                "total_revenue": db["stats"].get("total_revenue", 0.0),
                "total_requests": db["stats"].get("total_requests", 0),
                "active_users": len(db["users"]),
                "pricing": cfg["pricing"],
                "pirateface": {"configured": bool(_pirateface_configured(cfg))},
            }
        )

    return app


app = create_app()


if __name__ == "__main__":
    cfg = app.config["ESPRIE_CFG"]
    print(
        f"Starting EsprieAether Revenue API v{VERSION} on "
        f"{cfg['host']}:{cfg['port']}"
    )
    app.run(host=cfg["host"], port=cfg["port"], debug=False, threaded=True)
