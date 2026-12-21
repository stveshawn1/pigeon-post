"""Starter template for a custom downstream sink.

Usage:
  1. Copy this file (e.g. `cp pigeon_post/sinks/custom_template.py ./my_sink.py`).
  2. Edit `name`, `render()`, and `deliver()`.
  3. Test with `--dry-run`:
       python3 -m pigeon_post.cli deliver --sink ./my_sink.py --input examples/tech-daily.json --dry-run
"""

from __future__ import annotations

from typing import Any

from pigeon_post.sinks.base import DeliverySink, SinkContext, register_sink


@register_sink
class CustomExampleSink(DeliverySink):
    name = "custom-example"
    description = "Template sink — replace render() and deliver() with your target channel"
    implemented = True

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        """Convert normalized brief JSON into your downstream format."""
        stories = [
            {
                "title": item.get("title", ""),
                "lead": item.get("lead") or item.get("summary") or "",
                "links": item.get("links") or [],
            }
            for items in (payload.get("categories") or {}).values()
            for item in items
        ]
        return {
            "date": payload.get("date") or ctx.date,
            "channel": ctx.channel,
            "count": len(stories),
            "stories": stories,
        }

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        rendered = self.render(payload, ctx)
        if ctx.dry_run:
            return {"ok": True, "sink": self.name, "dry_run": True, "preview": rendered}
        # Replace with your actual delivery call (HTTP POST, SMTP, Notion API, Obsidian vault write, etc.)
        return {"ok": True, "sink": self.name, "delivered": rendered["count"]}
