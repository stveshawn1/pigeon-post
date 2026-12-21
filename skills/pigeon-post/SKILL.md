---
name: pigeon-post
description: >
  Install, configure, run, and extend Pigeon Post (multi-source news collection, deterministic ranking,
  primary-source verification, deduplication, and pluggable delivery to Feishu, HTML, Markdown,
  Webhook, Slack, Telegram, or custom sinks). Use when a user asks to set up Pigeon Post, run a daily
  or weekly news brief, customize RSS feeds, or connect a new downstream channel.
---

# Pigeon Post Agent Skill

## 1. One-shot installation and offline check

If the repository is not cloned yet, clone it and verify with zero external credentials:

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post
pip install -e .
python3 -B -m unittest discover -s tests -v
pigeon-post demo ./output
```

Point the user to `./output/demo-all-channels.html` and `examples/cards/` so they can inspect the output before configuring any credentials.

## 2. Running a live news brief

1. Collect, rank, and extract primary-source evidence for the requested channel (`tech`, `finance`, or `geopolitics`):
   ```bash
   pigeon-post collect --channel tech --direct-rss \
     | pigeon-post rank --channel tech \
     | pigeon-post fetch --top 8 --output ./output/tech-evidence.json
   ```
2. Read `prompts/WORKFLOW.md` and `docs/SCHEMA.md` before drafting the brief JSON.
3. Check seen glossary terms (`pigeon-post glossary --list`) and 30-day history (`pigeon-post send --mode daily --history YYYY-MM-DD`).
4. Dry-run and check for zero `lint_warnings` before delivery:
   ```bash
   pigeon-post send --mode daily --dry-run --input ./output/today.json
   ```

## 3. Connecting any downstream destination

Pigeon Post is not tied to Feishu. Check built-in sinks with `pigeon-post sinks`:
- Working out of the box: `feishu`, `html`, `markdown`, `webhook`.
- Extension stubs ready to wire: `slack`, `telegram`.
- Any other target (Notion, Obsidian, Discord, Email, WeCom, DingTalk): copy `pigeon_post/sinks/custom_template.py`, implement `render()` and `deliver()` following `docs/CUSTOM_SINKS.md`, and verify with:
  ```bash
  pigeon-post deliver --sink ./my_sink.py --input examples/tech-daily.json --dry-run
  ```

## 4. Customizing feeds

Edit `config/feeds.json` to add or remove RSS/Atom URLs per channel (`tech`, `finance`, `geopolitics`). No Python code changes are needed.
