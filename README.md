# 会话链接净化

AstrBot 插件：管理员可按会话独立开启链接净化；同时提供 vibe coding 个人额度提醒、公开全体重置事件订阅、Antigravity（反重力）重置同步和 AstrBot Dashboard 面板。

当前版本：`v0.3.0`；要求 AstrBot `>=4.30.0,<5`。额度面板通过 AstrBot 插件 WebUI Bridge 和插件 Web API 提供，不单独开放监听端口。

## 会话链接净化

```text
/链接净化 开启
/链接净化 关闭
/链接净化 状态
/链接净化 帮助
```

也可以把 `/链接净化` 换成 `/linkguard`。管理命令只允许 AstrBot 管理员使用，作用于当前会话，不接受手填群号或其他会话标识。不同会话的设置互相独立，插件重载后保留。

改写示例：

- `https://example.com/path` → `hxxps://example[.]com/path`
- `www.example.com` → `www[.]example[.]com`
- `example.com` → `example[.]com`
- `team@example.com` → `team[at]example[.]com`
- 其他 `scheme://` 地址会改写协议分隔符；IPv4 地址中的点也会改写。

插件处理标准响应消息链中的纯文本，包括嵌套消息节点，不保存消息内容。它使用 `on_llm_response` 和 `on_decorating_result` 处理标准响应；不会拦截其他插件绕过响应流水线直接调用 `Context.send_message()` 的主动消息，也不会对图片、二维码、文件等非文本内容做 OCR。因此不能承诺清除所有插件主动消息或图像中的网址。本插件自己发送的提醒会遵循目标会话的净化设置。

## 个人额度提醒

个人提醒仅允许在私聊设置、查询和删除；定时提醒只发回创建该提醒的私聊。每个私聊会话可以独立维护多个工具记录，包括 Codex、Claude、Antigravity 或用户自定义工具。Dashboard 不提供个人提醒数据 API，也不会展示用户的私聊标识、工具名、估算值或提醒时间。

基本用法：

```text
/额度 设置 <工具名> <带时区的 ISO 8601 重置时间> [重置前剩余百分比]
/额度 列表
/额度 删除 <工具名>
```

时间必须包含时区，例如 `2026-12-24T12:00:00+08:00`。百分比是用户自行填写的估值，不是服务商实时读取的数据；省略时不记录该估值。插件不要求或保存服务商账号、API key、Cookie，也不调用个人账户接口。

个人记录保存在 AstrBot 插件数据目录下的 `quota-reminders.json`。文件是本地明文 JSON，**没有加密**；插件只限制可用命令在私聊操作，并确保 WebUI 不返回这些记录。请按 AstrBot 数据目录的操作系统权限保护备份和主机文件；卸载插件前如需删除记录，请自行处理该文件。

## 公开全体重置提醒

在要订阅的目标会话中由管理员操作：

```text
/额度 全局订阅
/额度 全局退订
```

订阅和退订只影响当前会话，不需要每个成员录入个人资料。符合条件的新事件会作为一次性通知发送，并附上可核验的证据来源。程序仅将同时满足以下条件的事件作为“全体临时重置”通知：事件类型为临时重置、来源明确标记全体范围、状态为已报告或已确认，并带有至少一条合规证据。指定套餐事件、可兑换或 banked reset、周期规则、只有公告但没有重置完成信号、范围不明确的事件不会被升级成全体重置完成通知。

这些字段表示公开来源的记录状态，不代表插件登录或查询了任何账户；`reported` 尤其表示来源报告了该事件，不等于每位用户都已实际到账。即使事件页面显示 `completed`，若没有明确全体范围，也不会按全体通知。

## Dashboard 与公开来源

Dashboard 使用 KSU / SukiSU-Ultra 风格的卡片和状态面板，包含总览、公开事件、个人、订阅和设置页面。个人页只提供私聊命令说明，不展示个人记录。Dashboard 的请求要求 AstrBot 登录身份，写操作还要通过 CSRF 校验；订阅管理必须回到目标会话执行管理员命令。

插件只读取代码内写死的以下 HTTPS 地址，不接受用户输入 URL、不跟随跳转，也不使用环境代理。所有服务端请求在发起前会校验固定 host、DNS 结果和公网地址，并拒绝 localhost、环回、私有、保留和链路本地地址。

| 来源 | 固定地址 | 主要读取内容 | 在本插件中的用途 |
| --- | --- | --- | --- |
| Retro AI Tracker · Codex | `https://retroaitracker.com/api/public/resets/codex` | 结构化事件记录、标签、范围、原始帖文链接 | Codex 事件发现与证据 |
| Retro AI Tracker · Claude | `https://retroaitracker.com/api/public/resets/claude` | 结构化事件记录、标签、范围、原始帖文链接 | Claude 事件发现与证据 |
| Codex Resets | `https://codex-resets.com/api/v1/resets` | Codex 重置记录；`source.type=observed` 表示追踪站观察 | Codex 事件补充与交叉参考 |
| ResetToken | `https://resettoken.com/api/v1/resets.json` | 各平台 `platforms[].notes` 中的周期规则与一次性说明 | 规则参考，不作为独立完成证据 |
| RadarUltra · GitHub Releases | `https://api.github.com/repos/radarultra/usage-limit-resets/releases?per_page=100` | Codex、Antigravity、Claude、Grok 的历史 Release；包含 announced/confirmed、Hard/Banked 类型和原帖 | 多产品历史记录与交叉证据 |
| AGY Resets · MCP | `https://agyresets.com/mcp` | 只读 `get_status` / `list_resets`；历史支持 `cursor` 分页、模型/套餐范围和原始帖来源 | Antigravity 专属同步与全体重置提醒 |

### 为什么选择 RadarUltra 和 AGY Resets

- **RadarUltra** 维护公开的 `usage-limit-resets` GitHub 仓库，按产品发布 Release，并在 Release 中保留原帖、重置类型和 announced/confirmed 状态；仓库自称 unofficial，因此插件把它作为第三方追踪记录，不冒充服务商官方接口。
- **AGY Resets** 专门追踪 Google Antigravity（Gemini/Argon）额度重置，公开 API 与只读 MCP 工具 `get_status`、`list_resets`。`get_status` 返回最新重置、预告、规则观察信号、统计和检查时间；`list_resets` 返回带 `cursor` 分页的历史记录，并支持 `from`/`to` 时间筛选。返回数据包含 `models`、`plans`、原帖、primary/echo/follow_up 角色和 API attribution，适合做反重力的历史记录与范围判断。
- AGY Resets 的 API 和 MCP 是等价的公开只读数据入口；本插件后台直接使用固定 MCP HTTP endpoint 做确定性同步，不调用 LLM，也不会自动修改用户 AstrBot 的全局 MCP 配置。需要让 AstrBot Agent 自主查询时，用户仍可在 AstrBot Dashboard 的 MCP 设置中单独配置 AGY Resets。
- AGY Resets 要求展示数据时保留站点署名，因此事件证据中会同时保留 `AGY Resets` 数据源链接和原始 X 帖文链接。
- 反重力事件中的 `plans=all` 才会映射为全体范围；仅有模型范围、指定套餐或范围缺失的记录不会触发全体通知。RadarUltra 和 AGY Resets 的第三方“confirmed/reported”也不代表每个账户已经实际到账。
- 官方帖子或服务状态公告可以作为强证据，但 X 的 oEmbed 只能核验已知帖子，不能作为实时发现新事件的订阅接口；服务状态页的 `Resolved` 也不等于额度已补回。

解析时兼容的常见字段：事件容器 `events`、`resets`、`items`、`records`、`data`（或顶层数组）；标题 `title`、`label`、`name`、`headline`；摘要 `summary`、`description`、`message`、`details`、`text`；范围 `scope`、`plans`；状态 `state`、`status`、`verification`、Release tag；事件时间 `event_at`、`reset_at`、`effective_at`、`starts_at`、`next_reset_at`、`announced_at`、`published_at`。各来源并不保证每次都提供全部字段，缺失时按保守规则处理：范围只认明确的全集标记，状态缺失不会默认为已完成，通用 `at`/`created_at` 不会被当成重置完成时间。

多个追踪页面如果引用同一条原帖，会按原帖链接去重，不把重复转引冒充多份独立证据。X 帖文链接会标为公开帖文链接，但插件不会验证发帖账号是否属于服务商官方账号；请核对原帖与账号信息。通知中的 Feed 标题、摘要和标签会移除换行注入并净化可点击网址。来源不可用时，面板显示其状态；当前版本不以“多数票”代替对事件范围、类型和原始证据的检查。

## 安装、依赖与市场

安装 ZIP 时，确认 `main.py` 与 `metadata.yaml` 位于插件目录第一层。v0.3.0 的公开 Feed/MCP 请求依赖 `aiohttp>=3.11,<4`，插件依赖安装由 AstrBot 按 `requirements.txt` 处理。

源码仓库：`https://github.com/suiren0219/astrbot_plugin_link_guard`。仓库使用 AGPL-3.0。源码仓库和本地打包检查通过，不代表已通过 AstrBot 在线市场审核；市场发布仍需单独提交并按平台流程审核。

## 开发检查

在仓库根目录执行：

```text
python -m pytest tests -q
python -m ruff check .
python -m ruff format --check .
python -I tools/package.py --check
```

生成 v0.3.0 ZIP（若目标已存在会拒绝覆盖）：

```text
python -I tools/package.py --output ../astrbot_plugin_link_guard-v0.3.0.zip
python -I tools/package.py --verify ../astrbot_plugin_link_guard-v0.3.0.zip
```

测试使用伪造事件与合成 Feed，不发送真实群消息、不读取个人账户、不访问外部网络。真实 AstrBot Dashboard Bridge、平台适配器、在线公开 Feed 和上游 MCP 的端到端运行仍需在实际 AstrBot 环境部署验收。
