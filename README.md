# 会话链接净化

AstrBot 插件：管理员可以在任意群聊或私聊中单独开启／关闭链接净化。开启后，普通 LLM 回复和 AstrBot 标准事件响应中的纯文本会在发送前处理，网址与裸域名不会以可直接点击的形式发出。

当前版本：`v0.1.0`；要求 AstrBot `>=4.29.4,<5`。插件只使用 AstrBot 公共事件钩子，不启动网络服务，也不请求外部 URL。

## 指令

```text
/链接净化 开启
/链接净化 关闭
/链接净化 状态
/链接净化 帮助
```

也可以把 `/链接净化` 换成 `/linkguard`。管理命令只允许 AstrBot 管理员使用；命令作用于当前会话，不接受手填群号或其他会话标识。不同会话的设置互相独立，插件重载后保留。

## 改写效果

- `https://example.com/path` → `hxxps://example[.]com/path`
- `www.example.com` → `www[.]example[.]com`
- `example.com` → `example[.]com`
- `team@example.com` → `team[at]example[.]com`
- 其他 `scheme://` 地址会把协议分隔符改写为 `[:]//`；IPv4 地址的点也会改写。

处理范围是消息链中的纯文本段，包括嵌套消息节点。插件不保存消息内容，只在 `data/plugin_data/astrbot_plugin_link_guard/sessions.json` 保存已启用会话的 UMO。

## 发送范围与限制

插件使用 `on_llm_response` 和 `on_decorating_result`：覆盖 LLM 响应及 AstrBot 标准事件响应的发送前文本处理。它不能拦截其他插件绕开标准响应流水线、直接调用 `Context.send_message()` 的主动消息；该调用没有经过这两个公开钩子。图片、二维码、文件或其他非文本内容也不会被 OCR 或转换，因此不承诺清除图像中嵌入的网址。

如果要确保某个群里所有插件的主动通知也不含链接，需要相应插件自身在发送前调用同一净化函数，或由宿主提供统一的主动发送拦截 API；本插件不 monkey-patch AstrBot 全局发送接口。

## 安装和市场

本插件仅依赖 AstrBot 自身，不需要额外安装 Python 包。可以将源码文件放入 AstrBot 的插件目录并重载插件；使用 ZIP 安装时，确认 `main.py` 与 `metadata.yaml` 位于插件目录第一层。

源码仓库：`https://github.com/suiren0219/astrbot_plugin_link_guard`。仓库使用 AGPL-3.0；提交 AstrBot 在线市场仍需按市场流程提交审核，源码仓库存在不代表已经通过审核。

## 开发检查

在插件源码目录执行：

```text
python -m pytest tests -q
python -m ruff check .
python -m ruff format --check .
python -I tools/package.py --check
```

源码冻结后可在插件目录的上级目录生成 ZIP（若文件已存在会拒绝覆盖）：

```text
python -I tools/package.py --output ../astrbot_plugin_link_guard-v0.1.0.zip
python -I tools/package.py --verify ../astrbot_plugin_link_guard-v0.1.0.zip
```

测试只使用伪造事件和合成文本，不连接机器人、不发送群消息，也不访问外部网络。真实 AstrBot 实例、真实平台适配器及主动消息范围仍需部署验收。
