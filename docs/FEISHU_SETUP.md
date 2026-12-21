# 飞书开放平台与 lark-cli 接入指南

本指南帮助你在 5 分钟内将 `pigeon-post` 接入个人飞书机器人，支持 **Card 2.0 交互卡片**、**文件附件**、**飞书云文档** 以及 **无需公网 IP 的 WebSocket 双向网关**。

---

## 1. 创建飞书自建应用

1. 打开 [飞书开放平台](https://open.feishu.cn/app)（国际版 Lark 请打开 `open.larksuite.com`），点击 **创建企业自建应用**。
2. 在左侧菜单开启 **机器人** 能力。
3. 在 **权限管理** 中按需开通以下应用权限（Tenant Scope）：

| 功能 | 所需权限 | 是否必选 |
| :--- | :--- | :--- |
| 发送卡片 & 回读确认 & 发送 HTML 附件 | `im:message`, `im:message:send_as_bot`, `im:message.p2p_msg:readonly`, `im:chat:readonly`, `im:resource` | 必选 |
| 发布飞书云文档（DocxXML） | `docx:document`, `docx:document:create`, `drive:drive` | 可选 |
| WebSocket 追问 & 单卡三频道切换 | 见第 5 节事件与回调订阅 | 可选 |

4. 在 **版本管理与发布** 中创建版本并发布（个人租户可直接自动审批生效）。
5. 记录应用的 `App ID`（形如 `cli_xxx`）与 `App Secret`。

---

## 2. 安装并初始化 `lark-cli`

```bash
npm install -g @larksuiteoapi/lark-cli

# 使用独立配置目录保存凭据（凭证保存在本地 Keychain / 受限目录）
LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli config init
```

按提示输入你的 `App ID` 与 `App Secret`，完成后验证身份：

```bash
LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli whoami
```

---

## 3. 获取私聊 `chat_id` 与本人 `open_id`

在飞书客户端里搜索你刚创建的机器人，给它发一条任意消息（如 `hi`），然后在终端列出机器人所在的会话：

```bash
LARKSUITE_CLI_CONFIG_DIR=~/.config/pigeon-post lark-cli im chats list --as bot
```

从输出中记录与机器人私聊的 `chat_id`（形如 `oc_xxx`）。若需要启用 WebSocket 网关，可在飞书开放平台 API 调试台或 `im +chat-messages-list` 结果中查看自己的 `open_id`（形如 `ou_xxx`）。

---

## 4. 运行向导并试发首张卡片

```bash
python3 scripts/setup_feishu.py
```

向导会自动生成本地 `config/config.json`（已被 `.gitignore` 忽略）和 `~/.config/pigeon-post/reading-route.json`。

接下来用自带样例进行一次安全的 dry-run 和样刊试发：

```bash
# 1. 离线预检体积与 Lint
python3 -m pigeon_post.send_daily_card --mode daily --dry-run --skip-history \
  --input examples/tech-daily.json

# 2. 实际试发（--skip-history 不写入正式去重库）
python3 -m pigeon_post.send_daily_card --mode daily --skip-history \
  --input examples/tech-daily.json
```

看到输出 `"ok": true, "readback_title_verified": true` 即表示投递与回读双确认成功！

---

## 5. （可选）启用单卡三频道切换与 WebSocket 追问网关

无需公网域名或服务器：

1. 在飞书开放平台应用后台 -> **事件与回调**：
   - 订阅方式选择 **使用长连接接收事件（WebSocket）**。
   - 订阅事件：`im.message.receive_v1`（用于飞书私聊追问）。
   - 添加回调：`card.action.trigger`（用于单卡顶部三频道切换按钮原地刷新）。
2. 重新发布应用版本使其生效。
3. 启动本地网关：
   ```bash
   python3 gateway/gateway.py
   ```
4. 试发一张三频道可切换卡片：
   ```bash
   python3 -m pigeon_post.send_daily_card --skip-history \
     --send-switchable examples/tech-daily.json examples/finance-daily.json examples/geopolitics-daily.json \
     --idempotency-key sw-demo-01
   ```
   在飞书里点击卡片顶部的频道按钮，即可原地无缝切换频道内容！
