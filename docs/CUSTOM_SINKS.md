# Writing Custom Downstream Sinks (Agent Contract)

Pigeon Post separates upstream intelligence (collect -> rank -> verify -> dedup -> glossary filter) from downstream delivery. Feishu is only one built-in sink.

If you want to deliver briefs to Slack, Telegram, Discord, Notion, Email, Obsidian, WeCom, or an internal API, you can add a sink in one Python file without editing core code.

## Built-in sinks and extension stubs

List every available sink:

```bash
python3 -m pigeon_post.cli sinks
```

| Sink | Status | Notes |
| :--- | :--- | :--- |
| `feishu` | Implemented | Feishu / Lark Card 2.0 via `lark-cli` |
| `html` | Implemented | Single-file interactive HTML reader |
| `markdown` | Implemented | Clean Markdown digest (Obsidian, GitHub Discussions, email, agent pipes) |
| `webhook` | Implemented | Generic HTTP JSON POST (`PIGEON_POST_WEBHOOK_URL`) |
| `slack` | Stub (`--dry-run` preview ready) | Outputs Slack Block Kit JSON; extend with your Slack webhook or Bot token |
| `telegram` | Stub (`--dry-run` preview ready) | Outputs Telegram HTML chunks (<=3900 chars); extend with Bot API call |

## Contract for AI agents

When asked to connect Pigeon Post to a new downstream target, follow these four steps:

1. Copy `pigeon_post/sinks/custom_template.py` to a new file (for example `./sinks/notion_sink.py`, or any path inside `PIGEON_POST_SINKS_DIR`).
2. Subclass `DeliverySink` and decorate it with `@register_sink`:
   - `name: str` (unique lowercase slug)
   - `render(self, payload: dict, ctx: SinkContext) -> Any` (pure function, no network or disk side effects)
   - `deliver(self, payload: dict, ctx: SinkContext) -> dict` (must honor `ctx.dry_run == True` without sending real requests, and return `{"ok": True, "sink": self.name, ...}`)
3. Read credentials only from environment variables or `ctx.options`, never hardcode tokens or print them in return dicts.
4. Verify with one command before live delivery:

```bash
python3 -m pigeon_post.cli deliver \
  --sink ./my_sink.py \
  --input examples/tech-daily.json \
  --dry-run
```

## Passing runtime options

Any extra key-value option can be passed via `--option key=value`:

```bash
python3 -m pigeon_post.cli deliver \
  --sink webhook \
  --input examples/tech-daily.json \
  --option webhook_url=https://hooks.example.com/brief \
  --dry-run
```
