# 🕊️ Pigeon Post（飞鸽传书）

**多源情报采风、确定性排序与原件核证、多下游飞书投递与交互式阅读套件**

[![CI](https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml/badge.svg)](https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)](#安装与-30-秒体验)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](README_EN.md) | **简体中文**

---

`pigeon-post` 是一套**零外部 Python 依赖、开箱即用**的新闻与行业情报流水线：从 RSS、Hacker News、GitHub Trending、YC Launches（以及可选的本地 `yarr` / `TrendRadar`）采集多源信号，经过确定性打分、正文与评论核证、30 天跨频道隔离去重和持久化术语词库过滤，最终一键渲染并投递到 **飞书 Card 2.0 交互卡片**、**单卡三频道切换版**、**飞书云文档（DocxXML）** 和 **单文件交互式 HTML 阅读器**。

---

## 核心特性

- **零依赖开箱即用**：核心流水线完全基于 Python 3.9+ 标准库（`lxml` 仅作可选加速），无需配置数据库服务、消息队列或公网服务器。
- **三频道严格隔离 + 周报 / 晚报版次**：
  - 🤖 `tech`（AI 与科技创业：`daily` / `evening`）
  - 📈 `finance`（经济金融与投资：`finance`）
  - 🌍 `geopolitics`（国际政治与地缘：`geopolitics`）
  - 🧭 `weekly`（周日跨频道结构性趋势周报 v2，与日报去重流完全隔离）
- **四层可复现流水线（L1–L4）**：
  - **L1 采集与聚类**（`collect_candidates.py`）：内置 36 个公开 RSS 源（[`config/feeds.json`](config/feeds.json)）+ GitHub Trending + YC Launches + HN Algolia，同时兼容只读接入本地 `yarr` 与 `TrendRadar`。
  - **L2 确定性排序与护栏**（`ranker.py`）：多维权重、权威源识别、个人小 Demo 降权（G1 护栏）、热度客观信号提取。
  - **L3 原件证据抓取**（`fetch_evidence.py`）：正文抽取、GitHub README / Release 抓取、HN 高信噪比反例评论提取。
  - **L4 Agent 编辑规范与质量门禁**（[`prompts/WORKFLOW.md`](prompts/WORKFLOW.md) + `history.py` + `glossary.py`）：30 天防重、主体专名完整性 Lint、持久化新词词库（自动剔除常识词 / 标题自指词 / 历史已解释词）。
- **四类飞书与离线阅读下游**：
  1. **飞书 Card 2.0 独立卡片**：各频道独立视觉色板、折叠面板、VChart 手机端安全图表、内置 **≤29KB 三级自动压缩阶梯**（绝不截断核心叙事）。
  2. **飞书单卡三频道切换版**：单张卡片顶部提供频道切换按钮，配合 WebSocket 网关原地刷新卡片。
  3. **单文件零外链交互式 HTML**：支持单频道与三频道合并切换、术语 Hover 浮窗 / 移动端底部抽屉、安全 XSS 转义。
  4. **飞书云文档（DocxXML）**：结构化标题、引用块、术语表与 `<html5-block>` 嵌入，自动识别缺失权限并返回申请链接。
- **本地 WebSocket 交互网关**（[`gateway/gateway.py`](gateway/gateway.py)）：基于 `lark-cli` 长连接（**无需公网 IP**），承接单卡切换回调与简报上下文追问。

---

## 系统架构

```mermaid
flowchart LR
    subgraph L1["L1 · 多源采集 (collect_candidates.py)"]
        RSS["内置 RSS 源<br/>config/feeds.json"]
        LIVE["GitHub Trending<br/>YC Launches / HN Algolia"]
        OPT["可选本地加速<br/>yarr / TrendRadar"]
    end

    subgraph L23["L2–L3 · 排序与证据核证"]
        RANK["ranker.py<br/>多维打分 + G1 护栏"]
        EVID["fetch_evidence.py<br/>原件正文 + 社区反例评论"]
    end

    subgraph L4["L4 · 写作、去重与质检"]
        AGENT["AI Agent / 编辑脚本<br/>prompts/WORKFLOW.md"]
        GUARD["history.py + glossary.py<br/>30天隔离去重 · 主体Lint · 词库过滤"]
    end

    subgraph OUT["多下游渲染与投递"]
        CARD["飞书 Card 2.0<br/>三频道 / 单卡切换 / 周报 v2"]
        HTML["单文件交互 HTML<br/>零外链 · 术语抽屉"]
        DOC["飞书云文档<br/>DocxXML + html5-block"]
        GW["WebSocket 网关<br/>卡片切换回调 + 飞书追问"]
    end

    RSS --> RANK
    LIVE --> RANK
    OPT -.可选.-> RANK
    RANK --> EVID --> AGENT --> GUARD
    GUARD --> CARD
    GUARD --> HTML
    GUARD --> DOC
    CARD <--> GW
```

---

## 安装与 30 秒体验

> **无需配置飞书账号或任何 API Key**，克隆后一条命令即可跑通全部单测，并生成完整的三频道交互式 HTML 阅读器、周报 HTML、飞书卡片 JSON 和 DocxXML 预览。

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post

# 方式一：一键运行测试 + 生成所有下游示例预览（零依赖）
bash scripts/quickstart.sh
# 或: make quickstart

# 方式二：以可编辑包安装，获得 `pigeon-post` 全局命令
pip install -e .
pigeon-post demo ./output
```

运行完成后，用浏览器直接打开 `./output/demo-all-channels.html` 和 `./output/demo-weekly-v2.html` 即可查看离线交互式阅读效果；`./output/demo-card-*.json` 与 `./output/demo-feishu-doc.xml` 分别是飞书卡片 2.0 与云文档的预览产物。

### 实时采集真实新闻（同样无需飞书账号）

```bash
# 科技频道：自动使用内置 22 个公开 RSS + GitHub Trending + YC Launches + HN
python3 -m pigeon_post.collect_candidates --channel tech --direct-rss \
  | python3 -m pigeon_post.ranker --channel tech \
  | python3 -m pigeon_post.fetch_evidence --top 8 --output ./output/tech-evidence.json

# 经济金融频道
python3 -m pigeon_post.collect_candidates --channel finance \
  | python3 -m pigeon_post.ranker --channel finance > ./output/finance-ranked.json

# 国际政治与地缘频道
python3 -m pigeon_post.collect_candidates --channel geopolitics \
  | python3 -m pigeon_post.ranker --channel geopolitics > ./output/geo-ranked.json
```

> 如处于需要代理的网络环境，只需设置 `export PIGEON_POST_PROXY=http://127.0.0.1:7890`（或标准 `HTTPS_PROXY`），脚本会自动直连优先、失败时回退代理。

---

## 5 分钟接入飞书投递

完整图文步骤见 **[飞书开放平台配置指南（docs/FEISHU_SETUP.md）](docs/FEISHU_SETUP.md)**，核心只需 3 步：

1. **安装并登录官方 `lark-cli`**：
   ```bash
   npm install -g @larksuiteoapi/lark-cli
   LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli config init
   ```
2. **运行交互式配置向导**（生成本地 `config/config.json`，已默认加入 `.gitignore`）：
   ```bash
   python3 scripts/setup_feishu.py
   ```
   或者直接复制模板并配置环境变量：
   ```bash
   cp config/config.example.json config/config.json
   # 或 cp .env.example .env
   ```
3. **预检并试发样刊**（加 `--skip-history` 避免写入正式去重库）：
   ```bash
   # 先 dry-run 检查体积与 Lint 告警
   python3 -m pigeon_post.send_daily_card --mode daily --dry-run --skip-history \
     --input examples/tech-daily.json

   # 发送独立频道卡片（自动核验身份 + 幂等防重 + 回读确认）
   python3 -m pigeon_post.send_daily_card --mode daily --skip-history \
     --input examples/tech-daily.json

   # 合并生成三频道切换版交互 HTML（加 --attach-html 可同时发文件附件）
   python3 -m pigeon_post.send_daily_card --bundle-html \
     examples/tech-daily.json examples/finance-daily.json examples/geopolitics-daily.json \
     --render-html ./output/today.html

   # 生成飞书云文档（加 --dry-run 仅输出 XML，不调用接口）
   python3 -m pigeon_post.render_feishu_doc --input examples/tech-daily.json --dry-run
   ```

---

## 与 AI Agent / 定时任务配合

这套项目将**确定性工程**（采集、聚类、打分、正文抓取、去重、词库过滤、体积压缩、幂等投递与回读验证）全部收敛到 Python 脚本里，把**语义综合与判断**留给任意你喜欢的 AI Agent（Codex、Claude Code、Antigravity、Gemini CLI 等）：

- 完整编辑红线与执行契约：[`prompts/WORKFLOW.md`](prompts/WORKFLOW.md)
- 早班三频道 + 周日周报 Prompt 模板：[`prompts/morning-brief.md`](prompts/morning-brief.md)
- 晚班增量 Prompt 模板：[`prompts/evening-brief.md`](prompts/evening-brief.md)
- macOS `launchd` 与 `cron` 模板：[`deploy/`](deploy/)
- 飞书双向追问与单卡三频道切换网关：[`gateway/README.md`](gateway/README.md)

---

## 目录结构

```text
pigeon-post/
├── pigeon_post/                 # 核心 Python 包（零外部依赖）
│   ├── cli.py                    # 统一命令行入口 (`pigeon-post`)
│   ├── config.py                 # 环境变量 / config.json 统一配置解析
│   ├── collect_candidates.py     # L1 多源采集（内置 RSS + GitHub + YC + HN + 可选 yarr/TrendRadar）
│   ├── ranker.py                 # L2 确定性多维打分与质量护栏
│   ├── fetch_evidence.py         # L3 原件正文与社区评论抓取
│   ├── collect_weekly.py         # 7 天跨频道周报聚合器
│   ├── history.py                # SQLite 30 天隔离去重 + 主体残缺/标签 Lint
│   ├── glossary.py               # 持久化术语词库（剔除常识/自指/历史已释词）
│   ├── cards.py                  # 飞书 Card 2.0 渲染与 29KB 三级防截断压缩
│   ├── render_html.py            # 单文件零外链交互式 HTML 阅读器
│   ├── render_feishu_doc.py      # 飞书云文档 DocxXML 渲染与发布
│   ├── feishu.py                 # lark-cli 身份校验、幂等发送、回读与归档
│   └── send_daily_card.py        # 投递编排主入口
├── gateway/                      # 本地飞书 WebSocket 交互网关（卡片切换 + 追问）
├── config/                       # 信源配置与配置模板（feeds.json / config.example.json）
├── prompts/                      # AI Agent 编辑契约与早晚班 Prompt 模板
├── docs/                         # 架构设计、飞书接入指南、JSON Schema 文档
├── examples/                     # 三频道日报、周报 v2、AI 能力专题完整样例 JSON
├── deploy/                       # cron 与 macOS launchd 部署模板
├── scripts/                      # 一键 quickstart 与交互式 setup 向导
└── tests/                        # 完整单元测试套件
```

---

## 自定义与扩展

- **增删新闻源**：直接编辑 [`config/feeds.json`](config/feeds.json)（无需改代码），支持为 `tech` / `finance` / `geopolitics` 三个频道独立增减 RSS/Atom 源。
- **可选本地数据源加速**：若本机已部署 [yarr](https://github.com/nkanaev/yarr) 或 [TrendRadar](https://github.com/sansan0/TrendRadar)，只需配置 `PIGEON_POST_YARR_DB` 或 `PIGEON_POST_TRENDRADAR_DIR`（或在 `config/config.json` 中填写路径），采集器会自动以只读模式接入。
- **JSON 字段规范**：详见 [`docs/SCHEMA.md`](docs/SCHEMA.md)。
- **架构原理**：详见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 贡献与协议

欢迎提交 Issue 和 Pull Request！请参阅 [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`SECURITY.md`](SECURITY.md)。

本项目基于 [MIT License](LICENSE) 开源。
