"""Built-in downstream sinks and ready-to-extend adapter stubs."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any

from .. import cards, feishu, render_html
from .base import DeliverySink, SinkContext, register_sink


@register_sink
class FeishuSink(DeliverySink):
    name = "feishu"
    description = "Feishu / Lark Interactive Card 2.0 via lark-cli (with readback verification)"
    implemented = True

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        if ctx.mode == "weekly":
            return cards.build_weekly_card(payload)
        return cards.build_daily_card(payload, channel=ctx.channel, filter_glossary=False)

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        card = self.render(payload, ctx)
        card_bytes = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
        if ctx.dry_run:
            return {"ok": True, "sink": self.name, "dry_run": True, "card_bytes": card_bytes, "preview": card}
        key = (ctx.idempotency_key or f"pigeon-{ctx.mode}-{ctx.date.replace('-', '')}")[:50]
        title = str(payload.get("title") or card.get("header", {}).get("title", {}).get("content", ""))
        res = feishu.send_and_verify(card, idempotency_key=key, dedup_title=title)
        return dict(res, sink=self.name)


@register_sink
class HtmlSink(DeliverySink):
    name = "html"
    description = "Standalone zero-CDN interactive HTML reader (desktop hovercard + mobile bottom sheet)"
    implemented = True

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> str:
        return render_html.render_html(payload, channel=ctx.channel, filter_glossary=True)

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        html_text = self.render(payload, ctx)
        out = {
            "ok": True,
            "sink": self.name,
            "dry_run": ctx.dry_run,
            "bytes": len(html_text.encode("utf-8")),
        }
        if ctx.output_path and not ctx.dry_run:
            ctx.output_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.output_path.write_text(html_text, encoding="utf-8")
            out["output_path"] = str(ctx.output_path)
        return out


@register_sink
class MarkdownSink(DeliverySink):
    name = "markdown"
    description = "Clean Markdown digest for Obsidian, GitHub Discussions, email, or downstream agents"
    implemented = True

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> str:
        date_str = str(payload.get("date") or ctx.date or "").strip()
        title = str(payload.get("title") or f"Brief | {date_str}").strip()
        lines: list[str] = [f"# {title}", ""]

        editor_note = str(payload.get("editor_note") or "").strip()
        if editor_note:
            lines.extend([editor_note, ""])

        categories = payload.get("categories") or {}
        if isinstance(categories, dict):
            cat_meta = dict((k, lbl) for k, lbl, _ in cards.CHANNEL_CATEGORIES.get(ctx.channel, cards.FIXED_CATEGORIES))
            for cat_key, items in categories.items():
                if not items:
                    continue
                lines.append(f"## {cat_meta.get(cat_key, cat_key)}")
                lines.append("")
                for item in items:
                    lines.append(f"### {item.get('title', '')}")
                    meta = " · ".join(p for p in (item.get("source"), item.get("date"), item.get("signal")) if p)
                    if meta:
                        lines.append(f"*{meta}*")
                        lines.append("")
                    lead = item.get("lead") or item.get("summary") or ""
                    if lead:
                        lines.append(f"**{lead}**")
                        lines.append("")
                    if item.get("story"):
                        lines.append(str(item["story"]).strip())
                        lines.append("")
                    so_what = item.get("so_what") or item.get("take") or ""
                    if so_what:
                        lines.append(f"> {so_what}")
                        lines.append("")
                    links = item.get("links") or ([{"label": "Source", "url": item["url"]}] if item.get("url") else [])
                    if links:
                        rendered = " · ".join(f"[{lk.get('label') or 'Source'}]({lk['url']})" for lk in links if lk.get("url"))
                        if rendered:
                            lines.append(f"Sources: {rendered}")
                            lines.append("")

        quick = payload.get("quick_signals") or []
        if quick:
            lines.append("## Quick Signals")
            lines.append("")
            for q in quick:
                url = q.get("url", "")
                link = f" ([source]({url}))" if url else ""
                subj = f"**{q['subject']}**: " if q.get("subject") else ""
                lines.append(f"- {subj}{q.get('text', '')}{link}")
            lines.append("")

        glossary_items = payload.get("glossary") or []
        if glossary_items:
            lines.append("## Glossary")
            lines.append("")
            for g in glossary_items:
                term = g.get("term", "")
                one = g.get("one_liner", "")
                if term and one:
                    lines.append(f"- **{term}**: {one}")
            lines.append("")

        return "\n".join(lines).strip() + "\n"

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        md_text = self.render(payload, ctx)
        out: dict[str, Any] = {
            "ok": True,
            "sink": self.name,
            "dry_run": ctx.dry_run,
            "bytes": len(md_text.encode("utf-8")),
        }
        if ctx.output_path and not ctx.dry_run:
            ctx.output_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.output_path.write_text(md_text, encoding="utf-8")
            out["output_path"] = str(ctx.output_path)
        else:
            out["markdown"] = md_text
        return out


@register_sink
class WebhookSink(DeliverySink):
    name = "webhook"
    description = "Generic HTTP JSON POST webhook (n8n, Zapier, Discord, WeCom, DingTalk, or custom agent endpoint)"
    implemented = True

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        return {
            "source": "pigeon-post",
            "mode": ctx.mode,
            "channel": ctx.channel,
            "date": payload.get("date") or ctx.date,
            "idempotency_key": ctx.idempotency_key,
            "payload": payload,
            "markdown": MarkdownSink().render(payload, ctx),
        }

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        body = self.render(payload, ctx)
        url = str(ctx.options.get("webhook_url") or os.environ.get("PIGEON_POST_WEBHOOK_URL", "")).strip()
        if ctx.dry_run:
            return {
                "ok": True,
                "sink": self.name,
                "dry_run": True,
                "webhook_configured": bool(url),
                "bytes": len(json.dumps(body, ensure_ascii=False).encode("utf-8")),
                "preview_keys": list(body.keys()),
            }
        if not url:
            raise ValueError("Set PIGEON_POST_WEBHOOK_URL or pass --option webhook_url=https://...")
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "pigeon-post-webhook"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return {"ok": 200 <= resp.status < 300, "sink": self.name, "status_code": resp.status}


@register_sink
class SlackSinkStub(DeliverySink):
    name = "slack"
    description = "[Agent Extension Stub] Renders Slack Block Kit preview; wire PIGEON_POST_SLACK_WEBHOOK_URL or extend"
    implemented = False

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        title = str(payload.get("title") or f"Pigeon Post | {payload.get('date', ctx.date)}")
        blocks: list[dict[str, Any]] = [
            {"type": "header", "text": {"type": "plain_text", "text": title[:150]}}
        ]
        if payload.get("editor_note"):
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": str(payload["editor_note"])[:2900]}})
        for items in (payload.get("categories") or {}).values():
            for item in items[:5]:
                lead = item.get("lead") or item.get("summary") or ""
                links = item.get("links") or []
                first_url = links[0]["url"] if links and isinstance(links[0], dict) and links[0].get("url") else ""
                suffix = f" <{first_url}|source>" if first_url else ""
                blocks.append({
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*{item.get('title', '')}*\n{lead}{suffix}"},
                })
        return {"text": title, "blocks": blocks}

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        blocks_payload = self.render(payload, ctx)
        if ctx.dry_run:
            return {"ok": True, "sink": self.name, "stub": True, "dry_run": True, "preview": blocks_payload}
        raise NotImplementedError(
            "Slack delivery is a reference stub. Set up your own sink using "
            "`pigeon_post/sinks/custom_template.py` or see `docs/CUSTOM_SINKS.md`."
        )


@register_sink
class TelegramSinkStub(DeliverySink):
    name = "telegram"
    description = "[Agent Extension Stub] Renders Telegram HTML preview; wire Bot API or extend"
    implemented = False

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> list[str]:
        import html as _html

        title = str(payload.get("title") or f"Pigeon Post | {payload.get('date', ctx.date)}")
        lines = [f"<b>{_html.escape(title)}</b>", ""]
        for items in (payload.get("categories") or {}).values():
            for item in items:
                lead = item.get("lead") or item.get("summary") or ""
                lines.append(f"• <b>{_html.escape(str(item.get('title', '')))}</b>: {_html.escape(str(lead))}")
        text = "\n".join(lines)
        return [text[i : i + 3900] for i in range(0, len(text), 3900)] or [""]

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        chunks = self.render(payload, ctx)
        if ctx.dry_run:
            return {"ok": True, "sink": self.name, "stub": True, "dry_run": True, "chunks": len(chunks), "preview": chunks}
        raise NotImplementedError(
            "Telegram delivery is a reference stub. Copy `pigeon_post/sinks/custom_template.py` "
            "or see `docs/CUSTOM_SINKS.md` to connect your Telegram Bot token."
        )
