#!/usr/bin/env python3
"""Deterministic multi-source candidate collector for pigeon-post.

Zero external dependencies (Python 3 stdlib only).
Strictly read-only access to local SQLite databases (yarr, TrendRadar, reading.sqlite3).
Never modifies any database, subscription, or external state.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import email.utils
import gzip
import html
from html.parser import HTMLParser
import json
import math
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from . import config
except ImportError:
    import config

BJ_TZ = timezone(timedelta(hours=8))
UTC = timezone.utc

DEFAULT_YARR_DB = config.get_yarr_db()
DEFAULT_TRENDRADAR_DIR = config.get_trendradar_dir()
DEFAULT_HISTORY_DB = config.get_history_db()
DEFAULT_FEEDS_FILE = config.get_feeds_file()
LOCAL_PROXY_URL = config.get_proxy_url() or ""

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_PROXY_OPEN_CACHE: bool | None = None

# --- Tracking & URL normalization ---
DROP_QUERY_KEYS = {
    "gclid",
    "fbclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "ref_url",
    "source",
    "spm",
    "from",
    "share_token",
    "s",
    "si",
    "feature",
    "t",
}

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

# --- Feed family mapping ---
YARR_FEED_FAMILIES: dict[int, str] = {
    1: "latentspace",
    2: "bestblogs",
    3: "simonwillison",
    4: "interconnects",
    5: "techcrunch",
    6: "crunchbase",
    7: "yc_blog",
    8: "36kr",
    9: "producthunt",
    10: "hn",  # Show HN -> same "hn" family as HN frontpage
    11: "sspai",
    12: "ifanr",
    13: "agents_radar",
    14: "huggingface",
    15: "github_releases",
    16: "quanta",
    17: "mit_tr",
    18: "hn",  # YC Launch HN via hnrss
    19: "a16z",
    20: "github_trending",
    21: "github_trending",
    22: "hn",  # HN frontpage
}

# --- 36kr pre-filtering patterns ---
KR36_NOISE_RE = re.compile(
    r"(逆回购|涨停|跌停|两市融资余额|融资余额|券商晨会|早盘|午评|收评|"
    r"三大指数|集体高开|集体低开|高开\d|低开\d|开盘涨|开盘跌|收盘涨|收盘跌|"
    r"沪指|深成指|创业板指|科创50|恒指|恒生指数|恒生科技指数|北证50|"
    r"北向资金|南向资金|主力资金|龙虎榜|中间价报|下调\d+点|上调\d+点|"
    r"失业率|经济增速|GDP增速|CPI|PPI|PMI|住宅建筑商信心|央行今日进行|"
    r"加息步伐|降息预期|LPR|MLF|SHIBOR|外汇储备|国债期货|现货黄金|布伦特原油|"
    r"WTI原油|油价|金价|涨超\d|跌超\d|拉升\d|跳水|成交额突破|ETF规模|"
    r"回购股份|减持|增持|业绩预告|业绩快报|净利同比|股价报|申购|中签|"
    r"投资避雷针|每日收评|焦点复盘|美股收盘|美股三大期指|美元“出现回调|"
    r"新股申购|主力净流入|板块走强|板块异动|震荡走高|震荡走低)",
    re.I,
)

KR36_HARD_KEEP_TECH_RE = re.compile(
    r"(AI|人工智能|大模型|LLM|Agent|智能体|算力|芯片|半导体|光刻|GPU|NPU|TPU|"
    r"机器人|具身智能|自动驾驶|脑机|量子|核聚变|商业航天|卫星|生物医药|基因|创新药|FDA|"
    r"硬件|穿戴|AR|VR|XR|数据中心|开源|模型|语音模型|视频模型|网络安全|零日漏洞|"
    r"OpenAI|Anthropic|Claude|Google|谷歌|Gemini|DeepSeek|Meta|Apple|苹果|"
    r"Microsoft|微软|NVIDIA|英伟达|AMD|Intel|TSMC|台积电|Databricks|SpaceX|Tesla|特斯拉|"
    r"字节|豆包|阿里|千问|腾讯|华为|昇腾|小米|宇树|智谱|月之暗面|MiniMax|"
    r"融资|领投|估值|独角兽|并购|收购|IPO|上市|监管|法案|FTC|反垄断|起诉|专利|发布会)",
    re.I,
)

KR36_MONEY_RE = re.compile(
    r"((?:\$|€|£|USD|EUR|GBP|JPY)\s*\d+(?:\.\d+)?\s*(?:[BMK]|billion|million)\b|"
    r"\d+(?:\.\d+)?\s*(?:亿|千万|百万)\s*(?:美元|人民币|元|欧元|英镑|日元|日圆|港元)|"
    r"(?:超亿元|数亿元|数千万|亿元级|千万级)\s*(?:融资|美元|人民币)?)",
    re.I,
)

# --- TrendRadar filters ---
TR_FINANCE_NOISE_RE = re.compile(
    r"(【早报】|早餐FM|早报[｜|丨:：]|8点1氪|美股收盘|美股三大期指|【焦点复盘】|【每日收评】|"
    r"投资避雷针|【数读IPO】|今夜看点|午评|收评|盘前|盘后|全线溃败|"
    r"两市融资|逆回购|涨停|跌停|沪指|创业板指|锁定退市|上交所最新发声)",
    re.I,
)

TR_GENERAL_TECH_KW_RE = re.compile(
    r"(AI|人工智能|大模型|LLM|Agent|智能体|芯片|半导体|算力|GPU|光刻|量子|核聚变|"
    r"机器人|具身|自动驾驶|脑机|生物医药|基因|创新药|医疗AI|商业航天|卫星|火箭|"
    r"开源|GitHub|算法|网络安全|零日漏洞|数据中心|融资|估值|独角兽|IPO|并购|收购|"
    r"OpenAI|Anthropic|Claude|Gemini|Google|谷歌|DeepSeek|Meta|Apple|苹果|"
    r"微软|Microsoft|英伟达|NVIDIA|AMD|台积电|特斯拉|Tesla|马斯克|SpaceX|Databricks|"
    r"字节|豆包|阿里|千问|腾讯|华为|昇腾|鸿蒙|小米汽车|智谱|宇树)",
    re.I,
)

# --- Roundup & Personal demo detectors ---
ROUNDUP_RE = re.compile(
    r"(8点1氪|派早报|早报[｜|丨:：]|【早报】|早餐FM|日报[｜|丨:：]|晚报[｜|丨:：]|"
    r"AI\s*日报|\[AINews\]|\bAINews\b|The\s+Download\s*:|周刊|每周精选|"
    r"BestBlogs|Agents\s*Radar|Weekly\s+Digest|Daily\s+Digest|Newsletter|Roundup|"
    r"每日收评|焦点复盘|今夜看点|投资避雷针|一周热闻|今日热榜|早间必读)",
    re.I,
)

PERSONAL_DEMO_HOST_SUFFIXES = (
    ".vercel.app",
    ".netlify.app",
    ".pages.dev",
    ".fly.dev",
    ".replit.app",
    ".streamlit.app",
    ".glitch.me",
    ".herokuapp.com",
    ".surge.sh",
)

PERSONAL_DEMO_TITLE_RE = re.compile(
    r"(^\s*Show\s+HN\s*:|\bI\s+(?:built|made|created|wrote|hacked)\b|"
    r"\bI'm\s+\d+\s+and\s+built\b|\bmy\s+side\s+project\b|\bweekend\s+project\b)",
    re.I,
)

# --- Funding & Valuation extraction (multi-currency) ---
CURRENCY_TO_USD: dict[str, float] = {
    "$": 1.0,
    "us$": 1.0,
    "usd": 1.0,
    "dollar": 1.0,
    "dollars": 1.0,
    "美元": 1.0,
    "美金": 1.0,
    "€": 1.08,
    "eur": 1.08,
    "euro": 1.08,
    "euros": 1.08,
    "欧元": 1.08,
    "£": 1.27,
    "gbp": 1.27,
    "pound": 1.27,
    "pounds": 1.27,
    "英镑": 1.27,
    "jpy": 1.0 / 150.0,
    "yen": 1.0 / 150.0,
    "日元": 1.0 / 150.0,
    "日圆": 1.0 / 150.0,
    "cny": 1.0 / 7.1,
    "rmb": 1.0 / 7.1,
    "人民币": 1.0 / 7.1,
    "元": 1.0 / 7.1,
    "hk$": 1.0 / 7.8,
    "hkd": 1.0 / 7.8,
    "港元": 1.0 / 7.8,
    "港币": 1.0 / 7.8,
    "韩元": 1.0 / 1380.0,
}

FUNDING_CONTEXT_RE = re.compile(
    r"(rais(?:e|es|ed|ing)|funding|funded|series\s+[a-h]|seed\s+round|pre-seed|"
    r"invest(?:ment|s|ed|ing)|acquir(?:e|es|ed|ing)|acquisition|buyout|merge(?:r|d)?|"
    r"fine[ds]?|penalty|settlement|financing|round|"
    r"融资|募资|筹资|领投|获投|获.*投资|收购|并购|罚款|罚单|和解金|芯片融资)",
    re.I,
)

NON_FUNDING_MONEY_RE = re.compile(
    r"(trade\s+\$|simulated|market\s+cap|revenue|arr\b|credit\s+line|credit\s+facility|"
    r"市值蒸发|市值|成交额|逆回购|信托|财产|遗产|财富捐|授信|销售目标|销售额|订单|营收|净利|亏损|回购)",
    re.I,
)

# Prefix currency: $100M, €1.91B, £50M, USD 500M, EUR 200M, GBP 40M, JPY 30B
EN_PREFIX_AMOUNT_RE = re.compile(
    r"(US\$|\$|€|£|HK\$|\bUSD\b|\bEUR\b|\bGBP\b|\bJPY\b|\bCNY\b|\bRMB\b)\s*"
    r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(trillion|billion|million|thousand|[TBMK])\b",
    re.I,
)
# Suffix currency: 30 billion yen, 300 million euros, 50M GBP, 30B JPY
EN_SUFFIX_AMOUNT_RE = re.compile(
    r"\b(\d+(?:,\d{3})*(?:\.\d+)?)\s*(trillion|billion|million|thousand|[TBMK])\s*"
    r"(USD|EUR|GBP|JPY|CNY|RMB|HKD|dollars?|euros?|pounds?|yen)\b",
    re.I,
)
ZH_AMOUNT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:多|余|左右)?\s*(万亿|千亿|百亿|亿|千万|百万)\s*"
    r"(美元|美金|日元|日圆|欧元|英镑|港元|港币|韩元|人民币|元)?",
    re.I,
)
ZH_NON_DEAL_AFTER_RE = re.compile(
    r"^\s*(?:多|余)?\s*(?:银行)?(?:授信|信贷|额度|订单|合同|市值|营收|收入|销售|GMV|流水|亏损|利润|"
    r"预算|支出|补贴|回购|参数|token|用户|月活|日活|下载|浏览|调用|点击|条|个|人|次|台|辆|颗|片|股|只)",
    re.I,
)
ZH_NON_DEAL_BEFORE_RE = re.compile(
    r"(?:市值|蒸发|暴增|暴涨|暴跌|营收|收入|销售目标|销售额|GMV|订单|合同|授信|信贷|回购|预算|亏损|净利|成交额|逆回购)[达超约近为至破]?\s*$",
    re.I,
)
ZH_LOCAL_DEAL_RE = re.compile(
    r"(融资|募资|筹资|领投|获投|投资|收购|并购|罚款|罚单|和解|估值|[A-H]\+?轮|天使轮|种子轮|Pre-[A-D])",
    re.I,
)

VALUATION_EN_RE = re.compile(
    r"(?:valuation(?:\s+of)?|valued\s+at|at\s+(?:a\s+)?)\s*(US\$|\$|€|£)\s*(\d+(?:\.\d+)?)\s*(trillion|billion|million|[TBM])\b"
    r"|(US\$|\$|€|£)\s*(\d+(?:\.\d+)?)\s*(trillion|billion|million|[TBM])\s+valuation\b",
    re.I,
)
VALUATION_ZH_RE = re.compile(
    r"估值(?:达|高达|超|约|近|为|至)?\s*(\d+(?:\.\d+)?)\s*(万亿|亿)\s*(美元|美金|日元|日圆|欧元|英镑|港元|港币|人民币|元)?",
    re.I,
)

# --- Domain authority tiers for canonical URL selection ---
TIER1_DOMAINS = (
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
    "arxiv.org",
    "seclists.org",
    "simonsfoundation.org",
)
TIER2_DOMAINS = (
    "techcrunch.com",
    "theverge.com",
    "wired.com",
    "bloomberg.com",
    "reuters.com",
    "ft.com",
    "wsj.com",
    "economist.com",
    "nytimes.com",
    "foreignpolicy.com",
    "cnbc.com",
    "bbc.com",
    "bbc.co.uk",
    "theguardian.com",
    "aljazeera.com",
    "scmp.com",
    "theinformation.com",
    "arstechnica.com",
    "technologyreview.com",
    "quantamagazine.org",
    "nature.com",
    "science.org",
    "simonwillison.net",
    "latent.space",
    "interconnects.ai",
    "news.crunchbase.com",
    "ycombinator.com",
    "a16z.com",
    "speedrun.substack.com",
)
PREMIUM_NEWS_DOMAINS = (
    "ft.com",
    "wsj.com",
    "economist.com",
    "nytimes.com",
    "foreignpolicy.com",
    "bloomberg.com",
    "reuters.com",
)
CN_MEDIA_DOMAINS = (
    "wallstreetcn.com",
    "cls.cn",
    "ifanr.com",
    "sspai.com",
    "36kr.com",
    "thepaper.cn",
    "ifeng.com",
    "caixin.com",
)

# --- Channel RSS configurations (finance & geopolitics) ---
# Tuple: (display_name, source_family, rss_url, is_dedicated_channel_feed)
FINANCE_RSS_FEEDS: list[tuple[str, str, str, bool]] = [
    ("FT Markets", "ft", "https://www.ft.com/markets?format=rss", True),
    (
        "CNBC Top News",
        "cnbc",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
        False,
    ),
    (
        "CNBC Finance",
        "cnbc",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
        True,
    ),
    ("WSJ Markets", "wsj", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", True),
    ("WSJ Economy", "wsj", "https://feeds.content.dowjones.io/public/rss/socialeconomyfeed", True),
    ("Economist Finance", "economist", "https://www.economist.com/finance-and-economics/rss.xml", True),
]

GEOPOLITICS_RSS_FEEDS: list[tuple[str, str, str, bool]] = [
    ("BBC World", "bbc", "https://feeds.bbci.co.uk/news/world/rss.xml", True),
    ("Guardian World", "guardian", "https://www.theguardian.com/world/rss", True),
    ("FT World", "ft", "https://www.ft.com/world?format=rss", True),
    ("Al Jazeera", "aljazeera", "https://www.aljazeera.com/xml/rss/all.xml", True),
    ("Foreign Policy", "foreignpolicy", "https://foreignpolicy.com/feed/", True),
    ("NYT World", "nyt", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml", True),
    ("SCMP World", "scmp", "https://www.scmp.com/rss/5/feed", True),
    ("Economist Intl", "economist", "https://www.economist.com/international/rss.xml", True),
]

# --- Channel isolation filters ---
FINANCE_TR_EXCLUDE_RE = re.compile(
    r"(【早报】|早餐FM|早报[｜|丨:：]|8点1氪|【焦点复盘】|【每日收评】|"
    r"投资避雷针|今夜看点|午评|收评|盘前|盘后|一图看懂|"
    r"美股收盘[:：]|A股收盘[:：]|港股收盘[:：]|欧股收盘[:：]|"
    r"三大指数.*(?:高开|低开|收涨|收跌)|集体高开|集体低开|早盘|尾盘|"
    r"两市融资余额|逆回购|涨停|跌停|沪指(?:涨|跌|报)|创业板指(?:涨|跌|报)|"
    r"上交所最新发声|锁定退市|财经黄V)",
    re.I,
)

FINANCE_NON_RELEVANT_RE = re.compile(
    r"(\b(?:crossword|wordle|sudoku|horoscope|recipe|oscars|grammys|emmys|"
    r"celebrity|red\s+carpet|box\s+office|netflix\s+show|movie\s+review|"
    r"book\s+review|football|soccer|premier\s+league|nba\b|nfl\b|mlb\b|nhl\b|"
    r"world\s+cup|olympics|tennis|golf\s+tournament|f1\s+race|"
    r"phone\s+review|camera\s+review|laptop\s+review|best\s+gadgets?|"
    r"epstein\s+files?)\b|"
    r"刹车设计|尊界|车祸|召回|爱泼斯坦|众院.*推翻.*否决|"
    r"明星|绯闻|综艺|演唱会|电视剧|电影票房|球赛|NBA|世界杯|"
    r"癌症疫苗|mRNA.*疫苗|临床试验)",
    re.I,
)

FINANCE_POSITIVE_RE = re.compile(
    r"(\b(?:fed|federal\s+reserve|fomc|ecb|boj|pboc|boe|central\s+bank|interest\s+rate|"
    r"rate\s+(?:cut|hike)|inflation|cpi|pce|ppi|gdp|payroll|unemployment|jobs?\s+report|"
    r"recession|stagflation|tariff|tariffs|trade\s+deficit|fiscal|treasury|yield|yields|"
    r"bond|bonds|credit|private\s+credit|debt|default|sovereign|currency|dollar|yen|euro|yuan|"
    r"forex|fx\b|gold|oil|crude|brent|wti|copper|commodity|commodities|bitcoin|crypto|etf|"
    r"stock|stocks|equities|s&p\s*500|nasdaq|dow\b|ftse|nikkei|wall\s+street|hedge\s+fund|"
    r"private\s+equity|venture\s+capital|vc\b|bank|banks|banking|jpmorgan|goldman|morgan\s+stanley|"
    r"blackrock|berkshire|citigroup|hsbc|ubs|earnings|revenue|profit|guidance|buyback|dividend|"
    r"ipo|spac|merger|acquisition|buyout|takeover|valuation|market\s+cap|funding|series\s+[a-h]|"
    r"sec\b|cftc|fdic|fca\b|antitrust|fine[ds]?|penalty|settlement|fraud|insider\s+trading|"
    r"polymarket|options?\s+expir|short\s+squeeze|bankruptcy|insolvency|restructuring|capex|"
    r"economy|economic|macro|monetary|liquidity|investor|investors|asset|assets|portfolio|fund|funds)\b|"
    r"美联储|央行|利率|降息|加息|通胀|滞胀|国债|美债|收益率|汇率|美元|日元|人民币|外汇|"
    r"美股|A股|港股|纳指|道指|标普|股指|市值|股价|财报|营收|净利|利润|业绩|回购|分红|期权|买盘|空头|"
    r"原油|布油|黄金|白银|铜价|大宗商品|比特币|ETF|基金|券商|投行|高盛|摩根|贝莱德|伯克希尔|"
    r"融资|估值|并购|收购|IPO|上市|退市|独角兽|风投|私募|信贷|违约|破产|重组|资本|投资|出资|"
    r"证监会|金融监管|反垄断|罚单|罚款|国务院常务会议|中央经济工作会议|经济工作|宏观|关税|贸易|"
    r"算力融资|存储芯片市场|市场规模|成交(?:额|跌破|突破))",
    re.I,
)

FINANCE_GITHUB_OSS_NOISE_RE = re.compile(
    r"(github\.com/|open[\s\-]source\s+(?:library|repo|tool|framework)|show\s+hn:|开源项目|开源代码库)",
    re.I,
)

GEO_NON_RELEVANT_URL_RE = re.compile(
    r"/(?:sport|sports|football|soccer|cricket|tennis|rugby|golf|culture|film|music|tv-and-radio|"
    r"books|artanddesign|food|travel|fashion|lifestyle|lifeandstyle|recipes|crosswords|games|"
    r"entertainment|celebrity|horoscopes|wellbeing|wellness|style)/",
    re.I,
)

GEO_NON_RELEVANT_TITLE_RE = re.compile(
    r"(^\s*(?:Wordle|Crossword|Quiz|Podcast|Watch:|Listen:|Review:|Live\s+blog:)|"
    r"\b(?:premier\s+league|champions\s+league|world\s+cup\s+qualifier|nba\b|nfl\b|box\s+office|"
    r"oscar\s+nomination|grammy|recipe\s+for|best\s+restaurants?|fashion\s+week|royal\s+baby)\b|"
    r"马上评｜.*(?:泼咖啡|不拖堂|家委会|荣梓杉|文艺界|短剧|校园|学生)|"
    r"人民锐评.*(?:家委会|老师|礼物)|纸质短剧|女大学生泼咖啡|网络娱乐用时|充电宝|"
    r"苏式“双面绣”|人文经济学探路者|娱乐圈|明星绯闻|综艺节目|演唱会|票房破|"
    r"网红|景点|旅游攻略|食品安全|高铁霸座|小区物业)",
    re.I,
)

GEO_ZH_REQUIRED_RE = re.compile(
    r"(外交|外交部|中方回应|美方|日方|欧方|俄方|韩方|朝方|以军|巴以|加沙|以色列|伊朗|叙利亚|"
    r"黎巴嫩|也门|胡塞|中东|乌克兰|泽连斯基|俄罗斯|普京|北约|欧盟|欧委会|联合国|G7|金砖|东盟|WTO|"
    r"日本|安保三文件|无核三原则|核潜艇|南千岛群岛|军演|导弹|国防|防务|军费|军事|战争|停火|和谈|冲突|"
    r"美国|特朗普|白宫|国会|众议院|参议院|五角大楼|国务院|拜登|内阁|弹劾|罢免|大选|选举|总统|总理|首相|政变|"
    r"菲律宾|杜特尔特|莎拉|韩国|朝鲜|半岛|印度|巴基斯坦|缅甸|越南|南海|台海|台湾|"
    r"英国|法国|德国|加拿大|墨西哥|巴西|委内瑞拉|古巴|非洲|拉美|拉丁美洲|苏丹|刚果|"
    r"关税|制裁|出口管制|芯片禁令|贸易战|地缘|主权|领土|边境|条约|峰会|访问|大使|驱逐|"
    r"TikTok.*欧盟|欧盟.*罚款|反倾销|跨国|国际局势|周边.*局势)",
    re.I,
)

GEO_EN_PURE_LOCAL_FLUFF_RE = re.compile(
    r"\b(?:shark\s+attack|pet\s+dog|missing\s+cat|lottery\s+winner|weather\s+forecast|"
    r"heatwave\s+tips|holiday\s+gift\s+guide|movie\s+trailer|album\s+review)\b",
    re.I,
)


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


def http_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    allow_proxy_fallback: bool = True,
) -> bytes:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)

    def _decompress_if_gzip(raw: bytes) -> bytes:
        if len(raw) >= 2 and raw[:2] == b"\x1f\x8b":
            try:
                return gzip.decompress(raw)
            except Exception:
                return raw
        return raw

    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err: Exception | None = None
    try:
        with direct_opener.open(req, timeout=timeout) as resp:
            return _decompress_if_gzip(resp.read())
    except Exception as exc:
        last_err = exc

    proxy_url = LOCAL_PROXY_URL or config.get_proxy_url() or ""
    if allow_proxy_fallback and proxy_url and is_proxy_open():
        proxy_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        try:
            with proxy_opener.open(req, timeout=timeout) as resp:
                return _decompress_if_gzip(resp.read())
        except Exception as exc:
            last_err = exc

    raise RuntimeError(f"HTTP fetch failed for {url}: {last_err}")


def strip_html(raw: str | None, max_len: int = 500) -> str:
    if not raw:
        return ""
    text = re.sub(r"<(script|style|noscript|svg|template)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


_HTML_SKIP_TAGS = {
    "script",
    "style",
    "noscript",
    "svg",
    "iframe",
    "form",
    "button",
    "nav",
    "footer",
    "aside",
    "template",
    "menu",
}


class _HTMLToMarkdownParser(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown converter preserving headings, lists, and tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self._skip_depth = 0
        self._in_table_row = False
        self._row_cells: list[str] = []
        self._cell_buf: list[str] | None = None
        self._heading_level = 0
        self._heading_buf: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _HTML_SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4"):
            self._heading_level = int(t[1])
            self._heading_buf = []
        elif t in ("p", "div", "section", "article", "blockquote", "pre", "figure", "figcaption"):
            self.chunks.append("\n\n")
        elif t == "br":
            if self._cell_buf is not None:
                self._cell_buf.append(" ")
            elif self._heading_buf is not None:
                self._heading_buf.append(" ")
            else:
                self.chunks.append("\n")
        elif t == "li":
            self.chunks.append("\n- ")
        elif t == "tr":
            self._in_table_row = True
            self._row_cells = []
        elif t in ("td", "th") and self._in_table_row:
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _HTML_SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4") and self._heading_buf is not None:
            heading_text = re.sub(r"\s+", " ", "".join(self._heading_buf)).strip()
            if heading_text:
                prefix = "#" * max(1, min(4, self._heading_level))
                self.chunks.append(f"\n\n{prefix} {heading_text}\n\n")
            self._heading_buf = None
            self._heading_level = 0
        elif t in ("td", "th") and self._cell_buf is not None:
            cell_text = re.sub(r"\s+", " ", "".join(self._cell_buf)).strip()
            self._row_cells.append(cell_text)
            self._cell_buf = None
        elif t == "tr" and self._in_table_row:
            if any(self._row_cells):
                self.chunks.append("\n| " + " | ".join(self._row_cells) + " |")
            self._in_table_row = False
            self._row_cells = []
        elif t in ("p", "blockquote", "pre", "ul", "ol", "table"):
            self.chunks.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        cleaned = re.sub(r"[ \t\r\f\v]+", " ", data)
        if self._heading_buf is not None:
            self._heading_buf.append(cleaned)
        elif self._cell_buf is not None:
            self._cell_buf.append(cleaned)
        else:
            self.chunks.append(cleaned)


def html_to_markdown(raw: str | None, max_len: int = 6000) -> str:
    if not raw:
        return ""
    if "<" not in raw:
        text = html.unescape(raw).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
    else:
        parser = _HTMLToMarkdownParser()
        try:
            parser.feed(raw)
            parser.close()
        except Exception:
            return strip_html(raw, max_len=max_len)
        joined = "".join(parser.chunks)
        lines: list[str] = []
        for ln in joined.splitlines():
            s = re.sub(r"[ \t]+", " ", ln).strip()
            if s in ("-", "| |", "|"):
                continue
            lines.append(s)
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if len(text) > max_len:
        cut = text[: max_len - 1]
        # Prefer breaking at a paragraph or newline boundary near the end
        nl = cut.rfind("\n\n", int(max_len * 0.75))
        if nl > 0:
            cut = cut[:nl]
        text = cut.rstrip() + "…"
    return text


def parse_dt_utc(val: Any, default_tz: timezone = UTC) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if val <= 0:
            return None
        try:
            return datetime.fromtimestamp(float(val), tz=UTC)
        except (OSError, OverflowError, ValueError):
            return None
    s = str(val).strip()
    if not s or s == "0":
        return None
    # Normalize trailing Z
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Fix fractional seconds with 5 or 7 digits if needed (Python 3.11+ handles most, 3.9/3.10 needs care)
    s_norm = s.replace("T", " ")
    m_frac = re.match(r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\.(\d+)(.*)$", s_norm)
    if m_frac:
        base, frac, rest = m_frac.groups()
        frac = (frac + "000000")[:6]
        s_norm = f"{base}.{frac}{rest}"
    try:
        dt = datetime.fromisoformat(s_norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=default_tz)
        return dt.astimezone(UTC)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:19], fmt).replace(tzinfo=default_tz)
            return dt.astimezone(UTC)
        except ValueError:
            continue
    # RFC 2822 / RSS pubDate fallback (e.g. "Fri, 18 Dec 2026 23:30:31 GMT" or "+0000")
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=default_tz)
            return dt.astimezone(UTC)
    except (TypeError, ValueError, IndexError):
        pass
    return None


def extract_github_repo(url: str) -> tuple[str | None, bool]:
    """Return (owner/repo, is_repo_root_url).

    If the URL points to /pull/, /releases/, /issues/, etc., is_repo_root_url is False.
    """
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
    if owner.lower() in {"topics", "trending", "explore", "search", "orgs", "users", "settings", "login", "sponsors", "features", "marketplace"}:
        return None, False
    if repo.endswith(".git"):
        repo = repo[:-4]
    if len(segs) >= 3 and segs[2].lower() in GH_NON_ROOT_SEGMENTS:
        return f"{owner}/{repo}", False
    # Repo root or tree/blob/readme
    is_root = len(segs) == 2 or (len(segs) >= 3 and segs[2].lower() not in GH_NON_ROOT_SEGMENTS)
    return f"{owner}/{repo}", is_root


def normalize_url(url: str) -> str:
    """L1 URL normalization compatible with history.canonical() plus GitHub root & f=rss cleanup."""
    if not url:
        return ""
    raw = url.strip()
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw.lower()
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return raw.lower()
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/")

    # GitHub repo root normalization (excluding /pull/, /releases/, /issues/, etc.)
    if host == "github.com":
        repo, is_root = extract_github_repo(raw)
        if repo and is_root:
            return f"github.com/{repo.lower()}"

    # Filter tracking query parameters (including f=rss, utm_*, ref, etc.)
    query_pairs = []
    for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=False):
        kl = k.lower()
        if kl.startswith("utm_") or kl in DROP_QUERY_KEYS:
            continue
        if kl == "f" and v.lower() == "rss":
            continue
        query_pairs.append((k, v))
    query_pairs.sort()
    qs = "?" + urllib.parse.urlencode(query_pairs) if query_pairs else ""
    return f"{host}{path}{qs}"


def history_canonical(url: str) -> str:
    """Exact replica of history.py canonical() for reading.sqlite3 matching."""
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return ""
    query = sorted(
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query)
        if not k.lower().startswith("utm_") and k.lower() not in {"gclid", "fbclid", "mc_cid", "mc_eid"}
    )
    return parts.netloc.lower().removeprefix("www.") + parts.path.rstrip("/") + (
        "?" + urllib.parse.urlencode(query) if query else ""
    )


def extract_hn_id(url: str | None, content: str | None = None) -> str | None:
    for text in (content or "", url or ""):
        m = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", text)
        if m:
            return m.group(1)
    return None


def parse_funding_and_valuation(
    title: str,
    snippet: str = "",
    is_roundup: bool = False,
) -> tuple[float | None, float | None, str | None]:
    """Extract (funding_usd_m, valuation_usd_b, deal_type) conservatively with multi-currency support.

    Roundup digests (e.g. 8点1氪, [AINews], 派早报, 早报｜) are strictly blocked from
    producing funding/valuation amounts. Prioritizes title over snippet.
    """
    if is_roundup or detect_roundup_digest(title):
        return None, None, None

    t = (title or "").strip()
    s = (snippet or "")[:240].strip()
    valuation_usd_b: float | None = None
    funding_usd_m: float | None = None
    deal_type: str | None = None

    def _cur_rate(cur_raw: str) -> float:
        return CURRENCY_TO_USD.get((cur_raw or "").strip().lower(), 1.0)

    def _en_unit_to_m(unit: str) -> float:
        u = unit.lower()
        if u in ("t", "trillion"):
            return 1_000_000.0
        if u in ("b", "billion"):
            return 1_000.0
        if u in ("m", "million"):
            return 1.0
        return 0.001  # k / thousand

    def _extract_val(scope: str) -> float | None:
        m_ven = VALUATION_EN_RE.search(scope)
        if m_ven:
            cur_s = m_ven.group(1) or m_ven.group(4) or "$"
            num_s = m_ven.group(2) or m_ven.group(5)
            unit = (m_ven.group(3) or m_ven.group(6) or "").lower()
            try:
                val = float(num_s)
                usd_b = (val * _en_unit_to_m(unit) * _cur_rate(cur_s)) / 1000.0
                return round(usd_b, 2)
            except ValueError:
                pass
        m_vzh = VALUATION_ZH_RE.search(scope)
        if m_vzh:
            try:
                val = float(m_vzh.group(1))
                unit = m_vzh.group(2)
                cur = m_vzh.group(3) or "美元"
                mult_b = 1000.0 if unit == "万亿" else 0.1
                usd_b = val * mult_b * _cur_rate(cur)
                return round(usd_b, 2)
            except ValueError:
                pass
        return None

    def _detect_deal_type(scope: str) -> str:
        low = scope.lower()
        if re.search(r"(fine[ds]?|penalty|settlement|to\s+pay\s+(?:\$|€|£)|罚款|罚单|和解金|赔款)", low):
            return "fine"
        if re.search(r"(acquir(?:e|es|ed|ing)|acquisition|buyout|merge(?:r|d)?|收购|并购|要约)", low):
            return "acquisition"
        if re.search(r"(建厂|晶圆厂|投资.*建设|invest(?:s|ing)?\s+(?:\$|€|£)|capex)", low):
            return "investment"
        return "funding"

    def _extract_amounts_m(scope: str) -> list[float]:
        cleaned = VALUATION_EN_RE.sub(" ", scope)
        cleaned = VALUATION_ZH_RE.sub(" ", cleaned)
        cleaned = re.sub(
            r"(?:市值|成交额|销售目标|销售额|营收|逆回购)(?:达|高达|蒸发|暴增|暴涨|超|约|近|为|至)?\s*\d+(?:\.\d+)?\s*(?:多|余)?\s*[万千百亿亿元美元欧元日元英镑]+",
            " ",
            cleaned,
        )
        explicit_amounts_m: list[float] = []
        implicit_zh_amounts_m: list[float] = []

        for m in EN_PREFIX_AMOUNT_RE.finditer(cleaned):
            try:
                cur_s = m.group(1)
                val = float(m.group(2).replace(",", ""))
                unit = m.group(3)
            except ValueError:
                continue
            if unit.lower() in ("t", "trillion"):
                # Avoid treating macro trillion-dollar spending projections as a single funding round
                continue
            explicit_amounts_m.append(val * _en_unit_to_m(unit) * _cur_rate(cur_s))

        for m in EN_SUFFIX_AMOUNT_RE.finditer(cleaned):
            try:
                val = float(m.group(1).replace(",", ""))
                unit = m.group(2)
                cur_s = m.group(3)
            except ValueError:
                continue
            if unit.lower() in ("t", "trillion"):
                continue
            explicit_amounts_m.append(val * _en_unit_to_m(unit) * _cur_rate(cur_s))

        unit_to_m_map = {
            "万亿": 1_000_000.0,
            "千亿": 100_000.0,
            "百亿": 10_000.0,
            "亿": 100.0,
            "千万": 10.0,
            "百万": 1.0,
        }
        for m in ZH_AMOUNT_RE.finditer(cleaned):
            try:
                val = float(m.group(1))
            except ValueError:
                continue
            unit = m.group(2)
            cur = (m.group(3) or "").strip()

            before_ctx = cleaned[max(0, m.start() - 10) : m.start()]
            after_ctx = cleaned[m.end() : min(len(cleaned), m.end() + 10)]
            if ZH_NON_DEAL_BEFORE_RE.search(before_ctx) or ZH_NON_DEAL_AFTER_RE.search(after_ctx):
                continue

            # Never treat "万亿" as a single funding round (almost always market cap / capex / credit pool)
            if unit == "万亿":
                continue

            amt_raw_m = val * unit_to_m_map[unit]
            if cur:
                explicit_amounts_m.append(amt_raw_m * _cur_rate(cur))
            else:
                # Currency-less Chinese number (e.g. "5000亿" or "3亿A轮融资"):
                # Only allow in tight local deal context (never credit lines, orders, market cap, params)
                local_window = cleaned[max(0, m.start() - 12) : min(len(cleaned), m.end() + 12)]
                if ZH_LOCAL_DEAL_RE.search(local_window):
                    implicit_zh_amounts_m.append(amt_raw_m * _cur_rate("人民币"))

        # Prefer explicit-currency amounts when present (e.g. avoids ambiguous currency-less noise in same sentence)
        amounts_m = explicit_amounts_m if explicit_amounts_m else implicit_zh_amounts_m

        if not amounts_m:
            if re.search(r"数亿美元|十亿美元", cleaned):
                amounts_m.append(200.0)
            elif re.search(r"超亿美元|上亿美元|亿美元", cleaned):
                amounts_m.append(100.0)
            elif re.search(r"数千万美元", cleaned):
                amounts_m.append(30.0)
            elif re.search(r"(?:超亿元|数亿元|亿元级)(?!.*(?:授信|订单|市值|营收))", cleaned):
                amounts_m.append(15.0)
            elif re.search(r"(?:千万级|数千万元)(?!.*(?:授信|订单|市值|营收))", cleaned):
                amounts_m.append(3.0)
        return amounts_m

    # Valuation from title first; only inspect snippet if title mentions valuation/funding
    valuation_usd_b = _extract_val(t)
    title_has_deal_ctx = bool(FUNDING_CONTEXT_RE.search(t)) or bool(
        re.search(r"to\s+pay\s+(?:\$|€|£)", t, re.I)
    )
    if valuation_usd_b is None and title_has_deal_ctx and s:
        valuation_usd_b = _extract_val(s)

    if NON_FUNDING_MONEY_RE.search(t) and not title_has_deal_ctx:
        return None, valuation_usd_b, None

    # Only extract funding/deal amount if TITLE itself is about a funding/acquisition/fine/investment event
    if title_has_deal_ctx:
        deal_type = _detect_deal_type(t)
        amounts_m = _extract_amounts_m(t)
        if amounts_m:
            funding_usd_m = round(max(amounts_m), 2)
        elif s and not re.search(r"(仍未完成|拟|传|考虑)", t):
            s_amounts = _extract_amounts_m(s)
            if s_amounts:
                funding_usd_m = round(max(s_amounts), 2)

    return funding_usd_m, valuation_usd_b, deal_type


def detect_roundup_digest(title: str, feed_title: str = "") -> bool:
    if ROUNDUP_RE.search(title or ""):
        return True
    if any(k in (feed_title or "") for k in ("精选周刊", "AI 日报", "BestBlogs")):
        return True
    return False


def detect_personal_demo(
    title: str,
    url: str,
    feed_id: int | None = None,
    source_type: str = "",
) -> bool:
    t = title or ""
    if re.match(r"^\s*Show\s+HN\s*:", t, re.I):
        return True
    if feed_id == 10:  # Show HN feed
        return True
    if PERSONAL_DEMO_TITLE_RE.search(t):
        return True
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        host = ""
    if any(host.endswith(suf) for suf in PERSONAL_DEMO_HOST_SUFFIXES):
        return True
    return False


_GENERIC_VERSION_PREFIX_STOPWORDS = {
    "top",
    "best",
    "part",
    "step",
    "phase",
    "tier",
    "level",
    "page",
    "chapter",
    "episode",
    "issue",
    "series",
    "year",
    "years",
    "month",
    "months",
    "week",
    "weeks",
    "day",
    "days",
    "hour",
    "hours",
    "chart",
    "charts",
    "trend",
    "trends",
    "version",
    "update",
    "percent",
    "billion",
    "million",
    "trillion",
    "under",
    "over",
    "after",
    "before",
    "from",
    "with",
    "into",
    "about",
    "since",
    "until",
    "between",
    "around",
}

_CANONICAL_CO_ALIASES: dict[str, str] = {
    "谷歌": "google",
    "英伟达": "nvidia",
    "微软": "microsoft",
    "苹果": "apple",
    "亚马逊": "amazon",
    "特斯拉": "tesla",
    "字节跳动": "bytedance",
    "字节": "bytedance",
    "阿里巴巴": "alibaba",
    "阿里": "alibaba",
    "腾讯": "tencent",
    "华为": "huawei",
    "台积电": "tsmc",
    "铠侠": "kioxia",
    "东芝": "toshiba",
    "美光": "micron",
    "高盛": "goldman",
    "高通": "qualcomm",
    "三星": "samsung",
    "索尼": "sony",
    "软银": "softbank",
    "智谱": "zhipu",
    "月之暗面": "moonshot",
    "scale ai": "scale-ai",
    "thinking machines": "thinking-machines",
}


def extract_entity_fingerprint(
    title: str,
    url: str,
    snippet: str = "",
    funding_usd_m: float | None = None,
    is_roundup: bool = False,
) -> str | None:
    """L2 generic structured entity fingerprint for cross-source clustering.

    Uses only general structural signals (GitHub owner/repo, arXiv ID, CVE ID,
    legislative bill IDs, versioned model/release slugs, company+funding/round).
    Zero single-day hardcoded news entries.
    """
    if is_roundup:
        return None
    title_str = (title or "").strip()
    title_low = title_str.lower()
    url_low = (url or "").lower()
    text_low = f"{title_low} {(snippet or '')[:260].lower()} {url_low}"

    # 1. Generic GitHub repo fingerprint
    gh_repo, is_root = extract_github_repo(url)
    if gh_repo and is_root:
        return f"gh:{gh_repo.lower()}"

    # 2. Generic arXiv paper ID
    m_arxiv = re.search(r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv[:\s]+)(\d{4}\.\d{4,5})", text_low)
    if m_arxiv:
        return f"arxiv:{m_arxiv.group(1)}"

    # 3. Generic CVE security vulnerability ID
    m_cve = re.search(r"\b(cve-\d{4}-\d{4,7})\b", text_low)
    if m_cve:
        return m_cve.group(1)

    # 4. Generic legislative bill code (e.g. Bill C-22, SB 1047, HB 1234)
    m_bill = re.search(r"\b(?:bill\s+([a-z]-?\d+)|(sb|hb|ab|hr|s\.?r\.?)[\s\-]+(\d{2,5}))\b", title_low)
    if m_bill:
        code = m_bill.group(1) or f"{m_bill.group(2)}-{m_bill.group(3)}"
        return f"bill:{re.sub(r'[^a-z0-9]+', '-', code).strip('-')}"

    # 5. Generic versioned frontier model or software release pattern in title
    m_mod = re.search(
        r"\b(claude|gpt|gemini|deepseek|llama|qwen|mistral|grok|sora|veo|sonnet|opus|haiku|"
        r"gemma|kimi|minimax|glm|phi|nova|command|codex|openpilot|cuda|pytorch|vllm)"
        r"[\s\-_]+((?:[a-z]{2,14}[\s\-_]+)?v?\d+(?:\.\d+)*)\b",
        title_low,
    )
    if m_mod:
        slug = re.sub(r"[\s_]+", "-", f"{m_mod.group(1)}-{m_mod.group(2)}").strip("-")
        if len(slug) >= 5:
            return f"model:{slug}"

    # General dotted version slug: [a-z]+-\d+\.\d+ (e.g. xorg-server-21.1, seedance-2.6, astra-6.3)
    m_gen_ver = re.search(r"\b([a-z][a-z0-9]{2,15})[\s\-_]+v?(\d+\.\d+(?:\.\d+)*)\b", title_low)
    if m_gen_ver and m_gen_ver.group(1) not in _GENERIC_VERSION_PREFIX_STOPWORDS:
        return f"ver:{m_gen_ver.group(1)}-{m_gen_ver.group(2)}"

    # 6. Generic company + funding amount bucket (>= $20M) or explicit round
    if funding_usd_m is not None and funding_usd_m >= 20:
        co_matches = list(
            re.finditer(
                r"(?:(?<![a-z])(openai|anthropic|databricks|xai|mistral|perplexity|scale\s+ai|"
                r"goodfire|waymo|figure|anduril|cursor|cohere|harvey|thinking\s+machines|ssi|"
                r"bytedance|google|nvidia|microsoft|apple|amazon|meta|tesla|spacex|tsmc|"
                r"kioxia|toshiba|micron|goldman|qualcomm|samsung|sony|softbank|alibaba|tencent|huawei|minimax)(?![a-z])|"
                r"(谷歌|英伟达|微软|苹果|亚马逊|特斯拉|字节跳动|字节|阿里巴巴|阿里|腾讯|华为|台积电|铠侠|东芝|美光|高盛|高通|三星|索尼|软银|智谱|月之暗面))",
                title_low,
            )
        )
        co: str | None = None
        if co_matches:
            # Prefer the company closest to the deal/funding keyword (not a secondary lender/partner mentioned earlier)
            m_deal_kw = re.search(
                r"(融资|收购|并购|罚款|罚单|和解|raises?|raised|acquires?|acquired|funding|series\s+[a-h]|settlement)",
                title_low,
            )
            if m_deal_kw and len(co_matches) > 1:
                anchor = m_deal_kw.start()
                best_m = min(co_matches, key=lambda mm: abs(mm.end() - anchor))
            else:
                best_m = co_matches[0]
            raw_co = (best_m.group(1) or best_m.group(2) or "").strip()
            co = _CANONICAL_CO_ALIASES.get(raw_co, re.sub(r"\s+", "-", raw_co))
        else:
            # Fallback: capitalized entity right before raises/acquires/funding
            m_cap = re.search(
                r"\b([A-Z][A-Za-z0-9]{2,18})\s+(?:raises?|raised|acquires?|acquired|lands?|secures?|gets?|to\s+acquire)\b",
                title_str,
            )
            if m_cap and m_cap.group(1).lower() not in _GENERIC_VERSION_PREFIX_STOPWORDS:
                co = m_cap.group(1).lower()
        if co:
            if funding_usd_m >= 1000:
                bucket = f"${int(round(funding_usd_m / 1000.0))}b"
            else:
                bucket = f"${max(20, int(round(funding_usd_m / 25.0) * 25))}m"
            return f"deal:{co}+{bucket}"

    return None


def url_authority_rank(url: str, source_family: str) -> int:
    """Higher number = preferred as canonical_url within a cluster."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
        path = parts.path.lower()
    except ValueError:
        return 0

    if any(host == d or host.endswith("." + d) for d in TIER1_DOMAINS):
        return 100
    gh_repo, is_root = extract_github_repo(url)
    if gh_repo and is_root:
        return 95
    if host.endswith(".edu") or host.endswith(".gov") or host.endswith(".ca"):
        return 90
    if any(host == d or host.endswith("." + d) for d in PREMIUM_NEWS_DOMAINS):
        return 88
    if any(host == d or host.endswith("." + d) for d in TIER2_DOMAINS):
        if host == "ycombinator.com" and "/launches/" in path:
            return 80
        return 85
    if host == "news.ycombinator.com":
        return 25
    if host == "producthunt.com":
        return 30
    if any(host == d or host.endswith("." + d) for d in CN_MEDIA_DOMAINS):
        if host == "36kr.com" and "/newsflashes/" in path:
            return 40
        return 55
    if source_family == "hn":
        return 70  # primary English page linked from HN
    return 50


def collect_yarr(
    db_path: Path,
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items_out: list[dict[str, Any]] = []
    feed_health: list[dict[str, Any]] = []

    if not db_path.exists():
        warnings.append(f"yarr DB not found: {db_path}")
        return items_out, feed_health

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        warnings.append(f"yarr DB open failed: {exc}")
        return items_out, feed_health

    try:
        # 1. Feed health report
        feed_rows = conn.execute(
            """
            SELECT f.id, f.title, f.feed_link,
                   fs.last_refreshed, fs.last_error,
                   (SELECT MAX(COALESCE(i.date_arrived, i.date)) FROM items i WHERE i.feed_id = f.id) AS last_item_arrived,
                   (SELECT COUNT(*) FROM items i WHERE i.feed_id = f.id) AS total_items
            FROM feeds f
            LEFT JOIN feed_states fs ON f.id = fs.feed_id
            ORDER BY f.id
            """
        ).fetchall()

        for fr in feed_rows:
            last_arr_dt = parse_dt_utc(fr["last_item_arrived"], default_tz=UTC)
            hours_since = (
                round((now_utc - last_arr_dt).total_seconds() / 3600.0, 1)
                if last_arr_dt is not None
                else None
            )
            last_err = (fr["last_error"] or "").strip()
            if last_err:
                status = "error"
            elif hours_since is None or hours_since > 48:
                status = "stale_48h"
            elif hours_since > 24:
                status = "stale_24h"
            else:
                status = "ok"

            feed_link = fr["feed_link"] or ""
            fallback_note = None
            if "hnrss.org/launches" in feed_link:
                fallback_note = "direct_yc_launches_json"
            elif "GitHubTrendingRSS" in feed_link:
                fallback_note = "direct_github_trending_html"

            feed_health.append(
                {
                    "feed_id": fr["id"],
                    "title": fr["title"],
                    "feed_link": feed_link,
                    "last_refreshed": str(fr["last_refreshed"] or ""),
                    "last_item_arrived": last_arr_dt.isoformat() if last_arr_dt else None,
                    "hours_since_last_item": hours_since,
                    "last_error": last_err,
                    "total_items": fr["total_items"],
                    "status": status,
                    "direct_fallback": fallback_note,
                }
            )

        # 2. Fetch candidate items within window
        # Pull with generous SQL floor (cutoff - 2 days) then exact Python UTC check
        sql_floor = (cutoff_utc - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            """
            SELECT i.id, i.feed_id, i.title, i.link, i.description, i.content,
                   i.author, i.date, i.date_arrived,
                   f.title AS feed_title, f.feed_link
            FROM items i
            JOIN feeds f ON i.feed_id = f.id
            WHERE COALESCE(i.date, i.date_arrived) >= ?
            ORDER BY COALESCE(i.date, i.date_arrived) DESC
            """,
            (sql_floor,),
        ).fetchall()

        filtered_36kr = 0
        upper_utc = now_utc + timedelta(hours=3)
        for r in rows:
            pub_dt = parse_dt_utc(r["date"], default_tz=UTC) or parse_dt_utc(r["date_arrived"], default_tz=UTC)
            arr_dt = parse_dt_utc(r["date_arrived"], default_tz=UTC)
            if pub_dt is None:
                continue
            # For HN frontpage / Show HN, allow items that arrived in window if published within 72h
            in_window = cutoff_utc <= pub_dt <= upper_utc
            if not in_window:
                if r["feed_id"] in (10, 22) and arr_dt and (cutoff_utc <= arr_dt <= upper_utc):
                    if (now_utc - pub_dt).total_seconds() <= 72 * 3600:
                        in_window = True
            if not in_window:
                continue

            title = html.unescape((r["title"] or "").strip())
            url = (r["link"] or "").strip()
            if not title or not url:
                continue

            feed_id = int(r["feed_id"])
            feed_title = r["feed_title"] or f"feed_{feed_id}"
            raw_content = r["content"] or ""
            raw_desc = r["description"] or ""
            if raw_content and raw_desc:
                md_content = html_to_markdown(raw_content, max_len=6000)
                md_desc = html_to_markdown(raw_desc, max_len=6000)
                if len(md_content) >= len(md_desc):
                    raw_best, full_text = raw_content, md_content
                else:
                    raw_best, full_text = raw_desc, md_desc
            else:
                raw_best = raw_content or raw_desc
                full_text = html_to_markdown(raw_best, max_len=6000)
            snippet = strip_html(raw_best, max_len=500)

            # 36kr pre-filtering
            if feed_id == 8:
                is_noise = bool(KR36_NOISE_RE.search(title))
                has_tech = bool(KR36_HARD_KEEP_TECH_RE.search(title))
                has_money = bool(KR36_MONEY_RE.search(title))
                # Reject pure stock/macro ticks even if money appears (e.g. 逆回购 2625亿元)
                if is_noise:
                    # Only rescue if it's a concrete AI/tech deal/model/regulation, not stock/macro commentary
                    if not re.search(
                        r"(融资\d|估值|领投|收购|并购|大模型|AI模型|Gemini|Claude|OpenAI|Anthropic|Databricks|DeepSeek|法案|反垄断|起诉|芯片|半导体|机器人|零日漏洞)",
                        title,
                        re.I,
                    ):
                        filtered_36kr += 1
                        continue
                elif not (has_tech or has_money):
                    filtered_36kr += 1
                    continue

            hn_id = extract_hn_id(url, r["content"]) if feed_id in (10, 18, 22) else None
            family = YARR_FEED_FAMILIES.get(feed_id, f"yarr_{feed_id}")
            is_roundup = detect_roundup_digest(title, feed_title)
            is_demo = detect_personal_demo(title, url, feed_id=feed_id, source_type="yarr")

            items_out.append(
                {
                    "title": title,
                    "url": url,
                    "snippet": snippet,
                    "full_text": full_text,
                    "published_at": pub_dt.isoformat(),
                    "arrived_at": arr_dt.isoformat() if arr_dt else None,
                    "source": feed_title,
                    "source_type": "yarr",
                    "source_family": family,
                    "feed_id": feed_id,
                    "hn_id": hn_id,
                    "is_roundup_digest": is_roundup,
                    "is_personal_demo": is_demo,
                }
            )
    except sqlite3.Error as exc:
        warnings.append(f"yarr query failed: {exc}")
    finally:
        conn.close()

    return items_out, feed_health


def collect_trendradar(
    tr_dir: Path,
    target_day: date,
    mode: str,
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> list[dict[str, Any]]:
    days_back = 7 if mode == "weekly" else 2
    db_files: list[Path] = []
    for i in range(days_back):
        d = (target_day - timedelta(days=i)).isoformat()
        p = tr_dir / f"{d}.db"
        if p.exists():
            db_files.append(p)

    if not db_files:
        warnings.append(f"TrendRadar DBs not found for {target_day} in {tr_dir}")
        return []

    # Aggregate across today & yesterday (or last 7 days) by normalized URL (or normalized title if URL empty)
    merged: dict[str, dict[str, Any]] = {}
    upper_utc = now_utc + timedelta(hours=3)

    for db_path in db_files:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            warnings.append(f"TrendRadar DB open failed ({db_path.name}): {exc}")
            continue
        try:
            rows = conn.execute(
                """
                SELECT title, platform_id, rank, url, mobile_url, crawl_count, created_at, updated_at
                FROM news_items
                WHERE (platform_id IN ('wallstreetcn-hot', 'cls-hot') AND rank <= 20)
                   OR (platform_id NOT IN ('wallstreetcn-hot', 'cls-hot') AND rank <= 25)
                """
            ).fetchall()
            for r in rows:
                plat = (r["platform_id"] or "").strip()
                title = html.unescape((r["title"] or "").strip())
                url = (r["url"] or r["mobile_url"] or "").strip()
                rank = int(r["rank"] or 99)
                crawl_count = int(r["crawl_count"] or 1)
                if not title:
                    continue

                # TrendRadar stores timestamps in Beijing time (UTC+8)
                created_dt = parse_dt_utc(r["created_at"], default_tz=BJ_TZ)
                updated_dt = parse_dt_utc(r["updated_at"], default_tz=BJ_TZ) or created_dt
                if updated_dt is None:
                    continue
                if not (cutoff_utc <= updated_dt <= upper_utc):
                    continue

                if plat in ("wallstreetcn-hot", "cls-hot"):
                    if TR_FINANCE_NOISE_RE.search(title):
                        continue
                else:
                    if not TR_GENERAL_TECH_KW_RE.search(title):
                        continue

                title_clean = re.sub(r"\W+", "", title.lower())
                key = normalize_url(url) if url else f"title:{title_clean}"
                if not key:
                    continue

                if key not in merged:
                    merged[key] = {
                        "title": title,
                        "url": url,
                        "published_at": (created_dt or updated_dt).isoformat(),
                        "updated_at": updated_dt.isoformat(),
                        "tr_best_rank": rank,
                        "tr_crawl_count": crawl_count,
                        "tr_platforms": {plat},
                        "primary_platform": plat,
                    }
                else:
                    rec = merged[key]
                    rec["tr_best_rank"] = min(rec["tr_best_rank"], rank)
                    rec["tr_crawl_count"] += crawl_count
                    rec["tr_platforms"].add(plat)
                    # Prefer wallstreetcn/cls title and URL
                    if plat in ("wallstreetcn-hot", "cls-hot") and rec["primary_platform"] not in ("wallstreetcn-hot", "cls-hot"):
                        rec["primary_platform"] = plat
                        rec["title"] = title
                        if url:
                            rec["url"] = url
                    if created_dt and created_dt.isoformat() < rec["published_at"]:
                        rec["published_at"] = created_dt.isoformat()
        except sqlite3.Error as exc:
            warnings.append(f"TrendRadar query failed ({db_path.name}): {exc}")
        finally:
            conn.close()

    items_out: list[dict[str, Any]] = []
    for rec in merged.values():
        plats = sorted(rec["tr_platforms"])
        prim = rec["primary_platform"]
        if prim == "wallstreetcn-hot":
            family = "wallstreetcn"
            source_name = "TrendRadar · 华尔街见闻"
        elif prim == "cls-hot":
            family = "cls"
            source_name = "TrendRadar · 财联社"
        else:
            family = "trendradar_social"
            source_name = f"TrendRadar · {prim}"

        title = rec["title"]
        items_out.append(
            {
                "title": title,
                "url": rec["url"],
                "snippet": "",
                "published_at": rec["published_at"],
                "source": source_name,
                "source_type": "trendradar",
                "source_family": family,
                "tr_best_rank": rec["tr_best_rank"],
                "tr_crawl_count": rec["tr_crawl_count"],
                "tr_platforms": plats,
                "is_roundup_digest": detect_roundup_digest(title),
                "is_personal_demo": False,
            }
        )
    return items_out


def _xml_local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _passes_finance_filter(
    title: str,
    snippet: str,
    url: str,
    *,
    is_dedicated_feed: bool,
    source_type: str = "rss",
) -> bool:
    """Strict finance channel filter: keep macro/rates/markets/earnings/IPO/M&A/funding/financial-reg."""
    t = (title or "").strip()
    s = (snippet or "").strip()
    u = (url or "").strip()
    if not t or not u:
        return False
    combined = f"{t} {s[:280]}"
    if FINANCE_GITHUB_OSS_NOISE_RE.search(f"{t} {u}"):
        return False
    if FINANCE_NON_RELEVANT_RE.search(t):
        # Rescue only if explicitly about M&A, earnings, valuation, or financial regulation
        if not re.search(
            r"(收购|并购|财报|营收|业绩|估值|融资|IPO|罚款|罚单|股价|市值|SEC|FDA|"
            r"\b(?:earnings|revenue|merger|acquisition|ipo|valuation|sec|fine|antitrust|market\s+cap)\b)",
            t,
            re.I,
        ):
            return False
    if source_type == "trendradar":
        if FINANCE_TR_EXCLUDE_RE.search(t) or detect_roundup_digest(t):
            return False
        return bool(FINANCE_POSITIVE_RE.search(combined))
    if is_dedicated_feed:
        # Dedicated authoritative finance feeds (FT Markets, WSJ Markets/Economy, Economist Finance, CNBC Finance)
        if re.search(r"^\s*(?:Podcast|Watch:|Listen:|Crossword|Wordle|Quiz:|Live\s+updates?:)", t, re.I):
            return False
        if GEO_NON_RELEVANT_URL_RE.search(u):
            return False
        return True
    # Broad feeds (CNBC Top News, Crunchbase News) require positive finance/deal/macro/market signal
    return bool(FINANCE_POSITIVE_RE.search(combined))


def _passes_geopolitics_filter(
    title: str,
    snippet: str,
    url: str,
    *,
    source_type: str = "rss",
) -> bool:
    """Strict geopolitics channel filter: keep international relations, diplomacy, conflict, sanctions, elections."""
    t = (title or "").strip()
    s = (snippet or "").strip()
    u = (url or "").strip()
    if not t or not u:
        return False
    if GEO_NON_RELEVANT_URL_RE.search(u):
        return False
    if GEO_NON_RELEVANT_TITLE_RE.search(t):
        return False
    if GEO_EN_PURE_LOCAL_FLUFF_RE.search(t):
        return False
    if source_type == "trendradar":
        if detect_roundup_digest(t):
            return False
        return bool(GEO_ZH_REQUIRED_RE.search(f"{t} {s[:200]}"))
    return True


def _parse_rss_or_atom(
    xml_bytes: bytes,
    feed_name: str,
    family: str,
    feed_url: str,
    channel: str,
    is_dedicated: bool,
    cutoff_utc: datetime,
    now_utc: datetime,
) -> tuple[list[dict[str, Any]], int]:
    """Parse RSS 2.0 / Atom / RDF XML bytes with pure stdlib ElementTree."""
    raw_text = xml_bytes.decode("utf-8", errors="replace")
    # Strip illegal XML 1.0 control characters
    raw_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw_text)
    root = ET.fromstring(raw_text)

    entries: list[ET.Element] = []
    for elem in root.iter():
        lname = _xml_local_name(elem.tag)
        if lname in ("item", "entry"):
            entries.append(elem)

    upper_utc = now_utc + timedelta(hours=4)
    items_out: list[dict[str, Any]] = []

    for idx, entry in enumerate(entries, start=1):
        title_txt = ""
        link_txt = ""
        guid_txt = ""
        desc_raw = ""
        content_raw = ""
        pub_raw = ""
        categories: list[str] = []

        for ch in entry:
            lname = _xml_local_name(ch.tag)
            if lname == "title" and not title_txt:
                title_txt = "".join(ch.itertext()).strip()
            elif lname == "link":
                href = (ch.attrib.get("href") or "").strip()
                rel = (ch.attrib.get("rel") or "").strip().lower()
                txt = (ch.text or "").strip()
                if href:
                    if not link_txt or rel in ("alternate", ""):
                        link_txt = href
                elif txt and not link_txt:
                    link_txt = txt
            elif lname == "guid" and not guid_txt:
                gtxt = (ch.text or "").strip()
                if gtxt.startswith(("http://", "https://")):
                    guid_txt = gtxt
            elif lname in ("description", "summary") and not desc_raw:
                desc_raw = "".join(ch.itertext()).strip()
            elif lname in ("encoded", "content"):
                ct = "".join(ch.itertext()).strip()
                if len(ct) > len(content_raw):
                    content_raw = ct
            elif lname in ("pubdate", "published", "date") and not pub_raw:
                pub_raw = (ch.text or "").strip()
            elif lname == "updated" and not pub_raw:
                pub_raw = (ch.text or "").strip()
            elif lname == "category":
                cat_val = (ch.attrib.get("term") or ch.text or "").strip()
                if cat_val:
                    categories.append(cat_val)

        title = html.unescape(re.sub(r"\s+", " ", title_txt)).strip()
        url = (link_txt or guid_txt).strip()
        if not title or not url.startswith(("http://", "https://")):
            continue

        pub_dt = parse_dt_utc(pub_raw, default_tz=UTC)
        if pub_dt is None:
            continue
        if not (cutoff_utc <= pub_dt <= upper_utc):
            continue

        raw_best = content_raw if len(content_raw) >= len(desc_raw) else desc_raw
        full_text = html_to_markdown(raw_best, max_len=6000) if raw_best else ""
        snippet = strip_html(raw_best or desc_raw, max_len=500)

        if channel == "finance":
            if not _passes_finance_filter(title, snippet, url, is_dedicated_feed=is_dedicated, source_type="rss"):
                continue
        elif channel == "geopolitics":
            if not _passes_geopolitics_filter(title, snippet, url, source_type="rss"):
                continue

        items_out.append(
            {
                "title": title,
                "url": url,
                "snippet": snippet,
                "full_text": full_text,
                "published_at": pub_dt.isoformat(),
                "source": feed_name,
                "source_type": "rss",
                "source_family": family,
                "rss_rank": idx,
                "rss_categories": categories[:8],
                "is_roundup_digest": detect_roundup_digest(title, feed_name),
                "is_personal_demo": False,
            }
        )

    return items_out, len(entries)


def collect_rss_feeds(
    feeds: list[tuple[str, str, str, bool]],
    channel: str,
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Concurrently fetch and parse authoritative public RSS/Atom feeds with 10s timeout & proxy fallback."""
    all_items: list[dict[str, Any]] = []
    health: list[dict[str, Any]] = []

    def _fetch_one(spec: tuple[str, str, str, bool]) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
        name, family, url, is_dedicated = spec
        try:
            raw = http_get(
                url,
                headers={
                    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                },
                timeout=10.0,
                allow_proxy_fallback=True,
            )
            items, total_entries = _parse_rss_or_atom(
                raw,
                feed_name=name,
                family=family,
                feed_url=url,
                channel=channel,
                is_dedicated=is_dedicated,
                cutoff_utc=cutoff_utc,
                now_utc=now_utc,
            )
            fh = {
                "title": name,
                "family": family,
                "feed_link": url,
                "total_items": total_entries,
                "items_in_window": len(items),
                "last_error": "",
                "status": "ok" if total_entries > 0 else "empty",
            }
            return items, fh, None
        except Exception as exc:
            err_msg = str(exc)[:180]
            fh = {
                "title": name,
                "family": family,
                "feed_link": url,
                "total_items": 0,
                "items_in_window": 0,
                "last_error": err_msg,
                "status": "error",
            }
            return [], fh, f"RSS fetch failed ({name}): {err_msg}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(feeds)))) as pool:
        futs = [pool.submit(_fetch_one, spec) for spec in feeds]
        for fut in futs:
            items, fh, warn = fut.result()
            all_items.extend(items)
            health.append(fh)
            if warn:
                warnings.append(warn)

    return all_items, health


def collect_yarr_crunchbase(
    db_path: Path,
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Strictly read-only SQLite fetch of Crunchbase News items from yarr for the finance channel."""
    items_out: list[dict[str, Any]] = []
    feed_health: list[dict[str, Any]] = []

    if not db_path.exists():
        warnings.append(f"yarr DB not found for Crunchbase News: {db_path}")
        return items_out, feed_health

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        warnings.append(f"yarr DB open failed (Crunchbase News): {exc}")
        return items_out, feed_health

    try:
        sql_floor = (cutoff_utc - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            """
            SELECT i.id, i.feed_id, i.title, i.link, i.description, i.content,
                   i.date, i.date_arrived, f.title AS feed_title, f.feed_link
            FROM items i
            JOIN feeds f ON i.feed_id = f.id
            WHERE (f.id = 6 OR LOWER(f.title) LIKE '%crunchbase%')
              AND COALESCE(i.date, i.date_arrived) >= ?
            ORDER BY COALESCE(i.date, i.date_arrived) DESC
            """,
            (sql_floor,),
        ).fetchall()

        upper_utc = now_utc + timedelta(hours=3)
        for r in rows:
            pub_dt = parse_dt_utc(r["date"], default_tz=UTC) or parse_dt_utc(r["date_arrived"], default_tz=UTC)
            if pub_dt is None or not (cutoff_utc <= pub_dt <= upper_utc):
                continue
            title = html.unescape((r["title"] or "").strip())
            url = (r["link"] or "").strip()
            if not title or not url:
                continue
            raw_content = r["content"] or ""
            raw_desc = r["description"] or ""
            raw_best = raw_content if len(raw_content) >= len(raw_desc) else raw_desc
            full_text = html_to_markdown(raw_best, max_len=6000)
            snippet = strip_html(raw_best, max_len=500)
            if not _passes_finance_filter(title, snippet, url, is_dedicated_feed=False, source_type="yarr"):
                continue
            items_out.append(
                {
                    "title": title,
                    "url": url,
                    "snippet": snippet,
                    "full_text": full_text,
                    "published_at": pub_dt.isoformat(),
                    "source": r["feed_title"] or "Crunchbase News",
                    "source_type": "yarr",
                    "source_family": "crunchbase",
                    "feed_id": int(r["feed_id"]),
                    "is_roundup_digest": detect_roundup_digest(title, r["feed_title"] or ""),
                    "is_personal_demo": False,
                }
            )

        feed_health.append(
            {
                "title": "yarr · Crunchbase News",
                "family": "crunchbase",
                "feed_link": "sqlite://yarr/crunchbase",
                "total_items": len(rows),
                "items_in_window": len(items_out),
                "last_error": "",
                "status": "ok",
            }
        )
    except sqlite3.Error as exc:
        warnings.append(f"yarr Crunchbase query failed: {exc}")
    finally:
        conn.close()

    return items_out, feed_health


def collect_trendradar_channel(
    tr_dir: Path,
    target_day: date,
    mode: str,
    channel: str,
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Read-only TrendRadar collector strictly scoped to channel platforms (finance or geopolitics)."""
    if channel == "finance":
        allowed_plats = ("wallstreetcn-hot", "cls-hot")
    elif channel == "geopolitics":
        allowed_plats = ("ifeng", "thepaper")
    else:
        return collect_trendradar(tr_dir, target_day, mode, cutoff_utc, now_utc, warnings)

    days_back = 7 if mode == "weekly" else 2
    db_files: list[Path] = []
    for i in range(days_back):
        d = (target_day - timedelta(days=i)).isoformat()
        p = tr_dir / f"{d}.db"
        if p.exists():
            db_files.append(p)

    if not db_files:
        warnings.append(f"TrendRadar DBs not found for {target_day} in {tr_dir}")
        return []

    merged: dict[str, dict[str, Any]] = {}
    upper_utc = now_utc + timedelta(hours=3)
    placeholders = ",".join("?" for _ in allowed_plats)

    for db_path in db_files:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            warnings.append(f"TrendRadar DB open failed ({db_path.name}): {exc}")
            continue
        try:
            rows = conn.execute(
                f"""
                SELECT title, platform_id, rank, url, mobile_url, crawl_count, created_at, updated_at
                FROM news_items
                WHERE platform_id IN ({placeholders}) AND rank <= 25
                """,
                allowed_plats,
            ).fetchall()
            for r in rows:
                plat = (r["platform_id"] or "").strip()
                title = html.unescape((r["title"] or "").strip())
                url = (r["url"] or r["mobile_url"] or "").strip()
                rank = int(r["rank"] or 99)
                crawl_count = int(r["crawl_count"] or 1)
                if not title:
                    continue

                created_dt = parse_dt_utc(r["created_at"], default_tz=BJ_TZ)
                updated_dt = parse_dt_utc(r["updated_at"], default_tz=BJ_TZ) or created_dt
                if updated_dt is None or not (cutoff_utc <= updated_dt <= upper_utc):
                    continue

                if channel == "finance":
                    if not _passes_finance_filter(title, "", url, is_dedicated_feed=False, source_type="trendradar"):
                        continue
                elif channel == "geopolitics":
                    if not _passes_geopolitics_filter(title, "", url, source_type="trendradar"):
                        continue

                title_clean = re.sub(r"\W+", "", title.lower())
                key = normalize_url(url) if url else f"title:{title_clean}"
                if not key:
                    continue

                if key not in merged:
                    merged[key] = {
                        "title": title,
                        "url": url,
                        "published_at": (created_dt or updated_dt).isoformat(),
                        "updated_at": updated_dt.isoformat(),
                        "tr_best_rank": rank,
                        "tr_crawl_count": crawl_count,
                        "tr_platforms": {plat},
                        "primary_platform": plat,
                    }
                else:
                    rec = merged[key]
                    rec["tr_best_rank"] = min(rec["tr_best_rank"], rank)
                    rec["tr_crawl_count"] += crawl_count
                    rec["tr_platforms"].add(plat)
                    if created_dt and created_dt.isoformat() < rec["published_at"]:
                        rec["published_at"] = created_dt.isoformat()
        except sqlite3.Error as exc:
            warnings.append(f"TrendRadar query failed ({db_path.name}): {exc}")
        finally:
            conn.close()

    plat_meta = {
        "wallstreetcn-hot": ("wallstreetcn", "TrendRadar · 华尔街见闻"),
        "cls-hot": ("cls", "TrendRadar · 财联社"),
        "ifeng": ("ifeng", "TrendRadar · 凤凰网"),
        "thepaper": ("thepaper", "TrendRadar · 澎湃新闻"),
    }
    items_out: list[dict[str, Any]] = []
    for rec in merged.values():
        prim = rec["primary_platform"]
        family, source_name = plat_meta.get(prim, ("trendradar_social", f"TrendRadar · {prim}"))
        title = rec["title"]
        items_out.append(
            {
                "title": title,
                "url": rec["url"],
                "snippet": "",
                "published_at": rec["published_at"],
                "source": source_name,
                "source_type": "trendradar",
                "source_family": family,
                "tr_best_rank": rec["tr_best_rank"],
                "tr_crawl_count": rec["tr_crawl_count"],
                "tr_platforms": sorted(rec["tr_platforms"]),
                "is_roundup_digest": detect_roundup_digest(title),
                "is_personal_demo": False,
            }
        )
    return items_out


def collect_github_trending(
    mode: str,
    now_utc: datetime,
    warnings: list[str],
) -> list[dict[str, Any]]:
    since = "weekly" if mode == "weekly" else "daily"
    url = f"https://github.com/trending?since={since}"
    try:
        raw = http_get(url, timeout=10.0, allow_proxy_fallback=True)
        page = raw.decode("utf-8", errors="replace")
    except Exception as exc:
        warnings.append(f"GitHub Trending fetch failed: {exc}")
        return []

    articles = re.findall(
        r'<article[^>]*class="[^"]*Box-row[^"]*"[^>]*>(.*?)</article>',
        page,
        flags=re.S,
    )
    if not articles:
        warnings.append("GitHub Trending parsed 0 Box-row articles")
        return []

    items_out: list[dict[str, Any]] = []
    for idx, block in enumerate(articles, start=1):
        m_repo = re.search(r'<h2[^>]*>.*?<a[^>]*href="/([^"/\s]+/[^"/\s]+)"', block, flags=re.S)
        if not m_repo:
            continue
        repo_full = m_repo.group(1).strip()

        # Carefully match <p ...> (require whitespace after <p so <path> never matches!)
        m_desc = re.search(r'<p\s+[^>]*class="[^"]*col-9[^"]*"[^>]*>(.*?)</p>', block, flags=re.S)
        if not m_desc:
            m_desc = re.search(r"<p\s+[^>]*>(.*?)</p>", block, flags=re.S)
        desc = strip_html(m_desc.group(1), max_len=300) if m_desc else ""

        m_lang = re.search(r'itemprop="programmingLanguage"[^>]*>(.*?)</span>', block, flags=re.S)
        lang = strip_html(m_lang.group(1), max_len=60) if m_lang else ""

        m_total = re.search(r'href="/[^"]+/stargazers"[^>]*>(.*?)</a>', block, flags=re.S)
        stars_total = 0
        if m_total:
            digits = re.sub(r"[^\d]", "", strip_html(m_total.group(1)))
            if digits:
                stars_total = int(digits)

        m_today = re.search(r"([\d,]+)\s+stars?\s+(?:today|this\s+week)", block, flags=re.I)
        stars_period = int(m_today.group(1).replace(",", "")) if m_today else 0
        stars_today = stars_period if since == "daily" else max(1, stars_period // 7)

        title = f"{repo_full}: {desc}" if desc else repo_full
        items_out.append(
            {
                "title": title,
                "url": f"https://github.com/{repo_full}",
                "snippet": desc,
                "published_at": now_utc.isoformat(),
                "source": f"GitHub Trending ({since})",
                "source_type": "github_trending",
                "source_family": "github_trending",
                "gh_repo": repo_full,
                "gh_language": lang,
                "gh_stars_total": stars_total,
                "gh_stars_today": stars_today,
                "gh_stars_period": stars_period,
                "gh_trending_rank": idx,
                "from_gh_trending": True,
                "is_roundup_digest": False,
                "is_personal_demo": False,
            }
        )
    return items_out


def collect_yc_launches(
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> list[dict[str, Any]]:
    url = "https://www.ycombinator.com/launches"
    try:
        raw = http_get(
            url,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=10.0,
            allow_proxy_fallback=True,
        )
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        warnings.append(f"YC Launches fetch failed: {exc}")
        return []

    hits = data.get("hits") if isinstance(data, dict) else None
    if not isinstance(hits, list):
        warnings.append("YC Launches JSON missing hits list")
        return []

    items_out: list[dict[str, Any]] = []
    upper_utc = now_utc + timedelta(hours=3)
    for h in hits:
        if not isinstance(h, dict):
            continue
        pub_dt = parse_dt_utc(h.get("created_at"), default_tz=UTC)
        if pub_dt is None or not (cutoff_utc <= pub_dt <= upper_utc):
            continue
        title = (h.get("title") or "").strip()
        tagline = (h.get("tagline") or "").strip()
        slug = (h.get("slug") or "").strip()
        search_path = (h.get("search_path") or "").strip()
        if not search_path and slug:
            search_path = f"https://www.ycombinator.com/launches/{slug}"
        if not title or not search_path:
            continue
        company = h.get("company") if isinstance(h.get("company"), dict) else {}
        company_name = (company.get("name") or "").strip()
        votes = int(h.get("total_vote_count") or 0)
        batch = (company.get("batch") or "").strip()
        industry = (company.get("industry") or "").strip()

        full_title = title
        if company_name and company_name.lower() not in title.lower():
            full_title = f"{company_name} — {title}"

        items_out.append(
            {
                "title": full_title,
                "url": search_path,
                "snippet": tagline,
                "published_at": pub_dt.isoformat(),
                "source": "YC Launches",
                "source_type": "yc_launches",
                "source_family": "yc_launches",
                "yc_votes": votes,
                "yc_company": company_name,
                "yc_batch": batch,
                "yc_industry": industry,
                "yc_tagline": tagline,
                "is_roundup_digest": False,
                "is_personal_demo": False,
            }
        )
    return items_out


def enrich_hn_metrics(
    candidates: list[dict[str, Any]],
    cutoff_utc: datetime,
    warnings: list[str],
) -> None:
    """Batch fetch HN Algolia (1 call), then concurrent Firebase fallback for up to 30 missing hn_ids."""
    hn_candidates = [c for c in candidates if c.get("hn_id")]
    if not hn_candidates:
        return

    algolia_map: dict[str, tuple[int, int]] = {}
    algolia_cutoff = int(cutoff_utc.timestamp()) - 24 * 3600
    alg_url = (
        f"https://hn.algolia.com/api/v1/search?tags=story"
        f"&numericFilters=created_at_i>{algolia_cutoff}&hitsPerPage=200"
    )
    try:
        raw = http_get(alg_url, timeout=10.0, allow_proxy_fallback=True)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        for hit in payload.get("hits") or []:
            oid = str(hit.get("objectID") or "").strip()
            if oid:
                pts = int(hit.get("points") or 0)
                cmts = int(hit.get("num_comments") or 0)
                algolia_map[oid] = (pts, cmts)
    except Exception as exc:
        warnings.append(f"HN Algolia batch failed: {exc}")

    missing_ids: list[str] = []
    seen_missing: set[str] = set()
    for c in hn_candidates:
        hid = str(c["hn_id"])
        if hid in algolia_map:
            pts, cmts = algolia_map[hid]
            c["hn_points"] = max(int(c.get("hn_points") or 0), pts)
            c["hn_comments"] = max(int(c.get("hn_comments") or 0), cmts)
        elif hid not in seen_missing:
            seen_missing.add(hid)
            missing_ids.append(hid)

    # Prioritize frontpage / newer items for Firebase fallback (cap at 30)
    to_fetch = missing_ids[:30]
    if not to_fetch:
        return

    def _fetch_fb(hid: str) -> tuple[str, int, int] | None:
        url = f"https://hacker-news.firebaseio.com/v0/item/{hid}.json"
        try:
            raw = http_get(url, timeout=5.0, allow_proxy_fallback=True)
            item = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(item, dict):
                return hid, int(item.get("score") or 0), int(item.get("descendants") or 0)
        except Exception:
            return None
        return None

    fb_map: dict[str, tuple[int, int]] = {}
    failed_fb = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_fetch_fb, hid) for hid in to_fetch]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res is None:
                failed_fb += 1
            else:
                fb_map[res[0]] = (res[1], res[2])

    if failed_fb:
        warnings.append(f"HN Firebase fallback failed for {failed_fb}/{len(to_fetch)} items")

    for c in hn_candidates:
        hid = str(c["hn_id"])
        if hid in fb_map:
            pts, cmts = fb_map[hid]
            c["hn_points"] = max(int(c.get("hn_points") or 0), pts)
            c["hn_comments"] = max(int(c.get("hn_comments") or 0), cmts)


def enrich_github_metrics(
    candidates: list[dict[str, Any]],
    now_utc: datetime,
    warnings: list[str],
) -> None:
    """Concurrently enrich up to 25 GitHub repositories missing stars or created_at."""
    repo_to_cands: dict[str, list[dict[str, Any]]] = {}
    for c in candidates:
        repo = c.get("gh_repo")
        if not repo:
            extracted, is_root = extract_github_repo(c.get("canonical_url") or c.get("url") or "")
            if extracted and is_root:
                repo = extracted
                c["gh_repo"] = repo
        if not repo:
            # Also check source_urls for a GitHub repo link
            for su in c.get("source_urls") or []:
                extracted, is_root = extract_github_repo(su.get("url") or "")
                if extracted and is_root:
                    repo = extracted
                    c["gh_repo"] = repo
                    break
        if repo:
            repo_key = repo.lower()
            repo_to_cands.setdefault(repo_key, []).append(c)

    token = os.environ.get("GITHUB_TOKEN", "").strip()

    # Select repos needing stars or created_at:
    # Prioritize repos completely missing gh_stars_total (e.g. HN-linked repos like opensky)
    # BEFORE GitHub Trending repos that already have gh_stars_total & gh_stars_today.
    # Without GITHUB_TOKEN (60 req/hr IP cap), skip Trending repos that already have star metrics.
    need_repos: list[tuple[tuple[int, int, int, int], str]] = []
    for repo_key, clist in repo_to_cands.items():
        missing_stars = int(all(not c.get("gh_stars_total") for c in clist))
        has_trending_stars = all(bool(c.get("gh_stars_total")) and bool(c.get("gh_stars_today")) for c in clist)
        if not token and has_trending_stars:
            continue
        needs = any(
            (not c.get("gh_stars_total")) or (not c.get("gh_repo_created_at"))
            for c in clist
        )
        if not needs:
            continue
        is_trending = int(any(c.get("from_gh_trending") for c in clist))
        max_hn = max(int(c.get("hn_points") or 0) for c in clist)
        max_today = max(int(c.get("gh_stars_today") or 0) for c in clist)
        orig_repo = clist[0]["gh_repo"]
        need_repos.append(((missing_stars, max_hn, is_trending, max_today), orig_repo))

    need_repos.sort(key=lambda x: x[0], reverse=True)
    max_calls = 25 if token else 12
    target_repos = [repo for _, repo in need_repos[:max_calls]]
    if not target_repos:
        return

    headers = {
        "User-Agent": "pigeon-post-collector",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def _fetch_repo(repo_full: str) -> tuple[str, dict[str, Any] | None, str | None]:
        url = f"https://api.github.com/repos/{repo_full}"
        try:
            raw = http_get(url, headers=headers, timeout=6.0, allow_proxy_fallback=True)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(data, dict) and "stargazers_count" in data:
                return repo_full.lower(), data, None
            return repo_full.lower(), None, str(data.get("message") if isinstance(data, dict) else "unexpected response")
        except Exception as exc:
            return repo_full.lower(), None, str(exc)

    api_results: dict[str, dict[str, Any]] = {}
    rate_limited = False
    failed_cnt = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_fetch_repo, repo) for repo in target_repos]
        for fut in concurrent.futures.as_completed(futs):
            repo_key, data, err = fut.result()
            if data:
                api_results[repo_key] = data
            else:
                failed_cnt += 1
                if err and ("403" in err or "rate limit" in err.lower()):
                    rate_limited = True

    if failed_cnt:
        suffix = " (rate-limited; set GITHUB_TOKEN for higher quota)" if rate_limited else ""
        warnings.append(f"GitHub API enrichment failed for {failed_cnt}/{len(target_repos)} repos{suffix}")

    for repo_key, clist in repo_to_cands.items():
        data = api_results.get(repo_key)
        for c in clist:
            if data:
                c["gh_stars_total"] = max(int(c.get("gh_stars_total") or 0), int(data.get("stargazers_count") or 0))
                c["gh_forks"] = int(data.get("forks_count") or 0)
                if data.get("created_at"):
                    c["gh_repo_created_at"] = data["created_at"]
                if data.get("description") and not c.get("snippet"):
                    c["snippet"] = strip_html(data["description"], max_len=300)
                if data.get("language") and not c.get("gh_language"):
                    c["gh_language"] = data["language"]

            # Compute velocity if stars and created_at exist
            stars_total = int(c.get("gh_stars_total") or 0)
            created_dt = parse_dt_utc(c.get("gh_repo_created_at"), default_tz=UTC)
            if created_dt is not None:
                age_days = max(1.0, (now_utc - created_dt).total_seconds() / 86400.0)
                c["gh_repo_age_days"] = round(age_days, 1)
                c["gh_stars_velocity"] = round(stars_total / max(1.0, age_days), 2)
            elif stars_total > 0 and c.get("gh_stars_today"):
                c["gh_stars_velocity"] = float(c["gh_stars_today"])


_UF_EN_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
    "has", "have", "had", "not", "but", "you", "your", "its", "our", "can",
    "will", "how", "why", "what", "who", "when", "where", "new", "now", "out",
    "into", "over", "after", "before", "more", "most", "all", "one", "two",
    "three", "first", "last", "year", "years", "today", "says", "said", "show",
    "just", "make", "makes", "made", "get", "gets", "use", "using", "used",
    "about", "than", "some", "could", "would", "should", "their", "they", "them",
    "been", "being", "there", "here", "very", "also", "only", "even", "still",
    "back", "way", "work", "world", "time", "like", "best", "top", "via", "per",
    "off", "big", "real", "free", "full", "open", "source", "code", "data",
    "tech", "company", "companies", "startup", "startups", "report", "news",
    "update", "launch", "launches", "launched", "release", "releases", "released",
    "announces", "announced", "introduces", "introducing", "building", "built",
    "build", "agent", "agents", "model", "models", "llm", "llms", "app", "apps",
    "tool", "tools", "system", "systems", "platform", "service", "cloud",
    "software", "hardware", "chip", "chips", "video", "voice", "search", "web",
    "api", "sdk", "cli", "dev", "developer", "developers", "engineering",
    "engineer", "engineers", "2024", "2025", "2026", "2027", "billion", "million",
    "trillion", "raises", "raised", "funding", "series", "round", "acquires",
    "acquired", "acquisition", "china", "chinese", "global", "market", "industry",
    "people", "users", "teams", "team", "enterprise", "future", "next", "high",
    "fast", "better", "every", "other", "much", "many", "take", "takes", "help",
    "helps", "need", "needs", "want", "wants", "let", "lets", "run", "runs",
    "running", "own", "self", "local", "online", "digital", "smart", "deep",
    "power", "powered", "based", "driven", "second", "third",
}

_UF_BILINGUAL_MAP: list[tuple[str, str]] = [
    ("谷歌", "google"),
    ("英伟达", "nvidia"),
    ("微软", "microsoft"),
    ("苹果", "apple"),
    ("亚马逊", "amazon"),
    ("特斯拉", "tesla"),
    ("字节跳动", "bytedance"),
    ("字节", "bytedance"),
    ("阿里巴巴", "alibaba"),
    ("阿里", "alibaba"),
    ("腾讯", "tencent"),
    ("华为", "huawei"),
    ("台积电", "tsmc"),
    ("铠侠", "kioxia"),
    ("东芝", "toshiba"),
    ("美光", "micron"),
    ("高盛", "goldman"),
    ("高通", "qualcomm"),
    ("三星", "samsung"),
    ("索尼", "sony"),
    ("软银", "softbank"),
    ("任天堂", "nintendo"),
    ("智谱", "zhipu"),
    ("月之暗面", "moonshot"),
    ("欧盟", "eu-reg"),
    ("反垄断", "antitrust"),
    ("零日漏洞", "zero-day"),
    ("网络安全", "cybersecurity"),
    ("数据中心", "datacenter"),
    ("人形机器人", "humanoid"),
    ("机器人", "robotics"),
    ("自动驾驶", "autonomous"),
    ("量子计算", "quantum"),
    ("核聚变", "fusion"),
    ("稀土", "rare-earth"),
    ("长寿", "longevity"),
    ("菲律宾", "philippines"),
    ("杜特尔特", "duterte"),
    ("莎拉", "sara-duterte"),
    ("弹劾", "impeachment"),
    ("罢免", "removal"),
    ("富士", "fujifilm"),
    ("大疆", "dji"),
    ("泡泡玛特", "popmart"),
    ("微信", "wechat"),
    ("美联储", "fed"),
    ("欧央行", "ecb"),
    ("日本央行", "boj"),
    ("证监会", "csrc"),
    ("降息", "rate-cut"),
    ("加息", "rate-hike"),
    ("通胀", "inflation"),
    ("滞胀", "stagflation"),
    ("关税", "tariff"),
    ("制裁", "sanction"),
    ("摩根大通", "jpmorgan"),
    ("摩根士丹利", "morgan-stanley"),
    ("贝莱德", "blackrock"),
    ("伯克希尔", "berkshire"),
    ("巴菲特", "buffett"),
    ("比特币", "bitcoin"),
    ("原油", "oil"),
    ("布油", "oil"),
    ("黄金", "gold"),
    ("美债", "treasury"),
    ("特朗普", "trump"),
    ("拜登", "biden"),
    ("乌克兰", "ukraine"),
    ("泽连斯基", "zelensky"),
    ("俄罗斯", "russia"),
    ("普京", "putin"),
    ("以色列", "israel"),
    ("以军", "israel"),
    ("加沙", "gaza"),
    ("伊朗", "iran"),
    ("黎巴嫩", "lebanon"),
    ("真主党", "hezbollah"),
    ("叙利亚", "syria"),
    ("委内瑞拉", "venezuela"),
    ("马杜罗", "maduro"),
    ("日本", "japan"),
    ("安保三文件", "japan-security"),
    ("无核三原则", "non-nuclear"),
    ("韩国", "south-korea"),
    ("朝鲜", "north-korea"),
    ("北约", "nato"),
    ("印度", "india"),
    ("法国", "france"),
    ("德国", "germany"),
    ("英国", "uk"),
    ("停火", "ceasefire"),
]

_UF_ZH_STOPWORDS = {
    "宣布", "发布", "推出", "最新", "曝光", "回应", "正式", "全面", "今年", "明年",
    "如何", "为什么", "什么", "我们", "自己", "已经", "开始", "可能", "全球", "中国",
    "美国", "市场", "公司", "科技", "人工智能", "大模型", "智能体", "平台", "系统",
    "产品", "服务", "升级", "版本", "突破", "增长", "计划", "首次", "全新", "打造",
    "支持", "实现", "成为", "进入", "迎来", "背后", "深度", "体验", "评测", "时代",
    "行业", "产业", "技术", "开源", "融资", "估值", "收购", "亿元", "美元", "人民币",
}


def _snippet_norm_key(s: str) -> str:
    return re.sub(r"\W+", "", (s or "").lower())[:80]


def _append_alt_snippet(dst: dict[str, Any], cand_snippet: str) -> None:
    s = (cand_snippet or "").strip()
    if not s or len(s) < 20:
        return
    if not dst.get("snippet"):
        dst["snippet"] = s
        return
    k_new = _snippet_norm_key(s)
    if not k_new:
        return
    k_main = _snippet_norm_key(dst["snippet"])
    if k_new == k_main or k_new in k_main or k_main in k_new:
        return
    alts = dst.setdefault("alt_snippets", [])
    if len(alts) >= 3:
        return
    for existing in alts:
        k_ex = _snippet_norm_key(existing)
        if k_new == k_ex or k_new in k_ex or k_ex in k_new:
            return
    alts.append(s)


def _merge_cluster_into(dst: dict[str, Any], src: dict[str, Any]) -> None:
    """Merge cluster src into cluster dst in place."""
    for fam in src.get("families") or []:
        if fam not in dst["families"]:
            dst["families"].append(fam)
    for s_name in src.get("sources") or []:
        if s_name not in dst["sources"]:
            dst["sources"].append(s_name)
    for su in src.get("source_urls") or []:
        if not any(x["url"] == su["url"] and x["source"] == su["source"] for x in dst["source_urls"]):
            dst["source_urls"].append(su)

    src_rank = int(src.get("_best_url_rank") or 0)
    dst_rank = int(dst.get("_best_url_rank") or 0)
    if src_rank > dst_rank or (
        src_rank == dst_rank
        and len(src.get("title") or "") > len(dst.get("title") or "")
        and not src.get("is_roundup_digest")
    ):
        dst["_best_url_rank"] = src_rank
        dst["canonical_url"] = src["canonical_url"]
        dst["normalized_url"] = src["normalized_url"]
        dst["title"] = src["title"]

    src_ft = src.get("full_text") or ""
    if len(src_ft) > len(dst.get("full_text") or ""):
        dst["full_text"] = src_ft

    _append_alt_snippet(dst, src.get("snippet") or "")
    for alt in src.get("alt_snippets") or []:
        _append_alt_snippet(dst, alt)

    if src.get("published_at") and not src.get("from_gh_trending"):
        if not dst.get("published_at") or src["published_at"] > dst["published_at"]:
            dst["published_at"] = src["published_at"]

    if not dst.get("entity_fingerprint") and src.get("entity_fingerprint"):
        dst["entity_fingerprint"] = src["entity_fingerprint"]
    if not dst.get("hn_id") and src.get("hn_id"):
        dst["hn_id"] = src["hn_id"]
    dst["hn_points"] = max(int(dst.get("hn_points") or 0), int(src.get("hn_points") or 0))
    dst["hn_comments"] = max(int(dst.get("hn_comments") or 0), int(src.get("hn_comments") or 0))

    if src.get("gh_repo") and not dst.get("gh_repo"):
        dst["gh_repo"] = src["gh_repo"]
    if src.get("gh_language") and not dst.get("gh_language"):
        dst["gh_language"] = src["gh_language"]
    dst["gh_stars_total"] = max(int(dst.get("gh_stars_total") or 0), int(src.get("gh_stars_total") or 0))
    dst["gh_stars_today"] = max(int(dst.get("gh_stars_today") or 0), int(src.get("gh_stars_today") or 0))
    if src.get("from_gh_trending"):
        dst["from_gh_trending"] = True
        if dst.get("gh_trending_rank") is None or (
            src.get("gh_trending_rank") and src["gh_trending_rank"] < dst["gh_trending_rank"]
        ):
            dst["gh_trending_rank"] = src["gh_trending_rank"]

    if src.get("tr_best_rank") is not None:
        if dst.get("tr_best_rank") is None or src["tr_best_rank"] < dst["tr_best_rank"]:
            dst["tr_best_rank"] = src["tr_best_rank"]
        dst["tr_crawl_count"] = max(int(dst.get("tr_crawl_count") or 0), int(src.get("tr_crawl_count") or 0))
        for p in src.get("tr_platforms") or []:
            if p not in dst["tr_platforms"]:
                dst["tr_platforms"].append(p)

    if src.get("rss_rank") is not None:
        if dst.get("rss_rank") is None or src["rss_rank"] < dst["rss_rank"]:
            dst["rss_rank"] = src["rss_rank"]

    if src.get("yc_votes"):
        dst["yc_votes"] = max(int(dst.get("yc_votes") or 0), int(src["yc_votes"]))
        if src.get("yc_company"):
            dst["yc_company"] = src["yc_company"]
        if src.get("yc_batch"):
            dst["yc_batch"] = src["yc_batch"]

    if not src.get("is_roundup_digest"):
        src_fund = src.get("funding_usd_m")
        if src_fund is not None:
            if dst.get("funding_usd_m") is None or src_fund > dst["funding_usd_m"]:
                dst["funding_usd_m"] = src_fund
                if src.get("deal_type"):
                    dst["deal_type"] = src["deal_type"]
        src_val = src.get("valuation_usd_b")
        if src_val is not None:
            dst["valuation_usd_b"] = max(dst.get("valuation_usd_b") or 0.0, src_val)
        dst["is_roundup_digest"] = False

    if src.get("is_personal_demo") and int(dst.get("_best_url_rank") or 0) < 85:
        dst["is_personal_demo"] = True


def _extract_uf_features(c: dict[str, Any]) -> tuple[set[str], set[str], bool]:
    """Extract (all_content_tokens, high_info_tokens, is_cjk_dominant) from cluster titles."""
    titles = [c.get("title") or ""]
    for su in c.get("source_urls") or []:
        t = (su.get("title") or "").strip()
        if t and t not in titles:
            titles.append(t)
    raw = " ".join(titles)
    low = raw.lower()

    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", raw))
    ascii_letters = len(re.findall(r"[A-Za-z]", raw))
    is_cjk_dom = cjk_chars >= 6 and cjk_chars > ascii_letters * 0.6

    all_tokens: set[str] = set()
    hi_tokens: set[str] = set()

    # Scan bilingual map longest-first and mask matched spans so e.g. "人形机器人" does NOT also emit "机器人"
    raw_bilingual = raw
    for zh_term, en_tok in sorted(_UF_BILINGUAL_MAP, key=lambda x: len(x[0]), reverse=True):
        if zh_term in raw_bilingual:
            all_tokens.add(en_tok)
            hi_tokens.add(en_tok)
            raw_bilingual = raw_bilingual.replace(zh_term, " ")

    # Normalize common English multi-word institutional/event phrases so EN & ZH align cleanly
    _EN_PHRASE_ALIASES: list[tuple[str, str]] = [
        ("bank of japan", "boj"),
        ("federal reserve", "fed"),
        ("european central bank", "ecb"),
        ("bank of england", "boe"),
        ("people's bank of china", "pboc"),
        ("raises rates", "rate-hike"),
        ("rate hike", "rate-hike"),
        ("hikes rates", "rate-hike"),
        ("cuts rates", "rate-cut"),
        ("rate cut", "rate-cut"),
        ("south korea", "south-korea"),
        ("south korean", "south-korea"),
        ("north korea", "north-korea"),
        ("north korean", "north-korea"),
        ("house of lords", "house-of-lords"),
        ("kerch bridge", "kerch"),
        ("crimea", "crimea"),
        ("market cap", "market-cap"),
    ]
    for phrase, canon_tok in _EN_PHRASE_ALIASES:
        if phrase in low:
            all_tokens.add(canon_tok)
            hi_tokens.add(canon_tok)
    if "市值" in raw:
        all_tokens.add("market-cap")
        hi_tokens.add("market-cap")
    if re.search(r"(2\s*trillion|2万亿)", low):
        all_tokens.add("$2t")
        hi_tokens.add("$2t")

    for m in re.finditer(r"[A-Za-z][A-Za-z0-9._\-]{1,28}[A-Za-z0-9]|[A-Za-z]{3,28}", raw):
        orig = m.group(0).strip("._-")
        tok = orig.lower()
        if len(tok) < 3 or tok in _UF_EN_STOPWORDS:
            continue
        all_tokens.add(tok)
        is_proper = (
            any(ch.isdigit() for ch in tok)
            or ("-" in tok and len(tok) >= 4)
            or (orig[0].isupper() and m.start() > 0)
            or any(ch.isupper() for ch in orig[1:])
        )
        if is_proper or len(tok) >= 4:
            hi_tokens.add(tok)

    for m in re.finditer(r"\$?\d+(?:\.\d+)?(?:[bmk]|亿|万)", low):
        num_tok = m.group(0)
        if len(num_tok) >= 3:
            all_tokens.add(num_tok)
            hi_tokens.add(num_tok)

    for span in re.findall(r"[\u4e00-\u9fff]{2,12}", raw):
        if span in _UF_ZH_STOPWORDS:
            continue
        if 2 <= len(span) <= 4:
            all_tokens.add(span)
            hi_tokens.add(span)
        else:
            for k in range(0, len(span) - 1):
                bg = span[k : k + 2]
                if bg not in _UF_ZH_STOPWORDS:
                    all_tokens.add(bg)

    return all_tokens, hi_tokens, is_cjk_dom


def _union_find_merge_clusters(clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """L3 lightweight general Union-Find event merging across platforms and languages."""
    n = len(clusters)
    if n <= 1:
        return clusters

    all_toks: list[set[str]] = []
    hi_toks: list[set[str]] = []
    cjk_flags: list[bool] = []
    pub_dts: list[datetime | None] = []
    df: dict[str, int] = {}

    for c in clusters:
        at, ht, is_cjk = _extract_uf_features(c)
        all_toks.append(at)
        hi_toks.append(ht)
        cjk_flags.append(is_cjk)
        pub_dts.append(parse_dt_utc(c.get("published_at"), default_tz=UTC))
        if not c.get("is_roundup_digest"):
            for tok in ht:
                df[tok] = df.get(tok, 0) + 1

    max_index_df = max(10, int(0.08 * n))
    rare_df_cap = max(5, int(0.04 * n))
    inv_idx: dict[str, list[int]] = {}
    for idx, c in enumerate(clusters):
        if c.get("is_roundup_digest"):
            continue
        for tok in hi_toks[idx]:
            if 2 <= df.get(tok, 0) <= max_index_df:
                inv_idx.setdefault(tok, []).append(idx)

    pair_shared: dict[tuple[int, int], set[str]] = {}
    for tok, idxs in inv_idx.items():
        m = len(idxs)
        for a in range(m):
            ia = idxs[a]
            for b in range(a + 1, m):
                ib = idxs[b]
                key = (ia, ib) if ia < ib else (ib, ia)
                pair_shared.setdefault(key, set()).add(tok)

    parent = list(range(n))
    comp_size = [1] * n

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        if comp_size[ra] + comp_size[rb] > 12:
            return
        if int(clusters[rb].get("_best_url_rank") or 0) > int(clusters[ra].get("_best_url_rank") or 0):
            ra, rb = rb, ra
        parent[rb] = ra
        comp_size[ra] += comp_size[rb]

    def _contradictory_identities(ci: dict[str, Any], cj: dict[str, Any]) -> bool:
        ri = (ci.get("gh_repo") or "").lower()
        rj = (cj.get("gh_repo") or "").lower()
        if ri and rj and ri != rj:
            return True
        fi = ci.get("entity_fingerprint") or ""
        fj = cj.get("entity_fingerprint") or ""
        if fi and fj and fi != fj and ":" in fi and ":" in fj:
            if fi.split(":", 1)[0] == fj.split(":", 1)[0]:
                return True
        return False

    _UF_BROAD_ENTITIES = {
        "google", "openai", "anthropic", "nvidia", "microsoft", "apple",
        "amazon", "meta", "tesla", "alibaba", "tencent", "bytedance",
        "huawei", "deepseek", "robotics", "humanoid",
        "trump", "biden", "china", "russia", "putin", "ukraine", "israel",
        "iran", "gaza", "japan", "india", "france", "germany", "uk",
        "eu-reg", "nato", "fed", "ecb", "boj", "oil", "gold", "bitcoin",
        "tariff", "sanction", "inflation", "treasury",
    }

    for (i, j), shared_hi in pair_shared.items():
        if len(shared_hi) < 2:
            continue
        ci, cj = clusters[i], clusters[j]
        if ci.get("is_roundup_digest") or cj.get("is_roundup_digest"):
            continue
        if _contradictory_identities(ci, cj):
            continue

        di, dj = pub_dts[i], pub_dts[j]
        if di is not None and dj is not None:
            if abs((di - dj).total_seconds()) > 36 * 3600:
                continue

        # Require at least 1 event-specific token (not ONLY generic big-tech company names)
        specific_shared = [tok for tok in shared_hi if tok not in _UF_BROAD_ENTITIES]
        if not specific_shared:
            continue

        rare_shared = [tok for tok in specific_shared if df.get(tok, 999) <= rare_df_cap]
        if not rare_shared and len(shared_hi) < 3:
            continue

        ti, tj = all_toks[i], all_toks[j]
        if not ti or not tj:
            continue
        inter_all = ti & tj
        union_all = ti | tj
        jaccard = len(inter_all) / len(union_all)
        overlap = len(inter_all) / min(len(ti), len(tj))

        cross_lang = cjk_flags[i] != cjk_flags[j]
        if cross_lang:
            hi_min = min(len(hi_toks[i]), len(hi_toks[j])) or 1
            hi_overlap = len(shared_hi) / hi_min
            should_merge = (
                len(shared_hi) >= 3
                or (len(rare_shared) >= 1 and len(shared_hi) >= 2 and hi_overlap >= 0.40)
            )
        else:
            should_merge = (
                jaccard >= 0.28
                or (len(shared_hi) >= 3 and jaccard >= 0.18)
                or (len(rare_shared) >= 2 and overlap >= 0.50)
            )

        if should_merge:
            union(i, j)

    groups: dict[int, list[int]] = {}
    for idx in range(n):
        r = find(idx)
        groups.setdefault(r, []).append(idx)

    merged_out: list[dict[str, Any]] = []
    for root_idx, members in groups.items():
        dst = clusters[root_idx]
        for mid in members:
            if mid != root_idx:
                _merge_cluster_into(dst, clusters[mid])
        merged_out.append(dst)
    return merged_out


def cluster_candidates(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """L1 (normalized URL & hn_id) + L2 (generic structured fingerprint) + L3 (Union-Find) clustering."""
    clusters: list[dict[str, Any]] = []
    by_norm_url: dict[str, int] = {}
    by_hn_id: dict[str, int] = {}
    by_entity: dict[str, int] = {}

    for item in raw_items:
        url = item.get("url") or ""
        norm_url = normalize_url(url)
        hn_id = item.get("hn_id")
        is_roundup = bool(item.get("is_roundup_digest")) or detect_roundup_digest(
            item.get("title") or "", item.get("source") or ""
        )
        funding_m, val_b, deal_type = parse_funding_and_valuation(
            item.get("title") or "",
            item.get("snippet") or "",
            is_roundup=is_roundup,
        )
        entity_fp = extract_entity_fingerprint(
            item.get("title") or "",
            url,
            snippet=item.get("snippet") or "",
            funding_usd_m=funding_m,
            is_roundup=is_roundup,
        )

        item_cluster: dict[str, Any] = {
            "title": item["title"],
            "canonical_url": url,
            "normalized_url": norm_url,
            "snippet": item.get("snippet") or "",
            "full_text": item.get("full_text") or "",
            "alt_snippets": [],
            "published_at": item.get("published_at"),
            "entity_fingerprint": entity_fp,
            "hn_id": hn_id,
            "hn_points": int(item.get("hn_points") or 0),
            "hn_comments": int(item.get("hn_comments") or 0),
            "gh_repo": item.get("gh_repo"),
            "gh_language": item.get("gh_language") or "",
            "gh_stars_total": int(item.get("gh_stars_total") or 0),
            "gh_stars_today": int(item.get("gh_stars_today") or 0),
            "gh_forks": int(item.get("gh_forks") or 0),
            "gh_repo_created_at": item.get("gh_repo_created_at"),
            "gh_repo_age_days": None,
            "gh_stars_velocity": 0.0,
            "from_gh_trending": bool(item.get("from_gh_trending")),
            "gh_trending_rank": item.get("gh_trending_rank"),
            "tr_best_rank": item.get("tr_best_rank"),
            "tr_crawl_count": int(item.get("tr_crawl_count") or 0),
            "tr_platforms": list(item.get("tr_platforms") or []),
            "rss_rank": item.get("rss_rank"),
            "yc_votes": int(item.get("yc_votes") or 0),
            "yc_company": item.get("yc_company") or "",
            "yc_batch": item.get("yc_batch") or "",
            "funding_usd_m": funding_m,
            "valuation_usd_b": val_b,
            "deal_type": deal_type,
            "is_personal_demo": bool(item.get("is_personal_demo")),
            "is_roundup_digest": is_roundup,
            "families": [item["source_family"]],
            "sources": [item["source"]],
            "source_urls": [
                {
                    "url": url,
                    "normalized_url": norm_url,
                    "source": item["source"],
                    "source_family": item["source_family"],
                    "title": item["title"],
                    "published_at": item.get("published_at"),
                }
            ],
            "_best_url_rank": url_authority_rank(url, item["source_family"]),
        }

        cid: int | None = None
        if norm_url and norm_url in by_norm_url:
            cid = by_norm_url[norm_url]
        elif hn_id and str(hn_id) in by_hn_id:
            cid = by_hn_id[str(hn_id)]
        elif entity_fp and not is_roundup and entity_fp in by_entity:
            cid = by_entity[entity_fp]

        if cid is None:
            cid = len(clusters)
            clusters.append(item_cluster)
        else:
            _merge_cluster_into(clusters[cid], item_cluster)

        if norm_url:
            by_norm_url[norm_url] = cid
        if hn_id:
            by_hn_id[str(hn_id)] = cid
        if entity_fp and not is_roundup:
            by_entity[entity_fp] = cid

    clusters = _union_find_merge_clusters(clusters)

    for c in clusters:
        c["families"] = sorted(set(c["families"]))
        c["distinct_families"] = len(c["families"])
        c["tr_platforms"] = sorted(set(c["tr_platforms"]))
        if c.get("is_roundup_digest"):
            c["funding_usd_m"] = None
            c["valuation_usd_b"] = None
            c["deal_type"] = None
        c.pop("_best_url_rank", None)

    return clusters

def annotate_history(
    candidates: list[dict[str, Any]],
    history_db: Path,
    target_day: date,
    mode: str,
    warnings: list[str],
    channel: str = "tech",
) -> None:
    """Read-only check against reading.sqlite3 (last 30 days) for is_already_sent & followup_candidate.

    Strictly isolates tech (daily/evening/weekly), finance (mode='finance'), and geopolitics (mode='geopolitics').
    """
    for c in candidates:
        c["is_already_sent"] = False
        c["followup_candidate"] = False
        c["sent_in_same_slot"] = False
        c["matched_history"] = []

    if not history_db.exists():
        warnings.append(f"reading.sqlite3 not found: {history_db}")
        return

    try:
        conn = sqlite3.connect(f"file:{history_db}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        warnings.append(f"reading.sqlite3 open failed: {exc}")
        return

    prior_url_map: dict[str, list[dict[str, str]]] = {}
    prior_event_map: dict[str, list[dict[str, str]]] = {}
    same_slot_url_map: dict[str, list[dict[str, str]]] = {}
    same_slot_event_map: dict[str, list[dict[str, str]]] = {}

    start_day = (target_day - timedelta(days=29)).isoformat()
    end_day = target_day.isoformat()

    def _mode_belongs_to_channel(r_mode: str) -> bool:
        rm = (r_mode or "").strip().lower()
        if channel == "finance":
            return rm == "finance" or rm.startswith("finance_")
        if channel == "geopolitics":
            return rm == "geopolitics" or rm.startswith("geopolitics_")
        # tech channel: daily / evening / weekly / tech (exclude finance & geopolitics)
        return rm not in ("finance", "geopolitics") and not rm.startswith(("finance_", "geopolitics_"))

    try:
        rows = conn.execute(
            "SELECT day, mode, events FROM runs WHERE day BETWEEN ? AND ? AND status='sent' ORDER BY day DESC",
            (start_day, end_day),
        ).fetchall()
        for r_day, r_mode, data in rows:
            if not _mode_belongs_to_channel(r_mode):
                continue
            if channel in ("finance", "geopolitics"):
                is_same_slot = r_day == end_day and (r_mode == channel or r_mode == f"{channel}_{mode}")
            else:
                is_same_slot = r_day == end_day and r_mode == mode
            u_map = same_slot_url_map if is_same_slot else prior_url_map
            e_map = same_slot_event_map if is_same_slot else prior_event_map
            try:
                events = json.loads(data)
            except json.JSONDecodeError:
                continue
            for ev in events:
                ev_key = (ev.get("event") or "").strip().casefold()
                meta = {"day": r_day, "mode": r_mode, "event": ev_key}
                if ev_key:
                    e_map.setdefault(ev_key, []).append(meta)
                for raw_u in ev.get("urls") or []:
                    u_norm = normalize_url(f"https://{raw_u}" if "://" not in raw_u else raw_u)
                    if u_norm:
                        u_map.setdefault(u_norm, []).append(meta)
                    u_raw_clean = raw_u.lower().removeprefix("www.").rstrip("/")
                    if u_raw_clean:
                        u_map.setdefault(u_raw_clean, []).append(meta)
    except sqlite3.Error as exc:
        warnings.append(f"reading.sqlite3 query failed: {exc}")
    finally:
        conn.close()

    def _collect_cand_urls(c: dict[str, Any]) -> set[str]:
        urls: set[str] = set()
        for raw_u in [c.get("canonical_url")] + [su.get("url") for su in c.get("source_urls") or []]:
            if not raw_u:
                continue
            urls.add(normalize_url(raw_u))
            hc = history_canonical(raw_u)
            if hc:
                urls.add(hc)
        if c.get("hn_id"):
            urls.add(f"news.ycombinator.com/item?id={c['hn_id']}")
        return {u for u in urls if u}

    def _event_matches(fp: str | None, title: str, event_map: dict[str, list[dict[str, str]]]) -> list[dict[str, str]]:
        hits: list[dict[str, str]] = []
        if not event_map:
            return hits
        title_slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", (title or "").lower())
        generic_suffixes = ("-update", "-usage", "-arr", "-payment", "-launch", "-news")
        for ev_key, metas in event_map.items():
            if fp and (fp == ev_key or (len(fp) >= 6 and (fp in ev_key or ev_key in fp))):
                hits.extend(metas)
                continue
            # Avoid loose token matches on generic event keys like "claude-code-update"
            if any(ev_key.endswith(suf) for suf in generic_suffixes):
                continue
            tokens = [
                t
                for t in re.split(r"[-_.]+", ev_key)
                if len(t) >= 3 and t not in {"show", "launch", "daily", "update", "news", "the", "and", "for", "series"}
            ]
            if len(tokens) >= 2 and all(t in title_slug for t in tokens):
                hits.extend(metas)
        return hits

    for c in candidates:
        cand_urls = _collect_cand_urls(c)
        fp = c.get("entity_fingerprint")

        # Check same-slot matches (for audit / replay awareness)
        same_hits: list[dict[str, str]] = []
        for u in cand_urls:
            if u in same_slot_url_map:
                same_hits.extend(same_slot_url_map[u])
        if not same_hits:
            same_hits.extend(_event_matches(fp, c.get("title") or "", same_slot_event_map))
        if same_hits:
            c["sent_in_same_slot"] = True

        # Check prior-run matches (true already-sent deduplication)
        url_hits: list[dict[str, str]] = []
        for u in cand_urls:
            if u in prior_url_map:
                url_hits.extend(prior_url_map[u])
        ev_hits = _event_matches(fp, c.get("title") or "", prior_event_map)

        if url_hits:
            c["is_already_sent"] = True
            c["followup_candidate"] = False
            c["matched_history"] = _dedup_dicts(url_hits)
        elif ev_hits:
            c["is_already_sent"] = True
            # Entity matched previously, but brand-new URL -> evaluate followup potential
            has_fresh_signal = (
                int(c.get("hn_points") or 0) >= 100
                or int(c.get("gh_stars_today") or 0) >= 200
                or (c.get("funding_usd_m") or 0) >= 100
                or c.get("distinct_families", 1) >= 2
                or bool(re.search(r"(benchmark|评测|更新|v\d|起诉|漏洞|实测|follow.?up|后续)", c.get("title") or "", re.I))
            )
            c["followup_candidate"] = bool(has_fresh_signal and not c.get("is_roundup_digest"))
            c["matched_history"] = _dedup_dicts(ev_hits)


def _dedup_dicts(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, str]] = []
    for d in items:
        key = (d.get("day", ""), d.get("mode", ""), d.get("event", ""))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def default_window_hours(mode: str) -> float:
    return {"daily": 28.0, "evening": 12.0, "weekly": 168.0}[mode]


def collect_hn_algolia_fallback(
    cutoff_utc: datetime,
    now_utc: datetime,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Direct HN Algolia fallback when yarr hnrss.org feeds fail (e.g. HTTP 419)."""
    items_out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    cutoff_i = int((cutoff_utc - timedelta(hours=12)).timestamp())
    upper_utc = now_utc + timedelta(hours=3)

    endpoints = [
        ("Hacker News · Frontpage (Algolia)", "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=35", False),
        (
            "Show HN (Algolia)",
            f"https://hn.algolia.com/api/v1/search?tags=show_hn&numericFilters=created_at_i>{cutoff_i},points>=20&hitsPerPage=15",
            True,
        ),
    ]
    for src_label, api_url, is_show in endpoints:
        try:
            raw = http_get(api_url, timeout=10.0, allow_proxy_fallback=True)
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as exc:
            warnings.append(f"HN Algolia fallback ({src_label}) failed: {exc}")
            continue
        for hit in data.get("hits") or []:
            if not isinstance(hit, dict):
                continue
            oid = str(hit.get("objectID") or "").strip()
            if not oid or oid in seen_ids:
                continue
            title = html.unescape((hit.get("title") or "").strip())
            if not title:
                continue
            pub_dt = parse_dt_utc(hit.get("created_at"), default_tz=UTC)
            if pub_dt is None or pub_dt > upper_utc:
                continue
            # Keep frontpage stories published within 72h, Show HN within window
            max_age_h = 72.0 if not is_show else max(36.0, (now_utc - cutoff_utc).total_seconds() / 3600.0 + 12.0)
            if (now_utc - pub_dt).total_seconds() > max_age_h * 3600.0:
                continue
            url = (hit.get("url") or "").strip() or f"https://news.ycombinator.com/item?id={oid}"
            pts = int(hit.get("points") or 0)
            cmts = int(hit.get("num_comments") or 0)
            story_txt = strip_html(hit.get("story_text") or "", max_len=500)
            full_txt = html_to_markdown(hit.get("story_text") or "", max_len=6000) if hit.get("story_text") else ""
            is_demo = detect_personal_demo(title, url, feed_id=10 if is_show else 22, source_type="hn_algolia")
            seen_ids.add(oid)
            items_out.append(
                {
                    "title": title,
                    "url": url,
                    "snippet": story_txt,
                    "full_text": full_txt,
                    "published_at": pub_dt.isoformat(),
                    "source": src_label,
                    "source_type": "hn_algolia",
                    "source_family": "hn",
                    "hn_id": oid,
                    "hn_points": pts,
                    "hn_comments": cmts,
                    "is_roundup_digest": detect_roundup_digest(title),
                    "is_personal_demo": is_demo,
                }
            )
    return items_out


def main(argv: list[str] | None = None) -> int:
    t0 = time.monotonic()
    today_bj = datetime.now(BJ_TZ).date()

    parser = argparse.ArgumentParser(description="Collect multi-source candidates for pigeon-post.")
    parser.add_argument(
        "--channel",
        choices=("tech", "finance", "geopolitics"),
        default="tech",
        help="Independent news channel: tech (default), finance, or geopolitics",
    )
    parser.add_argument("--mode", choices=("daily", "evening", "weekly"), default="daily")
    parser.add_argument("--date", dest="day", default=today_bj.isoformat(), help="Target date YYYY-MM-DD (Beijing time)")
    parser.add_argument("--window-hours", type=float, default=None, help="Lookback window in hours")
    parser.add_argument("--output", default=None, help="Write JSON output to file instead of stdout")
    parser.add_argument("--yarr-db", type=Path, default=DEFAULT_YARR_DB)
    parser.add_argument("--trendradar-dir", type=Path, default=DEFAULT_TRENDRADAR_DIR)
    parser.add_argument("--history-db", type=Path, default=DEFAULT_HISTORY_DB)
    parser.add_argument("--feeds-file", type=Path, default=DEFAULT_FEEDS_FILE, help="JSON file with channel RSS feeds")
    parser.add_argument(
        "--direct-rss",
        action="store_true",
        help="Fetch tech RSS feeds directly from --feeds-file instead of local yarr SQLite (auto-enabled if yarr DB is absent)",
    )
    args = parser.parse_args(argv)

    def _load_channel_feeds(channel_name: str, fallback: list[tuple[str, str, str, bool]]) -> list[tuple[str, str, str, bool]]:
        if args.feeds_file and args.feeds_file.is_file():
            try:
                data = json.loads(args.feeds_file.read_text(encoding="utf-8"))
                entries = data.get(channel_name)
                if isinstance(entries, list) and entries:
                    parsed: list[tuple[str, str, str, bool]] = []
                    for item in entries:
                        if isinstance(item, dict) and item.get("url"):
                            parsed.append((
                                str(item.get("name") or item["url"]),
                                str(item.get("family") or "rss"),
                                str(item["url"]),
                                bool(item.get("dedicated", True)),
                            ))
                    if parsed:
                        return parsed
            except (OSError, json.JSONDecodeError) as exc:
                warnings.append(f"Failed to read feeds file {args.feeds_file}: {exc}")
        return fallback

    target_day = date.fromisoformat(args.day)
    window_hours = args.window_hours if args.window_hours is not None else default_window_hours(args.mode)

    if target_day == today_bj:
        now_utc = datetime.now(UTC)
    elif target_day < today_bj:
        now_utc = datetime(target_day.year, target_day.month, target_day.day, 23, 59, 59, tzinfo=BJ_TZ).astimezone(UTC)
    else:
        now_utc = datetime.now(UTC)
    cutoff_utc = now_utc - timedelta(hours=window_hours)

    warnings: list[str] = []

    yarr_items: list[dict[str, Any]] = []
    feed_health: list[dict[str, Any]] = []
    tr_items: list[dict[str, Any]] = []
    gh_items: list[dict[str, Any]] = []
    yc_items: list[dict[str, Any]] = []
    rss_items: list[dict[str, Any]] = []
    hn_fallback_items: list[dict[str, Any]] = []

    if args.channel == "tech":
        use_direct_rss = bool(args.direct_rss or not args.yarr_db.is_file())
        tech_rss_feeds = _load_channel_feeds("tech", []) if use_direct_rss else []

        # Collect sources concurrently (either local yarr SQLite or built-in direct RSS + optional TrendRadar + GitHub + YC)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            if use_direct_rss and tech_rss_feeds:
                f_yarr = pool.submit(collect_rss_feeds, tech_rss_feeds, "tech", cutoff_utc, now_utc, warnings)
            else:
                f_yarr = pool.submit(collect_yarr, args.yarr_db, cutoff_utc, now_utc, warnings)
            f_tr = (
                pool.submit(collect_trendradar, args.trendradar_dir, target_day, args.mode, cutoff_utc, now_utc, warnings)
                if args.trendradar_dir.is_dir()
                else None
            )
            f_gh = pool.submit(collect_github_trending, args.mode, now_utc, warnings)
            f_yc = pool.submit(collect_yc_launches, cutoff_utc, now_utc, warnings)

            try:
                primary_items, feed_health = f_yarr.result()
                if use_direct_rss and tech_rss_feeds:
                    rss_items = primary_items
                else:
                    yarr_items = primary_items
            except Exception as exc:
                warnings.append(f"Primary tech collector crashed: {exc}")
            if f_tr is not None:
                try:
                    tr_items = f_tr.result()
                except Exception as exc:
                    warnings.append(f"TrendRadar collector crashed: {exc}")
            try:
                gh_items = f_gh.result()
            except Exception as exc:
                warnings.append(f"GitHub Trending collector crashed: {exc}")
            try:
                yc_items = f_yc.result()
            except Exception as exc:
                warnings.append(f"YC Launches collector crashed: {exc}")

        # Direct HN Algolia fallback when HN feeds returned 0 items
        hn_cnt = sum(1 for it in (yarr_items + rss_items) if it.get("source_family") == "hn")
        if hn_cnt == 0:
            hn_fallback_items = collect_hn_algolia_fallback(cutoff_utc, now_utc, warnings)
            for fh in feed_health:
                if fh.get("feed_id") in (10, 22) and not fh.get("direct_fallback"):
                    fh["direct_fallback"] = "direct_hn_algolia_json"

        raw_items = yarr_items + rss_items + tr_items + gh_items + yc_items + hn_fallback_items
        candidates = cluster_candidates(raw_items)

        # Source 5: Concurrent objective metric enrichment (HN Algolia+Firebase & GitHub API)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_hn = pool.submit(enrich_hn_metrics, candidates, cutoff_utc, warnings)
            f_gh_api = pool.submit(enrich_github_metrics, candidates, now_utc, warnings)
            for fut in (f_hn, f_gh_api):
                try:
                    fut.result()
                except Exception as exc:
                    warnings.append(f"Enrichment failed: {exc}")

    elif args.channel == "finance":
        fin_feeds = _load_channel_feeds("finance", FINANCE_RSS_FEEDS)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            f_rss = pool.submit(collect_rss_feeds, fin_feeds, "finance", cutoff_utc, now_utc, warnings)
            f_tr = (
                pool.submit(
                    collect_trendradar_channel, args.trendradar_dir, target_day, args.mode, "finance", cutoff_utc, now_utc, warnings
                )
                if args.trendradar_dir.is_dir()
                else None
            )
            f_cb = pool.submit(collect_yarr_crunchbase, args.yarr_db, cutoff_utc, now_utc, warnings) if args.yarr_db.is_file() else None

            try:
                rss_items, rss_health = f_rss.result()
                feed_health.extend(rss_health)
            except Exception as exc:
                warnings.append(f"Finance RSS collector crashed: {exc}")
            if f_tr is not None:
                try:
                    tr_items = f_tr.result()
                except Exception as exc:
                    warnings.append(f"Finance TrendRadar collector crashed: {exc}")
            if f_cb is not None:
                try:
                    yarr_items, cb_health = f_cb.result()
                    feed_health.extend(cb_health)
                except Exception as exc:
                    warnings.append(f"Finance Crunchbase collector crashed: {exc}")

        raw_items = rss_items + tr_items + yarr_items
        candidates = cluster_candidates(raw_items)

    else:  # geopolitics
        geo_feeds = _load_channel_feeds("geopolitics", GEOPOLITICS_RSS_FEEDS)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_rss = pool.submit(collect_rss_feeds, geo_feeds, "geopolitics", cutoff_utc, now_utc, warnings)
            f_tr = (
                pool.submit(
                    collect_trendradar_channel,
                    args.trendradar_dir,
                    target_day,
                    args.mode,
                    "geopolitics",
                    cutoff_utc,
                    now_utc,
                    warnings,
                )
                if args.trendradar_dir.is_dir()
                else None
            )

            try:
                rss_items, rss_health = f_rss.result()
                feed_health.extend(rss_health)
            except Exception as exc:
                warnings.append(f"Geopolitics RSS collector crashed: {exc}")
            if f_tr is not None:
                try:
                    tr_items = f_tr.result()
                except Exception as exc:
                    warnings.append(f"Geopolitics TrendRadar collector crashed: {exc}")

        raw_items = rss_items + tr_items
        candidates = cluster_candidates(raw_items)

    # Source 6: History deduplication (reading.sqlite3 read-only, strictly isolated by channel)
    annotate_history(candidates, args.history_db, target_day, args.mode, warnings, channel=args.channel)

    # Assign stable candidate IDs
    for idx, c in enumerate(candidates, start=1):
        c["id"] = f"c{idx:04d}"

    stale_feeds = [f["title"] for f in feed_health if f.get("status") != "ok"]
    elapsed = round(time.monotonic() - t0, 2)

    raw_counts: dict[str, int] = {
        "yarr": len(yarr_items),
        "rss": len(rss_items),
        "trendradar": len(tr_items),
        "total_raw": len(raw_items),
        "clustered_total": len(candidates),
    }
    if args.channel == "tech":
        raw_counts["github_trending"] = len(gh_items)
        raw_counts["yc_launches"] = len(yc_items)
        raw_counts["hn_algolia_fallback"] = len(hn_fallback_items)

    output = {
        "channel": args.channel,
        "meta": {
            "channel": args.channel,
            "mode": args.mode,
            "date": target_day.isoformat(),
            "window_hours": window_hours,
            "cutoff_utc": cutoff_utc.isoformat(),
            "reference_utc": now_utc.isoformat(),
            "elapsed_seconds": elapsed,
            "raw_counts": raw_counts,
            "stale_feeds_count": len(stale_feeds),
        },
        "coverage_warnings": warnings,
        "feed_health": feed_health,
        "candidates": candidates,
    }

    text = json.dumps(output, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
