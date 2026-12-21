"""Unified CLI entrypoint for pigeon-post.

Subcommands:
  demo      Run zero-config offline demo (renders 3-channel HTML + dry-run cards & DocxXML)
  sinks     List all built-in and custom downstream delivery sinks
  deliver   Deliver or dry-run a brief JSON through any sink (`feishu`, `html`, `markdown`, `webhook`, `slack`, `telegram`, or `./my_sink.py`)
  collect   Run L1 multi-source news collector (tech / finance / geopolitics)
  rank      Run L2 deterministic ranker & quality guardrails
  fetch     Run L3 full-text evidence & HN/GitHub comment fetcher
  weekly    Run 7-day cross-channel weekly dossier aggregator
  send      Validate, render, and send Feishu Card 2.0 / switchable card / bundle HTML
  html      Render standalone interactive HTML reader from brief JSON(s)
  doc       Render or publish Feishu DocxXML brief
  glossary  Inspect or backfill persistent glossary database
  setup     Interactive wizard to configure Feishu Bot & verify lark-cli connectivity
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import (
    cards,
    collect_candidates,
    collect_weekly,
    config,
    fetch_evidence,
    glossary,
    history,
    ranker,
    render_feishu_doc,
    render_html,
    send_daily_card,
    sinks,
)


def _run_demo(argv: list[str]) -> int:
    """Generate offline interactive HTML + dry-run Feishu cards & DocxXML using bundled examples."""
    out_dir = Path(argv[0]) if argv else (Path.cwd() / "output")
    out_dir.mkdir(parents=True, exist_ok=True)
    examples_dir = config.PROJECT_ROOT / "examples"

    tech_path = examples_dir / "tech-daily.json"
    fin_path = examples_dir / "finance-daily.json"
    geo_path = examples_dir / "geopolitics-daily.json"
    weekly_path = examples_dir / "weekly-v2.json"

    for p in (tech_path, fin_path, geo_path, weekly_path):
        if not p.is_file():
            print(f"Missing example file: {p}", file=sys.stderr)
            return 1

    print("=== Pigeon Post · Zero-Config Offline Demo ===\n")

    payloads = [json.loads(p.read_text(encoding="utf-8")) for p in (tech_path, fin_path, geo_path)]
    for pl, ch in zip(payloads, ("tech", "finance", "geopolitics")):
        pl["channel"] = ch
    bundle_html = render_html.render_bundle_html(payloads, date_str=payloads[0].get("date", ""), filter_glossary=True)
    html_out = out_dir / "demo-all-channels.html"
    html_out.write_text(bundle_html, encoding="utf-8")
    print(f"[1/4] Interactive 3-channel HTML reader -> {html_out} ({len(bundle_html.encode('utf-8')):,} bytes)")

    weekly_payload = json.loads(weekly_path.read_text(encoding="utf-8"))
    weekly_html = render_html.render_html(weekly_payload, channel="tech", filter_glossary=True)
    weekly_html_out = out_dir / "demo-weekly-v2.html"
    weekly_html_out.write_text(weekly_html, encoding="utf-8")
    print(f"[2/4] Interactive Weekly v2 HTML reader -> {weekly_html_out} ({len(weekly_html.encode('utf-8')):,} bytes)")

    with tempfile.TemporaryDirectory() as tmp:
        orig_db = history.DB
        history.DB = Path(tmp) / "demo.sqlite3"
        try:
            with history.connect() as db:
                for mode, path in (("daily", tech_path), ("finance", fin_path), ("geopolitics", geo_path), ("weekly", weekly_path)):
                    pl = json.loads(path.read_text(encoding="utf-8"))
                    card, events = send_daily_card.prepare(db, pl, mode, skip_history=True)
                    card_bytes = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
                    warnings = history.lint_payload(pl)
                    card_out = out_dir / f"demo-card-{mode}.json"
                    card_out.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(
                        f"[3/4] Feishu Card 2.0 ({mode:11s}) -> {card_out.name} "
                        f"({card_bytes:,} / {cards.MAX_CARD_BYTES:,} bytes, {len(events)} events, {len(warnings)} lint warnings)"
                    )
        finally:
            history.DB = orig_db

    doc_res = render_feishu_doc.create_feishu_doc(payloads[0], dry_run=True)
    xml_out = out_dir / "demo-feishu-doc.xml"
    xml_out.write_text(doc_res["xml"], encoding="utf-8")
    print(f"[4/4] Feishu DocxXML preview          -> {xml_out} ({doc_res['xml_bytes']:,} bytes)")

    print(f"\nDone! Open {html_out} in your browser to inspect the interactive reader.")
    return 0


def _run_sinks() -> int:
    print(json.dumps(sinks.list_sinks(), ensure_ascii=False, indent=2))
    return 0


def _run_deliver(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="pigeon-post deliver")
    parser.add_argument("--sink", required=True, help="Sink name (feishu, html, markdown, webhook, slack, telegram) or path to custom .py sink")
    parser.add_argument("--input", required=True, help="Path to brief JSON file")
    parser.add_argument("--mode", choices=send_daily_card.EDITIONS, default="daily")
    parser.add_argument("--channel", choices=("tech", "finance", "geopolitics"), default=None)
    parser.add_argument("--idempotency-key", default="")
    parser.add_argument("--output", type=Path, default=None, help="Output file path for file-based sinks (html, markdown)")
    parser.add_argument("--dry-run", action="store_true", help="Render and preview without live delivery")
    parser.add_argument("--skip-history", action="store_true")
    parser.add_argument("--option", action="append", default=[], help="Extra sink option as key=value (repeatable)")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    if isinstance(payload, dict) and isinstance(payload.get("payload"), dict):
        payload = payload["payload"]
    channel = args.channel or cards.resolve_channel(payload)
    opts: dict[str, str] = {}
    for pair in args.option:
        if "=" in pair:
            k, v = pair.split("=", 1)
            opts[k.strip()] = v.strip()

    sink = sinks.get_sink(args.sink)
    ctx = sinks.SinkContext(
        mode=args.mode,
        channel=channel,
        date=str(payload.get("date") or ""),
        idempotency_key=args.idempotency_key,
        output_path=args.output,
        dry_run=args.dry_run,
        skip_history=args.skip_history,
        options=opts,
    )
    result = sink.deliver(payload, ctx)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 1


def _delegate(func, argv: list[str]) -> int:
    old_argv = sys.argv
    try:
        sys.argv = [old_argv[0], *argv]
        res = func()
        return int(res) if isinstance(res, int) else 0
    finally:
        sys.argv = old_argv


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0

    cmd, rest = args[0], args[1:]
    if cmd == "demo":
        return _run_demo(rest)
    if cmd == "sinks":
        return _run_sinks()
    if cmd == "deliver":
        return _run_deliver(rest)
    if cmd == "collect":
        return collect_candidates.main(rest)
    if cmd == "rank":
        return ranker.main(rest)
    if cmd == "fetch":
        return fetch_evidence.main(rest)
    if cmd == "weekly":
        return collect_weekly.main(rest)
    if cmd == "send":
        return _delegate(send_daily_card.main, rest)
    if cmd == "html":
        return _delegate(render_html.main, rest)
    if cmd == "doc":
        return _delegate(render_feishu_doc.main, rest)
    if cmd == "glossary":
        return _delegate(glossary.main, rest)
    if cmd == "setup":
        setup_script = config.PROJECT_ROOT / "scripts" / "setup_feishu.py"
        import runpy

        old_argv = sys.argv
        try:
            sys.argv = [str(setup_script), *rest]
            runpy.run_path(str(setup_script), run_name="__main__")
            return 0
        finally:
            sys.argv = old_argv

    print(f"Unknown subcommand: {cmd}\n\n{__doc__.strip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
