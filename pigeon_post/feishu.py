from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

try:
    from . import config
except ImportError:
    import config

CONNECTION_FILE = config.get_connection_file()
CLI_CONFIG_DIR = config.get_lark_config_dir()
LARK_CLI = config.get_lark_cli()
BRIEF_ARCHIVE_DIR = config.get_brief_archive_dir()
def _call_lark(
    *args: str,
    stdin_text: str | None = None,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    env = os.environ.copy()
    env["PATH"] = "/usr/local/bin:" + env.get("PATH", os.defpath)
    env["LARKSUITE_CLI_CONFIG_DIR"] = CLI_CONFIG_DIR
    proc = subprocess.run(
        [LARK_CLI, *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        cwd=str(cwd) if cwd is not None else None,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"lark-cli failed (rc={proc.returncode})")
    res = json.loads(proc.stdout)
    if not res.get("ok", True):
        err = res.get("error") or {}
        raise RuntimeError(f"Feishu API error: code={err.get('code')}")
    return res


def verified_recipient():
    route = Path(CLI_CONFIG_DIR) / "reading-route.json"
    if route.is_file():
        cfg = json.loads(route.read_text(encoding="utf-8"))
    else:
        cfg = config.get_feishu_route()
    if CONNECTION_FILE is not None and Path(CONNECTION_FILE).is_file():
        try:
            original = json.loads(Path(CONNECTION_FILE).read_text(encoding="utf-8"))
        except PermissionError:
            original = cfg
    else:
        original = cfg
    if (cfg["app_id"], cfg["outbound_test"]["chat_id"]) != (original["app_id"], original["outbound_test"]["chat_id"]):
        raise RuntimeError("Feishu recipient configuration mismatch")
    chat_id = cfg["outbound_test"]["chat_id"]
    expected_app_id = cfg["app_id"]

    who = _call_lark("whoami")
    who_data = who.get("data", who)
    if who_data.get("appId") != expected_app_id:
        raise RuntimeError("appId mismatch with connection receipt")

    chat_info = _call_lark("im", "chats", "get", "--as", "bot", "--chat-id", chat_id)
    chat_data = chat_info.get("data", chat_info)
    if chat_data.get("chat_mode") != "p2p":
        raise RuntimeError(f"Expected p2p chat, got {chat_data.get('chat_mode')}")

    bot_info = _call_lark("api", "GET", "/open-apis/bot/v3/info", "--as", "bot")
    bot_data = bot_info.get("data", bot_info)
    bot_name = bot_data.get("app_name") or cfg.get("bot_name") or ""
    if not bot_data.get("open_id") and not bot_name:
        raise RuntimeError("Missing bot identity")

    def is_mine(m: dict[str, Any]) -> bool:
        s = m.get("sender") or {}
        return (
            (bool(bot_data.get("open_id")) and bot_data["open_id"] in str(s))
            or (expected_app_id in str(s))
            or (s.get("sender_type") == "app" and bot_name and s.get("name") == bot_name)
        )

    return chat_id, is_mine


def recent_cards(chat_id, is_mine):
    result = _call_lark("im", "+chat-messages-list", "--as", "bot", "--chat-id", chat_id,
                        "--page-size", "20", "--order", "desc", "--json")
    messages = result.get("data", result)["messages"]
    return [str(m.get("content", "")) for m in messages
            if not m.get("deleted") and is_mine(m) and "连通试发" not in str(m.get("content", ""))]


def send_and_verify(
    card: dict[str, Any],
    *,
    idempotency_key: str,
    dedup_title: str,
) -> dict[str, Any]:
    chat_id, is_mine = verified_recipient()
    if any(dedup_title in card for card in recent_cards(chat_id, is_mine)):
        return {"status": "skipped_duplicate", "title": dedup_title}

    card_json = json.dumps(card, ensure_ascii=False)
    send_res = _call_lark(
        "im", "+messages-send", "--as", "bot", "--chat-id", chat_id,
        "--msg-type", "interactive",
        "--idempotency-key", idempotency_key,
        "--content", "-",
        stdin_text=card_json,
    )
    send_data = send_res.get("data", send_res)
    msg_id = send_data.get("message_id")
    chat_match = (send_data.get("chat_id") == chat_id)

    lst2 = _call_lark(
        "im", "+chat-messages-list", "--as", "bot", "--chat-id", chat_id,
        "--page-size", "20", "--order", "desc", "--json",
    )
    msgs2 = lst2.get("data", lst2).get("messages", [])
    matched = [m for m in msgs2 if is_mine(m) and m.get("message_id") == msg_id]
    title_in_readback = bool(matched and dedup_title in str(matched[0].get("content", "")))

    return {
        "status": "sent",
        "ok": send_res.get("ok", True),
        "message_id": msg_id,
        "chat_id_matches": chat_match,
        "card_bytes": len(card_json.encode("utf-8")),
        "readback_matched": bool(matched),
        "readback_title_verified": title_in_readback,
        "msg_type": matched[0].get("msg_type") if matched else None,
    }


def archive_brief(
    payload: dict[str, Any],
    *,
    mode: str,
    title: str,
    message_id: str | None,
) -> None:
    BRIEF_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    date_str = str(payload.get("date") or "unknown").strip()
    filename = f"{date_str}_{mode}.json"
    record = {
        "date": date_str,
        "mode": mode,
        "title": title,
        "message_id": message_id,
        "payload": payload,
    }
    (BRIEF_ARCHIVE_DIR / filename).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    index_path = BRIEF_ARCHIVE_DIR / "index.json"
    index: dict[str, Any] = {}
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    by_msg = index.setdefault("by_message_id", {})
    if message_id:
        by_msg[message_id] = filename
    index["latest"] = filename
    index[f"latest_{mode}"] = filename
    temp = index_path.with_suffix(".tmp")
    temp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(index_path)


def archive_html(
    html_content: str,
    *,
    date_str: str,
    mode: str,
    filename: str | None = None,
) -> Path:
    BRIEF_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    clean_date = str(date_str or "unknown").strip()
    out_name = filename or f"{clean_date}_{mode}.html"
    out = BRIEF_ARCHIVE_DIR / out_name
    out.write_text(html_content, encoding="utf-8")
    return out


def send_file_attachment(
    file_path: str | Path,
    *,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Send a local file attachment to the verified personal p2p Feishu chat."""
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Attachment file not found: {path}")
    chat_id, _ = verified_recipient()
    cmd = [
        "im",
        "+messages-send",
        "--as",
        "bot",
        "--chat-id",
        chat_id,
        "--file",
        path.name,
    ]
    if idempotency_key:
        cmd.extend(["--idempotency-key", idempotency_key[:50]])
    res = _call_lark(*cmd, cwd=path.parent)
    return {
        "status": "sent",
        "ok": bool(res.get("ok", True)),
        "file": path.name,
    }
