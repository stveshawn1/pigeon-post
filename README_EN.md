# 🕊️ Pigeon Post

**Zero-dependency multi-source news intelligence pipeline — sift noise, verify primary sources, and deliver clean multi-channel briefs to Feishu / Lark, DocxXML, and Interactive HTML.**

[![CI](https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml/badge.svg)](https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)](#30-second-quickstart)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**English** | [简体中文](README.md)

---

`pigeon-post` is a **zero-dependency, out-of-the-box** news intelligence & briefing toolkit designed to pair deterministic Python engineering (collection, deduplication, ranking, evidence extraction, card size compaction, idempotent delivery) with any AI agent for high-signal editorial synthesis.

## Highlights

- **Zero Mandatory Dependencies**: Core pipeline runs purely on Python 3.9+ stdlib (`lxml` is optional for faster HTML parsing).
- **Three Isolated Channels + Evening & Weekly v2**:
  - `tech` (AI & Tech Startups: `daily` / `evening`)
  - `finance` (Macro, Markets & Deals: `finance`)
  - `geopolitics` (Diplomacy, Security & Trade: `geopolitics`)
  - `weekly` (Sunday cross-channel structural trends v2, isolated from daily dedup history)
- **Built-in Public Feeds**: Ships with 36 curated RSS/Atom feeds in [`config/feeds.json`](config/feeds.json) + live GitHub Trending, YC Launches, and HN Algolia enrichment. Optional read-only adapters for local `yarr` and `TrendRadar` databases.
- **Four Downstream Formats**:
  1. **Feishu Card 2.0**: Color-coded channels, collapsible deep-reads, mobile-safe VChart, and a 3-tier automatic compaction ladder keeping cards under Feishu's 29 KB budget without truncating narratives.
  2. **Single-Card Channel Switcher**: Switch between `tech`, `finance`, and `geopolitics` inside one Feishu card via `card.action.trigger` + [`gateway/gateway.py`](gateway/gateway.py).
  3. **Standalone Interactive HTML Reader**: Zero-CDN single-file reader with multi-channel tab switching, hover glossary cards (desktop) & bottom sheets (mobile), and strict XSS escaping.
  4. **Feishu Docs (DocxXML)**: Generates valid DocxXML with callouts, structured glossary tables, and optional `<html5-block>` embeds.
- **30-Day Deduplication & Persistent Glossary**: SQLite-backed per-channel history with follow-up delta validation, dangling-subject linting, and cross-day glossary filtering (automatically strips common-sense terms, headline self-references, and previously explained terms).

## 30-Second Quickstart (No Feishu Account Needed)

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post

# Run full unit tests + generate offline 3-channel HTML, Feishu cards, and DocxXML previews
bash scripts/quickstart.sh
```

Open `./output/demo-all-channels.html` in any browser to explore the interactive 3-channel reader.

### Run Live Multi-Source Collection

```bash
python3 -m pigeon_post.collect_candidates --channel tech --direct-rss \
  | python3 -m pigeon_post.ranker --channel tech \
  | python3 -m pigeon_post.fetch_evidence --top 8 --output ./output/tech-evidence.json
```

## Feishu Setup (5 Minutes)

See [`docs/FEISHU_SETUP.md`](docs/FEISHU_SETUP.md) for the complete walkthrough:

```bash
npm install -g @larksuiteoapi/lark-cli
LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli config init
python3 scripts/setup_feishu.py

# Dry-run & send a test card without polluting dedup history
python3 -m pigeon_post.send_daily_card --mode daily --dry-run --skip-history --input examples/tech-daily.json
python3 -m pigeon_post.send_daily_card --mode daily --skip-history --input examples/tech-daily.json
```

## Documentation

- [Architecture Deep Dive](docs/ARCHITECTURE.md)
- [Feishu Open Platform & lark-cli Setup](docs/FEISHU_SETUP.md)
- [Brief JSON Schema Reference](docs/SCHEMA.md)
- [AI Agent Editorial Contract](prompts/WORKFLOW.md)
- [WebSocket Interactive Gateway](gateway/README.md)

## License

[MIT](LICENSE)
