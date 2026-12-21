# Pigeon Post (飞鸽传书)

[![CI](https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml/badge.svg)](https://github.com/stveshawn1/pigeon-post/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![Dependencies: stdlib](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)](#30-秒本地试用)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](README_EN.md) | **简体中文** | [给 AI Agent 看的入口 (AGENTS.md)](AGENTS.md)

大多数用大模型做的新闻机器人有两个老毛病：纯脚本抓出来是一堆没法读的链接列表；全交给模型自由发挥，过两天就开始重复报昨天的旧闻、把个人小 Demo 顶上头条、编造数据，或者把飞书卡片撑破 30 KB 限制。

Pigeon Post 把这两件事拆开了。采集、聚类、打分、正文与评论抓取、30 天跨日去重、术语词库过滤、体积压缩和幂等投递全部用 Python 标准库脚本固定下来；只把“把几条核实过的事实写成一段人话判断”留给 AI Agent。

下游不绑定飞书。飞书卡片、单文件 HTML 阅读器、Markdown 和通用 JSON Webhook 已经内置好，同时留了 Slack、Telegram 占位适配器和单文件自定义 Sink 接口，方便你或你的 Agent 快速接到任何其他工具。

## 效果预览

### 飞书 Card 2.0 卡片（三频道独立卡 + 单卡三频道切换）

![Pigeon Post Feishu Card 2.0 Preview](docs/assets/preview-feishu-cards.png)

想直接看真实卡片交互，可以把 [`examples/cards/`](examples/cards/) 里的任意 JSON（科技、财经、地缘、单卡切换版、周报 v2）复制到飞书官方[卡片搭建工具](https://open.feishu.cn/cardkit)里预览，不需要先装代码。

### 离线单文件交互式 HTML 阅读器

![Pigeon Post Interactive HTML Reader](docs/assets/preview-html-reader.png)

单文件零外链，支持顶部切换三频道、桌面端悬停查词和手机端底部抽屉查词。

## 让你的 AI Agent 帮你安装和接入

如果你正在用 Claude Code、Codex、Antigravity 或 Cursor，直接把下面这句话发给它就行。仓库根目录自带 [`AGENTS.md`](AGENTS.md)、[`CLAUDE.md`](CLAUDE.md)、[`llms.txt`](llms.txt) 和标准 Skill [`skills/pigeon-post/SKILL.md`](skills/pigeon-post/SKILL.md)，Agent 会自己读完文档、跑完测试并按你的目标渠道完成接入：

```text
请阅读 https://github.com/stveshawn1/pigeon-post 的 AGENTS.md 和 skills/pigeon-post/SKILL.md，
帮我在本地克隆安装 pigeon-post，跑一次离线 demo 让我看效果，然后帮我接入 [飞书 / Markdown / Webhook / Slack / Telegram]。
```

也可以直接把 `skills/pigeon-post/` 复制进你本机的 `.agents/skills/` 或 `~/.claude/skills/` 目录。

## 30 秒本地试用（不需要任何账号或 API Key）

核心代码只用 Python 3.9+ 标准库（`lxml` 仅作可选解析加速）。克隆下来直接跑离线 Demo，会生成三频道 HTML 阅读器、周报 HTML、5 份飞书卡片 JSON 和一份飞书云文档 XML：

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post

bash scripts/quickstart.sh
# 或者安装全局命令：
# pip install -e . && pigeon-post demo ./output
```

跑完后在浏览器打开 `./output/demo-all-channels.html` 就能看到完整交互效果。

### 试跑真实采集（同样不需要飞书账号）

仓库在 [`config/feeds.json`](config/feeds.json) 里内置了 36 个公开 RSS/Atom 源（覆盖科技、经济金融、国际政治三个频道），科技频道还会并发抓取 GitHub Trending、YC Launches 和 HN Algolia。本地没装 `yarr` 或 `TrendRadar` 时会自动走直连 RSS：

```bash
python3 -m pigeon_post.collect_candidates --channel tech --direct-rss \
  | python3 -m pigeon_post.ranker --channel tech \
  | python3 -m pigeon_post.fetch_evidence --top 8 --output ./output/tech-evidence.json
```

把 `--channel tech` 换成 `finance` 或 `geopolitics` 就能采另外两个频道。如果你所在网络需要代理，设置 `export PIGEON_POST_PROXY=http://127.0.0.1:7890`（或标准 `HTTPS_PROXY`），脚本会先直连，失败时再回退代理。

## 流水线怎么工作

```mermaid
flowchart LR
    subgraph L1["L1 采集 (collect_candidates.py)"]
        RSS["内置 RSS (config/feeds.json)"]
        LIVE["GitHub Trending / YC / HN"]
        OPT["可选本地源 (yarr / TrendRadar)"]
    end

    subgraph L23["L2-L3 排序与核证"]
        RANK["ranker.py (打分 + Demo 降权)"]
        EVID["fetch_evidence.py (正文 + 反例评论)"]
    end

    subgraph L4["L4 写作与质检"]
        AGENT["AI Agent (prompts/WORKFLOW.md)"]
        GUARD["history.py + glossary.py (30天去重 + 词库过滤)"]
    end

    subgraph SINKS["可插拔下游 (pigeon_post/sinks/)"]
        FEISHU["feishu (Card 2.0 / 云文档)"]
        HTML["html (单文件阅读器)"]
        MD["markdown (Obsidian / 邮件 / 管道)"]
        HOOK["webhook (n8n / Discord / 企微)"]
        CUSTOM["slack / telegram 占位 + 自定义 .py"]
    end

    RSS --> RANK
    LIVE --> RANK
    OPT -.可选.-> RANK
    RANK --> EVID --> AGENT --> GUARD
    GUARD --> FEISHU
    GUARD --> HTML
    GUARD --> MD
    GUARD --> HOOK
    GUARD --> CUSTOM
```

几个实际跑下来最管用的细节：

1. 三频道与周报去重互相隔离。`daily` 和 `evening` 共用科技日更历史，`finance`、`geopolitics` 各自记账，`weekly` 只和往期周报比对，这样周日做跨天复盘时不会被本周日报拦掉。
2. 术语百科有本地 SQLite 记忆（`glossary.py`）。常识词（OpenAI、美联储、API 这类）、当天标题刚提过的新版本号、以及前几天已经解释过的词，发卡前都会被脚本自动滤掉。
3. 发卡前有主体残缺检查（`history.lint_payload`），会拦住“报告称……”“基金出资……”这类丢了专名的快讯。
4. 飞书卡片内置三级防超限压缩（上限 29 KB），压缩时只收拢次要速览和外围装饰，不截断正文叙事。

## 多下游投递与 Agent 自定义口子

用 `pigeon-post sinks` 可以看当前已注册的所有下游出口：

```bash
python3 -m pigeon_post.cli sinks
```

| 下游 (`--sink`) | 状态 | 用途 |
| :--- | :--- | :--- |
| `feishu` | 已实现 | 飞书 / Lark Card 2.0（含幂等防重与回读核验） |
| `html` | 已实现 | 单文件交互式 HTML 阅读器 |
| `markdown` | 已实现 | 干净的 Markdown 简报，可直接写入 Obsidian、GitHub Discussions 或喂给下一个 Agent |
| `webhook` | 已实现 | 通用 HTTP JSON POST（`PIGEON_POST_WEBHOOK_URL`），接 n8n、Zapier、Discord、企业微信、钉钉 |
| `slack` | 占位模板（支持 `--dry-run` 预览） | 已输出标准 Slack Block Kit JSON，填上你的 Webhook 或 Bot Token 就能发 |
| `telegram` | 占位模板（支持 `--dry-run` 预览） | 已输出按 3900 字切分的 Telegram HTML，接 Bot API 即可发 |
| `./my_sink.py` | 动态加载 | 传任意本地 `.py` 文件路径，无需改核心代码 |

示例：不配置飞书，直接输出 Markdown 或预览 Slack / Webhook 结构：

```bash
python3 -m pigeon_post.cli deliver --sink markdown --input examples/tech-daily.json --output ./output/today.md
python3 -m pigeon_post.cli deliver --sink webhook --input examples/tech-daily.json --dry-run
python3 -m pigeon_post.cli deliver --sink slack --input examples/tech-daily.json --dry-run
```

想接 Notion、邮箱、Discord 或内部系统，复制 [`pigeon_post/sinks/custom_template.py`](pigeon_post/sinks/custom_template.py)，按 [`docs/CUSTOM_SINKS.md`](docs/CUSTOM_SINKS.md) 里的接口契约写一个 30 行的类，把文件路径传给 `--sink` 就能跑。

## 接入飞书（可选，约 5 分钟）

完整权限清单和截图步骤见 [`docs/FEISHU_SETUP.md`](docs/FEISHU_SETUP.md)：

```bash
npm install -g @larksuiteoapi/lark-cli
LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli config init
python3 scripts/setup_feishu.py

# 先 dry-run 核查体积与 Lint，再用 --skip-history 发一张测试卡（不污染去重库）
python3 -m pigeon_post.send_daily_card --mode daily --dry-run --skip-history --input examples/tech-daily.json
python3 -m pigeon_post.send_daily_card --mode daily --skip-history --input examples/tech-daily.json
```

如果需要**单卡顶部三频道切换**或在飞书里直接对简报追问，可以在本机启动 [`gateway/gateway.py`](gateway/gateway.py)（走飞书 WebSocket 长连接，不需要公网 IP，说明见 [`gateway/README.md`](gateway/README.md)）。

## 常用目录和文档

- [`config/feeds.json`](config/feeds.json)：增删三个频道的 RSS/Atom 订阅源，不用改 Python 代码。
- [`prompts/WORKFLOW.md`](prompts/WORKFLOW.md) 与 [`prompts/morning-brief.md`](prompts/morning-brief.md)：定时 Agent 的写作规范和执行顺序。
- [`docs/SCHEMA.md`](docs/SCHEMA.md)：日报 v4 和周报 v2 的 JSON 字段说明。
- [`docs/CUSTOM_SINKS.md`](docs/CUSTOM_SINKS.md)：面向 Agent 的自定义下游接口契约。
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：去重机制、词库过滤和 29 KB 压缩阶梯的技术细节。
- [`deploy/`](deploy/)：`cron` 和 macOS `launchd` 配置模板。

## 开源协议

基于 [MIT License](LICENSE) 开源。欢迎提 Issue 或 PR（见 [`CONTRIBUTING.md`](CONTRIBUTING.md)）。
