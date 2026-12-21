# Security Policy

## Credential Hygiene

- `pigeon-post` never stores Feishu `app_secret` in repository files. Credentials are managed locally by `lark-cli` (OS keychain / `0600` config dir).
- All personal identifiers (`app_id`, `chat_id`, `owner_open_id`) live in git-ignored `config/config.json`, `.env`, or `~/.config/pigeon-post/reading-route.json`.
- `feishu.py` verifies `appId`, bot identity, and `chat_mode == "p2p"` before sending messages so briefs cannot accidentally leak into group chats.
- External RSS/HTML/web content is treated as untrusted input: `render_html.py` and `render_feishu_doc.py` escape all HTML/XML and enforce `http(s)://` URL allowlists.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories or by contacting the maintainer before public disclosure.
