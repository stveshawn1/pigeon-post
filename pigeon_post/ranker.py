#!/usr/bin/env python3
"""Deterministic multi-dimensional ranker & guardrail engine for pigeon-post.

Zero external dependencies (Python 3 stdlib only).
Reads collect_candidates.py JSON from stdin (or --input) and writes ranked JSON to stdout (or --output).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BJ_TZ = timezone(timedelta(hours=8))
UTC = timezone.utc

# --- Authority domain classifications ---
TIER1_HOSTS = (
    "blog.google",
    "deepmind.google",
    "research.google",
    "openai.com",
    "anthropic.com",
    "ai.meta.com",
    "dev.meta.ai",
    "about.fb.com",
    "blogs.microsoft.com",
    "microsoft.com",
    "apple.com",
    "nvidia.com",
    "nvidianews.nvidia.com",
    "deepseek.com",
    "api-docs.deepseek.com",
    "mistral.ai",
    "x.ai",
    "huggingface.co",
    "seed.bytedance.com",
)
TIER1_GH_ORGS = (
    "openai/",
    "anthropics/",
    "google/",
    "google-deepmind/",
    "meta-llama/",
    "facebookresearch/",
    "deepseek-ai/",
    "huggingface/",
    "microsoft/",
    "apple/",
    "nvidia/",
)
TIER2_HOSTS = (
    "techcrunch.com",
    "theverge.com",
    "wired.com",
    "bloomberg.com",
    "reuters.com",
    "ft.com",
    "wsj.com",
    "theinformation.com",
    "arstechnica.com",
    "technologyreview.com",
    "quantamagazine.org",
    "nature.com",
    "science.org",
    "arxiv.org",
    "simonsfoundation.org",
    "simonwillison.net",
    "latent.space",
    "interconnects.ai",
    "news.crunchbase.com",
    "a16z.com",
    "speedrun.substack.com",
    "seclists.org",
    "publicdomainreview.org",
    "lists.x.org",
    "php.net",
)
CN_MEDIA_HOSTS = (
    "wallstreetcn.com",
    "cls.cn",
    "ifanr.com",
    "sspai.com",
    "thepaper.cn",
    "caixin.com",
    "latepost.com",
    "jiqizhixin.com",
    "qbitai.com",
    "geekpark.net",
)
INDEPENDENT_MEDIA_FAMILIES = {
    "techcrunch",
    "crunchbase",
    "wallstreetcn",
    "cls",
    "ifanr",
    "sspai",
    "36kr",
    "mit_tr",
    "quanta",
    "simonwillison",
    "latentspace",
    "interconnects",
    "yc_blog",
    "a16z",
    "huggingface",
}

# --- Penalty & Filter regexes ---
NSFW_RE = re.compile(
    r"(\bporn\b|\bnsfw\b|\bxxx\b|\bonlyfans\b|\bhentai\b|\berotic\b|色情|成人网站|裸聊|av女优|情色)",
    re.I,
)

ROUNDUP_DIGEST_RE = re.compile(
    r"(8点1氪|派早报|早报[｜|丨:：]|【早报】|早餐FM|日报[｜|丨:：]|晚报[｜|丨:：]|"
    r"AI\s*日报|\[AINews\]|\bAINews\b|The\s+Download\s*:|周刊|每周精选|"
    r"BestBlogs|Agents\s*Radar|Weekly\s+Digest|Daily\s+Digest|Newsletter|Roundup|"
    r"每日收评|焦点复盘|今夜看点|投资避雷针|一周热闻|今日热榜|早间必读)",
    re.I,
)

HIRING_STOCK_ENTERTAINMENT_RE = re.compile(
    r"(who\s+is\s+hiring|we(?:'re|\s+are)\s+hiring|招聘|校招|社招|"
    r"逆回购|涨停|跌停|沪指|深成指|创业板指|恒指|道指|纳指|费半|原油|黄金|布油|金价|"
    r"美联储|加息|降息|通胀|信贷压力|伯克希尔|举行.*晚宴|外交部回应|"
    r"民营房企|锁定退市|上交所最新发声|融资客|ETF华夏|财经黄V|"
    r"外卖员|明星绯闻|综艺节目|票房破|市委书记|重点产业链|中美元首|"
    r"美元创\d+个月新高|全线溃败|股价跌至|A股公司股价)",
    re.I,
)

# Rescue regex: do NOT drop as stock/macro noise if it is a concrete tech/AI/funding/model/regulation story
TECH_SUBSTANCE_RESCUE_RE = re.compile(
    r"(融资\d|(?:\$|€|£)\d+[BM]|估值|收购|并购|大模型|AI模型|零日漏洞|Gemini|Claude|"
    r"OpenAI|Anthropic|Databricks|DeepSeek|Meta|Apple|Microsoft|NVIDIA|SpaceX|Tesla|"
    r"起诉|反垄断|antitrust|法案|芯片|半导体|机器人|自动驾驶|核聚变|量子|"
    r"kernel|privilege\s+escalation|zero-day|theorem|open[\s\-]source|开源)",
    re.I,
)

# --- Magnitude patterns (generic, zero single-day hardcoding) ---
MAJOR_REGULATION_SECURITY_RE = re.compile(
    r"(fda\b|ftc\b|doj\b|antitrust|反垄断|attorneys?\s+general.*sue|检察长.*起诉|"
    r"eu\s+(?:ai\s+act|commission|antitrust|fine)|欧盟.*(?:罚款|反垄断|法案)|"
    r"bill\s+[a-z]-?\d+|executive\s+order|state\s+of\s+emergency|"
    r"zero-day|0-day|零日漏洞|privilege\s+escalation|permission\s+bypass|"
    r"remote\s+code\s+execution|\brce\b|critical\s+vulnerability|cve-202\d-\d+|"
    r"cyberattack|data\s+breach)",
    re.I,
)

FLAGSHIP_MODEL_OR_V1_RE = re.compile(
    r"(\b(?:gemini|deepseek|claude|gpt|llama|qwen|mistral|grok|sora|veo|kimi|minimax|glm|gemma|phi|nova|command)"
    r"[\s\-_]+(?:v?\d+(?:\.\d+)*|[a-z]{2,14}[\s\-_]+\d+)|"
    r"v?1\.0\s+(?:release|launch)|general\s+availability|flagship\s+model|frontier\s+(?:ai\s+)?model|"
    r"open[\s\-]weight|开源模型|新一代.*模型|实时语音模型|视频生成模型|世界模型)",
    re.I,
)

HARDCORE_EVAL_OR_RESEARCH_RE = re.compile(
    r"(benchmark|eval(?:uation)?\s+harness|evaluating\s+ai|theorem|conjecture|proof|"
    r"peer[\s\-]reviewed|clinical\s+trial|outbreak|breakthrough|compiler|kernel|"
    r"less\s+compute|outperform|state[\s\-]of[\s\-]the[\s\-]art|\bsota\b|"
    r"深度评测|基准测试|科学突破|实测)",
    re.I,
)

# --- Founder-fit dimensions (strictly capped at 8, generic across days) ---
FOUNDER_FIT_RULES: list[tuple[str, float, re.Pattern[str]]] = [
    (
        "realtime_voice_duplex",
        5.0,
        re.compile(
            r"(duplex|full-duplex|real[\s\-]?time\s+voice|voice\s+agent|speech-to-speech|"
            r"speech\s+synthesizer|voice\s+interface|实时语音|全双工|语音交互|语音模型)",
            re.I,
        ),
    ),
    (
        "music_art_expression",
        4.0,
        re.compile(
            r"(music\s+generation|audio\s+generation|video\s+generation|co-?production|"
            r"video\s+editor|generative\s+art|creative\s+tool|game\s+engine|"
            r"音乐|视频生成|视频模型|艺术|创作|表达)",
            re.I,
        ),
    ),
    (
        "hardware_physical_world",
        4.0,
        re.compile(
            r"(wearable|smart\s+ring|smart\s+glasses|hardware|robot(?:ics)?|humanoid|"
            r"embodied|autonomous|drone|\bbci\b|brain[\s\-]computer|"
            r"具身|机器人|人形|硬件|穿戴|脑机|自动驾驶)",
            re.I,
        ),
    ),
    (
        "scientific_discovery",
        4.0,
        re.compile(
            r"(theorem|conjecture|mathematical|biology|biotech|genomics|protein|longevity|"
            r"drug\s+discovery|physics|fusion|quantum|neuroscience|quanta\s+magazine|"
            r"scientists?\s+discover|科研|科学发现|数学|生物|基因|创新药|长寿|核聚变|量子)",
            re.I,
        ),
    ),
    (
        "ai_distortion_counterevidence_security",
        3.0,
        re.compile(
            r"(harness|benchmark|zero-day|0-day|零日漏洞|网络安全|cybersecurity|"
            r"permission\s+bypass|privilege\s+escalation|antitrust|反垄断|监管|"
            r"counterevidence|verification|hallucination|alignment|safety|反证|失真)",
            re.I,
        ),
    ),
]


def parse_dt_utc(val: Any) -> datetime | None:
    if not val:
        return None
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url or "").hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def path_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url or "").path or "").lower()
    except ValueError:
        return ""


# --- Finance & Geopolitics channel constants ---
FINANCE_TIER1_HOSTS = ("ft.com", "wsj.com", "economist.com")
FINANCE_TIER1_FAMS = {"ft", "wsj", "economist"}
FINANCE_TIER2_HOSTS = (
    "cnbc.com",
    "reuters.com",
    "bloomberg.com",
    "wallstreetcn.com",
    "cls.cn",
    "caixin.com",
    "federalreserve.gov",
    "ecb.europa.eu",
    "sec.gov",
    "imf.org",
    "bis.org",
    "worldbank.org",
)
FINANCE_TIER2_FAMS = {"cnbc", "reuters", "bloomberg", "wallstreetcn", "cls"}

GEO_TIER1_HOSTS = ("ft.com", "nytimes.com", "economist.com", "foreignpolicy.com")
GEO_TIER1_FAMS = {"ft", "nyt", "economist", "foreignpolicy"}
GEO_TIER2_HOSTS = (
    "bbc.com",
    "bbc.co.uk",
    "theguardian.com",
    "aljazeera.com",
    "scmp.com",
    "reuters.com",
    "apnews.com",
    "bloomberg.com",
    "wsj.com",
)
GEO_TIER2_FAMS = {"bbc", "guardian", "aljazeera", "scmp", "reuters", "wsj"}
GEO_TIER3_HOSTS = ("ifeng.com", "thepaper.cn")
GEO_TIER3_FAMS = {"ifeng", "thepaper"}

FINANCE_MAG_HIGH_RE = re.compile(
    r"(\b(?:federal\s+reserve|fomc|fed\s+(?:chair|governor|vice\s+chair|cuts?|hikes?|holds?|rates?)|"
    r"fire\s+fed|ecb\b|bank\s+of\s+(?:japan|england)|pboc\b|interest\s+rate\s+(?:decision|cut|hike)|"
    r"banking\s+crisis|bank\s+failure|sovereign\s+debt|default|systemic\s+risk|"
    r"market\s+crash|sell[\s\-]?off|meltdown|record\s+high|trillion\s+market\s+cap|"
    r"options?\s+expir|largest\s+ipo|mega[\s\-]?deal|takeover|buyout|antitrust\s+fine|"
    r"convicted|indicted|wire\s+fraud|insider\s+trading|tariffs?\s+(?:hike|war|surge))\b|"
    r"美联储|央行(?:降息|加息|决议|政策)|利率路径|滞胀|暴涨\d+%|暴跌\d+%|飙升\d+%|"
    r"重挫|跳水|市值首破|万亿(?:美元|市值|规模)|史上最大|国务院常务会议|中央经济工作会议|"
    r"证监会.*座谈会|千亿|百亿(?:美元|回购|出资|买盘|融资))",
    re.I,
)

FINANCE_MAG_MED_RE = re.compile(
    r"(\b(?:inflation|cpi\b|pce\b|ppi\b|gdp\b|payroll|jobs?\s+report|unemployment|"
    r"earnings|revenue|profit|buyback|guidance|ipo\b|merger|acquisition|valuation|"
    r"private\s+credit|hedge\s+fund|treasury\s+yield|bond\s+yield|oil\s+prices?|"
    r"gold\s+prices?|sec\b|cftc\b|fine[ds]?|settlement|lawsuit|sanctions?|tariff|tariffs?|"
    r"polymarket|rebalancing|short\s+squeeze|bankruptcy|restructuring|series\s+[a-h])\b|"
    r"财报|营收|业绩|回购|并购|收购|融资|估值|IPO|上市|美债|国债|原油|黄金|美元|日元|"
    r"通胀|出口|关税|监管|罚单|罚款|买盘|空头回补|成交跌破|存储芯片)",
    re.I,
)

FINANCE_HARD_NOISE_RE = re.compile(
    r"(\b(?:crossword|wordle|sudoku|horoscope|oscars|grammys|celebrity|box\s+office|"
    r"premier\s+league|nba\b|nfl\b|world\s+cup|recipe|phone\s+review)\b|"
    r"刹车设计|尊界|爱泼斯坦|娱乐圈|明星绯闻|综艺节目|票房破|癌症疫苗)",
    re.I,
)

GEO_MAG_HIGH_RE = re.compile(
    r"(\b(?:war\b|ceasefire|peace\s+(?:talks?|deal|plan)|airstrike|missile|nuclear|invasion|"
    r"impeach(?:ed|ment)?|removed\s+from\s+office|ousted|coup\b|resign(?:s|ed|ation)?|"
    r"martial\s+law|state\s+of\s+emergency|sanctions?|tariffs?|trade\s+war|export\s+controls?|"
    r"nato\b|eu\s+(?:summit|accession|talks|fine|sanctions?)|un\s+security\s+council|"
    r"defense\s+(?:doctrine|strategy|pact)|pacifist|veto\s+override|general\s+election|"
    r"parliament\s+votes?|regime|hezbollah|hamas|gaza|ukraine|taiwan\s+strait|south\s+china\s+sea)\b|"
    r"安保三文件|无核三原则|核潜艇|弹劾|罢免|辞职换停火|停火|和谈|入盟谈判|强烈谴责|"
    r"军演|南千岛群岛|罚款\d+|制裁|关税|贸易战|芯片禁令|战争|导弹|冲突升级|政变|大选)",
    re.I,
)

GEO_MAG_MED_RE = re.compile(
    r"(\b(?:diplomat(?:ic|s)?|summit|treaty|alliance|border|troops?|military|police\s+deploy|"
    r"protests?|riots?|cabinet|minister|president|prime\s+minister|chancellor|parliament|"
    r"congress|senate|house\s+votes?|embassy|ambassador|refugees?|deportation|asylum|"
    r"intelligence|espionage|cyberattack|cartel|insurgents?|rebel|geopolitic)\b|"
    r"外交部|中方回应|美方|日方|俄方|欧方|欧盟|北约|联合国|总统|副总统|首相|总理|内阁|"
    r"国会|众议院|参议院|防务|国防|军事|外交|峰会|条约|边境|主权|周边.*局势|跨国)",
    re.I,
)

GEO_LOCAL_CRIME_OR_FLUFF_RE = re.compile(
    r"(\b(?:sentenced\s+to\s+.*(?:prison|years)|prison\s+for\s+killing|jailed\s+for|"
    r"jail\s+terms?\s+for|convicted\s+of\s+murder|murder\s+trial|stabbing|shooting\s+at|"
    r"gunman|serial\s+killer|robbery|burglary|fatal\s+arson|starting\s+deadly\s+blazes|"
    r"started\s+a\s+deadly\s+fire|car\s+crash|road\s+accident|house\s+fire|shark\s+attack|"
    r"missing\s+hiker|missing\s+teen|plane\s+diverted|drunk\s+passenger|celebrity|"
    r"royal\s+gossip|influencer|youtube\s+star|killing\s+of\s+.*(?:ceo|chief|exec)|"
    r"health(?:care)?\s+(?:ceo|chief|exec)\s+killing|luigi\s+mangione)\b|"
    r"泼咖啡|纸质短剧|不拖堂|家委会|荣梓杉|文艺界|校园通报|网红|明星|绯闻|刑事案件|凶杀案)",
    re.I,
)

GEO_STATE_OR_TRANSNATIONAL_RESCUE_RE = re.compile(
    r"(\b(?:president|prime\s+minister|vice[\s\-]president|minister|cabinet|parliament|congress|"
    r"senate|sanctions?|tariffs?|treaty|nato|eu\b|european\s+union|united\s+nations|ceasefire|"
    r"military|nuclear|missile|diplomat|embassy|impeach|election|coup|war\b|invasion|cartel|"
    r"terrorism|terror\s+attack|espionage|foreign\s+ministry|deport(?:ed|ation)?\s+by\s+us)\b|"
    r"外交部|中方|美方|日方|俄方|欧盟|北约|联合国|总统|副总统|首相|总理|弹劾|罢免|军演|安保|停火|制裁|关税)",
    re.I,
)

GEO_CN_OPED_RE = re.compile(
    r"(^胡锡进[:：]|^马上评[｜|]|^人民锐评[:：]|^释新闻[｜|]|^圆桌[｜|]|专家解读|清华教授[:：]|专家[:：])",
    re.I,
)


def compute_heat(c: dict[str, Any], mode: str, channel: str = "tech") -> tuple[float, str, dict[str, float]]:
    if channel in ("finance", "geopolitics"):
        tr_rank = c.get("tr_best_rank")
        tr_cnt = max(0, int(c.get("tr_crawl_count") or 0))
        tr_plats = len(c.get("tr_platforms") or [])
        tr_heat = 0.0
        if tr_rank is not None:
            r_clamped = min(max(1, int(tr_rank)), 25)
            if channel == "finance":
                tr_heat = min(12.0, (22 - r_clamped) * 0.45 + min(tr_cnt, 8) * 0.25 + max(0, tr_plats - 1) * 2.5)
            else:
                tr_heat = min(9.0, (22 - r_clamped) * 0.35 + min(tr_cnt, 8) * 0.20 + max(0, tr_plats - 1) * 2.0)

        rss_rank = c.get("rss_rank")
        rss_heat = 0.0
        if rss_rank is not None:
            rr = max(1, int(rss_rank))
            if rr <= 3:
                rss_heat = 6.0
            elif rr <= 8:
                rss_heat = 4.0
            elif rr <= 15:
                rss_heat = 2.0

        best_val = max(tr_heat, rss_heat)
        if tr_heat >= rss_heat and tr_heat > 0:
            best_src = "trendradar"
        elif rss_heat > 0:
            best_src = "rss_frontpage"
        else:
            best_src = "none"
        return round(best_val, 2), best_src, {
            "trendradar": round(tr_heat, 2),
            "rss_frontpage": round(rss_heat, 2),
        }

    hn_pts = max(0, int(c.get("hn_points") or 0))
    hn_cmt = max(0, int(c.get("hn_comments") or 0))
    hn_heat = 0.0
    if hn_pts > 0 or hn_cmt > 0:
        hn_heat = 6.0 * math.log(1.0 + hn_pts / 20.0) + 3.5 * math.log(1.0 + hn_cmt / 10.0)

    gh_total = max(0, int(c.get("gh_stars_total") or 0))
    gh_today = max(0, int(c.get("gh_stars_today") or 0))
    gh_vel = max(0.0, float(c.get("gh_stars_velocity") or 0.0))
    gh_heat = 0.0
    if gh_total > 0 or gh_today > 0 or gh_vel > 0:
        gh_heat = (
            6.2 * math.log(1.0 + gh_today / 40.0)
            + 4.0 * math.log(1.0 + gh_vel / 25.0)
            + 1.8 * math.log(1.0 + gh_total / 500.0)
        )

    tr_rank = c.get("tr_best_rank")
    tr_cnt = max(0, int(c.get("tr_crawl_count") or 0))
    tr_plats = len(c.get("tr_platforms") or [])
    tr_heat = 0.0
    if tr_rank is not None:
        r_clamped = min(max(1, int(tr_rank)), 25)
        tr_heat = (26 - r_clamped) * 0.7 + min(tr_cnt, 10) * 0.5 + max(0, tr_plats - 1) * 4.0
        tr_heat = min(25.0, tr_heat)

    best_val = 0.0
    best_src = "none"
    for src_name, val in (("hn", hn_heat), ("github", gh_heat), ("trendradar", tr_heat)):
        if val > best_val:
            best_val = val
            best_src = src_name

    # Small YC Launches vote signal when no HN/GH/TR heat exists
    yc_votes = max(0, int(c.get("yc_votes") or 0))
    if best_val == 0.0 and yc_votes > 0:
        best_val = min(10.0, 2.5 * math.log(1.0 + yc_votes / 4.0))
        best_src = "yc_launches"

    return round(min(35.0, best_val), 2), best_src, {
        "hn": round(hn_heat, 2),
        "github": round(gh_heat, 2),
        "trendradar": round(tr_heat, 2),
    }


def url_authority_score(url: str, source_family: str, channel: str = "tech") -> float:
    host = host_of(url)
    path = path_of(url)
    fam = (source_family or "").lower()

    if channel == "finance":
        if fam in FINANCE_TIER1_FAMS or any(host == h or host.endswith("." + h) for h in FINANCE_TIER1_HOSTS):
            return 18.0
        if (
            fam in FINANCE_TIER2_FAMS
            or any(host == h or host.endswith("." + h) for h in FINANCE_TIER2_HOSTS)
            or host.endswith(".gov")
        ):
            return 14.0
        if fam == "crunchbase" or host == "news.crunchbase.com":
            return 10.0
        return 6.0

    if channel == "geopolitics":
        if fam in GEO_TIER1_FAMS or any(host == h or host.endswith("." + h) for h in GEO_TIER1_HOSTS):
            return 18.0
        if (
            fam in GEO_TIER2_FAMS
            or any(host == h or host.endswith("." + h) for h in GEO_TIER2_HOSTS)
            or host.endswith(".gov")
        ):
            return 14.0
        if fam in GEO_TIER3_FAMS or any(host == h or host.endswith("." + h) for h in GEO_TIER3_HOSTS):
            return 10.0
        return 6.0

    if any(host == h or host.endswith("." + h) for h in TIER1_HOSTS):
        return 18.0
    if host == "github.com":
        p_clean = path.lstrip("/")
        if any(p_clean.startswith(org) for org in TIER1_GH_ORGS):
            return 18.0
        return 6.0
    if any(host == h or host.endswith("." + h) for h in TIER2_HOSTS):
        return 12.0
    if host.endswith(".edu") or host.endswith(".gov") or host.endswith(".ca"):
        return 12.0
    if host == "ycombinator.com":
        if "/blog/" in path:
            return 12.0
        return 6.0
    if host == "36kr.com":
        if "/p/" in path:
            return 9.0
        return 6.0
    if any(host == h or host.endswith("." + h) for h in CN_MEDIA_HOSTS):
        return 9.0
    if host == "producthunt.com" or source_family in ("yc_launches", "producthunt", "github_trending", "trendradar_social"):
        return 6.0
    if source_family == "hn":
        return 2.0
    return 4.0


def compute_authority(c: dict[str, Any], channel: str = "tech") -> float:
    best = 2.0
    if c.get("canonical_url"):
        best = max(best, url_authority_score(c["canonical_url"], (c.get("families") or [""])[0], channel=channel))
    for su in c.get("source_urls") or []:
        best = max(best, url_authority_score(su.get("url") or "", su.get("source_family") or "", channel=channel))
    # Personal demo without higher-tier backing stays at +2
    if channel == "tech" and c.get("is_personal_demo") and best <= 6.0 and not has_independent_media(c):
        return 2.0
    return round(min(18.0, best), 2)


def has_independent_media(c: dict[str, Any]) -> bool:
    fams = set(c.get("families") or [])
    if fams.intersection(INDEPENDENT_MEDIA_FAMILIES):
        return True
    host = host_of(c.get("canonical_url") or "")
    if any(host == h or host.endswith("." + h) for h in TIER1_HOSTS + TIER2_HOSTS + CN_MEDIA_HOSTS):
        return True
    return False


def compute_convergence(c: dict[str, Any]) -> float:
    n = int(c.get("distinct_families") or len(set(c.get("families") or [])))
    if n >= 3:
        return 15.0
    if n == 2:
        return 8.0
    return 0.0


def cluster_titles_text(c: dict[str, Any]) -> str:
    titles = [c.get("title") or ""]
    for su in c.get("source_urls") or []:
        t = (su.get("title") or "").strip()
        if t and t not in titles:
            titles.append(t)
    return " | ".join(titles)


def compute_magnitude(c: dict[str, Any], channel: str = "tech") -> float:
    title_all = cluster_titles_text(c)
    snippet = c.get("snippet") or ""
    text = f"{title_all} {snippet[:220]}"
    funding = c.get("funding_usd_m")
    val_b = c.get("valuation_usd_b")

    if channel == "finance":
        mag = 4.0
        if (funding is not None and funding >= 1000.0) or (val_b is not None and val_b >= 10.0):
            mag = max(mag, 24.0)
        if FINANCE_MAG_HIGH_RE.search(title_all):
            mag = max(mag, 20.0)
        elif FINANCE_MAG_HIGH_RE.search(text):
            mag = max(mag, 16.0)
        if (funding is not None and funding >= 100.0) or FINANCE_MAG_MED_RE.search(title_all):
            mag = max(mag, 14.0)
        elif (funding is not None and funding >= 20.0) or FINANCE_MAG_MED_RE.search(text):
            mag = max(mag, 10.0)
        return round(min(24.0, mag), 2)

    if channel == "geopolitics":
        mag = 4.0
        if (funding is not None and funding >= 500.0) or GEO_MAG_HIGH_RE.search(title_all):
            mag = max(mag, 20.0)
        elif GEO_MAG_HIGH_RE.search(text):
            mag = max(mag, 15.0)
        if GEO_MAG_MED_RE.search(title_all):
            mag = max(mag, 13.0)
        elif GEO_MAG_MED_RE.search(text):
            mag = max(mag, 9.0)
        # Boost clearly transnational/multi-country strategic shifts
        if int(c.get("distinct_families") or 1) >= 2 and mag >= 13.0:
            mag = min(24.0, mag + 3.0)
        return round(min(24.0, mag), 2)

    gh_total = int(c.get("gh_stars_total") or 0)
    gh_today = int(c.get("gh_stars_today") or 0)
    gh_vel = float(c.get("gh_stars_velocity") or 0.0)

    mag = 0.0
    if (funding is not None and funding >= 1000.0) or (val_b is not None and val_b >= 50.0):
        mag = max(mag, 24.0)
    elif (funding is not None and funding >= 500.0) or MAJOR_REGULATION_SECURITY_RE.search(text):
        mag = max(mag, 18.0)

    if (funding is not None and funding >= 100.0) or FLAGSHIP_MODEL_OR_V1_RE.search(text):
        mag = max(mag, 13.0)

    if (
        HARDCORE_EVAL_OR_RESEARCH_RE.search(text)
        or gh_total >= 1000
        or gh_today >= 300
        or gh_vel >= 100.0
        or (funding is not None and funding >= 20.0)
    ):
        mag = max(mag, 9.0)

    if mag == 0.0 and (
        (funding is not None and funding >= 5.0)
        or int(c.get("yc_votes") or 0) >= 10
        or c.get("from_gh_trending")
    ):
        mag = 4.0

    return round(min(24.0, mag), 2)


def compute_freshness(c: dict[str, Any], ref_utc: datetime, mode: str) -> float:
    # GitHub daily trending breakout repos are exempt from old repo created_at
    if c.get("from_gh_trending") and int(c.get("gh_stars_today") or 0) >= 100:
        return 6.0

    pub_dt = parse_dt_utc(c.get("published_at"))
    if pub_dt is None:
        return 0.0
    age_h = max(0.0, (ref_utc - pub_dt).total_seconds() / 3600.0)
    if age_h <= 12.0:
        return 6.0
    if age_h <= 24.0:
        return 4.0
    if age_h <= 36.0:
        return 2.0
    stale_limit = 168.0 if mode == "weekly" else 72.0
    if age_h > stale_limit:
        return -10.0
    return 0.0


def compute_founder_fit(c: dict[str, Any], channel: str = "tech") -> tuple[float, list[str]]:
    if channel != "tech":
        return 0.0, []
    text = f"{cluster_titles_text(c)} {(c.get('snippet') or '')[:260]}"
    total = 0.0
    matched: list[str] = []
    for name, pts, pattern in FOUNDER_FIT_RULES:
        if pattern.search(text):
            total += pts
            matched.append(name)
    return round(min(8.0, total), 2), matched


def compute_penalty(c: dict[str, Any], channel: str = "tech") -> tuple[float, str | None]:
    """Return (penalty_score, hard_filter_reason_or_None)."""
    title = c.get("title") or ""
    url = c.get("canonical_url") or ""
    text = f"{title} {url}"

    if NSFW_RE.search(text):
        return -100.0, "nsfw"

    penalty = 0.0
    if c.get("is_roundup_digest"):
        penalty -= 20.0

    if channel == "finance":
        if FINANCE_HARD_NOISE_RE.search(title):
            return -30.0, "noise_non_finance"
        return round(penalty, 2), None

    if channel == "geopolitics":
        dist_fams = int(c.get("distinct_families") or len(set(c.get("families") or [])))
        title_all = cluster_titles_text(c)
        snippet = (c.get("snippet") or "")[:220]
        full_ctx = f"{title_all} {snippet}"
        # Demote domestic criminal trials / arson / human-interest with no state-actor or transnational policy impact
        if GEO_LOCAL_CRIME_OR_FLUFF_RE.search(title_all):
            if not GEO_STATE_OR_TRANSNATIONAL_RESCUE_RE.search(full_ctx):
                penalty -= 22.0
        # Mildly demote single-source Chinese portal op-eds below primary international reporting
        if dist_fams == 1 and GEO_CN_OPED_RE.search(title):
            penalty -= 8.0
        return round(penalty, 2), None

    # Stock-market / hiring / entertainment noise -> -30 and filter out (tech channel only)
    if HIRING_STOCK_ENTERTAINMENT_RE.search(title):
        if not TECH_SUBSTANCE_RESCUE_RE.search(title):
            return -30.0, "noise_stock_hiring_ent"

    hn_pts = int(c.get("hn_points") or 0)
    gh_total = int(c.get("gh_stars_total") or 0)
    if c.get("is_personal_demo") and hn_pts < 150 and gh_total < 500:
        penalty -= 12.0

    return round(penalty, 2), None


def evaluate_g1_blocked(c: dict[str, Any]) -> bool:
    """G1 Personal Demo Headline Ban."""
    if not c.get("is_personal_demo"):
        return False
    hn_pts = int(c.get("hn_points") or 0)
    hn_cmt = int(c.get("hn_comments") or 0)
    gh_total = int(c.get("gh_stars_total") or 0)
    gh_today = int(c.get("gh_stars_today") or 0)

    pass_hn = hn_pts >= 250 and hn_cmt >= 80
    pass_gh = gh_total >= 1000 or gh_today >= 300
    pass_media = has_independent_media(c)
    return not (pass_hn or pass_gh or pass_media)


def evaluate_must_verify(c: dict[str, Any], authority: float, magnitude: float) -> tuple[bool, list[str]]:
    """G2 Heavyweight Verification Mandate."""
    reasons: list[str] = []
    funding = c.get("funding_usd_m")
    val_b = c.get("valuation_usd_b")
    hn_pts = int(c.get("hn_points") or 0)
    gh_today = int(c.get("gh_stars_today") or 0)
    gh_total = int(c.get("gh_stars_total") or 0)
    gh_age = c.get("gh_repo_age_days")

    deal_type = c.get("deal_type") or "funding"
    deal_label = {
        "fine": "fine/settlement",
        "acquisition": "acquisition",
    }.get(deal_type, "funding")
    if funding is not None and funding >= 500.0:
        reasons.append(f"{deal_label}>=$500M ({fmt_money_m(funding)})")
    if val_b is not None and val_b >= 10.0:
        reasons.append(f"valuation>=$10B (${val_b:g}B)")
    if authority >= 18.0 and magnitude >= 12.0:
        reasons.append("tier1_official_major_release")
    if hn_pts >= 400:
        reasons.append(f"hn_points>=400 ({hn_pts})")
    if gh_today >= 1000:
        reasons.append(f"gh_stars_today>=1000 (+{gh_today:,})")
    if gh_age is not None and gh_age <= 7.0 and gh_total >= 1000:
        reasons.append(f"new_gh_repo<=7d_with_1k_stars ({gh_total:,}★/{gh_age:.1f}d)")

    return bool(reasons), reasons


def fmt_compact(n: int) -> str:
    if n >= 10000:
        return f"{n / 1000.0:.1f}k"
    if n >= 1000:
        return f"{n:,}"
    return str(n)


def fmt_money_m(usd_m: float) -> str:
    if usd_m >= 1000.0:
        return f"${usd_m / 1000.0:.1f}B"
    return f"${usd_m:g}M"


def build_signal_badge(c: dict[str, Any], authority: float, must_verify: bool, channel: str = "tech") -> str:
    parts: list[str] = []
    hn_pts = int(c.get("hn_points") or 0)
    hn_cmt = int(c.get("hn_comments") or 0)
    gh_today = int(c.get("gh_stars_today") or 0)
    gh_total = int(c.get("gh_stars_total") or 0)
    gh_age = c.get("gh_repo_age_days")
    tr_rank = c.get("tr_best_rank")
    tr_plats = c.get("tr_platforms") or []
    funding = c.get("funding_usd_m")
    val_b = c.get("valuation_usd_b")
    yc_votes = int(c.get("yc_votes") or 0)
    dist_fams = int(c.get("distinct_families") or 1)
    fams = set(c.get("families") or [])
    host = host_of(c.get("canonical_url") or "")

    if channel in ("finance", "geopolitics"):
        outlet_labels = {
            "ft": "FT",
            "wsj": "WSJ",
            "economist": "Economist",
            "cnbc": "CNBC",
            "bbc": "BBC",
            "guardian": "Guardian",
            "aljazeera": "Al Jazeera",
            "foreignpolicy": "Foreign Policy",
            "nyt": "NYT",
            "scmp": "SCMP",
            "crunchbase": "Crunchbase",
            "wallstreetcn": "华尔街见闻",
            "cls": "财联社",
            "ifeng": "凤凰网",
            "thepaper": "澎湃新闻",
        }
        if funding is not None and funding >= 20.0:
            deal_labels = {"fine": "罚单/和解", "acquisition": "并购", "investment": "投资", "funding": "融资"}
            d_label = deal_labels.get(str(c.get("deal_type") or "funding"), "交易")
            parts.append(f"{d_label} {fmt_money_m(funding)}")
        if dist_fams >= 2:
            top_outlets = [outlet_labels.get(f, f) for f in sorted(fams)][:3]
            parts.append(f"{dist_fams}源共振 ({'/'.join(top_outlets)})")
        else:
            prim_fam = (c.get("families") or [""])[0]
            if tr_rank is not None:
                tr_lbl = outlet_labels.get(prim_fam, "中文热榜")
                parts.append(f"{tr_lbl}热榜 #{tr_rank}")
            elif prim_fam in outlet_labels:
                parts.append(f"{outlet_labels[prim_fam]} 权威信源" if authority >= 18.0 else outlet_labels[prim_fam])
            elif c.get("sources"):
                parts.append(str(c["sources"][0]))
        if not parts:
            parts.append(host or "候选信号")
        return " · ".join(parts[:3])

    # 1. Funding / Acquisition / Fine / Valuation headline badge
    if funding is not None and funding >= 20.0:
        deal_labels = {
            "fine": "罚单/和解",
            "acquisition": "收购",
            "investment": "投资",
            "funding": "融资",
        }
        d_label = deal_labels.get(str(c.get("deal_type") or "funding"), "融资")
        f_str = f"{d_label} {fmt_money_m(funding)}"
        if val_b is not None and val_b >= 1.0:
            f_str += f" · 估值 ${val_b:g}B"
        parts.append(f_str)

    # 2. GitHub trending / fast-rising repo
    if c.get("from_gh_trending") and gh_today > 0:
        gh_str = f"GH 日榜 +{gh_today:,}★"
        if gh_total > 0:
            gh_str += f" · 总星 {fmt_compact(gh_total)}"
        parts.append(gh_str)
    elif gh_total >= 300:
        if gh_age is not None and gh_age <= 7.0:
            parts.append(f"GH 新仓 {fmt_compact(gh_total)}★ ({int(round(gh_age))}天)")
        else:
            parts.append(f"GH {fmt_compact(gh_total)}★")

    # 3. HN points/comments
    if hn_pts > 0 or hn_cmt > 0:
        prefix = "Show HN" if c.get("is_personal_demo") else "HN"
        parts.append(f"{prefix} {hn_pts}赞/{hn_cmt}评")

    # 4. Official / Tier-1 release
    if authority >= 18.0 and not parts:
        parts.append(f"官方首发 ({host})")
    elif authority >= 18.0 and len(parts) == 1:
        parts.insert(0, "官方发布")

    # 5. TrendRadar hot rank
    if tr_rank is not None:
        if "wallstreetcn-hot" in tr_plats:
            tr_label = "华尔街见闻热榜"
        elif "cls-hot" in tr_plats:
            tr_label = "财联社热榜"
        else:
            tr_label = "中文热榜"
        tr_str = f"{tr_label} #{tr_rank}"
        if len(tr_plats) > 1:
            tr_str += f" ({len(tr_plats)}榜)"
        parts.append(tr_str)

    # 6. YC Launches
    if "yc_launches" in fams:
        parts.append(f"YC Launches 首发 ({yc_votes}票)" if yc_votes else "YC Launches 首发")

    # 7. Convergence or single-source verification hint
    if dist_fams >= 2:
        parts.append(f"{dist_fams}源共振")
    elif must_verify and fams == {"36kr"}:
        parts.append("36氪突发待核原件")
    elif must_verify and fams <= {"cls", "wallstreetcn"}:
        parts.append("中文突发待核原件")

    if not parts:
        srcs = c.get("sources") or []
        parts.append(srcs[0] if srcs else host or "候选信号")

    return " · ".join(parts[:3])


def _classify_finance_category(c: dict[str, Any]) -> str:
    """Classify finance items into 4 exclusive categories: macro / markets / deals / policy."""
    title_all = cluster_titles_text(c)
    snippet = c.get("snippet") or ""
    url_path = path_of(c.get("canonical_url") or "")
    title_low = title_all.lower()
    low = f"{title_all} {snippet[:200]} {url_path}".lower()
    fams = set(c.get("families") or [])

    # 1. Policy / Financial Regulation & Systemic Risk
    if re.search(
        r"(\b(?:sec\b|cftc\b|fdic\b|fca\b|antitrust|regulat(?:ion|or|ory)|enforcement|"
        r"fine[ds]?|penalty|settlement|convicted|indicted|wire\s+fraud|insider\s+trading|"
        r"bank\s+failure|banking\s+crisis|systemic\s+risk|insolvency|bankruptcy|default|"
        r"shadow\s+bank|basel|capital\s+requirements?|lawsuit|sued|probe|investigation)\b|"
        r"证监会|金融监管|反垄断|罚单|罚款|处罚|立案|起诉|欺诈|内幕交易|违约|破产|系统性风险|监管)",
        title_low,
    ):
        return "policy"

    # 2. Deals / M&A / IPO / VC-PE Funding
    if (
        "crunchbase" in fams
        or (c.get("funding_usd_m") is not None and c["funding_usd_m"] >= 10.0)
        or (c.get("valuation_usd_b") is not None and c["valuation_usd_b"] >= 1.0)
        or re.search(
            r"(\b(?:merger|acquir(?:e|es|ed|ing)|acquisition|buyout|takeover|lbo\b|ipo\b|spac\b|"
            r"raises?\s+(?:\$|€|£)|funding|series\s+[a-h]|venture\s+capital|private\s+equity|"
            r"stake\s+in|bid\s+for|counter[\s\-]?offer|offer\s+for|approach\s+for|"
            r"deal\s+to\s+buy|spinoff|spin-off|joint\s+venture)\b|"
            r"并购|收购|融资|估值|IPO|上市|出资|入股|领投|独角兽|风投|私募|募资|要约|算力融资)",
            title_low,
        )
    ):
        return "deals"

    # 3. Macro & Central Banks
    if re.search(
        r"(\b(?:fed\b|federal\s+reserve|fomc|ecb\b|boj\b|pboc\b|boe\b|central\s+bank|"
        r"interest\s+rate|rate\s+(?:cut|hike)|monetary\s+policy|inflation|cpi\b|pce\b|ppi\b|"
        r"gdp\b|payroll|unemployment|jobs?\s+report|recession|stagflation|fiscal|budget\s+deficit|"
        r"tariff|tariffs|trade\s+(?:war|deficit|policy)|economy|economic\s+growth|imf\b|world\s+bank)\b|"
        r"美联储|央行|欧央行|日本央行|利率|降息|加息|通胀|滞胀|GDP|CPI|PMI|失业率|就业|"
        r"宏观|财政|国务院常务会议|中央经济工作会议|经济工作|关税|贸易)",
        low,
    ):
        # If title is explicitly about stock/bond/commodity trading action, prefer markets
        if re.search(
            r"(\b(?:stocks?|nasdaq|s&p\s*500|dow\b|shares?|rally|soars?|plunges?|options?\s+expir|earnings|buyback)\b|"
            r"美股|A股|纳指|标普|股价|财报|回购|期权到期|买盘|成交跌破)",
            title_low,
        ):
            return "markets"
        return "macro"

    # 4. Markets & Assets (equities, bonds, FX, commodities, crypto, earnings, flows)
    return "markets"


def _classify_geopolitics_category(c: dict[str, Any]) -> str:
    """Classify geopolitics items into 4 exclusive categories: diplomacy / security / trade_tech / governance."""
    title_all = cluster_titles_text(c)
    snippet = c.get("snippet") or ""
    url_path = path_of(c.get("canonical_url") or "")
    title_low = title_all.lower()
    low = f"{title_all} {snippet[:200]} {url_path}".lower()

    # Local crime/domestic incidents without state-actor angle should never occupy the diplomacy slot
    if GEO_LOCAL_CRIME_OR_FLUFF_RE.search(title_all) and not GEO_STATE_OR_TRANSNATIONAL_RESCUE_RE.search(low):
        return "governance"

    # 1. Trade & Tech Sanctions / Export Controls / Cross-border Tech Reg
    if re.search(
        r"(\b(?:tariff|tariffs|trade\s+(?:war|deal|dispute|talks?)|sanctions?|export\s+controls?|"
        r"chip\s+(?:ban|curbs?|restrictions?)|semiconductor|rare\s+earth|critical\s+minerals?|"
        r"supply\s+chain|decoupling|tiktok|eu\s+fine|digital\s+(?:markets|services)\s+act|"
        r"antitrust|subsidies|pipeline|opec|energy\s+security|shipping\s+lane)\b|"
        r"关税|贸易战|制裁|出口管制|芯片禁令|稀土|供应链|脱钩|欧盟.*罚款|TikTok|反倾销|科技战)",
        title_low,
    ):
        return "trade_tech"

    # 2. Conflict & Security
    if re.search(
        r"(\b(?:war\b|ceasefire|airstrike|strike[sd]?|missile|nuclear|submarine|military|army|"
        r"troops?|defense|defence|pacifist|security\s+(?:document|strategy|pact)|drills?|"
        r"nato\b|hezbollah|hamas|gaza|israel|idf\b|lebanon|ukraine|frontline|drone\s+attack|"
        r"insurgents?|terror(?:ism|ist)|clash(?:es)?|shelling|invasion|border\s+clash|"
        r"south\s+china\s+sea|taiwan\s+strait|espionage|cyberattack|weapons?|arms\s+deal)\b|"
        r"战争|停火|和谈|空袭|导弹|核潜艇|无核三原则|安保三文件|军演|国防|防务|军事|冲突|"
        r"以军|加沙|真主党|黎巴嫩|乌克兰|泽连斯基|南千岛群岛|台海|南海|北约|武装|袭击)",
        low,
    ):
        # If title is primarily about EU accession / bilateral diplomacy without combat, classify as diplomacy
        if re.search(r"(入盟谈判|外交|峰会|访问|\b(?:accession\s+talks|summit|diplomatic|envoy|ambassador)\b)", title_low) and not re.search(
            r"(军演|停火|以军|导弹|核潜艇|安保|\b(?:airstrike|missile|nuclear|troops|clash|ceasefire|pacifist)\b)",
            title_low,
        ):
            return "diplomacy"
        return "security"

    # 3. Elections & Domestic Governance
    if re.search(
        r"(\b(?:election|vote[sd]?|voting|ballot|impeach(?:ed|ment)?|removed\s+from\s+office|"
        r"ousted|resign(?:s|ed|ation)?|cabinet|feuding\s+cabinet|parliament|congress|senate|"
        r"house\s+votes?|veto|protest(?:s|ers)?|riots?|police\s+deploy|coup\b|opposition|"
        r"prime\s+minister|president(?:ial)?|vice[\s\-]president|supreme\s+court|constitution|"
        r"corruption\s+trial|referendum|coalition|party\s+leader)\b|"
        r"弹劾|罢免|大选|选举|议会|众议院|参议院|国会|内阁|副总统|总统|首相|总理|示威|骚乱|政变|修宪|否决)",
        title_low,
    ):
        # If bilateral/foreign-policy focus in title, prefer diplomacy
        if re.search(r"(外交部|中方回应|美方|日方|\b(?:foreign\s+ministry|bilateral|summit|treaty|ambassador)\b)", title_low):
            return "diplomacy"
        return "governance"

    # 4. Great Powers & Diplomacy
    return "diplomacy"


def classify_category(c: dict[str, Any], channel: str = "tech") -> str:
    """Classify into channel-specific categories."""
    if channel == "finance":
        return _classify_finance_category(c)
    if channel == "geopolitics":
        return _classify_geopolitics_category(c)

    title_all = cluster_titles_text(c)
    snippet = c.get("snippet") or ""
    url = c.get("canonical_url") or ""
    title_low = title_all.lower()
    url_path = path_of(url)
    low = f"{title_all} {snippet[:180]} {url_path}".lower()
    host = host_of(url)
    fams = set(c.get("families") or [])

    # 1. Capital & Regulation & Industry Strategy (match on title + structured funding/valuation, not background snippet)
    if (
        (c.get("funding_usd_m") is not None and c["funding_usd_m"] >= 5.0)
        or (c.get("valuation_usd_b") is not None and c["valuation_usd_b"] >= 1.0)
        or re.search(
            r"(融资|估值|领投|收购|并购|ipo|上市|起诉|检察长|法案|监管|罚款|罚单|和解|"
            r"ftc|doj|antitrust|反垄断|lawsuit|raises\s+(?:\$|€|£)|funding|series\s+[a-h]|"
            r"financing|chips?\s+export|出口.*芯片|settlement|财报|营收|业绩|市值)",
            title_low,
        )
    ):
        return "capital"

    # 2. Frontier Models & Model Benchmarks
    if re.search(
        r"(\b(?:gemini|deepseek|claude|gpt|llama|qwen|mistral|grok|veo|sora|kimi|minimax|glm|gemma|phi)\b"
        r"|大模型|语音模型|视频模型|世界模型|基准测试|benchmark|eval(?:uation)?\s+harness|"
        r"model\s+release|frontier\s+ai|open[\s\-]weight|推理模型|多模态模型)",
        title_low,
    ) and not c.get("gh_repo"):
        return "models"

    # 3. Open Source & Developer Infra
    if (
        c.get("from_gh_trending")
        or c.get("gh_repo")
        or host == "github.com"
        or re.search(
            r"(open[\s\-]source|开源|\brust\b.*(?:engine|runtime|compiler|replacement)|"
            r"sqlite|postgres|kubernetes|docker|linux\s+kernel|compiler|\bsdk\b|\bcli\b|"
            r"/releases/|developer\s+tool|dev\s+tool|coding\s+agent)",
            low,
        )
    ):
        if re.search(r"zero-day|0-day|cve-202", low):
            return "wildcards"
        return "opensource"

    # 4. Wildcards (science, math, security zero-days, essays, unexpected discoveries, low-heat demos)
    if (
        c.get("is_personal_demo")
        and evaluate_g1_blocked(c)
    ) or re.search(
        r"(zero-day|0-day|privilege\s+escalation|permission\s+bypass|cve-202|state\s+of\s+emergency|"
        r"cyberattack|data\s+breach|theorem|conjecture|biology|longevity|rare\s+earth|稀土|"
        r"quantum|核聚变|fusion|neuroscience|outbreak|arxiv|essay|retrospective|charts?\s+show)",
        low,
    ) or any(f in fams for f in ("quanta",)):
        return "wildcards"

    # 5. Products & Launches
    if (
        "yc_launches" in fams
        or "producthunt" in fams
        or host in ("ycombinator.com", "producthunt.com")
        or re.search(
            r"(launch(?:es|ed)?|platform|app\b|wearable|smart\s+ring|smart\s+glasses|product|feature|"
            r"推出|发布|上线|测评|实测|体验|工作台|插件|工具|computer\s+use|browser|desktop)",
            low,
        )
    ):
        return "products"

    return "wildcards"


def primary_platform_key(c: dict[str, Any]) -> str:
    """Platform bucket for enforcing max-2-per-platform diversity cap in recommended_deep_reads."""
    fams = c.get("families") or []
    host = host_of(c.get("canonical_url") or "")
    if c.get("from_gh_trending") or fams == ["github_trending"]:
        return "github_trending"
    if fams == ["yc_launches"]:
        return "yc_launches"
    if fams == ["36kr"]:
        return "36kr"
    if fams == ["hn"]:
        return "hn"
    if fams == ["wallstreetcn"]:
        return "wallstreetcn"
    if fams == ["cls"]:
        return "cls"
    if any(host == h or host.endswith("." + h) for h in TIER1_HOSTS):
        return f"official:{host}"
    if len(fams) >= 2:
        # Multi-source corroborated story: bucket by canonical host rather than alphabetical fams[0]
        return f"multi:{host or fams[0]}"
    return fams[0] if fams else (host or "other")


def is_roundup_item(c: dict[str, Any]) -> bool:
    if c.get("is_roundup_digest"):
        return True
    title = c.get("title") or ""
    if ROUNDUP_DIGEST_RE.search(title):
        return True
    for s_name in c.get("sources") or []:
        if any(k in str(s_name) for k in ("精选周刊", "AI 日报", "BestBlogs")):
            return True
    return False


def select_recommendations(
    ranked: list[dict[str, Any]],
    mode: str,
    channel: str = "tech",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build tiered-depth recommendations:
    - tech: recommended_deep_focus (4-5 daily), recommended_deep_reads (8-10), recommended_quick_signals (6-8)
    - finance/geopolitics: recommended_deep_focus (3-4 daily, cross-category balanced, max 2/media),
      recommended_quick_signals (4-6 daily, disjoint from deep_focus)
    - verify_queue (top 18 non-roundup items sorted by verify_priority)
    """
    eligible = [
        c
        for c in ranked
        if (not c.get("is_already_sent") or c.get("followup_candidate"))
        and not c.get("sent_in_same_slot")
        and not is_roundup_item(c)
    ]

    if channel in ("finance", "geopolitics"):
        if mode == "evening":
            focus_target_max = 3
            deep_target_max = 3
            quick_target_max = 0
        elif mode == "weekly":
            focus_target_max = 5
            deep_target_max = 10
            quick_target_max = 6
        else:
            focus_target_max = 4
            deep_target_max = 8
            quick_target_max = 6
    elif mode == "evening":
        focus_target_max = 3
        deep_target_max = 3
        quick_target_max = 0
    elif mode == "weekly":
        focus_target_max = 6
        deep_target_max = 12
        quick_target_max = 8
    else:
        focus_target_max = 5
        deep_target_max = 10
        quick_target_max = 8

    non_blocked = [c for c in eligible if not c.get("g1_blocked")]

    # --- Pass 1A: Tiered Deep Focus (cross-category diversity, max 2 per media/platform) ---
    deep_focus: list[dict[str, Any]] = []
    focus_ids: set[str] = set()
    focus_plat_counts: dict[str, int] = {}
    focus_cat_counts: dict[str, int] = {}
    max_per_cat_focus = 1 if (channel in ("finance", "geopolitics") and mode == "daily") else (2 if mode != "evening" else 3)

    def _add_focus(c: dict[str, Any]) -> None:
        deep_focus.append(c)
        focus_ids.add(c["id"])
        plat = primary_platform_key(c)
        focus_plat_counts[plat] = focus_plat_counts.get(plat, 0) + 1
        cat = c["suggested_category"]
        focus_cat_counts[cat] = focus_cat_counts.get(cat, 0) + 1

    # Prefer distinct categories first while respecting score order & max 2 per platform
    for c in non_blocked:
        if len(deep_focus) >= focus_target_max:
            break
        plat = primary_platform_key(c)
        cat = c["suggested_category"]
        if focus_plat_counts.get(plat, 0) >= 2:
            continue
        if focus_cat_counts.get(cat, 0) >= max_per_cat_focus:
            continue
        # For finance/geopolitics deep_focus, avoid heavily penalized items (e.g. local crime)
        if channel in ("finance", "geopolitics") and float((c.get("score_breakdown") or {}).get("penalty") or 0.0) <= -15.0:
            continue
        _add_focus(c)

    # Relax category cap up to 2/cat if deep_focus has < target items
    if len(deep_focus) < focus_target_max:
        for c in non_blocked:
            if len(deep_focus) >= focus_target_max:
                break
            if c["id"] in focus_ids:
                continue
            plat = primary_platform_key(c)
            cat = c["suggested_category"]
            if focus_plat_counts.get(plat, 0) >= 2:
                continue
            if focus_cat_counts.get(cat, 0) >= 2:
                continue
            if channel in ("finance", "geopolitics") and float((c.get("score_breakdown") or {}).get("penalty") or 0.0) <= -15.0:
                continue
            _add_focus(c)

    # Final fallback if still < min(4, focus_target_max)
    if len(deep_focus) < min(4, focus_target_max):
        for c in non_blocked:
            if len(deep_focus) >= focus_target_max:
                break
            if c["id"] in focus_ids:
                continue
            plat = primary_platform_key(c)
            if focus_plat_counts.get(plat, 0) >= 2:
                continue
            _add_focus(c)

    # Guarantee >= 1 qualifying opensource item inside recommended_deep_focus (tech daily/weekly only)
    if channel == "tech" and mode != "evening" and focus_cat_counts.get("opensource", 0) == 0:
        os_cands = [
            c
            for c in non_blocked
            if c["suggested_category"] == "opensource"
            and c["id"] not in focus_ids
            and (
                c["score"] >= 25.0
                or int(c.get("gh_stars_total") or 0) >= 500
                or int(c.get("gh_stars_today") or 0) >= 200
            )
            and focus_plat_counts.get(primary_platform_key(c), 0) < 2
        ]
        if os_cands:
            best_os = os_cands[0]
            if len(deep_focus) >= focus_target_max:
                drop_idx = len(deep_focus) - 1
                for idx in range(len(deep_focus) - 1, 1, -1):
                    if focus_cat_counts.get(deep_focus[idx]["suggested_category"], 0) > 1:
                        drop_idx = idx
                        break
                removed = deep_focus.pop(drop_idx)
                focus_ids.discard(removed["id"])
                p_rem = primary_platform_key(removed)
                focus_plat_counts[p_rem] = max(0, focus_plat_counts.get(p_rem, 1) - 1)
                c_rem = removed["suggested_category"]
                focus_cat_counts[c_rem] = max(0, focus_cat_counts.get(c_rem, 1) - 1)
            _add_focus(best_os)

    deep_focus.sort(key=lambda x: (x.get("g1_blocked", False), -x["score"]))

    # --- Pass 1B: Backward-compatible recommended_deep_reads (8-10 items) ---
    deep_reads: list[dict[str, Any]] = list(deep_focus)
    selected_ids: set[str] = set(focus_ids)
    platform_counts: dict[str, int] = dict(focus_plat_counts)
    cat_counts: dict[str, int] = dict(focus_cat_counts)

    def _can_add_deep(c: dict[str, Any], enforce_g1_top3: bool = True) -> bool:
        if c["id"] in selected_ids:
            return False
        plat = primary_platform_key(c)
        if platform_counts.get(plat, 0) >= 2:
            return False
        cat = c["suggested_category"]
        if c.get("g1_blocked"):
            if enforce_g1_top3 and len(deep_reads) < 3:
                return False
            if cat == "products" and cat_counts.get("products", 0) == 0:
                return False
            if cat != "wildcards":
                return False
        return True

    def _add_deep(c: dict[str, Any]) -> None:
        deep_reads.append(c)
        selected_ids.add(c["id"])
        plat = primary_platform_key(c)
        platform_counts[plat] = platform_counts.get(plat, 0) + 1
        cat = c["suggested_category"]
        cat_counts[cat] = cat_counts.get(cat, 0) + 1

    for c in non_blocked:
        if len(deep_reads) >= deep_target_max:
            break
        if _can_add_deep(c):
            _add_deep(c)

    def _ensure_category_floor(target_cat: str, predicate: Any) -> None:
        if mode == "evening" or cat_counts.get(target_cat, 0) > 0:
            return
        cands = [
            c
            for c in non_blocked
            if c["suggested_category"] == target_cat
            and c["id"] not in selected_ids
            and predicate(c)
        ]
        if not cands:
            return
        best = cands[0]
        if len(deep_reads) >= deep_target_max:
            drop_idx = len(deep_reads) - 1
            for idx in range(len(deep_reads) - 1, 2, -1):
                if deep_reads[idx]["id"] in focus_ids:
                    continue
                if cat_counts.get(deep_reads[idx]["suggested_category"], 0) > 1:
                    drop_idx = idx
                    break
            removed = deep_reads.pop(drop_idx)
            selected_ids.discard(removed["id"])
            p_rem = primary_platform_key(removed)
            platform_counts[p_rem] = max(0, platform_counts.get(p_rem, 1) - 1)
            c_rem = removed["suggested_category"]
            cat_counts[c_rem] = max(0, cat_counts.get(c_rem, 1) - 1)
        _add_deep(best)

    if channel == "tech":
        _ensure_category_floor(
            "opensource",
            lambda c: c["score"] >= 25.0 or int(c.get("gh_stars_total") or 0) >= 500 or int(c.get("gh_stars_today") or 0) >= 200,
        )
        _ensure_category_floor(
            "products",
            lambda c: c["score"] >= 30.0,
        )

    deep_reads.sort(key=lambda x: (x.get("g1_blocked", False), -x["score"]))

    # --- Pass 2: Quick signals (6-8 crisp signals disjoint from recommended_deep_focus) ---
    quick_signals: list[dict[str, Any]] = []
    if quick_target_max > 0:
        quick_plat_counts: dict[str, int] = {}
        ordered_for_quick = [c for c in eligible if c["id"] not in focus_ids and not c.get("g1_blocked")] + [
            c for c in eligible if c["id"] not in focus_ids and c.get("g1_blocked")
        ]
        for cap in (2, 3):
            for c in ordered_for_quick:
                if len(quick_signals) >= quick_target_max:
                    break
                if any(q["id"] == c["id"] for q in quick_signals):
                    continue
                plat = primary_platform_key(c)
                if quick_plat_counts.get(plat, 0) >= cap:
                    continue
                quick_signals.append(c)
                quick_plat_counts[plat] = quick_plat_counts.get(plat, 0) + 1
            if len(quick_signals) >= quick_target_max:
                break

    # --- Pass 3: Verify queue (top 18 non-roundup eligible items, must_verify pinned first) ---
    verify_pool = sorted(
        eligible,
        key=lambda c: (-int(bool(c.get("must_verify"))), -float(c.get("verify_priority") or 0.0), -c["score"]),
    )
    verify_queue = [
        {
            "id": c["id"],
            "title": c["title"],
            "canonical_url": c["canonical_url"],
            "source_urls": c.get("source_urls") or [],
            "score": c["score"],
            "verify_priority": c["verify_priority"],
            "must_verify": c["must_verify"],
            "must_verify_reasons": c["must_verify_reasons"],
            "g1_blocked": c["g1_blocked"],
            "suggested_category": c["suggested_category"],
            "signal_badge": c["signal_badge"],
            "distinct_families": c.get("distinct_families", 1),
            "families": c.get("families") or [],
            "funding_usd_m": c.get("funding_usd_m"),
            "valuation_usd_b": c.get("valuation_usd_b"),
            "followup_candidate": c.get("followup_candidate", False),
        }
        for c in verify_pool[:18]
    ]

    return deep_focus, deep_reads, quick_signals, verify_queue


def main(argv: list[str] | None = None) -> int:
    today_bj = datetime.now(BJ_TZ).date().isoformat()
    parser = argparse.ArgumentParser(description="Score, apply guardrails, and rank candidates for pigeon-post.")
    parser.add_argument(
        "--channel",
        choices=("tech", "finance", "geopolitics"),
        default=None,
        help="News channel (defaults to input JSON channel or tech)",
    )
    parser.add_argument("--mode", choices=("daily", "evening", "weekly"), default="daily")
    parser.add_argument("--date", dest="day", default=None, help="Target date YYYY-MM-DD")
    parser.add_argument("--input", dest="input_path", default=None, help="Input JSON from collect_candidates.py (default stdin)")
    parser.add_argument("--output", dest="output_path", default=None, help="Output JSON path (default stdout)")
    parser.add_argument(
        "--ignore-today-history",
        action="store_true",
        default=False,
        help="Ignore same-day history markers while preserving prior 29-day deduplication.",
    )
    args = parser.parse_args(argv)

    if args.input_path:
        raw_text = Path(args.input_path).read_text(encoding="utf-8")
    else:
        raw_text = sys.stdin.read()

    if not raw_text.strip():
        sys.stderr.write("ranker.py: empty input\n")
        return 1

    payload = json.loads(raw_text)
    meta = payload.get("meta") or {}
    channel = args.channel or payload.get("channel") or meta.get("channel") or "tech"
    if channel not in ("tech", "finance", "geopolitics"):
        channel = "tech"

    target_day_str = args.day or meta.get("date") or today_bj
    ref_utc = parse_dt_utc(meta.get("reference_utc")) or datetime.now(UTC)

    candidates = payload.get("candidates") or []
    ranked: list[dict[str, Any]] = []
    filtered_counts: dict[str, int] = {"nsfw": 0, "noise_stock_hiring_ent": 0}

    for c in candidates:
        item = dict(c)

        # Defense-in-depth: roundup digests never carry extracted deal money or must_verify
        if is_roundup_item(item):
            item["is_roundup_digest"] = True
            item["funding_usd_m"] = None
            item["valuation_usd_b"] = None
            item["deal_type"] = None

        # Optional --ignore-today-history for same-day test reruns (keeps prior 29 days dedup intact)
        if args.ignore_today_history:
            item["sent_in_same_slot"] = False
            prior_only = [h for h in (item.get("matched_history") or []) if h.get("day") != target_day_str]
            item["matched_history"] = prior_only
            if not prior_only:
                item["is_already_sent"] = False
                item["followup_candidate"] = False

        penalty, hard_reject = compute_penalty(item, channel=channel)
        if hard_reject is not None:
            filtered_counts[hard_reject] = filtered_counts.get(hard_reject, 0) + 1
            continue

        heat, heat_source, heat_components = compute_heat(item, args.mode, channel=channel)
        authority = compute_authority(item, channel=channel)
        convergence = compute_convergence(item)
        magnitude = compute_magnitude(item, channel=channel)
        freshness = compute_freshness(item, ref_utc, args.mode)
        founder_fit, founder_dims = compute_founder_fit(item, channel=channel)

        raw_score = heat + authority + convergence + magnitude + freshness + founder_fit + penalty
        score = round(max(0.0, min(100.0, raw_score)), 2)

        g1_blocked = evaluate_g1_blocked(item) if channel == "tech" else False
        if item.get("is_roundup_digest"):
            must_verify, must_verify_reasons = False, []
        else:
            must_verify, must_verify_reasons = evaluate_must_verify(item, authority, magnitude)
        suggested_category = classify_category(item, channel=channel)
        signal_badge = build_signal_badge(item, authority, must_verify, channel=channel)

        v_prio = score + (100.0 if must_verify else 0.0)
        if must_verify and int(item.get("distinct_families") or 1) == 1:
            v_prio += 15.0
        if item.get("funding_usd_m") and item["funding_usd_m"] >= 1000.0:
            v_prio += 20.0

        item["score"] = score
        item["score_breakdown"] = {
            "heat": heat,
            "heat_source": heat_source,
            "heat_components": heat_components,
            "authority": authority,
            "convergence": convergence,
            "magnitude": magnitude,
            "freshness": freshness,
            "founder_fit": founder_fit,
            "founder_fit_dims": founder_dims,
            "penalty": penalty,
        }
        item["g1_blocked"] = g1_blocked
        item["must_verify"] = must_verify
        item["must_verify_reasons"] = must_verify_reasons
        item["verify_priority"] = round(v_prio, 2)
        item["suggested_category"] = suggested_category
        item["signal_badge"] = signal_badge
        item["primary_platform"] = primary_platform_key(item)
        ranked.append(item)

    ranked.sort(
        key=lambda x: (
            -x["score"],
            -int(bool(x["must_verify"])),
            -int(x.get("distinct_families") or 1),
            -int(x.get("hn_points") or 0),
        )
    )

    deep_focus, deep_reads, quick_signals, verify_queue = select_recommendations(ranked, args.mode, channel=channel)

    out_meta = dict(meta)
    out_meta.update(
        {
            "channel": channel,
            "ranker_mode": args.mode,
            "ranker_date": target_day_str,
            "ignore_today_history": bool(args.ignore_today_history),
            "input_candidates": len(candidates),
            "ranked_candidates": len(ranked),
            "filtered_counts": filtered_counts,
            "roundup_filtered_count": sum(1 for c in ranked if is_roundup_item(c)),
            "g1_blocked_count": sum(1 for c in ranked if c["g1_blocked"]),
            "must_verify_count": sum(1 for c in ranked if c["must_verify"]),
            "deep_focus_count": len(deep_focus),
            "deep_reads_count": len(deep_reads),
            "quick_signals_count": len(quick_signals),
            "verify_queue_count": len(verify_queue),
        }
    )

    result = {
        "channel": channel,
        "meta": out_meta,
        "coverage_warnings": payload.get("coverage_warnings") or [],
        "feed_health": payload.get("feed_health") or [],
        "verify_queue": verify_queue,
        "recommended_deep_focus": deep_focus,
        "recommended_deep_reads": deep_reads,
        "recommended_quick_signals": quick_signals,
        "ranked": ranked,
    }

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output_path:
        Path(args.output_path).write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
