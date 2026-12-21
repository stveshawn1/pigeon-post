# Architecture Deep Dive

## Design Philosophy: Deterministic Plumbing + Agent Judgment

Most LLM news bots fail in one of two ways:
1. Pure scripts produce noisy, unreadable link dumps with broken summaries.
2. Pure LLM agents hallucinate metrics, re-report yesterday's news under new headlines, exceed Feishu's 30 KB card limit, or duplicate messages on retries.

`pigeon-post` splits responsibilities cleanly across four layers:

| Layer | Module(s) | Deterministic? | Responsibility |
| :--- | :--- | :--- | :--- |
| **L1 · Collect** | `collect_candidates.py`, `collect_weekly.py` | 100% | Concurrent HTTP/RSS/API collection, URL canonicalization, cross-source clustering, HN/GitHub metric enrichment |
| **L2 · Rank** | `ranker.py` | 100% | Authority scoring, recency decay, G1 personal-demo guardrail, objective `signal_badge` synthesis, verification queue |
| **L3 · Evidence** | `fetch_evidence.py` | 100% | Bounded-timeout full-text extraction, GitHub README/release fetch, high-substance HN counter-comment extraction |
| **L4 · Edit & Deliver** | Agent (`prompts/WORKFLOW.md`) + `history.py`, `glossary.py`, `cards.py`, `render_html.py`, `render_feishu_doc.py`, `feishu.py` | Validation & Delivery 100% | Narrative synthesis by agent; strict dedup, subject lint, glossary filtering, 29 KB compaction, idempotent send + readback verification by code |

---

## Key Engineering Mechanisms

### 1. Isolated 30-Day Deduplication (`history.py`)
- SQLite table `runs(day, mode, status, events)` uses `(day, mode)` as primary key.
- Channel streams are strictly isolated via `MODE_HISTORY_GROUPS`:
  - `daily` + `evening` share the tech daily stream.
  - `weekly` deduplicates **only** against prior `weekly` runs so Sunday synthesis can freely connect Monday–Saturday stories.
  - `finance` and `geopolitics` maintain independent slots.
- URLs are canonicalized (stripping `utm_*`, `gclid`, `fbclid`, `www.`) so reposts and tracking variants are caught even if an agent invents a different `event` key.
- Follow-ups are permitted **only** when `delta` (≥4 chars) appears verbatim inside `lead`/`summary` AND at least one unseen primary URL is supplied.

### 2. Persistent Glossary Engine (`glossary.py`)
Every brief's `glossary` passes through a 3-stage filter before rendering:
1. **Common-sense blocklist**: strips giants and everyday vocabulary (`OpenAI`, `Federal Reserve`, `LLM`, `API`, `IPO`, etc.).
2. **Headline self-subject detector**: prevents defining a brand-new product/version name that is already the subject of today's headline.
3. **Cross-day SQLite memory (`glossary_seen`)**: once a term is delivered on a channel, it is never explained again on subsequent days (unless `--keep-seen-glossary` is explicitly passed for testing).

### 3. Feishu 29 KB 3-Tier Compaction Ladder (`cards.py`)
Feishu Interactive Card 2.0 enforces a hard 30 KB payload cap. `cards.py` monitors serialized UTF-8 byte length against `MAX_CARD_BYTES = 29000` and degrades gracefully across three tiers while **never truncating deep-read `story` text or proper nouns in `quick_signals`**:
1. Compact glossary descriptions / remove optional chart.
2. Trim lower-priority quick signals / optional metadata footers.
3. Collapse secondary link labels while keeping all primary links and full narratives intact.

### 4. Atomic Delivery & Readback Verification (`feishu.py`, `send_daily_card.py`)
Before calling `lark-cli im +messages-send`:
1. Verifies `whoami` `appId`, confirms target chat `chat_mode == "p2p"`, and fetches recent 20 bot messages.
2. Skips sending if the edition title already exists in recent chat history.
3. Sends with a deterministic `--idempotency-key`.
4. Performs a **post-send readback** of the chat to confirm `message_id` and `title` actually landed before committing `status='sent'` to SQLite and archiving JSON/HTML.

### 5. Zero-Public-IP WebSocket Gateway (`gateway/gateway.py`)
Uses `lark-cli event consume` long-connection streams to handle:
- `card.action.trigger`: reads `<bundle_id>_bundle.json` from the local archive directory, rebuilds the Card 2.0 payload for the selected channel tab, and updates the Feishu card in-place via `/open-apis/interactive/v1/card/update`.
- `im.message.receive_v1`: owner-only P2P Q&A with automatic latest-brief context injection and quoted-message readback.
