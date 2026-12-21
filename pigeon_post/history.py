from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

try:
    from . import config, glossary
except ImportError:
    import config
    import glossary

DB = config.get_history_db()

VALID_MODES = ("daily", "evening", "weekly", "finance", "geopolitics")

# Tech daily/evening share one history stream; weekly synthesizes across
# the past 7 days of daily briefs so it only deduplicates against prior weekly runs.
# Finance and geopolitics maintain independent history slots.
MODE_HISTORY_GROUPS: dict[str, tuple[str, ...]] = {
    "daily": ("daily", "evening"),
    "evening": ("daily", "evening"),
    "weekly": ("weekly",),
    "finance": ("finance",),
    "geopolitics": ("geopolitics",),
}

_ATTRIBUTION_PREFIX_RE = re.compile(r"^据[^，,：:\s]{1,14}[，,：:]\s*")

_DANGLING_SUBJECT_RE = re.compile(
    r"^(?:"
    r"年会报告|年会称|年会显示|年会发布|年会披露|"
    r"大会报告|大会称|大会显示|大会发布|大会披露|"
    r"峰会报告|峰会称|峰会显示|峰会发布|"
    r"论坛报告|论坛称|论坛显示|论坛发布|"
    r"报告称|报告显示|报告指出|报告披露|"
    r"研究称|研究显示|调查称|调查显示|"
    r"新规要求|新规称|新规明确|新规规定|通知要求|意见要求|"
    r"基金出资|基金宣布|基金投资|基金披露|"
    r"协会称|协会报告|官方称|部门称|机构称|业内称|业内人士称|"
    r"该公司|该机构|该基金|该报告|该大会|该年会|该峰会|该论坛"
    r")"
)

_FUND_ENTITY_HINT_RE = re.compile(
    r"(?:[\u4e00-\u9fffA-Za-z0-9]{2,}(?:基金|资本|创投|母基金|引导基金|产业基金|投资中心|合伙企业))"
)

VAGUE_OVERVIEW_TAGS: frozenset[str] = frozenset(
    {
        "成本", "视频", "趋势", "动态", "热点", "进展", "变化", "焦点",
        "要闻", "聚焦", "观察", "综述", "更新", "速览", "行业", "技术",
        "市场", "资讯", "亮点", "其他", "生态", "工具", "应用", "模型",
        "算力", "硬件", "资本", "产品", "开源", "数据", "政策", "监管",
    }
)


def connect() -> sqlite3.Connection:
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=120)
    db.execute(
        """CREATE TABLE IF NOT EXISTS runs(
        day TEXT, mode TEXT, status TEXT, events TEXT, PRIMARY KEY(day,mode))"""
    )
    glossary.init_table(db)
    return db


def record(db: sqlite3.Connection, day: str, mode: str, status: str, events: list[dict[str, Any]]) -> None:
    db.execute(
        "INSERT INTO runs VALUES (?,?,?,?)",
        (day, mode, status, json.dumps(events, ensure_ascii=False)),
    )


def recent(
    db: sqlite3.Connection,
    day: str,
    mode: str | None = None,
) -> list[dict[str, Any]]:
    start = (date.fromisoformat(day) - timedelta(days=29)).isoformat()
    if mode is not None and mode in MODE_HISTORY_GROUPS:
        modes = MODE_HISTORY_GROUPS[mode]
        placeholders = ",".join("?" for _ in modes)
        rows = db.execute(
            f"SELECT day,mode,events FROM runs WHERE day BETWEEN ? AND ? "
            f"AND status='sent' AND mode IN ({placeholders}) ORDER BY day DESC",
            (start, day, *modes),
        )
    else:
        rows = db.execute(
            "SELECT day,mode,events FROM runs WHERE day BETWEEN ? AND ? "
            "AND status='sent' ORDER BY day DESC",
            (start, day),
        )
    return [dict(item, day=d, mode=m) for d, m, data in rows for item in json.loads(data)]


def canonical(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("需要原文网址")
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query)
        if not k.lower().startswith("utm_")
        and k.lower() not in {"gclid", "fbclid", "mc_cid", "mc_eid"}
    )
    return (
        parts.netloc.lower().removeprefix("www.")
        + parts.path.rstrip("/")
        + ("?" + urlencode(query) if query else "")
    )


def _check_dangling_text(text: str, location: str, *, subject: str = "") -> list[str]:
    warnings: list[str] = []
    cleaned = " ".join(str(text or "").split()).strip()
    if not cleaned:
        return warnings

    body = _ATTRIBUTION_PREFIX_RE.sub("", cleaned).strip()
    match = _DANGLING_SUBJECT_RE.match(body)
    if match:
        token = match.group(0)
        warnings.append(
            f"主体残缺（{location}）：「{token}」缺少具体机构/会议/基金专名，请补全完整名称"
            f"（如写成「中国游戏产业年会报告称…」而非「年会报告称…」）"
        )

    clean_subj = " ".join(str(subject or "").split()).strip()
    if clean_subj in {"基金出资", "基金投资", "产业基金"} or (
        "出资" in body and "基金" in clean_subj
    ):
        if not _FUND_ENTITY_HINT_RE.search(body):
            warnings.append(
                f"主体残缺（{location}）：主题为「{clean_subj}」但正文未写明具体基金或受资对象全称"
            )
    return warnings


def lint_payload(payload: dict[str, Any]) -> list[str]:
    """Lint payload for editorial integrity issues:
      1. Dangling / unqualified generic subjects in `quick_signals[*].text` and deep `lead`/`summary`.
      2. Vague 2-character abstract tags in `overview`.
    Returns a list of human-readable warning/error strings (empty if clean).
    """
    issues: list[str] = []
    if not isinstance(payload, dict):
        return ["payload 必须是 JSON 对象"]

    # 1. Check deep items lead / summary
    categories = payload.get("categories") or {}
    if isinstance(categories, dict):
        for cat_key, items in categories.items():
            if not isinstance(items, list):
                continue
            for idx, item in enumerate(items, 1):
                if not isinstance(item, dict):
                    continue
                loc = f"{cat_key}[{idx}]({item.get('event') or item.get('title') or idx})"
                lead_text = item.get("lead") or item.get("summary") or ""
                issues.extend(_check_dangling_text(lead_text, loc))

    # 2. Check quick_signals text & subject completeness
    quick_signals = payload.get("quick_signals") or []
    if isinstance(quick_signals, list):
        for idx, q in enumerate(quick_signals, 1):
            if not isinstance(q, dict):
                continue
            loc = f"quick_signals[{idx}]({q.get('event') or q.get('subject') or idx})"
            issues.extend(
                _check_dangling_text(q.get("text", ""), loc, subject=q.get("subject", ""))
            )

    # 2b. Check weekly v2 threads & discoveries
    for group_key in ("threads", "discoveries", "picks"):
        entries = payload.get(group_key) or []
        if isinstance(entries, list):
            for idx, item in enumerate(entries, 1):
                if not isinstance(item, dict):
                    continue
                loc = f"{group_key}[{idx}]({item.get('id') or item.get('event') or item.get('title') or item.get('name') or idx})"
                lead_text = item.get("lead") or item.get("summary") or ""
                issues.extend(_check_dangling_text(lead_text, loc))

    # 3. Check vague abstract tags in overview
    overview = payload.get("overview") or []
    if isinstance(overview, list):
        for idx, entry in enumerate(overview, 1):
            if isinstance(entry, dict):
                tag = " ".join(str(entry.get("tag", "")).split()).strip()
                if tag and (tag in VAGUE_OVERVIEW_TAGS or len(tag) <= 2):
                    issues.append(
                        f"overview[{idx}] 包含模糊空泛短标签「{tag}」："
                        f"建议直接省略 overview，或改用纯文本 editor_note 一句话定调"
                    )

    return issues


def _extract_item_urls(item: dict[str, Any]) -> list[str]:
    raw_links: list[dict[str, Any]] = []
    for field in ("links", "sources"):
        val = item.get(field)
        if isinstance(val, list):
            raw_links.extend(x for x in val if isinstance(x, dict) and x.get("url"))
    if item.get("url"):
        raw_links.append({"url": item["url"]})
    if not raw_links:
        raise ValueError("需要原文网址")
    return sorted({canonical(link["url"]) for link in raw_links})


def validate(
    payload: dict[str, Any],
    mode: str,
    previous: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    old = {e["event"] for e in previous}
    seen_urls = {u for e in previous for u in e["urls"]}
    batch: dict[str, dict[str, Any]] = {}

    if mode == "weekly" and (
        payload.get("threads")
        or payload.get("discoveries")
        or payload.get("schema_version") == 2
    ):
        threads = payload.get("threads") or []
        discoveries = list(payload.get("discoveries") or []) + list(payload.get("picks") or [])
        if not threads and not discoveries:
            raise ValueError("周报至少需要 1 条主线（threads）或 1 个发现项目（discoveries）")

        for item in threads:
            key = (item.get("id") or item.get("event") or "").strip().casefold()
            summary = (item.get("lead") or item.get("summary") or item.get("title") or "").strip()
            story = (item.get("story") or "").strip()
            assessment = (item.get("assessment") or item.get("so_what") or item.get("take") or "").strip()
            counterpoint = (item.get("counterpoint") or item.get("risk") or "").strip()
            urls = _extract_item_urls(item)
            if not re.fullmatch(r"[\w.-]{3,120}", key) or not summary:
                raise ValueError("周报主线缺少稳定 id/event 或摘要")
            if len(story) < 60 or not assessment or not counterpoint:
                raise ValueError(
                    f"周报主线 {key} 必须包含不少于60字的正文叙事（story）、重要性判断（assessment）及反例边界（counterpoint）"
                )
            if any(not str(lk.get("url", "")).strip().startswith("https://") for field in ("sources", "links") for lk in (item.get(field) or []) if isinstance(lk, dict)):
                raise ValueError(f"周报主线 {key} 资料链接必须使用 HTTPS")
            if not (2 <= len(urls) <= 4):
                raise ValueError(f"周报主线 {key} 必须附带 2–4 条独立 HTTPS 原件来源（当前 {len(urls)} 条）")
            if key in batch:
                raise ValueError(f"同卡主线重复，请合并 {key}")
            delta = item.get("delta", "").strip()
            # Prevent ID-renaming bypass: if >=2 URLs (or all URLs when len==1) overlap a prior weekly thread
            url_set = set(urls)
            prior_url_overlap = any(
                len(url_set.intersection(e.get("urls") or [])) >= min(2, len(url_set))
                for e in previous
                if e.get("urls")
            )
            if key in old or prior_url_overlap:
                if not (len(delta) >= 4 and delta in summary and url_set - seen_urls):
                    raise ValueError(f"{key} 往期周报已覆盖，需写明 delta 并提供新证据，或更换主线")
            if any(summary == e["summary"] for e in previous):
                raise ValueError(f"重复摘要 {key}")
            batch[key] = dict(event=key, summary=summary, urls=urls)

        for item in discoveries:
            key = (item.get("event") or item.get("id") or "").strip().casefold()
            summary = (item.get("summary") or item.get("lead") or item.get("title") or "").strip()
            urls = _extract_item_urls(item)
            if not re.fullmatch(r"[\w.-]{3,120}", key) or not summary:
                raise ValueError("周报发现项目缺少稳定 event 或摘要")
            if key in batch or any(set(urls).intersection(e["urls"]) for k, e in batch.items() if k not in {
                (t.get("id") or t.get("event") or "").strip().casefold() for t in threads
            }):
                raise ValueError(f"同卡发现项目重复，请合并 {key}")
            delta = item.get("delta", "").strip()
            if key in old or seen_urls.intersection(urls):
                if not (len(delta) >= 4 and delta in summary and set(urls) - seen_urls):
                    raise ValueError(f"{key} 往期周报已推荐，需写明 delta 并提供新证据，或移除")
            if any(summary == e["summary"] for e in previous):
                raise ValueError(f"重复摘要 {key}")
            batch[key] = dict(event=key, summary=summary, urls=urls)
        return list(batch.values())

    items = [i for group in payload.get("categories", {}).values() for i in group]
    if mode == "evening" and (not 1 <= len(items) <= 3 or payload.get("quick_signals")):
        raise ValueError("晚间仅限 1–3 条深读，无增量用 --quiet")
    items.extend(payload.get("quick_signals", []))
    items.extend(payload.get("picks", []))
    for item in items:
        key = item.get("event", "").strip().casefold()
        summary = (item.get("summary") or item.get("lead") or item.get("text") or "").strip()
        urls = _extract_item_urls(item)
        if not re.fullmatch(r"[\w.-]{3,120}", key) or not summary:
            raise ValueError("缺少稳定 event 或摘要")
        if key in batch or any(set(urls).intersection(e["urls"]) for e in batch.values()):
            raise ValueError(f"同卡重复，请合并 {key}")
        delta = item.get("delta", "").strip()
        if key in old or seen_urls.intersection(urls):
            if not (len(delta) >= 4 and delta in summary and set(urls) - seen_urls):
                raise ValueError(f"{key} 已报道，需要在摘要中写明 delta 并提供新证据，或移除")
        if any(summary == e["summary"] for e in previous):
            raise ValueError(f"重复摘要 {key}")
        batch[key] = dict(event=key, summary=summary, urls=urls)
    return list(batch.values())
