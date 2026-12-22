<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-light.svg">
    <img alt="Pigeon Post — Deterministic news collection, source verification, and pluggable brief delivery" src="docs/assets/hero-light.svg" width="100%">
  </picture>

  <p>
    <a href="https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/stveshawn1/pigeon-post/ci.yml?branch=main&style=flat-square&label=CI" alt="CI"></a>
    <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?style=flat-square" alt="Python 3.9+">
    <img src="https://img.shields.io/badge/dependencies-stdlib%20only-10b981?style=flat-square" alt="Python stdlib only">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT License"></a>
  </p>

  <p>
    <a href="#output-previews">Previews</a> ·
    <a href="#architecture">Architecture</a> ·
    <a href="#30-second-local-demo">Quick Start</a> ·
    <a href="#pluggable-downstream-sinks">Sinks</a> ·
    <a href="AGENTS.md">AGENTS.md</a> ·
    <a href="README.md">简体中文</a>
  </p>
</div>

LLM news bots usually break in one of two ways. Pure scripts dump noisy link lists nobody reads. Pure agents re-report yesterday's stories under new headlines, hallucinate traction numbers, or blow past chat card size limits.

Pigeon Post splits the job. Deterministic Python scripts (stdlib only) handle collection, clustering, ranking, primary-source text extraction, 30-day deduplication, glossary filtering, card compaction, and delivery verification. An AI agent only writes the short, evidence-backed summaries in the middle.

Feishu / Lark is one built-in destination alongside interactive HTML, Markdown, and generic JSON webhooks. A single-file sink interface lets you or your coding agent add Slack, Telegram, Notion, Email, or Discord without touching core code.

## Output previews

### Feishu Card 2.0 (color-coded channels + single-card channel switcher)

![Pigeon Post Feishu Card 2.0 Preview](docs/assets/preview-feishu-cards.png)

Ready-to-paste Feishu Card 2.0 JSON files live in [`examples/cards/`](examples/cards/). Paste any file into the [Feishu Card Builder](https://open.feishu.cn/cardkit) to test the interactive card layout without installing anything.

### Standalone interactive HTML reader

![Pigeon Post Interactive HTML Reader](docs/assets/preview-html-reader.png)

Single HTML file with zero external CDN links, 3-channel tab switching, desktop hover glossary cards, and mobile bottom sheets.

## Let your AI agent set it up

This repo ships with [`AGENTS.md`](AGENTS.md), [`CLAUDE.md`](CLAUDE.md), [`llms.txt`](llms.txt), and a drop-in Agent Skill at [`skills/pigeon-post/SKILL.md`](skills/pigeon-post/SKILL.md). Hand this prompt to Claude Code, Codex, Antigravity, or Cursor:

```text
Read AGENTS.md and skills/pigeon-post/SKILL.md in https://github.com/stveshawn1/pigeon-post.
Clone and install pigeon-post locally, run the offline demo so I can inspect the output,
and then wire it to [Feishu / Markdown / Webhook / Slack / Telegram].
```

## 30-second local demo

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post

bash scripts/quickstart.sh
# Or install the CLI:
# pip install -e . && pigeon-post demo ./output
```

Open `./output/demo-all-channels.html` in any browser to inspect the 3-channel reader.

### Live multi-source collection

[`config/feeds.json`](config/feeds.json) includes 36 public RSS/Atom feeds across `tech`, `finance`, and `geopolitics`, paired with live GitHub Trending, YC Launches, and HN Algolia enrichment. Optional read-only adapters for local `yarr` and `TrendRadar` databases activate automatically if configured.

```bash
python3 -m pigeon_post.collect_candidates --channel tech --direct-rss \
  | python3 -m pigeon_post.ranker --channel tech \
  | python3 -m pigeon_post.fetch_evidence --top 8 --output ./output/tech-evidence.json
```

## Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
    <img alt="Pigeon Post Pipeline Architecture" src="docs/assets/architecture-light.svg" width="100%">
  </picture>
</p>

## Pluggable downstream sinks

List all built-in sinks and stubs:

```bash
python3 -m pigeon_post.cli sinks
```

| Sink (`--sink`) | Status | Target |
| :--- | :--- | :--- |
| `feishu` | Working | Feishu / Lark Card 2.0 via `lark-cli` (with idempotency and readback check) |
| `html` | Working | Standalone zero-CDN interactive HTML reader |
| `markdown` | Working | Clean Markdown digest for Obsidian, GitHub Discussions, email, or agent pipes |
| `webhook` | Working | Generic HTTP JSON POST (`PIGEON_POST_WEBHOOK_URL`) for n8n, Zapier, Discord, WeCom, DingTalk |
| `slack` | Stub (`--dry-run` preview ready) | Renders Slack Block Kit JSON; wire your Slack webhook or Bot token |
| `telegram` | Stub (`--dry-run` preview ready) | Renders <=3900-char Telegram HTML chunks; wire your Bot API call |
| `./my_sink.py` | Dynamic plugin | Load any local Python file implementing `DeliverySink` |

Try non-Feishu outputs right away:

```bash
python3 -m pigeon_post.cli deliver --sink markdown --input examples/tech-daily.json --output ./output/today.md
python3 -m pigeon_post.cli deliver --sink webhook --input examples/tech-daily.json --dry-run
python3 -m pigeon_post.cli deliver --sink slack --input examples/tech-daily.json --dry-run
```

To add a custom destination, copy [`pigeon_post/sinks/custom_template.py`](pigeon_post/sinks/custom_template.py) and follow the 1-page contract in [`docs/CUSTOM_SINKS.md`](docs/CUSTOM_SINKS.md).

## Feishu setup (optional, ~5 minutes)

Full step-by-step instructions are in [`docs/FEISHU_SETUP.md`](docs/FEISHU_SETUP.md):

```bash
npm install -g @larksuiteoapi/lark-cli
LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli config init
python3 scripts/setup_feishu.py

python3 -m pigeon_post.send_daily_card --mode daily --dry-run --skip-history --input examples/tech-daily.json
python3 -m pigeon_post.send_daily_card --mode daily --skip-history --input examples/tech-daily.json
```

For in-place single-card channel switching and brief follow-up Q&A over WebSocket (no public IP required), see [`gateway/README.md`](gateway/README.md).

## Documentation

- [`AGENTS.md`](AGENTS.md) and [`skills/pigeon-post/SKILL.md`](skills/pigeon-post/SKILL.md)
- [`docs/CUSTOM_SINKS.md`](docs/CUSTOM_SINKS.md)
- [`docs/SCHEMA.md`](docs/SCHEMA.md)
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- [`docs/FEISHU_SETUP.md`](docs/FEISHU_SETUP.md)
- [`CONTRIBUTING.md`](CONTRIBUTING.md)

## License

[MIT](LICENSE)
