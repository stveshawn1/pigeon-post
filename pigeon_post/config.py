"""Centralized configuration resolver for pigeon-post.

Precedence (highest to lowest):
  1. Explicit CLI arguments
  2. Environment variables (`PIGEON_POST_*` / standard `HTTP_PROXY` / `HTTPS_PROXY`)
  3. Local JSON config file (`$PIGEON_POST_CONFIG`, `./config/config.json`, or `~/.config/pigeon-post/config.json`)
  4. Portable defaults under the project directory or user home directory.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent
DEFAULT_USER_CONFIG_DIR = Path.home() / ".config" / "pigeon-post"


def load_config_file() -> dict[str, Any]:
    """Load optional JSON configuration file if present."""
    candidates: list[Path] = []
    env_cfg = os.environ.get("PIGEON_POST_CONFIG", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser())
    candidates.append(Path.cwd() / "config" / "config.json")
    candidates.append(PROJECT_ROOT / "config" / "config.json")
    candidates.append(DEFAULT_USER_CONFIG_DIR / "config.json")

    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                pass
    return {}


def _get(cfg: dict[str, Any], env_key: str, cfg_path: tuple[str, ...], default: str = "") -> str:
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return env_val
    cur: Any = cfg
    for part in cfg_path:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            cur = None
            break
    if isinstance(cur, str) and cur.strip():
        return cur.strip()
    return default


def get_data_dir() -> Path:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_DATA_DIR", ("paths", "data_dir"))
    if raw:
        return Path(raw).expanduser()
    return PROJECT_ROOT / "data"


def get_history_db() -> Path:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_DB", ("paths", "history_db"))
    if raw:
        return Path(raw).expanduser()
    return get_data_dir() / "reading.sqlite3"


def get_brief_archive_dir() -> Path:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_ARCHIVE_DIR", ("paths", "brief_archive_dir"))
    if raw:
        return Path(raw).expanduser()
    return get_data_dir() / "briefs"


def get_feeds_file() -> Path:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_FEEDS_FILE", ("paths", "feeds_file"))
    if raw:
        return Path(raw).expanduser()
    return PROJECT_ROOT / "config" / "feeds.json"


def get_yarr_db() -> Path:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_YARR_DB", ("sources", "yarr_db"))
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Library" / "Application Support" / "yarr" / "storage.db"


def get_trendradar_dir() -> Path:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_TRENDRADAR_DIR", ("sources", "trendradar_dir"))
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Applications" / "TrendRadar" / "output" / "news"


def get_lark_cli() -> str:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_LARK_CLI", ("feishu", "lark_cli"))
    if raw:
        return str(Path(raw).expanduser())
    found = shutil.which("lark-cli")
    if found:
        return found
    for candidate in (
        Path.home() / ".npm-global" / "bin" / "lark-cli",
        Path("/opt/homebrew/bin/lark-cli"),
        Path("/usr/local/bin/lark-cli"),
    ):
        if candidate.is_file():
            return str(candidate)
    return "lark-cli"


def get_lark_config_dir() -> str:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_LARK_CONFIG_DIR", ("feishu", "cli_config_dir"))
    if raw:
        return str(Path(raw).expanduser())
    env_lark = os.environ.get("LARKSUITE_CLI_CONFIG_DIR", "").strip()
    if env_lark:
        return str(Path(env_lark).expanduser())
    return str(DEFAULT_USER_CONFIG_DIR)


def get_connection_file() -> Path | None:
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_CONNECTION_FILE", ("feishu", "connection_file"))
    if raw:
        return Path(raw).expanduser()
    return None


def get_feishu_route() -> dict[str, Any]:
    """Resolve Feishu app_id, chat_id, owner_open_id, bot_name from env / config / route file."""
    cfg = load_config_file()
    app_id = _get(cfg, "PIGEON_POST_APP_ID", ("feishu", "app_id"))
    chat_id = _get(cfg, "PIGEON_POST_CHAT_ID", ("feishu", "chat_id"))
    owner_open_id = _get(cfg, "PIGEON_POST_OWNER_OPEN_ID", ("feishu", "owner_open_id"))
    bot_name = _get(cfg, "PIGEON_POST_BOT_NAME", ("feishu", "bot_name"))

    if app_id and chat_id:
        return {
            "app_id": app_id,
            "bot_name": bot_name,
            "owner": {"open_id": owner_open_id},
            "outbound_test": {"chat_id": chat_id},
        }

    route_env = os.environ.get("PIGEON_POST_ROUTE_FILE", "").strip()
    route_path = (
        Path(route_env).expanduser()
        if route_env
        else Path(get_lark_config_dir()) / "reading-route.json"
    )
    if route_path.is_file():
        data = json.loads(route_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data

    raise FileNotFoundError(
        "Feishu route not configured. Set PIGEON_POST_APP_ID & PIGEON_POST_CHAT_ID, "
        "create config/config.json from config/config.example.json, or run `pigeon-post setup`."
    )


def get_proxy_url() -> str | None:
    """Return configured HTTP/HTTPS proxy URL if explicitly set, else None."""
    cfg = load_config_file()
    raw = _get(cfg, "PIGEON_POST_PROXY", ("network", "proxy_url"))
    if raw:
        return raw
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    return None


def get_timezone() -> str:
    cfg = load_config_file()
    return _get(cfg, "PIGEON_POST_TZ", ("schedule", "timezone"), default="Asia/Shanghai")
