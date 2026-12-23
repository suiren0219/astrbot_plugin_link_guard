# 本机用量 MCP · v0.4.4

这份 ZIP 给你电脑上的 **Antigravity、Codex CLI 或其他支持 stdio 的个人 Agent** 用，不是 AstrBot 插件。想收群提醒，请改用同版本的 `-astrbot.zip`。不需要把两个包连在一起。

## 一、解压，生成自己的配置

1. 把 `-local-mcp.zip` **全部**解压到一个固定的、仅自己可写的目录，如 `D:\Apps\LinkGuard`。保留 `usage_mcp.py`、`codex_usage.py`、`antigravity_usage.py` 在同一层。不要只复制 JSON，也不要从压缩软件内启动脚本。
2. 使用 Python 3.10 或更新版本（需带 SQLite）。在解压目录打开终端。Windows 可以运行 `py -3.11 --version`，macOS/Linux 可以运行 `python3 --version`。下方示例按 Windows 写；其他系统将 `py -3.11` 换成你的 Python 命令。
3. 根据客户端 **任选一条** 命令。它只向终端打印配置，包含正在使用的 Python 和脚本的绝对路径，不读用量、不写配置。不要把输出里的本机路径发到群里。

```powershell
# Antigravity 等使用 mcpServers 的客户端
py -3.11 -I -B usage_mcp.py --config json

# Codex 的 config.toml
py -3.11 -I -B usage_mcp.py --config codex
```

优先用生成的配置。随包 `mcp.json` 是 Windows 示例模板，只有在 `python` 可执行且解压路径与示例完全一致时才能直接使用。`--config` 只用于生成配置，**不要**把它放入客户端的启动参数。正常启动后进程等待标准输入，看起来没有输出是正常的。

## 二、接入你的 Agent

### Antigravity App / CLI

1. App 进入 **Plugins → Installed → MCP Servers**（部分旧版为 Customizations），点 **Copy Config File Path**。若当前布局不显示 MCP Servers，可用 Antigravity CLI 输入 `/mcp` 查看配置。以客户端给出的路径为准，常见为 `~/.gemini/config/mcp_config.json`。
2. 先备份自己的配置。空文件可以粘贴上一步生成的完整 JSON；已有服务时只把 `link-guard-usage` 这一项合并进现有的 `mcpServers` 对象，不要重复写外层键，不要覆盖其他服务。使用的是**本地命令**，不是 Custom 里的远程 URL。
3. 保存后在 MCP Servers 重启该服务，或在 CLI 的 `/mcp` 中重连。检查 `link-guard-usage` 的工具列表。如果工具采用按需加载，先发一次明确要求调用工具的提问。

### Codex CLI

1. 备份 `~/.codex/config.toml`；若设置了 `CODEX_HOME`，用其目录中的 `config.toml`。把 `--config codex` 打印的 `[mcp_servers.link-guard-usage]` 段落添加到文件中，已有同名段落就更新，不要重复添加。
2. 重新打开 Codex 会话。终端 `codex mcp list` 检查注册，交互界面 `/mcp` 检查工具是否可用。
3. 也可以不用编辑 TOML，改用 CLI 注册（不要与上面重复操作）。把示例中的解释器和脚本改成你生成的实际路径：

```powershell
codex mcp add link-guard-usage -- "C:/Python311/python.exe" -I -B "D:/Apps/LinkGuard/usage_mcp.py"
```

### 其他支持 stdio 的客户端

选择本地 stdio。把生成的 `command` 填到程序栏；将 `args` 的三个元素分别作为参数，保留 `-I`、`-B` 和绝对路径。此服务不监听端口，不需要 URL、API Key 或 Cookie。纯网页端不能直接启动本地程序。

## 三、实际提问和验收

两个工具均无参数，传 `{}` 即可。启动和列工具时不读个人数据。只有你信任客户端和所用模型时才允许调用。

| 试着这样问 | 成功时应该看到 |
| --- | --- |
| 请调用 `get_codex_usage`，分别列出本机线程 token 合计、近期单次分项与历史限额，未知项不要估算。 | 线程数量、token 合计与更新时间；可用时另列一条 `last_token_usage` 的输入、缓存输入、输出、推理输出、合计。缓存与推理是子项，不能再加一次。限额只认单独的有效窗口。 |
| 请调用 `get_antigravity_usage`，按不同记录时间列出分窗和模型配置中的剩余比例。 | 活动账户的套餐、分池汇总、5 小时和每周窗口、原定重置时间。同账户模型缓存单列，不根据重置时间猜窗口。 |

检查客户端的实际工具调用记录。只显示文字回答不能证明已调用。「没有找到」表示进程能应答但缺数据，**不是剩余 0%**。快照只代表采集时刻；线程合计不能换算为 API 费用或 ChatGPT 剩余额度。当前额度在 Codex 用 `/status` 或到服务商后台核对。

## 四、找不到数据时查哪里

这些变量要在 **MCP 子进程**可见，可放在客户端对应服务的 `env` 配置中。用绝对路径，修改后重启此服务。不要通过提问传路径，也不需要提供任何凭据。

- **Codex**：默认 `CODEX_HOME` 或 `~/.codex`。`CODEX_STATE_DB` 可直接指定 SQLite 文件，优先于 `CODEX_SQLITE_HOME` 数据库目录。数据库只读，单文件最大 64 MiB。`CODEX_SESSIONS_DIR` 可指定会话目录或含 `sessions`、`archived_sessions` 的根目录。每个根目录最多枚举 8192 项，按修改时间选最近 32 份候选；普通 JSONL 查末尾 256 KiB，未命中最多扩到约 1 MiB。
- **压缩归档**：Python 3.14 可用标准库 `compression.zstd`，较旧版本可选装 `backports.zstd`。没有解码器时跳过 `.jsonl.zst`，不影响普通文件。压缩大小和解压总量分别限 8 MiB，仅解析末尾 256 KiB。
- **Antigravity**：仅安装官方客户端并不一定有配额快照。需要 ContextMeter 已生成 `%LOCALAPPDATA%\AntigravityContextMeter\accounts_v1.json`，也可用 `ANTIGRAVITY_CONTEXT_METER_FILE` 指定。请在 ContextMeter 选好活动账户并刷新。文件超过 2 MiB、多账户无法确定活动项或无可用数据时不会猜测。
- **目录联接**：如果 Windows 将 `.codex` 迁移为目录联接，数据库自动查找会跳过该入口。请核对真实目录后在客户端环境显式设置 `CODEX_STATE_DB`，需要时同时指定 `CODEX_SESSIONS_DIR`。恢复线程统计不代表恢复限额；只在会话实际提供非空限额窗口时才有相应数据。
- **模型配置缓存（仅电脑端）**：可选读取 `~/.gemini/antigravity/token_history_snapshot_cache_v1.json`，最多 8 MiB。指定独立的账户文件时不自动读取默认缓存，必要时用 `ANTIGRAVITY_USAGE_CACHE_FILE` 指定对应文件。仅当缓存已确认归属、未切换账户、与活动账户及套餐匹配，才按模型配置与配额池的对应关系汇总。模型标识只在内存中匹配，不回传。仅在缓存的统计日期与保存日期一致时显示当日、当月本机 token 统计。没有关联或缓存不可用时，仍显示原始分窗。
- **时效**：按记录中的采集时间而不是文件修改时间计算。ContextMeter 优先使用 `staleThresholdMs`，最长一小时；模型缓存按 `rawPlanStatus.updatedAt` 单列，保守使用相同时效，不用于提醒。Codex 限额最多一小时。采集超时、时间明显超前、缺少时间或已过重置点时，历史字段只供核对，不代表当前可用额度。先在 ContextMeter 刷新活动账户或在 Codex 客户端确认是否有可用限额记录，再次调用工具。
- **启动失败**：检查 Python 版本、客户端运行账户、绝对路径和读取权限；移动解压目录后重新生成配置。远程会话、WSL 或容器里的路径不等于本机路径。仅出现 `get_status` 和 `list_resets` 说明导入的是公开 AGY Resets 配置，不是本地版。

## 五、隐私、更新与停用

程序通过 stdin/stdout 按需返回摘要，不主动联网，不写入 AstrBot，不向 AGY Resets 上传，不接受工具参数来指定文件。不会读取 Codex 的 `auth.json`。ContextMeter 文件可能含登录凭据，Codex 会话可能含正文；两者仅在本地解析，工具不返回原文件、账户标识或会话正文。不要把这些数据文件复制进安装目录或上传给任何人。

**stdio 依赖本机进程权限，不识别 AstrBot 用户。** 不要把它注册到共享机器人或公共 MCP 网关，不要把它暴露成 HTTP。工具结果会进入授权客户端的上下文，可能被发给云端模型。仅限可信个人客户端和模型；不希望发送摘要时，不启用此服务。更新时解压到新目录、重新生成配置并验证；停用时只禁用 `link-guard-usage`，不要改动其他 MCP 配置或删除原始用量数据。

许可：AGPL-3.0，见 `LICENSE`。
