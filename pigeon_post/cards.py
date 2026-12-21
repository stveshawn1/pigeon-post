from __future__ import annotations

import copy
import json
import re
from typing import Any

try:
    from . import glossary
except ImportError:
    import glossary

MAX_CARD_BYTES = 29000  # Feishu hard limit is 30 KB

# (key, label, tag_color)
FIXED_CATEGORIES = [
    ("models", "🧠 模型与前沿", "purple"),
    ("opensource", "🛠️ GitHub 与开源", "green"),
    ("products", "🧩 产品与体验", "blue"),
    ("capital", "💼 资本与行业", "orange"),
    ("wildcards", "✨ 意外发现与反证", "turquoise"),
]

CHANNEL_CATEGORIES: dict[str, list[tuple[str, str, str]]] = {
    "tech": FIXED_CATEGORIES,
    "finance": [
        ("macro", "🏛️ 宏观与央行", "orange"),
        ("markets", "📈 市场与资产", "blue"),
        ("deals", "💼 并购与投融资", "purple"),
        ("policy", "⚖️ 金融监管与风险", "red"),
    ],
    "geopolitics": [
        ("diplomacy", "🌐 大国与外交", "indigo"),
        ("security", "🛡️ 冲突与安全", "red"),
        ("trade_tech", "⚓ 贸易与科技制裁", "orange"),
        ("governance", "🏛️ 选举与国内政治", "blue"),
    ],
}

CHANNEL_DEFAULTS: dict[str, dict[str, str]] = {
    "tech": {
        "name": "AI 与科技创业",
        "tab_label": "🤖 AI 与科技创业",
        "default_title": "AI 与创业早读",
        "header_template": "blue",
    },
    "finance": {
        "name": "经济金融与投资",
        "tab_label": "📈 经济金融投资",
        "default_title": "经济金融与投资早读",
        "header_template": "orange",
    },
    "geopolitics": {
        "name": "国际政治与地缘",
        "tab_label": "🌍 国际政治",
        "default_title": "国际政治与地缘早读",
        "header_template": "indigo",
    },
}

CHANNEL_ORDER: tuple[str, ...] = ("tech", "finance", "geopolitics")


def resolve_channel(payload: dict[str, Any] | None = None, channel: str | None = None) -> str:
    """Resolve channel name ('tech' | 'finance' | 'geopolitics') from explicit arg,
    payload['channel'], or category keys. Raises ValueError for unknown explicit channels.
    """
    if channel is not None:
        ch = str(channel).strip().lower()
        if ch not in CHANNEL_CATEGORIES:
            raise ValueError(f"未知频道: {channel}")
        return ch
    if isinstance(payload, dict):
        raw = payload.get("channel")
        if raw:
            ch = str(raw).strip().lower()
            if ch not in CHANNEL_CATEGORIES:
                raise ValueError(f"未知频道: {raw}")
            return ch
        # Infer from categories if unambiguously finance or geopolitics
        cats = set((payload.get("categories") or {}).keys())
        if cats:
            for candidate in ("finance", "geopolitics"):
                allowed = {k for k, _, _ in CHANNEL_CATEGORIES[candidate]}
                if cats.issubset(allowed):
                    return candidate
    return "tech"


def categories_for_channel(channel: str = "tech") -> list[tuple[str, str, str]]:
    return CHANNEL_CATEGORIES[resolve_channel(channel=channel)]

VALID_TAG_COLORS = {
    "neutral", "blue", "turquoise", "lime", "orange", "violet",
    "indigo", "wathet", "green", "yellow", "red", "purple", "carmine",
}

_STEP2_MAX_QUICK_SIGNALS = 6
_STEP2_MAX_BACKGROUND_CHARS = 42
_STEP2_MAX_TAKE_CHARS = 60
_STEP2_MAX_SO_WHAT_CHARS = 90
_STEP3_MAX_QUICK_SIGNALS = 4

_PROTECTED_MD_RE = re.compile(r"(\[[^\]]+\]\([^)]+\)|\*\*[^*]+\*\*|`[^`]+`|<[^>]+>)")
_MD_LINK_LABEL_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_METRIC_HIGHLIGHT_RE = re.compile(
    r"(?:^|\s)(?:hn|gh|github|ph)\s*[+\-]?\s*[\d,.]+[kKwW万]?[★⭐赞评票]?|"
    r"[★⭐]|"
    r"[\d,.]+[kKwW万]?\s*(?:赞|评|星|stars?|upvotes?|views?|浏览|阅读|转发|点赞)|"
    r"破万星|日涨[\d,.]+|单日[\d,.]+",
    re.IGNORECASE,
)


def _is_metric_highlight(text: str) -> bool:
    return bool(text and _METRIC_HIGHLIGHT_RE.search(text))


def _safe_color(color: str | None, default: str = "blue") -> str:
    return color if color in VALID_TAG_COLORS else default


def _is_safe_http_url(url: str | None) -> bool:
    if not isinstance(url, str):
        return False
    u = url.strip()
    return u.startswith("https://") or u.startswith("http://")


def _md_safe_url(url: str) -> str:
    """Escape parentheses so Feishu Markdown link parser never truncates URLs."""
    return url.strip().replace("(", "%28").replace(")", "%29")


def _clean_single_line(text: str) -> str:
    return " ".join(str(text).split()).strip()


def _clean_multiline(value: Any) -> str:
    """Normalize a multi-paragraph string or list of paragraphs without flattening breaks."""
    if value is None:
        return ""
    if isinstance(value, list):
        paras: list[str] = []
        for entry in value:
            cleaned = _clean_multiline(str(entry))
            if cleaned:
                paras.append(cleaned)
        return "\n\n".join(paras)

    raw = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    blocks = re.split(r"\n{2,}", raw)
    cleaned_blocks: list[str] = []
    for block in blocks:
        lines = [" ".join(line.split()).strip() for line in block.split("\n")]
        lines = [ln for ln in lines if ln]
        if lines:
            cleaned_blocks.append("\n".join(lines))
    return "\n\n".join(cleaned_blocks)


def _truncate_md_text(text: str, max_chars: int) -> str:
    cleaned = _clean_single_line(text)
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[: max_chars - 1].rstrip("，,、；;：:。. ")
    # Avoid leaving an unclosed markdown bold marker after truncation.
    if cut.count("**") % 2 == 1:
        idx = cut.rfind("**")
        cut = (cut[:idx] + cut[idx + 2 :]).rstrip("，,、；;：:。. ")
    return cut + "…"


def _card_size_bytes(card: dict[str, Any]) -> int:
    return len(json.dumps(card, ensure_ascii=False).encode("utf-8"))


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _term_pattern(term: str) -> str:
    escaped = re.escape(term)
    prefix = r"(?<![A-Za-z0-9_])" if _is_ascii_word_char(term[0]) else ""
    suffix = r"(?![A-Za-z0-9_])" if _is_ascii_word_char(term[-1]) else ""
    return f"{prefix}{escaped}{suffix}"


def _build_glossary_index(
    glossary: list[dict[str, Any]] | None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Build casefold lookup and longest-first term list from top-level glossary."""
    if not isinstance(glossary, list):
        return {}, []
    lookup: dict[str, dict[str, Any]] = {}
    ordered: list[str] = []
    for entry in glossary:
        if not isinstance(entry, dict):
            continue
        term = _clean_single_line(entry.get("term", ""))
        if not term:
            continue
        key = term.casefold()
        if key not in lookup:
            lookup[key] = {
                "term": term,
                "full_name": _clean_single_line(entry.get("full_name", "")),
                "one_liner": _clean_single_line(entry.get("one_liner", "")),
                "in_context": _clean_single_line(entry.get("in_context", "")),
                "url": str(entry.get("url", "")).strip() if _is_safe_http_url(entry.get("url")) else "",
            }
            ordered.append(term)
    ordered.sort(key=len, reverse=True)
    return lookup, ordered


def _scan_existing_link_terms(
    text: str,
    glossary_map: dict[str, dict[str, Any]],
    linked_terms: set[str],
) -> None:
    """Mark glossary terms that are already wrapped in markdown links as linked."""
    for match in _MD_LINK_LABEL_RE.finditer(text):
        label = match.group(1).strip().rstrip("↗").strip().casefold()
        if label in glossary_map:
            linked_terms.add(label)


def _inject_glossary_links(
    text: str,
    glossary_map: dict[str, dict[str, Any]],
    sorted_terms: list[str],
    linked_terms: set[str],
    detected_terms: list[str] | None = None,
) -> str:
    """Auto-link first occurrence of glossary terms with URLs in plain text spans."""
    if not text or not glossary_map or not sorted_terms:
        return text

    _scan_existing_link_terms(text, glossary_map, linked_terms)

    all_pattern = re.compile("|".join(_term_pattern(t) for t in sorted_terms), re.IGNORECASE)
    parts = _PROTECTED_MD_RE.split(text)
    seen_detected = {t.casefold() for t in (detected_terms or [])}

    for i in range(0, len(parts), 2):
        seg = parts[i]
        if not seg:
            continue

        def _replace(m: re.Match[str]) -> str:
            matched = m.group(0)
            key = matched.casefold()
            entry = glossary_map.get(key)
            if not entry:
                return matched
            if detected_terms is not None and key not in seen_detected:
                seen_detected.add(key)
                detected_terms.append(entry["term"])
            if entry["url"] and key not in linked_terms:
                linked_terms.add(key)
                return f"[{matched} ↗]({_md_safe_url(entry['url'])})"
            return matched

        parts[i] = all_pattern.sub(_replace, seg)

    return "".join(parts)


def _render_item_panel(
    item: dict[str, Any],
    idx: int,
    cat_color: str,
    glossary_map: dict[str, dict[str, Any]] | None = None,
    sorted_terms: list[str] | None = None,
) -> dict[str, Any]:
    num_str = f"{idx:02d}"
    title = _clean_single_line(item["title"])
    highlight = _clean_single_line(item.get("highlight", ""))
    highlight_color = _safe_color(item.get("highlight_color"), "orange")
    lead_or_summary = _clean_single_line(item.get("lead") or item.get("summary") or "")
    date = _clean_single_line(item.get("date", ""))
    source = _clean_single_line(item.get("source", ""))
    signal = _clean_single_line(item.get("signal", ""))

    linked_terms: set[str] = set()
    detected_terms: list[str] = []
    g_map = glossary_map or {}
    g_terms = sorted_terms or []

    # Ultra-clean collapsed header: ONLY numbered badge + crisp headline.
    # No duplicate highlight tag, no 4-line lead/summary, and no source/date/stars outside the fold.
    header_md = f"<text_tag color='{cat_color}'>{num_str}</text_tag> **{title}**"

    links = item.get("links") or []
    if not links and item.get("url"):
        links = [{"label": source or "原文", "url": item["url"]}]

    body_parts: list[str] = []

    meta_parts = [p for p in (source, date, signal) if p]
    if meta_parts:
        body_parts.append(f"<font color='grey'>{' · '.join(meta_parts)}</font>")

    raw_story = item.get("story")
    story_text = _clean_multiline(raw_story) if raw_story else ""

    if story_text:
        # v3 cohesive narrative layout (anti-fragmentation; no duplicate lead repeating title)
        if g_map:
            story_text = _inject_glossary_links(
                story_text, g_map, g_terms, linked_terms, detected_terms
            )
        body_parts.append(story_text)

        so_what = _clean_multiline(
            item.get("so_what") or item.get("take") or item.get("analysis") or ""
        )
        if so_what:
            if g_map:
                so_what = _inject_glossary_links(
                    so_what, g_map, g_terms, linked_terms, detected_terms
                )
            body_parts.append(f"**冷静判断**\n{so_what}")
    else:
        # Backward-compatible v2 / v1 structured layout
        if lead_or_summary:
            body_parts.append(lead_or_summary)
        background = _clean_single_line(item.get("background") or "")
        why_pick = _clean_single_line(item.get("why_pick") or "")

        raw_facts = item.get("facts")
        if isinstance(raw_facts, list):
            fact_bullets = "\n".join(
                f"• {_clean_single_line(str(f))}" for f in raw_facts if str(f).strip()
            )
        elif raw_facts is not None and str(raw_facts).strip():
            fact_bullets = f"• {_clean_single_line(str(raw_facts))}"
        else:
            fact_bullets = ""

        take = _clean_single_line(
            item.get("so_what") or item.get("take") or item.get("analysis") or ""
        )

        if background:
            body_parts.append(f"**背景**　{background}")
        if why_pick:
            body_parts.append(f"**为什么看**　{why_pick}")
        if fact_bullets:
            body_parts.append(f"**关键事实**\n{fact_bullets}")
        if take:
            body_parts.append(f"**冷静判断**\n{take}")

    # Non-intrusive term quick-lookup hint at bottom of expanded panel
    raw_terms = item.get("terms")
    if isinstance(raw_terms, list) and raw_terms:
        display_terms = [_clean_single_line(str(t)) for t in raw_terms if str(t).strip()]
    else:
        display_terms = detected_terms

    if display_terms:
        dedup_terms: list[str] = []
        seen_t: set[str] = set()
        for t in display_terms:
            k = t.casefold()
            if k not in seen_t:
                seen_t.add(k)
                dedup_terms.append(t)
        body_parts.append(
            f"<font color='grey'>📚 词条速查：{' · '.join(dedup_terms)}（展开卡底百科看白话定义）</font>"
        )

    if len(links) > 1:
        extra = " ｜ ".join(
            f"[{lk.get('label') or '补充链接'} ↗]({_md_safe_url(lk['url'])})" for lk in links[1:]
        )
        body_parts.append(f"<font color='grey'>补充信源：{extra}</font>")

    panel_elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": "\n\n".join(body_parts),
        }
    ]

    if links:
        primary_url = links[0]["url"]
        btn_label = links[0].get("label") or "查看原件"
        panel_elements.append(
            {
                "tag": "button",
                "element_id": f"btn_open_{idx}",
                "type": "primary_text",
                "size": "small",
                "text": {
                    "tag": "plain_text",
                    "content": f"打开原件 · {btn_label} ↗",
                },
                "behaviors": [
                    {
                        "type": "open_url",
                        "default_url": primary_url,
                        "pc_url": primary_url,
                        "ios_url": primary_url,
                        "android_url": primary_url,
                    }
                ],
            }
        )

    return {
        "tag": "collapsible_panel",
        "element_id": f"panel_item_{idx}",
        "expanded": bool(item.get("expanded", False)),
        "background_color": "grey",
        "direction": "vertical",
        "vertical_spacing": "8px",
        "padding": "10px 12px 10px 12px",
        "border": {
            "color": "grey",
            "corner_radius": "8px",
        },
        "header": {
            "title": {
                "tag": "markdown",
                "content": header_md,
            },
            "vertical_align": "top",
            "padding": "2px 2px 2px 2px",
            "icon": {
                "tag": "standard_icon",
                "token": "down-bold_outlined",
                "color": "grey",
            },
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "elements": panel_elements,
    }


def _render_overview(overview: list[Any]) -> str:
    default_colors = ["indigo", "blue", "orange", "turquoise"]
    lines = []
    for i, entry in enumerate(overview):
        if isinstance(entry, dict):
            tag = _clean_single_line(entry.get("tag", f"主线{i+1}"))
            color = _safe_color(entry.get("color"), default_colors[i % len(default_colors)])
            text = _clean_single_line(entry["text"])
            lines.append(f"<text_tag color='{color}'>{tag}</text_tag> {text}")
        else:
            text = _clean_single_line(str(entry))
            lines.append(f"• {text}")
    return "\n".join(lines)


def _render_doc_button(doc_url: str) -> dict[str, Any]:
    clean_url = doc_url.strip()
    return {
        "tag": "button",
        "element_id": "btn_open_doc",
        "type": "primary_filled",
        "size": "medium",
        "width": "fill",
        "text": {
            "tag": "plain_text",
            "content": "📖 打开完整深度版（含交互词条）↗",
        },
        "behaviors": [
            {
                "type": "open_url",
                "default_url": clean_url,
                "pc_url": clean_url,
                "ios_url": clean_url,
                "android_url": clean_url,
            }
        ],
    }


def _render_vchart(chart_data: dict[str, Any]) -> dict[str, Any] | None:
    """Build a strictly mobile-safe Feishu Card 2.0 VChart horizontal bar chart."""
    if not isinstance(chart_data, dict):
        return None
    raw_items = chart_data.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return None

    values: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        label = _clean_single_line(str(entry.get("label", "")))
        val = entry.get("value")
        if label and isinstance(val, (int, float)) and not isinstance(val, bool):
            values.append({"label": label, "value": val})

    if not values:
        return None

    chart_title = _clean_single_line(str(chart_data.get("title", "")))
    chart_spec: dict[str, Any] = {
        "type": "bar",
        "direction": "horizontal",
        "data": {"values": values},
        "xField": "value",
        "yField": "label",
        "label": {"visible": True, "position": "right"},
        "axes": [
            {"orient": "left", "type": "band"},
            {"orient": "bottom", "type": "linear", "min": 0},
        ],
        "bar": {"style": {"cornerRadius": [0, 4, 4, 0]}},
    }
    if chart_title:
        chart_spec["title"] = {"visible": True, "text": chart_title}

    return {
        "tag": "chart",
        "element_id": "chart_daily_signal",
        "aspect_ratio": "16:9",
        "color_theme": "brand",
        "preview": False,
        "chart_spec": chart_spec,
    }


def _render_glossary_panel(glossary: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Render bottom collapsible '📚 本期名词与实体百科' drawer."""
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in glossary:
        if not isinstance(raw, dict):
            continue
        term = _clean_single_line(raw.get("term", ""))
        one_liner = _clean_single_line(raw.get("one_liner", ""))
        if not term or not one_liner:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            {
                "term": term,
                "full_name": _clean_single_line(raw.get("full_name", "")),
                "one_liner": one_liner,
                "in_context": _clean_single_line(raw.get("in_context", "")),
                "url": str(raw.get("url", "")).strip() if _is_safe_http_url(raw.get("url")) else "",
            }
        )

    if not entries:
        return None

    g_blocks: list[str] = []
    for e in entries:
        head = f"**{e['term']}**"
        if e["full_name"]:
            head += f" · {e['full_name']}"
        if e["url"]:
            head += f" [百科 ↗]({_md_safe_url(e['url'])})"
        lines = [head, e["one_liner"]]
        if e["in_context"]:
            lines.append(f"<font color='grey'>关联今日：{e['in_context']}</font>")
        g_blocks.append("\n".join(lines))

    preview_terms = " · ".join(e["term"] for e in entries[:6])
    if len(entries) > 6:
        preview_terms += " …"

    return {
        "tag": "collapsible_panel",
        "element_id": "panel_glossary",
        "expanded": False,
        "background_color": "grey",
        "direction": "vertical",
        "vertical_spacing": "8px",
        "padding": "10px 12px 10px 12px",
        "border": {"color": "grey", "corner_radius": "8px"},
        "header": {
            "title": {
                "tag": "markdown",
                "content": (
                    f"<text_tag color='indigo'>📚 百科</text_tag> **本期名词与实体百科（{len(entries)} 词）**\n"
                    f"<font color='grey'>{preview_terms}</font>"
                ),
            },
            "vertical_align": "center",
            "padding": "2px 2px 2px 2px",
            "icon": {
                "tag": "standard_icon",
                "token": "down-bold_outlined",
                "color": "grey",
            },
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "elements": [{"tag": "markdown", "content": "\n\n".join(g_blocks)}],
    }


def _assemble_daily_card(
    payload: dict[str, Any],
    *,
    channel: str | None = None,
) -> dict[str, Any]:
    resolved_channel = resolve_channel(payload, channel)
    cat_defs = CHANNEL_CATEGORIES[resolved_channel]
    ch_meta = CHANNEL_DEFAULTS[resolved_channel]

    date_str = payload["date"]
    title = payload.get("title") or f"{ch_meta['default_title']}｜{date_str}"
    editor_note = _clean_single_line(payload.get("editor_note") or "")
    overview: list[Any] = payload.get("overview") or []
    categories: dict[str, list[dict[str, Any]]] = payload.get("categories") or {}
    quick_signals: list[dict[str, Any]] = payload.get("quick_signals") or []
    glossary_entries: list[dict[str, Any]] = payload.get("glossary") or []
    chart_data: dict[str, Any] | None = payload.get("chart_data")
    doc_url: str = str(payload.get("doc_url") or "").strip()
    coverage_note: str = _clean_single_line(payload.get("coverage_note") or "")

    glossary_map, sorted_terms = _build_glossary_index(glossary_entries)

    deep_count = sum(len(categories.get(k) or []) for k, _, _ in cat_defs)
    quick_count = len(quick_signals)
    if payload.get("subtitle"):
        subtitle = payload["subtitle"]
    else:
        sub_parts = [f"{deep_count} 条精选深读"]
        if quick_count:
            sub_parts.append(f"{quick_count} 条快讯")
        if glossary_map:
            sub_parts.append(f"{len(glossary_map)} 词条百科")
        sub_parts.append("点击卡片展开")
        subtitle = " · ".join(sub_parts)

    header: dict[str, Any] = {
        "template": payload.get("header_template") or ch_meta["header_template"],
        "title": {"tag": "plain_text", "content": title},
        "subtitle": {"tag": "plain_text", "content": subtitle},
    }
    if payload.get("badge"):
        header["text_tag_list"] = [
            {
                "tag": "text_tag",
                "element_id": "tag_badge",
                "text": {"tag": "plain_text", "content": payload["badge"]},
                "color": "turquoise",
            }
        ]

    elements: list[dict[str, Any]] = []

    # 1a. Optional quiet plain-text editorial note (preferred over abstract 2-char overview tags)
    if editor_note:
        elements.append({"tag": "markdown", "content": editor_note})

    # 1b. Legacy scannable Overview (omitted cleanly with zero blank space when absent)
    if overview:
        elements.append({"tag": "markdown", "content": _render_overview(overview)})

    # 1c. Direct link button to Feishu cloud doc (if provided)
    if _is_safe_http_url(doc_url):
        elements.append(_render_doc_button(doc_url))

    # 1d. Mobile-safe VChart summary visualization (if provided)
    if chart_data:
        chart_elem = _render_vchart(chart_data)
        if chart_elem is not None:
            elements.append(chart_elem)

    # 2. Channel-specific Fixed Categories ("分" — hide empty categories; avoid dangling top hr)
    item_idx = 1
    for cat_key, cat_label, cat_color in cat_defs:
        items = categories.get(cat_key) or []
        if not items:
            continue
        if elements:
            elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "markdown",
                "content": f"<text_tag color='{cat_color}'>{cat_label} · {len(items)}</text_tag>",
            }
        )
        for item in items:
            elements.append(
                _render_item_panel(item, item_idx, cat_color, glossary_map, sorted_terms)
            )
            item_idx += 1

    # 3. Quick signals collapsible drawer (6–10 compact items supported; full proper nouns preserved)
    if quick_signals:
        if elements:
            elements.append({"tag": "hr"})
        q_lines = []
        preview_topics = []
        for q in quick_signals:
            status = _clean_single_line(q.get("status", "快讯/未核原件"))
            is_verified = "已核" in status and "未核" not in status
            st_color = "green" if is_verified else "neutral"
            short_status = "已核" if is_verified else "未核快讯"
            subject = _clean_single_line(q.get("subject", ""))
            text = _clean_single_line(q["text"])
            if subject:
                preview_topics.append(subject)
                body = f"**{subject}**：{text}"
            else:
                body = text
            line = f"<text_tag color='{st_color}'>{short_status}</text_tag> {body}"
            if q.get("url"):
                line += f" [原文 ↗]({_md_safe_url(q['url'])})"
            q_lines.append(line)

        preview_hint = " / ".join(preview_topics[:5]) if preview_topics else "点击展开查看补充线索"
        elements.append(
            {
                "tag": "collapsible_panel",
                "element_id": "panel_quick_signals",
                "expanded": False,
                "background_color": "grey",
                "direction": "vertical",
                "vertical_spacing": "8px",
                "padding": "10px 12px 10px 12px",
                "border": {"color": "grey", "corner_radius": "8px"},
                "header": {
                    "title": {
                        "tag": "markdown",
                        "content": (
                            f"<text_tag color='neutral'>⚡ 速览</text_tag> **其余 {len(quick_signals)} 条值得留意**\n"
                            f"<font color='grey'>{preview_hint}</font>"
                        ),
                    },
                    "vertical_align": "center",
                    "padding": "2px 2px 2px 2px",
                    "icon": {
                        "tag": "standard_icon",
                        "token": "down-bold_outlined",
                        "color": "grey",
                    },
                    "icon_position": "right",
                    "icon_expanded_angle": -180,
                },
                "elements": [
                    {"tag": "markdown", "content": "\n\n".join(q_lines)}
                ],
            }
        )

    # 4. Non-intrusive bottom glossary collapsible drawer
    if glossary_entries:
        glossary_panel = _render_glossary_panel(glossary_entries)
        if glossary_panel is not None:
            if elements and not quick_signals:
                elements.append({"tag": "hr"})
            elements.append(glossary_panel)

    # 5. Quiet footer
    if coverage_note:
        elements.append(
            {
                "tag": "markdown",
                "content": f"<font color='grey'>{coverage_note}</font>",
            }
        )

    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "default",
        },
        "header": header,
        "body": {
            "direction": "vertical",
            "vertical_spacing": "10px",
            "padding": "12px 12px 12px 12px",
            "elements": elements,
        },
    }


def _compress_step1(payload: dict[str, Any]) -> dict[str, Any]:
    """Step 1 compression: drop extra links[1:] and trim v1/v2 facts to at most 2 bullets.
    Never touches v3 `story` narrative.
    """
    compressed = copy.deepcopy(payload)
    for items in (compressed.get("categories") or {}).values():
        if not isinstance(items, list):
            continue
        for item in items:
            links = item.get("links")
            if isinstance(links, list) and len(links) > 1:
                item["links"] = links[:1]
            facts = item.get("facts")
            if isinstance(facts, list) and len(facts) > 2:
                item["facts"] = facts[:2]
    return compressed


def _compress_step2(payload: dict[str, Any]) -> dict[str, Any]:
    """Step 2 compression: cap quick_signals at 6, shorten auxiliary fields and glossary context.
    Never touches v3 `story` narrative.
    """
    compressed = copy.deepcopy(payload)
    quick_signals = compressed.get("quick_signals")
    if isinstance(quick_signals, list) and len(quick_signals) > _STEP2_MAX_QUICK_SIGNALS:
        compressed["quick_signals"] = quick_signals[:_STEP2_MAX_QUICK_SIGNALS]
    for items in (compressed.get("categories") or {}).values():
        if not isinstance(items, list):
            continue
        for item in items:
            if item.get("background"):
                item["background"] = _truncate_md_text(
                    str(item["background"]), _STEP2_MAX_BACKGROUND_CHARS
                )
            if item.get("so_what"):
                item["so_what"] = _truncate_md_text(
                    str(item["so_what"]), _STEP2_MAX_SO_WHAT_CHARS
                )
            if item.get("take"):
                item["take"] = _truncate_md_text(
                    str(item["take"]), _STEP2_MAX_TAKE_CHARS
                )
            elif item.get("analysis"):
                item["analysis"] = _truncate_md_text(
                    str(item["analysis"]), _STEP2_MAX_TAKE_CHARS
                )
    glossary = compressed.get("glossary")
    if isinstance(glossary, list):
        for entry in glossary:
            if isinstance(entry, dict) and "in_context" in entry:
                entry.pop("in_context", None)
    return compressed


def _compress_step3(payload: dict[str, Any]) -> dict[str, Any]:
    """Step 3 compression (v3 safety net): drop optional chart, compact glossary & quick_signals.
    Still never destroys v3 `story` core narrative.
    """
    compressed = copy.deepcopy(payload)
    compressed.pop("chart_data", None)
    quick_signals = compressed.get("quick_signals")
    if isinstance(quick_signals, list) and len(quick_signals) > _STEP3_MAX_QUICK_SIGNALS:
        compressed["quick_signals"] = quick_signals[:_STEP3_MAX_QUICK_SIGNALS]
    glossary = compressed.get("glossary")
    if isinstance(glossary, list):
        for entry in glossary:
            if isinstance(entry, dict):
                entry.pop("full_name", None)
                entry.pop("in_context", None)
    return compressed


def build_daily_card(
    payload: dict[str, Any],
    *,
    channel: str | None = None,
    filter_glossary: bool = True,
) -> dict[str, Any]:
    resolved_channel = resolve_channel(payload, channel)
    working_payload = payload
    if filter_glossary and payload.get("glossary"):
        kept, dropped = glossary.filter_glossary(
            None, payload, channel=resolved_channel, ignore_seen=True
        )
        if dropped:
            working_payload = glossary.strip_dropped_terms_from_payload(
                payload, kept, dropped
            )

    card = _assemble_daily_card(working_payload, channel=resolved_channel)
    size_bytes = _card_size_bytes(card)
    if size_bytes <= MAX_CARD_BYTES:
        return card

    step1_payload = _compress_step1(working_payload)
    card = _assemble_daily_card(step1_payload, channel=resolved_channel)
    size_bytes = _card_size_bytes(card)
    if size_bytes <= MAX_CARD_BYTES:
        return card

    step2_payload = _compress_step2(step1_payload)
    card = _assemble_daily_card(step2_payload, channel=resolved_channel)
    size_bytes = _card_size_bytes(card)
    if size_bytes <= MAX_CARD_BYTES:
        return card

    step3_payload = _compress_step3(step2_payload)
    card = _assemble_daily_card(step3_payload, channel=resolved_channel)
    size_bytes = _card_size_bytes(card)
    if size_bytes <= MAX_CARD_BYTES:
        return card

    raise ValueError(f"Card JSON too large: {size_bytes} bytes > {MAX_CARD_BYTES} limit")


def _build_channel_switcher_bar(
    available_channels: list[str],
    active_channel: str,
    bundle_id: str,
) -> dict[str, Any]:
    """Build a compact 3-column Feishu Card 2.0 callback button bar for instant channel switching."""
    short_labels = {
        "tech": "🤖 AI与创业",
        "finance": "📈 经济金融",
        "geopolitics": "🌍 国际政治",
    }
    cols: list[dict[str, Any]] = []
    for ch in available_channels:
        is_active = ch == active_channel
        label = short_labels.get(ch, CHANNEL_DEFAULTS.get(ch, {}).get("label", ch))
        cols.append(
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "elements": [
                    {
                        "tag": "button",
                        "element_id": f"btn_ch_{ch}",
                        "type": "primary" if is_active else "default",
                        "size": "small",
                        "width": "fill",
                        "text": {
                            "tag": "plain_text",
                            "content": label,
                        },
                        "behaviors": [
                            {
                                "type": "callback",
                                "value": {
                                    "action": "switch_brief_channel",
                                    "bundle_id": bundle_id,
                                    "channel": ch,
                                },
                            }
                        ],
                    }
                ],
            }
        )
    return {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "default",
        "horizontal_spacing": "small",
        "columns": cols,
    }


def build_switchable_card(
    channels_map: dict[str, dict[str, Any]],
    *,
    active_channel: str = "tech",
    bundle_id: str = "latest",
    filter_glossary: bool = True,
) -> dict[str, Any]:
    """Build ONE Feishu Card JSON 2.0 showing `active_channel` with top callback tabs to switch channels."""
    ordered = [ch for ch in ("tech", "finance", "geopolitics") if ch in channels_map]
    for ch in channels_map:
        if ch not in ordered:
            ordered.append(ch)
    if not ordered:
        raise ValueError("channels_map cannot be empty")
    if active_channel not in channels_map:
        active_channel = ordered[0]

    payload = copy.deepcopy(channels_map[active_channel])
    card = build_daily_card(payload, channel=active_channel, filter_glossary=filter_glossary)
    if len(ordered) > 1:
        switcher = _build_channel_switcher_bar(ordered, active_channel, bundle_id)
        card["body"]["elements"].insert(0, switcher)
        if _card_size_bytes(card) > MAX_CARD_BYTES:
            for fn in (_compress_step1, _compress_step2, _compress_step3):
                payload = fn(payload)
                card = _assemble_daily_card(payload, channel=active_channel)
                card["body"]["elements"].insert(0, switcher)
                if _card_size_bytes(card) <= MAX_CARD_BYTES:
                    break
        if _card_size_bytes(card) > MAX_CARD_BYTES:
            raise ValueError(
                f"Switchable card JSON too large: {_card_size_bytes(card)} bytes > {MAX_CARD_BYTES}"
            )
    return card


def build_evening_card(payload: dict[str, Any]) -> dict[str, Any]:
    date_str = payload["date"]
    evening_payload = dict(payload)
    evening_payload.setdefault("title", f"AI 与创业晚间增量｜{date_str}")
    evening_payload.setdefault("header_template", "indigo")
    evening_payload.setdefault("subtitle", "只看新增与后续进展")
    return build_daily_card(evening_payload)


WEEKLY_FIELDS = (
    ("who_uses", "使用场景"),
    ("need", "需求判断"),
    ("why_now", "为什么是现在"),
    ("alternative", "换用理由"),
    ("business", "获客与收费"),
    ("missing_evidence", "证据缺口"),
    ("takeaway", "给你的启发"),
    ("why_try", "亲手试试"),
)


def weekly_details(pick):
    lines = [
        f"**{label}**　{_clean_single_line(pick[key])}"
        for key, label in WEEKLY_FIELDS if pick.get(key)
    ]
    links = []
    for source in pick.get("sources", []):
        url = source["url"]
        if not url.startswith("https://"):
            raise ValueError("资料链接必须使用 HTTPS")
        links.append(f"[{source['label']}]({url})")
    if links:
        lines.append(" · ".join(links))
    return "\n\n".join(lines)


def _is_weekly_v2_payload(payload: dict[str, Any]) -> bool:
    return bool(
        payload.get("schema_version") == 2
        or payload.get("threads")
        or payload.get("discoveries")
        or payload.get("watchlist")
        or payload.get("watch_next_week")
        or payload.get("revisions")
    )


def _format_weekly_period(payload: dict[str, Any]) -> str:
    period = payload.get("period")
    if isinstance(period, dict):
        start = _clean_single_line(period.get("start", ""))
        end = _clean_single_line(period.get("end", ""))
        if start and end:
            if len(start) == 10 and len(end) == 10 and start[:4] == end[:4]:
                return f"{start[5:]} 至 {end[5:]}"
            return f"{start} 至 {end}"
    return _clean_single_line(payload.get("date", ""))


def _extract_weekly_sources(item: dict[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for field in ("sources", "links"):
        raw = item.get(field)
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, dict):
                    continue
                url = str(entry.get("url", "")).strip()
                if not _is_safe_http_url(url) or url in seen:
                    continue
                seen.add(url)
                label = _clean_single_line(entry.get("label") or "原件")
                out.append((label, url))
    raw_url = str(item.get("url", "")).strip()
    if raw_url and _is_safe_http_url(raw_url) and raw_url not in seen:
        out.insert(0, (_clean_single_line(item.get("source") or item.get("name") or "原件"), raw_url))
    return out


def _build_weekly_v2_card_once(
    payload: dict[str, Any],
    *,
    compact_level: int = 0,
) -> dict[str, Any]:
    date_str = _clean_single_line(payload.get("date", ""))
    period_str = _format_weekly_period(payload)
    title = _clean_single_line(payload.get("title") or f"每周趋势与判断｜{period_str or date_str}")
    editor_note = _clean_multiline(payload.get("editor_note") or "")
    threads: list[dict[str, Any]] = [t for t in (payload.get("threads") or []) if isinstance(t, dict)]
    discoveries: list[dict[str, Any]] = [
        d for d in (list(payload.get("discoveries") or []) + list(payload.get("picks") or [])) if isinstance(d, dict)
    ]
    revisions: list[dict[str, Any]] = [r for r in (payload.get("revisions") or []) if isinstance(r, dict)]
    watchlist: list[Any] = list(payload.get("watchlist") or payload.get("watch_next_week") or [])
    raw_glossary: list[dict[str, Any]] = payload.get("glossary") or []
    glossary_map, sorted_terms = _build_glossary_index(raw_glossary)
    coverage_note = _clean_single_line(payload.get("coverage_note") or "")
    doc_url = str(payload.get("doc_url") or "").strip()

    subtitle = _clean_single_line(payload.get("subtitle") or "")
    if not subtitle:
        parts: list[str] = []
        if threads:
            parts.append(f"{len(threads)} 条本周主线")
        if discoveries:
            parts.append(f"{len(discoveries)} 个高热新项目")
        if watchlist:
            parts.append(f"{len(watchlist)} 项下周观察")
        if glossary_map:
            parts.append(f"{len(glossary_map)} 词条百科")
        parts.append("点击标题展开")
        subtitle = " · ".join(parts)

    elements: list[dict[str, Any]] = []

    if editor_note:
        note_text = _inject_glossary_links(editor_note, glossary_map, sorted_terms, set())
        elements.append({"tag": "markdown", "content": note_text})
        elements.append({"tag": "hr"})

    chart_el = _render_vchart(payload.get("chart_data"))
    if chart_el is not None:
        elements.append(chart_el)
        elements.append({"tag": "hr"})

    # Section 1: Cross-day structural threads
    thread_colors = ["indigo", "purple", "blue", "orange"]
    if threads:
        elements.append(
            {
                "tag": "markdown",
                "content": f"<text_tag color='indigo'>🧭 本周结构性主线 · {len(threads)}</text_tag>",
            }
        )
        for idx, th in enumerate(threads, 1):
            num_str = f"{idx:02d}"
            t_color = _safe_color(th.get("color"), thread_colors[(idx - 1) % len(thread_colors)])
            t_title = _clean_single_line(th.get("title") or th.get("name") or f"主线 {idx}")
            header_md = f"<text_tag color='{t_color}'>{num_str}</text_tag> **{t_title}**"

            linked_terms: set[str] = set()
            detected_terms: list[str] = []
            body_parts: list[str] = []

            scope_bits = [
                _clean_single_line(th.get("scope") or th.get("domain") or ""),
                _clean_single_line(th.get("timeframe") or ""),
                _clean_single_line(th.get("signal") or ""),
            ]
            scope_line = " · ".join(b for b in scope_bits if b)
            if scope_line:
                body_parts.append(f"<font color='grey'>{scope_line}</font>")

            lead = _clean_single_line(th.get("lead") or th.get("summary") or "")
            if lead:
                lead_linked = _inject_glossary_links(lead, glossary_map, sorted_terms, linked_terms, detected_terms)
                body_parts.append(f"**核心变化**　{lead_linked}")

            story = _clean_multiline(th.get("story") or "")
            if story:
                if compact_level >= 3 and len(story) > 220:
                    story = _truncate_md_text(story, 220)
                elif compact_level >= 2 and len(story) > 340:
                    story = _truncate_md_text(story, 340)
                story_linked = _inject_glossary_links(story, glossary_map, sorted_terms, linked_terms, detected_terms)
                body_parts.append(story_linked)

            assessment = _clean_multiline(th.get("assessment") or th.get("so_what") or th.get("take") or "")
            if assessment:
                if compact_level >= 2 and len(assessment) > 140:
                    assessment = _truncate_md_text(assessment, 140)
                ass_linked = _inject_glossary_links(assessment, glossary_map, sorted_terms, linked_terms, detected_terms)
                body_parts.append(f"**为什么重要**\n{ass_linked}")

            counterpoint = _clean_multiline(th.get("counterpoint") or th.get("risk") or "")
            if counterpoint:
                if compact_level >= 3 and len(counterpoint) > 90:
                    counterpoint = _truncate_md_text(counterpoint, 90)
                elif compact_level >= 2 and len(counterpoint) > 120:
                    counterpoint = _truncate_md_text(counterpoint, 120)
                cp_linked = _inject_glossary_links(counterpoint, glossary_map, sorted_terms, linked_terms, detected_terms)
                body_parts.append(f"**反例与边界**\n{cp_linked}")

            # Inline term quick chips if present
            raw_terms = th.get("terms") or detected_terms
            if isinstance(raw_terms, list) and raw_terms and compact_level < 2:
                term_links: list[str] = []
                seen_t: set[str] = set()
                for t in raw_terms:
                    ct = _clean_single_line(str(t))
                    if not ct or ct.casefold() in seen_t:
                        continue
                    seen_t.add(ct.casefold())
                    g_ent = glossary_map.get(ct.casefold())
                    if g_ent and g_ent.get("url"):
                        term_links.append(f"[{g_ent['term']} ↗]({_md_safe_url(g_ent['url'])})")
                    elif g_ent:
                        term_links.append(f"**{g_ent['term']}**")
                if term_links:
                    body_parts.append(f"<font color='grey'>📚 词条：{' · '.join(term_links)}</font>")

            sources = _extract_weekly_sources(th)
            if sources:
                src_md = " · ".join(f"[{lbl} ↗]({_md_safe_url(u)})" for lbl, u in sources[:5])
                body_parts.append(f"<font color='grey'>证据来源：{src_md}</font>")

            panel_elements: list[dict[str, Any]] = [
                {"tag": "markdown", "content": "\n\n".join(body_parts)}
            ]
            if sources:
                primary_lbl, primary_url = sources[0]
                panel_elements.append(
                    {
                        "tag": "button",
                        "element_id": f"weekly_thread_btn_{idx}",
                        "type": "primary_text",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": f"打开核心原件 · {primary_lbl} ↗"},
                        "behaviors": [
                            {
                                "type": "open_url",
                                "default_url": primary_url,
                                "pc_url": primary_url,
                                "ios_url": primary_url,
                                "android_url": primary_url,
                            }
                        ],
                    }
                )

            elements.append(
                {
                    "tag": "collapsible_panel",
                    "element_id": f"weekly_thread_{idx}",
                    "expanded": bool(th.get("expanded", False)),
                    "background_color": "grey",
                    "direction": "vertical",
                    "vertical_spacing": "8px",
                    "padding": "10px 12px 10px 12px",
                    "border": {"color": "grey", "corner_radius": "8px"},
                    "header": {
                        "title": {"tag": "markdown", "content": header_md},
                        "vertical_align": "top",
                        "padding": "2px 2px 2px 2px",
                        "icon": {"tag": "standard_icon", "token": "down-bold_outlined", "color": "grey"},
                        "icon_position": "right",
                        "icon_expanded_angle": -180,
                    },
                    "elements": panel_elements,
                }
            )

    # Section 2: Curated high-traction discoveries / standout projects
    if discoveries:
        if threads:
            elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "markdown",
                "content": f"<text_tag color='green'>🛠️ 本周高热新项目 · {len(discoveries)}</text_tag>",
            }
        )
        for idx, item in enumerate(discoveries, 1):
            num_str = f"{idx:02d}"
            name = _clean_single_line(item.get("name") or item.get("title") or f"项目 {idx}")
            hook = _clean_single_line(item.get("title") or "") if item.get("name") and item.get("title") and item.get("title") != item.get("name") else ""
            header_title = f"{name}：{hook}" if hook else name
            header_md = f"<text_tag color='green'>{num_str}</text_tag> **{header_title}**"

            linked_terms = set()
            body_parts = []
            meta_bits = [
                _clean_single_line(item.get("source") or ""),
                _clean_single_line(item.get("date") or ""),
                _clean_single_line(item.get("signal") or item.get("meta") or ""),
            ]
            meta_line = " · ".join(b for b in meta_bits if b)
            if meta_line:
                body_parts.append(f"<font color='grey'>{meta_line}</font>")

            summary = _clean_single_line(item.get("summary") or item.get("lead") or "")
            story = _clean_multiline(item.get("story") or "")
            if story:
                if compact_level >= 3 and len(story) > 200:
                    story = _truncate_md_text(story, 200)
                if summary and summary not in story:
                    body_parts.append(_inject_glossary_links(summary, glossary_map, sorted_terms, linked_terms))
                body_parts.append(_inject_glossary_links(story, glossary_map, sorted_terms, linked_terms))
            elif summary:
                body_parts.append(_inject_glossary_links(summary, glossary_map, sorted_terms, linked_terms))

            so_what = _clean_multiline(item.get("so_what") or item.get("take") or item.get("analysis") or "")
            if so_what:
                if compact_level >= 2 and len(so_what) > 120:
                    so_what = _truncate_md_text(so_what, 120)
                body_parts.append(f"**冷静判断**\n{_inject_glossary_links(so_what, glossary_map, sorted_terms, linked_terms)}")

            try_it = _clean_single_line(item.get("try_it") or item.get("why_try") or "")
            if try_it and compact_level < 3:
                if compact_level >= 2 and len(try_it) > 80:
                    try_it = _truncate_md_text(try_it, 80)
                body_parts.append(f"**上手看点**　{try_it}")

            sources = _extract_weekly_sources(item)
            if len(sources) > 1:
                extra_md = " · ".join(f"[{lbl} ↗]({_md_safe_url(u)})" for lbl, u in sources[1:4])
                body_parts.append(f"<font color='grey'>相关资料：{extra_md}</font>")

            panel_elements = [{"tag": "markdown", "content": "\n\n".join(body_parts)}]
            if sources:
                primary_lbl, primary_url = sources[0]
                panel_elements.append(
                    {
                        "tag": "button",
                        "element_id": f"weekly_disc_btn_{idx}",
                        "type": "primary_text",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": f"打开原页 · {name} ↗"},
                        "behaviors": [
                            {
                                "type": "open_url",
                                "default_url": primary_url,
                                "pc_url": primary_url,
                                "ios_url": primary_url,
                                "android_url": primary_url,
                            }
                        ],
                    }
                )

            elements.append(
                {
                    "tag": "collapsible_panel",
                    "element_id": f"weekly_pick_{idx}",
                    "expanded": bool(item.get("expanded", False)),
                    "background_color": "grey",
                    "direction": "vertical",
                    "vertical_spacing": "8px",
                    "padding": "10px 12px 10px 12px",
                    "border": {"color": "grey", "corner_radius": "8px"},
                    "header": {
                        "title": {"tag": "markdown", "content": header_md},
                        "vertical_align": "top",
                        "padding": "2px 2px 2px 2px",
                        "icon": {"tag": "standard_icon", "token": "down-bold_outlined", "color": "grey"},
                        "icon_position": "right",
                        "icon_expanded_angle": -180,
                    },
                    "elements": panel_elements,
                }
            )

    # Section 3: Judgement revisions (optional, hidden if empty)
    if revisions and compact_level < 3:
        elements.append({"tag": "hr"})
        rev_lines = ["<text_tag color='orange'>🔄 本周修正的判断</text_tag>"]
        for r in revisions:
            topic = _clean_single_line(r.get("topic") or r.get("title") or "")
            shift = _clean_single_line(r.get("shift") or r.get("new_view") or "")
            ev = _clean_single_line(r.get("evidence") or "")
            line = f"• **{topic}**：{shift}" if topic else f"• {shift}"
            if ev:
                line += f"（{ev}）"
            rev_lines.append(line)
        elements.append({"tag": "markdown", "content": "\n".join(rev_lines)})

    # Section 4: Next-week watchlist (2-4 concrete signals/questions)
    if watchlist:
        elements.append({"tag": "hr"})
        w_lines = ["<text_tag color='blue'>🔭 下周看什么</text_tag>"]
        max_watch = 3 if compact_level >= 2 else 5
        for w in watchlist[:max_watch]:
            if isinstance(w, dict):
                w_title = _clean_single_line(w.get("title") or w.get("topic") or "")
                w_detail = _clean_single_line(w.get("detail") or w.get("question") or w.get("text") or "")
                w_url = str(w.get("url") or "").strip()
                link_suffix = f" [追踪 ↗]({_md_safe_url(w_url)})" if _is_safe_http_url(w_url) and compact_level < 2 else ""
                if w_title and w_detail:
                    w_lines.append(f"• **{w_title}**：{w_detail}{link_suffix}")
                else:
                    w_lines.append(f"• {w_title or w_detail}{link_suffix}")
            else:
                w_lines.append(f"• {_clean_single_line(str(w))}")
        elements.append({"tag": "markdown", "content": "\n".join(w_lines)})

    # Section 5: Deduplicated glossary drawer
    if raw_glossary:
        glossary_panel = _render_glossary_panel(raw_glossary)
        if glossary_panel is not None:
            elements.append({"tag": "hr"})
            elements.append(glossary_panel)

    if doc_url and _is_safe_http_url(doc_url):
        elements.append(_render_doc_button(doc_url))

    if coverage_note:
        elements.append({"tag": "markdown", "content": f"<font color='grey'>{coverage_note}</font>"})

    return {
        "schema": "2.0",
        "config": {"update_multi": True, "width_mode": "default"},
        "header": {
            "template": payload.get("header_template", "indigo"),
            "title": {"tag": "plain_text", "content": title},
            "subtitle": {"tag": "plain_text", "content": subtitle},
        },
        "body": {
            "direction": "vertical",
            "vertical_spacing": "10px",
            "padding": "12px 12px 12px 12px",
            "elements": elements,
        },
    }


def build_weekly_card(payload: dict[str, Any]) -> dict[str, Any]:
    if _is_weekly_v2_payload(payload):
        card = _build_weekly_v2_card_once(payload, compact_level=0)
        if _card_size_bytes(card) > MAX_CARD_BYTES:
            for lvl in (1, 2, 3):
                card = _build_weekly_v2_card_once(payload, compact_level=lvl)
                if _card_size_bytes(card) <= MAX_CARD_BYTES:
                    break
        if _card_size_bytes(card) > MAX_CARD_BYTES:
            raise ValueError(
                f"Weekly card JSON too large: {_card_size_bytes(card)} bytes > {MAX_CARD_BYTES} limit"
            )
        return card

    # Legacy v1 weekly format (preserved for backward compatibility with examples/weekly.json)
    date_str = payload["date"]
    title = payload.get("title") or f"每周产品与生态观察｜{date_str}"
    overview: list[Any] = payload.get("overview") or []
    picks: list[dict[str, Any]] = payload.get("picks") or []
    coverage_note: str = _clean_single_line(payload.get("coverage_note") or "")

    subtitle = payload.get("subtitle") or f"精选 {len(picks)} 家最值得亲试 · 点击展开详情"

    elements: list[dict[str, Any]] = []
    if overview:
        elements.append({"tag": "markdown", "content": _render_overview(overview)})
        elements.append({"tag": "hr"})

    signals = payload.get("signals", [])
    if signals:
        observations = ["**本周创业信号**"]
        for signal in signals:
            observations.append(f"**{signal['title']}**　{signal['evidence']}\n{signal['question']}")
        elements.append({"tag": "markdown", "content": "\n\n".join(observations)})
        elements.append({"tag": "hr"})

    for idx, pick in enumerate(picks, 1):
        num_str = f"{idx:02d}"
        name = _clean_single_line(pick["name"])
        highlight = _clean_single_line(pick.get("highlight", ""))
        meta = _clean_single_line(pick.get("meta", ""))
        summary = _clean_single_line(pick["summary"])
        url = pick["url"].strip()

        line1 = f"<text_tag color='indigo'>{num_str}</text_tag> **{name}**"
        if highlight:
            line1 += f" <text_tag color='purple'>{highlight}</text_tag>"
        header_lines = [line1, summary]
        if meta:
            header_lines.append(f"<font color='grey'>{meta}</font>")

        body_md = weekly_details(pick)
        elements.append(
            {
                "tag": "collapsible_panel",
                "element_id": f"weekly_pick_{idx}",
                "expanded": bool(pick.get("expanded", False)),
                "background_color": "grey",
                "direction": "vertical",
                "vertical_spacing": "8px",
                "padding": "10px 12px 10px 12px",
                "border": {"color": "grey", "corner_radius": "8px"},
                "header": {
                    "title": {"tag": "markdown", "content": "\n".join(header_lines)},
                    "vertical_align": "top",
                    "padding": "2px 2px 2px 2px",
                    "icon": {"tag": "standard_icon", "token": "down-bold_outlined", "color": "grey"},
                    "icon_position": "right",
                    "icon_expanded_angle": -180,
                },
                "elements": [
                    {"tag": "markdown", "content": body_md},
                    {
                        "tag": "button",
                        "element_id": f"weekly_btn_{idx}",
                        "type": "primary_text",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": f"打开原页 · {name} ↗"},
                        "behaviors": [
                            {
                                "type": "open_url",
                                "default_url": url,
                                "pc_url": url,
                                "ios_url": url,
                                "android_url": url,
                            }
                        ],
                    },
                ],
            }
        )

    footer_parts = ["校友/批次归属、首次看到与实际发布日严格区分"]
    if coverage_note:
        footer_parts.append(coverage_note)
    elements.append({"tag": "markdown", "content": f"<font color='grey'>{' ｜ '.join(footer_parts)}</font>"})

    card = {
        "schema": "2.0",
        "config": {"update_multi": True, "width_mode": "default"},
        "header": {
            "template": payload.get("header_template", "indigo"),
            "title": {"tag": "plain_text", "content": title},
            "subtitle": {"tag": "plain_text", "content": subtitle},
        },
        "body": {
            "direction": "vertical",
            "vertical_spacing": "10px",
            "padding": "12px 12px 12px 12px",
            "elements": elements,
        },
    }

    size_bytes = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
    if size_bytes > MAX_CARD_BYTES:
        raise ValueError(f"Weekly card JSON too large: {size_bytes} bytes > {MAX_CARD_BYTES} limit")
    return card
