import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import revenue_api_v3 as api  # noqa: E402


def base_config(tmp: Path, **overrides):
    cfg = {
        "host": "127.0.0.1",
        "port": 5005,
        "free_llmapi_url": "http://127.0.0.1:31415/v1/chat/completions",
        "free_llmapi_key": "",
        "free_llmapi_key_file": str(tmp / "missing.key"),
        "revenue_db": str(tmp / "revenue.json"),
        "admin_token": "test-admin-token",
        "upstream_timeout": 5.0,
        "trust_proxy": False,
        "public_base_url": "",
        "free_tier_enabled": True,
        "pricing": dict(api.DEFAULT_PRICING),
        "pirateface_tracker": "",
        "pirateface_hash": "",
        "pirateface_api": "",
    }
    cfg.update(overrides)
    return cfg


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError("boom")

    def json(self):
        return self.payload


class RevenueApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_obj.name)

    def tearDown(self):
        self.tmp_obj.cleanup()

    def make_app(self, **overrides):
        cfg = base_config(self.tmp, **overrides)
        app = api.create_app(cfg)
        app.testing = True
        return app, app.test_client()

    def test_health_root_dashboard_widget(self):
        _, client = self.make_app()
        root = client.get("/")
        self.assertEqual(root.status_code, 200)
        self.assertEqual(root.get_json()["name"], "EsprieAether Revenue API")
        health = client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "ok")
        dashboard_res = client.get("/dashboard")
        self.assertEqual(dashboard_res.status_code, 200)
        self.assertIn("EsprieAether", dashboard_res.get_data(as_text=True))
        dashboard_res.close()
        widget_res = client.get("/widget")
        self.assertEqual(widget_res.status_code, 200)
        widget_res.close()

    def test_status_never_leaks_key_or_absolute_key_path(self):
        key_file = self.tmp / "state.key"
        key_file.write_text("openAiApiKey: super-secret-value\n", encoding="utf-8")
        _, client = self.make_app(free_llmapi_key_file=str(key_file))
        res = client.get("/status")
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertNotIn("super-secret-value", body)
        self.assertNotIn(str(key_file), body)
        data = res.get_json()
        self.assertTrue(data["llm_key_configured"])
        self.assertEqual(data["llm_endpoint"], "http://127.0.0.1:31415/v1/chat/completions")

    def test_admin_stats_requires_token(self):
        _, client = self.make_app()
        self.assertEqual(client.get("/stats").status_code, 401)
        self.assertEqual(
            client.get("/stats", headers={"X-Admin-Token": "wrong"}).status_code, 401
        )
        ok = client.get("/stats", headers={"X-Admin-Token": "test-admin-token"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.get_json()["total_requests"], 0)
        bearer = client.get("/stats", headers={"Authorization": "Bearer test-admin-token"})
        self.assertEqual(bearer.status_code, 200)

    def test_admin_endpoints_loopback_only_when_no_token(self):
        _, client = self.make_app(admin_token="")
        remote = client.get("/stats", environ_base={"REMOTE_ADDR": "203.0.113.9"})
        self.assertEqual(remote.status_code, 403)
        local = client.get("/stats")
        self.assertEqual(local.status_code, 200)

    def test_metrics_requires_admin(self):
        _, client = self.make_app()
        self.assertEqual(client.get("/metrics").status_code, 401)
        ok = client.get("/metrics", headers={"X-Admin-Token": "test-admin-token"})
        self.assertEqual(ok.status_code, 200)
        self.assertIn(b"revenue_api_requests_total", ok.data)

    def test_billing_usage_and_invite(self):
        _, client = self.make_app(public_base_url="https://example.test")
        billing = client.get("/billing")
        self.assertEqual(billing.status_code, 200)
        self.assertEqual(billing.get_json()["free_tokens_remaining"], 1000)
        usage = client.get("/usage")
        self.assertEqual(usage.status_code, 200)
        self.assertEqual(usage.get_json()["total_spent"], 0.0)
        invite = client.get("/billing/invite?plan=pro&ref=007aether").get_json()
        self.assertTrue(invite["invite_url"].startswith("https://example.test/billing?"))
        self.assertIn("plan=pro", invite["invite_url"])
        self.assertEqual(invite["plan"]["tokens"], 50000)

    def test_chat_validation(self):
        _, client = self.make_app()
        self.assertEqual(client.post("/api/chat", json={}).status_code, 400)
        self.assertEqual(
            client.post("/api/chat", json={"message": "   "}).status_code, 400
        )
        too_long = client.post("/api/chat", json={"message": "x" * 8001})
        self.assertEqual(too_long.status_code, 413)

    def test_chat_free_tier_limit(self):
        user_id = hashlib.sha256(b"127.0.0.1").hexdigest()[:16]
        db = {
            "users": {
                user_id: {"monthly_tokens": 1000, "month": "2026-12", "subscription": "free"}
            },
            "transactions": [],
            "stats": {"total_revenue": 0.0, "total_requests": 0},
        }
        (self.tmp / "revenue.json").write_text(json.dumps(db), encoding="utf-8")
        _, client = self.make_app()
        res = client.post("/api/chat", json={"message": "hello"})
        self.assertEqual(res.status_code, 429)

    def test_chat_success_records_usage_and_cost(self):
        key_file = self.tmp / "key.txt"
        key_file.write_text("openAiApiKey: local-test-key\n", encoding="utf-8")
        fake = FakeResponse(
            {
                "choices": [{"message": {"content": "PONG"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            }
        )
        with mock.patch.object(api.requests, "post", return_value=fake) as post:
            _, client = self.make_app(free_llmapi_key_file=str(key_file))
            res = client.post("/api/chat", json={"message": "ping", "model": "auto"})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        expected_cost = round(0.01 + 10 * 0.0000001 + 20 * 0.0000002, 6)
        self.assertEqual(data["billing"]["cost"], expected_cost)
        self.assertEqual(data["billing"]["input_tokens_est"], 10)
        self.assertEqual(data["billing"]["output_tokens_est"], 20)
        self.assertEqual(data["billing"]["total_revenue"], expected_cost)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer local-test-key")
        stored = json.loads((self.tmp / "revenue.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["stats"]["total_requests"], 1)
        self.assertAlmostEqual(stored["stats"]["total_revenue"], expected_cost)
        self.assertEqual(len(stored["transactions"]), 1)

    def test_chat_missing_key_for_remote_endpoint_returns_503(self):
        with mock.patch.object(api.requests, "post") as post:
            _, client = self.make_app(
                free_llmapi_url="https://remote.example/v1/chat/completions"
            )
            res = client.post("/api/chat", json={"message": "hello"})
        self.assertEqual(res.status_code, 503)
        post.assert_not_called()

    def test_chat_upstream_failure_returns_502_without_leaking_details(self):
        with mock.patch.object(api.requests, "post", side_effect=api.requests.ConnectionError("secret-ish")):
            _, client = self.make_app()
            res = client.post("/api/chat", json={"message": "hello"})
        self.assertEqual(res.status_code, 502)
        self.assertNotIn("secret-ish", res.get_data(as_text=True))

    def test_pirateface_not_configured_by_default(self):
        _, client = self.make_app()
        res = client.get("/pirateface")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertFalse(data["configured"])
        self.assertEqual(data["status"], "not_configured")
        self.assertIsNone(data.get("magnet"))
        self.assertEqual(client.post("/pirateface/download", json={}).status_code, 503)

    def test_pirateface_configured_returns_metadata_only(self):
        _, client = self.make_app(
            pirateface_tracker="https://tracker.example/announce",
            pirateface_hash="a" * 32,
        )
        res = client.get("/pirateface").get_json()
        self.assertTrue(res["configured"])
        self.assertIn("magnet:?xt=urn:btih:", res["magnet"])
        post = client.post("/pirateface/download", json={})
        self.assertEqual(post.status_code, 200)
        self.assertEqual(post.get_json()["status"], "metadata_only")


class PackageHygieneTests(unittest.TestCase):
    def test_no_hardcoded_personal_paths_or_fake_accounts(self):
        patterns = ["C:\\Users\\aether", "aether-espr", "esprieaether-hermes", "localhost:8443"]
        files = [
            ROOT / "revenue_api_v3.py",
            ROOT / "pirateface_integration.py",
            ROOT / "production_dashboard.html",
            ROOT / "dashboard_widget.html",
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for pattern in patterns:
                self.assertNotIn(pattern, text, f"{pattern!r} found in {path.name}")


if __name__ == "__main__":
    unittest.main()
