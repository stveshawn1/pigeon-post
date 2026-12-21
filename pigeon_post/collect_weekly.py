#!/usr/bin/env python3
"""Deterministic 7-day weekly dossier collector for pigeon-post.

Zero external dependencies (Python 3 stdlib only).
Strictly read-only access to local SQLite databases (reading.sqlite3, optional yarr)
and archived daily brief JSONs (`PIGEON_POST_ARCHIVE_DIR`, default `./data/briefs/`).

Aggregates:
  1. Past 7 days of archived daily/evening/finance/geopolitics briefs + reading.sqlite3 events,
     grouped by channel and date so the weekly editor can synthesize cross-day structural threads.
  2. Previous 4 weeks of weekly brief history (for weekly-only dedup & judgement continuity).
  3. Live 7-day high-traction product/open-source standout candidates from:
       - GitHub Trending Weekly (`since=weekly`, filtered by hard weekly star gate)
       - HN Algolia 7-day top stories (filtered by hard HN points gate)
       - YC Launches (past 7 days)
       - Local yarr 7-day high-signal feeds (Show HN / Launch HN / Product Hunt / a16z / YC)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from . import collect_candidates as cc, config, history, ranker
except ImportError:
    import collect_candidates as cc
    import config
    import history
    import ranker

BJ_TZ = timezone(timedelta(hours=8))
UTC = timezone.utc

DEFAULT_BRIEFS_DIR = config.get_brief_archive_dir()
DEFAULT_HISTORY_DB = history.DB
DEFAULT_YARR_DB = cc.DEFAULT_YARR_DB

# Hard traction gates for weekly standalone discoveries/picks so low-signal leftovers are never surfaced.
MIN_GH_WEEKLY_STARS = 500
MIN_GH_TOTAL_STARS = 1500
MIN_HN_WEEKLY_POINTS = 250


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split()).strip()


def _date_window(target_day: date, days: int = 7) -> list[str]:
    start = target_day - timedelta(days=days - 1)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(days)]


def _extract_item_urls(item: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for lk in item.get("links") or []:
        if isinstance(lk, dict) and lk.get("url"):
            urls.append(_clean(lk["url"]))
    if item.get("url"):
        urls.append(_clean(item["url"]))
    for src in item.get("sources") or []:
        if isinstance(src, dict) and src.get("url"):
            urls.append(_clean(src["url"]))
    # deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def collect_archived_briefs(
    briefs_dir: Path,
    target_day: date,
    days: int = 7,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Read past N days of archived brief JSONs grouped by channel (tech / finance / geopolitics)."""
    window_days = _date_window(target_day, days)
    by_channel: dict[str, list[dict[str, Any]]] = {
        "tech": [],
        "finance": [],
        "geopolitics": [],
    }
    coverage: dict[str, list[str]] = {
        "tech": [],
        "finance": [],
        "geopolitics": [],
    }
    mode_to_channel = {
        "daily": "tech",
        "evening": "tech",
        "finance": "finance",
        "geopolitics": "geopolitics",
    }
    seen_event_index: dict[str, dict[str, Any]] = {}

    if not briefs_dir.exists():
        if warnings is not None:
            warnings.append(f"Briefs archive directory not found: {briefs_dir}")
        return {"by_channel": by_channel, "coverage_days": coverage, "total_events": 0}

    def _upsert_event(ch_key: str, dedup_key: str, record: dict[str, Any]) -> None:
        existing = seen_event_index.get(dedup_key)
        if existing is None:
            record["updates"] = []
            seen_event_index[dedup_key] = record
            by_channel[ch_key].append(record)
            return
        # Merge subsequent updates/evening revisions instead of dropping them
        existing["updates"].append(
            {
                "date": record["date"],
                "mode": record["mode"],
                "tier": record["tier"],
                "lead": record["lead"],
                "so_what": record.get("so_what", ""),
                "urls": record.get("urls", []),
            }
        )
        existing["latest_date"] = record["date"]
        if record["tier"] == "deep" and existing["tier"] != "deep":
            existing["tier"] = "deep"
            existing["title"] = record["title"]
            existing["lead"] = record["lead"]
            existing["story_excerpt"] = record.get("story_excerpt", "")
            existing["so_what"] = record.get("so_what", "")
        elif record.get("so_what"):
            existing["so_what"] = record["so_what"]
        for u in record.get("urls") or []:
            if u not in existing["urls"]:
                existing["urls"].append(u)

    for day_str in window_days:
        for mode, ch in mode_to_channel.items():
            path = briefs_dir / f"{day_str}_{mode}.json"
            if not path.exists():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                if warnings is not None:
                    warnings.append(f"Failed reading {path.name}: {exc}")
                continue

            payload = raw.get("payload") if isinstance(raw, dict) and isinstance(raw.get("payload"), dict) else raw
            if not isinstance(payload, dict):
                continue

            if day_str not in coverage[ch]:
                coverage[ch].append(day_str)

            # Extract deep items
            categories = payload.get("categories") or {}
            if isinstance(categories, dict):
                for cat_key, items in categories.items():
                    if not isinstance(items, list):
                        continue
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        ev = _clean(item.get("event") or "")
                        title = _clean(item.get("title") or item.get("name") or "")
                        if not title:
                            continue
                        dedup_key = f"{ch}:{ev.casefold() or title.casefold()}"
                        lead = _clean(item.get("lead") or item.get("summary") or "")
                        story = _clean(item.get("story") or "")
                        so_what = _clean(item.get("so_what") or item.get("take") or item.get("analysis") or "")
                        _upsert_event(
                            ch,
                            dedup_key,
                            {
                                "date": day_str,
                                "latest_date": day_str,
                                "mode": mode,
                                "channel": ch,
                                "tier": "deep",
                                "category": cat_key,
                                "event": ev,
                                "title": title,
                                "highlight": _clean(item.get("highlight") or ""),
                                "lead": lead,
                                "story_excerpt": story[:420],
                                "so_what": so_what[:260],
                                "source": _clean(item.get("source") or ""),
                                "signal": _clean(item.get("signal") or ""),
                                "urls": _extract_item_urls(item),
                            },
                        )

            # Extract quick signals
            for q in payload.get("quick_signals") or []:
                if not isinstance(q, dict):
                    continue
                ev = _clean(q.get("event") or "")
                text = _clean(q.get("text") or "")
                if not text:
                    continue
                dedup_key = f"{ch}:{ev.casefold() or text[:40].casefold()}"
                _upsert_event(
                    ch,
                    dedup_key,
                    {
                        "date": day_str,
                        "latest_date": day_str,
                        "mode": mode,
                        "channel": ch,
                        "tier": "quick",
                        "category": "quick_signals",
                        "event": ev,
                        "title": _clean(q.get("subject") or text[:24]),
                        "highlight": _clean(q.get("status") or ""),
                        "lead": text,
                        "story_excerpt": "",
                        "so_what": "",
                        "source": _clean(q.get("status") or ""),
                        "signal": "",
                        "urls": _extract_item_urls(q),
                    },
                )

    total_events = sum(len(v) for v in by_channel.values())
    return {
        "by_channel": by_channel,
        "coverage_days": coverage,
        "total_events": total_events,
    }


def collect_db_fallback_events(
    db_path: Path,
    target_day: date,
    already_seen_events: set[str],
    days: int = 7,
    warnings: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read reading.sqlite3 (read-only) to backfill days without archived JSONs (e.g., 12-16)
    and return recent prior weekly runs (last 28 days, strictly excluding target_day) for continuity.
    """
    backfill: list[dict[str, Any]] = []
    prior_weeklies: list[dict[str, Any]] = []

    if not db_path.exists():
        return backfill, prior_weeklies

    start_str = (target_day - timedelta(days=days - 1)).isoformat()
    end_str = target_day.isoformat()
    weekly_start_str = (target_day - timedelta(days=28)).isoformat()
    prev_day_str = (target_day - timedelta(days=1)).isoformat()

    mode_to_channel = {
        "daily": "tech",
        "evening": "tech",
        "finance": "finance",
        "geopolitics": "geopolitics",
    }

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    except sqlite3.Error as exc:
        if warnings is not None:
            warnings.append(f"reading.sqlite3 read failed: {exc}")
        return backfill, prior_weeklies

    try:
        rows = conn.execute(
            "SELECT day, mode, events FROM runs WHERE day BETWEEN ? AND ? AND status='sent' ORDER BY day ASC",
            (start_str, end_str),
        ).fetchall()
        for day_str, mode, data in rows:
            if mode == "weekly":
                continue
            ch = mode_to_channel.get(mode, "tech")
            for item in json.loads(data or "[]"):
                ev = _clean(item.get("event") or "")
                dedup_key = f"{ch}:{ev.casefold()}"
                if ev and dedup_key in already_seen_events:
                    continue
                if ev:
                    already_seen_events.add(dedup_key)
                urls = [u if u.startswith("http") else f"https://{u}" for u in (item.get("urls") or [])]
                backfill.append(
                    {
                        "date": day_str,
                        "mode": mode,
                        "channel": ch,
                        "tier": "db_summary",
                        "category": "db_run",
                        "event": ev,
                        "title": ev,
                        "highlight": "",
                        "lead": _clean(item.get("summary") or ""),
                        "story_excerpt": "",
                        "so_what": "",
                        "source": "reading.sqlite3",
                        "signal": "",
                        "urls": urls,
                    }
                )

        w_rows = conn.execute(
            "SELECT day, events FROM runs WHERE day BETWEEN ? AND ? AND status='sent' AND mode='weekly' ORDER BY day DESC",
            (weekly_start_str, prev_day_str),
        ).fetchall()
        for day_str, data in w_rows:
            prior_weeklies.append(
                {
                    "date": day_str,
                    "events": json.loads(data or "[]"),
                }
            )
    except sqlite3.Error as exc:
        if warnings is not None:
            warnings.append(f"reading.sqlite3 query failed: {exc}")
    finally:
        conn.close()

    return backfill, prior_weeklies


def collect_hn_weekly_top(
    start_utc: datetime,
    end_utc: datetime,
    warnings: list[str],
    min_points: int = MIN_HN_WEEKLY_POINTS,
) -> list[dict[str, Any]]:
    """Fetch top Hacker News stories strictly inside [start_utc, end_utc] via HN Algolia API."""
    start_ts = int(start_utc.timestamp())
    end_ts = int(end_utc.timestamp())
    url = (
        f"https://hn.algolia.com/api/v1/search?tags=story"
        f"&numericFilters=created_at_i>={start_ts},created_at_i<={end_ts},points>={min_points}&hitsPerPage=50"
    )
    try:
        raw = cc.http_get(url, timeout=12.0, allow_proxy_fallback=True)
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        warnings.append(f"HN Algolia 7-day top fetch failed: {exc}")
        return []

    out: list[dict[str, Any]] = []
    for hit in data.get("hits") or []:
        title = _clean(hit.get("title") or "")
        oid = str(hit.get("objectID") or "").strip()
        if not title or not oid:
            continue
        item_url = _clean(hit.get("url") or f"https://news.ycombinator.com/item?id={oid}")
        pts = int(hit.get("points") or 0)
        cmts = int(hit.get("num_comments") or 0)
        created_at = _clean(hit.get("created_at") or "")
        out.append(
            {
                "title": title,
                "url": item_url,
                "hn_url": f"https://news.ycombinator.com/item?id={oid}",
                "hn_id": oid,
                "hn_points": pts,
                "hn_comments": cmts,
                "published_at": created_at,
                "source": "Hacker News (7d top)",
                "source_type": "hn_weekly",
                "is_show_hn": title.lower().startswith("show hn:") or title.lower().startswith("launch hn:"),
            }
        )
    out.sort(key=lambda x: (x["hn_points"], x["hn_comments"]), reverse=True)
    return out


def collect_standout_candidates(
    target_day: date,
    now_utc: datetime,
    warnings: list[str],
    *,
    days: int = 7,
    offline: bool = False,
) -> dict[str, Any]:
    """Gather high-traction weekly product & open-source candidates with strict window & traction gates."""
    target_start_bj = datetime(
        target_day.year, target_day.month, target_day.day, 0, 0, 0, tzinfo=BJ_TZ
    ) - timedelta(days=days - 1)
    target_end_bj = datetime(
        target_day.year, target_day.month, target_day.day, 23, 59, 59, tzinfo=BJ_TZ
    )
    window_start_utc = target_start_bj.astimezone(UTC)
    window_end_utc = min(now_utc, target_end_bj.astimezone(UTC))
    is_historical_run = now_utc > target_end_bj.astimezone(UTC)
    snapshot_mode = "realtime_leaderboard_post_window" if is_historical_run else "in_window_live"

    if offline:
        return {
            "snapshot_mode": "offline",
            "window_start_utc": window_start_utc.isoformat(),
            "window_end_utc": window_end_utc.isoformat(),
            "github_weekly": [],
            "hn_weekly_top": [],
            "yc_launches_7d": [],
            "product_standouts": [],
            "hn_discussions": [],
            "gated_standouts": [],
        }

    if is_historical_run:
        warnings.append(
            f"Historical target_day={target_day.isoformat()}: HN Algolia bounded to [{window_start_utc.isoformat()}, {window_end_utc.isoformat()}], "
            f"while GitHub Trending weekly leaderboard reflects live fetch time ({now_utc.isoformat()})."
        )

    gh_items: list[dict[str, Any]] = []
    hn_items: list[dict[str, Any]] = []
    yc_items: list[dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        f_gh = pool.submit(cc.collect_github_trending, "weekly", window_end_utc, warnings)
        f_hn = pool.submit(collect_hn_weekly_top, window_start_utc, window_end_utc, warnings, MIN_HN_WEEKLY_POINTS)
        f_yc = pool.submit(cc.collect_yc_launches, window_start_utc, window_end_utc, warnings)

        try:
            gh_items = f_gh.result()
        except Exception as exc:
            warnings.append(f"GitHub weekly trending failed: {exc}")
        try:
            hn_items = f_hn.result()
        except Exception as exc:
            warnings.append(f"HN 7-day top failed: {exc}")
        try:
            yc_items = f_yc.result()
        except Exception as exc:
            warnings.append(f"YC launches 7-day failed: {exc}")

    # Separate product/repo discovery candidates from general HN discussion topics
    product_standouts: list[dict[str, Any]] = []
    hn_discussions: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for g in gh_items:
        period_stars = int(g.get("gh_stars_period") or 0)
        total_stars = int(g.get("gh_stars_total") or 0)
        if period_stars < MIN_GH_WEEKLY_STARS and total_stars < MIN_GH_TOTAL_STARS:
            continue
        title_desc = f"{g.get('gh_repo', '')} {g.get('title', '')} {g.get('snippet', '')}"
        if ranker.NSFW_RE.search(title_desc):
            continue
        u = _clean(g.get("url") or "")
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        product_standouts.append(
            {
                "kind": "github_weekly",
                "name": _clean(g.get("gh_repo") or g.get("title") or ""),
                "title": _clean(g.get("title") or ""),
                "description": _clean(g.get("snippet") or ""),
                "url": u,
                "language": _clean(g.get("gh_language") or ""),
                "gh_stars_weekly": period_stars,
                "gh_stars_total": total_stars,
                "gh_trending_rank": int(g.get("gh_trending_rank") or 0),
                "snapshot_mode": snapshot_mode,
                "traction_label": f"GitHub 周榜 #{g.get('gh_trending_rank', '?')} · 本周 +{period_stars}★（总 {total_stars}★）",
                "traction_score": period_stars * 2 + total_stars // 20,
            }
        )

    for h in hn_items:
        if ranker.NSFW_RE.search(str(h.get("title") or "")):
            continue
        u = _clean(h.get("url") or "")
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        pts = int(h.get("hn_points") or 0)
        cmts = int(h.get("hn_comments") or 0)
        entry = {
            "kind": "hn_show" if h.get("is_show_hn") else "hn_top",
            "name": _clean(h.get("title") or ""),
            "title": _clean(h.get("title") or ""),
            "description": "",
            "url": u,
            "hn_url": _clean(h.get("hn_url") or ""),
            "hn_points": pts,
            "hn_comments": cmts,
            "published_at": _clean(h.get("published_at") or ""),
            "traction_label": f"HN 7日高热 · {pts}赞 / {cmts}评",
            "traction_score": pts * 3 + cmts * 2,
        }
        if h.get("is_show_hn"):
            product_standouts.append(entry)
        else:
            hn_discussions.append(entry)

    for y in yc_items[:15]:
        y_text = f"{y.get('yc_company', '')} {y.get('title', '')} {y.get('yc_tagline', '')}"
        if ranker.NSFW_RE.search(y_text):
            continue
        u = _clean(y.get("url") or "")
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        product_standouts.append(
            {
                "kind": "yc_launch",
                "name": _clean(y.get("yc_company") or y.get("title") or ""),
                "title": _clean(y.get("title") or ""),
                "description": _clean(y.get("yc_tagline") or y.get("snippet") or ""),
                "url": u,
                "yc_batch": _clean(y.get("yc_batch") or ""),
                "yc_industry": _clean(y.get("yc_industry") or ""),
                "published_at": _clean(y.get("published_at") or ""),
                "traction_label": f"YC Launches · {_clean(y.get('yc_batch') or 'Recent')}",
                "traction_score": 400,
            }
        )

    product_standouts.sort(key=lambda x: int(x.get("traction_score") or 0), reverse=True)
    hn_discussions.sort(key=lambda x: int(x.get("traction_score") or 0), reverse=True)
    gated = sorted(
        product_standouts + hn_discussions,
        key=lambda x: int(x.get("traction_score") or 0),
        reverse=True,
    )
    return {
        "snapshot_mode": snapshot_mode,
        "window_start_utc": window_start_utc.isoformat(),
        "window_end_utc": window_end_utc.isoformat(),
        "github_weekly": gh_items[:25],
        "hn_weekly_top": hn_items[:30],
        "yc_launches_7d": yc_items[:15],
        "product_standouts": product_standouts[:25],
        "hn_discussions": hn_discussions[:25],
        "gated_standouts": gated[:30],
    }


def build_weekly_dossier(
    target_day: date,
    *,
    days: int = 7,
    briefs_dir: Path = DEFAULT_BRIEFS_DIR,
    history_db: Path = DEFAULT_HISTORY_DB,
    offline: bool = False,
) -> dict[str, Any]:
    """Build the complete deterministic 7-day weekly dossier JSON."""
    t0 = time.monotonic()
    warnings: list[str] = []
    window_days = _date_window(target_day, days)
    now_utc = datetime.now(UTC)

    archived = collect_archived_briefs(briefs_dir, target_day, days=days, warnings=warnings)
    by_channel: dict[str, list[dict[str, Any]]] = archived["by_channel"]

    seen_event_keys: set[str] = set()
    for ch, items in by_channel.items():
        for it in items:
            ev = _clean(it.get("event") or "")
            if ev:
                seen_event_keys.add(f"{ch}:{ev.casefold()}")

    full_archive_days: dict[str, list[str]] = {
        ch: sorted(archived["coverage_days"][ch]) for ch in ("tech", "finance", "geopolitics")
    }
    db_backfill_days: dict[str, list[str]] = {"tech": [], "finance": [], "geopolitics": []}

    db_backfill, prior_weeklies = collect_db_fallback_events(
        history_db, target_day, seen_event_keys, days=days, warnings=warnings
    )
    for item in db_backfill:
        ch = item.get("channel", "tech")
        if ch in by_channel:
            by_channel[ch].append(item)
            if item["date"] not in archived["coverage_days"][ch]:
                archived["coverage_days"][ch].append(item["date"])
            if item["date"] not in full_archive_days[ch] and item["date"] not in db_backfill_days[ch]:
                db_backfill_days[ch].append(item["date"])

    for ch in by_channel:
        by_channel[ch].sort(key=lambda x: (x.get("date", ""), 0 if x.get("tier") == "deep" else 1))
        archived["coverage_days"][ch].sort()
        db_backfill_days[ch].sort()

    standouts = collect_standout_candidates(target_day, now_utc, warnings, days=days, offline=offline)

    # Identify coverage gaps honestly, distinguishing full archived JSONs vs DB summary backfill
    coverage_notes: list[str] = []
    for ch, label in (("tech", "科技/AI"), ("finance", "经济金融"), ("geopolitics", "国际政治")):
        full_d = full_archive_days[ch]
        db_d = db_backfill_days[ch]
        if not full_d and not db_d:
            coverage_notes.append(f"{label}近{days}天无归档日报")
        else:
            part = f"{label}完整归档 {len(full_d)}/{days} 天"
            if full_d:
                part += f"（{full_d[0]}–{full_d[-1]}）"
            if db_d:
                part += f"+摘要回填 {len(db_d)} 天（{','.join(db_d)}）"
            coverage_notes.append(part)

    elapsed = round(time.monotonic() - t0, 2)
    return {
        "mode": "weekly_dossier",
        "period": {
            "start": window_days[0],
            "end": window_days[-1],
            "days": days,
        },
        "meta": {
            "generated_at_utc": now_utc.isoformat(),
            "elapsed_seconds": elapsed,
            "offline": offline,
            "snapshot_mode": standouts.get("snapshot_mode", "offline"),
            "window_start_utc": standouts.get("window_start_utc", ""),
            "window_end_utc": standouts.get("window_end_utc", ""),
            "counts": {
                "tech_events": len(by_channel["tech"]),
                "finance_events": len(by_channel["finance"]),
                "geopolitics_events": len(by_channel["geopolitics"]),
                "prior_weekly_runs": len(prior_weeklies),
                "product_standouts": len(standouts.get("product_standouts") or []),
                "hn_discussions": len(standouts.get("hn_discussions") or []),
                "gated_standouts": len(standouts["gated_standouts"]),
            },
            "coverage_days": archived["coverage_days"],
            "full_archive_days": full_archive_days,
            "db_backfill_days": db_backfill_days,
            "coverage_summary": " · ".join(coverage_notes),
        },
        "warnings": warnings,
        "daily_archive": by_channel,
        "prior_weeklies": prior_weeklies,
        "product_standouts": standouts.get("product_standouts") or [],
        "hn_discussions": standouts.get("hn_discussions") or [],
        "standout_candidates": standouts["gated_standouts"],
        "raw_standouts_counts": {
            "github_weekly": len(standouts["github_weekly"]),
            "hn_weekly_top": len(standouts["hn_weekly_top"]),
            "yc_launches_7d": len(standouts["yc_launches_7d"]),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Aggregate past 7 days of 3-channel briefs + high-traction weekly standouts for weekly synthesis."
    )
    parser.add_argument(
        "--date",
        default=datetime.now(BJ_TZ).date().isoformat(),
        help="Target Sunday date YYYY-MM-DD (default: today Asia/Shanghai)",
    )
    parser.add_argument("--days", type=int, default=7, help="Lookback days (default: 7)")
    parser.add_argument("--briefs-dir", type=Path, default=DEFAULT_BRIEFS_DIR)
    parser.add_argument("--history-db", type=Path, default=DEFAULT_HISTORY_DB)
    parser.add_argument("--offline", action="store_true", help="Skip live network fetches (archive + DB only)")
    parser.add_argument("--output", help="Write JSON output to this file instead of stdout")
    args = parser.parse_args()

    target_day = date.fromisoformat(args.date)
    dossier = build_weekly_dossier(
        target_day,
        days=args.days,
        briefs_dir=args.briefs_dir,
        history_db=args.history_db,
        offline=args.offline,
    )
    text = json.dumps(dossier, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
