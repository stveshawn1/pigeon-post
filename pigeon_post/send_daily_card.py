from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from . import cards, config, feishu, glossary, history, render_html
except ImportError:
    import cards
    import config
    import feishu
    import glossary
    import history
    import render_html

# mode -> (title_prefix, idempotency_prefix, channel)
EDITIONS: dict[str, tuple[str, str, str]] = {
    "daily": ("AI 与创业早读", "ai-brief", "tech"),
    "finance": ("经济金融与投资早读", "fin-brief", "finance"),
    "geopolitics": ("国际政治与地缘早读", "geo-brief", "geopolitics"),
    "weekly": ("每周趋势与判断", "ai-weekly", "tech"),
    "evening": ("AI 与创业晚间增量", "ai-evening", "tech"),
}


def _matches_sent_title(mode: str, day: str, message: str) -> bool:
    prefixes = [EDITIONS[mode][0]]
    if mode == "weekly":
        prefixes.append("每周产品与生态观察")
    return any(f"{prefix}｜{day}" in message or (mode == "weekly" and f"{prefix}｜" in message and day[5:] in message) for prefix in prefixes)


def missing_cards(db, day: str, mode: str) -> list[str]:
    modes = [mode]
    if mode == "daily" and date.fromisoformat(day).weekday() == 6:
        modes.append("weekly")
    messages = feishu.recent_cards(*feishu.verified_recipient())
    done = {row[0] for row in db.execute("SELECT mode FROM runs WHERE day=?", (day,))}
    return [
        m
        for m in modes
        if m not in done and not any(_matches_sent_title(m, day, message) for message in messages)
    ]


def _apply_glossary_filter_inplace(
    db,
    payload: dict[str, Any],
    *,
    channel: str,
    ignore_seen: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not payload.get("glossary"):
        return [], []
    kept, dropped = glossary.filter_glossary(
        db, payload, channel=channel, ignore_seen=ignore_seen
    )
    cleaned = glossary.strip_dropped_terms_from_payload(payload, kept, dropped)
    payload["glossary"] = cleaned["glossary"]
    for field in ("categories", "threads", "discoveries", "picks"):
        if field in cleaned:
            payload[field] = cleaned[field]
    return kept, dropped


def prepare(
    db,
    payload: dict[str, Any],
    mode: str,
    *,
    skip_history: bool = False,
    keep_seen_glossary: bool = False,
):
    day = payload["date"]
    title_prefix, _, channel = EDITIONS[mode]
    if not (skip_history and payload.get("title")):
        if mode == "weekly" and cards._is_weekly_v2_payload(payload):
            period_label = cards._format_weekly_period(payload)
            payload["title"] = f"{title_prefix}｜{period_label or day}"
        else:
            payload["title"] = f"{title_prefix}｜{day}"
    if mode != "weekly":
        payload["channel"] = channel

    allowed = {name for name, _, _ in cards.CHANNEL_CATEGORIES[channel]}
    if set(payload.get("categories", {})) - allowed:
        raise ValueError(f"未知卡片分类（频道 {channel} 仅允许 {sorted(allowed)}）")
    if mode == "evening":
        payload.update(header_template="indigo", subtitle="只看新增与后续进展")

    previous = [] if skip_history else history.recent(db, day, mode=mode)
    events = history.validate(payload, mode, previous)

    _apply_glossary_filter_inplace(
        db,
        payload,
        channel=channel,
        ignore_seen=(skip_history or keep_seen_glossary),
    )

    if mode == "weekly":
        card = cards.build_weekly_card(payload)
    else:
        card = cards.build_daily_card(payload, channel=channel, filter_glossary=False)
    return card, events


def _execute_bundle_html(args, today: str) -> dict[str, Any]:
    bundle_paths = [Path(p) for p in args.bundle_html]
    payloads: list[dict[str, Any]] = []
    channels_seen: list[str] = []
    for path in bundle_paths:
        raw = json.loads(path.read_text(encoding="utf-8"))
        pl = render_html.unwrap_payload(raw)
        ch = cards.resolve_channel(pl)
        pl["channel"] = ch
        payloads.append(pl)
        if ch not in channels_seen:
            channels_seen.append(ch)

    bundle_date = next((str(p.get("date") or "").strip() for p in payloads if p.get("date")), today)
    html_content = render_html.render_bundle_html(payloads, date_str=bundle_date, filter_glossary=True)
    render_html_path = getattr(args, "render_html", None)
    attach_html = bool(getattr(args, "attach_html", False))
    skip_history = bool(getattr(args, "skip_history", False))

    written_html_path: Path | None = None
    if render_html_path:
        written_html_path = Path(render_html_path)
        written_html_path.parent.mkdir(parents=True, exist_ok=True)
        written_html_path.write_text(html_content, encoding="utf-8")

    out: dict[str, Any] = {
        "ok": True,
        "bundle": True,
        "date": bundle_date,
        "channels": channels_seen,
        "html_bytes": len(html_content.encode("utf-8")),
    }
    if written_html_path is not None:
        out["html_path"] = str(written_html_path)

    if args.dry_run:
        out["dry_run"] = True
        return out

    archived_html_path: Path | None = None
    if not skip_history:
        archived_html_path = feishu.archive_html(
            html_content,
            date_str=bundle_date,
            mode="bundle",
            filename=f"daily-{bundle_date}.html",
        )
        out["archived_html"] = str(archived_html_path)

    if attach_html:
        send_key = (
            getattr(args, "idempotency_key", None)
            or f"daily-bundle-{bundle_date.replace('-', '')}"
        )[:50]
        attach_source = written_html_path or archived_html_path
        if attach_source is not None:
            attach_res = feishu.send_file_attachment(attach_source, idempotency_key=send_key)
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_html = Path(tmpdir) / f"daily-{bundle_date}.html"
                tmp_html.write_text(html_content, encoding="utf-8")
                attach_res = feishu.send_file_attachment(tmp_html, idempotency_key=send_key)
        out["html_attached"] = bool(attach_res.get("ok"))
        out["html_file"] = attach_res.get("file")

    return out


def _execute_send_switchable(db, args, today: str) -> dict[str, Any]:
    paths = [Path(p) for p in args.send_switchable]
    skip_history = bool(getattr(args, "skip_history", False))
    keep_seen_glossary = bool(getattr(args, "keep_seen_glossary", False))
    active_channel = getattr(args, "active_channel", None) or "tech"

    channels_map: dict[str, dict[str, Any]] = {}
    bundle_date = today
    for p in paths:
        raw = json.loads(p.read_text(encoding="utf-8"))
        payload = raw["payload"] if isinstance(raw, dict) and isinstance(raw.get("payload"), dict) else raw
        ch = cards.resolve_channel(payload)
        if payload.get("date"):
            bundle_date = str(payload["date"])
        _apply_glossary_filter_inplace(
            db,
            payload,
            channel=ch,
            ignore_seen=bool(keep_seen_glossary or skip_history),
        )
        channels_map[ch] = payload

    if active_channel not in channels_map:
        active_channel = next(iter(channels_map))

    bundle_id = (args.idempotency_key or f"bundle-{bundle_date}")[:40]
    bundle_archive_dir = feishu.BRIEF_ARCHIVE_DIR
    bundle_archive_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = bundle_archive_dir / f"{bundle_id}_bundle.json"
    bundle_record = {
        "bundle_id": bundle_id,
        "date": bundle_date,
        "channels": channels_map,
    }
    bundle_path.write_text(json.dumps(bundle_record, ensure_ascii=False, indent=2), encoding="utf-8")

    card = cards.build_switchable_card(
        channels_map,
        active_channel=active_channel,
        bundle_id=bundle_id,
        filter_glossary=False,
    )
    if args.dry_run:
        return {
            "dry_run": True,
            "switchable": True,
            "bundle_id": bundle_id,
            "bundle_path": str(bundle_path),
            "channels": list(channels_map.keys()),
            "active_channel": active_channel,
            "card_bytes": len(json.dumps(card, ensure_ascii=False).encode("utf-8")),
        }

    send_key = (args.idempotency_key or f"sw-{bundle_date.replace('-', '')}")[:50]
    dedup_title = card["header"]["title"]["content"]
    result = feishu.send_and_verify(card, idempotency_key=send_key, dedup_title=dedup_title)
    return dict(
        result,
        switchable=True,
        bundle_id=bundle_id,
        bundle_path=str(bundle_path),
        channels=list(channels_map.keys()),
        active_channel=active_channel,
    )


def execute(db, args) -> Any:
    mode = args.mode
    _, key_prefix, channel = EDITIONS[mode]
    today = datetime.now(ZoneInfo(config.get_timezone())).date().isoformat()
    render_html_path = getattr(args, "render_html", None)
    attach_html = bool(getattr(args, "attach_html", False))
    skip_history = bool(getattr(args, "skip_history", False))
    keep_seen_glossary = bool(getattr(args, "keep_seen_glossary", False))
    bundle_html = getattr(args, "bundle_html", None)
    send_switchable = getattr(args, "send_switchable", None)

    if send_switchable:
        return _execute_send_switchable(db, args, today)
    if bundle_html:
        return _execute_bundle_html(args, today)
    if args.history:
        return history.recent(db, args.history, mode=mode)
    if args.check:
        return {"missing": missing_cards(db, args.check, mode)}
    if args.quiet:
        if mode != "evening" or args.quiet != today or args.dry_run:
            raise ValueError("仅允许记录当日晚间静默")
        db.execute("BEGIN IMMEDIATE")
        if mode in missing_cards(db, today, mode):
            history.record(db, today, mode, "quiet", [])
            return {"status": "quiet"}
        return {"status": "already_done"}

    payload = json.loads(Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read())
    day = payload["date"]
    key = key_prefix + "-" + day.replace("-", "")
    lint_warnings = history.lint_payload(payload)

    if args.dry_run:
        card, events = prepare(
            db,
            payload,
            mode,
            skip_history=skip_history,
            keep_seen_glossary=keep_seen_glossary,
        )
        out: dict[str, Any] = {
            "dry_run": True,
            "channel": channel,
            "events": len(events),
            "card_bytes": len(json.dumps(card, ensure_ascii=False).encode("utf-8")),
            "glossary_kept": len(payload.get("glossary") or []),
            "lint_warnings": lint_warnings,
        }
        if render_html_path:
            html_out = render_html.write_html(
                payload, render_html_path, channel=channel, filter_glossary=False
            )
            out["html_path"] = str(html_out)
            out["html_bytes"] = html_out.stat().st_size
        return out

    if not skip_history:
        if day != today or args.idempotency_key != key:
            raise ValueError("发送日期或幂等键不匹配")
        if mode == "weekly" and date.fromisoformat(day).weekday() != 6:
            raise ValueError("仅周日发送周卡")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM runs WHERE day=? AND mode=?", (day, mode)).fetchone():
            return {"status": "already_done"}
        send_key = key
    else:
        send_key = (args.idempotency_key or f"sample-{mode}-{day.replace('-', '')}")[:50]

    card, events = prepare(
        db,
        payload,
        mode,
        skip_history=skip_history,
        keep_seen_glossary=keep_seen_glossary,
    )
    result = feishu.send_and_verify(card, idempotency_key=send_key, dedup_title=payload["title"])
    if result["status"] == "skipped_duplicate":
        return result
    if not all(result.get(k) for k in ("ok", "message_id", "chat_id_matches", "readback_title_verified")):
        raise RuntimeError("送达未核实，先回读，禁止盲目重发")

    html_content = render_html.render_html(payload, channel=channel, filter_glossary=False)
    written_html_path: Path | None = None
    if render_html_path:
        written_html_path = Path(render_html_path)
        written_html_path.parent.mkdir(parents=True, exist_ok=True)
        written_html_path.write_text(html_content, encoding="utf-8")

    archived_html_path: Path | None = None
    if not skip_history:
        history.record(db, day, mode, "sent", events)
        glossary_recorded = glossary.record_glossary(
            db, payload.get("glossary") or [], day=day, channel=channel
        )
        db.commit()
        feishu.archive_brief(payload, mode=mode, title=payload["title"], message_id=result.pop("message_id"))
        archived_html_path = feishu.archive_html(html_content, date_str=day, mode=mode)
        out = dict(
            result,
            channel=channel,
            archived=True,
            archived_html=str(archived_html_path),
            glossary_recorded=glossary_recorded,
        )
    else:
        result.pop("message_id", None)
        out = dict(result, channel=channel, archived=False, skipped_history=True)

    if written_html_path is not None:
        out["html_path"] = str(written_html_path)
        out["html_bytes"] = len(html_content.encode("utf-8"))

    if attach_html:
        attach_source = written_html_path or archived_html_path
        if attach_source is not None:
            attach_res = feishu.send_file_attachment(
                attach_source, idempotency_key=f"{send_key}-html"
            )
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_html = Path(tmpdir) / f"{day}_{mode}.html"
                tmp_html.write_text(html_content, encoding="utf-8")
                attach_res = feishu.send_file_attachment(
                    tmp_html, idempotency_key=f"{send_key}-html"
                )
        out["html_attached"] = bool(attach_res.get("ok"))
        out["html_file"] = attach_res.get("file")

    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=EDITIONS, default="daily")
    actions = parser.add_mutually_exclusive_group()
    for action in ("check", "history", "quiet", "input"):
        actions.add_argument("--" + action)
    actions.add_argument(
        "--bundle-html",
        nargs="+",
        metavar="JSON_PATH",
        help="Merge multiple channel brief JSONs into one switchable HTML report (optionally --attach-html)",
    )
    actions.add_argument(
        "--send-switchable",
        nargs="+",
        metavar="JSON_PATH",
        help="Send ONE Feishu Card 2.0 with top callback buttons to switch across multiple channels",
    )
    parser.add_argument("--active-channel", default="tech", help="Initial active channel for --send-switchable")
    parser.add_argument("--idempotency-key")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--render-html", help="Also render interactive single-file HTML reader to this path")
    parser.add_argument("--attach-html", action="store_true", help="Send rendered interactive HTML file to the same chat after card send")
    parser.add_argument("--skip-history", action="store_true", help="Send a sample/test card without reading or writing history/archive")
    parser.add_argument("--keep-seen-glossary", action="store_true", help="Keep terms already recorded in glossary_seen (still strips commonsense/self-subject)")
    with history.connect() as db:
        result = execute(db, parser.parse_args())
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
