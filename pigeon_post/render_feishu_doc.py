from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

try:
    from . import cards, feishu
except ImportError:
    import cards
    import feishu

_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_INLINE_MD_RE = re.compile(r"(\[[^\]]+\]\([^)]+\)|`[^`]+`|\*\*[^*]+\*\*)")
_ORDERED_LINE_RE = re.compile(r"^\s*\d+[.)、]\s+(.*)$")
_UNORDERED_LINE_RE = re.compile(r"^\s*(?:[-*•])\s+(.*)$")
_SCOPE_RE = re.compile(r"\b(?:docx|drive|wiki|docs):[a-zA-Z0-9:_-]+\b")
_APPLY_URL_RE = re.compile(r"https://open\.(?:feishu\.cn|larksuite\.com)/[^\s\"'<>)\]]+")


def _xml_esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


def _safe_url(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    u = url.strip()
    return u if _SAFE_URL_RE.match(u) else ""


def _inline_md_to_xml(text: str) -> str:
    """Convert lightweight Markdown inline tokens to valid Feishu DocxXML inline tags."""
    if not text:
        return ""
    out: list[str] = []
    pos = 0
    for m in _INLINE_MD_RE.finditer(text):
        if m.start() > pos:
            out.append(_xml_esc(text[pos : m.start()]))
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            out.append(f"<b>{_xml_esc(tok[2:-2])}</b>")
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            out.append(f'<span background-color="light-gray">{_xml_esc(tok[1:-1])}</span>')
        elif tok.startswith("["):
            split_idx = tok.rfind("](")
            if split_idx != -1 and tok.endswith(")"):
                label = tok[1:split_idx]
                url = _safe_url(tok[split_idx + 2 : -1])
                if url:
                    out.append(f'<a href="{_xml_esc(url)}">{_xml_esc(label)}</a>')
                else:
                    out.append(_xml_esc(label))
            else:
                out.append(_xml_esc(tok))
        else:
            out.append(_xml_esc(tok))
        pos = m.end()
    if pos < len(text):
        out.append(_xml_esc(text[pos:]))
    return "".join(out)


def _block_md_to_xml(value: Any) -> list[str]:
    """Convert multi-paragraph Markdown text or list to DocxXML <p>, <ul>, <ol> blocks."""
    text = cards._clean_multiline(value)
    if not text:
        return []
    blocks = re.split(r"\n{2,}", text)
    out: list[str] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        if all(_UNORDERED_LINE_RE.match(ln) for ln in lines):
            lis = "".join(
                f"<li>{_inline_md_to_xml(_UNORDERED_LINE_RE.match(ln).group(1))}</li>"  # type: ignore[union-attr]
                for ln in lines
            )
            out.append(f"<ul>{lis}</ul>")
        elif all(_ORDERED_LINE_RE.match(ln) for ln in lines):
            lis = "".join(
                f"<li>{_inline_md_to_xml(_ORDERED_LINE_RE.match(ln).group(1))}</li>"  # type: ignore[union-attr]
                for ln in lines
            )
            out.append(f'<ol seq="auto">{lis}</ol>')
        else:
            joined = "<br/>".join(_inline_md_to_xml(ln) for ln in lines)
            out.append(f"<p>{joined}</p>")
    return out


def build_docx_xml(
    payload: dict[str, Any],
    *,
    html_path: str | Path | None = None,
) -> str:
    """Convert a daily/evening brief payload into valid Feishu DocxXML."""
    date_str = cards._clean_single_line(payload.get("date", ""))
    title = cards._clean_single_line(payload.get("title") or f"AI 与创业早读｜{date_str}")
    overview = payload.get("overview") or []
    categories: dict[str, list[dict[str, Any]]] = payload.get("categories") or {}
    quick_signals: list[dict[str, Any]] = payload.get("quick_signals") or []
    glossary: list[dict[str, Any]] = payload.get("glossary") or []
    coverage_note = cards._clean_single_line(payload.get("coverage_note") or "")

    parts: list[str] = [f"<title>{_xml_esc(title)}</title>"]

    # Optional overview callout (only <p>/<ol>/<ul> allowed inside <callout>)
    if overview:
        ov_lines: list[str] = []
        for i, entry in enumerate(overview):
            if isinstance(entry, dict):
                tag = cards._clean_single_line(entry.get("tag", f"主线{i+1}"))
                text = cards._clean_single_line(entry.get("text", ""))
                ov_lines.append(f"<p><b>{_xml_esc(tag)}</b>：{_inline_md_to_xml(text)}</p>")
            else:
                ov_lines.append(f"<p>{_inline_md_to_xml(cards._clean_single_line(str(entry)))}</p>")
        parts.append(
            '<callout emoji="📌" background-color="light-blue" border-color="blue">\n'
            + "\n".join(ov_lines)
            + "\n</callout>"
        )

    # Optional embedded interactive HTML5 reader block
    if html_path is not None:
        hp = Path(html_path)
        rel_ref = f"@./{hp.name}"
        parts.append(f'<html5-block path="{_xml_esc(rel_ref)}"/>')

    # Deep reads by category (strict h1 -> h2 hierarchy)
    idx = 1
    for cat_key, cat_label, _ in cards.FIXED_CATEGORIES:
        items = categories.get(cat_key) or []
        if not items:
            continue
        parts.append(f"<h1>{_xml_esc(cat_label)}</h1>")
        for item in items:
            item_title = cards._clean_single_line(item.get("title", ""))
            highlight = cards._clean_single_line(item.get("highlight", ""))
            heading = f"{idx:02d}. {item_title}" + (f" [{highlight}]" if highlight else "")
            parts.append(f"<h2>{_xml_esc(heading)}</h2>")

            source = cards._clean_single_line(item.get("source", ""))
            item_date = cards._clean_single_line(item.get("date", ""))
            signal = cards._clean_single_line(item.get("signal", ""))
            meta = " · ".join(p for p in (source, item_date, signal) if p)
            if meta:
                parts.append(f"<p><em>{_xml_esc(meta)}</em></p>")

            lead = cards._clean_single_line(item.get("lead") or item.get("summary") or "")
            if lead:
                parts.append(f"<p><b>{_inline_md_to_xml(lead)}</b></p>")

            if item.get("story"):
                parts.extend(_block_md_to_xml(item["story"]))
            else:
                if item.get("background"):
                    parts.append(
                        f"<p><b>背景：</b>{_inline_md_to_xml(cards._clean_single_line(item['background']))}</p>"
                    )
                if item.get("why_pick"):
                    parts.append(
                        f"<p><b>为什么看：</b>{_inline_md_to_xml(cards._clean_single_line(item['why_pick']))}</p>"
                    )
                raw_facts = item.get("facts")
                if isinstance(raw_facts, list) and raw_facts:
                    lis = "".join(
                        f"<li>{_inline_md_to_xml(cards._clean_single_line(str(f)))}</li>"
                        for f in raw_facts
                        if str(f).strip()
                    )
                    if lis:
                        parts.append(f"<ul>{lis}</ul>")
                elif raw_facts and str(raw_facts).strip():
                    parts.append(
                        f"<ul><li>{_inline_md_to_xml(cards._clean_single_line(str(raw_facts)))}</li></ul>"
                    )

            so_what = cards._clean_multiline(
                item.get("so_what") or item.get("take") or item.get("analysis") or ""
            )
            if so_what:
                parts.append(f"<blockquote><p><b>冷静判断：</b>{_inline_md_to_xml(so_what)}</p></blockquote>")

            raw_terms = item.get("terms")
            if isinstance(raw_terms, list) and raw_terms:
                clean_terms = [cards._clean_single_line(str(t)) for t in raw_terms if str(t).strip()]
                if clean_terms:
                    parts.append(f"<p><em>相关词条：{_xml_esc(' · '.join(clean_terms))}</em></p>")

            links = item.get("links") or []
            if not links and item.get("url"):
                links = [{"label": source or "原文", "url": item["url"]}]
            link_tags: list[str] = []
            for lk in links:
                if isinstance(lk, dict):
                    u = _safe_url(lk.get("url"))
                    if u:
                        lbl = cards._clean_single_line(lk.get("label") or "原文")
                        link_tags.append(f'<a href="{_xml_esc(u)}">{_xml_esc(lbl)} ↗</a>')
            if link_tags:
                parts.append(f"<p>信源：{' · '.join(link_tags)}</p>")

            idx += 1

    # Quick signals
    if quick_signals:
        parts.append("<h1>⚡ 其余速览信号</h1>")
        q_lis: list[str] = []
        for q in quick_signals:
            status = cards._clean_single_line(q.get("status", "快讯/未核原件"))
            is_verified = "已核" in status and "未核" not in status
            badge = "[已核]" if is_verified else "[未核快讯]"
            subject = cards._clean_single_line(q.get("subject", ""))
            text = cards._clean_single_line(q.get("text", ""))
            u = _safe_url(q.get("url"))
            body = f"<b>{_xml_esc(badge)}</b> "
            if subject:
                body += f"<b>{_xml_esc(subject)}</b>："
            body += _inline_md_to_xml(text)
            if u:
                body += f' <a href="{_xml_esc(u)}">原文 ↗</a>'
            q_lis.append(f"<li>{body}</li>")
        parts.append(f"<ul>{''.join(q_lis)}</ul>")

    # Structured glossary table
    valid_glossary: list[dict[str, str]] = []
    seen_terms: set[str] = set()
    for raw in glossary:
        if not isinstance(raw, dict):
            continue
        term = cards._clean_single_line(raw.get("term", ""))
        one_liner = cards._clean_single_line(raw.get("one_liner", ""))
        if not term or not one_liner or term.casefold() in seen_terms:
            continue
        seen_terms.add(term.casefold())
        valid_glossary.append(
            {
                "term": term,
                "full_name": cards._clean_single_line(raw.get("full_name", "")),
                "one_liner": one_liner,
                "in_context": cards._clean_single_line(raw.get("in_context", "")),
                "url": _safe_url(raw.get("url")),
            }
        )

    if valid_glossary:
        parts.append("<h1>📚 本期名词与实体百科</h1>")
        rows_xml: list[str] = []
        for e in valid_glossary:
            term_cell = f"<b>{_xml_esc(e['term'])}</b>"
            if e["full_name"]:
                term_cell += f"<br/>{_xml_esc(e['full_name'])}"
            def_cell = _xml_esc(e["one_liner"])
            if e["url"]:
                def_cell += f' <a href="{_xml_esc(e["url"])}">百科 ↗</a>'
            ctx_cell = _xml_esc(e["in_context"] or "—")
            rows_xml.append(
                f"<tr><td><p>{term_cell}</p></td><td><p>{def_cell}</p></td><td><p>{ctx_cell}</p></td></tr>"
            )
        table_xml = (
            "<table>"
            '<colgroup><col width="180"/><col width="360"/><col width="260"/></colgroup>'
            "<thead><tr>"
            '<th background-color="light-gray"><p><b>术语 / 实体</b></p></th>'
            '<th background-color="light-gray"><p><b>白话定义</b></p></th>'
            '<th background-color="light-gray"><p><b>与今日新闻关系</b></p></th>'
            "</tr></thead>"
            f"<tbody>{''.join(rows_xml)}</tbody>"
            "</table>"
        )
        parts.append(table_xml)

    if coverage_note:
        parts.append("<hr/>")
        parts.append(f"<p><em>{_xml_esc(coverage_note)}</em></p>")

    return "\n".join(parts)


def _detect_scope_error(stdout_text: str, stderr_text: str) -> dict[str, Any] | None:
    """Detect Feishu app_scope_not_applied errors and return structured recovery info."""
    combined = f"{stdout_text}\n{stderr_text}"
    parsed: dict[str, Any] | None = None
    for blob in (stdout_text, stderr_text):
        blob = blob.strip()
        if blob.startswith("{"):
            try:
                parsed = json.loads(blob)
                break
            except json.JSONDecodeError:
                pass

    err_obj = (parsed or {}).get("error") if isinstance(parsed, dict) else None
    err_str = json.dumps(err_obj, ensure_ascii=False) if isinstance(err_obj, dict) else ""
    search_space = f"{combined}\n{err_str}"

    is_scope_err = (
        "app_scope_not_applied" in search_space
        or "99991672" in search_space
        or ("scope" in search_space.lower() and "docx:document" in search_space)
    )
    if not is_scope_err:
        return None

    missing: list[str] = []
    if isinstance(err_obj, dict):
        for key in ("missing_scopes", "scopes", "required_scopes"):
            val = err_obj.get(key)
            if isinstance(val, list):
                missing.extend(str(s) for s in val if str(s).strip())
    for found in _SCOPE_RE.findall(search_space):
        if found not in missing:
            missing.append(found)
    if not missing:
        missing = ["docx:document", "docx:document:create"]

    apply_url = ""
    if isinstance(err_obj, dict) and isinstance(err_obj.get("apply_url"), str):
        apply_url = err_obj["apply_url"].strip()
    if not apply_url:
        m = _APPLY_URL_RE.search(search_space)
        if m:
            apply_url = m.group(0)

    return {
        "status": "scope_required",
        "missing_scopes": missing,
        "apply_url": apply_url,
        "message": "飞书应用尚未开通云文档创建权限，请先在开放平台申请所需 scope。",
    }


def _run_lark_docs_create(
    xml_content: str,
    *,
    cwd: str | Path | None = None,
    parent_token: str | None = None,
    parent_position: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PATH"] = "/usr/local/bin:" + env.get("PATH", os.defpath)
    env["LARKSUITE_CLI_CONFIG_DIR"] = feishu.CLI_CONFIG_DIR
    cmd = [
        feishu.LARK_CLI,
        "docs",
        "+create",
        "--as",
        "bot",
        "--doc-format",
        "xml",
        "--content",
        "-",
    ]
    if parent_token:
        cmd.extend(["--parent-token", parent_token])
    elif parent_position:
        cmd.extend(["--parent-position", parent_position])

    return subprocess.run(
        cmd,
        input=xml_content,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=str(cwd) if cwd else None,
    )


def create_feishu_doc(
    payload: dict[str, Any],
    *,
    html_path: str | Path | None = None,
    dry_run: bool = False,
    parent_token: str | None = None,
    parent_position: str | None = None,
) -> dict[str, Any]:
    """Render DocxXML and optionally publish to Feishu Docs via lark-cli."""
    date_str = cards._clean_single_line(payload.get("date", ""))
    title = cards._clean_single_line(payload.get("title") or f"AI 与创业早读｜{date_str}")
    resolved_html: Path | None = Path(html_path).resolve() if html_path else None
    xml_content = build_docx_xml(payload, html_path=resolved_html)

    if dry_run:
        return {
            "status": "dry_run",
            "title": title,
            "xml_bytes": len(xml_content.encode("utf-8")),
            "has_html5_block": resolved_html is not None,
            "xml": xml_content,
        }

    cwd = resolved_html.parent if resolved_html else None
    proc = _run_lark_docs_create(
        xml_content,
        cwd=cwd,
        parent_token=parent_token,
        parent_position=parent_position,
    )

    scope_info = _detect_scope_error(proc.stdout or "", proc.stderr or "")
    if scope_info is not None:
        return scope_info

    parsed: dict[str, Any] = {}
    raw_out = (proc.stdout or "").strip()
    if raw_out.startswith("{"):
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError:
            parsed = {}

    if proc.returncode != 0 or not parsed.get("ok", True):
        err = parsed.get("error") if isinstance(parsed, dict) else None
        return {
            "status": "error",
            "returncode": proc.returncode,
            "error": err or (proc.stderr or proc.stdout or "lark-cli docs +create failed").strip(),
        }

    data = parsed.get("data", parsed) if isinstance(parsed, dict) else {}
    doc_url = data.get("url") or data.get("doc_url") or ""
    doc_id = data.get("document_id") or data.get("doc_token") or data.get("token") or ""
    return {
        "status": "created",
        "title": title,
        "document_id": doc_id,
        "doc_url": doc_url,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Render and optionally publish Feishu DocxXML brief.")
    parser.add_argument("--input", required=True, help="Path to brief JSON file")
    parser.add_argument("--html-path", help="Optional interactive HTML file to embed as <html5-block>")
    parser.add_argument("--output-xml", help="Optional path to write generated DocxXML")
    parser.add_argument("--parent-token", help="Optional Feishu folder or wiki parent token")
    parser.add_argument("--parent-position", help="Optional Feishu parent position (e.g. my_library)")
    parser.add_argument("--dry-run", action="store_true", help="Build XML only without calling lark-cli")
    args = parser.parse_args()

    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    result = create_feishu_doc(
        payload,
        html_path=args.html_path,
        dry_run=args.dry_run,
        parent_token=args.parent_token,
        parent_position=args.parent_position,
    )
    if args.output_xml and "xml" in result:
        out_xml = Path(args.output_xml)
        out_xml.parent.mkdir(parents=True, exist_ok=True)
        out_xml.write_text(result["xml"], encoding="utf-8")
        result["output_xml"] = str(out_xml)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
