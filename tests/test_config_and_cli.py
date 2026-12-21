import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pigeon_post import cli, config


class ConfigAndCliTests(unittest.TestCase):
    def test_feeds_json_is_valid_and_covers_all_channels(self):
        feeds_path = config.get_feeds_file()
        self.assertTrue(feeds_path.is_file(), f"Missing feeds file: {feeds_path}")
        data = json.loads(feeds_path.read_text(encoding="utf-8"))
        for ch in ("tech", "finance", "geopolitics"):
            self.assertIn(ch, data)
            self.assertGreaterEqual(len(data[ch]), 5)
            for item in data[ch]:
                self.assertTrue(item["url"].startswith("https://"), f"Non-HTTPS feed URL: {item}")
                self.assertTrue(item["name"].strip())

    def test_env_overrides_route_and_proxy(self):
        env = {
            "PIGEON_POST_APP_ID": "cli_test_app",
            "PIGEON_POST_CHAT_ID": "oc_test_chat",
            "PIGEON_POST_OWNER_OPEN_ID": "ou_test_owner",
            "PIGEON_POST_BOT_NAME": "Test Bot",
            "PIGEON_POST_PROXY": "http://127.0.0.1:8888",
        }
        with patch.dict(os.environ, env, clear=False):
            route = config.get_feishu_route()
            self.assertEqual(route["app_id"], "cli_test_app")
            self.assertEqual(route["outbound_test"]["chat_id"], "oc_test_chat")
            self.assertEqual(route["owner"]["open_id"], "ou_test_owner")
            self.assertEqual(config.get_proxy_url(), "http://127.0.0.1:8888")

    def test_cli_demo_generates_all_downstream_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = cli.main(["demo", tmp])
            self.assertEqual(rc, 0)
            out = Path(tmp)
            expected = [
                "demo-all-channels.html",
                "demo-weekly-v2.html",
                "demo-card-daily.json",
                "demo-card-finance.json",
                "demo-card-geopolitics.json",
                "demo-card-weekly.json",
                "demo-feishu-doc.xml",
            ]
            for name in expected:
                p = out / name
                self.assertTrue(p.is_file() and p.stat().st_size > 100, f"Invalid demo artifact: {p}")


if __name__ == "__main__":
    unittest.main()
