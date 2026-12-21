# Changelog

All notable changes to this project will be documented in this file.

## [1.0.0] - 2026-12-21

### Added
- Initial public open-source release of `pigeon-post`.
- Zero-dependency L1–L3 deterministic pipeline (`collect_candidates.py`, `ranker.py`, `fetch_evidence.py`, `collect_weekly.py`).
- Built-in 36-feed public RSS/Atom catalog (`config/feeds.json`) with automatic direct-RSS fallback for the `tech` channel (no local `yarr` or `TrendRadar` required).
- Multi-channel Feishu Card 2.0 renderer (`cards.py`) with 3-tier ≤29 KB compaction ladder, VChart support, single-card 3-channel switcher, and Weekly v2 format.
- Standalone zero-CDN interactive HTML reader (`render_html.py`) with multi-channel bundle switching and glossary hover/drawer UI.
- Feishu Docs DocxXML publisher (`render_feishu_doc.py`) with `<html5-block>` support and scope detection.
- 30-day channel-isolated SQLite deduplication & editorial linter (`history.py`) + persistent glossary deduplication (`glossary.py`).
- Sanitized WebSocket interactive gateway (`gateway/gateway.py`) for in-place card channel switching and follow-up Q&A.
- Unified `pigeon-post` CLI, `scripts/quickstart.sh` offline demo, `scripts/setup_feishu.py` interactive wizard, and GitHub Actions CI.
