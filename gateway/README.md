# Feishu WebSocket Interactive Gateway

`gateway/gateway.py` is an optional local daemon that connects to Feishu Open Platform over **WebSocket long-connection** via `lark-cli` (zero public IP or reverse proxy required).

## Capabilities

1. **In-Place Single-Card Channel Switching (`card.action.trigger`)**:
   When you send a multi-channel brief via `send_daily_card.py --send-switchable`, clicking the top channel buttons (`🤖 AI 与科技创业` / `📈 经济金融与投资` / `🌍 国际政治与地缘`) invokes `gateway.py`, which loads `<bundle_id>_bundle.json` from the archive directory and updates the card in-place.
2. **Brief Follow-Up Q&A (`im.message.receive_v1`)**:
   Reply to any brief card in your private Feishu chat to ask follow-up questions. The gateway automatically injects the archived brief context and quoted message text, and routes queries to your configured local CLI assistant(s) (`FEISHU_GATEWAY_PRIMARY_BIN` / `FEISHU_GATEWAY_SECONDARY_BIN`).

## Quick Start

1. Complete [`docs/FEISHU_SETUP.md`](../docs/FEISHU_SETUP.md) (including subscribing to `card.action.trigger` and `im.message.receive_v1` over WebSocket).
2. Check status or run self-test:
   ```bash
   python3 gateway/gateway.py status
   python3 gateway/gateway.py selftest
   ```
3. Start the gateway:
   ```bash
   python3 gateway/gateway.py
   ```

## Environment Variables

| Variable | Description | Default |
| :--- | :--- | :--- |
| `PIGEON_POST_CONFIG` | Path to `config.json` | `./config/config.json` |
| `FEISHU_GATEWAY_DIR` | State DB, lock, and log directory | `~/.feishu-gateway` |
| `FEISHU_GATEWAY_WORKSPACE` | Allowed directory in `/perm workspace` mode | Repository root |
| `FEISHU_GATEWAY_PRIMARY_BIN` | Primary CLI assistant binary (`codex`) | Auto-detected from `PATH` |
| `FEISHU_GATEWAY_PRIMARY_MODEL` | Primary model identifier | `o4-mini` |
| `FEISHU_GATEWAY_SECONDARY_BIN` | Secondary fallback CLI binary (`agy`) | Auto-detected from `PATH` |
| `FEISHU_GATEWAY_SECONDARY_MODEL` | Secondary model identifier | `gemini-2.5-pro` |
