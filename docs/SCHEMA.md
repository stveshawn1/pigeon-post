# Brief JSON Schema Reference

All downstream renderers (`cards.py`, `render_html.py`, `render_feishu_doc.py`) and validators (`history.py`, `glossary.py`) consume a unified, human-readable JSON schema.

---

## 1. Daily / Finance / Geopolitics / Evening Schema (v4)

```json
{
  "date": "2026-12-19",
  "channel": "tech",
  "editor_note": "Optional single plain-text sentence framing today's cross-cutting theme.",
  "doc_url": "https://example.feishu.cn/docx/optional_doc_link",
  "chart_data": {
    "title": "Signal Distribution",
    "items": [
      {"label": "Models", "value": 2},
      {"label": "Open Source", "value": 1}
    ]
  },
  "categories": {
    "models": [
      {
        "event": "entity-topic-v2",
        "title": "Clear headline (<=22 CJK chars, no stars or dates)",
        "highlight": "Short badge (e.g. Open Weights / $500M Series C)",
        "highlight_color": "purple",
        "lead": "1-2 sentences visible in collapsed state (<=68 chars).",
        "source": "Primary Publisher / Platform",
        "date": "2026-12-19",
        "signal": "Objective traction badge rendered inside expanded body",
        "story": "200-360 chars coherent multi-paragraph narrative with verified facts and numbers.",
        "so_what": "50-110 chars calm judgment & caveats.",
        "terms": ["Unfamiliar Term"],
        "delta": "Required ONLY on follow-ups (>=4 chars, must appear verbatim in lead)",
        "links": [
          {"label": "Primary Announcement", "url": "https://example.com/post"}
        ]
      }
    ]
  },
  "quick_signals": [
    {
      "event": "entity-signal-key",
      "status": "已核原件",
      "subject": "4-8 char topic",
      "text": "<=60 chars complete sentence with full proper noun",
      "url": "https://example.com/source"
    }
  ],
  "glossary": [
    {
      "term": "Unfamiliar Term",
      "full_name": "Full Expansion",
      "one_liner": "Plain-language definition",
      "in_context": "How it connects to today's story",
      "url": "https://example.com/reference"
    }
  ],
  "coverage_note": "Feed health and coverage summary."
}
```

### Allowed Category Keys by Channel

- `tech` (`--mode daily` / `--mode evening`): `models`, `opensource`, `products`, `capital`, `wildcards`
- `finance` (`--mode finance`): `macro`, `markets`, `deals`, `policy`
- `geopolitics` (`--mode geopolitics`): `diplomacy`, `security`, `trade_tech`, `governance`

> Empty categories are hidden automatically. Unknown category keys raise a `ValueError` during `prepare()`.

---

## 2. Weekly v2 Schema (`--mode weekly`)

See [`examples/weekly-v2.json`](../examples/weekly-v2.json) for a full working example.

Top-level fields:
- `schema_version`: `2`
- `date`: Sunday date `YYYY-MM-DD`
- `period_start` / `period_end`: 7-day coverage dates (`YYYY-MM-DD`)
- `editor_note`: 2–3 sentences summarizing the week's structural shift
- `threads`: 3–4 cross-day structural threads, each requiring:
  - `id` (stable key), `title`, `scope`, `timeframe`, `signal`, `lead`, `story` (≥60 chars), `assessment`, `counterpoint`, `sources` (2–4 independent HTTPS primary links), optional `terms`
- `discoveries`: 1–3 high-traction open-source / product discoveries (`event`, `name`, `title`, `source`, `date`, `signal`, `summary`, `story`, `so_what`, `try_it`, `url`, `sources`)
- `revisions` (optional, 0–2): `topic`, `shift`, `evidence`
- `watchlist` (2–4): `title`, `detail`, optional `url`
- `glossary` (0–6): same structure as daily glossary
- `coverage_note`: honest coverage & archive availability note
