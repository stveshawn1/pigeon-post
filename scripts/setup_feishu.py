#!/usr/bin/env python3
"""Interactive setup wizard for Pigeon Post.

Creates `config/config.json` (git-ignored) and optionally checks `lark-cli` connectivity.
Never prints secrets or tokens.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "config.json"
EXAMPLE_PATH = REPO_ROOT / "config" / "config.example.json"


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{label}{suffix}: ").strip()
    except EOFError:
        val = ""
    return val or default


def main() -> int:
    print("=== Pigeon Post · Interactive Setup ===\n")

    lark_cli = shutil.which("lark-cli")
    if lark_cli:
        print(f"✓ Found lark-cli at: {lark_cli}")
    else:
        print("! `lark-cli` not found in PATH.")
        print("  You can still use offline HTML rendering & L1-L3 news collection without Feishu.")
        print("  For live Feishu delivery, install lark-cli first: npm install -g @larksuiteoapi/lark-cli\n")

    cfg = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    if CONFIG_PATH.is_file():
        print(f"Existing config detected at {CONFIG_PATH}; press Enter to keep current values.\n")
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    feishu_cfg = cfg.setdefault("feishu", {})
    feishu_cfg["app_id"] = _prompt("Feishu App ID (e.g. cli_xxx)", feishu_cfg.get("app_id", ""))
    feishu_cfg["chat_id"] = _prompt("Target P2P Chat ID (e.g. oc_xxx)", feishu_cfg.get("chat_id", ""))
    feishu_cfg["owner_open_id"] = _prompt("Owner Open ID (e.g. ou_xxx, required for gateway)", feishu_cfg.get("owner_open_id", ""))
    feishu_cfg["bot_name"] = _prompt("Bot Display Name", feishu_cfg.get("bot_name", "Daily Brief Bot"))
    feishu_cfg["cli_config_dir"] = _prompt(
        "lark-cli config directory",
        feishu_cfg.get("cli_config_dir", "~/.config/pigeon-post"),
    )
    feishu_cfg["lark_cli"] = lark_cli or feishu_cfg.get("lark_cli", "")

    net_cfg = cfg.setdefault("network", {})
    net_cfg["proxy_url"] = _prompt("Optional HTTP/HTTPS proxy URL (leave blank for direct)", net_cfg.get("proxy_url", ""))

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n✓ Saved configuration to {CONFIG_PATH} (git-ignored).")

    # Also write reading-route.json inside cli_config_dir for seamless lark-cli integration
    route_dir = Path(feishu_cfg["cli_config_dir"]).expanduser()
    route_dir.mkdir(parents=True, exist_ok=True)
    route_file = route_dir / "reading-route.json"
    route_payload = {
        "app_id": feishu_cfg["app_id"],
        "bot_name": feishu_cfg["bot_name"],
        "owner": {"open_id": feishu_cfg["owner_open_id"]},
        "outbound_test": {"chat_id": feishu_cfg["chat_id"]},
    }
    route_file.write_text(json.dumps(route_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    route_file.chmod(0o600)
    print(f"✓ Saved route file to {route_file} (chmod 600).")

    if lark_cli and feishu_cfg["app_id"] and not feishu_cfg["app_id"].startswith("cli_your_"):
        print("\nChecking lark-cli identity (`lark-cli whoami`)...")
        env = dict(**__import__("os").environ)
        env["LARKSUITE_CLI_CONFIG_DIR"] = str(route_dir)
        proc = subprocess.run([lark_cli, "whoami"], capture_output=True, text=True, env=env)
        if proc.returncode == 0:
            print("✓ lark-cli authentication verified!")
        else:
            print("! lark-cli is not logged in for this config dir yet. Run:")
            print(f"    LARKSUITE_CLI_CONFIG_DIR={route_dir} lark-cli config init")
    print("\nNext step: run `python3 -m pigeon_post.cli demo` to generate sample cards and HTML.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
