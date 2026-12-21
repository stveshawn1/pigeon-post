import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pigeon_post import cli, config, sinks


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

    def test_pluggable_sinks_and_custom_file_loading(self):
        names = {item["name"] for item in sinks.list_sinks()}
        for required in ("feishu", "html", "markdown", "webhook", "slack", "telegram"):
            self.assertIn(required, names)

        sample = config.PROJECT_ROOT / "examples" / "tech-daily.json"
        payload = json.loads(sample.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "brief.md"
            md_sink = sinks.get_sink("markdown")
            res = md_sink.deliver(payload, sinks.SinkContext(channel="tech", output_path=md_path))
            self.assertTrue(res["ok"])
            self.assertTrue(md_path.is_file() and "## " in md_path.read_text(encoding="utf-8"))

        for stub_name in ("webhook", "slack", "telegram"):
            stub = sinks.get_sink(stub_name)
            res = stub.deliver(payload, sinks.SinkContext(channel="tech", dry_run=True))
            self.assertTrue(res["ok"] and res["dry_run"])

        # Dynamic custom sink loading from file path
        template_path = config.PROJECT_ROOT / "pigeon_post" / "sinks" / "custom_template.py"
        custom = sinks.get_sink(str(template_path))
        custom_res = custom.deliver(payload, sinks.SinkContext(channel="tech", dry_run=True))
        self.assertTrue(custom_res["ok"] and custom_res["dry_run"])
        self.assertGreater(custom_res["preview"]["count"], 0)

        # Verify CLI `deliver` subcommand end-to-end
        self.assertEqual(cli.main(["deliver", "--sink", "slack", "--input", str(sample), "--dry-run"]), 0)
        self.assertEqual(cli.main(["deliver", "--sink", str(template_path), "--input", str(sample), "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
