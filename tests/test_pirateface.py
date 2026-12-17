import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pirateface_integration as pf  # noqa: E402


def base_config(tmp: Path, **overrides):
    cfg = {
        "host": "127.0.0.1",
        "port": 5006,
        "tracker": "",
        "torrent_hash": "",
        "api": "",
        "torrent_dir": str(tmp / "torrents"),
        "models_dir": str(tmp / "models"),
        "allow_download": False,
    }
    cfg.update(overrides)
    return cfg


class PirateFaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_obj.name)

    def tearDown(self):
        self.tmp_obj.cleanup()

    def make_client(self, **overrides):
        app = pf.create_app(base_config(self.tmp, **overrides))
        app.testing = True
        return app.test_client()

    def test_health_and_default_status_not_configured(self):
        client = self.make_client()
        self.assertEqual(client.get("/health").status_code, 200)
        data = client.get("/pirateface/status").get_json()
        self.assertFalse(data["configured"])
        self.assertEqual(data["status"], "not_configured")
        self.assertIsNone(data["magnet"])
        self.assertEqual(client.post("/pirateface/download", json={}).status_code, 503)

    def test_invalid_tracker_or_hash_is_not_configured(self):
        client = self.make_client(tracker="ftp://bad", torrent_hash="a" * 32)
        self.assertFalse(client.get("/pirateface/status").get_json()["configured"])
        client = self.make_client(tracker="https://tracker.example/announce", torrent_hash="short")
        self.assertFalse(client.get("/pirateface/status").get_json()["configured"])

    def test_configured_download_is_metadata_only_by_default(self):
        client = self.make_client(
            tracker="https://tracker.example/announce", torrent_hash="b" * 32
        )
        data = client.get("/pirateface/status").get_json()
        self.assertTrue(data["configured"])
        self.assertIn("magnet:?xt=urn:btih:", data["magnet"])
        res = client.post("/pirateface/download", json={})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["status"], "metadata_only")
        self.assertEqual(client.post("/pirateface/download", json={"torrent_hash": "../x"}).status_code, 400)

    def test_verify_confines_paths_to_models_directory(self):
        models = self.tmp / "models"
        models.mkdir(parents=True)
        sample = models / "sample.bin"
        sample.write_bytes(b"esprieaether-test")
        expected_hash = hashlib.sha256(b"esprieaether-test").hexdigest()
        outside = self.tmp / "outside.txt"
        outside.write_text("nope", encoding="utf-8")

        client = self.make_client(
            tracker="https://tracker.example/announce",
            torrent_hash="c" * 32,
            models_dir=str(models),
        )
        res = client.post("/pirateface/verify", json={"path": str(sample)})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertFalse(body["verified"])
        self.assertEqual(body["sha256"], expected_hash)
        self.assertEqual(client.post("/pirateface/verify", json={"path": str(outside)}).status_code, 403)
        self.assertEqual(
            client.post("/pirateface/verify", json={"path": str(models / "missing.bin")}).status_code,
            404,
        )
        self.assertEqual(client.post("/pirateface/verify", json={}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
