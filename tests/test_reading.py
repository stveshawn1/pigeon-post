from datetime import timedelta
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

_PKG_DIR = str(Path(__file__).resolve().parent.parent / "pigeon_post")
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

import feishu
import glossary
import history
import render_feishu_doc
import render_html
import send_daily_card as app


class ReadingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.mock(history, "DB", root / "test.sqlite3")
        self.mock(feishu, "BRIEF_ARCHIVE_DIR", root / "briefs")
        self.mock(feishu, "_call_lark", side_effect=AssertionError("no network"))
        self.mock(feishu, "verified_recipient", return_value=())
        self.messages = self.mock(feishu, "recent_cards", return_value=[])
        self.send = self.mock(feishu, "send_and_verify", side_effect=lambda *a, **kw: dict(
            status="sent", message_id="test", ok=True, chat_id_matches=True, readback_title_verified=True))
        self.db = history.connect()
        self.addCleanup(self.db.close)
        self.day = app.datetime.now(app.ZoneInfo("Asia/Shanghai")).date().isoformat()
        self.item = dict(event="acme-v2", title="测试", summary="发布", facts=["事实"], analysis="待核",
                         url="https://example.org/launch?id=2&utm_source=rss")
        self.payload = dict(date=self.day, categories=dict(products=[self.item]))
        self.file = root / "input.json"

    def mock(self, module, key, *args, **kwargs):
        change = patch.object(module,key,*args,**kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def run_card(self, mode="evening", quiet=None):
        self.file.write_text(json.dumps(self.payload))
        key = app.EDITIONS[mode][1] + "-" + self.day.replace("-", "")
        with self.db:
            return app.execute(self.db, Namespace(mode=mode, history=None, check=None, quiet=quiet,
                               input=self.file, dry_run=False, idempotency_key=key))

    def test_increment(self):
        self.run_card("daily")
        self.item.update(url="https://example.org/review", summary="实测变慢")
        with self.assertRaises(ValueError):
            self.run_card()
        self.item.update(delta="实测变慢")
        self.assertTrue(self.run_card()["archived"])
        self.assertEqual(self.run_card()["status"],"already_done")
        self.assertEqual(self.send.call_count,2)
        index=json.loads((feishu.BRIEF_ARCHIVE_DIR/"index.json").read_text())
        self.assertEqual(index["latest"],self.day+"_evening.json")

    def test_cross_day(self):
        self.run_card()
        self.item.update(event="other-key",summary="改写",url="http://www.example.org/launch?id=2#tag")
        tomorrow=(app.date.fromisoformat(self.day)+timedelta(days=1)).isoformat()
        with self.assertRaises(ValueError):
            history.validate(self.payload,"daily",history.recent(self.db,tomorrow))
        self.assertEqual(len(history.validate(self.payload,"daily",[])),1)

    def test_quiet(self):
        self.run_card(quiet=self.day)
        self.assertEqual(app.missing_cards(self.db,self.day,"evening"),[])
        self.assertIn("daily",app.missing_cards(self.db,self.day,"daily"))
        self.assertEqual(self.run_card()["status"],"already_done")
        self.send.assert_not_called()

    def test_failed_delivery(self):
        self.send.side_effect=lambda *a,**kw:dict(status="sent",ok=False)
        with self.assertRaises(RuntimeError):
            self.run_card()
        self.assertEqual(history.recent(self.db,self.day),[])
        self.assertEqual(app.missing_cards(self.db,self.day,"evening"),["evening"])

    def test_sunday(self):
        day="2026-12-20"
        self.messages.return_value=["AI 与创业早读｜"+day]
        self.assertEqual(app.missing_cards(self.db,day,"daily"),["weekly"])
        self.assertEqual(app.missing_cards(self.db,day,"evening"),["evening"])
        pick=dict(self.item,name="产品",who_uses="用户",why_try="测试",missing_evidence="留存")
        app.prepare(self.db,dict(date=day,picks=[pick]),"weekly")

    def test_batch(self):
        self.payload["categories"]["products"].append(self.item)
        with self.assertRaises(ValueError):
            self.run_card()
        self.send.assert_not_called()

    def test_weekly_example(self):
        example = Path(__file__).resolve().parent.parent / "examples/weekly-v1-legacy.json"
        payload = json.loads(example.read_text())
        card = app.cards.build_weekly_card(payload)
        elements = card["body"]["elements"]
        self.assertIn("本周创业信号", elements[0]["content"])
        panels = [e for e in elements if e["tag"] == "collapsible_panel"]
        self.assertEqual(len(panels), 2)
        for panel in panels:
            self.assertFalse(panel["expanded"])
            text = panel["elements"][0]["content"]
            for _, label in app.cards.WEEKLY_FIELDS:
                self.assertIn(label, text)
            self.assertIn("](https://", text)

    def test_five_categories_order_and_hide_empty(self):
        def make_item(idx: int) -> dict:
            return {
                "event": f"cat-item-{idx}",
                "title": f"条目标题{idx}",
                "summary": f"条目{idx}核心结果说明。",
                "source": "GitHub",
                "date": self.day,
                "facts": ["事实一"],
                "take": "判断一",
                "links": [{"label": "原页", "url": f"https://example.org/item-{idx}"}],
            }

        payload = {
            "date": self.day,
            "categories": {
                "wildcards": [make_item(5)],
                "capital": [make_item(4)],
                "products": [],  # empty category must be hidden
                "opensource": [make_item(2)],
                "models": [make_item(1)],
            },
        }
        card, events = app.prepare(self.db, payload, "daily")
        self.assertEqual(len(events), 4)
        cat_headers = [
            e["content"]
            for e in card["body"]["elements"]
            if e["tag"] == "markdown" and " · 1</text_tag>" in e["content"]
        ]
        self.assertEqual(
            cat_headers,
            [
                "<text_tag color='purple'>🧠 模型与前沿 · 1</text_tag>",
                "<text_tag color='green'>🛠️ GitHub 与开源 · 1</text_tag>",
                "<text_tag color='orange'>💼 资本与行业 · 1</text_tag>",
                "<text_tag color='turquoise'>✨ 意外发现与反证 · 1</text_tag>",
            ],
        )
        card_text = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("产品与体验", card_text)

    def test_new_and_legacy_item_fields_compatibility(self):
        new_item = {
            "event": "sotto-ring-launch",
            "title": "Sotto推出AI耳语输入戒指",
            "highlight": "YC S25",
            "highlight_color": "blue",
            "summary": "Sotto发布低声语音输入智能戒指并开放首批预订，主打安静场景免掏手机记录。",
            "source": "YC Launches",
            "date": self.day,
            "signal": "HN 412赞/188评 · 2源共振",
            "background": "Sotto 是 YC S25 硬件团队做的 AI 语音输入智能戒指。",
            "why_pick": "语音硬件从胸针转向戒指形态，低声输入切口稀缺。",
            "facts": [
                "戒指支持轻按说话，官方称连续待机可达 **5 天**。",
                "首批发售价格定为 **199 美元**，预计下季度出货。",
            ],
            "take": "耳语识别准确率与防水续航未见独立实测，真实佩戴留存待验证。",
            "analysis": "旧字段不应覆盖 take",
            "links": [{"label": "YC 发布页", "url": "https://example.org/sotto"}],
        }
        legacy_item = {
            "event": "legacy-model-v1",
            "title": "旧版格式条目测试",
            "summary": "验证旧版仅含 analysis 与 facts 的 JSON 仍可正常渲染。",
            "source": "Official Blog",
            "date": self.day,
            "facts": ["旧版事实一", "旧版事实二"],
            "analysis": "旧版 analysis 应回退渲染在冷静判断下。",
            "url": "https://example.org/legacy",
        }
        card = app.cards.build_daily_card(
            {
                "date": self.day,
                "categories": {
                    "products": [new_item],
                    "models": [legacy_item],
                },
            }
        )
        panels = [e for e in card["body"]["elements"] if e["tag"] == "collapsible_panel"]
        self.assertEqual(len(panels), 2)

        # Panel 1 is models (legacy_item), Panel 2 is products (new_item)
        legacy_panel, new_panel = panels[0], panels[1]

        legacy_header = legacy_panel["header"]["title"]["content"]
        legacy_body = legacy_panel["elements"][0]["content"]
        legacy_btn = legacy_panel["elements"][1]["text"]["content"]
        self.assertEqual(legacy_header, "<text_tag color='purple'>01</text_tag> **旧版格式条目测试**")
        self.assertIn(f"<font color='grey'>Official Blog · {self.day}</font>", legacy_body)
        self.assertNotIn("**背景**", legacy_body)
        self.assertNotIn("**为什么看**", legacy_body)
        self.assertIn("**关键事实**\n• 旧版事实一", legacy_body)
        self.assertIn("**冷静判断**\n旧版 analysis 应回退渲染在冷静判断下。", legacy_body)
        self.assertNotIn("📌", legacy_body)
        self.assertNotIn("局限与启发", legacy_body)
        self.assertEqual(legacy_btn, "打开原件 · Official Blog ↗")

        new_header = new_panel["header"]["title"]["content"]
        new_body = new_panel["elements"][0]["content"]
        new_btn = new_panel["elements"][1]["text"]["content"]
        self.assertEqual(new_header, "<text_tag color='blue'>02</text_tag> **Sotto推出AI耳语输入戒指**")
        self.assertNotIn("HN 412赞", new_header)
        self.assertNotIn("YC Launches", new_header)
        self.assertIn(f"<font color='grey'>YC Launches · {self.day} · HN 412赞/188评 · 2源共振</font>", new_body)
        self.assertIn("**背景**　Sotto 是 YC S25 硬件团队做的 AI 语音输入智能戒指。", new_body)
        self.assertIn("**为什么看**　语音硬件从胸针转向戒指形态，低声输入切口稀缺。", new_body)
        self.assertIn("**关键事实**\n• 戒指支持轻按说话", new_body)
        self.assertIn("**冷静判断**\n耳语识别准确率与防水续航未见独立实测", new_body)
        self.assertNotIn("旧字段不应覆盖 take", new_body)
        self.assertEqual(new_btn, "打开原件 · YC 发布页 ↗")

        # Verify build_evening_card also works with new fields
        evening_card = app.cards.build_evening_card(
            {"date": self.day, "categories": {"products": [new_item]}}
        )
        self.assertEqual(evening_card["header"]["template"], "indigo")
        self.assertIn("晚间增量", evening_card["header"]["title"]["content"])

    def test_full_load_10_deep_reads_and_10_quick_signals_under_limit(self):
        cat_keys = [k for k, _, _ in app.cards.FIXED_CATEGORIES]
        categories = {k: [] for k in cat_keys}
        for i in range(10):
            cat = cat_keys[i // 2]
            categories[cat].append(
                {
                    "event": f"full-deep-{i + 1}",
                    "title": f"主体{i + 1}发布新一代工具降本40%",
                    "highlight": f"融资{i + 1}亿美元" if i % 2 == 0 else f"GH +{1200 + i * 100}★",
                    "highlight_color": "orange" if i % 2 == 0 else "green",
                    "summary": f"团队{i + 1}上线新版开源推理引擎并公开基准数据，单卡吞吐提升40%且支持端侧部署。",
                    "source": "GitHub" if cat == "opensource" else "TechCrunch",
                    "date": self.day,
                    "signal": f"HN {300 + i * 25}赞/{120 + i * 10}评 · 3源共振",
                    "background": f"项目{i + 1}由前开源基础设施团队开发，主打轻量化端侧推理与开发者调试。",
                    "why_pick": "实测吞吐与显存占用均给出可复现脚本，直接影响中小团队部署成本。",
                    "facts": [
                        f"公开基准显示 8B 模型在消费级显卡吞吐达 **{95 + i} tok/s**。",
                        "代码采用 Apache-2.0 协议，已合并 4 个硬件后端。",
                        "首批支持 macOS 与 Linux，Windows 仍在试验分支。",
                    ],
                    "take": "官方基准偏向短上下文场景，长文档并发下的显存碎片表现尚缺第三方复测。",
                    "links": [
                        {"label": "原件", "url": f"https://example.org/deep/{i + 1}"},
                        {"label": "HN 讨论", "url": f"https://news.ycombinator.com/item?id={40000 + i}"},
                    ],
                }
            )

        quick_signals = [
            {
                "event": f"full-quick-{i + 1}",
                "status": "已核原件" if i % 2 == 0 else "快讯/未核原件",
                "subject": f"速览主题{i + 1}",
                "text": f"公司{i + 1}公布最新季度接口调用价格下调25%，覆盖亚洲与欧洲节点。",
                "url": f"https://example.org/quick/{i + 1}",
            }
            for i in range(10)
        ]

        payload = {
            "date": self.day,
            "overview": [
                {"tag": "模型", "color": "purple", "text": "端侧推理与开源工具同步压低部署成本"},
                {"tag": "硬件", "color": "blue", "text": "低摩擦语音穿戴设备进入小批量预售验证"},
                {"tag": "资本", "color": "orange", "text": "基础设施与垂直行业大额融资节奏加快"},
            ],
            "categories": categories,
            "quick_signals": quick_signals,
            "coverage_note": "yarr 正常 · TrendRadar 正常 · 核查 16 个原件页面",
        }

        events = history.validate(payload, "daily", [])
        self.assertEqual(len(events), 20)

        card = app.cards.build_daily_card(payload)
        self.assertEqual(card["schema"], "2.0")
        size_bytes = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
        self.assertLess(size_bytes, 28500)

        quick_panel = [
            e for e in card["body"]["elements"] if e.get("element_id") == "panel_quick_signals"
        ][0]
        quick_header = quick_panel["header"]["title"]["content"]
        self.assertIn("其余 10 条值得留意", quick_header)
        self.assertIn("速览主题1 / 速览主题2 / 速览主题3 / 速览主题4 / 速览主题5", quick_header)
        self.assertNotIn("速览主题6", quick_header)

    def test_auto_compression_step1_step2_and_overflow(self):
        cat_keys = [k for k, _, _ in app.cards.FIXED_CATEGORIES]

        def build_heavy_payload(extra_text_mult: int = 1, extra_links: int = 4) -> dict:
            categories = {k: [] for k in cat_keys}
            for i in range(10):
                cat = cat_keys[i // 2]
                categories[cat].append(
                    {
                        "event": f"heavy-{i + 1}",
                        "title": f"超载测试条目{i + 1}发布关键版本",
                        "highlight": "重磅更新",
                        "summary": f"条目{i + 1}发布重要更新并给出详细基准对比与部署说明。",
                        "source": "GitHub",
                        "date": self.day,
                        "signal": "GH 日榜 +2,118★ · 3源共振",
                        "background": ("这家团队由前芯片与编译器工程师创立，专注端侧推理优化。" * extra_text_mult),
                        "why_pick": "社区讨论热度极高，且直接给出可复现对比脚本。",
                        "facts": [
                            "关键事实一：单卡吞吐提升 **42%**，延迟下降明显。",
                            "关键事实二：开源协议改为 MIT，允许商业集成。",
                            "关键事实三：提供完整的量化工具链与评估套件，附带十余项基准数据脚本。",
                            "关键事实四：支持多平台交叉编译并在树莓派与移动端完成初步实测验证。",
                        ],
                        "take": ("实际生产环境里**并发稳定性**和长上下文显存碎片仍缺少独立复测数据。" * extra_text_mult),
                        "links": [
                            {"label": f"信源{j}", "url": f"https://example.org/heavy/{i + 1}/src/{j}"}
                            for j in range(extra_links)
                        ],
                    }
                )
            quick_signals = [
                {
                    "event": f"heavy-q-{i + 1}",
                    "status": "已核原件",
                    "subject": f"快讯{i + 1}",
                    "text": f"补充线索{i + 1}公布接口降价与地区节点扩容计划，详细变更见官方公告。",
                    "url": f"https://example.org/heavy-q/{i + 1}",
                }
                for i in range(10)
            ]
            return {
                "date": self.day,
                "categories": categories,
                "quick_signals": quick_signals,
                "coverage_note": "覆盖正常",
            }

        # Case 1: Triggers Step 1 only (raw > 29KB, after Step 1 <= 29KB)
        p_step1 = build_heavy_payload(extra_text_mult=1, extra_links=11)
        for items in p_step1["categories"].values():
            for item in items:
                item["facts"].append(
                    "关键事实五：附带完整基准对比报告、内存曲线、吞吐统计表与跨平台构建说明。"
                )
        raw_card_1 = app.cards._assemble_daily_card(p_step1)
        self.assertGreater(app.cards._card_size_bytes(raw_card_1), app.cards.MAX_CARD_BYTES)
        original_links_len = len(p_step1["categories"]["models"][0]["links"])

        card1 = app.cards.build_daily_card(p_step1)
        self.assertEqual(card1["schema"], "2.0")
        self.assertLessEqual(app.cards._card_size_bytes(card1), app.cards.MAX_CARD_BYTES)
        # Caller payload must remain unmutated
        self.assertEqual(len(p_step1["categories"]["models"][0]["links"]), original_links_len)
        card1_str = json.dumps(card1, ensure_ascii=False)
        self.assertNotIn("补充信源：", card1_str)
        self.assertNotIn("关键事实三", card1_str)
        self.assertIn("打开原件 · 信源0 ↗", card1_str)
        self.assertIn("其余 10 条值得留意", card1_str)  # Step 2 was NOT needed

        # Case 2: Triggers Step 2 (Step 1 still > 29KB, Step 2 <= 29KB)
        p_step2 = build_heavy_payload(extra_text_mult=7, extra_links=3)
        after_step1 = app.cards._assemble_daily_card(app.cards._compress_step1(p_step2))
        self.assertGreater(app.cards._card_size_bytes(after_step1), app.cards.MAX_CARD_BYTES)

        card2 = app.cards.build_daily_card(p_step2)
        self.assertEqual(card2["schema"], "2.0")
        self.assertLessEqual(app.cards._card_size_bytes(card2), app.cards.MAX_CARD_BYTES)
        card2_str = json.dumps(card2, ensure_ascii=False)
        self.assertIn("其余 6 条值得留意", card2_str)
        self.assertNotIn("补充信源：", card2_str)
        # Check no unclosed markdown bold markers in compressed panels
        for elem in card2["body"]["elements"]:
            if elem.get("tag") == "collapsible_panel" and elem.get("element_id", "").startswith("panel_item_"):
                body_md = elem["elements"][0]["content"]
                self.assertEqual(body_md.count("**") % 2, 0)

        # Case 3: Truly impossible payload still raises ValueError after both steps
        p_huge = build_heavy_payload(extra_text_mult=4, extra_links=3)
        for items in p_huge["categories"].values():
            for item in items:
                item["summary"] = "超长摘要不可压缩内容" * 80
        with self.assertRaises(ValueError):
            app.cards.build_daily_card(p_huge)

    def _sample_v3_payload(self) -> dict:
        return {
            "date": self.day,
            "doc_url": "https://example.feishu.cn/docx/abc123",
            "overview": [
                {"tag": "算力", "color": "purple", "text": "HBM3E 产能吃紧推动推理栈转向合成数据与端侧量化"},
                {"tag": "开源", "color": "green", "text": "单机推理框架给出可复现吞吐基准"},
            ],
            "chart_data": {
                "title": "今日信号分布",
                "items": [
                    {"label": "模型与前沿", "value": 2},
                    {"label": "GitHub 与开源", "value": 1},
                    {"label": "产品与体验", "value": 1},
                ],
            },
            "categories": {
                "models": [
                    {
                        "event": "v3-hbm3e-synth-2026",
                        "title": "头部实验室用合成数据把长文本训练成本压低38%",
                        "highlight": "成本-38%",
                        "highlight_color": "purple",
                        "lead": "OpenAI 与上游存储厂披露 HBM3E 供需缺口后，研究团队改用合成数据管线在同等精度下将训练开销压低 38%。",
                        "source": "Official Research Blog",
                        "date": self.day,
                        "signal": "HN 540赞/210评 · 3源共振",
                        "story": [
                            "过去半年，多模态长上下文训练的最大瓶颈卡在 HBM3E 显存带宽与高价 HBM 模组供给上。哪怕算力卡到位，HBM 堆叠良率波动仍让单次 128K 预训练成本居高不下。",
                            "新方案把原本需要人工标注的推理轨迹替换为两阶段合成数据筛选：先由强教师模型生成候选推理链，再经形式化校验器过滤幻觉样本，最终仅保留 19% 高信噪比语料。文中同时保留了 [MCP](https://modelcontextprotocol.io) 现有链接，且提到 OpenAI 时不应误把 AI 词条拆开。",
                            "实测在三项代码与数学基准上，模型得分与全量人工语料持平，总 GPU 小时数下降 **38%**，相关过滤脚本已同步开源。"
                        ],
                        "so_what": "合成数据从“补数据量”转向“省显存与算力”，但高度依赖可自动验证的数学与代码领域，开放式人文任务仍缺独立复测。",
                        "terms": ["HBM3E", "HBM", "合成数据"],
                        "links": [
                            {"label": "研究原文", "url": "https://example.org/v3-synth"},
                            {"label": "开源脚本", "url": "https://github.com/example/synth-filter"},
                        ],
                    }
                ]
            },
            "quick_signals": [
                {
                    "event": "v3-quick-1",
                    "status": "已核原件",
                    "subject": "推理降价",
                    "text": "某云厂商宣布批量推理接口价格下调 25%，覆盖亚太节点。",
                    "url": "https://example.org/q1",
                }
            ],
            "glossary": [
                {
                    "term": "HBM",
                    "full_name": "High Bandwidth Memory（高带宽内存）",
                    "one_liner": "把多层内存芯片垂直堆叠在 GPU 旁边的高速显存，决定大模型一次能吞吐多少数据。",
                    "in_context": "本文训练成本居高不下的硬件瓶颈来源。",
                    "url": "https://en.wikipedia.org/wiki/High_Bandwidth_Memory",
                },
                {
                    "term": "HBM3E",
                    "full_name": "第五代高带宽内存增强版",
                    "one_liner": "目前主力 AI 加速卡搭载的最新一代高带宽堆叠显存，单颗带宽较上代提升约 50%。",
                    "in_context": "当前供给紧缺，倒逼团队在算法侧压缩训练数据开销。",
                    "url": "https://example.org/wiki/hbm3e",
                },
                {
                    "term": "合成数据",
                    "full_name": "Synthetic Data",
                    "one_liner": "由模型按规则生成并经自动过滤的训练语料，用来替代昂贵的人工采集与标注。",
                    "in_context": "研究团队用来把训练总成本压低 38% 的核心手段。",
                    "url": "https://example.org/wiki/synthetic-data",
                },
                {
                    "term": "AI",
                    "full_name": "Artificial Intelligence",
                    "one_liner": "人工智能，用于测试 ASCII 词边界不会误伤 OpenAI。",
                    "url": "https://example.org/wiki/ai",
                },
                {
                    "term": "MCP",
                    "full_name": "Model Context Protocol",
                    "one_liner": "模型连接外部工具与数据源的开放协议。",
                    "url": "https://example.org/wiki/mcp-alt",
                },
            ],
            "coverage_note": "yarr 正常 · TrendRadar 正常 · 已核 12 页原件",
        }

    def test_v3_narrative_glossary_autolink_vchart_and_doc_url(self):
        payload = self._sample_v3_payload()
        # history.validate must accept v3 items that use `lead` instead of `summary`
        events = history.validate(payload, "daily", [])
        self.assertEqual(len(events), 2)
        self.assertIn("HBM3E", events[0]["summary"])

        # Delta validation against `lead` on follow-up
        followup = json.loads(json.dumps(payload))
        followup["categories"]["models"][0]["links"] = [{"label": "复测", "url": "https://example.org/v3-retest"}]
        followup["categories"]["models"][0]["lead"] = "第三方复测显示降本仅 22%，低于官方 38% 宣称。"
        followup["categories"]["models"][0]["delta"] = "降本仅 22%"
        followup["quick_signals"] = []
        followup_events = history.validate(followup, "daily", events)
        self.assertEqual(len(followup_events), 1)

        card = app.cards.build_daily_card(payload)
        self.assertEqual(card["schema"], "2.0")
        elements = card["body"]["elements"]

        # 1. Doc URL button right below overview
        doc_btns = [e for e in elements if e.get("element_id") == "btn_open_doc"]
        self.assertEqual(len(doc_btns), 1)
        self.assertEqual(doc_btns[0]["text"]["content"], "📖 打开完整深度版（含交互词条）↗")

        # 2. Mobile-safe VChart horizontal bar chart
        charts = [e for e in elements if e.get("tag") == "chart"]
        self.assertEqual(len(charts), 1)
        chart_elem = charts[0]
        self.assertEqual(chart_elem["aspect_ratio"], "16:9")
        self.assertEqual(chart_elem["chart_spec"]["type"], "bar")
        self.assertEqual(chart_elem["chart_spec"]["direction"], "horizontal")
        chart_dump = json.dumps(chart_elem, ensure_ascii=False).lower()
        for forbidden in ("texture", "conical", "wordcloud", "<svg"):
            self.assertNotIn(forbidden, chart_dump)

        # 3. v3 cohesive narrative panel + first-occurrence glossary auto-link
        story_panel = [e for e in elements if e.get("element_id") == "panel_item_1"][0]
        header_md = story_panel["header"]["title"]["content"]
        body_md = story_panel["elements"][0]["content"]
        combined = header_md + "\n" + body_md

        # HBM3E and 合成数据 linked once in lead; HBM linked once in story; repeated occurrences untouched
        self.assertEqual(combined.count("[HBM3E ↗](https://example.org/wiki/hbm3e)"), 1)
        self.assertEqual(combined.count("[合成数据 ↗](https://example.org/wiki/synthetic-data)"), 1)
        self.assertEqual(combined.count("[HBM ↗](https://en.wikipedia.org/wiki/High_Bandwidth_Memory)"), 1)
        # Existing link [MCP](...) must NOT be overwritten or double-linked
        self.assertIn("[MCP](https://modelcontextprotocol.io)", body_md)
        self.assertNotIn("mcp-alt", combined)
        # Word boundary: OpenAI must NOT be corrupted by `AI` term; header keeps only clean title
        self.assertEqual(header_md, "<text_tag color='purple'>01</text_tag> **头部实验室用合成数据把长文本训练成本压低38%**")
        self.assertNotIn("Open[AI", combined)
        # Quiet term hint at bottom of expanded panel
        self.assertIn("📚 词条速查：HBM3E · HBM · 合成数据（展开卡底百科看白话定义）", body_md)
        # Anti-fragmentation: no v2 micro-labels
        self.assertNotIn("**背景**", body_md)
        self.assertNotIn("**为什么看**", body_md)
        self.assertIn("**冷静判断**", body_md)

        # 4. Bottom collapsible glossary panel
        glossary_panels = [e for e in elements if e.get("element_id") == "panel_glossary"]
        self.assertEqual(len(glossary_panels), 1)
        gp = glossary_panels[0]
        self.assertFalse(gp["expanded"])
        self.assertIn("本期名词与实体百科", gp["header"]["title"]["content"])
        gp_body = gp["elements"][0]["content"]
        self.assertIn("High Bandwidth Memory", gp_body)
        self.assertIn("关联今日：本文训练成本居高不下的硬件瓶颈来源。", gp_body)

    def test_v3_compression_protects_story(self):
        payload = self._sample_v3_payload()
        sentinel_story = "核心叙事段落：这是绝不能在自动压缩中被截断或破坏的完整故事内容，保留全部前因后果与硬数据 38%。"
        cats = [k for k, _, _ in app.cards.FIXED_CATEGORIES]
        payload["categories"] = {k: [] for k in cats}
        for i in range(5):
            payload["categories"][cats[i]].append(
                {
                    "event": f"v3-story-{i}",
                    "title": f"深度故事{i}把端侧推理延迟压到一半",
                    "highlight": "延迟-50%",
                    "lead": f"故事{i}在消费级硬件上实现低延迟推理，公开完整复现脚本。",
                    "source": "GitHub",
                    "date": self.day,
                    "signal": "GH +2,400★",
                    "story": [sentinel_story + f"（篇目{i}）", "第二段补充实测对比与工程代价说明。" * 4],
                    "so_what": "这项改动直接改变了端侧推理成本结构，但在极端长上下文并发场景下的稳定性仍需更多真实业务复测。" * 4,
                    "terms": ["HBM", "合成数据"],
                    "links": [
                        {"label": f"扩展参考信源链接{j}", "url": f"https://example.org/v3/article-{i}/reference-source-detail-{j}"}
                        for j in range(18)
                    ],
                }
            )
        payload["quick_signals"] = [
            {
                "event": f"v3-q-{i}",
                "status": "已核原件",
                "subject": f"速览{i}",
                "text": "外围补充信号说明与价格调整详情，详见官方博客公告与区域节点变更说明。" * 3,
                "url": f"https://example.org/v3-q/{i}",
            }
            for i in range(14)
        ]
        for j in range(12):
            payload["glossary"].append(
                {
                    "term": f"术语词条{j}",
                    "full_name": f"Technical Term Full English Name Number {j}",
                    "one_liner": f"这是词条{j}的白话一句解释，用来帮助非专业读者迅速建立心智模型。",
                    "in_context": f"这是词条{j}和今天几篇深度主菜的具体关联说明，会在体积超限时优先被折叠压缩。" * 2,
                    "url": f"https://example.org/wiki/term-{j}",
                }
            )

        raw_card = app.cards._assemble_daily_card(payload)
        self.assertGreater(app.cards._card_size_bytes(raw_card), app.cards.MAX_CARD_BYTES)

        compressed_card = app.cards.build_daily_card(payload)
        self.assertLessEqual(app.cards._card_size_bytes(compressed_card), app.cards.MAX_CARD_BYTES)
        dump = json.dumps(compressed_card, ensure_ascii=False)
        for i in range(5):
            self.assertIn(f"{sentinel_story}（篇目{i}）", dump)

    def test_render_html_interactive_hovercard_bottom_sheet_and_xss(self):
        payload = self._sample_v3_payload()
        # Inject XSS attempts to verify strict escaping & URL sanitization
        payload["categories"]["models"][0]["story"].append(
            "安全测试：<script>alert(1)</script> 和 [恶意链接](javascript:alert(2)) 以及 `HBM3E` 行内代码。"
        )
        payload["glossary"].append(
            {
                "term": "XSS词条",
                "one_liner": "包含 </script><img src=x onerror=alert(1)> 的解释",
                "url": "javascript:alert(3)",
            }
        )

        html_doc = render_html.render_html(payload)
        size_bytes = len(html_doc.encode("utf-8"))
        self.assertLess(size_bytes, 45000)

        # Feishu <html5-block> meta tags
        self.assertIn('<meta name="use-iframe" content="true">', html_doc)
        self.assertIn('<meta name="html-box-height-mode" content="auto">', html_doc)

        # Zero external CDN
        self.assertNotIn("<script src=", html_doc)
        self.assertNotIn('<link rel="stylesheet" href="http', html_doc)

        # Longest-first term buttons, skipping existing <a> and <code>
        self.assertIn('class="term-ref" data-term="HBM3E"', html_doc)
        self.assertIn('class="term-ref" data-term="HBM"', html_doc)
        self.assertIn('class="term-ref" data-term="合成数据"', html_doc)
        self.assertIn("<code>HBM3E</code>", html_doc)
        self.assertIn('<a class="inline-link" href="https://modelcontextprotocol.io"', html_doc)

        # Interactive hovercard + mobile bottom sheet + theme toggle + filters + progress bar
        self.assertIn('id="hovercard"', html_doc)
        self.assertIn('id="bottom-sheet"', html_doc)
        self.assertIn('id="sheet-backdrop"', html_doc)
        self.assertIn('id="theme-toggle"', html_doc)
        self.assertIn('id="progress-bar"', html_doc)
        self.assertIn('id="glossary-data"', html_doc)

        # XSS neutralized
        self.assertNotIn("<script>alert(1)</script>", html_doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_doc)
        self.assertNotIn("javascript:alert", html_doc)
        self.assertNotIn("</script><img", html_doc)

        # write_html helper
        out_path = self.file.with_suffix(".html")
        written = render_html.write_html(payload, out_path)
        self.assertTrue(written.is_file())
        self.assertGreater(written.stat().st_size, 5000)

    def test_render_feishu_doc_dry_run_xml_and_scope_required(self):
        payload = self._sample_v3_payload()
        payload["categories"]["models"][0]["title"] = "A & B 对比：<10ms 延迟"
        html_file = self.file.with_name("brief.html")
        html_file.write_text("<html></html>", encoding="utf-8")

        dry = render_feishu_doc.create_feishu_doc(payload, html_path=html_file, dry_run=True)
        self.assertEqual(dry["status"], "dry_run")
        self.assertTrue(dry["has_html5_block"])
        xml_str = dry["xml"]
        self.assertIn("<title>", xml_str)
        self.assertIn("<callout ", xml_str)
        self.assertIn('<html5-block path="@./brief.html"/>', xml_str)
        self.assertIn("<h1>", xml_str)
        self.assertIn("<h2>", xml_str)
        self.assertIn("<table>", xml_str)
        self.assertIn("A &amp; B 对比：&lt;10ms 延迟", xml_str)
        # Must be strictly well-formed XML when wrapped in a root tag
        root_elem = ET.fromstring(f"<doc>{xml_str}</doc>")
        self.assertIsNotNone(root_elem.find("title"))
        self.assertIsNotNone(root_elem.find("table"))

        # Graceful app_scope_not_applied handling
        scope_stdout = json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "app_scope_not_applied",
                    "message": "missing scopes: docx:document, docx:document:create. Apply at https://open.feishu.cn/app/cli_xxx/auth",
                },
            },
            ensure_ascii=False,
        )
        fake_proc = subprocess.CompletedProcess(
            args=["lark-cli"], returncode=1, stdout=scope_stdout, stderr=""
        )
        with patch.object(render_feishu_doc, "_run_lark_docs_create", return_value=fake_proc):
            res = render_feishu_doc.create_feishu_doc(payload, html_path=html_file, dry_run=False)
        self.assertEqual(res["status"], "scope_required")
        self.assertIn("docx:document", res["missing_scopes"])
        self.assertIn("docx:document:create", res["missing_scopes"])
        self.assertIn("https://open.feishu.cn/app/cli_xxx/auth", res["apply_url"])

    def test_send_daily_card_render_html_attach_and_skip_history(self):
        v3_payload = self._sample_v3_payload()
        self.file.write_text(json.dumps(v3_payload, ensure_ascii=False), encoding="utf-8")
        html_out = self.file.with_name("preview.html")
        key = app.EDITIONS["daily"][1] + "-" + self.day.replace("-", "")

        # 1. Dry-run with --render-html
        with self.db:
            dry_res = app.execute(
                self.db,
                Namespace(
                    mode="daily", history=None, check=None, quiet=None,
                    input=self.file, dry_run=True, idempotency_key=None,
                    render_html=str(html_out), attach_html=False, skip_history=False,
                ),
            )
        self.assertTrue(dry_res["dry_run"])
        self.assertTrue(html_out.is_file())
        self.assertEqual(dry_res["html_path"], str(html_out))
        self.assertGreater(dry_res["html_bytes"], 5000)

        # 2. Real send with --attach-html auto-archives HTML and calls send_file_attachment
        attach_mock = self.mock(
            feishu,
            "send_file_attachment",
            return_value={"status": "sent", "ok": True, "file": "preview.html"},
        )
        with self.db:
            sent_res = app.execute(
                self.db,
                Namespace(
                    mode="daily", history=None, check=None, quiet=None,
                    input=self.file, dry_run=False, idempotency_key=key,
                    render_html=str(html_out), attach_html=True, skip_history=False,
                ),
            )
        self.assertTrue(sent_res["archived"])
        self.assertTrue(sent_res["html_attached"])
        archived_html = feishu.BRIEF_ARCHIVE_DIR / f"{self.day}_daily.html"
        self.assertTrue(archived_html.is_file())
        attach_mock.assert_called_once()

        # 3. Sample send with --skip-history does not fail on duplicate history or overwrite runs
        sample_payload = self._sample_v3_payload()
        sample_payload["title"] = f"AI 与创业早读（样刊）｜{self.day}"
        self.file.write_text(json.dumps(sample_payload, ensure_ascii=False), encoding="utf-8")
        with self.db:
            sample_res = app.execute(
                self.db,
                Namespace(
                    mode="daily", history=None, check=None, quiet=None,
                    input=self.file, dry_run=False, idempotency_key=None,
                    render_html=None, attach_html=True, skip_history=True,
                ),
            )
        self.assertFalse(sample_res["archived"])
        self.assertTrue(sample_res["skipped_history"])
        self.assertTrue(sample_res["html_attached"])
        self.assertEqual(attach_mock.call_count, 2)

    def test_glossary_commonsense_self_subject_and_cross_day_dedup(self):
        # 1. Commonsense blacklist (case-insensitive)
        for term in ("Anthropic", "openai", "美联储", "词元", "Token", "LLM", "IPO", "SEC", "纳斯达克"):
            self.assertTrue(glossary.is_commonsense(term), f"Expected commonsense: {term}")
        for term in ("HBM3E", "全双工", "LibTV", "Rattle", "SOFR", "合成数据"):
            self.assertFalse(glossary.is_commonsense(term), f"Unexpected commonsense: {term}")

        # 2. Headline self-subject + commonsense filtering on 2026-12-19 style payload
        day1_payload = {
            "date": "2026-12-19",
            "categories": {
                "models": [
                    {
                        "event": "google-gemini-helium",
                        "title": "谷歌新模型同分少用逾四成词元",
                        "lead": "谷歌称，Gemini Helium 用默认设置就追平前代最高综合分。",
                        "links": [{"label": "Google", "url": "https://blog.google/gemini-helium"}],
                    }
                ],
                "products": [
                    {
                        "event": "openai-gpt-live-1.2",
                        "title": "ChatGPT 能边说边看实时画面",
                        "lead": "OpenAI 推出 GPT-Live-1.2，支持视频全双工实时交互。",
                        "links": [{"label": "OpenAI", "url": "https://openai.com/gpt-live-1-2"}],
                    },
                    {
                        "event": "libtv-seedance-2.6",
                        "title": "三款视频模型拍出三种失神",
                        "lead": "Seedance 2.6 上线 LibTV，同题试拍表现亮眼。",
                        "links": [{"label": "爱范儿", "url": "https://www.ifanr.com/1702652"}],
                    },
                ],
            },
            "glossary": [
                {"term": "Gemini Helium", "full_name": "Google Gemini Helium", "one_liner": "谷歌面向大批量任务的模型。", "url": "https://blog.google/gemini-helium"},
                {"term": "词元", "full_name": "Token", "one_liner": "模型读写文字的计量单位。"},
                {"term": "Anthropic", "full_name": "Anthropic", "one_liner": "人工智能公司。"},
                {"term": "GPT-Live-1.2", "full_name": "OpenAI GPT-Live-1.2", "one_liner": "能同时处理声音和视频的对话模型。", "url": "https://openai.com/gpt-live-1-2"},
                {"term": "Seedance 2.6", "full_name": "字节跳动 Seedance 2.6", "one_liner": "视频生成模型。", "url": "https://www.ifanr.com/1702652"},
                {"term": "全双工", "full_name": "Full duplex", "one_liner": "通信双方可同时收发信息的工作方式。"},
                {"term": "LibTV", "full_name": "LibTV", "one_liner": "可在同一画布切换视频模型的创作平台。"},
            ],
        }
        self.assertTrue(glossary.is_headline_self_subject("Gemini Helium", day1_payload))
        self.assertTrue(glossary.is_headline_self_subject("GPT-Live-1.2", day1_payload))
        self.assertTrue(glossary.is_headline_self_subject("Seedance 2.6", day1_payload))
        self.assertFalse(glossary.is_headline_self_subject("全双工", day1_payload))
        self.assertFalse(glossary.is_headline_self_subject("LibTV", day1_payload))

        kept, dropped = glossary.filter_glossary(self.db, day1_payload, channel="tech")
        kept_names = [e["term"] for e in kept]
        dropped_map = {d["term"]: d["reason"] for d in dropped}
        self.assertEqual(kept_names, ["全双工", "LibTV"])
        self.assertEqual(dropped_map["词元"], "commonsense")
        self.assertEqual(dropped_map["Anthropic"], "commonsense")
        self.assertEqual(dropped_map["Gemini Helium"], "self_subject")
        self.assertEqual(dropped_map["GPT-Live-1.2"], "self_subject")
        self.assertEqual(dropped_map["Seedance 2.6"], "self_subject")

        # 3. Record on Day 1 -> Day 2 must NOT re-explain `全双工` or `LibTV`
        recorded = glossary.record_glossary(self.db, kept, day="2026-12-19", channel="tech")
        self.assertEqual(recorded, 2)
        seen = glossary.seen_terms(self.db)
        self.assertEqual({s["term"] for s in seen}, {"全双工", "LibTV"})

        day2_payload = {
            "date": "2026-12-20",
            "categories": {},
            "glossary": [
                {"term": "全双工", "one_liner": "双方同时收发。"},
                {"term": "SOFR", "full_name": "Secured Overnight Financing Rate", "one_liner": "美元隔夜担保融资利率。"},
            ],
        }
        kept2, dropped2 = glossary.filter_glossary(self.db, day2_payload, channel="tech")
        self.assertEqual([e["term"] for e in kept2], ["SOFR"])
        self.assertEqual(dropped2, [{"term": "全双工", "reason": "seen_before"}])

        # ignore_seen=True keeps previously-seen non-commonsense terms
        kept_ignore, _ = glossary.filter_glossary(self.db, day2_payload, channel="tech", ignore_seen=True)
        self.assertEqual([e["term"] for e in kept_ignore], ["全双工", "SOFR"])

    def test_history_lint_payload_dangling_subjects_and_vague_overview(self):
        bad_payload = {
            "date": self.day,
            "overview": [
                {"tag": "成本", "color": "blue", "text": "写代码要算总账"},
                {"tag": "视频", "color": "purple", "text": "模型表现分化"},
            ],
            "categories": {
                "products": [
                    {
                        "event": "bad-lead",
                        "title": "某报告称用户增长",
                        "lead": "报告显示，今年端侧推理活跃度增长四成。",
                        "links": [{"label": "原文", "url": "https://example.org/bad-lead"}],
                    }
                ]
            },
            "quick_signals": [
                {
                    "event": "china-minigames-revenue-2026",
                    "subject": "小游戏收入",
                    "text": "年会报告称国内小程序游戏收入增长34.51%，内购占约68%。",
                    "url": "https://example.org/minigames",
                },
                {
                    "event": "abc-china-internet-fund",
                    "subject": "基金出资",
                    "text": "农行董事会通过50亿元出资计划，含置换子公司已缴的14.5亿元。",
                    "url": "https://example.org/abc-fund",
                },
            ],
        }
        warnings = history.lint_payload(bad_payload)
        joined = "\n".join(warnings)
        self.assertIn("年会报告", joined)
        self.assertIn("报告显示", joined)
        self.assertIn("基金出资", joined)
        self.assertIn("成本", joined)
        self.assertIn("视频", joined)

        good_payload = {
            "date": self.day,
            "editor_note": "今天算力账单与端侧多模态交互各出一条值得复测的硬数据。",
            "categories": {
                "products": [
                    {
                        "event": "good-lead",
                        "title": "中国音数协报告披露小游戏增速",
                        "lead": "中国音数协游戏工委年度报告显示，国内端侧推理活跃度增长四成。",
                        "links": [{"label": "原文", "url": "https://example.org/good-lead"}],
                    }
                ]
            },
            "quick_signals": [
                {
                    "event": "china-minigames-revenue-2026",
                    "subject": "小游戏收入",
                    "text": "中国游戏产业年会报告称，2026年国内小程序游戏收入增长34.51%，内购占比约68%。",
                    "url": "https://example.org/minigames",
                },
                {
                    "event": "abc-china-internet-fund",
                    "subject": "基金出资",
                    "text": "农业银行董事会通过向中国互联网投资基金出资50亿元的计划，含置换子公司已缴的14.5亿元。",
                    "url": "https://example.org/abc-fund",
                },
            ],
        }
        self.assertEqual(history.lint_payload(good_payload), [])

    def _sample_channel_payloads(self) -> tuple[dict, dict, dict]:
        tech = {
            "date": self.day,
            "channel": "tech",
            "editor_note": "推理账单与端侧代码验证同步收紧，核心看真实返工后的净成本。",
            "chart_data": {
                "title": "科技频道信号分布",
                "items": [{"label": "模型与前沿", "value": 1}, {"label": "GitHub 与开源", "value": 1}],
            },
            "categories": {
                "models": [
                    {
                        "event": "tech-model-kv",
                        "title": "实验室发布低显存 KV 缓存压缩方案",
                        "highlight": "显存-45%",
                        "lead": "研究团队公布新注意力压缩算法，在 128K 上下文下把 KV 缓存占用压低 45%。",
                        "source": "arXiv",
                        "date": self.day,
                        "signal": "HN 420赞/180评",
                        "story": "团队针对长上下文并发推理中的显存墙给出新的 KV 缓存分层淘汰机制。\n\n在 70B 参数模型实测中，吞吐提升 1.6 倍且长文档检索准确率下降不足 0.4%。",
                        "so_what": "对高并发长文本产品，省下的显存可直接折算为单卡并发上限翻倍。",
                        "terms": ["KV 缓存", "Anthropic"],
                        "links": [{"label": "arXiv 原文", "url": "https://example.org/tech-kv"}],
                    }
                ],
                "opensource": [
                    {
                        "event": "tech-oss-rattle",
                        "title": "Rattle 公开形式化越界证明示例",
                        "highlight": "GH +1.8k★",
                        "lead": "研究团队在 GitHub 公开 Rattle 语言示例，调用方须先证明索引不越界。",
                        "source": "GitHub",
                        "date": self.day,
                        "signal": "GH 日榜 +1,800★",
                        "story": "Rattle 把函数前置条件纳入编译期证明，免去高频循环里的运行时边界检查。",
                        "so_what": "证明工具能否融入现有 CI 流水线仍决定工程落地门槛。",
                        "terms": ["Rattle"],
                        "links": [{"label": "GitHub 仓库", "url": "https://example.org/tech-rattle"}],
                    }
                ],
            },
            "quick_signals": [
                {
                    "event": "tech-q1",
                    "status": "已核原件",
                    "subject": "小游戏收入",
                    "text": "中国游戏产业年会报告称，国内小程序游戏年收入增长34.51%，内购占比约68%。",
                    "url": "https://example.org/tech-q1",
                }
            ],
            "glossary": [
                {"term": "KV 缓存", "full_name": "Key-Value Cache", "one_liner": "大模型推理时缓存历史词元注意力中间结果以加速生成的技术。"},
                {"term": "Rattle", "full_name": "Rattle Language", "one_liner": "支持在代码旁附带机器可核验正确性证明的实验性编程语言。"},
                {"term": "Anthropic", "full_name": "Anthropic", "one_liner": "常识公司名，应被自动过滤。"},
            ],
            "coverage_note": "科技频道信源正常",
        }
        finance = {
            "date": self.day,
            "channel": "finance",
            "editor_note": "美债期限利差与亚洲信用债发行回暖，资金重新定价明年降息节奏。",
            "chart_data": {
                "title": "金融频道关注度",
                "items": [{"label": "宏观与央行", "value": 1}, {"label": "市场与资产", "value": 1}],
            },
            "categories": {
                "macro": [
                    {
                        "event": "fin-macro-sofr",
                        "title": "纽约联储隔夜回购工具使用量回落至低位",
                        "highlight": "流动性信号",
                        "lead": "纽约联储公布隔夜逆回购余额降至阶段低点，SOFR 隔夜利率小幅上行 6 个基点。",
                        "source": "FT",
                        "date": self.day,
                        "signal": "宏观头条",
                        "story": "随着财政部短期国库券净发行增加，货币市场基金把资金从隔夜逆回购转向国库券，推动 SOFR 紧贴政策利率走廊上沿运行。",
                        "so_what": "季末结算叠加缴税窗口时，回购市场流动性缓冲变薄，短端波动率更易放大。",
                        "terms": ["SOFR"],
                        "links": [{"label": "FT 原文", "url": "https://example.org/fin-sofr"}],
                    }
                ],
                "markets": [
                    {
                        "event": "fin-markets-jgb",
                        "title": "日本十年期国债收益率创年内新高",
                        "highlight": "+9bp",
                        "lead": "东京债市十年期国债收益率升至 1.18%，日元套息交易仓位出现阶段性回补。",
                        "source": "Bloomberg",
                        "date": self.day,
                        "signal": "债市异动",
                        "story": "春斗薪资前瞻强于预期，交易员上调日本央行明年一季度加息概率，长期限国债承压。",
                        "so_what": "日元套息平仓往往先冲击高估值科技股与新兴市场汇率。",
                        "terms": ["套息交易"],
                        "links": [{"label": "Bloomberg", "url": "https://example.org/fin-jgb"}],
                    }
                ],
            },
            "quick_signals": [
                {
                    "event": "fin-q1",
                    "status": "已核原件",
                    "subject": "银行出资",
                    "text": "农业银行董事会通过向中国互联网投资基金出资50亿元的计划。",
                    "url": "https://example.org/fin-q1",
                }
            ],
            "glossary": [
                {"term": "SOFR", "full_name": "Secured Overnight Financing Rate", "one_liner": "以美国国债为抵押的隔夜回购基准利率，已全面取代美元 LIBOR。"},
                {"term": "套息交易", "full_name": "Carry Trade", "one_liner": "借入低息货币并投资高息资产以赚取利差的跨币种策略。"},
                {"term": "美联储", "full_name": "Federal Reserve", "one_liner": "常识机构，应被自动过滤。"},
            ],
            "coverage_note": "金融频道信源正常",
        }
        geopolitics = {
            "date": self.day,
            "channel": "geopolitics",
            "editor_note": "关键矿产出口管制与红海航运保费走势成为欧美亚三方博弈焦点。",
            "categories": {
                "diplomacy": [
                    {
                        "event": "geo-dip-summit",
                        "title": "东盟与海合会签署能源与航运合作框架",
                        "highlight": "多边框架",
                        "lead": "东盟十国与海湾合作委员会达成液化天然气长协与海上通道信息共享机制。",
                        "source": "Reuters",
                        "date": self.day,
                        "signal": "外交重点",
                        "story": "新框架覆盖港口数字化通关与危机航线互助，旨在降低单一能源通道中断风险。",
                        "so_what": "中等强国跨区域能源互保正在成为绕开大国双边摩擦的新常态。",
                        "terms": ["海合会"],
                        "links": [{"label": "Reuters", "url": "https://example.org/geo-gcc"}],
                    }
                ],
                "trade_tech": [
                    {
                        "event": "geo-trade-cbam",
                        "title": "欧洲议会就碳边境调节机制扩围开启技术磋商",
                        "highlight": "CBAM 扩围",
                        "lead": "欧盟委员会提交工作文件，评估将下游化工与部分精密制造纳入 CBAM 核算清单。",
                        "source": "Politico Europe",
                        "date": self.day,
                        "signal": "贸易政策",
                        "story": "草案拟在过渡期后要求出口商披露上游电力隐含碳排放，亚洲机电出口企业合规成本将抬升。",
                        "so_what": "绿电溯源认证正在从环保议题变成硬性关税门槛。",
                        "terms": ["CBAM"],
                        "links": [{"label": "Politico", "url": "https://example.org/geo-cbam"}],
                    }
                ],
            },
            "glossary": [
                {"term": "海合会", "full_name": "海湾阿拉伯国家合作委员会（GCC）", "one_liner": "由沙特、阿联酋、卡塔尔等六个海湾产油国组成的区域政治经济组织。"},
                {"term": "CBAM", "full_name": "Carbon Border Adjustment Mechanism（碳边境调节机制）", "one_liner": "欧盟对进口高碳产品按隐含碳排放征收差价费用的贸易机制。"},
            ],
            "coverage_note": "地缘频道信源正常",
        }
        return tech, finance, geopolitics

    def test_cards_finance_geopolitics_channels_tagless_and_glossary_filter(self):
        tech, finance, geopolitics = self._sample_channel_payloads()

        # 1. Finance card: orange header + finance categories + commonsense 美联储 filtered out
        fin_card = app.cards.build_daily_card(finance, channel="finance")
        self.assertEqual(fin_card["header"]["template"], "orange")
        self.assertIn("经济金融与投资早读", fin_card["header"]["title"]["content"])
        fin_dump = json.dumps(fin_card, ensure_ascii=False)
        self.assertIn("🏛️ 宏观与央行 · 1", fin_dump)
        self.assertIn("📈 市场与资产 · 1", fin_dump)
        self.assertIn("SOFR", fin_dump)
        self.assertNotIn("常识机构，应被自动过滤", fin_dump)
        # editor_note rendered cleanly without abstract <text_tag>
        first_elem = fin_card["body"]["elements"][0]
        self.assertEqual(first_elem["tag"], "markdown")
        self.assertIn("美债期限利差", first_elem["content"])
        self.assertNotIn("<text_tag", first_elem["content"])

        # 2. Geopolitics card: indigo header + geopolitics categories
        geo_card = app.cards.build_daily_card(geopolitics, channel="geopolitics")
        self.assertEqual(geo_card["header"]["template"], "indigo")
        self.assertIn("国际政治与地缘早读", geo_card["header"]["title"]["content"])
        geo_dump = json.dumps(geo_card, ensure_ascii=False)
        self.assertIn("🌐 大国与外交 · 1", geo_dump)
        self.assertIn("⚓ 贸易与科技制裁 · 1", geo_dump)
        self.assertIn("CBAM", geo_dump)

        # 3. Tagless card without overview or editor_note: starts cleanly with category header (no leading hr!)
        minimal_geo = json.loads(json.dumps(geopolitics))
        minimal_geo.pop("editor_note", None)
        minimal_card = app.cards.build_daily_card(minimal_geo, channel="geopolitics")
        self.assertNotEqual(minimal_card["body"]["elements"][0]["tag"], "hr")
        self.assertIn("🌐 大国与外交 · 1", minimal_card["body"]["elements"][0]["content"])

        # 4. Tech card filters commonsense Anthropic from both glossary drawer AND item terms hint
        tech_card = app.cards.build_daily_card(tech, channel="tech")
        tech_dump = json.dumps(tech_card, ensure_ascii=False)
        self.assertIn("KV 缓存", tech_dump)
        self.assertNotIn("常识公司名，应被自动过滤", tech_dump)
        self.assertNotIn("KV 缓存 · Anthropic", tech_dump)

    def _assert_inline_js_valid(self, html_doc: str) -> None:
        scripts = [
            m
            for m in app.cards.re.findall(r"<script(?![^>]*type=)[^>]*>(.*?)</script>", html_doc, flags=app.cards.re.S)
            if m.strip()
        ]
        self.assertGreaterEqual(len(scripts), 1)
        js_path = self.file.with_name("check_script.js")
        js_path.write_text("\n".join(scripts), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"node --check failed:\n{proc.stderr}")

    def test_render_html_three_channel_bundle_isolation_and_node_js_check(self):
        tech, finance, geopolitics = self._sample_channel_payloads()
        # Inject XSS in finance story to verify strict escaping in bundle mode
        finance["categories"]["macro"][0]["story"] += "\n\n<script>alert('xss')</script>"

        # Single-channel JS syntax check
        single_html = render_html.render_html(tech)
        self._assert_inline_js_valid(single_html)

        # Unified 3-channel bundle HTML
        bundle_html = render_html.render_bundle_html([geopolitics, finance, tech])
        self._assert_inline_js_valid(bundle_html)

        # Required meta tags & zero external CDN
        self.assertIn('<meta name="use-iframe" content="true">', bundle_html)
        self.assertIn('<meta name="html-box-height-mode" content="auto">', bundle_html)
        self.assertNotIn("<script src=", bundle_html)
        self.assertNotIn('<link rel="stylesheet" href="http', bundle_html)

        # Sticky Channel Switcher tabs in canonical order with deep-read count badges
        tech_tab_pos = bundle_html.index('id="tab-tech"')
        fin_tab_pos = bundle_html.index('id="tab-finance"')
        geo_tab_pos = bundle_html.index('id="tab-geopolitics"')
        self.assertLess(tech_tab_pos, fin_tab_pos)
        self.assertLess(fin_tab_pos, geo_tab_pos)
        self.assertIn("🤖 AI 与科技创业", bundle_html)
        self.assertIn("📈 经济金融投资", bundle_html)
        self.assertIn("🌍 国际政治", bundle_html)
        self.assertIn('<span class="ch-count">2</span>', bundle_html)

        # Strict channel panel isolation
        p_tech_start = bundle_html.index('id="panel-tech"')
        p_fin_start = bundle_html.index('id="panel-finance"')
        p_geo_start = bundle_html.index('id="panel-geopolitics"')
        p_end = bundle_html.index('id="hovercard"')

        tech_slice = bundle_html[p_tech_start:p_fin_start]
        fin_slice = bundle_html[p_fin_start:p_geo_start]
        geo_slice = bundle_html[p_geo_start:p_end]

        self.assertIn("KV 缓存", tech_slice)
        self.assertNotIn("SOFR", tech_slice)
        self.assertNotIn("CBAM", tech_slice)

        self.assertIn("SOFR", fin_slice)
        self.assertNotIn("KV 缓存", fin_slice)
        self.assertNotIn("CBAM", fin_slice)

        self.assertIn("CBAM", geo_slice)
        self.assertNotIn("KV 缓存", geo_slice)
        self.assertNotIn("SOFR", geo_slice)

        # Per-channel glossary buckets + commonsense stripped
        g_match = app.cards.re.search(
            r'<script id="glossary-data" type="application/json">(.*?)</script>',
            bundle_html,
            flags=app.cards.re.S,
        )
        self.assertIsNotNone(g_match)
        g_json = json.loads(g_match.group(1))
        self.assertIn("__by_channel__", g_json)
        self.assertIn("KV 缓存", g_json["__by_channel__"]["tech"])
        self.assertNotIn("Anthropic", g_json["__by_channel__"]["tech"])
        self.assertIn("SOFR", g_json["__by_channel__"]["finance"])
        self.assertNotIn("美联储", g_json["__by_channel__"]["finance"])
        self.assertIn("CBAM", g_json["__by_channel__"]["geopolitics"])

        # Hovercard + Bottom Sheet + XSS neutralized
        self.assertIn('id="hovercard"', bundle_html)
        self.assertIn('id="bottom-sheet"', bundle_html)
        self.assertNotIn("<script>alert('xss')</script>", bundle_html)
        self.assertIn("&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", bundle_html)

    def test_send_daily_card_multichannel_glossary_persistence_and_bundle_html(self):
        tech, finance, geopolitics = self._sample_channel_payloads()
        tech_path = self.file.with_name("tech.json")
        fin_path = self.file.with_name("finance.json")
        geo_path = self.file.with_name("geopolitics.json")
        tech_path.write_text(json.dumps(tech, ensure_ascii=False), encoding="utf-8")
        fin_path.write_text(json.dumps(finance, ensure_ascii=False), encoding="utf-8")
        geo_path.write_text(json.dumps(geopolitics, ensure_ascii=False), encoding="utf-8")

        # 1. Cross-channel category mismatch must raise ValueError
        with self.assertRaises(ValueError):
            app.prepare(self.db, json.loads(json.dumps(tech)), "finance")

        # 2. Send all 3 independent channels on the same day
        for mode, path in (("daily", tech_path), ("finance", fin_path), ("geopolitics", geo_path)):
            key = app.EDITIONS[mode][1] + "-" + self.day.replace("-", "")
            with self.db:
                res = app.execute(
                    self.db,
                    Namespace(
                        mode=mode, history=None, check=None, quiet=None,
                        input=str(path), bundle_html=None, dry_run=False,
                        idempotency_key=key, render_html=None, attach_html=False,
                        skip_history=False, keep_seen_glossary=False,
                    ),
                )
            self.assertTrue(res["archived"])
            self.assertEqual(res["glossary_recorded"], 2)

        # Glossary DB now has all 6 valid non-commonsense terms across 3 channels
        seen = glossary.seen_terms(self.db)
        self.assertEqual({s["term"] for s in seen}, {"KV 缓存", "Rattle", "SOFR", "套息交易", "海合会", "CBAM"})

        # 3. Next day dry-run on finance automatically strips already-seen SOFR unless keep_seen_glossary=True
        tomorrow = (app.date.fromisoformat(self.day) + timedelta(days=1)).isoformat()
        fin_day2 = json.loads(json.dumps(finance))
        fin_day2["date"] = tomorrow
        fin_day2["categories"]["macro"][0]["event"] = "fin-macro-sofr-day2"
        fin_day2["categories"]["macro"][0]["lead"] = "纽约联储周度流动性简报显示，SOFR 次日维持在利率走廊上沿附近。"
        fin_day2["categories"]["macro"][0]["links"] = [{"label": "FT", "url": "https://example.org/fin-sofr-day2"}]
        fin_day2["categories"]["markets"] = []
        fin_day2["quick_signals"] = []
        fin_day2_path = self.file.with_name("fin_day2.json")
        fin_day2_path.write_text(json.dumps(fin_day2, ensure_ascii=False), encoding="utf-8")

        with self.db:
            dry_filtered = app.execute(
                self.db,
                Namespace(
                    mode="finance", history=None, check=None, quiet=None,
                    input=str(fin_day2_path), bundle_html=None, dry_run=True,
                    idempotency_key=None, render_html=None, attach_html=False,
                    skip_history=False, keep_seen_glossary=False,
                ),
            )
            dry_kept = app.execute(
                self.db,
                Namespace(
                    mode="finance", history=None, check=None, quiet=None,
                    input=str(fin_day2_path), bundle_html=None, dry_run=True,
                    idempotency_key=None, render_html=None, attach_html=False,
                    skip_history=False, keep_seen_glossary=True,
                ),
            )
        self.assertEqual(dry_filtered["glossary_kept"], 0)
        self.assertEqual(dry_kept["glossary_kept"], 2)
        self.assertEqual(dry_filtered["lint_warnings"], [])

        # 4. --bundle-html merges all 3 channel JSONs, archives HTML, and attaches to Feishu
        attach_mock = self.mock(
            feishu,
            "send_file_attachment",
            return_value={"status": "sent", "ok": True, "file": f"daily-{self.day}.html"},
        )
        bundle_out = self.file.with_name(f"daily-{self.day}.html")
        with self.db:
            bundle_res = app.execute(
                self.db,
                Namespace(
                    mode="daily", history=None, check=None, quiet=None,
                    input=None, bundle_html=[str(tech_path), str(fin_path), str(geo_path)],
                    dry_run=False, idempotency_key=f"daily-bundle-{self.day.replace('-', '')}",
                    render_html=str(bundle_out), attach_html=True,
                    skip_history=False, keep_seen_glossary=False,
                ),
            )
        self.assertTrue(bundle_res["ok"])
        self.assertTrue(bundle_res["bundle"])
        self.assertEqual(bundle_res["channels"], ["tech", "finance", "geopolitics"])
        self.assertTrue(bundle_res["html_attached"])
        self.assertTrue(bundle_out.is_file())
        self._assert_inline_js_valid(bundle_out.read_text(encoding="utf-8"))
        attach_mock.assert_called_once()

    def test_metrics_moved_to_expanded_body_and_single_card_switcher(self):
        tech = {
            "date": self.day,
            "channel": "tech",
            "categories": {
                "opensource": [
                    {
                        "event": "gh-demo-clean-header",
                        "title": "OpenAI 开源 Codex 插件库",
                        "highlight": "GH +1,136★",
                        "lead": "官方开源 Codex 插件范例库。",
                        "source": "GitHub Trending",
                        "date": self.day,
                        "signal": "GH 日榜 +1,136★ · 总星 12.0k",
                        "story": "详细正文介绍插件目录规范与模板。",
                        "so_what": "推动代理生态插件化。",
                        "links": [{"label": "GitHub", "url": "https://github.com/openai/plugins"}],
                    }
                ]
            },
        }
        fin = {
            "date": self.day,
            "channel": "finance",
            "categories": {
                "macro": [
                    {
                        "event": "fin-sw-1",
                        "title": "美联储维持利率不变",
                        "lead": "美联储按兵不动并释放观望信号。",
                        "source": "WSJ",
                        "date": self.day,
                        "story": "完整宏观叙事。",
                        "so_what": "利率预期重定价。",
                        "links": [{"label": "WSJ", "url": "https://wsj.com/1"}],
                    }
                ]
            },
        }
        geo = {
            "date": self.day,
            "channel": "geopolitics",
            "categories": {
                "diplomacy": [
                    {
                        "event": "geo-sw-1",
                        "title": "欧美开启关税磋商",
                        "lead": "双方就关键矿产与工业关税展开磋商。",
                        "source": "BBC",
                        "date": self.day,
                        "story": "完整外交叙事。",
                        "so_what": "供应链再平衡。",
                        "links": [{"label": "BBC", "url": "https://bbc.co.uk/1"}],
                    }
                ]
            },
        }
        bundle = {"tech": tech, "finance": fin, "geopolitics": geo}
        card = app.cards.build_switchable_card(bundle, active_channel="tech", bundle_id="test-b1")
        self.assertEqual(card["header"]["template"], "blue")
        # Top element must be 3-column callback switcher bar
        switcher = card["body"]["elements"][0]
        self.assertEqual(switcher["tag"], "column_set")
        self.assertEqual(len(switcher["columns"]), 3)
        btn0 = switcher["columns"][0]["elements"][0]
        btn1 = switcher["columns"][1]["elements"][0]
        self.assertEqual(btn0["type"], "primary")
        self.assertEqual(btn1["type"], "default")
        self.assertEqual(btn1["behaviors"][0]["type"], "callback")
        self.assertEqual(btn1["behaviors"][0]["value"]["channel"], "finance")
        # Collapsed header must be ONLY numbered badge + crisp title; source/date/stars live inside body
        panels = [el for el in card["body"]["elements"] if el.get("tag") == "collapsible_panel"]
        header_txt = panels[0]["header"]["title"]["content"]
        body_txt = panels[0]["elements"][0]["content"]
        self.assertEqual(header_txt, "<text_tag color='green'>01</text_tag> **OpenAI 开源 Codex 插件库**")
        self.assertNotIn("1,136", header_txt)
        self.assertNotIn("★", header_txt)
        self.assertNotIn("GitHub Trending", header_txt)
        self.assertIn(f"GitHub Trending · {self.day} · GH 日榜 +1,136★ · 总星 12.0k", body_txt)
        # Switching to finance & geopolitics produces orange & indigo cards under 29KB
        fin_card = app.cards.build_switchable_card(bundle, active_channel="finance", bundle_id="test-b1")
        geo_card = app.cards.build_switchable_card(bundle, active_channel="geopolitics", bundle_id="test-b1")
        self.assertEqual(fin_card["header"]["template"], "orange")
        self.assertEqual(geo_card["header"]["template"], "indigo")
        self.assertLessEqual(len(json.dumps(fin_card, ensure_ascii=False).encode("utf-8")), 29000)
        self.assertLessEqual(len(json.dumps(geo_card, ensure_ascii=False).encode("utf-8")), 29000)

    def test_weekly_dedup_isolated_from_daily(self):
        # 1. Record a major daily event on Friday
        friday = "2026-12-18"
        sunday = "2026-12-20"
        next_sunday = "2026-12-27"
        daily_payload = {
            "date": friday,
            "categories": {
                "models": [
                    {
                        "event": "google-gemini-helium",
                        "title": "谷歌发布 Gemini Helium",
                        "lead": "谷歌发布高效通用模型 Gemini Helium，词元减少逾四成。",
                        "url": "https://blog.google/gemini-helium",
                    }
                ]
            },
        }
        daily_events = history.validate(daily_payload, "daily", [])
        history.record(self.db, friday, "daily", "sent", daily_events)
        self.db.commit()

        # 2. Sunday weekly synthesis MUST be allowed to reference the same URL/story
        weekly_v2 = {
            "schema_version": 2,
            "mode": "weekly",
            "date": sunday,
            "period": {"start": "2026-12-14", "end": "2026-12-20"},
            "editor_note": "本周主流大模型集体转向低耗高效与实时交互。",
            "threads": [
                {
                    "id": "efficient-live-models-week",
                    "title": "头部大模型从堆参数转向降本与实时交互",
                    "lead": "Google、OpenAI 与开源阵营同周推进低词元推理与实时画面交互。",
                    "story": "过去七天，谷歌推出 Gemini Helium 并显著压缩默认模式下的输出词元，OpenAI 上线桌面与实时视觉交互工具，开源阵营也同步推出单卡可运行的轻量模型，推动交互体验和推理成本共同改善。",
                    "assessment": "产品竞争焦点从榜单峰值转向单位成本与交互延迟。",
                    "counterpoint": "多数提速和效率数据来自厂商自测，复杂任务里的真实稳定性和系统权限风险仍待第三方复测。",
                    "sources": [
                        {"label": "Google 官方", "url": "https://blog.google/gemini-helium"},
                        {"label": "OpenAI 官方", "url": "https://openai.com/index/meet-skydive/"},
                    ],
                }
            ],
            "discoveries": [
                {
                    "event": "magnitude-engine",
                    "name": "Magnitude",
                    "title": "跨设备分布式本地推理引擎",
                    "summary": "开源推理引擎把大模型分散部署在多台日常设备上。",
                    "story": "项目本周在 GitHub 周榜快速升温，支持多机协同推理。",
                    "so_what": "个人闲置算力拼装仍受局域网带宽制约，适合极客尝鲜。",
                    "url": "https://github.com/magnitudedev/magnitude",
                }
            ],
        }
        prev_for_weekly = history.recent(self.db, sunday, mode="weekly")
        self.assertEqual(prev_for_weekly, [])
        weekly_events = history.validate(weekly_v2, "weekly", prev_for_weekly)
        self.assertEqual(len(weekly_events), 2)
        history.record(self.db, sunday, "weekly", "sent", weekly_events)
        self.db.commit()

        # 3. Next Sunday's weekly MUST block repeating the exact same weekly thread/discovery without delta
        prev_next_week = history.recent(self.db, next_sunday, mode="weekly")
        self.assertEqual(len(prev_next_week), 2)
        with self.assertRaises(ValueError):
            history.validate(weekly_v2, "weekly", prev_next_week)

        # 4. Renaming thread ID while keeping the same primary URL MUST also be blocked
        renamed = json.loads(json.dumps(weekly_v2))
        renamed["threads"][0]["id"] = "renamed-thread-bypass"
        renamed["threads"][0]["lead"] = "换个摘要试图绕过往期主线去重。"
        renamed["discoveries"] = []
        with self.assertRaises(ValueError):
            history.validate(renamed, "weekly", prev_next_week)

        # 5. Thin thread missing story or assessment MUST fail validation
        thin = {
            "schema_version": 2,
            "mode": "weekly",
            "date": sunday,
            "threads": [
                {
                    "id": "thin-thread",
                    "title": "太薄的主线",
                    "lead": "只有一句话",
                    "sources": [{"label": "原件", "url": "https://example.org/thin"}],
                }
            ],
        }
        with self.assertRaises(ValueError):
            history.validate(thin, "weekly", [])

    def test_weekly_v2_card_clean_headers_glossary_and_compaction(self):
        payload = {
            "schema_version": 2,
            "mode": "weekly",
            "date": "2026-12-20",
            "period": {"start": "2026-12-14", "end": "2026-12-20"},
            "editor_note": "本周三条主线共同指向算力约束与开源信任重构。",
            "threads": [
                {
                    "id": "anthropic-trust-rift",
                    "title": "开源社区对闭源模型政策边界出现集体反弹",
                    "scope": "跨频道 · AI / 资本",
                    "timeframe": "12-16 至 12-20",
                    "signal": "HN 累计超 6000 赞 · 4 条高热帖共振",
                    "lead": "开发者推出排他许可证 MITNC 并质疑生物代码拒答边界。",
                    "story": "过去七天，围绕 Anthropic 宣布限制外部大模型预训练研究与 MITNC 排他许可证的争议在开发者社区持续发酵，开源协议中立性与模型安全边界成为多日讨论焦点。",
                    "assessment": "模型厂商的合规边界正开始直接影响开源生态采纳意愿。",
                    "counterpoint": "企业采购方仍更看重稳定性和合规承诺，短期收入未必同步下滑。",
                    "terms": ["MITNC"],
                    "sources": [
                        {"label": "MITNC 仓库", "url": "https://github.com/the-shop/mitnc"},
                        {"label": "HN 讨论", "url": "https://news.ycombinator.com/item?id=50968353"},
                    ],
                }
            ],
            "discoveries": [
                {
                    "event": "context-mode-plugin",
                    "name": "context-mode",
                    "title": "隔离编码代理工具输出的本地插件",
                    "source": "GitHub Trending",
                    "date": "2026-12-20",
                    "signal": "GitHub 周榜 #7 · 本周 +5,515★（总 43,138★）",
                    "summary": "在本地拦截工具长输出，防止编码代理上下文被日志撑爆。",
                    "story": "通过本地插件机制只向模型回传精简摘要，降低 token 消耗与注意力漂移。",
                    "so_what": "切中长会话编码痛点，但摘要失真时的调试体验仍需实测。",
                    "try_it": "在一次大型构建报错排查中对比开启前后的上下文占用。",
                    "url": "https://github.com/mksglu/context-mode",
                }
            ],
            "revisions": [
                {
                    "topic": "开源许可中立性",
                    "shift": "宽松许可不再默认对所有商业 AI 厂商保持中立",
                    "evidence": "MITNC-1.0 单周获 HN 2000+ 赞",
                }
            ],
            "watchlist": [
                {
                    "title": "纳斯达克100 成分股调整生效",
                    "detail": "观察指数资金流入对 AI 龙头估值与波动的短期影响。",
                }
            ],
            "glossary": [
                {
                    "term": "MITNC",
                    "full_name": "MIT + No Claude License",
                    "one_liner": "在 MIT 许可基础上单独排除特定厂商及其关联方的非 OSI 许可证。",
                    "url": "https://github.com/the-shop/mitnc",
                },
                {
                    "term": "Anthropic",
                    "one_liner": "知名 AI 公司（应被常识黑名单自动过滤）",
                },
            ],
            "coverage_note": "科技归档 5/7 天 · 金融 1/7 天 · 国际政治 1/7 天",
        }
        card, events = app.prepare(self.db, payload, "weekly")
        self.assertEqual(len(events), 2)
        self.assertEqual(card["header"]["title"]["content"], "每周趋势与判断｜12-14 至 12-20")
        self.assertLessEqual(len(json.dumps(card, ensure_ascii=False).encode("utf-8")), 29000)
        # Commonsense term Anthropic must be stripped, MITNC kept
        kept_terms = [g["term"] for g in payload.get("glossary") or []]
        self.assertEqual(kept_terms, ["MITNC"])

        panels = [el for el in card["body"]["elements"] if el.get("tag") == "collapsible_panel"]
        # 1 thread + 1 discovery + 1 glossary drawer = 3 panels
        self.assertEqual(len(panels), 3)
        thread_header = panels[0]["header"]["title"]["content"]
        disc_header = panels[1]["header"]["title"]["content"]
        disc_body = panels[1]["elements"][0]["content"]
        # Collapsed headers must be clean 1-line with NO stars/HN counts/repeated lead
        self.assertEqual(thread_header, "<text_tag color='indigo'>01</text_tag> **开源社区对闭源模型政策边界出现集体反弹**")
        self.assertEqual(disc_header, "<text_tag color='green'>01</text_tag> **context-mode：隔离编码代理工具输出的本地插件**")
        self.assertNotIn("★", disc_header)
        self.assertNotIn("GitHub", disc_header)
        self.assertIn("+5,515★", disc_body)
        # No legacy 8-box labels
        card_str = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("获客与收费", card_str)
        self.assertIn("下周看什么", card_str)
        self.assertIn("本周修正的判断", card_str)

    def test_collect_weekly_dossier_and_weekly_v2_html_render(self):
        import collect_weekly

        with tempfile.TemporaryDirectory() as tmpdir:
            bdir = Path(tmpdir) / "briefs"
            bdir.mkdir()
            (bdir / "2026-12-19_daily.json").write_text(
                json.dumps(
                    {
                        "date": "2026-12-19",
                        "payload": {
                            "date": "2026-12-19",
                            "categories": {
                                "models": [
                                    {
                                        "event": "gemini-helium",
                                        "title": "谷歌发布 Gemini Helium",
                                        "lead": "词元减少逾四成。",
                                        "source": "Google",
                                        "url": "https://blog.google/helium",
                                    }
                                ]
                            },
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (bdir / "2026-12-20_finance.json").write_text(
                json.dumps(
                    {
                        "date": "2026-12-20",
                        "payload": {
                            "date": "2026-12-20",
                            "channel": "finance",
                            "categories": {
                                "policy": [
                                    {
                                        "event": "broker-penalties",
                                        "title": "券商一周收到13张罚单",
                                        "lead": "6张涉及佣金返还问题。",
                                        "source": "财联社",
                                        "url": "https://cls.cn/1",
                                    }
                                ]
                            },
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (bdir / "2026-12-19_evening.json").write_text(
                json.dumps(
                    {
                        "date": "2026-12-19",
                        "payload": {
                            "date": "2026-12-19",
                            "categories": {
                                "models": [
                                    {
                                        "event": "gemini-helium",
                                        "title": "谷歌 Gemini Helium 补充实测",
                                        "lead": "第三方复测确认输出词元减少四成。",
                                        "so_what": "效率优势获独立复核。",
                                        "source": "独立实测",
                                        "url": "https://example.org/helium-review",
                                    }
                                ]
                            },
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            dossier = collect_weekly.build_weekly_dossier(
                app.date(2026, 12, 20),
                days=7,
                briefs_dir=bdir,
                history_db=history.DB,
                offline=True,
            )
            self.assertEqual(dossier["period"]["start"], "2026-12-14")
            self.assertEqual(dossier["period"]["end"], "2026-12-20")
            self.assertEqual(dossier["meta"]["counts"]["tech_events"], 1)
            self.assertEqual(dossier["meta"]["counts"]["finance_events"], 1)
            # Same-event evening update must be preserved under `updates` and URLs merged
            helium_item = dossier["daily_archive"]["tech"][0]
            self.assertEqual(len(helium_item["updates"]), 1)
            self.assertIn("https://example.org/helium-review", helium_item["urls"])
            self.assertEqual(dossier["meta"]["full_archive_days"]["tech"], ["2026-12-19"])

        weekly_payload = {
            "schema_version": 2,
            "mode": "weekly",
            "date": "2026-12-20",
            "period": {"start": "2026-12-14", "end": "2026-12-20"},
            "editor_note": "本周聚焦推理效率与本地代理工具。",
            "threads": [
                {
                    "id": "eff-thread",
                    "title": "推理降本成为主战场",
                    "lead": "多款低延迟模型同周落地。",
                    "story": "采用 HBM 供应吃紧背景下的推理优化路线。",
                    "assessment": "推理成本决定应用普及速度。",
                    "sources": [{"label": "原件", "url": "https://example.org/t1"}],
                }
            ],
            "discoveries": [
                {
                    "event": "disc-1",
                    "name": "Magnitude",
                    "title": "跨设备推理引擎",
                    "summary": "多设备协同运行开源模型。",
                    "story": "支持消费级机器组网推理。",
                    "so_what": "带宽仍是瓶颈。",
                    "url": "https://github.com/magnitudedev/magnitude",
                }
            ],
            "watchlist": [{"title": "下周财报", "detail": "关注芯片资本开支指引。"}],
            "glossary": [
                {
                    "term": "HBM",
                    "full_name": "High Bandwidth Memory",
                    "one_liner": "堆叠式高带宽显存，是大模型训练与推理的核心瓶颈器件。",
                }
            ],
        }
        html_out = render_html.render_html(weekly_payload, channel="tech", filter_glossary=True)
        self.assertIn("每周趋势与判断 · 12-14 至 12-20", html_out)
        self.assertIn("本周结构性主线 (1)", html_out)
        self.assertIn("本周高热新项目 (1)", html_out)
        self.assertIn("下周看什么 (1)", html_out)
        self.assertIn('data-term="HBM"', html_out)
        # Validate embedded JS syntax with node --check
        import re as _re
        scripts = _re.findall(r"<script>(.*?)</script>", html_out, flags=_re.S)
        self.assertTrue(scripts)
        res = subprocess.run(["node", "--check"], input=scripts[-1], text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
