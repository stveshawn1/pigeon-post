from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Any

try:
    from . import cards, glossary
except ImportError:
    import cards
    import glossary

_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_INLINE_TOKEN_RE = re.compile(
    r"(\[[^\]]+\]\([^)]+\)|`[^`]+`|\*\*[^*]+\*\*)"
)
_HTML_TAG_SPLIT_RE = re.compile(r"(<[^>]+>)")
_ORDERED_LINE_RE = re.compile(r"^\s*\d+[.)、]\s+(.*)$")
_UNORDERED_LINE_RE = re.compile(r"^\s*(?:[-*•])\s+(.*)$")


def _safe_url(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    u = url.strip()
    if _SAFE_URL_RE.match(u):
        return u
    return ""


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


def _json_for_script(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def unwrap_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Accept either a direct brief payload or an archived wrapper {date, mode, payload}."""
    if not isinstance(raw, dict):
        raise ValueError("Brief JSON must be an object")
    if isinstance(raw.get("payload"), dict):
        payload = dict(raw["payload"])
        if not payload.get("date") and raw.get("date"):
            payload["date"] = raw["date"]
        if not payload.get("title") and raw.get("title"):
            payload["title"] = raw["title"]
        if not payload.get("channel"):
            mode = str(raw.get("mode") or "").strip().lower()
            if mode in ("finance", "geopolitics"):
                payload["channel"] = mode
        return payload
    return dict(raw)


def _render_inline_md(text: str) -> str:
    """Safely render inline Markdown (**bold**, `code`, [label](https://...)) with full HTML escaping."""
    if not text:
        return ""
    out: list[str] = []
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            out.append(_esc(text[pos : m.start()]))
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            out.append(f"<strong>{_esc(tok[2:-2])}</strong>")
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            out.append(f"<code>{_esc(tok[1:-1])}</code>")
        elif tok.startswith("["):
            split_idx = tok.rfind("](")
            if split_idx != -1 and tok.endswith(")"):
                label = tok[1:split_idx]
                url = _safe_url(tok[split_idx + 2 : -1])
                if url:
                    out.append(
                        f'<a class="inline-link" href="{_esc(url)}" target="_blank" '
                        f'rel="noopener noreferrer">{_esc(label)}</a>'
                    )
                else:
                    out.append(_esc(label))
            else:
                out.append(_esc(tok))
        else:
            out.append(_esc(tok))
        pos = m.end()
    if pos < len(text):
        out.append(_esc(text[pos:]))
    return "".join(out)


def _render_block_md(value: Any) -> str:
    """Render paragraphs and simple unordered/ordered lists safely to HTML."""
    text = cards._clean_multiline(value)
    if not text:
        return ""
    blocks = re.split(r"\n{2,}", text)
    html_blocks: list[str] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        if all(_UNORDERED_LINE_RE.match(ln) for ln in lines):
            items = "".join(
                f"<li>{_render_inline_md(_UNORDERED_LINE_RE.match(ln).group(1))}</li>"  # type: ignore[union-attr]
                for ln in lines
            )
            html_blocks.append(f"<ul>{items}</ul>")
        elif all(_ORDERED_LINE_RE.match(ln) for ln in lines):
            items = "".join(
                f"<li>{_render_inline_md(_ORDERED_LINE_RE.match(ln).group(1))}</li>"  # type: ignore[union-attr]
                for ln in lines
            )
            html_blocks.append(f"<ol>{items}</ol>")
        else:
            joined = "<br>".join(_render_inline_md(ln) for ln in lines)
            html_blocks.append(f"<p>{joined}</p>")
    return "\n".join(html_blocks)


def _normalize_glossary(
    glossary_raw: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, str]], dict[str, dict[str, str]], re.Pattern[str] | None]:
    if not isinstance(glossary_raw, list):
        return [], {}, None
    entries: list[dict[str, str]] = []
    lookup: dict[str, dict[str, str]] = {}
    for raw in glossary_raw:
        if not isinstance(raw, dict):
            continue
        term = cards._clean_single_line(raw.get("term", ""))
        one_liner = cards._clean_single_line(raw.get("one_liner", ""))
        if not term or not one_liner:
            continue
        key = term.casefold()
        if key in lookup:
            continue
        item = {
            "term": term,
            "full_name": cards._clean_single_line(raw.get("full_name", "")),
            "one_liner": one_liner,
            "in_context": cards._clean_single_line(raw.get("in_context", "")),
            "url": _safe_url(raw.get("url")),
        }
        entries.append(item)
        lookup[key] = item

    if not entries:
        return [], {}, None

    sorted_terms = sorted((e["term"] for e in entries), key=len, reverse=True)
    pattern = re.compile("|".join(cards._term_pattern(t) for t in sorted_terms), re.IGNORECASE)
    return entries, lookup, pattern


def _annotate_terms_in_html(
    rendered_html: str,
    lookup: dict[str, dict[str, str]],
    pattern: re.Pattern[str] | None,
    seen_terms: set[str] | None = None,
    *,
    channel: str = "tech",
) -> str:
    """Wrap glossary terms in safe <button class="term-ref"> outside tags, <a>, <code>, <button>."""
    if not rendered_html or not pattern or not lookup:
        return rendered_html

    tokens = _HTML_TAG_SPLIT_RE.split(rendered_html)
    skip_depth = 0
    out: list[str] = []
    ch_attr = f' data-channel="{_esc(channel)}"' if channel else ""

    for tok in tokens:
        if not tok:
            continue
        if tok.startswith("<") and tok.endswith(">"):
            lower = tok.lower()
            if re.match(r"^<(a|code|button)(\s|>|/)", lower) and not lower.endswith("/>"):
                skip_depth += 1
            elif re.match(r"^</(a|code|button)\s*>", lower):
                skip_depth = max(0, skip_depth - 1)
            out.append(tok)
            continue

        if skip_depth > 0:
            out.append(tok)
            continue

        plain = html.unescape(tok)
        pos = 0
        pieces: list[str] = []
        for m in pattern.finditer(plain):
            if m.start() > pos:
                pieces.append(_esc(plain[pos : m.start()]))
            matched = m.group(0)
            key = matched.casefold()
            entry = lookup.get(key)
            if entry and (seen_terms is None or key not in seen_terms):
                if seen_terms is not None:
                    seen_terms.add(key)
                canonical = _esc(entry["term"])
                pieces.append(
                    f'<button type="button" class="term-ref" data-term="{canonical}"{ch_attr} '
                    f'aria-haspopup="dialog">{_esc(matched)}</button>'
                )
            else:
                pieces.append(_esc(matched))
            pos = m.end()
        if pos < len(plain):
            pieces.append(_esc(plain[pos:]))
        out.append("".join(pieces))

    return "".join(out)


def _render_chart_html(chart_data: dict[str, Any] | None) -> str:
    if not isinstance(chart_data, dict):
        return ""
    raw_items = chart_data.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return ""
    rows = []
    max_val = 0.0
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        label = cards._clean_single_line(it.get("label", ""))
        val = it.get("value")
        if label and isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            rows.append((label, val))
            if val > max_val:
                max_val = float(val)
    if not rows:
        return ""
    denom = max_val if max_val > 0 else 1.0
    title = cards._clean_single_line(chart_data.get("title", "今日信号分布"))
    bars_html = []
    for label, val in rows:
        pct = max(4.0, (float(val) / denom) * 100.0)
        val_text = str(int(val)) if isinstance(val, int) or float(val).is_integer() else f"{val:.1f}"
        bars_html.append(
            f'<div class="chart-row">'
            f'<span class="chart-label">{_esc(label)}</span>'
            f'<div class="chart-track"><div class="chart-fill" style="width:{pct:.1f}%"></div></div>'
            f'<span class="chart-val">{_esc(val_text)}</span>'
            f"</div>"
        )
    return (
        f'<section class="chart-card" aria-label="{_esc(title)}">'
        f'<div class="chart-title">{_esc(title)}</div>'
        f'<div class="chart-bars">{"".join(bars_html)}</div>'
        f"</section>"
    )


def _render_article_html(
    item: dict[str, Any],
    idx: int,
    cat_key: str,
    cat_label: str,
    cat_color: str,
    lookup: dict[str, dict[str, str]],
    pattern: re.Pattern[str] | None,
    *,
    channel: str = "tech",
) -> str:
    num_str = f"{idx:02d}"
    title = cards._clean_single_line(item.get("title", ""))
    highlight = cards._clean_single_line(item.get("highlight", ""))
    lead_text = cards._clean_single_line(item.get("lead") or item.get("summary") or "")
    source = cards._clean_single_line(item.get("source", ""))
    date_str = cards._clean_single_line(item.get("date", ""))
    signal = cards._clean_single_line(item.get("signal", ""))
    meta_parts = [p for p in (source, date_str, signal) if p]

    article_seen_terms: set[str] = set()
    lead_html = (
        _annotate_terms_in_html(
            _render_inline_md(lead_text), lookup, pattern, article_seen_terms, channel=channel
        )
        if lead_text
        else ""
    )

    body_sections: list[str] = []
    if item.get("story"):
        story_html = _annotate_terms_in_html(
            _render_block_md(item["story"]), lookup, pattern, article_seen_terms, channel=channel
        )
        body_sections.append(f'<div class="story-body">{story_html}</div>')
        so_what = item.get("so_what") or item.get("take") or item.get("analysis") or ""
        if so_what:
            sw_html = _annotate_terms_in_html(
                _render_block_md(so_what), lookup, pattern, article_seen_terms, channel=channel
            )
            body_sections.append(
                f'<aside class="so-what"><div class="so-what-label">冷静判断</div>{sw_html}</aside>'
            )
    else:
        v2_blocks: list[str] = []
        if item.get("background"):
            bg = _annotate_terms_in_html(
                _render_inline_md(cards._clean_single_line(item["background"])),
                lookup, pattern, channel=channel,
            )
            v2_blocks.append(f'<p><span class="field-tag">背景</span>{bg}</p>')
        if item.get("why_pick"):
            wp = _annotate_terms_in_html(
                _render_inline_md(cards._clean_single_line(item["why_pick"])),
                lookup, pattern, channel=channel,
            )
            v2_blocks.append(f'<p><span class="field-tag">为什么看</span>{wp}</p>')
        raw_facts = item.get("facts")
        if isinstance(raw_facts, list) and raw_facts:
            lis = "".join(
                f"<li>{_annotate_terms_in_html(_render_inline_md(cards._clean_single_line(str(f))), lookup, pattern, channel=channel)}</li>"
                for f in raw_facts
                if str(f).strip()
            )
            if lis:
                v2_blocks.append(f'<div class="facts-label">关键事实</div><ul>{lis}</ul>')
        elif raw_facts and str(raw_facts).strip():
            f_html = _annotate_terms_in_html(
                _render_inline_md(cards._clean_single_line(str(raw_facts))),
                lookup, pattern, channel=channel,
            )
            v2_blocks.append(f'<div class="facts-label">关键事实</div><ul><li>{f_html}</li></ul>')
        if v2_blocks:
            body_sections.append(f'<div class="story-body">{"".join(v2_blocks)}</div>')
        take = item.get("so_what") or item.get("take") or item.get("analysis") or ""
        if take:
            tk_html = _annotate_terms_in_html(
                _render_block_md(take), lookup, pattern, channel=channel
            )
            body_sections.append(
                f'<aside class="so-what"><div class="so-what-label">冷静判断</div>{tk_html}</aside>'
            )

    raw_terms = item.get("terms")
    term_chips: list[str] = []
    if isinstance(raw_terms, list) and raw_terms:
        seen_t: set[str] = set()
        for t in raw_terms:
            clean_t = cards._clean_single_line(str(t))
            if not clean_t or clean_t.casefold() in seen_t:
                continue
            seen_t.add(clean_t.casefold())
            entry = lookup.get(clean_t.casefold())
            if entry:
                canonical = _esc(entry["term"])
                term_chips.append(
                    f'<button type="button" class="term-chip term-ref" data-term="{canonical}" '
                    f'data-channel="{_esc(channel)}" aria-haspopup="dialog">{_esc(clean_t)}</button>'
                )
            else:
                term_chips.append(f'<span class="term-chip static">{_esc(clean_t)}</span>')

    terms_bar = (
        f'<div class="story-terms"><span class="terms-prefix">📚 词条速查</span>{"".join(term_chips)}</div>'
        if term_chips
        else ""
    )

    links = item.get("links") or []
    if not links and item.get("url"):
        links = [{"label": source or "原文", "url": item["url"]}]
    safe_links = []
    for lk in links:
        if isinstance(lk, dict):
            u = _safe_url(lk.get("url"))
            if u:
                safe_links.append((cards._clean_single_line(lk.get("label") or "查看原件"), u))

    links_html = ""
    if safe_links:
        primary_label, primary_url = safe_links[0]
        extra = "".join(
            f'<a class="sec-link" href="{_esc(u)}" target="_blank" rel="noopener noreferrer">{_esc(lbl)} ↗</a>'
            for lbl, u in safe_links[1:]
        )
        links_html = (
            f'<div class="story-links">'
            f'<a class="primary-link" href="{_esc(primary_url)}" target="_blank" rel="noopener noreferrer">'
            f'打开原件 · {_esc(primary_label)} ↗</a>'
            f"{extra}</div>"
        )

    badge_html = f'<span class="hl-badge">{_esc(highlight)}</span>' if highlight else ""
    meta_html = f'<div class="story-meta">{_esc(" · ".join(meta_parts))}</div>' if meta_parts else ""
    lead_block = f'<p class="story-lead">{lead_html}</p>' if lead_html else ""

    return (
        f'<article class="story-card" data-cat="{_esc(cat_key)}">'
        f'<header class="story-head">'
        f'<div class="story-kicker">'
        f'<span class="cat-pill c-{_esc(cat_color)}">{_esc(num_str)} · {_esc(cat_label)}</span>'
        f"{badge_html}"
        f"</div>"
        f'<h2 class="story-title">{_esc(title)}</h2>'
        f"{meta_html}"
        f"{lead_block}"
        f"</header>"
        f'{"".join(body_sections)}'
        f"{terms_bar}"
        f"{links_html}"
        f"</article>"
    )


def _render_weekly_v2_html(
    payload: dict[str, Any],
    lookup: dict[str, dict[str, str]],
    pattern: re.Pattern[str] | None,
    *,
    channel: str = "tech",
) -> str:
    blocks: list[str] = []
    threads = [t for t in (payload.get("threads") or []) if isinstance(t, dict)]
    discoveries = [
        d for d in (list(payload.get("discoveries") or []) + list(payload.get("picks") or [])) if isinstance(d, dict)
    ]
    revisions = [r for r in (payload.get("revisions") or []) if isinstance(r, dict)]
    watchlist = list(payload.get("watchlist") or payload.get("watch_next_week") or [])

    if threads:
        blocks.append(f'<h2 class="section-title">🧭 本周结构性主线 ({len(threads)})</h2>')
        for idx, th in enumerate(threads, 1):
            seen_terms: set[str] = set()
            title = cards._clean_single_line(th.get("title") or th.get("name") or f"主线 {idx}")
            scope_bits = [
                cards._clean_single_line(th.get("scope") or th.get("domain") or ""),
                cards._clean_single_line(th.get("timeframe") or ""),
                cards._clean_single_line(th.get("signal") or ""),
            ]
            meta = " · ".join(b for b in scope_bits if b)
            lead = cards._clean_single_line(th.get("lead") or th.get("summary") or "")
            story = th.get("story") or ""
            assessment = th.get("assessment") or th.get("so_what") or th.get("take") or ""
            counterpoint = th.get("counterpoint") or th.get("risk") or ""

            meta_html = f'<div class="story-meta">{_esc(meta)}</div>' if meta else ""
            lead_html = (
                f'<p class="story-lead">{_annotate_terms_in_html(_render_inline_md(lead), lookup, pattern, seen_terms, channel=channel)}</p>'
                if lead
                else ""
            )
            body_parts: list[str] = []
            if story:
                body_parts.append(
                    f'<div class="story-body">{_annotate_terms_in_html(_render_block_md(story), lookup, pattern, seen_terms, channel=channel)}</div>'
                )
            if assessment:
                body_parts.append(
                    f'<aside class="so-what"><div class="so-what-label">为什么重要</div>'
                    f'{_annotate_terms_in_html(_render_block_md(assessment), lookup, pattern, seen_terms, channel=channel)}</aside>'
                )
            if counterpoint:
                body_parts.append(
                    f'<aside class="so-what"><div class="so-what-label">反例与边界</div>'
                    f'{_annotate_terms_in_html(_render_block_md(counterpoint), lookup, pattern, seen_terms, channel=channel)}</aside>'
                )

            sources = cards._extract_weekly_sources(th)
            links_html = ""
            if sources:
                p_lbl, p_url = sources[0]
                extra = "".join(
                    f'<a class="sec-link" href="{_esc(u)}" target="_blank" rel="noopener noreferrer">{_esc(lbl)} ↗</a>'
                    for lbl, u in sources[1:5]
                )
                links_html = (
                    f'<div class="story-links">'
                    f'<a class="primary-link" href="{_esc(p_url)}" target="_blank" rel="noopener noreferrer">打开核心原件 · {_esc(p_lbl)} ↗</a>'
                    f"{extra}</div>"
                )

            blocks.append(
                f'<article class="story-card" data-cat="threads">'
                f'<header class="story-head">'
                f'<div class="story-kicker"><span class="cat-pill c-indigo">{idx:02d} · 结构主线</span></div>'
                f'<h2 class="story-title">{_esc(title)}</h2>'
                f"{meta_html}{lead_html}"
                f"</header>"
                f'{"".join(body_parts)}{links_html}'
                f"</article>"
            )

    if discoveries:
        blocks.append(f'<h2 class="section-title">🛠️ 本周高热新项目 ({len(discoveries)})</h2>')
        for idx, item in enumerate(discoveries, 1):
            seen_terms = set()
            name = cards._clean_single_line(item.get("name") or item.get("title") or f"项目 {idx}")
            hook = (
                cards._clean_single_line(item.get("title") or "")
                if item.get("name") and item.get("title") and item.get("title") != item.get("name")
                else ""
            )
            full_title = f"{name}：{hook}" if hook else name
            meta_bits = [
                cards._clean_single_line(item.get("source") or ""),
                cards._clean_single_line(item.get("date") or ""),
                cards._clean_single_line(item.get("signal") or item.get("meta") or ""),
            ]
            meta = " · ".join(b for b in meta_bits if b)
            summary = cards._clean_single_line(item.get("summary") or item.get("lead") or "")
            story = item.get("story") or ""
            so_what = item.get("so_what") or item.get("take") or item.get("analysis") or ""
            try_it = cards._clean_single_line(item.get("try_it") or item.get("why_try") or "")

            meta_html = f'<div class="story-meta">{_esc(meta)}</div>' if meta else ""
            lead_html = (
                f'<p class="story-lead">{_annotate_terms_in_html(_render_inline_md(summary), lookup, pattern, seen_terms, channel=channel)}</p>'
                if summary
                else ""
            )
            body_parts = []
            if story:
                body_parts.append(
                    f'<div class="story-body">{_annotate_terms_in_html(_render_block_md(story), lookup, pattern, seen_terms, channel=channel)}</div>'
                )
            if so_what:
                body_parts.append(
                    f'<aside class="so-what"><div class="so-what-label">冷静判断</div>'
                    f'{_annotate_terms_in_html(_render_block_md(so_what), lookup, pattern, seen_terms, channel=channel)}</aside>'
                )
            if try_it:
                body_parts.append(
                    f'<p class="story-lead"><span class="field-tag">上手看点</span>{_esc(try_it)}</p>'
                )

            sources = cards._extract_weekly_sources(item)
            links_html = ""
            if sources:
                p_lbl, p_url = sources[0]
                extra = "".join(
                    f'<a class="sec-link" href="{_esc(u)}" target="_blank" rel="noopener noreferrer">{_esc(lbl)} ↗</a>'
                    for lbl, u in sources[1:4]
                )
                links_html = (
                    f'<div class="story-links">'
                    f'<a class="primary-link" href="{_esc(p_url)}" target="_blank" rel="noopener noreferrer">打开原页 · {_esc(name)} ↗</a>'
                    f"{extra}</div>"
                )

            blocks.append(
                f'<article class="story-card" data-cat="discoveries">'
                f'<header class="story-head">'
                f'<div class="story-kicker"><span class="cat-pill c-green">{idx:02d} · 高热项目</span></div>'
                f'<h2 class="story-title">{_esc(full_title)}</h2>'
                f"{meta_html}{lead_html}"
                f"</header>"
                f'{"".join(body_parts)}{links_html}'
                f"</article>"
            )

    if revisions:
        rev_rows = []
        for r in revisions:
            topic = cards._clean_single_line(r.get("topic") or r.get("title") or "")
            shift = cards._clean_single_line(r.get("shift") or r.get("new_view") or "")
            ev = cards._clean_single_line(r.get("evidence") or "")
            subj_html = f"<strong>{_esc(topic)}</strong>：" if topic else ""
            ev_html = f"（{_esc(ev)}）" if ev else ""
            rev_rows.append(f'<li class="quick-item"><div class="q-body">{subj_html}{_esc(shift)}{ev_html}</div></li>')
        blocks.append(
            f'<section class="section-block">'
            f'<h2 class="section-title">🔄 本周修正的判断 ({len(revisions)})</h2>'
            f'<ul class="quick-list">{"".join(rev_rows)}</ul></section>'
        )

    if watchlist:
        w_rows = []
        for w in watchlist:
            if isinstance(w, dict):
                w_title = cards._clean_single_line(w.get("title") or w.get("topic") or "")
                w_detail = cards._clean_single_line(w.get("detail") or w.get("question") or w.get("text") or "")
                w_url = _safe_url(w.get("url"))
                link = (
                    f' <a class="inline-link" href="{_esc(w_url)}" target="_blank" rel="noopener noreferrer">追踪 ↗</a>'
                    if w_url
                    else ""
                )
                subj_html = f"<strong>{_esc(w_title)}</strong>：" if w_title else ""
                w_rows.append(
                    f'<li class="quick-item"><span class="q-badge q-verified">观察</span>'
                    f'<div class="q-body">{subj_html}{_esc(w_detail)}{link}</div></li>'
                )
            else:
                w_rows.append(
                    f'<li class="quick-item"><span class="q-badge q-verified">观察</span>'
                    f'<div class="q-body">{_esc(cards._clean_single_line(str(w)))}</div></li>'
                )
        blocks.append(
            f'<section class="section-block">'
            f'<h2 class="section-title">🔭 下周看什么 ({len(watchlist)})</h2>'
            f'<ul class="quick-list">{"".join(w_rows)}</ul></section>'
        )

    return "\n".join(blocks)


def _render_weekly_picks_html(
    payload: dict[str, Any],
    lookup: dict[str, dict[str, str]],
    pattern: re.Pattern[str] | None,
    *,
    channel: str = "tech",
) -> str:
    blocks: list[str] = []
    signals = payload.get("signals") or []
    if signals:
        sig_items = "".join(
            f'<div class="sig-item"><strong>{_esc(s.get("title", ""))}</strong>'
            f'<p>{_annotate_terms_in_html(_render_inline_md(str(s.get("evidence", ""))), lookup, pattern, channel=channel)}</p>'
            f'<p class="sig-q">{_esc(s.get("question", ""))}</p></div>'
            for s in signals
            if isinstance(s, dict)
        )
        blocks.append(f'<section class="weekly-signals"><h2>本周创业信号</h2>{sig_items}</section>')

    for idx, pick in enumerate(payload.get("picks") or [], 1):
        name = cards._clean_single_line(pick.get("name", ""))
        summary = cards._clean_single_line(pick.get("summary", ""))
        highlight = cards._clean_single_line(pick.get("highlight", ""))
        meta = cards._clean_single_line(pick.get("meta", ""))
        url = _safe_url(pick.get("url"))
        rows = []
        for key, label in cards.WEEKLY_FIELDS:
            if pick.get(key):
                val_html = _annotate_terms_in_html(
                    _render_inline_md(cards._clean_single_line(pick[key])),
                    lookup, pattern, channel=channel,
                )
                rows.append(f'<p><span class="field-tag">{_esc(label)}</span>{val_html}</p>')
        src_links = []
        for s in pick.get("sources") or []:
            u = _safe_url(s.get("url"))
            if u:
                src_links.append(
                    f'<a class="sec-link" href="{_esc(u)}" target="_blank" rel="noopener noreferrer">'
                    f'{_esc(s.get("label") or "资料")} ↗</a>'
                )
        primary_btn = (
            f'<a class="primary-link" href="{_esc(url)}" target="_blank" rel="noopener noreferrer">'
            f'打开原页 · {_esc(name)} ↗</a>'
            if url
            else ""
        )
        hl_html = f'<span class="hl-badge">{_esc(highlight)}</span>' if highlight else ""
        meta_html = f'<div class="story-meta">{_esc(meta)}</div>' if meta else ""
        blocks.append(
            f'<article class="story-card" data-cat="weekly">'
            f'<header class="story-head">'
            f'<div class="story-kicker"><span class="cat-pill c-indigo">{idx:02d} · 周观察</span>{hl_html}</div>'
            f'<h2 class="story-title">{_esc(name)}</h2>'
            f"{meta_html}"
            f'<p class="story-lead">{_annotate_terms_in_html(_render_inline_md(summary), lookup, pattern, channel=channel)}</p>'
            f"</header>"
            f'<div class="story-body">{"".join(rows)}</div>'
            f'<div class="story-links">{primary_btn}{"".join(src_links)}</div>'
            f"</article>"
        )
    return "\n".join(blocks)


def _prepare_channel_payload(
    payload: dict[str, Any],
    *,
    channel: str | None = None,
    filter_glossary: bool = True,
) -> tuple[str, dict[str, Any]]:
    resolved_channel = cards.resolve_channel(payload, channel)
    working = payload
    if filter_glossary and payload.get("glossary"):
        kept, dropped = glossary.filter_glossary(
            None, payload, channel=resolved_channel, ignore_seen=True
        )
        if dropped:
            working = glossary.strip_dropped_terms_from_payload(payload, kept, dropped)
    return resolved_channel, working


def _is_weekly_html_payload(payload: dict[str, Any]) -> tuple[bool, bool]:
    """Unified weekly mode dispatcher returning (is_weekly, is_weekly_v2)."""
    categories = payload.get("categories") or {}
    has_daily_cats = isinstance(categories, dict) and any(
        isinstance(v, list) and len(v) > 0 for v in categories.values()
    )
    if has_daily_cats:
        return False, False
    is_v2 = cards._is_weekly_v2_payload(payload)
    is_v1 = bool(payload.get("picks"))
    return (is_v2 or is_v1), is_v2


def _build_channel_section(
    payload: dict[str, Any],
    *,
    channel: str,
    is_bundle: bool = False,
) -> dict[str, Any]:
    """Render the full inner HTML and metadata for a single channel."""
    cat_defs = cards.CHANNEL_CATEGORIES[channel]
    ch_meta = cards.CHANNEL_DEFAULTS[channel]

    date_str = cards._clean_single_line(payload.get("date", ""))
    title = cards._clean_single_line(payload.get("title") or f"{ch_meta['default_title']}｜{date_str}")
    editor_note = cards._clean_single_line(payload.get("editor_note") or "")
    overview = payload.get("overview") or []
    categories: dict[str, list[dict[str, Any]]] = payload.get("categories") or {}
    quick_signals: list[dict[str, Any]] = payload.get("quick_signals") or []
    glossary_entries, glossary_lookup, glossary_pattern = _normalize_glossary(payload.get("glossary"))
    coverage_note = cards._clean_single_line(payload.get("coverage_note") or "")
    is_weekly, is_weekly_v2 = _is_weekly_html_payload(payload)

    if is_weekly_v2:
        deep_count = len(payload.get("threads") or []) + len(payload.get("discoveries") or []) + len(payload.get("picks") or [])
    elif is_weekly:
        deep_count = len(payload.get("picks") or [])
    else:
        deep_count = sum(len(categories.get(k) or []) for k, _, _ in cat_defs)
    subtitle = cards._clean_single_line(payload.get("subtitle") or "")
    if not subtitle:
        if is_weekly_v2:
            parts = []
            if payload.get("threads"):
                parts.append(f"{len(payload['threads'])} 条本周主线")
            d_cnt = len(payload.get("discoveries") or []) + len(payload.get("picks") or [])
            if d_cnt:
                parts.append(f"{d_cnt} 个高热新项目")
            w_cnt = len(payload.get("watchlist") or payload.get("watch_next_week") or [])
            if w_cnt:
                parts.append(f"{w_cnt} 项下周观察")
            if glossary_entries:
                parts.append(f"{len(glossary_entries)} 词条百科 · 悬浮或轻触查词")
            subtitle = " · ".join(parts) or "每周趋势与判断"
        else:
            parts = [f"{deep_count} 篇深度主菜"]
            if quick_signals:
                parts.append(f"{len(quick_signals)} 条速览信号")
            if glossary_entries:
                parts.append(f"{len(glossary_entries)} 词条百科 · 悬浮或轻触查词")
            subtitle = " · ".join(parts)

    # Optional quiet plain-text editorial note
    editor_note_html = ""
    if editor_note:
        note_body = _annotate_terms_in_html(
            _render_inline_md(editor_note), glossary_lookup, glossary_pattern, channel=channel
        )
        editor_note_html = f'<section class="editor-note"><p>{note_body}</p></section>'

    # Legacy overview section (omitted cleanly when empty)
    ov_items: list[str] = []
    for i, entry in enumerate(overview):
        if isinstance(entry, dict):
            tag = cards._clean_single_line(entry.get("tag", f"主线{i+1}"))
            color = cards._safe_color(entry.get("color"), "blue")
            text = _annotate_terms_in_html(
                _render_inline_md(cards._clean_single_line(entry.get("text", ""))),
                glossary_lookup, glossary_pattern, channel=channel,
            )
            ov_items.append(
                f'<li><span class="ov-tag c-{_esc(color)}">{_esc(tag)}</span><span>{text}</span></li>'
            )
        else:
            text = _annotate_terms_in_html(
                _render_inline_md(cards._clean_single_line(str(entry))),
                glossary_lookup, glossary_pattern, channel=channel,
            )
            ov_items.append(f"<li><span>{text}</span></li>")
    overview_html = (
        f'<section class="overview-card"><div class="section-eyebrow">今日主线</div>'
        f'<ul class="ov-list">{"".join(ov_items)}</ul></section>'
        if ov_items
        else ""
    )

    chart_html = _render_chart_html(payload.get("chart_data"))

    # Channel subheader inside bundle mode
    channel_intro_html = ""
    if is_bundle:
        channel_intro_html = (
            f'<div class="channel-intro">'
            f'<div class="channel-intro-title">{_esc(ch_meta["tab_label"])}</div>'
            f'<div class="channel-intro-sub">{_esc(subtitle)}</div>'
            f"</div>"
        )

    # Category filter pills + articles
    filter_html = ""
    articles_html = ""
    if is_weekly_v2:
        articles_html = _render_weekly_v2_html(
            payload, glossary_lookup, glossary_pattern, channel=channel
        )
    elif is_weekly:
        articles_html = _render_weekly_picks_html(
            payload, glossary_lookup, glossary_pattern, channel=channel
        )
    else:
        pills = [
            f'<button type="button" class="filter-pill active" data-filter="all">全部 ({deep_count})</button>'
        ]
        article_blocks: list[str] = []
        idx = 1
        for cat_key, cat_label, cat_color in cat_defs:
            items = categories.get(cat_key) or []
            if not items:
                continue
            pills.append(
                f'<button type="button" class="filter-pill" data-filter="{_esc(cat_key)}">'
                f"{_esc(cat_label)} ({len(items)})</button>"
            )
            for item in items:
                article_blocks.append(
                    _render_article_html(
                        item, idx, cat_key, cat_label, cat_color,
                        glossary_lookup, glossary_pattern, channel=channel,
                    )
                )
                idx += 1
        if len(pills) > 2:
            filter_html = f'<nav class="filter-bar" aria-label="分类筛选">{"".join(pills)}</nav>'
        articles_html = "\n".join(article_blocks)

    # Quick signals section
    quick_html = ""
    if quick_signals:
        q_rows: list[str] = []
        for q in quick_signals:
            status = cards._clean_single_line(q.get("status", "快讯/未核原件"))
            is_verified = "已核" in status and "未核" not in status
            badge_cls = "q-verified" if is_verified else "q-unverified"
            badge_txt = "已核" if is_verified else "未核快讯"
            subject = cards._clean_single_line(q.get("subject", ""))
            text_html = _annotate_terms_in_html(
                _render_inline_md(cards._clean_single_line(q.get("text", ""))),
                glossary_lookup, glossary_pattern, channel=channel,
            )
            url = _safe_url(q.get("url"))
            link = (
                f' <a class="inline-link" href="{_esc(url)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>'
                if url
                else ""
            )
            subj_html = f"<strong>{_esc(subject)}</strong>：" if subject else ""
            q_rows.append(
                f'<li class="quick-item">'
                f'<span class="q-badge {badge_cls}">{badge_txt}</span>'
                f'<div class="q-body">{subj_html}{text_html}{link}</div>'
                f"</li>"
            )
        q_id = f"quick-signals-{channel}" if is_bundle else "quick-signals"
        quick_html = (
            f'<section class="section-block" id="{_esc(q_id)}">'
            f'<h2 class="section-title">⚡ 其余速览信号 ({len(quick_signals)})</h2>'
            f'<ul class="quick-list">{"".join(q_rows)}</ul>'
            f"</section>"
        )

    # Glossary index section (strictly isolated per channel)
    glossary_html = ""
    if glossary_entries:
        g_cards: list[str] = []
        for e in glossary_entries:
            fn = f'<span class="g-full">{_esc(e["full_name"])}</span>' if e["full_name"] else ""
            ctx = (
                f'<p class="g-ctx"><strong>今日关联：</strong>{_esc(e["in_context"])}</p>'
                if e["in_context"]
                else ""
            )
            ext = (
                f'<a class="g-link" href="{_esc(e["url"])}" target="_blank" '
                f'rel="noopener noreferrer">百科 / 官网 ↗</a>'
                if e["url"]
                else ""
            )
            slug = re.sub(r"\s+", "-", e["term"]).strip("-")
            term_id = f"term-{channel}-{slug}" if is_bundle else f"term-{slug}"
            g_cards.append(
                f'<div class="g-card" id="{_esc(term_id)}">'
                f'<div class="g-head"><span class="g-term">{_esc(e["term"])}</span>{fn}{ext}</div>'
                f'<p class="g-def">{_esc(e["one_liner"])}</p>'
                f"{ctx}"
                f"</div>"
            )
        g_id = f"glossary-index-{channel}" if is_bundle else "glossary-index"
        glossary_html = (
            f'<section class="section-block" id="{_esc(g_id)}">'
            f'<h2 class="section-title">📚 本期新词与实体百科 ({len(glossary_entries)})</h2>'
            f'<p class="section-hint">正文带虚线下划线的术语均可悬停（桌面）或轻触（手机）即时查词。</p>'
            f'<div class="glossary-grid">{"".join(g_cards)}</div>'
            f"</section>"
        )

    footer_html = f'<footer class="doc-footer">{_esc(coverage_note)}</footer>' if coverage_note else ""
    stories_id = f"stories-list-{channel}" if is_bundle else "stories-list"

    inner_html = "\n".join(
        part
        for part in (
            channel_intro_html,
            editor_note_html,
            overview_html,
            chart_html,
            filter_html,
            f'<section class="stories-list" id="{_esc(stories_id)}">{articles_html}</section>',
            quick_html,
            glossary_html,
            footer_html,
        )
        if part
    )

    return {
        "channel": channel,
        "date": date_str,
        "title": title,
        "subtitle": subtitle,
        "tab_label": ch_meta["tab_label"],
        "deep_count": deep_count,
        "quick_count": len(quick_signals),
        "glossary_count": len(glossary_entries),
        "glossary_map": {e["term"]: e for e in glossary_entries},
        "inner_html": inner_html,
    }


def _shared_css() -> str:
    return """    :root {
      --bg: #f7f6f2;
      --surface: #ffffff;
      --surface-soft: #f2f1ec;
      --surface-glass: rgba(247, 246, 242, 0.88);
      --ink: #1a1917;
      --ink-2: #3d3b37;
      --muted: #6e6b64;
      --border: #e6e3dc;
      --accent: #2563eb;
      --accent-2: #6366f1;
      --accent-soft: rgba(37, 99, 235, 0.10);
      --shadow: 0 2px 12px rgba(20, 20, 18, 0.05);
      --pop-shadow: 0 14px 36px rgba(15, 23, 42, 0.16), 0 2px 8px rgba(15, 23, 42, 0.08);
      --radius: 14px;
    }
    :root[data-channel="tech"] {
      --accent: #2563eb;
      --accent-2: #3b82f6;
      --accent-soft: rgba(37, 99, 235, 0.10);
    }
    :root[data-channel="finance"] {
      --accent: #d97706;
      --accent-2: #f59e0b;
      --accent-soft: rgba(217, 119, 6, 0.11);
    }
    :root[data-channel="geopolitics"] {
      --accent: #4f46e5;
      --accent-2: #7c3aed;
      --accent-soft: rgba(79, 70, 229, 0.11);
    }
    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="light"]) {
        --bg: #111317;
        --surface: #191c23;
        --surface-soft: #222631;
        --surface-glass: rgba(17, 19, 23, 0.88);
        --ink: #eceae4;
        --ink-2: #cfcdc6;
        --muted: #93918a;
        --border: #2a2f3a;
        --accent: #60a5fa;
        --accent-2: #818cf8;
        --accent-soft: rgba(96, 165, 250, 0.14);
        --shadow: 0 2px 14px rgba(0, 0, 0, 0.35);
        --pop-shadow: 0 18px 42px rgba(0, 0, 0, 0.55);
      }
      :root:not([data-theme="light"])[data-channel="finance"] {
        --accent: #fbbf24;
        --accent-2: #f59e0b;
        --accent-soft: rgba(251, 191, 36, 0.15);
      }
      :root:not([data-theme="light"])[data-channel="geopolitics"] {
        --accent: #818cf8;
        --accent-2: #a78bfa;
        --accent-soft: rgba(129, 140, 248, 0.15);
      }
    }
    :root[data-theme="dark"] {
      --bg: #111317;
      --surface: #191c23;
      --surface-soft: #222631;
      --surface-glass: rgba(17, 19, 23, 0.88);
      --ink: #eceae4;
      --ink-2: #cfcdc6;
      --muted: #93918a;
      --border: #2a2f3a;
      --accent: #60a5fa;
      --accent-2: #818cf8;
      --accent-soft: rgba(96, 165, 250, 0.14);
      --shadow: 0 2px 14px rgba(0, 0, 0, 0.35);
      --pop-shadow: 0 18px 42px rgba(0, 0, 0, 0.55);
    }
    :root[data-theme="dark"][data-channel="finance"] {
      --accent: #fbbf24;
      --accent-2: #f59e0b;
      --accent-soft: rgba(251, 191, 36, 0.15);
    }
    :root[data-theme="dark"][data-channel="geopolitics"] {
      --accent: #818cf8;
      --accent-2: #a78bfa;
      --accent-soft: rgba(129, 140, 248, 0.15);
    }
    *, *::before, *::after { box-sizing: border-box; }
    html { -webkit-text-size-adjust: 100%; scroll-behavior: smooth; }
    body {
      margin: 0;
      width: 100%;
      max-width: 100%;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", sans-serif;
      font-size: 16px;
      line-height: 1.75;
      -webkit-font-smoothing: antialiased;
    }
    .progress-bar {
      position: fixed; top: 0; left: 0; height: 3px; width: 0%;
      background: linear-gradient(90deg, var(--accent), var(--accent-2));
      z-index: 900; transition: width 80ms linear;
    }
    .wrap {
      width: 100%;
      max-width: 780px;
      margin: 0 auto;
      padding: 20px 16px 64px;
    }
    .masthead {
      display: flex; flex-direction: column; gap: 10px;
      padding: 8px 2px 16px; border-bottom: 1px solid var(--border); margin-bottom: 16px;
    }
    .mast-top { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
    .edition-pill {
      font-size: 12px; font-weight: 600; letter-spacing: 0.04em;
      color: var(--accent); background: var(--accent-soft);
      padding: 3px 10px; border-radius: 999px;
    }
    .theme-btn {
      border: 1px solid var(--border); background: var(--surface); color: var(--ink);
      border-radius: 999px; padding: 5px 12px; font-size: 13px; cursor: pointer;
    }
    .theme-btn:hover { border-color: var(--accent); }
    .mast-title {
      margin: 0; font-size: clamp(22px, 4.5vw, 30px); line-height: 1.28;
      letter-spacing: -0.02em; font-weight: 750;
    }
    .mast-sub { margin: 0; font-size: 14px; color: var(--muted); }

    /* Sticky Multi-Channel Switcher */
    .channel-switcher {
      position: sticky; top: 0; z-index: 500;
      display: flex; gap: 8px; overflow-x: auto;
      padding: 10px 0 12px; margin: -6px 0 16px;
      background: var(--surface-glass);
      backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border);
      scrollbar-width: none; -webkit-overflow-scrolling: touch;
    }
    .channel-switcher::-webkit-scrollbar { display: none; }
    .channel-tab {
      display: inline-flex; align-items: center; gap: 7px;
      border: 1px solid var(--border); background: var(--surface); color: var(--ink-2);
      border-radius: 999px; padding: 7px 14px; font-size: 14px; font-weight: 600;
      cursor: pointer; white-space: nowrap; flex-shrink: 0;
      transition: all 150ms ease;
    }
    .channel-tab:hover { border-color: var(--accent); color: var(--ink); }
    .channel-tab.active {
      background: var(--accent); color: #ffffff; border-color: var(--accent);
      box-shadow: 0 4px 12px var(--accent-soft);
    }
    :root[data-theme="dark"] .channel-tab.active { color: #0f1115; }
    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="light"]) .channel-tab.active { color: #0f1115; }
    }
    .ch-count {
      display: inline-flex; align-items: center; justify-content: center;
      min-width: 20px; height: 20px; padding: 0 6px; border-radius: 999px;
      font-size: 11.5px; font-weight: 700; font-variant-numeric: tabular-nums;
      background: var(--surface-soft); color: var(--muted);
    }
    .channel-tab.active .ch-count {
      background: rgba(255, 255, 255, 0.24); color: inherit;
    }
    :root[data-theme="dark"] .channel-tab.active .ch-count {
      background: rgba(0, 0, 0, 0.22);
    }
    .channel-panel[hidden] { display: none; }
    .channel-intro {
      display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
      gap: 6px 12px; margin-bottom: 14px; padding: 2px 2px 0;
    }
    .channel-intro-title { font-size: 15px; font-weight: 730; color: var(--accent); }
    .channel-intro-sub { font-size: 13px; color: var(--muted); }

    .editor-note {
      padding: 13px 16px; margin-bottom: 16px;
      border-radius: 12px; background: var(--surface);
      border: 1px solid var(--border); border-left: 3px solid var(--accent);
      box-shadow: var(--shadow);
    }
    .editor-note p { margin: 0; font-size: 15px; line-height: 1.65; color: var(--ink-2); }

    .overview-card, .chart-card, .story-card, .section-block, .weekly-signals {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: var(--radius); box-shadow: var(--shadow);
    }
    .overview-card { padding: 16px 18px; margin-bottom: 16px; }
    .section-eyebrow {
      font-size: 12px; font-weight: 700; letter-spacing: 0.06em;
      color: var(--muted); text-transform: uppercase; margin-bottom: 10px;
    }
    .ov-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 8px; }
    .ov-list li { display: flex; align-items: baseline; gap: 8px; font-size: 15px; line-height: 1.6; }
    .ov-tag, .cat-pill {
      display: inline-block; font-size: 12px; font-weight: 600;
      padding: 2px 8px; border-radius: 6px; white-space: nowrap; flex-shrink: 0;
    }
    .c-purple { background: rgba(139,92,246,0.14); color: #7c3aed; }
    .c-green { background: rgba(16,185,129,0.14); color: #059669; }
    .c-blue { background: rgba(37,99,235,0.13); color: #2563eb; }
    .c-orange { background: rgba(245,158,11,0.16); color: #d97706; }
    .c-turquoise { background: rgba(20,184,166,0.15); color: #0d9488; }
    .c-indigo { background: rgba(99,102,241,0.14); color: #4f46e5; }
    .c-red { background: rgba(239,68,68,0.14); color: #dc2626; }
    :root[data-theme="dark"] .c-purple { color: #c4b5fd; }
    :root[data-theme="dark"] .c-green { color: #6ee7b7; }
    :root[data-theme="dark"] .c-blue { color: #93c5fd; }
    :root[data-theme="dark"] .c-orange { color: #fcd34d; }
    :root[data-theme="dark"] .c-turquoise { color: #5eead4; }
    :root[data-theme="dark"] .c-indigo { color: #a5b4fc; }
    :root[data-theme="dark"] .c-red { color: #fca5a5; }
    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="light"]) .c-purple { color: #c4b5fd; }
      :root:not([data-theme="light"]) .c-green { color: #6ee7b7; }
      :root:not([data-theme="light"]) .c-blue { color: #93c5fd; }
      :root:not([data-theme="light"]) .c-orange { color: #fcd34d; }
      :root:not([data-theme="light"]) .c-turquoise { color: #5eead4; }
      :root:not([data-theme="light"]) .c-indigo { color: #a5b4fc; }
      :root:not([data-theme="light"]) .c-red { color: #fca5a5; }
      :root:not([data-theme="light"]) .q-verified { color: #6ee7b7; }
    }
    .chart-card { padding: 14px 18px; margin-bottom: 16px; }
    .chart-title { font-size: 13px; font-weight: 700; color: var(--muted); margin-bottom: 10px; }
    .chart-bars { display: flex; flex-direction: column; gap: 8px; }
    .chart-row { display: grid; grid-template-columns: 140px 1fr minmax(48px, auto); align-items: center; gap: 10px; font-size: 13px; }
    .chart-label { color: var(--ink-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chart-track { height: 8px; border-radius: 999px; background: var(--surface-soft); overflow: hidden; }
    .chart-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--accent), var(--accent-2)); }
    .chart-val { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; color: var(--muted); }
    .filter-bar {
      display: flex; gap: 8px; overflow-x: auto; padding: 4px 0 14px;
      scrollbar-width: none; -webkit-overflow-scrolling: touch;
    }
    .filter-bar::-webkit-scrollbar { display: none; }
    .filter-pill {
      border: 1px solid var(--border); background: var(--surface); color: var(--ink-2);
      border-radius: 999px; padding: 6px 13px; font-size: 13px; font-weight: 500;
      cursor: pointer; white-space: nowrap; transition: all 140ms ease;
    }
    .filter-pill.active {
      background: var(--ink); color: var(--bg); border-color: var(--ink);
    }
    .story-card { padding: 20px 20px 18px; margin-bottom: 16px; }
    .story-card.hidden { display: none; }
    .story-kicker { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }
    .hl-badge {
      font-size: 12px; font-weight: 600; padding: 2px 8px; border-radius: 6px;
      background: var(--surface-soft); color: var(--ink-2);
    }
    .story-title { margin: 0 0 6px; font-size: clamp(18px, 3.4vw, 22px); line-height: 1.35; font-weight: 730; }
    .story-meta { font-size: 13px; color: var(--muted); margin-bottom: 12px; }
    .story-lead {
      margin: 0 0 14px; padding: 11px 14px; border-radius: 10px;
      background: var(--surface-soft); color: var(--ink); font-size: 15.5px; line-height: 1.65;
      font-weight: 500;
    }
    .story-body p { margin: 0 0 12px; color: var(--ink-2); }
    .story-body ul, .story-body ol { margin: 0 0 12px; padding-left: 20px; color: var(--ink-2); }
    .story-body li { margin-bottom: 6px; }
    .story-body code {
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.9em;
      background: var(--surface-soft); padding: 1px 5px; border-radius: 4px;
    }
    .field-tag {
      display: inline-block; font-size: 12px; font-weight: 700; color: var(--muted);
      margin-right: 8px;
    }
    .facts-label { font-size: 13px; font-weight: 700; color: var(--ink); margin: 10px 0 6px; }
    .so-what {
      margin: 14px 0 0; padding: 12px 15px; border-left: 3px solid var(--accent);
      background: var(--accent-soft); border-radius: 0 10px 10px 0;
    }
    .so-what-label { font-size: 12px; font-weight: 750; color: var(--accent); margin-bottom: 4px; letter-spacing: 0.04em; }
    .so-what p { margin: 0; font-size: 15px; color: var(--ink); }
    .so-what p + p { margin-top: 8px; }
    .story-terms {
      display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
      margin-top: 14px; padding-top: 12px; border-top: 1px dashed var(--border);
    }
    .terms-prefix { font-size: 12.5px; color: var(--muted); margin-right: 4px; }
    .term-chip {
      font-size: 12.5px; padding: 2px 9px; border-radius: 999px;
      border: 1px solid var(--border); background: var(--surface-soft); color: var(--ink-2);
      cursor: pointer; text-decoration: none;
    }
    .term-chip:hover { border-color: var(--accent); color: var(--accent); }
    .term-chip.static { cursor: default; }
    .story-links { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-top: 14px; }
    .primary-link {
      display: inline-flex; align-items: center; font-size: 13.5px; font-weight: 600;
      color: var(--accent); text-decoration: none; padding: 6px 12px;
      border-radius: 8px; background: var(--accent-soft);
    }
    .primary-link:hover { opacity: 0.86; }
    .sec-link, .inline-link, .g-link { color: var(--accent); text-decoration: none; font-size: 13.5px; }
    .sec-link:hover, .inline-link:hover, .g-link:hover { text-decoration: underline; }

    /* Non-intrusive inline term reference */
    button.term-ref:not(.term-chip) {
      font: inherit; color: inherit; background: none; border: none; padding: 0; margin: 0;
      display: inline; cursor: pointer;
      text-decoration: underline dotted var(--accent);
      text-decoration-thickness: 1.5px;
      text-underline-offset: 3px;
      border-radius: 3px;
      transition: background-color 120ms ease;
    }
    button.term-ref:not(.term-chip):hover,
    button.term-ref:not(.term-chip):focus-visible {
      background: var(--accent-soft);
      outline: none;
    }

    /* Bottom sections */
    .section-block, .weekly-signals { padding: 18px 20px; margin-top: 18px; }
    .section-title { margin: 0 0 10px; font-size: 17px; font-weight: 730; }
    .section-hint { margin: -4px 0 14px; font-size: 13px; color: var(--muted); }
    .quick-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 12px; }
    .quick-item { display: flex; align-items: flex-start; gap: 10px; font-size: 14.5px; }
    .q-badge {
      font-size: 11px; font-weight: 650; padding: 2px 7px; border-radius: 5px;
      white-space: nowrap; margin-top: 3px;
    }
    .q-verified { background: rgba(16,185,129,0.14); color: #059669; }
    :root[data-theme="dark"] .q-verified { color: #6ee7b7; }
    .q-unverified { background: var(--surface-soft); color: var(--muted); }
    .glossary-grid { display: grid; grid-template-columns: 1fr; gap: 10px; }
    .g-card { padding: 12px 14px; border-radius: 10px; background: var(--surface-soft); }
    .g-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; margin-bottom: 4px; }
    .g-term { font-weight: 730; font-size: 15px; color: var(--ink); }
    .g-full { font-size: 13px; color: var(--muted); }
    .g-link { margin-left: auto; font-size: 12.5px; }
    .g-def { margin: 0; font-size: 14.5px; color: var(--ink-2); }
    .g-ctx { margin: 6px 0 0; font-size: 13.5px; color: var(--muted); }
    .doc-footer { margin-top: 22px; text-align: center; font-size: 12.5px; color: var(--muted); }
    .sig-item { margin-bottom: 12px; }
    .sig-q { color: var(--muted); font-size: 14px; }

    /* Desktop Wikipedia-style Hovercard */
    .hovercard {
      position: fixed; z-index: 1000; width: min(360px, calc(100vw - 24px));
      background: var(--surface); color: var(--ink);
      border: 1px solid var(--border); border-radius: 12px;
      box-shadow: var(--pop-shadow); padding: 14px 16px;
      opacity: 0; pointer-events: none; transform: translateY(4px);
      transition: opacity 140ms ease, transform 140ms ease;
    }
    .hovercard.open { opacity: 1; pointer-events: auto; transform: translateY(0); }

    /* Mobile Bottom Sheet */
    .sheet-backdrop {
      position: fixed; inset: 0; z-index: 1050;
      background: rgba(10, 12, 16, 0.48);
      opacity: 0; pointer-events: none; transition: opacity 180ms ease;
    }
    .sheet-backdrop.open { opacity: 1; pointer-events: auto; }
    .bottom-sheet {
      position: fixed; left: 0; right: 0; bottom: 0; z-index: 1060;
      background: var(--surface); color: var(--ink);
      border-top: 1px solid var(--border);
      border-radius: 18px 18px 0 0;
      box-shadow: 0 -10px 32px rgba(0, 0, 0, 0.22);
      padding: 10px 18px calc(22px + env(safe-area-inset-bottom, 0px));
      max-height: 78vh; overflow-y: auto;
      transform: translateY(105%); transition: transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
    }
    .bottom-sheet.open { transform: translateY(0); }
    .sheet-handle {
      width: 38px; height: 4px; border-radius: 999px;
      background: var(--border); margin: 0 auto 12px;
    }
    .sheet-close {
      position: absolute; top: 12px; right: 14px;
      border: none; background: var(--surface-soft); color: var(--muted);
      width: 28px; height: 28px; border-radius: 999px; font-size: 17px;
      cursor: pointer; line-height: 1;
    }
    .pop-term { font-size: 17px; font-weight: 760; margin: 0 28px 2px 0; }
    .pop-full { font-size: 13px; color: var(--muted); margin: 0 0 10px; }
    .pop-def { font-size: 14.5px; line-height: 1.65; color: var(--ink-2); margin: 0; }
    .pop-ctx {
      margin: 10px 0 0; padding: 9px 11px; border-radius: 8px;
      background: var(--accent-soft); font-size: 13.5px; line-height: 1.55; color: var(--ink);
    }
    .pop-ctx strong { color: var(--accent); display: block; font-size: 12px; margin-bottom: 2px; }
    .pop-link {
      display: inline-block; margin-top: 12px; font-size: 13.5px; font-weight: 600;
      color: var(--accent); text-decoration: none;
    }
    .pop-link:hover { text-decoration: underline; }

    @media (max-width: 600px) {
      .wrap { padding: 14px 12px 54px; }
      .story-card { padding: 16px 15px; }
      .chart-row { grid-template-columns: 112px 1fr minmax(42px, auto); }
      .channel-tab { padding: 6px 11px; font-size: 13.5px; }
    }"""


def _shared_script() -> str:
    return """  (() => {
    const root = document.documentElement;
    const progress = document.getElementById('progress-bar');
    const themeBtn = document.getElementById('theme-toggle');
    const hovercard = document.getElementById('hovercard');
    const backdrop = document.getElementById('sheet-backdrop');
    const sheet = document.getElementById('bottom-sheet');
    const sheetBody = document.getElementById('sheet-body');
    const sheetClose = document.getElementById('sheet-close');

    let glossaryRaw = {};
    try {
      glossaryRaw = JSON.parse(document.getElementById('glossary-data').textContent || '{}');
    } catch (_) { glossaryRaw = {}; }

    const lookupTerm = (term, ch) => {
      if (!term) return null;
      if (glossaryRaw && glossaryRaw.__by_channel__) {
        const bucket = glossaryRaw.__by_channel__[ch || root.getAttribute('data-channel') || 'tech'];
        return (bucket && bucket[term]) || null;
      }
      return (glossaryRaw && glossaryRaw[term]) || null;
    };

    // Reading progress bar
    const updateProgress = () => {
      const doc = document.documentElement;
      const max = Math.max(1, doc.scrollHeight - window.innerHeight);
      progress.style.width = Math.min(100, Math.max(0, (window.scrollY / max) * 100)) + '%';
    };
    window.addEventListener('scroll', updateProgress, { passive: true });
    updateProgress();

    // Theme toggle with safe storage fallback (works in sandboxed iframes)
    const getPrefDark = () => window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    const applyTheme = (mode) => {
      if (mode === 'dark' || mode === 'light') root.setAttribute('data-theme', mode);
      const isDark = mode ? mode === 'dark' : getPrefDark();
      themeBtn.textContent = isDark ? '☀️ 浅色' : '🌙 深色';
    };
    let savedTheme = null;
    try { savedTheme = localStorage.getItem('daily_reading_theme'); } catch (_) {}
    applyTheme(savedTheme);
    themeBtn.addEventListener('click', () => {
      const curDark = (root.getAttribute('data-theme') || (getPrefDark() ? 'dark' : 'light')) === 'dark';
      const next = curDark ? 'light' : 'dark';
      applyTheme(next);
      try { localStorage.setItem('daily_reading_theme', next); } catch (_) {}
    });

    // Render glossary entry DOM safely (zero innerHTML injection)
    const buildPopContent = (entry) => {
      const frag = document.createDocumentFragment();
      const h = document.createElement('h3');
      h.className = 'pop-term';
      h.textContent = entry.term || '';
      frag.appendChild(h);
      if (entry.full_name) {
        const fn = document.createElement('p');
        fn.className = 'pop-full';
        fn.textContent = entry.full_name;
        frag.appendChild(fn);
      }
      const def = document.createElement('p');
      def.className = 'pop-def';
      def.textContent = entry.one_liner || '';
      frag.appendChild(def);
      if (entry.in_context) {
        const ctx = document.createElement('div');
        ctx.className = 'pop-ctx';
        const lbl = document.createElement('strong');
        lbl.textContent = '在今天新闻里的角色';
        ctx.appendChild(lbl);
        ctx.appendChild(document.createTextNode(entry.in_context));
        frag.appendChild(ctx);
      }
      if (entry.url && /^https?:\\/\\//i.test(entry.url)) {
        const a = document.createElement('a');
        a.className = 'pop-link';
        a.href = entry.url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.textContent = '查看百科 / 官网 ↗';
        frag.appendChild(a);
      }
      return frag;
    };

    const isDesktopPointer = () =>
      window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches && window.innerWidth >= 720;

    let hideTimer = null;
    let pinnedTrigger = null;
    const clearHide = () => { if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; } };

    const hideHovercard = () => {
      clearHide();
      pinnedTrigger = null;
      hovercard.classList.remove('open');
      hovercard.setAttribute('aria-hidden', 'true');
    };

    const scheduleHideHovercard = () => {
      if (pinnedTrigger) return;
      clearHide();
      hideTimer = setTimeout(hideHovercard, 160);
    };

    const showHovercard = (trigger, entry, pin = false) => {
      clearHide();
      if (pin) pinnedTrigger = trigger;
      hovercard.textContent = '';
      hovercard.appendChild(buildPopContent(entry));
      hovercard.style.visibility = 'hidden';
      hovercard.classList.add('open');
      const rect = trigger.getBoundingClientRect();
      const cardRect = hovercard.getBoundingClientRect();
      const pad = 12;
      let left = rect.left + (rect.width / 2) - (cardRect.width / 2);
      left = Math.max(pad, Math.min(left, window.innerWidth - cardRect.width - pad));
      let top = rect.bottom + 8;
      if (top + cardRect.height > window.innerHeight - pad) {
        top = rect.top - cardRect.height - 8;
      }
      top = Math.max(pad, top);
      hovercard.style.left = left + 'px';
      hovercard.style.top = top + 'px';
      hovercard.style.visibility = 'visible';
      hovercard.setAttribute('aria-hidden', 'false');
    };

    const openSheet = (entry) => {
      hideHovercard();
      sheetBody.textContent = '';
      sheetBody.appendChild(buildPopContent(entry));
      document.body.style.overflow = 'hidden';
      backdrop.classList.add('open');
      sheet.classList.add('open');
      backdrop.setAttribute('aria-hidden', 'false');
      sheet.setAttribute('aria-hidden', 'false');
    };

    const closeSheet = () => {
      document.body.style.overflow = '';
      backdrop.classList.remove('open');
      sheet.classList.remove('open');
      backdrop.setAttribute('aria-hidden', 'true');
      sheet.setAttribute('aria-hidden', 'true');
    };

    // Scoped category filter pills (works independently within each channel panel or single page)
    const bindFilters = (scopeEl) => {
      const pills = scopeEl.querySelectorAll('.filter-pill');
      const stories = scopeEl.querySelectorAll('.story-card');
      pills.forEach((pill) => {
        pill.addEventListener('click', () => {
          const target = pill.dataset.filter;
          pills.forEach((p) => p.classList.toggle('active', p === pill));
          stories.forEach((card) => {
            card.classList.toggle('hidden', target !== 'all' && card.dataset.cat !== target);
          });
          updateProgress();
        });
      });
    };

    const channelPanels = document.querySelectorAll('.channel-panel');
    if (channelPanels.length > 0) {
      channelPanels.forEach((panel) => bindFilters(panel));
    } else {
      bindFilters(document);
    }

    // Multi-channel tab switching (strictly isolated panels + theme accent switch + scroll reset)
    const channelTabs = document.querySelectorAll('.channel-tab');
    const activateChannel = (ch, resetScroll = true) => {
      if (!ch) return;
      let matched = false;
      channelPanels.forEach((panel) => {
        const isTarget = panel.dataset.channelPanel === ch;
        if (isTarget) matched = true;
        panel.hidden = !isTarget;
        panel.classList.toggle('active', isTarget);
      });
      if (!matched) return;
      channelTabs.forEach((tab) => {
        const isTarget = tab.dataset.channel === ch;
        tab.classList.toggle('active', isTarget);
        tab.setAttribute('aria-selected', isTarget ? 'true' : 'false');
      });
      root.setAttribute('data-channel', ch);
      hideHovercard();
      closeSheet();
      if (resetScroll) {
        window.scrollTo({ top: 0, behavior: 'instant' });
      }
      updateProgress();
      try {
        if (window.history && window.history.replaceState) {
          window.history.replaceState(null, '', '#' + ch);
        }
      } catch (_) {}
    };

    if (channelTabs.length > 0) {
      channelTabs.forEach((tab) => {
        tab.addEventListener('click', () => activateChannel(tab.dataset.channel, true));
      });
      const initHash = (window.location.hash || '').replace(/^#/, '');
      if (initHash && document.querySelector('.channel-panel[data-channel-panel="' + initHash + '"]')) {
        activateChannel(initHash, false);
      }
    }

    hovercard.addEventListener('mouseenter', clearHide);
    hovercard.addEventListener('mouseleave', scheduleHideHovercard);
    hovercard.addEventListener('focusout', (e) => {
      if (!hovercard.contains(e.relatedTarget) && !pinnedTrigger) scheduleHideHovercard();
    });
    window.addEventListener('scroll', hideHovercard, { passive: true });
    window.addEventListener('resize', hideHovercard);
    backdrop.addEventListener('click', closeSheet);
    sheetClose.addEventListener('click', closeSheet);

    document.querySelectorAll('.term-ref').forEach((btn) => {
      const getEntry = () => lookupTerm(btn.dataset.term, btn.dataset.channel);
      btn.addEventListener('mouseenter', () => {
        if (pinnedTrigger && pinnedTrigger !== btn) return;
        const entry = getEntry();
        if (entry && isDesktopPointer()) showHovercard(btn, entry, false);
      });
      btn.addEventListener('mouseleave', () => {
        if (isDesktopPointer()) scheduleHideHovercard();
      });
      btn.addEventListener('focus', () => {
        const entry = getEntry();
        if (entry && isDesktopPointer()) showHovercard(btn, entry, false);
      });
      btn.addEventListener('blur', (e) => {
        if (isDesktopPointer() && !hovercard.contains(e.relatedTarget)) scheduleHideHovercard();
      });
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        const entry = getEntry();
        if (!entry) return;
        if (isDesktopPointer()) {
          if (pinnedTrigger === btn) {
            hideHovercard();
          } else {
            showHovercard(btn, entry, true);
          }
        } else {
          openSheet(entry);
        }
      });
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        hideHovercard();
        closeSheet();
      }
    });
    document.addEventListener('click', (e) => {
      if (!hovercard.contains(e.target) && !e.target.closest('.term-ref')) {
        hideHovercard();
      }
    });
  })();"""


def _wrap_document(
    *,
    title: str,
    meta_desc: str,
    edition_pill: str,
    subtitle: str,
    active_channel: str,
    body_html: str,
    glossary_payload: dict[str, Any],
) -> str:
    return f"""<!doctype html>
<html lang="zh-CN" data-channel="{_esc(active_channel)}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="use-iframe" content="true">
  <meta name="html-box-height-mode" content="auto">
  <meta name="description" content="{_esc(meta_desc)}">
  <title>{_esc(title)}</title>
  <style>
{_shared_css()}
  </style>
</head>
<body>
  <div class="progress-bar" id="progress-bar" aria-hidden="true"></div>
  <main class="wrap">
    <header class="masthead">
      <div class="mast-top">
        <span class="edition-pill">{_esc(edition_pill)}</span>
        <button type="button" class="theme-btn" id="theme-toggle" aria-label="切换明暗主题">🌓 切换主题</button>
      </div>
      <h1 class="mast-title">{_esc(title)}</h1>
      <p class="mast-sub">{_esc(subtitle)}</p>
    </header>
    {body_html}
  </main>

  <div class="hovercard" id="hovercard" role="dialog" aria-hidden="true"></div>
  <div class="sheet-backdrop" id="sheet-backdrop" aria-hidden="true"></div>
  <div class="bottom-sheet" id="bottom-sheet" role="dialog" aria-modal="true" aria-hidden="true">
    <div class="sheet-handle"></div>
    <button type="button" class="sheet-close" id="sheet-close" aria-label="关闭">×</button>
    <div id="sheet-body"></div>
  </div>

  <script id="glossary-data" type="application/json">{_json_for_script(glossary_payload)}</script>
  <script>
{_shared_script()}
  </script>
</body>
</html>
"""


def render_bundle_html(
    bundle_or_payloads: dict[str, Any] | list[dict[str, Any]],
    *,
    title: str | None = None,
    date_str: str | None = None,
    filter_glossary: bool = True,
) -> str:
    """Render a unified multi-channel interactive HTML report with sticky Channel Switcher tabs.
    Accepts either a list of channel payloads or a dict {"date", "title", "channels": [...]}.
    """
    if isinstance(bundle_or_payloads, dict):
        raw_channels = bundle_or_payloads.get("channels") or []
        bundle_title = title or bundle_or_payloads.get("title")
        bundle_date = date_str or bundle_or_payloads.get("date")
    else:
        raw_channels = list(bundle_or_payloads)
        bundle_title = title
        bundle_date = date_str

    if not raw_channels:
        raise ValueError("多频道整合报告至少需要 1 个频道 JSON")

    sections_by_ch: dict[str, dict[str, Any]] = {}
    extra_order: list[str] = []

    for raw in raw_channels:
        unwrapped = unwrap_payload(raw)
        ch, prepared = _prepare_channel_payload(unwrapped, filter_glossary=filter_glossary)
        sec = _build_channel_section(prepared, channel=ch, is_bundle=True)
        sections_by_ch[ch] = sec
        if ch not in cards.CHANNEL_ORDER and ch not in extra_order:
            extra_order.append(ch)

    ordered_keys = [ch for ch in cards.CHANNEL_ORDER if ch in sections_by_ch] + extra_order
    sections = [sections_by_ch[ch] for ch in ordered_keys]

    resolved_date = cards._clean_single_line(
        bundle_date or next((s["date"] for s in sections if s["date"]), "")
    )
    resolved_title = cards._clean_single_line(
        bundle_title or (f"每日深度早读｜{resolved_date}" if resolved_date else "每日深度早读")
    )
    total_deep = sum(s["deep_count"] for s in sections)
    total_quick = sum(s["quick_count"] for s in sections)
    total_glossary = sum(s["glossary_count"] for s in sections)
    sub_parts = [f"{len(sections)} 大独立频道", f"共 {total_deep} 篇深度主菜"]
    if total_quick:
        sub_parts.append(f"{total_quick} 条速览")
    if total_glossary:
        sub_parts.append(f"{total_glossary} 词条百科")
    sub_parts.append("点击顶部频道一键切换")
    subtitle = " · ".join(sub_parts)
    edition_pill = f"每日三频道深度早读 · {resolved_date}" if resolved_date else "每日三频道深度早读"

    # Sticky Channel Switcher tabs
    tabs_html: list[str] = []
    panels_html: list[str] = []
    glossary_by_channel: dict[str, dict[str, dict[str, str]]] = {}

    for i, sec in enumerate(sections):
        ch = sec["channel"]
        is_first = i == 0
        active_cls = " active" if is_first else ""
        selected_str = "true" if is_first else "false"
        hidden_attr = "" if is_first else " hidden"

        tabs_html.append(
            f'<button type="button" class="channel-tab{active_cls}" role="tab" '
            f'id="tab-{_esc(ch)}" aria-controls="panel-{_esc(ch)}" '
            f'aria-selected="{selected_str}" data-channel="{_esc(ch)}">'
            f'<span>{_esc(sec["tab_label"])}</span>'
            f'<span class="ch-count">{sec["deep_count"]}</span>'
            f"</button>"
        )
        panels_html.append(
            f'<div class="channel-panel{active_cls}" role="tabpanel" '
            f'id="panel-{_esc(ch)}" aria-labelledby="tab-{_esc(ch)}" '
            f'data-channel-panel="{_esc(ch)}"{hidden_attr}>'
            f'{sec["inner_html"]}'
            f"</div>"
        )
        glossary_by_channel[ch] = sec["glossary_map"]

    switcher_html = (
        f'<nav class="channel-switcher" role="tablist" aria-label="频道切换">'
        f'{"".join(tabs_html)}'
        f"</nav>"
    )
    body_html = switcher_html + "\n" + "\n".join(panels_html)

    return _wrap_document(
        title=resolved_title,
        meta_desc=f"{resolved_title}：{subtitle}",
        edition_pill=edition_pill,
        subtitle=subtitle,
        active_channel=ordered_keys[0],
        body_html=body_html,
        glossary_payload={"__by_channel__": glossary_by_channel},
    )


def render_html(
    payload: dict[str, Any],
    *,
    channel: str | None = None,
    filter_glossary: bool = True,
) -> str:
    """Render a zero-dependency, single-file interactive magazine HTML reader.
    Automatically dispatches to unified multi-channel mode if `payload` contains `channels`.
    """
    if isinstance(payload, dict) and isinstance(payload.get("channels"), list):
        return render_bundle_html(payload, filter_glossary=filter_glossary)

    unwrapped = unwrap_payload(payload)
    resolved_channel, prepared = _prepare_channel_payload(
        unwrapped, channel=channel, filter_glossary=filter_glossary
    )
    sec = _build_channel_section(prepared, channel=resolved_channel, is_bundle=False)
    is_weekly_doc, _ = _is_weekly_html_payload(prepared)
    if is_weekly_doc:
        period_str = cards._format_weekly_period(prepared) or sec["date"]
        edition_pill = f"每周趋势与判断 · {period_str}" if period_str else "每周趋势与判断"
    else:
        edition_pill = f"每日深度早读 · {sec['date']}" if sec["date"] else "每日深度早读"

    return _wrap_document(
        title=sec["title"],
        meta_desc=f"{sec['title']}：{sec['subtitle']}",
        edition_pill=edition_pill,
        subtitle=sec["subtitle"],
        active_channel=resolved_channel,
        body_html=sec["inner_html"],
        glossary_payload=sec["glossary_map"],
    )


def write_html(
    payload: dict[str, Any],
    output_path: str | Path,
    *,
    channel: str | None = None,
    filter_glossary: bool = True,
) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        render_html(payload, channel=channel, filter_glossary=filter_glossary),
        encoding="utf-8",
    )
    return out


def write_bundle_html(
    bundle_or_payloads: dict[str, Any] | list[dict[str, Any]],
    output_path: str | Path,
    *,
    title: str | None = None,
    date_str: str | None = None,
    filter_glossary: bool = True,
) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        render_bundle_html(
            bundle_or_payloads,
            title=title,
            date_str=date_str,
            filter_glossary=filter_glossary,
        ),
        encoding="utf-8",
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render interactive single-file or unified multi-channel HTML daily reading brief."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--input", help="Path to single-channel or bundle JSON file")
    src.add_argument(
        "--bundle",
        nargs="+",
        metavar="JSON_PATH",
        help="Merge multiple channel JSON files (tech, finance, geopolitics) into one switchable HTML report",
    )
    parser.add_argument("--output", required=True, help="Path to output HTML file")
    parser.add_argument("--channel", choices=("tech", "finance", "geopolitics"), help="Explicit channel for --input")
    parser.add_argument("--title", help="Optional custom title for --bundle report")
    parser.add_argument("--no-filter-glossary", action="store_true", help="Disable stateless glossary filtering")
    args = parser.parse_args()

    filter_g = not args.no_filter_glossary
    if args.bundle:
        payloads = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.bundle]
        out = write_bundle_html(payloads, args.output, title=args.title, filter_glossary=filter_g)
        size_bytes = out.stat().st_size
        print(
            json.dumps(
                {"ok": True, "mode": "bundle", "channels": len(payloads), "output": str(out), "bytes": size_bytes},
                ensure_ascii=False,
            )
        )
    else:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        out = write_html(payload, args.output, channel=args.channel, filter_glossary=filter_g)
        size_bytes = out.stat().st_size
        print(json.dumps({"ok": True, "mode": "single", "output": str(out), "bytes": size_bytes}, ensure_ascii=False))


if __name__ == "__main__":
    main()
