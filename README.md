# 会话链接净化

AstrBot 插件：管理员可按会话独立开启链接净化；同时提供个人额度提醒、五小时滚动刷新提醒、公开全体重置事件订阅、Antigravity（反重力）重置同步和 AstrBot Dashboard 面板。

当前版本：`v0.4.4`；要求 AstrBot `>=4.30.0,<5`。额度面板通过 AstrBot 插件 WebUI Bridge 和插件 Web API 提供，不单独开放监听端口。

## 先选安装包

| 你的目标 | v0.4.4 文件 | 第一步 |
| --- | --- | --- |
| 在群聊或私聊里用机器人、管理提醒 | `astrbot_plugin_link_guard-v0.4.4-astrbot.zip` | 将整个 ZIP 上传到 AstrBot 的插件管理页，启用后发 `/额度 帮助`。不要把本地 MCP 包上传到这里。 |
| 让自己电脑上的 Codex、Antigravity 等 Agent 查询本机历史用量 | `astrbot_plugin_link_guard-v0.4.4-local-mcp.zip` | 解压到固定目录，跟着包内 `README.md` 生成本机配置。无需安装 AstrBot。 |

**两个包不必同时安装。** 两份 `mcp.json` 也不能互换：插件包中的 `agy-resets` 是可选的远程公开查询；本地包中的 `link-guard-usage` 是启动 Python 子进程的模板。后者没有群聊权限控制，不要把它接入共享机器人。两边不会自动同步或上传个人用量。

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

### 五小时滚动刷新提醒

五小时提醒与固定重置提醒彼此独立。用户在私聊填写一个自己确认过的「最近刷新时间」作为锚点，插件按每 5 小时推算下一次刷新，默认提前 30 分钟提醒。锚点不确定时不要启用。它不是实时用量，也不会根据公开 MCP 或本机工具的查询结果自动改写。仅调整提前分钟不会重复发送已经提醒过的同一刷新周期。

```text
/额度 五小时设置 <工具名> <最近刷新时间ISO> [提前分钟]
/额度 五小时列表
/额度 五小时删除 <工具名>
```

锚点必须带时区且不能晚于当前时间。首次预计刷新在锚点后 5 小时。提前分钟允许 `0–240`，省略时为 30 分钟，`0` 表示到点提醒。扫描晚到最多 90 秒仍可补发，超过后跳过该次，不补发历史积压。示例：`/额度 五小时设置 Claude 2026-12-20T12:00:00+08:00 30`。每个私聊可以为多个工具分别维护五小时提醒，提醒只发送给对应私聊。

## 公开全体重置提醒

在要订阅的目标会话中由管理员操作：

- 订阅当前群聊或私聊：`/额度 全局订阅`
- 取消当前会话订阅：`/额度 全局退订`
- 单条也合并转发：`/额度 合并发送 始终`。在支持的 QQ 会话中，一条情报的正文和来源分成两个节点，收在同一张卡片内。
- 恢复默认：`/额度 合并发送 自动`。单条发普通消息，多条合并。`/额度 合并发送 状态` 查看当前设置。设置仅对已订阅的当前会话生效，重启保留，退订时清除。

订阅和退订只影响当前会话，不需要每个成员录入个人资料。符合条件的新事件会作为一次性通知发送，并附上可核验的证据来源。程序仅将同时满足以下条件的事件作为“全体临时重置”通知：事件类型为临时重置、来源明确标记全体范围、状态为已报告或已确认，并带有至少一条合规证据。指定套餐事件、可兑换或 banked reset、周期规则、只有公告但没有重置完成信号、范围不明确的事件不会被升级成全体重置完成通知。

同一轮检查中，每个会话只收自己待收的公开情报。已有订阅默认使用「自动」，不用重新订阅。多条情报在 QQ 的 `aiocqhttp` 群聊和私聊中合并成一张转发卡片，每条情报一个节点。插件通过当前适配器的 `get_login_info` 获取机器人的节点标识，不保存登录信息。其他平台或转发组件、身份查询不可用时，改发一条汇总文本。每批最多 8 条，合计超过 3500 字符时按完整情报分批，单条不拆。个人提醒和五小时提醒不参加合并。

待发记录随事件保存在本地 `quota-reminders.json` 中，不出现在 Dashboard。适配器确认接收后，按会话和批次清除待发记录；失败的批次在后续检查时重试，退订即取消该会话的待发记录。新订阅不补发先前已分配的情报。适配器接收不等于用户已读；如果发送超时，插件不会当场再发一份文本，但平台已收到而应答丢失时，后续重试仍可能重复。

升级时沿用已有订阅。旧版未完成的事件没有逐会话记录，只能按旧存档中的订阅名单重试；若以前有部分会话已收到，这些会话升级后可能再收到一次。升级前请备份插件数据目录。

这些字段表示公开来源的记录状态，不代表插件登录或查询了任何服务商额度账户；`reported` 尤其表示来源报告了该事件，不等于每位用户都已实际到账。即使事件页面显示 `completed`，若没有明确全体范围，也不会按全体通知。

## Dashboard 与公开来源

Dashboard 包含总览、公开事件、个人、订阅、设置和 MCP 教程。个人页只提供私聊命令说明，不展示个人记录。Dashboard 的请求要求 AstrBot 登录身份，写操作还要通过 CSRF 校验；订阅管理必须回到目标会话执行管理员命令。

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

### MCP 完整使用教程

#### 我需要配置 MCP 吗？

- **只想收群提醒**：不用导入文件。安装并启用插件后，AstrBot 管理员在目标会话发 `/额度 全局订阅`。首次同步建立历史基线，不会补发旧记录。
- **想让机器人主动查公开重置**：按下面的步骤导入 [mcp.json](mcp.json)。它只连接 AGY Resets 的两个只读工具，不接收个人用量。插件不会自动覆盖 AstrBot 的全局配置。
- **想查部署机器上的 Codex 或反重力用量**：不用导入 MCP。插件另行注册两个无参数 Agent 工具，仅限 AstrBot 管理员私聊，普通私聊和群聊均在读取前拒绝。这不是一个对外提供服务的 MCP Server。

#### 在 AstrBot 4.30 添加公开 MCP

1. 打开 Dashboard → **插件 → MCP → 添加**。如果已连接 `agy-resets`，直接核对工具列表，避免重复添加。
2. 任选一种方式配置：
   - **导入配置**：从插件 ZIP 根目录取出 `mcp.json`，用文本编辑器打开，把完整内容粘贴到 **高级设置 → 导入 JSON**，不要粘贴文件路径或 Markdown 围栏。
   - **手动填写**：名称 `agy-resets`，传输选 **HTTP / SSE**（Streamable HTTP），URL 为 `https://agyresets.com/mcp`，认证选「无」。不需要本地命令、Cookie 或密钥。
3. 测试连接、保存，必要时点击「连接」。展开服务，确认列出了 `get_status` 和 `list_resets`。确保当前会话允许调用这两个工具，所用模型支持工具调用。
4. 对机器人说「请用 get_status 区分最近一次公开重置、预告和观察信号，列出适用范围和原帖」，或「请用 list_resets 查最近 5 条记录」。检查实际工具调用记录，只有文字回答不代表调用成功。

包内 `mcp.json` 的等价内容：

```json
{"mcpServers":{"agy-resets":{"transport":"streamable_http","url":"https://agyresets.com/mcp"}}}
```

#### 在电脑上给个人 Agent 添加本地 MCP

如果 AstrBot 在云端而 Codex 或反重力在自己的电脑上，选 `-local-mcp.zip`。**解压后在该目录打开终端**，用 Python 3.10+ 运行以下一条命令（Windows 也可把 `python` 换成 `py -3.11`）：

- Antigravity：`python -I -B usage_mcp.py --config json`。在 **Plugins → Installed → MCP Servers → Copy Config File Path** 找到配置，先备份，再把生成的 `link-guard-usage` 合并到 `mcpServers`，重连该服务。
- Codex：`python -I -B usage_mcp.py --config codex`。将生成的 `[mcp_servers.link-guard-usage]` 段落合并到 `~/.codex/config.toml`，重开会话，用 `codex mcp list` 和 `/mcp` 检查。

以上命令**只打印配置**。客户端会按配置通过 stdio 启动子进程，列出下方两个同名工具。按下方示例提问并查看调用记录。安装目录变更后重新生成配置。更详细的操作、数据路径和排错见本地包 `README.md`（源码：`local_mcp/README.md`）。

**本地服务只适合可信个人客户端**，没有 AstrBot 身份校验，不监听端口，也不接收上传。客户端若使用云端模型，摘要可能发送给其模型提供方。不要将本地服务配置导入共享 AstrBot，以免绕开私聊权限限制。

#### 管理员私聊：查本机用量

「本机」是 **AstrBot 进程所在的机器和运行账户**。容器或远程服务器不会自动看到你电脑的文件。以下工具只在被调用时读取，不主动登录、上传或修改提醒，也不在 Dashboard 返回结果；同一工具的重叠调用共享一次读取，下一次重新读取。**摘要会进入 Agent 上下文，使用云端模型时可能随下一次请求发给模型提供方。** 请仅在信任所有 AstrBot 管理员和模型提供方时启用这些工具。

- **反重力**：私聊发送「请调用 `get_antigravity_usage`，列出采集时间、各配额池剩余比例与重置时间」。先在 ContextMeter 中确认活动账户并刷新。默认文件是 `%LOCALAPPDATA%\AntigravityContextMeter\accounts_v1.json`，可用 `ANTIGRAVITY_CONTEXT_METER_FILE` 指定文件。只展示活动账户；多账户无法判定时不猜测。此文件可能包含凭据，插件在本地解析，仅返回经过校验的配额摘要，**不要上传或共享原文件**。
- **Codex**：私聊发送「请调用 `get_codex_usage`，分开说明本地线程 token 合计与最近限额记录；未知项不要估算」。数据库只读统计线程数、`tokens_used` 合计与最近更新时间；会话中有有效 `rate_limits` 时才显示历史窗口、积分和重置时间。缺少限额不等于额度耗尽。工具不读取 `auth.json`，不返回会话正文、账户或限额 ID。

Codex 默认根目录为 `CODEX_HOME`，未设置时为 `~/.codex`。要更换位置，请在 **AstrBot 进程**中设置下列环境变量并重启该进程，而不是填入公开 MCP 配置：

- `CODEX_STATE_DB` 直接指定 SQLite 文件，优先于 `CODEX_SQLITE_HOME` 数据库目录；否则在默认根目录选择最近修改的 `state_*.sqlite`（不超过 64 MiB）。
- `CODEX_SESSIONS_DIR` 指定会话目录或包含 `sessions`、`archived_sessions` 的根目录。默认检查两个目录，每个根目录最多枚举 8192 项，按修改时间取最近 32 个候选。先读最新文件，未命中再以每批最多 4 个查找。普通 JSONL 先读末尾 256 KiB，必要时扩大到约 1 MiB。`.jsonl.zst` 需要 Python 3.14 的 `compression.zstd` 或可选的 `backports.zstd`，压缩和解压大小各限 8 MiB，只检查解压后的末尾 256 KiB。没有解码器时跳过压缩记录。

这些是有读取上限的历史快照，不保证包含所有会话。使用 API key 时，组织用量与账单应查官方管理后台；ChatGPT 登录时，可在 Codex 用 `/status` 核对当前限额；第三方代理以供应商后台为准。线程 token 合计不能换算为订阅余额或费用。

#### MCP 工具和返回值

- `get_status({})`：查看 `latest_reset`、`scheduled_reset`、`active_watch`、`stats` 和 `checks`。预告与观察信号不能当成已完成重置。
- `list_resets({"limit": 5})`：查看历史记录。返回 `data` 和 `pagination`；仅在 `has_more` 为真时把 `next_cursor` 原样作为下次的 `cursor`。插件并行查询状态和历史首页，历史按游标顺序最多读取 10 页，每页请求 100 条。若只有部分请求成功，保留已取得的结果并标为「部分数据」。
- `plans: ["all"]` 才表示来源明确标记全体。只有模型范围、指定套餐或范围缺失时，不要把它说成所有用户都完成重置。

#### 连接失败排查

1. 先在 MCP 页面点击“测试连接”，再检查服务是否显示“已连接”和工具列表。
2. 确认服务器能访问 HTTPS、DNS 正常、系统时间正确；不要把 `agyresets.com` 替换成内网地址。
3. 如果 Streamable HTTP 失败而服务端明确提供旧 SSE 入口，再按 AstrBot 界面测试结果选择 HTTP / SSE；不要自行猜测路径。
4. 「已连接」只代表连接建立。若机器人不查，核对模型是否支持工具调用、当前会话和角色是否允许该工具，再看调用记录；查看原始公开记录里的 `plans`、`models`、来源和时间，不能仅凭回答判断已完成。
5. Dashboard「教程」中的状态只反映插件内置同步，不代表全局 MCP 连接状态。「部分数据」时稍后在「设置 → 立即检查」重试。公开来源失败不会改用个人账户接口。

解析时兼容的常见字段：事件容器 `events`、`resets`、`items`、`records`、`data`（或顶层数组）；标题 `title`、`label`、`name`、`headline`；摘要 `summary`、`description`、`message`、`details`、`text`；范围 `scope`、`plans`；状态 `state`、`status`、`verification`、Release tag；事件时间 `event_at`、`reset_at`、`effective_at`、`starts_at`、`next_reset_at`、`announced_at`、`published_at`。各来源并不保证每次都提供全部字段，缺失时按保守规则处理：范围只认明确的全集标记，状态缺失不会默认为已完成，通用 `at`/`created_at` 不会被当成重置完成时间。

多个追踪页面如果引用同一条原帖，会按原帖链接去重，不把重复转引冒充多份独立证据。X 帖文链接会标为公开帖文链接，但插件不会验证发帖账号是否属于服务商官方账号；请核对原帖与账号信息。通知中的 Feed 标题、摘要和标签会移除换行注入并净化可点击网址。来源不可用时，面板显示其状态；当前版本不以“多数票”代替对事件范围、类型和原始证据的检查。

## 安装、依赖与市场

AstrBot 4.30 系列在 Dashboard 的插件管理页选择本地上传，选 `-astrbot.zip`，安装后确认「会话链接净化」已启用、版本为 v0.4.4。打开插件的「额度与重置 → 教程」。若从旧版本升级，请先备份插件数据目录，尤其是 `quota-reminders.json`；旧版本不认识五小时提醒，回退前请先保留新版备份。`main.py` 与 `metadata.yaml` 位于 AstrBot 包第一层，依赖 `aiohttp>=3.11,<4` 由 AstrBot 按 `requirements.txt` 处理。

本地 Agent 包无需 AstrBot 或 Python MCP SDK，只需要带 SQLite 的 Python 3.10+，解压后按包内教程使用。不要把本地包当作市场安装包，也不要把 GitHub 自动生成的源码归档误认成这两份经过校验的 ZIP。

源码仓库：`https://github.com/suiren0219/astrbot_plugin_link_guard`。仓库使用 AGPL-3.0。源码仓库和本地打包检查通过，不代表已通过 AstrBot 在线市场审核；市场发布仍需单独提交并按平台流程审核。

## 开发检查

在仓库根目录执行：

```text
python -m pytest tests -q
python -m ruff check .
python -m ruff format --check .
node --check views/dashboard/app.js
node --test tests/test_dashboard.cjs
python -I tools/package.py --check
python -I tools/package.py --target local-mcp --check
```

生成并核验 v0.4.4 两个独立 ZIP（默认 `--target astrbot`，已有文件不覆盖）：

```text
python -I tools/package.py --target astrbot --output ../astrbot_plugin_link_guard-v0.4.4-astrbot.zip
python -I tools/package.py --target astrbot --verify ../astrbot_plugin_link_guard-v0.4.4-astrbot.zip
python -I tools/package.py --target local-mcp --output ../astrbot_plugin_link_guard-v0.4.4-local-mcp.zip
python -I tools/package.py --target local-mcp --verify ../astrbot_plugin_link_guard-v0.4.4-local-mcp.zip
```

测试使用伪造事件与合成 Feed，不发送真实群消息、不读取个人账户、不访问外部网络。真实 AstrBot Dashboard Bridge、平台适配器、在线公开 Feed 和上游 MCP 的端到端运行仍需在实际 AstrBot 环境部署验收。
