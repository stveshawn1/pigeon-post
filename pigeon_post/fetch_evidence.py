#!/usr/bin/env python3
"""L3 Deterministic Full-Text Evidence Dossier Extractor for pigeon-post.

Inspired by smol.ai Map phase + STORM Evidence Dossier.
Uses Python 3 stdlib + lxml.html (with graceful stdlib fallback).
Never touches any database or external state; strictly read-only HTTP fetches
with bounded timeouts and optional proxy fallback (PIGEON_POST_PROXY / HTTPS_PROXY).

CLI:
  python3 fetch_evidence.py [--input ranked.json] [--output evidence.json] [--top 10] [--max-chars 5000]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import html
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

try:
    import lxml.html as lxml_html
    from lxml import etree as lxml_etree
except ImportError:  # pragma: no cover
    lxml_html = None  # type: ignore[assignment]
    lxml_etree = None  # type: ignore[assignment]

try:
    from . import config
except ImportError:
    import config

LOCAL_PROXY_URL = config.get_proxy_url() or ""

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_PROXY_OPEN_CACHE: bool | None = None

DROP_TAGS = {
    "script",
    "style",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "noscript",
    "svg",
    "iframe",
    "button",
    "dialog",
    "menu",
    "template",
    "canvas",
    "select",
    "option",
    "input",
    "textarea",
}

BOILERPLATE_HEADING_RE = re.compile(
    r"^(?:table\s+of\s+contents?|contents?|related(?:\s+(?:articles?|posts?|stories|reading))?|"
    r"more\s+(?:from|stories|articles)|recommended|popular|trending|latest|"
    r"comments?|discussion|leave\s+a\s+(?:comment|reply)|share(?:\s+this)?|"
    r"subscribe|sign\s+(?:in|up)|log\s+in|newsletter|join\s+us|follow\s+us|"
    r"about(?:\s+us)?|contact(?:\s+us)?|privacy|terms|cookie|menu|navigation|"
    r"footer|sidebar|advertisement|sponsored|license|contributing|acknowledg(?:e)?ments?|"
    r"相关推荐|热门文章|精彩评论|延伸阅读|猜你喜欢|关注我们|版权声明|免责声明|目录|"
    r"下一篇|上一篇|往期推荐|推荐阅读|阅读原文|分享到|打开\s*app)$",
    re.I,
)

HN_FLUFF_RE = re.compile(
    r"^(?:congrats|congratulations|nice|cool|awesome|great\s+(?:work|job|post|article)|"
    r"thanks|thank\s+you|love\s+this|looks\s+(?:great|cool|interesting)|"
    r"bookmarking|saved|following|interesting|agreed|\+1|this\s+is\s+(?:great|cool|awesome))[\s!.,]*$",
    re.I,
)

HN_SUBSTANCE_RE = re.compile(
    r"(\b(?:however|actually|caveat|limitation|problem|issue|warning|skeptical|overhyped|"
    r"misleading|counterexample|trade-?off|benchmark|tested|tried|deployed|production|"
    r"latency|throughput|cost|pricing|memory|security|privacy|vulnerability|compared\s+to|"
    r"instead\s+of|in\s+practice|real[\s\-]world|broken|bug|regression|paper|source\s+code|"
    r"license|open[\s\-]source|hardware|eval|harness)\b|\d+(?:\.\d+)?%|\$\d+)",
    re.I,
)

GH_NON_ROOT_SEGMENTS = {
    "pull",
    "pulls",
    "releases",
    "issues",
    "commit",
    "commits",
    "discussions",
    "actions",
    "wiki",
    "security",
    "compare",
    "tags",
    "gist",
}


def is_proxy_open() -> bool:
    global _PROXY_OPEN_CACHE
    if _PROXY_OPEN_CACHE is not None:
        return _PROXY_OPEN_CACHE
    proxy_url = LOCAL_PROXY_URL or config.get_proxy_url() or ""
    if not proxy_url:
        _PROXY_OPEN_CACHE = False
        return False
    parsed = urllib.parse.urlsplit(proxy_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        _PROXY_OPEN_CACHE = False
        return False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.35)
    try:
        sock.connect((host, port))
        _PROXY_OPEN_CACHE = True
    except OSError:
        _PROXY_OPEN_CACHE = False
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return _PROXY_OPEN_CACHE


def _decode_http_body(raw: bytes, content_encoding: str | None) -> bytes:
    enc = (content_encoding or "").lower().strip()
    if "gzip" in enc:
        try:
            return gzip.decompress(raw)
        except Exception:
            return raw
    if "deflate" in enc:
        try:
            return zlib.decompress(raw)
        except Exception:
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except Exception:
                return raw
    return raw


def http_fetch(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    allow_proxy_fallback: bool = True,
    max_bytes: int = 2_500_000,
) -> tuple[int, bytes, str]:
    """Fetch URL with direct connection first, then optional configured proxy fallback.

    Returns (status_code, body_bytes, content_type).
    Raises RuntimeError with details on total failure or non-2xx status.
    """
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)

    def _try_opener(opener: urllib.request.OpenerDirector) -> tuple[int, bytes, str]:
        req = urllib.request.Request(url, headers=req_headers)
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            ctype = str(resp.headers.get("Content-Type") or "")
            cenc = resp.headers.get("Content-Encoding")
            raw = resp.read(max_bytes)
            body = _decode_http_body(raw, cenc)
            return status, body, ctype

    last_err: Exception | None = None
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        return _try_opener(direct_opener)
    except urllib.error.HTTPError as exc:
        last_err = exc
        # On 403/429/451/5xx, still try proxy if available (some sites geo-block or rate-limit direct IP)
        if exc.code == 404:
            raise RuntimeError(f"HTTP 404 for {url}") from exc
    except Exception as exc:
        last_err = exc

    proxy_url = LOCAL_PROXY_URL or config.get_proxy_url() or ""
    if allow_proxy_fallback and proxy_url and is_proxy_open():
        proxy_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        try:
            return _try_opener(proxy_opener)
        except Exception as exc:
            last_err = exc

    raise RuntimeError(f"HTTP fetch failed for {url}: {last_err}")


def decode_text(raw: bytes, content_type: str = "") -> str:
    m_cs = re.search(r"charset=([a-zA-Z0-9_\-]+)", content_type or "", re.I)
    if m_cs:
        enc = m_cs.group(1).strip()
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            pass
    head = raw[:4096].decode("ascii", errors="ignore")
    m_meta = re.search(r'<meta[^>]+charset=["\']?\s*([a-zA-Z0-9_\-]+)', head, re.I)
    if m_meta:
        enc = m_meta.group(1).strip()
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        for fallback_enc in ("gb18030", "latin-1"):
            try:
                return raw.decode(fallback_enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")


def trim_markdown(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\r\n?", "\n", text or "")
    # Clean trailing spaces and excessive blank lines
    lines = [re.sub(r"[ \t]+$", "", ln) for ln in cleaned.splitlines()]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[: max_chars - 1]
    nl = cut.rfind("\n\n", int(max_chars * 0.72))
    if nl > 0:
        cut = cut[:nl]
    else:
        nl1 = cut.rfind("\n", int(max_chars * 0.80))
        if nl1 > 0:
            cut = cut[:nl1]
    return cut.rstrip() + "…"


def _extract_github_repo(url: str) -> tuple[str | None, bool]:
    if not url:
        return None, False
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None, False
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host != "github.com":
        return None, False
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        return None, False
    owner, repo = segs[0], segs[1]
    if owner.lower() in {
        "topics", "trending", "explore", "search", "orgs", "users",
        "settings", "login", "sponsors", "features", "marketplace",
    }:
        return None, False
    if repo.endswith(".git"):
        repo = repo[:-4]
    if len(segs) >= 3 and segs[2].lower() in GH_NON_ROOT_SEGMENTS:
        return f"{owner}/{repo}", False
    is_root = len(segs) == 2 or (len(segs) >= 3 and segs[2].lower() not in GH_NON_ROOT_SEGMENTS)
    return f"{owner}/{repo}", is_root


def _extract_hn_id_from_candidate(c: dict[str, Any]) -> str | None:
    if c.get("hn_id"):
        return str(c["hn_id"]).strip()
    for su in c.get("source_urls") or []:
        u = str(su.get("url") or "")
        m = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", u)
        if m:
            return m.group(1)
    u = str(c.get("canonical_url") or "")
    m = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", u)
    return m.group(1) if m else None


def _node_inline_text(el: Any) -> str:
    txt = "".join(el.itertext())
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def html_to_structured_markdown_lxml(html_str: str, max_chars: int = 5000) -> str:
    """Extract main content from HTML using lxml.html into clean structured Markdown."""
    if not html_str or not html_str.strip():
        return ""
    if lxml_html is None:
        return _regex_html_fallback(html_str, max_chars=max_chars)

    try:
        doc = lxml_html.fromstring(html_str)
    except Exception:
        return _regex_html_fallback(html_str, max_chars=max_chars)

    # 1. Remove boilerplate elements
    for el in list(doc.iter()):
        if not isinstance(el.tag, str):
            # Remove HTML comments / processing instructions
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
            continue
        tag = el.tag.lower()
        role = (el.get("role") or "").lower()
        aria_hidden = (el.get("aria-hidden") or "").lower()
        if tag in DROP_TAGS or role in ("navigation", "banner", "contentinfo", "complementary", "search") or aria_hidden == "true":
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)

    # 2. Pick primary content container (<article> > <main> > role=main > <body>)
    root = None
    articles = doc.xpath(".//article")
    if articles:
        best_art = max(articles, key=lambda a: len(_node_inline_text(a)))
        best_len = len(_node_inline_text(best_art))
        if len(articles) == 1 and best_len >= 200:
            root = best_art
        elif best_len >= 600:
            root = best_art

    if root is None:
        mains = doc.xpath(".//main | .//*[@role='main']")
        if mains:
            best_main = max(mains, key=lambda m: len(_node_inline_text(m)))
            if len(_node_inline_text(best_main)) >= 200:
                root = best_main

    if root is None:
        bodies = doc.xpath(".//body")
        root = bodies[0] if bodies else doc

    # 3. Walk selected container to emit structured Markdown (h1-h4, p, li, blockquote, table, pre)
    blocks: list[str] = []
    seen_lines: set[str] = set()

    def _add_block(text: str) -> None:
        t = text.strip()
        if not t:
            return
        norm = re.sub(r"\s+", " ", t).lower()
        if len(norm) > 12 and norm in seen_lines:
            return
        seen_lines.add(norm)
        blocks.append(t)

    def _format_table(table_el: Any) -> str:
        rows_out: list[str] = []
        for tr in table_el.xpath(".//tr"):
            cells = [_node_inline_text(td).replace("|", "/") for td in tr.xpath("./th | ./td")]
            cells = [c for c in cells if c]
            if cells:
                rows_out.append("| " + " | ".join(cells) + " |")
        if len(rows_out) > 25:
            rows_out = rows_out[:25]
        return "\n".join(rows_out)

    def _walk(node: Any) -> None:
        if not isinstance(node.tag, str):
            return
        tag = node.tag.lower()
        if tag in DROP_TAGS:
            return

        if tag in ("h1", "h2", "h3", "h4"):
            ht = _node_inline_text(node)
            if ht and len(ht) <= 220 and not BOILERPLATE_HEADING_RE.match(ht):
                level = int(tag[1])
                _add_block(f"{'#' * level} {ht}")
            return

        if tag == "p":
            pt = _node_inline_text(node)
            if pt and len(pt) >= 2:
                _add_block(pt)
            return

        if tag == "li":
            # Avoid duplicating nested lists by grabbing immediate text if child ul/ol exists
            has_sublist = any(isinstance(ch.tag, str) and ch.tag.lower() in ("ul", "ol") for ch in node)
            if not has_sublist:
                lt = _node_inline_text(node)
                if lt and len(lt) >= 2:
                    _add_block(f"- {lt}")
                return
            own_parts = [(node.text or "").strip()]
            for ch in node:
                if isinstance(ch.tag, str) and ch.tag.lower() in ("ul", "ol"):
                    continue
                own_parts.append(_node_inline_text(ch))
                if ch.tail:
                    own_parts.append(ch.tail.strip())
            lt = re.sub(r"\s+", " ", " ".join(p for p in own_parts if p)).strip()
            if lt:
                _add_block(f"- {lt}")
            for ch in node:
                if isinstance(ch.tag, str) and ch.tag.lower() in ("ul", "ol"):
                    _walk(ch)
            return

        if tag == "blockquote":
            bt = _node_inline_text(node)
            if bt:
                _add_block(f"> {bt}")
            return

        if tag == "table":
            tbl = _format_table(node)
            if tbl:
                _add_block(tbl)
            return

        if tag == "pre":
            code_txt = html.unescape("".join(node.itertext())).strip()
            if code_txt:
                if len(code_txt) > 500:
                    code_txt = code_txt[:499].rstrip() + "…"
                _add_block(f"```\n{code_txt}\n```")
            return

        # For container tags (div, section, article, ul, ol, etc.):
        # If a div/section has no block-level children, extract its text as a paragraph
        block_children = [
            ch
            for ch in node
            if isinstance(ch.tag, str)
            and ch.tag.lower() in (
                "h1", "h2", "h3", "h4", "p", "div", "section", "article",
                "ul", "ol", "li", "table", "blockquote", "pre", "main",
            )
        ]
        if not block_children:
            if tag in ("div", "section", "dd", "dt", "figcaption"):
                dt = _node_inline_text(node)
                if len(dt) >= 25:
                    _add_block(dt)
            return

        for ch in node:
            _walk(ch)

    _walk(root)
    result = "\n\n".join(blocks)
    # If structured walk yielded very little (e.g. non-semantic HTML), fall back to container plain text
    if len(result) < 300:
        plain = _node_inline_text(root)
        if len(plain) > len(result) + 150:
            result = plain
    return trim_markdown(result, max_chars=max_chars)


def _regex_html_fallback(html_str: str, max_chars: int = 5000) -> str:
    text = re.sub(r"<(script|style|nav|footer|header|aside|noscript|svg)[^>]*>.*?</\1>", " ", html_str, flags=re.S | re.I)
    text = re.sub(r"<h([1-4])[^>]*>(.*?)</h\1>", lambda m: f"\n\n{'#' * int(m.group(1))} {re.sub(r'<[^>]+>', ' ', m.group(2)).strip()}\n\n", text, flags=re.S | re.I)
    text = re.sub(r"</?(?:p|div|br|li|tr)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return trim_markdown("\n".join(ln for ln in lines if ln), max_chars=max_chars)


def clean_jina_markdown(raw_md: str, max_chars: int = 5000) -> str:
    """Strip Jina Reader header preamble and noisy nav/image clutter."""
    text = re.sub(r"\r\n?", "\n", raw_md or "").strip()
    m_body = re.search(r"^Markdown Content:\s*\n", text, flags=re.M)
    if m_body:
        text = text[m_body.end() :]
    else:
        # Remove leading Title:/URL Source:/Published Time: header block if present
        text = re.sub(r"^(?:(?:Title|URL Source|Published Time|Warning):[^\n]*\n)+", "", text)

    cleaned_lines: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        # Drop pure image-only markdown lines and empty anchor link lines
        if re.match(r"^!?\[[^\]]*\]\([^)]+\)\s*$", s) and len(s) < 180:
            # Keep if it looks like a meaningful standalone link? Usually nav menu noise in Jina
            if s.startswith("![") or len(s) < 55:
                continue
        if re.match(r"^[*\-]\s+\[[^\]]{1,35}\]\(https?://[^)]+\)\s*$", s):
            continue
        if s in ("---", "===", "* * *"):
            continue
        # Convert inline markdown images to nothing, keep link text readable
        s = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", s)
        cleaned_lines.append(s)

    joined = "\n".join(cleaned_lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined).strip()
    return trim_markdown(joined, max_chars=max_chars)


def clean_github_readme(raw_md: str, max_chars: int = 5000) -> str:
    """Clean GitHub README Markdown (strip HTML badge banners while preserving headings & content)."""
    text = re.sub(r"\r\n?", "\n", raw_md or "")
    # Remove HTML comments
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    # Remove shield/badge image markdown
    text = re.sub(r"\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)", "", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    # Convert HTML headings inside README to markdown headings
    text = re.sub(
        r"<h([1-4])[^>]*>(.*?)</h\1>",
        lambda m: f"\n\n{'#' * int(m.group(1))} {re.sub(r'<[^>]+>', ' ', m.group(2)).strip()}\n\n",
        text,
        flags=re.S | re.I,
    )
    # Strip remaining HTML tags (picture/img/div/align wrappers)
    text = re.sub(r"<(script|style|svg)[^>]*>.*?</\1>", "", text, flags=re.S | re.I)
    text = re.sub(r"</?(?:p|div|br|tr|li)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).rstrip() for ln in text.splitlines()]
    cleaned = "\n".join(lines)
    return trim_markdown(cleaned, max_chars=max_chars)


def fetch_github_readme(gh_repo: str, max_chars: int = 5000) -> tuple[str | None, str | None]:
    """Fetch GitHub README via raw.githubusercontent.com (HEAD -> main -> master)."""
    repo = gh_repo.strip().strip("/")
    if "/" not in repo:
        return None, None
    candidates = [
        f"https://raw.githubusercontent.com/{repo}/HEAD/README.md",
        f"https://raw.githubusercontent.com/{repo}/main/README.md",
        f"https://raw.githubusercontent.com/{repo}/master/README.md",
        f"https://raw.githubusercontent.com/{repo}/HEAD/readme.md",
        f"https://raw.githubusercontent.com/{repo}/HEAD/README.rst",
    ]
    for url in candidates:
        try:
            status, body, _ = http_fetch(
                url,
                headers={"Accept": "text/plain,*/*"},
                timeout=10.0,
                allow_proxy_fallback=True,
                max_bytes=500_000,
            )
            if 200 <= status < 300 and body:
                raw_txt = body.decode("utf-8", errors="replace")
                cleaned = clean_github_readme(raw_txt, max_chars=max_chars)
                if len(cleaned) >= 120:
                    return cleaned, url
        except Exception:
            continue
    return None, None


def _clean_hn_comment_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    s = re.sub(r"<p>", "\n", raw_html, flags=re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", r"\2", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return " ".join(ln for ln in lines if ln).strip()


def fetch_hn_top_comments(hn_id: str, limit: int = 5, max_comment_chars: int = 400) -> list[dict[str, Any]]:
    """Fetch top informative top-level HN comments via Algolia items API."""
    url = f"https://hn.algolia.com/api/v1/items/{hn_id}"
    try:
        status, body, _ = http_fetch(
            url,
            headers={"Accept": "application/json"},
            timeout=10.0,
            allow_proxy_fallback=True,
            max_bytes=1_500_000,
        )
        if not (200 <= status < 300):
            return []
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return []

    children = data.get("children") if isinstance(data, dict) else None
    if not isinstance(children, list):
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    for idx, ch in enumerate(children):
        if not isinstance(ch, dict):
            continue
        raw_txt = ch.get("text")
        author = str(ch.get("author") or "").strip()
        if not raw_txt or not author:
            continue
        txt = _clean_hn_comment_html(str(raw_txt))
        if len(txt) < 75 or HN_FLUFF_RE.match(txt):
            continue

        replies = len(ch.get("children") or [])
        pts = int(ch.get("points") or 0)
        substance_hits = len(HN_SUBSTANCE_RE.findall(txt))

        # Informativeness heuristic: discussion replies + substance markers + sweet-spot length + HN natural order
        score = (
            min(replies, 15) * 2.5
            + min(pts, 100) * 0.15
            + min(substance_hits, 8) * 3.0
            + (4.0 if 140 <= len(txt) <= 1200 else 1.5)
            + max(0.0, 6.0 - idx * 0.25)
        )

        clipped = txt
        if len(clipped) > max_comment_chars:
            cut = clipped[: max_comment_chars - 1]
            # Prefer ending at a sentence or word boundary
            sp = max(cut.rfind(". "), cut.rfind("。"), cut.rfind(" "))
            if sp > int(max_comment_chars * 0.65):
                cut = cut[: sp + (1 if cut[sp] in ".。" else 0)]
            clipped = cut.rstrip() + "…"

        scored.append(
            (
                score,
                {
                    "author": author,
                    "replies": replies,
                    "text": clipped,
                },
            )
        )

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


def extract_section_headings(markdown_text: str) -> list[str]:
    """Extract clean section headings / numbered listicle points for multi-point detection."""
    if not markdown_text:
        return []

    headings: list[str] = []
    seen: set[str] = set()

    def _clean_heading(raw_h: str) -> str:
        h = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw_h)
        h = re.sub(r"[*_`#]+", "", h)
        h = re.sub(r"\s+", " ", h).strip(" :：-—|")
        return h

    def _add(h_raw: str) -> None:
        h = _clean_heading(h_raw)
        if not (3 <= len(h) <= 120):
            return
        if BOILERPLATE_HEADING_RE.match(h):
            return
        key = h.lower()
        if key in seen:
            return
        seen.add(key)
        headings.append(h)

    # 1. Markdown headings (# .. ####)
    for m in re.finditer(r"^\s*#{1,4}\s+(.+)$", markdown_text, flags=re.M):
        _add(m.group(1))

    # 2. If < 4 Markdown headings, also look for explicit numbered section points / bold listicle headers
    if len(headings) < 4:
        for m in re.finditer(
            r"^\s*(?:\*\*)?(?:(?:\d{1,2}|[一二三四五六七八九十]+)[\.\)、:：]|No\.?\s*\d{1,2}[\.\s:：]|第[一二三四五六七八九十]+[、.：:\s])\s*([^\n]{4,110}?)(?:\*\*)?\s*$",
            markdown_text,
            flags=re.M,
        ):
            cand = m.group(1).strip()
            # Avoid matching plain numbered prose sentences unless concise heading-like
            if len(cand) <= 95 and not cand.endswith((".", "。", "?", "？")):
                _add(cand)

    return headings[:25]


PAYWALLED_DOMAINS = (
    "ft.com",
    "wsj.com",
    "economist.com",
    "nytimes.com",
    "bloomberg.com",
    "scmp.com",
    "foreignpolicy.com",
    "barrons.com",
    "theinformation.com",
)

HARD_BLOCK_RE = re.compile(
    r"(?:enable\s+javascript\s+and\s+cookies\s+to\s+continue|"
    r"please\s+verify\s+you\s+are\s+a\s+human|"
    r"checking\s+if\s+the\s+site\s+connection\s+is\s+secure|"
    r"security\s+verification\b|"
    r"reviewing\s+the\s+security\s+of\s+your\s+connection|"
    r"just\s+a\s+moment\.\.\.|access\s+denied\s+you\s+don't\s+have\s+permission|"
    r"attention\s+required!\s*\|\s*cloudflare|"
    r"pardon\s+our\s+interruption|"
    r"please\s+complete\s+the\s+security\s+check|"
    r"verify\s+you\s+are\s+human|"
    r"403\s+forbidden|captcha[\s\-]delivery|datadome)",
    re.I,
)

PAYWALL_PHRASE_RE = re.compile(
    r"(?:subscribe\s+to\s+(?:unlock|read|continue)|"
    r"try\s+(?:unlimited\s+digital\s+access|the\s+ft\s+for)|"
    r"already\s+a\s+subscriber\??\s*sign\s+in|"
    r"to\s+continue\s+reading(?:,| )|"
    r"unlock\s+this\s+article|"
    r"sign\s+in\s+to\s+(?:read|continue|unlock)|"
    r"create\s+a\s+free\s+account\s+to\s+(?:read|continue)|"
    r"this\s+article\s+is\s+for\s+subscribers|"
    r"subscribe\s+now\s+for\s+full\s+access|"
    r"keep\s+reading\s+for\s+\$|"
    r"you\s+have\s+reached\s+your\s+(?:article|free)\s+limit|"
    r"subscription\s+required|digital\s+subscription|"
    r"make\s+the\s+most\s+of\s+the\s+ft|"
    r"explore\s+more\s+offers\s+standard\s+digital)",
    re.I,
)


def _host_of_url(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url or "").hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _is_paywalled_domain(url: str) -> bool:
    h = _host_of_url(url)
    return any(h == d or h.endswith("." + d) for d in PAYWALLED_DOMAINS)


def is_paywall_or_blocked_text(text: str, url: str) -> bool:
    """Detect anti-bot interstitials or paywall teasers so Tier2 gracefully degrades to Tier3/RSS."""
    if not text:
        return False
    sample = text[:2500]
    if HARD_BLOCK_RE.search(sample):
        return True
    pw_hits = len(PAYWALL_PHRASE_RE.findall(sample))
    if pw_hits >= 2 and len(text) < 2600:
        return True
    if _is_paywalled_domain(url):
        if pw_hits >= 1 and len(text) < 2200:
            return True
        low = sample.lower()
        # FT/WSJ/Economist nav-only or subscription offer walls returned by Jina/direct
        if ("accessibility help" in low and "skip to navigation" in low) and (
            "open side navigation menu" in low or "myft" in low or "subscribe" in low
        ):
            # Check whether actual prose paragraphs exist beyond nav link lists
            prose_lines = [
                ln.strip()
                for ln in text.splitlines()
                if len(ln.strip()) >= 80
                and not ln.strip().startswith(("*", "-", "[", "#"))
                and "](http" not in ln
            ]
            if len(prose_lines) < 3:
                return True
        if ("subscribe" in low or "sign in" in low) and any(
            k in low for k in ("per month", "per week", "standard digital", "premium digital", "unlimited access", "wsj.com/subscribe")
        ) and len(text) < 2800:
            return True
    return False


def _fetch_tier2_url(target_url: str, max_chars: int, fetch_errors: list[str], label: str = "tier2") -> tuple[str, bool]:
    """Fetch URL directly and extract structured markdown. Returns (text, was_paywall_or_blocked)."""
    text = ""
    try:
        status, body, ctype = http_fetch(target_url, timeout=10.0, allow_proxy_fallback=True)
        ctype_low = ctype.lower()
        if 200 <= status < 300 and body:
            if "application/json" in ctype_low:
                try:
                    parsed = json.loads(body.decode("utf-8", errors="replace"))
                    text = trim_markdown(json.dumps(parsed, ensure_ascii=False, indent=2), max_chars=max_chars)
                except Exception:
                    text = trim_markdown(body.decode("utf-8", errors="replace"), max_chars=max_chars)
            elif "text/plain" in ctype_low or "text/markdown" in ctype_low:
                text = trim_markdown(decode_text(body, ctype), max_chars=max_chars)
            elif "pdf" not in ctype_low and "image/" not in ctype_low:
                html_str = decode_text(body, ctype)
                text = html_to_structured_markdown_lxml(html_str, max_chars=max_chars)
            else:
                fetch_errors.append(f"{label}_unsupported_ctype:{ctype_low[:40]}")
        else:
            fetch_errors.append(f"{label}_http_{status}")
    except Exception as exc:
        fetch_errors.append(f"{label}_err:{str(exc)[:140]}")

    if text and is_paywall_or_blocked_text(text, target_url):
        fetch_errors.append(f"{label}_paywall_or_blocked")
        return "", True
    return text, False


def _fetch_tier3_jina_url(target_url: str, max_chars: int, fetch_errors: list[str], label: str = "tier3_jina") -> tuple[str, str, bool]:
    """Fetch URL via r.jina.ai fallback. Returns (text, jina_url, was_paywall_or_blocked)."""
    jina_url = f"https://r.jina.ai/{target_url}"
    text = ""
    try:
        status, body, _ = http_fetch(
            jina_url,
            headers={"Accept": "text/plain", "X-Return-Format": "markdown"},
            timeout=12.0,
            allow_proxy_fallback=True,
            max_bytes=1_500_000,
        )
        if 200 <= status < 300 and body:
            raw_md = body.decode("utf-8", errors="replace")
            text = clean_jina_markdown(raw_md, max_chars=max_chars)
        else:
            fetch_errors.append(f"{label}_http_{status}")
    except Exception as exc:
        fetch_errors.append(f"{label}_err:{str(exc)[:140]}")

    if text and is_paywall_or_blocked_text(text, target_url):
        fetch_errors.append(f"{label}_paywall_or_blocked")
        return "", jina_url, True
    return text, jina_url, False


def fetch_single_evidence(item: dict[str, Any], max_chars: int = 5000) -> dict[str, Any]:
    """Run the 3-tier evidence waterfall + GitHub README + HN comments for one candidate."""
    url = (item.get("canonical_url") or item.get("url") or "").strip()
    rss_full = (item.get("full_text") or "").strip()
    snippet = (item.get("snippet") or "").strip()
    alt_snippets = [s for s in (item.get("alt_snippets") or []) if s]

    gh_repo = item.get("gh_repo")
    url_gh_repo, url_is_gh_root = _extract_github_repo(url)
    if not gh_repo and url_gh_repo:
        gh_repo = url_gh_repo
    hn_id = _extract_hn_id_from_candidate(item)

    fetch_errors: list[str] = []
    fetch_tier = "none"
    fetch_status = "failed"
    fetch_url = url
    evidence_text = ""
    github_readme: str | None = None
    paywall_detected = False

    # GitHub README enrichment (always run if gh_repo exists)
    if gh_repo:
        readme_txt, readme_url = fetch_github_readme(gh_repo, max_chars=max_chars)
        if readme_txt:
            github_readme = readme_txt
            if url_is_gh_root:
                evidence_text = readme_txt
                fetch_tier = "github_readme"
                fetch_status = "ok"
                fetch_url = readme_url or url

    # Tier 1: Candidate already carries rich full_text from RSS (>= 1200 chars)
    if not evidence_text and len(rss_full) >= 1200:
        evidence_text = trim_markdown(rss_full, max_chars=max_chars)
        fetch_tier = "tier1_rss"
        fetch_status = "ok"

    # Tier 2: Direct HTTP fetch + lxml.html structured Markdown extraction
    tier2_text = ""
    if not evidence_text and url.startswith(("http://", "https://")):
        tier2_text, pw2 = _fetch_tier2_url(url, max_chars=max_chars, fetch_errors=fetch_errors, label="tier2")
        if pw2:
            paywall_detected = True
        if len(tier2_text) >= 400:
            evidence_text = tier2_text
            fetch_tier = "tier2_direct"
            fetch_status = "ok"

    # Tier 3: Jina Reader fallback when direct failed, 403/429, paywalled, or extracted < 400 chars
    tier3_text = ""
    if not evidence_text and url.startswith(("http://", "https://")):
        tier3_text, jina_url, pw3 = _fetch_tier3_jina_url(url, max_chars=max_chars, fetch_errors=fetch_errors, label="tier3_jina")
        if pw3:
            paywall_detected = True
        if len(tier3_text) >= 400:
            evidence_text = tier3_text
            fetch_tier = "tier3_jina"
            fetch_status = "ok"
            fetch_url = jina_url

    # Multi-source open-access fallback: if primary URL was paywalled/failed, try secondary source_urls in cluster
    if not evidence_text:
        alt_urls: list[str] = []
        seen_u = {url}
        for su in item.get("source_urls") or []:
            su_url = (su.get("url") or "").strip()
            if su_url.startswith(("http://", "https://")) and su_url not in seen_u:
                seen_u.add(su_url)
                alt_urls.append(su_url)
        # Prefer non-paywalled secondary URLs first
        alt_urls.sort(key=lambda u: (1 if _is_paywalled_domain(u) else 0))
        for alt_u in alt_urls[:2]:
            alt_t2, _ = _fetch_tier2_url(alt_u, max_chars=max_chars, fetch_errors=fetch_errors, label="tier2_alt")
            if len(alt_t2) >= 400:
                evidence_text = alt_t2
                fetch_tier = "tier2_alt_source"
                fetch_status = "ok"
                fetch_url = alt_u
                break
            alt_t3, alt_jina, _ = _fetch_tier3_jina_url(alt_u, max_chars=max_chars, fetch_errors=fetch_errors, label="tier3_alt")
            if len(alt_t3) >= 400:
                evidence_text = alt_t3
                fetch_tier = "tier3_alt_source"
                fetch_status = "ok"
                fetch_url = alt_jina
                break

    # Best-effort fallback if neither Tier 1/2/3 nor alt source hit >= 400 chars (preserve clean RSS summary!)
    if not evidence_text:
        fallback_pool: list[tuple[str, str]] = []
        if github_readme:
            fallback_pool.append(("github_readme", github_readme))
        if tier3_text:
            fallback_pool.append(("tier3_jina", tier3_text))
        if tier2_text:
            fallback_pool.append(("tier2_direct", tier2_text))
        if rss_full:
            fallback_pool.append(("tier1_rss", trim_markdown(rss_full, max_chars=max_chars)))
        combined_snip = "\n\n".join([s for s in [snippet] + alt_snippets if s])
        if combined_snip:
            fallback_pool.append(("fallback_snippet", trim_markdown(combined_snip, max_chars=max_chars)))

        if fallback_pool:
            best_tier, best_txt = max(fallback_pool, key=lambda pair: len(pair[1]))
            evidence_text = best_txt
            fetch_tier = best_tier
            fetch_status = "ok" if len(best_txt) >= 400 else "partial"

    # HN high-value top-level comments enrichment
    hn_top_comments: list[dict[str, Any]] = []
    if hn_id:
        hn_top_comments = fetch_hn_top_comments(hn_id, limit=5, max_comment_chars=400)

    # Multi-section / listicle article detection
    section_headings = extract_section_headings(evidence_text)
    is_multi_point = len(section_headings) >= 4

    evidence_obj: dict[str, Any] = {
        "fetch_tier": fetch_tier,
        "fetch_status": fetch_status,
        "section_headings": section_headings,
        "is_multi_point_article": is_multi_point,
        "evidence_text": evidence_text,
        "hn_top_comments": hn_top_comments,
        "char_count": len(evidence_text),
        "fetch_url": fetch_url,
    }
    if paywall_detected:
        evidence_obj["paywall_detected"] = True
    if github_readme and fetch_tier != "github_readme":
        evidence_obj["github_readme"] = github_readme
    if fetch_errors:
        evidence_obj["fetch_errors"] = fetch_errors

    return evidence_obj


def select_target_items(payload: dict[str, Any], top_n: int) -> list[tuple[dict[str, Any], bool]]:
    """Select up to top_n candidates: recommended_deep_focus first, then top verify_queue."""
    ranked_by_id: dict[str, dict[str, Any]] = {
        str(c.get("id")): c for c in (payload.get("ranked") or []) if c.get("id")
    }
    focus_list = payload.get("recommended_deep_focus") or []
    focus_ids = {str(c.get("id")) for c in focus_list if c.get("id")}

    selected: list[tuple[dict[str, Any], bool]] = []
    seen_ids: set[str] = set()

    def _add_list(items: list[dict[str, Any]], mark_focus: bool) -> None:
        for it in items:
            if len(selected) >= top_n:
                break
            cid = str(it.get("id") or it.get("canonical_url") or "")
            if not cid or cid in seen_ids:
                continue
            seen_ids.add(cid)
            full_rec = ranked_by_id.get(cid, it)
            selected.append((full_rec, mark_focus or (cid in focus_ids)))

    _add_list(focus_list, True)
    _add_list(payload.get("verify_queue") or [], False)
    _add_list(payload.get("recommended_deep_reads") or [], False)
    _add_list(payload.get("recommended_quick_signals") or [], False)
    return selected


def main(argv: list[str] | None = None) -> int:
    t0 = time.monotonic()
    parser = argparse.ArgumentParser(
        description="Concurrently extract structured full-text evidence dossiers for top ranked candidates."
    )
    parser.add_argument("--input", dest="input_path", default=None, help="Input ranked JSON from ranker.py (default stdin)")
    parser.add_argument("--output", dest="output_path", default=None, help="Output JSON path (default stdout)")
    parser.add_argument("--top", type=int, default=10, help="Number of top candidates to enrich (default 10)")
    parser.add_argument("--max-chars", type=int, default=5000, help="Max characters per evidence_text (default 5000)")
    args = parser.parse_args(argv)

    if args.input_path:
        raw_text = Path(args.input_path).read_text(encoding="utf-8")
    else:
        raw_text = sys.stdin.read()

    if not raw_text.strip():
        sys.stderr.write("fetch_evidence.py: empty input\n")
        return 1

    payload = json.loads(raw_text)
    targets = select_target_items(payload, max(1, args.top))

    evidence_by_id: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        fut_to_cid = {
            pool.submit(fetch_single_evidence, item, args.max_chars): str(item.get("id") or item.get("canonical_url") or idx)
            for idx, (item, _) in enumerate(targets)
        }
        for fut in concurrent.futures.as_completed(fut_to_cid):
            cid = fut_to_cid[fut]
            try:
                evidence_by_id[cid] = fut.result()
            except Exception as exc:
                evidence_by_id[cid] = {
                    "fetch_tier": "none",
                    "fetch_status": "failed",
                    "section_headings": [],
                    "is_multi_point_article": False,
                    "evidence_text": "",
                    "hn_top_comments": [],
                    "char_count": 0,
                    "fetch_errors": [f"worker_exc:{exc}"],
                }

    evidence_items: list[dict[str, Any]] = []
    tier_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {"ok": 0, "partial": 0, "failed": 0}
    multi_point_count = 0
    hn_comments_count = 0
    gh_readme_count = 0

    for idx, (item, in_focus) in enumerate(targets):
        cid = str(item.get("id") or item.get("canonical_url") or idx)
        ev = evidence_by_id[cid]
        tier = ev.get("fetch_tier", "none")
        st = ev.get("fetch_status", "failed")
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        status_counts[st] = status_counts.get(st, 0) + 1
        if ev.get("is_multi_point_article"):
            multi_point_count += 1
        if ev.get("hn_top_comments"):
            hn_comments_count += 1
        if tier == "github_readme" or ev.get("github_readme"):
            gh_readme_count += 1

        dossier = {
            "id": item.get("id"),
            "title": item.get("title"),
            "canonical_url": item.get("canonical_url"),
            "suggested_category": item.get("suggested_category"),
            "score": item.get("score"),
            "signal_badge": item.get("signal_badge"),
            "in_deep_focus": in_focus,
            "must_verify": item.get("must_verify", False),
            "must_verify_reasons": item.get("must_verify_reasons") or [],
            "families": item.get("families") or [],
            "sources": item.get("sources") or [],
            "source_urls": item.get("source_urls") or [],
            "hn_id": _extract_hn_id_from_candidate(item),
            "hn_points": item.get("hn_points", 0),
            "hn_comments": item.get("hn_comments", 0),
            "gh_repo": item.get("gh_repo"),
            "gh_stars_total": item.get("gh_stars_total", 0),
            "gh_stars_today": item.get("gh_stars_today", 0),
            "funding_usd_m": item.get("funding_usd_m"),
            "valuation_usd_b": item.get("valuation_usd_b"),
            "deal_type": item.get("deal_type"),
            "published_at": item.get("published_at"),
            "snippet": item.get("snippet") or "",
            "alt_snippets": item.get("alt_snippets") or [],
            "evidence": ev,
        }
        evidence_items.append(dossier)

    # Also attach evidence directly onto matching items in recommended_deep_focus & recommended_deep_reads
    for key in ("recommended_deep_focus", "recommended_deep_reads", "verify_queue"):
        lst = payload.get(key)
        if isinstance(lst, list):
            for entry in lst:
                cid = str(entry.get("id") or "")
                if cid and cid in evidence_by_id:
                    entry["evidence"] = evidence_by_id[cid]

    elapsed = round(time.monotonic() - t0, 2)
    out_meta = dict(payload.get("meta") or {})
    channel = payload.get("channel") or out_meta.get("channel") or "tech"
    out_meta["channel"] = channel
    out_meta["evidence_stats"] = {
        "requested": len(targets),
        "ok": status_counts.get("ok", 0),
        "partial": status_counts.get("partial", 0),
        "failed": status_counts.get("failed", 0),
        "tier_counts": tier_counts,
        "multi_point_count": multi_point_count,
        "hn_comments_fetched": hn_comments_count,
        "github_readme_fetched": gh_readme_count,
        "max_chars": args.max_chars,
        "elapsed_seconds": elapsed,
    }

    result = {
        "channel": channel,
        "meta": out_meta,
        "coverage_warnings": payload.get("coverage_warnings") or [],
        "feed_health": payload.get("feed_health") or [],
        "evidence_items": evidence_items,
        "recommended_deep_focus": payload.get("recommended_deep_focus") or [],
        "recommended_quick_signals": payload.get("recommended_quick_signals") or [],
        "recommended_deep_reads": payload.get("recommended_deep_reads") or [],
        "verify_queue": payload.get("verify_queue") or [],
        "ranked": payload.get("ranked") or [],
    }

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output_path:
        Path(args.output_path).write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
