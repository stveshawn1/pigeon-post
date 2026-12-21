#!/usr/bin/env python3
"""Local Feishu Unified Gateway: WebSocket bot for interactive 3-channel card switching and brief Q&A.

Architecture:
- Upstream: Feishu Open Platform WebSocket long-connection via `lark-cli event consume`
  (zero public IP / server needed; credentials stay locally managed by `lark-cli`).
- Core gateway:
  1. Owner-only auth + `message_id` dedup in SQLite.
  2. Real-time single-card multi-channel switching (`card.action.trigger`) via `pigeon_post.cards`.
  3. Automatic daily-brief context injection (from the local brief archive dir or live Feishu card readback)
     and quoted-message readback (`reply_to` -> `im +messages-mget`).
  4. Optional dual-engine CLI router (configurable via environment variables or `config.json`) supporting:
     - Default `auto` (primary engine -> automatic failover on quota limit + cooldown cache)
     - `/neon <q>`, `/astra <q>`, `/both <q>` (side-by-side comparison)
     - `/use auto|neon|astra`, `/perm readonly|workspace`, `/new`, `/status`, `/help`
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import logging
import os
import pathlib
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import shutil

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pigeon_post import config as brief_config  # noqa: E402

HOME = pathlib.Path.home()
GATEWAY_DIR = pathlib.Path(os.environ.get("FEISHU_GATEWAY_DIR", str(HOME / ".feishu-gateway"))).expanduser()
CONFIG_FILE = GATEWAY_DIR / "config.json"
LOG_DIR = GATEWAY_DIR / "logs"
BRIEF_ARCHIVE_DIR = brief_config.get_brief_archive_dir()
DB_PATH = GATEWAY_DIR / "state.db"
LOCK_PATH = GATEWAY_DIR / "gateway.lock"

WORKSPACE_DIR = pathlib.Path(os.environ.get("FEISHU_GATEWAY_WORKSPACE", str(_REPO_ROOT))).expanduser()
CONNECTION_FILE = brief_config.get_connection_file()
CLI_CONFIG_DIR = brief_config.get_lark_config_dir()
LARK_CLI = brief_config.get_lark_cli()
AGY_BIN = os.environ.get("FEISHU_GATEWAY_SECONDARY_BIN", shutil.which("agy") or "agy")
CODEX_BIN = os.environ.get("FEISHU_GATEWAY_PRIMARY_BIN", shutil.which("codex") or "codex")

NEON_MODEL = os.environ.get("FEISHU_GATEWAY_SECONDARY_MODEL", "gemini-2.5-pro")
ASTRA_MODEL = os.environ.get("FEISHU_GATEWAY_PRIMARY_MODEL", "o4-mini")
DEFAULT_ENGINE_MODE = "auto"      # auto | neon | astra
DEFAULT_PERM_MODE = "readonly"    # readonly | workspace
ASTRA_COOLDOWN_SECONDS = 1800     # 30 minutes default cooldown after quota error
ENGINE_TIMEOUT_SECONDS = 320
MAX_FEISHU_MD_CHARS = 18000

QUOTA_ERROR_PATTERNS = (
    "usage_limit_exceeded",
    "hit your usage limit",
    "you've hit your usage limit",
    "you’ve hit your usage limit",
    "rate_limit_exceeded",
    "insufficient_quota",
    "quota exceeded",
)


def setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("feishu_gateway")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.FileHandler(LOG_DIR / "gateway.log", encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(sh)
    return logger


def load_connection_meta() -> Dict[str, Any]:
    if CONFIG_FILE.exists():
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return {
            "app_id": data["app_id"],
            "owner_open_id": data["owner_open_id"],
            "primary_chat_id": data["primary_chat_id"],
        }
    if CONNECTION_FILE is not None and CONNECTION_FILE.exists():
        data = json.loads(CONNECTION_FILE.read_text(encoding="utf-8"))
        return {
            "app_id": data["app_id"],
            "owner_open_id": data["owner"]["open_id"],
            "primary_chat_id": data["outbound_test"]["chat_id"],
        }
    route = brief_config.get_feishu_route()
    return {
        "app_id": route["app_id"],
        "owner_open_id": (route.get("owner") or {}).get("open_id", ""),
        "primary_chat_id": (route.get("outbound_test") or {}).get("chat_id", ""),
    }


def safe_subprocess_cwd() -> str:
    try:
        os.listdir(WORKSPACE_DIR)
        return str(WORKSPACE_DIR)
    except OSError:
        return str(GATEWAY_DIR)


def init_db() -> sqlite3.Connection:
    GATEWAY_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS processed_messages (
            message_id TEXT PRIMARY KEY,
            chat_id TEXT,
            sender_id TEXT,
            status TEXT NOT NULL,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chat_active_session (
            chat_id TEXT PRIMARY KEY,
            session_seq INTEGER NOT NULL DEFAULT 1,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sessions (
            session_key TEXT PRIMARY KEY,
            chat_id TEXT NOT NULL,
            engine_mode TEXT NOT NULL DEFAULT 'auto',
            perm_mode TEXT NOT NULL DEFAULT 'readonly',
            agy_conversation_id TEXT,
            codex_thread_id TEXT,
            agy_synced_seq INTEGER NOT NULL DEFAULT 0,
            codex_synced_seq INTEGER NOT NULL DEFAULT 0,
            last_brief_ref TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_key TEXT NOT NULL,
            seq INTEGER NOT NULL,
            role TEXT NOT NULL,
            engine TEXT NOT NULL,
            content TEXT NOT NULL,
            feishu_msg_id TEXT,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_turns_session_seq ON turns(session_key, seq);
        """
    )
    conn.commit()
    return conn


class GatewayState:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._lock = threading.RLock()

    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO meta(key, value, updated_at) VALUES(?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, time.time()),
            )
            self.conn.commit()

    def mark_message_if_new(self, message_id: str, chat_id: str, sender_id: str) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO processed_messages(message_id, chat_id, sender_id, status, created_at) "
                "VALUES(?, ?, ?, 'processing', ?)",
                (message_id, chat_id, sender_id, time.time()),
            )
            self.conn.commit()
            return cur.rowcount == 1

    def update_message_status(self, message_id: str, status: str) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE processed_messages SET status=? WHERE message_id=?",
                (status, message_id),
            )
            self.conn.commit()

    def get_active_session_seq(self, chat_id: str) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT session_seq FROM chat_active_session WHERE chat_id=?", (chat_id,)
            ).fetchone()
            if row:
                return int(row["session_seq"])
            self.conn.execute(
                "INSERT INTO chat_active_session(chat_id, session_seq, updated_at) VALUES(?, 1, ?)",
                (chat_id, time.time()),
            )
            self.conn.commit()
            return 1

    def bump_active_session_seq(self, chat_id: str) -> int:
        with self._lock:
            cur_seq = self.get_active_session_seq(chat_id)
            new_seq = cur_seq + 1
            self.conn.execute(
                "UPDATE chat_active_session SET session_seq=?, updated_at=? WHERE chat_id=?",
                (new_seq, time.time(), chat_id),
            )
            self.conn.commit()
            return new_seq

    def get_or_create_session(self, session_key: str, chat_id: str) -> Dict[str, Any]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM sessions WHERE session_key=?", (session_key,)
            ).fetchone()
            if row:
                return dict(row)
            default_engine = self.get_meta("global_engine_mode") or DEFAULT_ENGINE_MODE
            default_perm = self.get_meta("global_perm_mode") or DEFAULT_PERM_MODE
            now = time.time()
            self.conn.execute(
                "INSERT INTO sessions(session_key, chat_id, engine_mode, perm_mode, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (session_key, chat_id, default_engine, default_perm, now, now),
            )
            self.conn.commit()
            return dict(
                self.conn.execute("SELECT * FROM sessions WHERE session_key=?", (session_key,)).fetchone()
            )

    def update_session(self, session_key: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [session_key]
        with self._lock:
            self.conn.execute(f"UPDATE sessions SET {cols} WHERE session_key=?", vals)
            self.conn.commit()

    def append_turn(
        self, session_key: str, role: str, engine: str, content: str, feishu_msg_id: str = ""
    ) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM turns WHERE session_key=?",
                (session_key,),
            ).fetchone()
            next_seq = int(row["max_seq"]) + 1
            self.conn.execute(
                "INSERT INTO turns(session_key, seq, role, engine, content, feishu_msg_id, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                (session_key, next_seq, role, engine, content, feishu_msg_id, time.time()),
            )
            self.conn.commit()
            return next_seq

    def get_turns_after(self, session_key: str, after_seq: int, limit: int = 12) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT seq, role, engine, content FROM turns "
                "WHERE session_key=? AND seq>? ORDER BY seq ASC",
                (session_key, after_seq),
            ).fetchall()
            items = [dict(r) for r in rows]
            return items[-limit:] if len(items) > limit else items

    def get_max_seq(self, session_key: str) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM turns WHERE session_key=?",
                (session_key,),
            ).fetchone()
            return int(row["max_seq"])

    def get_astra_cooldown_until(self) -> float:
        raw = self.get_meta("astra_cooldown_until")
        if not raw:
            return 0.0
        try:
            return float(raw)
        except ValueError:
            return 0.0

    def set_astra_cooldown(self, seconds: float, reason: str) -> float:
        until = time.time() + max(60.0, seconds)
        self.set_meta("astra_cooldown_until", str(until))
        self.set_meta("astra_cooldown_reason", reason[:300])
        return until

    def clear_astra_cooldown(self) -> None:
        self.set_meta("astra_cooldown_until", "0")
        self.set_meta("astra_cooldown_reason", "")


def build_base_env(with_proxy: bool = False) -> Dict[str, str]:
    env = dict(os.environ)
    extra_paths = [
        str(HOME / ".gemini" / "antigravity" / "bin"),
        str(HOME / ".local" / "bin"),
        str(HOME / ".npm-global" / "bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    cur = env.get("PATH", "")
    parts = [p for p in extra_paths if p not in cur.split(":")]
    if parts:
        env["PATH"] = ":".join(parts + ([cur] if cur else []))
    env["LANG"] = "C.UTF-8"
    env["PYTHONUTF8"] = "1"
    proxy_url = brief_config.get_proxy_url()
    if with_proxy and proxy_url and not env.get("HTTPS_PROXY") and not env.get("https_proxy"):
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["NO_PROXY"] = "127.0.0.1,localhost,open.feishu.cn,feishu.cn"
    return env


def call_lark(args: List[str], stdin_text: Optional[str] = None, timeout: int = 30) -> Dict[str, Any]:
    env = build_base_env(with_proxy=False)
    env["LARKSUITE_CLI_CONFIG_DIR"] = CLI_CONFIG_DIR
    proc = subprocess.run(
        [LARK_CLI, *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"lark-cli failed (rc={proc.returncode}): {proc.stderr.strip()[:300]}")
    out = proc.stdout.strip()
    if not out:
        return {"ok": True}
    return json.loads(out)


def reply_markdown(
    target_message_id: str,
    markdown_text: str,
    *,
    reply_in_thread: bool = False,
    idempotency_key: Optional[str] = None,
) -> Optional[str]:
    args = [
        "im", "+messages-reply",
        "--as", "bot",
        "--message-id", target_message_id,
        "--markdown", "-",
    ]
    if reply_in_thread:
        args.append("--reply-in-thread")
    if idempotency_key:
        args.extend(["--idempotency-key", idempotency_key[:50]])
    res = call_lark(args, stdin_text=markdown_text)
    data = res.get("data", res)
    return data.get("message_id")


def edit_markdown(message_id: str, markdown_text: str) -> bool:
    try:
        call_lark(
            ["im", "+messages-edit", "--as", "bot", "--message-id", message_id, "--markdown", "-"],
            stdin_text=markdown_text,
        )
        return True
    except Exception:
        return False


def add_reaction(message_id: str, emoji_type: str = "OnIt") -> Optional[str]:
    """Attach an emoji reaction to user's message as lightweight 'processing' feedback."""
    for emoji in (emoji_type, "OK"):
        try:
            res = call_lark(
                [
                    "im", "reactions", "create",
                    "--as", "bot",
                    "--message-id", message_id,
                    "--data", json.dumps({"reaction_type": {"emoji_type": emoji}}),
                ]
            )
            data = res.get("data", res)
            rid = data.get("reaction_id")
            if rid:
                return str(rid)
        except Exception:
            continue
    return None


def delete_reaction(message_id: str, reaction_id: Optional[str]) -> None:
    if not reaction_id:
        return
    try:
        call_lark(
            [
                "im", "reactions", "delete",
                "--as", "bot",
                "--message-id", message_id,
                "--reaction-id", reaction_id,
            ]
        )
    except Exception:
        pass


def fetch_message_text_by_id(message_id: str) -> Optional[str]:
    try:
        res = call_lark(["im", "+messages-mget", "--as", "bot", "--message-ids", message_id, "--json"])
        data = res.get("data", res)
        msgs = data.get("messages") or data.get("items") or []
        if not msgs and isinstance(data, dict) and data.get("content"):
            msgs = [data]
        if msgs:
            m = msgs[0]
            content = str(m.get("content") or "").strip()
            return content[:6000] if content else None
    except Exception:
        pass
    return None


def load_brief_for_message(message_id: str) -> Optional[Tuple[str, str]]:
    """Return (brief_ref, rendered_text) if message_id matches an archived daily/weekly brief."""
    index_path = BRIEF_ARCHIVE_DIR / "index.json"
    if not index_path.exists():
        return None
    try:
        idx = json.loads(index_path.read_text(encoding="utf-8"))
        fname = (idx.get("by_message_id") or {}).get(message_id)
        if not fname:
            return None
        rec = json.loads((BRIEF_ARCHIVE_DIR / fname).read_text(encoding="utf-8"))
        return fname, format_brief_record(rec)
    except Exception:
        return None


def load_latest_brief(chat_id: str) -> Optional[Tuple[str, str]]:
    """Return (brief_ref, text) for the newest daily brief from archive or live chat readback."""
    index_path = BRIEF_ARCHIVE_DIR / "index.json"
    if index_path.exists():
        try:
            idx = json.loads(index_path.read_text(encoding="utf-8"))
            fname = idx.get("latest")
            if fname and (BRIEF_ARCHIVE_DIR / fname).exists():
                rec = json.loads((BRIEF_ARCHIVE_DIR / fname).read_text(encoding="utf-8"))
                ref = rec.get("message_id") or fname
                return str(ref), format_brief_record(rec)
        except Exception:
            pass

    # Fallback: read latest bot interactive card directly from Feishu chat history
    try:
        res = call_lark(
            [
                "im", "+chat-messages-list",
                "--as", "bot",
                "--chat-id", chat_id,
                "--page-size", "12",
                "--order", "desc",
                "--json",
            ]
        )
        msgs = (res.get("data", res) or {}).get("messages") or []
        for m in msgs:
            sender = m.get("sender") or {}
            if sender.get("sender_type") == "app" and m.get("msg_type") == "interactive":
                mid = str(m.get("message_id") or "")
                content = str(m.get("content") or "").strip()
                if content:
                    return mid, content[:6000]
    except Exception:
        pass
    return None


def format_brief_record(rec: Dict[str, Any]) -> str:
    payload = rec.get("payload") or {}
    lines = [f"标题：{rec.get('title') or payload.get('title', 'AI 早读')}（日期：{rec.get('date', '')}）"]
    overview = payload.get("overview") or []
    if overview:
        lines.append("【主线概览】")
        for o in overview:
            if isinstance(o, dict):
                lines.append(f"- [{o.get('tag', '')}] {o.get('text', '')}")
            else:
                lines.append(f"- {o}")
    cats = payload.get("categories") or {}
    for cat_name, items in cats.items():
        if not items:
            continue
        lines.append(f"【{cat_name}】")
        for it in items:
            title = it.get("title", "")
            summary = it.get("summary", "")
            facts = it.get("facts") or []
            links = it.get("links") or []
            url = links[0].get("url", "") if links else it.get("url", "")
            lines.append(f"- {title}：{summary} {f'({url})' if url else ''}")
            if isinstance(facts, list):
                for f in facts[:3]:
                    lines.append(f"  · {f}")
    quick = payload.get("quick_signals") or []
    if quick:
        lines.append("【一句话速览】")
        for q in quick:
            lines.append(f"- [{q.get('status', '')}] {q.get('subject', '')}：{q.get('text', '')} {q.get('url', '')}")
    if payload.get("coverage_note"):
        lines.append(f"【信源覆盖】{payload['coverage_note']}")
    return "\n".join(lines)[:6000]


def is_quota_error_text(text: str) -> bool:
    low = (text or "").lower()
    return any(p in low for p in QUOTA_ERROR_PATTERNS)


def parse_retry_cooldown_seconds(text: str) -> float:
    """Try to parse 'try again at ...' or fallback to default 30m cooldown."""
    # Example: "try again at Dec 19th, 2026 12:01 PM" -> cap at 6 hours so periodic re-checks still happen
    m = re.search(r"try again in\s+(\d+)\s*(minute|min|hour|hr|second|sec)", text, re.I)
    if m:
        val = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("h"):
            return min(val * 3600, 6 * 3600)
        if unit.startswith("m"):
            return min(val * 60, 6 * 3600)
        return max(60, val)
    return float(ASTRA_COOLDOWN_SECONDS)


def build_prompt_for_engine(
    *,
    engine: str,
    perm_mode: str,
    user_text: str,
    missed_turns: List[Dict[str, Any]],
    quoted_context: Optional[str],
    brief_context: Optional[str],
    is_new_engine_session: bool,
) -> str:
    sections: List[str] = []

    if is_new_engine_session or perm_mode == "readonly":
        perm_rule = (
            "当前为【安全只读模式】：允许联网检索和读取本地资料来回答问题，严禁修改/新建/删除本地文件，严禁执行有副作用的写操作命令。"
            if perm_mode == "readonly"
            else f"当前为【工作区读写模式】：可在 {WORKSPACE_DIR} 下读写与验证，改动前说明影响范围。"
        )
        sections.append(
            "[系统说明 · 飞书统一网关]\n"
            "你正在通过用户的个人飞书与他直接对话（手机阅读为主）。\n"
            f"- {perm_rule}\n"
            "- 回复请直接给结论和关键依据，结构清晰、克制简洁，适合手机端阅读；引用链接用标准 Markdown。\n"
            "- 区分已核实事实与未核实信息，不要编造链接或数据。"
        )

    if brief_context:
        sections.append(f"[背景上下文 · 飞书最新早读卡片]\n{brief_context}")

    if quoted_context:
        sections.append(f"[用户引用/回复的原消息]\n{quoted_context}")

    if missed_turns:
        lines = ["[同会话跨引擎同步上下文 · 此前你在本会话中错过的对话]"]
        for t in missed_turns:
            who = "用户" if t["role"] == "user" else f"助手({t['engine']})"
            snippet = t["content"].strip()
            if len(snippet) > 1200:
                snippet = snippet[:1200] + "…"
            lines.append(f"- {who}：{snippet}")
        sections.append("\n".join(lines))

    sections.append(f"[用户本轮提问]\n{user_text}")
    return "\n\n".join(sections)


def run_neon(
    prompt: str,
    *,
    conversation_id: Optional[str],
    perm_mode: str,
    logger: logging.Logger,
) -> Dict[str, Any]:
    t0 = time.time()
    cmd = [
        AGY_BIN,
        "--model", NEON_MODEL,
        "--mode", "auto",
        "--dangerously-skip-permissions",
        "--output-format", "json",
        "--print-timeout", f"{ENGINE_TIMEOUT_SECONDS - 20}s",
        "--add-dir", str(WORKSPACE_DIR),
    ]
    if perm_mode == "readonly":
        cmd.append("--sandbox")
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    cmd.extend(["-p", prompt])

    logger.info("Calling Neon (resume=%s, perm=%s)", conversation_id or "new", perm_mode)
    env = build_base_env(with_proxy=True)
    try:
        proc = subprocess.run(
            cmd,
            cwd=safe_subprocess_cwd(),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=ENGINE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "engine": "neon",
            "quota_error": False,
            "error": f"Neon 响应超时（>{ENGINE_TIMEOUT_SECONDS}s）",
            "duration": time.time() - t0,
        }

    elapsed = time.time() - t0
    raw_out = (proc.stdout or "").strip()
    raw_err = (proc.stderr or "").strip()

    parsed: Dict[str, Any] = {}
    if raw_out:
        # Handle any diagnostic prefix lines before final JSON object
        for candidate in [raw_out] + list(reversed(raw_out.splitlines())):
            candidate = candidate.strip()
            if candidate.startswith("{") and candidate.endswith("}"):
                try:
                    parsed = json.loads(candidate)
                    break
                except json.JSONDecodeError:
                    continue

    new_cid = parsed.get("conversation_id") or conversation_id
    resp_text = (parsed.get("response") or "").strip()
    if proc.returncode == 0 and resp_text:
        return {
            "ok": True,
            "engine": "neon",
            "text": resp_text,
            "conversation_id": new_cid,
            "duration": elapsed,
        }

    err_msg = parsed.get("error") or raw_err or raw_out or f"exit_code={proc.returncode}"
    return {
        "ok": False,
        "engine": "neon",
        "quota_error": is_quota_error_text(str(err_msg)),
        "conversation_id": new_cid,
        "error": str(err_msg)[:500],
        "duration": elapsed,
    }


def run_astra(
    prompt: str,
    *,
    thread_id: Optional[str],
    perm_mode: str,
    logger: logging.Logger,
) -> Dict[str, Any]:
    t0 = time.time()
    sandbox_val = "read-only" if perm_mode == "readonly" else "workspace-write"
    if thread_id:
        cmd = [
            CODEX_BIN, "exec", "resume",
            "--skip-git-repo-check",
            "--json",
            "-m", ASTRA_MODEL,
            "-c", f'sandbox_mode="{sandbox_val}"',
            thread_id,
            prompt,
        ]
    else:
        cmd = [
            CODEX_BIN, "exec",
            "-s", sandbox_val,
            "--skip-git-repo-check",
            "--json",
            "-m", ASTRA_MODEL,
            "-C", str(WORKSPACE_DIR),
            prompt,
        ]

    logger.info("Calling Astra (resume=%s, perm=%s)", thread_id or "new", perm_mode)
    env = build_base_env(with_proxy=False)
    try:
        proc = subprocess.run(
            cmd,
            cwd=safe_subprocess_cwd(),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=ENGINE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "engine": "astra",
            "quota_error": False,
            "error": f"Astra 响应超时（>{ENGINE_TIMEOUT_SECONDS}s）",
            "duration": time.time() - t0,
        }

    elapsed = time.time() - t0
    new_tid = thread_id
    final_messages: List[str] = []
    errors: List[str] = []

    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = ev.get("type")
        if etype == "thread.started" and ev.get("thread_id"):
            new_tid = str(ev["thread_id"])
        elif etype == "item.completed":
            item = ev.get("item") or {}
            if item.get("type") == "agent_message" and item.get("text"):
                final_messages.append(str(item["text"]))
            elif item.get("type") == "error" and item.get("severity") != "warning":
                errors.append(str(item.get("message") or ""))
        elif etype in ("error", "turn.failed"):
            msg = ev.get("message") or (ev.get("error") or {}).get("message") or json.dumps(ev, ensure_ascii=False)
            errors.append(str(msg))

    combined_err = "\n".join(e for e in errors if e) + ("\n" + proc.stderr.strip() if proc.stderr else "")
    combined_err = combined_err.strip()
    quota_hit = is_quota_error_text(combined_err)

    if proc.returncode == 0 and final_messages and not quota_hit:
        return {
            "ok": True,
            "engine": "astra",
            "text": final_messages[-1].strip(),
            "thread_id": new_tid,
            "duration": elapsed,
        }

    return {
        "ok": False,
        "engine": "astra",
        "quota_error": quota_hit,
        "thread_id": new_tid,
        "error": (combined_err or f"exit_code={proc.returncode}")[:500],
        "duration": elapsed,
    }


def parse_command(raw_text: str) -> Tuple[str, str]:
    """Return (action, payload_text)."""
    text = (raw_text or "").strip()
    # Strip leading @mention placeholders if any
    text = re.sub(r"^(?:@_user_\d+\s*)+", "", text).strip()
    if not text:
        return ("empty", "")

    low = text.lower()
    for cmd in ("/help", "/status", "/new"):
        if low == cmd or low.startswith(cmd + " "):
            return (cmd[1:], text[len(cmd):].strip())

    for cmd in ("/use", "/perm"):
        if low == cmd or low.startswith(cmd + " "):
            return (cmd[1:], text[len(cmd):].strip().lower())

    for prefix, action in (
        ("/neon", "neon"),
        ("@neon", "neon"),
        ("/astra", "astra"),
        ("@astra", "astra"),
        ("/codex", "astra"),
        ("@codex", "astra"),
        ("/both", "both"),
        ("@both", "both"),
    ):
        if low == prefix or low.startswith(prefix + " ") or low.startswith(prefix + "\n"):
            return (action, text[len(prefix):].strip())

    return ("default", text)


def format_help_text() -> str:
    return (
        "**飞书统一网关指令说明**\n\n"
        "• 直接发消息：按当前默认路由回复（同会话自动保持上下文，且自动关联最新早读卡片）\n"
        "• `/neon <问题>`：本轮指定 **Neon (Gemini 4 Neon)** 回答\n"
        "• `/astra <问题>`：本轮指定 **Astra (GPT-6.3 Astra)** 回答\n"
        "• `/both <问题>`：并行问 **Neon + Astra**，同屏对比两边回答\n"
        "• `/use auto | neon | astra`：切换默认路由（`auto` = 优先 Astra，限额自动无感切 Neon）\n"
        "• `/perm readonly | workspace`：切换权限档（默认 `readonly` 只读+联网，更安全）\n"
        "• `/new`：开启新会话（清空本窗口上下文）\n"
        "• `/status`：查看当前会话绑定状态与额度冷却信息"
    )


def format_status_text(state: GatewayState, session: Dict[str, Any]) -> str:
    cd_until = state.get_astra_cooldown_until()
    now = time.time()
    if cd_until > now:
        mins = int((cd_until - now) / 60) + 1
        cd_str = f"冷却中（剩余约 {mins} 分钟，auto 自动直走 Neon）"
    else:
        cd_str = "正常可用"
    turns_count = state.get_max_seq(session["session_key"])
    return (
        "**当前飞书会话状态**\n\n"
        f"• 会话标识：`{session['session_key']}`（累计 {turns_count} 条记录）\n"
        f"• 默认路由：`{session['engine_mode']}`\n"
        f"• 权限档位：`{session['perm_mode']}`\n"
        f"• Neon 会话：`{session.get('agy_conversation_id') or '尚未创建'}`\n"
        f"• Astra 会话：`{session.get('codex_thread_id') or '尚未创建'}`\n"
        f"• Astra 额度状态：{cd_str}\n"
        f"• 已关联早读：`{session.get('last_brief_ref') or '无'}`"
    )


def trim_feishu_markdown(text: str, max_chars: int = MAX_FEISHU_MD_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 60] + "\n\n*(回复较长已截断，可继续追问展开细节)*"


class UnifiedGateway:
    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self.meta = load_connection_meta()
        self.conn = init_db()
        self.state = GatewayState(self.conn)
        self._session_locks_guard = threading.Lock()
        self._session_locks: Dict[str, threading.Lock] = {}
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self._stop_event = threading.Event()
        self._consumer_proc: Optional[subprocess.Popen[str]] = None
        self._card_consumer_proc: Optional[subprocess.Popen[str]] = None

    def _get_session_lock(self, session_key: str) -> threading.Lock:
        with self._session_locks_guard:
            lock = self._session_locks.get(session_key)
            if lock is None:
                lock = threading.Lock()
                self._session_locks[session_key] = lock
            return lock

    def resolve_session_key(self, ev: Dict[str, Any]) -> Tuple[str, bool]:
        """Return (session_key, reply_in_thread)."""
        chat_id = str(ev.get("chat_id") or "")
        thread_id = str(ev.get("thread_id") or "").strip()
        if thread_id:
            return f"thread:{thread_id}", True
        seq = self.state.get_active_session_seq(chat_id)
        return f"p2p:{chat_id}:s{seq}", False

    def handle_event(self, ev: Dict[str, Any]) -> None:
        if ev.get("type") != "im.message.receive_v1":
            return
        if ev.get("sender_type") != "user":
            return

        sender_id = str(ev.get("sender_id") or "")
        if sender_id != self.meta["owner_open_id"]:
            self.logger.warning("Ignored message from unauthorized sender_id=%s", sender_id)
            return

        message_id = str(ev.get("message_id") or ev.get("id") or "").strip()
        chat_id = str(ev.get("chat_id") or "").strip()
        if not message_id or not chat_id:
            return

        if not self.state.mark_message_if_new(message_id, chat_id, sender_id):
            self.logger.info("Duplicate message ignored: %s", message_id)
            return

        self._executor.submit(self._process_message_safe, ev, message_id, chat_id)

    def _process_message_safe(self, ev: Dict[str, Any], message_id: str, chat_id: str) -> None:
        try:
            self._process_message(ev, message_id, chat_id)
            self.state.update_message_status(message_id, "done")
        except Exception as exc:
            self.logger.exception("Error processing message %s: %s", message_id, exc)
            self.state.update_message_status(message_id, "error")
            try:
                reply_markdown(
                    message_id,
                    f"⚠️ 网关处理这条消息时出错：`{str(exc)[:220]}`",
                    idempotency_key=f"err-{message_id[-24:]}",
                )
            except Exception:
                pass

    def _process_message(self, ev: Dict[str, Any], message_id: str, chat_id: str) -> None:
        raw_content = str(ev.get("content") or "").strip()
        action, payload = parse_command(raw_content)
        if action == "empty":
            return

        session_key, reply_in_thread = self.resolve_session_key(ev)
        lock = self._get_session_lock(session_key)
        with lock:
            session = self.state.get_or_create_session(session_key, chat_id)

            # Handle control commands immediately
            if action == "help":
                reply_markdown(message_id, format_help_text(), reply_in_thread=reply_in_thread)
                return

            if action == "status":
                reply_markdown(message_id, format_status_text(self.state, session), reply_in_thread=reply_in_thread)
                return

            if action == "new":
                if reply_in_thread:
                    reply_markdown(
                        message_id,
                        "当前在独立话题串内，直接回到主聊天窗口发 `/new` 即可开新会话。",
                        reply_in_thread=True,
                    )
                    return
                new_seq = self.state.bump_active_session_seq(chat_id)
                new_key = f"p2p:{chat_id}:s{new_seq}"
                self.state.get_or_create_session(new_key, chat_id)
                reply_markdown(
                    message_id,
                    f"✅ 已开启新会话 `s{new_seq}`（Neon 与 Astra 均将从全新上下文开始；继续自动关联最新早读卡片）。",
                )
                return

            if action == "use":
                if payload not in ("auto", "neon", "astra"):
                    reply_markdown(
                        message_id,
                        "用法：`/use auto`（优先 Astra，限额切 Neon）、`/use neon` 或 `/use astra`。",
                        reply_in_thread=reply_in_thread,
                    )
                    return
                self.state.update_session(session_key, engine_mode=payload)
                self.state.set_meta("global_engine_mode", payload)
                if payload in ("auto", "astra"):
                    self.state.clear_astra_cooldown()
                reply_markdown(
                    message_id,
                    f"✅ 默认路由已切换为 **`{payload}`**。",
                    reply_in_thread=reply_in_thread,
                )
                return

            if action == "perm":
                if payload not in ("readonly", "workspace"):
                    reply_markdown(
                        message_id,
                        "用法：`/perm readonly`（只读+联网，安全默认）或 `/perm workspace`（允许读写配置的工作区）。",
                        reply_in_thread=reply_in_thread,
                    )
                    return
                self.state.update_session(session_key, perm_mode=payload)
                self.state.set_meta("global_perm_mode", payload)
                label = "只读安全档（不改文件）" if payload == "readonly" else "工作区读写档（可读写配置的工作区）"
                reply_markdown(
                    message_id,
                    f"✅ 权限档位已切换为 **`{payload}`**（{label}）。",
                    reply_in_thread=reply_in_thread,
                )
                return

            if not payload:
                reply_markdown(
                    message_id,
                    f"请在 `/{action}` 后面加上你的问题，例如：`/{action} 这条新闻怎么看？`",
                    reply_in_thread=reply_in_thread,
                )
                return

            # Gather quoted message context + automatic latest daily brief context
            quoted_context: Optional[str] = None
            reply_to = str(ev.get("reply_to") or "").strip()
            if reply_to:
                archived = load_brief_for_message(reply_to)
                if archived:
                    quoted_context = archived[1]
                else:
                    quoted_context = fetch_message_text_by_id(reply_to)

            brief_context: Optional[str] = None
            new_brief_ref: Optional[str] = None
            latest_brief = load_latest_brief(chat_id)
            if latest_brief and latest_brief[0] != session.get("last_brief_ref"):
                new_brief_ref, brief_context = latest_brief

            # Determine target execution mode
            effective_mode = action if action in ("neon", "astra", "both") else session["engine_mode"]
            perm_mode = session["perm_mode"]

            # Give instant non-intrusive feedback via emoji reaction on user's message,
            # then send the final answer as a NEW reply message so Feishu triggers a real push notification.
            reaction_id = add_reaction(message_id, "OnIt")

            # Execute selected engine(s)
            try:
                if effective_mode == "both":
                    final_md = self._execute_both(
                        session, payload, perm_mode, quoted_context, brief_context, new_brief_ref, message_id
                    )
                elif effective_mode == "neon":
                    final_md = self._execute_single_neon(
                        session, payload, perm_mode, quoted_context, brief_context, new_brief_ref, message_id,
                        note="指定 Neon",
                    )
                elif effective_mode == "astra":
                    final_md = self._execute_single_astra(
                        session, payload, perm_mode, quoted_context, brief_context, new_brief_ref, message_id,
                        allow_failover=False,
                    )
                else:
                    # auto: Astra primary -> instant failover to Neon + cooldown
                    if self.state.get_astra_cooldown_until() > time.time():
                        final_md = self._execute_single_neon(
                            session, payload, perm_mode, quoted_context, brief_context, new_brief_ref, message_id,
                            note="Astra 冷却中，直走 Neon",
                        )
                    else:
                        final_md = self._execute_single_astra(
                            session, payload, perm_mode, quoted_context, brief_context, new_brief_ref, message_id,
                            allow_failover=True,
                        )
            finally:
                delete_reaction(message_id, reaction_id)

            final_md = trim_feishu_markdown(final_md)
            reply_markdown(
                message_id,
                final_md,
                reply_in_thread=reply_in_thread,
                idempotency_key=f"ans-{message_id[-24:]}",
            )

    def _footer(self, via: str, perm_mode: str, session_key: str, elapsed: float) -> str:
        perm_cn = "只读安全档" if perm_mode == "readonly" else "工作区读写档"
        short_sess = session_key.split(":")[-1]
        return f"\n\n---\n*{via} · {perm_cn} · 会话 {short_sess} · {elapsed:.0f}s ｜ `/neon` `/astra` `/both` `/new`*"

    def _execute_single_neon(
        self,
        session: Dict[str, Any],
        user_text: str,
        perm_mode: str,
        quoted_context: Optional[str],
        brief_context: Optional[str],
        new_brief_ref: Optional[str],
        message_id: str,
        note: str = "",
    ) -> str:
        skey = session["session_key"]
        missed = self.state.get_turns_after(skey, int(session.get("agy_synced_seq") or 0))
        prompt = build_prompt_for_engine(
            engine="neon",
            perm_mode=perm_mode,
            user_text=user_text,
            missed_turns=missed,
            quoted_context=quoted_context,
            brief_context=brief_context,
            is_new_engine_session=not bool(session.get("agy_conversation_id")),
        )
        res = run_neon(
            prompt,
            conversation_id=session.get("agy_conversation_id"),
            perm_mode=perm_mode,
            logger=self.logger,
        )
        if not res["ok"]:
            return f"⚠️ **Neon 执行失败**：`{res.get('error', 'unknown error')}`"

        self.state.append_turn(skey, "user", "user", user_text, feishu_msg_id=message_id)
        end_seq = self.state.append_turn(skey, "assistant", "neon", res["text"])
        updates: Dict[str, Any] = {
            "agy_conversation_id": res.get("conversation_id") or session.get("agy_conversation_id"),
            "agy_synced_seq": end_seq,
        }
        if new_brief_ref:
            updates["last_brief_ref"] = new_brief_ref
        self.state.update_session(skey, **updates)

        via = f"via Neon ({note})" if note else "via Neon"
        return res["text"] + self._footer(via, perm_mode, skey, res["duration"])

    def _execute_single_astra(
        self,
        session: Dict[str, Any],
        user_text: str,
        perm_mode: str,
        quoted_context: Optional[str],
        brief_context: Optional[str],
        new_brief_ref: Optional[str],
        message_id: str,
        *,
        allow_failover: bool,
    ) -> str:
        skey = session["session_key"]
        missed = self.state.get_turns_after(skey, int(session.get("codex_synced_seq") or 0))
        prompt = build_prompt_for_engine(
            engine="astra",
            perm_mode=perm_mode,
            user_text=user_text,
            missed_turns=missed,
            quoted_context=quoted_context,
            brief_context=brief_context,
            is_new_engine_session=not bool(session.get("codex_thread_id")),
        )
        res = run_astra(
            prompt,
            thread_id=session.get("codex_thread_id"),
            perm_mode=perm_mode,
            logger=self.logger,
        )
        if res["ok"]:
            self.state.clear_astra_cooldown()
            self.state.append_turn(skey, "user", "user", user_text, feishu_msg_id=message_id)
            end_seq = self.state.append_turn(skey, "assistant", "astra", res["text"])
            updates: Dict[str, Any] = {
                "codex_thread_id": res.get("thread_id") or session.get("codex_thread_id"),
                "codex_synced_seq": end_seq,
            }
            if new_brief_ref:
                updates["last_brief_ref"] = new_brief_ref
            self.state.update_session(skey, **updates)
            return res["text"] + self._footer("via Astra", perm_mode, skey, res["duration"])

        if res.get("quota_error"):
            cd_secs = parse_retry_cooldown_seconds(res.get("error", ""))
            self.state.set_astra_cooldown(cd_secs, res.get("error", "usage_limit_exceeded"))
            if allow_failover:
                self.logger.info("Astra hit quota limit; failing over to Neon for session %s", skey)
                return self._execute_single_neon(
                    session, user_text, perm_mode, quoted_context, brief_context, new_brief_ref, message_id,
                    note="Astra 限额已自动接管",
                )
            return (
                f"⚠️ **Astra 当前触发额度限制**：\n`{res.get('error', '')}`\n\n"
                "可以直接发 `/neon 你的问题` 或 `/use auto` 切到 Neon 继续聊。"
            )

        if allow_failover:
            self.logger.warning("Astra failed (%s); failing over to Neon", res.get("error"))
            return self._execute_single_neon(
                session, user_text, perm_mode, quoted_context, brief_context, new_brief_ref, message_id,
                note="Astra 异常已自动接管",
            )
        return f"⚠️ **Astra 执行失败**：`{res.get('error', 'unknown error')}`"

    def _execute_both(
        self,
        session: Dict[str, Any],
        user_text: str,
        perm_mode: str,
        quoted_context: Optional[str],
        brief_context: Optional[str],
        new_brief_ref: Optional[str],
        message_id: str,
    ) -> str:
        skey = session["session_key"]
        t0 = time.time()
        missed_neon = self.state.get_turns_after(skey, int(session.get("agy_synced_seq") or 0))
        missed_astra = self.state.get_turns_after(skey, int(session.get("codex_synced_seq") or 0))

        prompt_neon = build_prompt_for_engine(
            engine="neon",
            perm_mode=perm_mode,
            user_text=user_text,
            missed_turns=missed_neon,
            quoted_context=quoted_context,
            brief_context=brief_context,
            is_new_engine_session=not bool(session.get("agy_conversation_id")),
        )
        prompt_astra = build_prompt_for_engine(
            engine="astra",
            perm_mode=perm_mode,
            user_text=user_text,
            missed_turns=missed_astra,
            quoted_context=quoted_context,
            brief_context=brief_context,
            is_new_engine_session=not bool(session.get("codex_thread_id")),
        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_neon = pool.submit(
                run_neon,
                prompt_neon,
                conversation_id=session.get("agy_conversation_id"),
                perm_mode=perm_mode,
                logger=self.logger,
            )
            f_astra = pool.submit(
                run_astra,
                prompt_astra,
                thread_id=session.get("codex_thread_id"),
                perm_mode=perm_mode,
                logger=self.logger,
            )
            res_neon = f_neon.result()
            res_astra = f_astra.result()

        self.state.append_turn(skey, "user", "user", user_text, feishu_msg_id=message_id)
        updates: Dict[str, Any] = {}
        if new_brief_ref:
            updates["last_brief_ref"] = new_brief_ref

        if res_neon["ok"]:
            seq_n = self.state.append_turn(skey, "assistant", "neon", res_neon["text"])
            updates["agy_conversation_id"] = res_neon.get("conversation_id") or session.get("agy_conversation_id")
            updates["agy_synced_seq"] = seq_n
            neon_block = res_neon["text"]
        else:
            neon_block = f"⚠️ 调用失败：`{res_neon.get('error', 'unknown')}`"

        if res_astra["ok"]:
            self.state.clear_astra_cooldown()
            seq_a = self.state.append_turn(skey, "assistant", "astra", res_astra["text"])
            updates["codex_thread_id"] = res_astra.get("thread_id") or session.get("codex_thread_id")
            updates["codex_synced_seq"] = seq_a
            astra_block = res_astra["text"]
        else:
            if res_astra.get("quota_error"):
                self.state.set_astra_cooldown(
                    parse_retry_cooldown_seconds(res_astra.get("error", "")),
                    res_astra.get("error", "usage_limit_exceeded"),
                )
            astra_block = f"⚠️ 调用失败：`{res_astra.get('error', 'unknown')}`"

        self.state.update_session(skey, **updates)

        combined = (
            f"**🔵 Neon (Gemini 4 Neon · {res_neon['duration']:.0f}s)**\n\n"
            f"{neon_block}\n\n"
            "---\n\n"
            f"**🟢 Astra (GPT-6.3 Astra · {res_astra['duration']:.0f}s)**\n\n"
            f"{astra_block}"
        )
        return combined + self._footer("via Neon + Astra 并行", perm_mode, skey, time.time() - t0)

    def handle_card_action(self, ev: Dict[str, Any]) -> None:
        if ev.get("type") != "card.action.trigger":
            return
        operator_id = str(ev.get("operator_id") or "")
        if operator_id and operator_id != self.meta["owner_open_id"]:
            self.logger.warning("Ignored card action from unauthorized operator_id=%s", operator_id)
            return

        token = str(ev.get("token") or "").strip()
        raw_val = ev.get("action_value")
        val: Dict[str, Any] = {}
        if isinstance(raw_val, dict):
            val = raw_val
        elif isinstance(raw_val, str) and raw_val.strip():
            try:
                parsed = json.loads(raw_val)
                if isinstance(parsed, dict):
                    val = parsed
            except json.JSONDecodeError:
                pass

        if val.get("action") != "switch_brief_channel" or not token:
            return

        bundle_id = str(val.get("bundle_id") or "").strip()
        target_channel = str(val.get("channel") or "tech").strip()
        if not bundle_id or "/" in bundle_id or ".." in bundle_id:
            return

        bundle_path = BRIEF_ARCHIVE_DIR / f"{bundle_id}_bundle.json"
        if not bundle_path.exists():
            self.logger.warning("Bundle file not found for card switch: %s", bundle_path)
            return

        try:
            bundle_data = json.loads(bundle_path.read_text(encoding="utf-8"))
            channels_map = bundle_data.get("channels") or {}
            if target_channel not in channels_map:
                self.logger.warning("Target channel %s not in bundle %s", target_channel, bundle_id)
                return

            from pigeon_post import cards as brief_cards

            new_card = brief_cards.build_switchable_card(
                channels_map,
                active_channel=target_channel,
                bundle_id=bundle_id,
                filter_glossary=False,
            )
            update_body = json.dumps({"token": token, "card": new_card}, ensure_ascii=False)
            call_lark(
                ["api", "POST", "/open-apis/interactive/v1/card/update", "--as", "bot", "--data", "-"],
                stdin_text=update_body,
                timeout=15,
            )
            self.logger.info("Switched Feishu card bundle=%s to channel=%s", bundle_id, target_channel)
        except Exception as exc:
            self.logger.exception("Failed handling switch_brief_channel (%s -> %s): %s", bundle_id, target_channel, exc)

    def _run_card_action_loop(self) -> None:
        env = build_base_env(with_proxy=False)
        env["LARKSUITE_CLI_CONFIG_DIR"] = CLI_CONFIG_DIR
        while not self._stop_event.is_set():
            try:
                dry = call_lark(["event", "consume", "card.action.trigger", "--as", "bot", "--dry-run"], timeout=15)
                status = ((dry.get("data") or {}).get("decision") or {}).get("status")
                if status != "ready":
                    self.logger.info("card.action.trigger not enabled in console yet (%s); retrying in 60s", status)
                    self._stop_event.wait(60)
                    continue
            except Exception as exc:
                self.logger.warning("card.action.trigger preflight error: %s; retrying in 60s", exc)
                self._stop_event.wait(60)
                continue

            cmd = [LARK_CLI, "event", "consume", "card.action.trigger", "--as", "bot"]
            self.logger.info("Opening Feishu card.action.trigger stream via lark-cli...")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )
            self._card_consumer_proc = proc

            def _drain_err(p: subprocess.Popen[str]) -> None:
                assert p.stderr is not None
                for line in p.stderr:
                    s = line.strip()
                    if s:
                        self.logger.info("[lark-card-action] %s", s[:300])

            threading.Thread(target=_drain_err, args=(proc,), daemon=True).start()
            assert proc.stdout is not None
            for line in proc.stdout:
                if self._stop_event.is_set():
                    break
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    ev = json.loads(s)
                except json.JSONDecodeError:
                    continue
                self._executor.submit(self.handle_card_action, ev)

            rc = proc.wait()
            self._card_consumer_proc = None
            if self._stop_event.is_set():
                break
            self.logger.warning("card.action.trigger stream exited (rc=%s); reconnecting in 10s...", rc)
            self._stop_event.wait(10)

    def run_forever(self) -> None:
        self.logger.info(
            "Starting Local Feishu Unified Gateway (app=%s, owner=%s)",
            self.meta["app_id"],
            self.meta["owner_open_id"],
        )
        threading.Thread(target=self._run_card_action_loop, daemon=True).start()
        env = build_base_env(with_proxy=False)
        env["LARKSUITE_CLI_CONFIG_DIR"] = CLI_CONFIG_DIR
        backoff = 2

        while not self._stop_event.is_set():
            cmd = [LARK_CLI, "event", "consume", "im.message.receive_v1", "--as", "bot"]
            self.logger.info("Opening Feishu WebSocket event stream via lark-cli...")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )
            self._consumer_proc = proc
            start_ts = time.time()

            def _drain_stderr(p: subprocess.Popen[str]) -> None:
                assert p.stderr is not None
                for err_line in p.stderr:
                    s = err_line.strip()
                    if s:
                        self.logger.info("[lark-event] %s", s[:300])

            t_err = threading.Thread(target=_drain_stderr, args=(proc,), daemon=True)
            t_err.start()

            assert proc.stdout is not None
            for line in proc.stdout:
                if self._stop_event.is_set():
                    break
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    ev = json.loads(s)
                except json.JSONDecodeError:
                    continue
                self.handle_event(ev)

            rc = proc.wait()
            self._consumer_proc = None
            if self._stop_event.is_set():
                break
            uptime = time.time() - start_ts
            if uptime > 30:
                backoff = 2
            self.logger.warning("Event stream exited (rc=%s, uptime=%.1fs). Reconnecting in %ss...", rc, uptime, backoff)
            self._stop_event.wait(backoff)
            backoff = min(backoff * 2, 30)

    def stop(self) -> None:
        self._stop_event.set()
        for proc in (self._consumer_proc, self._card_consumer_proc):
            if proc and proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.terminate()
                except Exception:
                    pass
        self._executor.shutdown(wait=False)


def acquire_singleton_lock() -> Any:
    import fcntl

    GATEWAY_DIR.mkdir(parents=True, exist_ok=True)
    fp = open(LOCK_PATH, "w", encoding="utf-8")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Another feishu-gateway instance is already running.", file=sys.stderr)
        sys.exit(1)
    fp.write(f"{os.getpid()}\n")
    fp.flush()
    return fp


def cmd_status() -> int:
    conn = init_db()
    st = GatewayState(conn)
    rows = conn.execute("SELECT * FROM sessions ORDER BY updated_at DESC LIMIT 5").fetchall()
    out = {
        "db_path": str(DB_PATH),
        "global_engine_mode": st.get_meta("global_engine_mode") or DEFAULT_ENGINE_MODE,
        "global_perm_mode": st.get_meta("global_perm_mode") or DEFAULT_PERM_MODE,
        "astra_cooldown_until": st.get_astra_cooldown_until(),
        "recent_sessions": [dict(r) for r in rows],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_selftest(logger: logging.Logger) -> int:
    """Offline + live preflight self-test without sending messages to Feishu."""
    meta = load_connection_meta()
    conn = init_db()
    st = GatewayState(conn)
    assert parse_command("/neon hello") == ("neon", "hello")
    assert parse_command("/astra check code") == ("astra", "check code")
    assert parse_command("/both compare") == ("both", "compare")
    assert parse_command("/use auto") == ("use", "auto")
    assert parse_command("/perm readonly") == ("perm", "readonly")
    assert parse_command("github有新项目吗") == ("default", "github有新项目吗")
    # Test cross-engine ledger logic on temporary session key
    test_key = "_selftest_ephemeral"
    sess = st.get_or_create_session(test_key, meta["primary_chat_id"])
    s1 = st.append_turn(test_key, "user", "user", "q1")
    s2 = st.append_turn(test_key, "assistant", "astra", "a1")
    missed_for_neon = st.get_turns_after(test_key, int(sess["agy_synced_seq"]))
    assert len(missed_for_neon) >= 2 and missed_for_neon[-1]["seq"] == s2
    conn.execute("DELETE FROM turns WHERE session_key=?", (test_key,))
    conn.execute("DELETE FROM sessions WHERE session_key=?", (test_key,))
    conn.commit()
    # Verify lark-cli event dry-run readiness
    dry = call_lark(["event", "consume", "im.message.receive_v1", "--as", "bot", "--dry-run"])
    decision = (dry.get("data") or {}).get("decision") or {}
    assert decision.get("status") == "ready", f"lark event not ready: {dry}"
    # Verify latest brief readback works
    latest = load_latest_brief(meta["primary_chat_id"])
    print(
        json.dumps(
            {
                "selftest": "ok",
                "app_id": meta["app_id"],
                "event_status": decision.get("status"),
                "latest_brief_detected": bool(latest),
                "latest_brief_ref": latest[0] if latest else None,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Feishu Unified Gateway (Neon + Astra)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="Run the unified gateway daemon")
    sub.add_parser("status", help="Print gateway state summary")
    sub.add_parser("selftest", help="Run preflight and routing self-tests")
    args = parser.parse_args()

    logger = setup_logging()
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "selftest":
        return cmd_selftest(logger)

    lock_fp = acquire_singleton_lock()
    gw = UnifiedGateway(logger)

    def _on_sig(signum: int, _frame: Any) -> None:
        logger.info("Received signal %s, shutting down...", signum)
        gw.stop()

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)
    try:
        gw.run_forever()
    finally:
        lock_fp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
