# Feishu Card 2.0 JSON 样例

这个目录存放由 `pigeon_post/cards.py` 直接渲染出的真实飞书 Card 2.0 JSON。无需部署代码，复制任意文件内容即可在飞书官方[卡片搭建工具](https://open.feishu.cn/cardkit)里预览交互效果（折叠展开、频道主题色、术语百科与原件链接）。

| 文件 | 说明 | 体积（上限 29 KB） |
| :--- | :--- | :--- |
| `feishu-card-tech.json` | 科技与 AI 频道日报卡（蓝色顶栏，5 分类 + 速览 + 百科） | ~20 KB |
| `feishu-card-finance.json` | 经济金融频道日报卡（橙色顶栏，4 分类） | ~22 KB |
| `feishu-card-geopolitics.json` | 国际政治频道日报卡（靛蓝顶栏，4 分类） | ~22 KB |
| `feishu-card-switchable.json` | 单卡三频道切换版（顶部带 `card.action.trigger` 回调按钮） | ~23 KB |
| `feishu-card-weekly-v2.json` | 周日结构性趋势周报 v2（跨日主线 + 反例边界 + 下周观察） | ~26 KB |

本地重新生成这些样例：

```bash
python3 -m pigeon_post.cli demo ./output
```
