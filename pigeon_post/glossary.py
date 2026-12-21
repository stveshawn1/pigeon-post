from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

try:
    from . import config
except ImportError:
    import config

DEFAULT_DB = config.get_history_db()
DEFAULT_BRIEFS_DIR = config.get_brief_archive_dir()

# Well-known tech/finance/geopolitical giants, flagship brands, and basic concepts
# that must never be explained in the daily glossary drawer.
_RAW_COMMONSENSE_TERMS: tuple[str, ...] = (
    # Global & Chinese tech giants
    "OpenAI", "Anthropic", "Google", "谷歌", "Alphabet", "DeepMind",
    "Meta", "Facebook", "Apple", "苹果", "Microsoft", "微软",
    "Nvidia", "英伟达", "Tesla", "特斯拉", "Amazon", "亚马逊", "AWS",
    "ByteDance", "字节跳动", "字节", "Tencent", "腾讯",
    "Alibaba", "阿里", "阿里巴巴", "Huawei", "华为",
    "Baidu", "百度", "JD", "京东", "Meituan", "美团", "Xiaomi", "小米",
    "BYD", "比亚迪", "Intel", "英特尔", "AMD", "Qualcomm", "高通",
    "TSMC", "台积电", "Samsung", "三星", "Sony", "索尼", "Oracle", "甲骨文",
    "IBM", "Cisco", "思科", "SoftBank", "软银",
    # Flagship AI brands / products / platforms
    "DeepSeek", "Mistral", "ChatGPT", "Claude", "Gemini", "Copilot",
    "GitHub", "YouTube", "TikTok", "抖音", "微信", "WeChat", "X", "Twitter",
    "Reddit", "LinkedIn", "Instagram", "WhatsApp", "Telegram",
    # Everyday tech / AI / software abbreviations & basic nouns
    "AI", "人工智能", "LLM", "大语言模型", "大模型", "机器学习", "深度学习",
    "GPU", "CPU", "NPU", "TPU", "API", "SDK", "CLI", "UI", "UX", "OS",
    "App", "iOS", "Android", "Windows", "Linux", "macOS",
    "SaaS", "PaaS", "IaaS", "Cloud", "云计算",
    "Token", "Tokens", "词元",
    "IPO", "CEO", "CFO", "CTO", "COO", "VC", "PE", "M&A",
    "HTML", "CSS", "HTTP", "HTTPS", "URL", "JSON", "SQL", "Python", "JavaScript",
    "芯片", "半导体", "开源", "算法", "算力", "数据中心",
    # Macro, finance, currencies, major indices & central banks
    "Fed", "Federal Reserve", "美联储", "央行", "人民银行", "中国人民银行", "PBOC",
    "ECB", "欧洲央行", "BOJ", "日本央行", "BOE", "英国央行",
    "GDP", "CPI", "PPI", "PMI", "ETF", "REITs",
    "人民币", "美元", "欧元", "日元", "英镑", "港币", "USD", "RMB", "CNY", "EUR", "JPY",
    "纳斯达克", "Nasdaq", "标普500", "S&P 500", "道琼斯", "Dow Jones", "恒生指数", "沪深300", "A股", "美股", "港股",
    "华尔街", "Wall Street", "高盛", "摩根大通", "摩根士丹利", "贝莱德", "巴菲特",
    "通胀", "通货膨胀", "利率", "降息", "加息", "汇率", "国债", "美债", "关税", "制裁",
    # Major governments, international organizations & regulators
    "欧盟", "EU", "联合国", "UN", "WTO", "世贸组织", "NATO", "北约",
    "IMF", "国际货币基金组织", "世界银行", "World Bank", "WHO", "世卫组织",
    "G7", "G20", "OPEC", "欧佩克", "BRICS", "金砖国家",
    "NASA", "FDA", "SEC", "FTC", "FCC", "DOJ", "FBI", "CIA",
    "白宫", "国务院", "外交部", "财政部", "商务部", "证监会", "金融监管总局",
)

COMMONSENSE_TERMS: frozenset[str] = frozenset(
    " ".join(t.split()).strip().casefold() for t in _RAW_COMMONSENSE_TERMS if t.strip()
)

# Known model/product family prefixes whose newly released codenames/variants
# (e.g. "Gemini Helium", "GPT-Live-1.2", "Seedance 2.6") are self-referential headlines.
_FLAGSHIP_FAMILY_RE = re.compile(
    r"^(?:gemini|gpt|claude|llama|qwen|deepseek|seedance|sora|veo|grok|mistral|"
    r"kimi|doubao|chatglm|glm|kling|可灵|即梦|豆包|千问|混元|文心|星火)"
    r"(?:[\s\-_]+.+)$",
    re.IGNORECASE,
)

# Versioned product/model name such as "GPT-Live-1.2", "Seedance 2.6", "Acme-v3", "Claude 4.5"
_VERSIONED_NAME_RE = re.compile(
    r"(?:[\s\-_](?:v?\d+(?:\.\d+)+|v\d+(?:\.\d+)*|\d+(?:\.\d+)+)|\s\d+(?:\.\d+)*)$",
    re.IGNORECASE,
)


def normalize_term_key(term: str) -> str:
    return " ".join(str(term or "").split()).strip().casefold()


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", normalize_term_key(text))


def _canonical_url(url: str) -> str:
    u = _clean_text(url)
    if not u:
        return ""
    u = re.sub(r"^https?://(?:www\.)?", "", u, flags=re.IGNORECASE)
    u = u.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    return u.casefold()


def _contains_term(text: str, term: str) -> bool:
    clean_text = _clean_text(text)
    clean_term = _clean_text(term)
    if not clean_text or not clean_term:
        return False
    escaped = re.escape(clean_term)
    prefix = r"(?<![A-Za-z0-9_])" if clean_term[0].isascii() and (clean_term[0].isalnum() or clean_term[0] == "_") else ""
    suffix = r"(?![A-Za-z0-9_])" if clean_term[-1].isascii() and (clean_term[-1].isalnum() or clean_term[-1] == "_") else ""
    return re.search(f"{prefix}{escaped}{suffix}", clean_text, re.IGNORECASE) is not None


def init_table(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS glossary_seen (
            term_key TEXT PRIMARY KEY,
            term TEXT NOT NULL,
            full_name TEXT DEFAULT '',
            one_liner TEXT DEFAULT '',
            channel TEXT DEFAULT 'tech',
            first_seen_day TEXT NOT NULL,
            last_seen_day TEXT NOT NULL,
            times_seen INTEGER NOT NULL DEFAULT 1
        )
        """
    )


def is_commonsense(term: str, full_name: str = "") -> bool:
    key = normalize_term_key(term)
    if not key:
        return False
    if key in COMMONSENSE_TERMS:
        return True
    if full_name:
        fn_key = normalize_term_key(full_name)
        if fn_key in COMMONSENSE_TERMS:
            return True
        # Also handle "Token（词元）" or "High Bandwidth Memory (HBM)" -> check outer & parenthetical token
        outer = re.sub(r"[（(][^）)]*[）)]", "", full_name).strip()
        if outer and normalize_term_key(outer) in COMMONSENSE_TERMS:
            return True
    return False


def _iter_payload_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    categories = payload.get("categories")
    if isinstance(categories, dict):
        for group in categories.values():
            if isinstance(group, list):
                items.extend(it for it in group if isinstance(it, dict))
    for group_key in ("threads", "discoveries", "picks"):
        entries = payload.get(group_key)
        if isinstance(entries, list):
            items.extend(it for it in entries if isinstance(it, dict))
    return items


def _find_glossary_entry(term: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    target = normalize_term_key(term)
    for raw in payload.get("glossary") or []:
        if isinstance(raw, dict) and normalize_term_key(raw.get("term", "")) == target:
            return raw
    return None


def is_headline_self_subject(term: str, payload: dict[str, Any]) -> bool:
    """Return True if `term` is merely the newly released product/model/version name
    being announced in an article's own headline/lead rather than a reusable concept/entity.
    """
    clean_term = _clean_text(term)
    if not clean_term or not isinstance(payload, dict):
        return False

    term_slug = _slugify(clean_term)
    entry = _find_glossary_entry(clean_term, payload)
    entry_url = _canonical_url(entry.get("url", "")) if entry else ""
    entry_full = _clean_text(entry.get("full_name", "")) if entry else ""
    entry_one_liner = _clean_text(entry.get("one_liner", "")) if entry else ""

    is_versioned = bool(_VERSIONED_NAME_RE.search(clean_term))
    is_flagship_variant = bool(
        _FLAGSHIP_FAMILY_RE.match(clean_term)
        or (entry_full and _FLAGSHIP_FAMILY_RE.match(entry_full))
    )

    escaped_term = re.escape(clean_term)
    launch_after_re = re.compile(
        rf"(?:推出|发布|正式开源|公布)(?:了|新版|新模型|新产品|全新)?\s*{escaped_term}",
        re.IGNORECASE,
    )
    launch_before_re = re.compile(
        rf"{escaped_term}\s*(?:正式)?(?:发布|上线|推出|开源|亮相|登场)",
        re.IGNORECASE,
    )

    for item in _iter_payload_items(payload):
        title = _clean_text(item.get("title") or item.get("name") or "")
        lead = _clean_text(item.get("lead") or item.get("summary") or "")
        headline_text = f"{title} {lead}".strip()
        if not _contains_term(headline_text, clean_term):
            continue

        # Rule 1: Versioned release name or flagship family codename in the headline/lead
        if is_versioned or is_flagship_variant:
            return True

        # Rule 2: Explicit launch verb introducing this exact subject + same article URL or event slug
        event_slug = _slugify(item.get("event", ""))
        item_urls = []
        for lk in item.get("links") or []:
            if isinstance(lk, dict) and lk.get("url"):
                item_urls.append(_canonical_url(lk["url"]))
        if item.get("url"):
            item_urls.append(_canonical_url(item["url"]))
        same_article_url = bool(entry_url and entry_url in item_urls)
        in_event_slug = bool(len(term_slug) >= 4 and term_slug in event_slug)

        explicit_launch = bool(
            launch_after_re.search(headline_text) or launch_before_re.search(headline_text)
        )
        if explicit_launch and (same_article_url or in_event_slug):
            return True

        # Rule 3: Entry one_liner explicitly echoes "新发布/本次发布/刚推出" and points to same article
        if same_article_url and in_event_slug and re.search(
            r"(?:新发布|刚发布|新推出|本次发布|最新推出|新版)", entry_one_liner
        ):
            return True

    return False


def filter_glossary(
    db: sqlite3.Connection | None,
    payload: dict[str, Any],
    *,
    channel: str = "tech",
    ignore_seen: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter payload glossary entries.

    Returns (kept_entries, dropped_with_reason):
      1. Drops invalid entries (empty term or one_liner) and in-batch duplicates.
      2. Drops commonsense giants/models/basic terms.
      3. Drops headline self-subject newly launched product/version names.
      4. Drops terms already recorded in `glossary_seen` (unless ignore_seen=True or db is None).
    """
    raw_glossary = payload.get("glossary")
    if not isinstance(raw_glossary, list) or not raw_glossary:
        return [], []

    seen_keys: set[str] = set()
    if db is not None and not ignore_seen:
        init_table(db)
        rows = db.execute("SELECT term_key FROM glossary_seen").fetchall()
        seen_keys = {str(r[0]) for r in rows}

    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    batch_keys: set[str] = set()

    for raw in raw_glossary:
        if not isinstance(raw, dict):
            continue
        term = _clean_text(raw.get("term", ""))
        one_liner = _clean_text(raw.get("one_liner", ""))
        full_name = _clean_text(raw.get("full_name", ""))
        key = normalize_term_key(term)

        if not term or not one_liner:
            dropped.append({"term": term, "reason": "invalid"})
            continue
        if key in batch_keys:
            dropped.append({"term": term, "reason": "duplicate"})
            continue
        batch_keys.add(key)

        if is_commonsense(term, full_name):
            dropped.append({"term": term, "reason": "commonsense"})
            continue
        if is_headline_self_subject(term, payload):
            dropped.append({"term": term, "reason": "self_subject"})
            continue
        if not ignore_seen and key in seen_keys:
            dropped.append({"term": term, "reason": "seen_before"})
            continue

        kept.append(dict(raw))

    return kept, dropped


def strip_dropped_terms_from_payload(
    payload: dict[str, Any],
    kept_glossary: list[dict[str, Any]],
    dropped_glossary: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return a shallow-copied payload whose `glossary` is `kept_glossary` and whose
    item-level `terms` lists no longer reference dropped glossary terms.
    """
    dropped_keys = {
        normalize_term_key(d.get("term", ""))
        for d in dropped_glossary
        if d.get("term")
    }
    out = dict(payload)
    out["glossary"] = list(kept_glossary)
    if not dropped_keys:
        return out

    categories = payload.get("categories")
    if isinstance(categories, dict):
        new_cats: dict[str, Any] = {}
        for cat_key, items in categories.items():
            if not isinstance(items, list):
                new_cats[cat_key] = items
                continue
            new_items = []
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("terms"), list):
                    item_copy = dict(item)
                    item_copy["terms"] = [
                        t for t in item["terms"]
                        if normalize_term_key(str(t)) not in dropped_keys
                        and not is_commonsense(str(t))
                    ]
                    new_items.append(item_copy)
                else:
                    new_items.append(item)
            new_cats[cat_key] = new_items
        out["categories"] = new_cats

    for group_key in ("threads", "discoveries", "picks"):
        entries = payload.get(group_key)
        if isinstance(entries, list):
            new_entries = []
            for item in entries:
                if isinstance(item, dict) and isinstance(item.get("terms"), list):
                    item_copy = dict(item)
                    item_copy["terms"] = [
                        t for t in item["terms"]
                        if normalize_term_key(str(t)) not in dropped_keys
                        and not is_commonsense(str(t))
                    ]
                    new_entries.append(item_copy)
                else:
                    new_entries.append(item)
            out[group_key] = new_entries
    return out


def record_glossary(
    db: sqlite3.Connection,
    entries: list[dict[str, Any]],
    *,
    day: str,
    channel: str = "tech",
) -> int:
    """Persist explained glossary entries into `glossary_seen`."""
    init_table(db)
    count = 0
    clean_day = _clean_text(day) or "unknown"
    clean_channel = _clean_text(channel) or "tech"

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        term = _clean_text(entry.get("term", ""))
        one_liner = _clean_text(entry.get("one_liner", ""))
        full_name = _clean_text(entry.get("full_name", ""))
        key = normalize_term_key(term)
        if not key or not one_liner:
            continue
        db.execute(
            """
            INSERT INTO glossary_seen (
                term_key, term, full_name, one_liner, channel,
                first_seen_day, last_seen_day, times_seen
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(term_key) DO UPDATE SET
                term = excluded.term,
                full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE glossary_seen.full_name END,
                one_liner = CASE WHEN excluded.one_liner != '' THEN excluded.one_liner ELSE glossary_seen.one_liner END,
                channel = excluded.channel,
                first_seen_day = CASE WHEN excluded.first_seen_day < glossary_seen.first_seen_day THEN excluded.first_seen_day ELSE glossary_seen.first_seen_day END,
                last_seen_day = CASE WHEN excluded.last_seen_day > glossary_seen.last_seen_day THEN excluded.last_seen_day ELSE glossary_seen.last_seen_day END,
                times_seen = glossary_seen.times_seen + 1
            """,
            (key, term, full_name, one_liner, clean_channel, clean_day, clean_day),
        )
        count += 1
    return count


def seen_terms(
    db: sqlite3.Connection,
    limit: int = 200,
    *,
    channel: str | None = None,
) -> list[dict[str, Any]]:
    init_table(db)
    if channel:
        rows = db.execute(
            """
            SELECT term_key, term, full_name, one_liner, channel, first_seen_day, last_seen_day, times_seen
            FROM glossary_seen
            WHERE channel = ?
            ORDER BY last_seen_day DESC, term ASC
            LIMIT ?
            """,
            (_clean_text(channel), int(limit)),
        ).fetchall()
    else:
        rows = db.execute(
            """
            SELECT term_key, term, full_name, one_liner, channel, first_seen_day, last_seen_day, times_seen
            FROM glossary_seen
            ORDER BY last_seen_day DESC, term ASC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    cols = ("term_key", "term", "full_name", "one_liner", "channel", "first_seen_day", "last_seen_day", "times_seen")
    return [dict(zip(cols, r)) for r in rows]


def _infer_channel_from_record(raw: dict[str, Any], payload: dict[str, Any]) -> str:
    ch = _clean_text(payload.get("channel") or raw.get("channel") or "")
    if ch in ("tech", "finance", "geopolitics"):
        return ch
    mode = _clean_text(raw.get("mode") or "")
    if mode in ("finance", "geopolitics"):
        return mode
    return "tech"


def backfill_files(
    db: sqlite3.Connection,
    paths: list[Path],
) -> dict[str, Any]:
    """Backfill valid non-commonsense, non-self-subject glossary terms from archived brief JSONs.
    Idempotent: terms already present in `glossary_seen` are skipped cleanly.
    """
    init_table(db)
    added: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    scanned = 0

    for path in sorted(paths):
        if not path.is_file() or path.name == "index.json":
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            continue
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else raw
        day = _clean_text(payload.get("date") or raw.get("date") or "")
        if not day:
            m = re.match(r"(\d{4}-\d{2}-\d{2})", path.name)
            day = m.group(1) if m else "unknown"
        channel = _infer_channel_from_record(raw, payload)
        scanned += 1

        kept, dropped = filter_glossary(db, payload, channel=channel, ignore_seen=False)
        if kept:
            record_glossary(db, kept, day=day, channel=channel)
            for item in kept:
                added.append({"term": item["term"], "day": day, "channel": channel, "file": path.name})
        for item in dropped:
            skipped.append({"term": item.get("term", ""), "reason": item.get("reason", ""), "file": path.name})

    return {
        "ok": True,
        "files_scanned": scanned,
        "added_count": len(added),
        "added": added,
        "skipped_count": len(skipped),
        "skipped": skipped,
    }


def _connect(db_path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(db_path, timeout=120)
    init_table(db)
    return db


def main() -> None:
    parser = argparse.ArgumentParser(description="Persistent glossary registry & commonsense filter.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Path to reading.sqlite3")
    parser.add_argument("--list", action="store_true", help="List seen glossary terms")
    parser.add_argument("--limit", type=int, default=200, help="Max terms to return for --list")
    parser.add_argument("--channel", choices=("tech", "finance", "geopolitics"), help="Optional channel filter")
    parser.add_argument(
        "--backfill",
        nargs="*",
        metavar="JSON_PATH",
        help="Backfill glossary_seen from archived brief JSON files (defaults to PIGEON_POST_ARCHIVE_DIR/*.json)",
    )
    args = parser.parse_args()

    with _connect(args.db) as db:
        if args.backfill is not None:
            paths = (
                [Path(p) for p in args.backfill]
                if args.backfill
                else sorted(DEFAULT_BRIEFS_DIR.glob("*.json"))
            )
            res = backfill_files(db, paths)
            db.commit()
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return

        if args.list:
            items = seen_terms(db, limit=args.limit, channel=args.channel)
            print(json.dumps({"count": len(items), "terms": items}, ensure_ascii=False, indent=2))
            return

    parser.print_help()


if __name__ == "__main__":
    main()
