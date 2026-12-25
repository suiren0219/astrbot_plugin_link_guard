from __future__ import annotations

import asyncio
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .antigravity_usage import usage_snapshot as antigravity_usage_snapshot
from .codex_usage import usage_snapshot as codex_usage_snapshot
from .messages import sanitize_chain, sanitize_llm_response
from .quota_panel import QuotaPanel
from .quota_service import QuotaService
from .quota_state import QuotaStore, valid_session
from .reset_feed import ResetFeed
from .state import SessionStore

PLUGIN_NAME = "astrbot_plugin_link_guard"
QUOTA_COMMAND = "额度"
HELP = """会话链接净化与 vibe coding 额度提醒
/链接净化 开启 — 为当前会话开启链接净化
/链接净化 关闭 — 为当前会话关闭链接净化
/链接净化 状态 — 查看当前会话净化状态
/额度 设置 <工具名> <重置时间ISO> [重置前剩余百分比] — 仅私聊保存个人估算
/额度 列表 — 查看自己的个人提醒（仅私聊）
/额度 删除 <工具名> — 删除自己的个人提醒（仅私聊）
/额度 五小时设置 <工具名> <最近刷新时间ISO> [提前分钟] — 私聊推算五小时刷新
/额度 五小时列表 — 查看自己的五小时刷新提醒（仅私聊）
/额度 五小时删除 <工具名> — 删除自己的五小时刷新提醒（仅私聊）
/额度 全局订阅 — 管理员为当前会话订阅全体重置消息
/额度 全局退订 — 管理员取消当前会话订阅
/额度 合并发送 <始终|自动|状态> — 管理员设置单条情报是否也合并转发
/额度 帮助
WebUI：AstrBot Dashboard → 插件 → 会话链接净化 → 额度与重置。
MCP：群提醒无需配置。Agent 查公开重置可在「插件 → MCP」导入包内 mcp.json。
本机用量仅限管理员私聊：get_antigravity_usage / get_codex_usage。
本机摘要会进入模型上下文，不发给 AGY Resets。Dashboard 内有完整教程。"""


def _quota_parts(message: str) -> tuple[str, list[str]]:
    parts = message.strip().split()
    if parts and parts[0] in {"/额度", "/quota", "/vibe"}:
        return (parts[1].lower() if len(parts) > 1 else "帮助", parts[2:])
    return "帮助", []


def _valid_percent(raw: str) -> int:
    if not raw.isascii() or not raw.isdigit():
        raise ValueError("估算剩余比例须为 0–100 的整数")
    value = int(raw)
    if not 0 <= value <= 100:
        raise ValueError("估算剩余比例须为 0–100 的整数")
    return value


def _valid_advance_minutes(raw: str) -> int:
    if not raw.isascii() or not raw.isdigit():
        raise ValueError("提前分钟须为 0–240 的整数")
    value = int(raw)
    if not 0 <= value <= 240:
        raise ValueError("提前分钟须为 0–240 的整数")
    return value


class LinkGuard(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.settings = config if config is not None else {}
        self.store: SessionStore | None = None
        self.quota_service: QuotaService | None = None
        self.quota_panel: QuotaPanel | None = None
        self._usage_tasks: dict[str, asyncio.Task[str]] = {}
        self._stopping = False
        self._register_web_api(context)

    def _register_web_api(self, context: Context) -> None:
        register = getattr(context, "register_web_api", None)
        if not callable(register):
            return
        try:
            for method, routes in (
                ("GET", QuotaPanel.GET_ROUTES),
                ("POST", QuotaPanel.POST_ROUTES),
            ):
                for endpoint in routes:
                    register(
                        f"/{PLUGIN_NAME}/quota/{endpoint}",
                        self._web_handler(method, endpoint),
                        [method],
                        "额度提醒 Dashboard API",
                    )
        except Exception as exc:
            logger.warning(f"额度提醒 Web API 注册失败（{type(exc).__name__}）")

    def _web_handler(self, method: str, endpoint: str):
        async def handler(**_kwargs):
            if self.quota_panel is None:
                from astrbot.api.web import json_response

                return json_response(
                    {"error": "额度提醒尚未初始化或正在停止"},
                    status_code=503,
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
            return await self.quota_panel.dispatch(method, endpoint)

        return handler

    async def initialize(self) -> None:
        data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        store = SessionStore(data_dir / "sessions.json")
        store.load()
        self.store = store

        quota_store = QuotaStore(data_dir / "quota-reminders.json")
        quota_service = QuotaService(
            quota_store, ResetFeed(), self._send, logger.warning, send_batch=self._send_batch
        )
        try:
            await quota_service.start()
        except Exception:
            await quota_service.close()
            raise
        self.quota_service = quota_service
        if callable(getattr(self.context, "register_web_api", None)):
            self.quota_panel = QuotaPanel(self)
        logger.info("会话链接净化与额度提醒已启动")

    async def terminate(self) -> None:
        self._stopping = True
        if self.quota_panel:
            self.quota_panel.tokens.clear()
        self.quota_panel = None
        service, self.quota_service = self.quota_service, None
        if service:
            await service.close()
        self.store = None
        pending = tuple(self._usage_tasks.values())
        if pending:
            # 给只读线程收尾时间；取消协程本身无法中断正在执行的磁盘读取。
            _, unfinished = await asyncio.wait(pending, timeout=2)
            for task in unfinished:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            self._usage_tasks.clear()

    async def _send(self, session: str, text: str) -> bool:
        if not valid_session(session):
            return False
        if self.store and self.store.is_enabled(session):
            from .link_guard import neutralize_links

            text = neutralize_links(text)
        result = await self.context.send_message(session, self._message_chain(text))
        return result is not False

    async def _forward_chain(self, session: str, texts: list[str]):
        parts = session.split(":", 2)
        if len(parts) != 3 or parts[1] not in {"GroupMessage", "FriendMessage"}:
            return None
        lookup = getattr(self.context, "get_platform_inst", None)
        if not callable(lookup):
            return None
        platform = lookup(parts[0])
        if platform is None or platform.meta().name != "aiocqhttp":
            return None

        from astrbot.api.event import MessageChain
        from astrbot.api.message_components import Node, Nodes, Plain

        # UMO 的首段是平台实例 ID，不能拿来当转发节点的 QQ 号。
        client = platform.get_client()
        account = await asyncio.wait_for(client.call_action("get_login_info"), timeout=3)
        uin = str(account.get("user_id", "")) if isinstance(account, dict) else ""
        if not uin.isascii() or not uin.isdigit() or uin.startswith("0") or len(uin) > 20:
            return None
        nodes = [Node(name="额度重置情报", uin=uin, content=[Plain(text)]) for text in texts]
        return MessageChain(chain=[Nodes(nodes=nodes)])

    async def _send_batch(self, session: str, texts: list[str]) -> bool:
        if not valid_session(session) or not texts:
            return False
        if len(texts) == 1:
            return await self._send(session, texts[0])
        if self.store and self.store.is_enabled(session):
            from .link_guard import neutralize_links

            texts = [neutralize_links(text) for text in texts]
        try:
            chain = await self._forward_chain(session, texts)
        except Exception as exc:
            logger.warning(f"合并转发准备失败，改用汇总文本（{type(exc).__name__}）")
            chain = None
        if (
            self._stopping
            or not self.quota_service
            or session not in self.quota_service.store.global_sessions
        ):
            return False
        if chain is None:
            chain = self._message_chain("\n\n".join(texts))
        # 发送异常时平台可能已经接收，不在同一轮再补一份文本。
        result = await self.context.send_message(session, chain)
        return result is not False

    @staticmethod
    def _message_chain(text: str):
        from astrbot.api.event import MessageChain

        return MessageChain().message(text)

    def _is_enabled(self, event: AstrMessageEvent) -> bool:
        return bool(
            self.store and self.store.is_enabled(getattr(event, "unified_msg_origin", None))
        )

    @filter.command("链接净化", alias={"linkguard"})
    async def link_guard(self, event: AstrMessageEvent):
        event.stop_event()
        if not event.is_admin():
            yield event.plain_result("仅 AstrBot 管理员可以管理当前会话的链接净化。")
            return
        if self.store is None:
            yield event.plain_result("链接净化尚未初始化，请管理员检查插件日志。")
            return

        session = getattr(event, "unified_msg_origin", None)
        if not valid_session(session):
            yield event.plain_result("无法取得有效的当前会话标识，操作已停止。")
            return

        parts = event.message_str.strip().split(maxsplit=1)
        action = parts[1].strip().lower() if len(parts) > 1 else "帮助"
        if action in {"帮助", "help", "?"}:
            yield event.plain_result(HELP)
            return
        if action in {"状态", "status"}:
            enabled = self.store.is_enabled(session)
            yield event.plain_result(
                "当前会话链接净化：已开启。" if enabled else "当前会话链接净化：未开启。"
            )
            return
        if action not in {"开启", "打开", "on", "关闭", "停用", "off"}:
            yield event.plain_result(HELP)
            return

        enabled = action in {"开启", "打开", "on"}
        try:
            self.store.set_enabled(session, enabled)
        except (OSError, ValueError) as exc:
            logger.error(f"会话链接净化状态保存失败（{type(exc).__name__}）")
            yield event.plain_result("设置未保存，请管理员检查插件数据目录权限。")
            return
        yield event.plain_result(
            "已为当前会话开启链接净化。" if enabled else "已为当前会话关闭链接净化。"
        )

    @filter.command(QUOTA_COMMAND, alias={"quota", "vibe"})
    async def quota_command(self, event: AstrMessageEvent):
        event.stop_event()
        if self.quota_service is None:
            yield event.plain_result("额度提醒尚未初始化，请管理员检查插件日志。")
            return
        session = getattr(event, "unified_msg_origin", None)
        action, args = _quota_parts(event.message_str)
        if action in {"帮助", "help", "?"}:
            yield event.plain_result(HELP)
            return
        if not valid_session(session):
            yield event.plain_result("无法取得有效会话标识，操作已停止。")
            return
        if action == "合并发送":
            if not event.is_admin():
                yield event.plain_result("仅 AstrBot 管理员可以设置合并发送。")
                return
            store = self.quota_service.store
            if session not in store.global_sessions:
                yield event.plain_result("请先在当前会话执行 /额度 全局订阅。")
                return
            if args and (len(args) != 1 or args[0] not in {"始终", "自动", "状态"}):
                yield event.plain_result("用法：/额度 合并发送 始终|自动|状态")
                return
            if args and args[0] != "状态":
                try:
                    store.set_forward_single(session, args[0] == "始终")
                except (OSError, ValueError) as exc:
                    logger.error(f"合并发送设置保存失败（{type(exc).__name__}）")
                    yield event.plain_result("设置未保存，请管理员检查插件数据目录。")
                    return
            yield event.plain_result(
                "合并发送：始终。单条情报也优先使用 QQ 转发卡片，不支持时改发文本。"
                if session in store.forward_single
                else "合并发送：自动。单条发普通消息，多条合并。"
            )
            return
        if action in {"全局订阅", "global-on", "全局退订", "global-off"}:
            if not event.is_admin():
                yield event.plain_result("仅 AstrBot 管理员可以为会话管理全局重置订阅。")
                return
            enabled = action in {"全局订阅", "global-on"}
            try:
                self.quota_service.store.set_global_subscription(session, enabled)
            except (OSError, ValueError) as exc:
                logger.error(f"全局订阅状态保存失败（{type(exc).__name__}）")
                yield event.plain_result("订阅变更未保存，请管理员检查订阅数量和插件数据目录。")
                return
            yield event.plain_result(
                "已订阅公开的一次性全局重置提醒。仅推送有完成报告和证据的全体重置；同轮多条自动合并。"
                if enabled
                else "已取消当前会话的全局重置提醒。"
            )
            return
        if action in {"五小时设置", "5h-set", "5h设置"}:
            if not event.is_private_chat():
                yield event.plain_result("五小时额度提醒仅允许在私聊中设置。")
                return
            if len(args) not in {2, 3}:
                yield event.plain_result(
                    "用法：/额度 五小时设置 <工具名> <最近刷新时间ISO> [提前分钟]"
                )
                return
            try:
                advance = _valid_advance_minutes(args[2]) if len(args) == 3 else 30
                self.quota_service.store.set_five_hour_reminder(session, args[0], args[1], advance)
            except ValueError as exc:
                yield event.plain_result(str(exc))
                return
            yield event.plain_result(
                f"已保存 {args[0]} 的五小时刷新提醒。"
                f"以你填写的时间为锚点，每 5 小时推算，提前 {advance} 分钟私聊提醒；不是实时额度。"
            )
            return
        if action in {"五小时列表", "5h-list", "5h列表"}:
            if not event.is_private_chat():
                yield event.plain_result("五小时额度提醒只允许在私聊中查看。")
                return
            reminders = self.quota_service.store.list_five_hour_reminders(session)
            if not reminders:
                yield event.plain_result(
                    "还没有五小时刷新提醒。用 /额度 五小时设置 <工具名> <最近刷新时间ISO> 创建。"
                )
                return
            lines = ["你的五小时刷新提醒（仅私聊可见）："]
            for item in reminders:
                next_refresh = self.quota_service.store.next_five_hour_refresh(item)
                lines.append(
                    f"- {item['provider']}：下次预计 {next_refresh} UTC；"
                    f"提前 {item['advance_minutes']} 分钟；锚点 {item['anchor_at']} UTC"
                )
            yield event.plain_result("\n".join(lines))
            return
        if action in {"五小时删除", "5h-remove", "5h删除"}:
            if not event.is_private_chat():
                yield event.plain_result("五小时额度提醒只允许在私聊中删除。")
                return
            if len(args) != 1:
                yield event.plain_result("用法：/额度 五小时删除 <工具名>")
                return
            removed = self.quota_service.store.remove_five_hour_reminder(session, args[0])
            yield event.plain_result(
                "已删除该工具的五小时刷新提醒。" if removed else "没有找到该工具的五小时刷新提醒。"
            )
            return
        if action in {"设置", "set"}:
            if not event.is_private_chat():
                yield event.plain_result("个人额度仅允许在私聊中设置，避免群成员之间泄露个人估算。")
                return
            if len(args) not in {2, 3}:
                yield event.plain_result(
                    "用法：/额度 设置 <工具名> <重置时间ISO> [重置前剩余百分比]"
                )
                return
            try:
                estimate = _valid_percent(args[2]) if len(args) == 3 else None
                self.quota_service.store.set_reminder(session, args[0], args[1], estimate)
            except ValueError as exc:
                yield event.plain_result(str(exc))
                return
            yield event.plain_result(
                f"已保存 {args[0]} 的个人重置提醒。"
                "时间按 ISO 时区解析；额度百分比只是你填的估算，不会声称是实时数据。"
            )
            return
        if action in {"列表", "list"}:
            if not event.is_private_chat():
                yield event.plain_result("个人额度提醒只允许在私聊中查看。")
                return
            reminders = self.quota_service.store.list_reminders(session)
            if not reminders:
                yield event.plain_result(
                    "还没有个人提醒。用 /额度 设置 <工具名> <带时区的时间ISO> 创建。"
                )
                return
            lines = ["你的个人额度提醒（仅私聊可见）："]
            for item in reminders:
                estimate = (
                    "未填估算"
                    if item["estimate_percent"] is None
                    else f"重置前剩余估算 {item['estimate_percent']}%"
                )
                lines.append(f"- {item['provider']}：{item['reset_at']} UTC；{estimate}")
            yield event.plain_result("\n".join(lines))
            return
        if action in {"删除", "remove"}:
            if not event.is_private_chat():
                yield event.plain_result("个人额度提醒只允许在私聊中删除。")
                return
            if len(args) != 1:
                yield event.plain_result("用法：/额度 删除 <工具名>")
                return
            removed = self.quota_service.store.remove_reminder(session, args[0])
            yield event.plain_result(
                "已删除该个人提醒。" if removed else "没有找到该工具的个人提醒。"
            )
            return
        yield event.plain_result(HELP)

    async def _read_usage(self, event: AstrMessageEvent, name: str, reader) -> str:
        if not event.is_private_chat():
            return "为保护个人用量，此工具只允许在私聊中使用。"
        if not event.is_admin():
            return "仅 AstrBot 管理员可以查询部署机器的本地用量。"
        if self._stopping:
            return "插件正在停止，无法查询本机用量。"

        async def read() -> str:
            try:
                return await asyncio.to_thread(reader)
            except Exception as exc:
                logger.warning(f"本机用量读取失败（{type(exc).__name__}）")
                return "本机用量读取失败，请检查路径和文件权限。"
            finally:
                self._usage_tasks.pop(name, None)

        task = self._usage_tasks.get(name)
        if task is None:
            task = asyncio.create_task(read(), name=f"link-guard-usage-{name}")
            self._usage_tasks[name] = task
        # 单次对话取消时，保留其他授权调用正在等待的读取。
        return await asyncio.shield(task)

    @filter.llm_tool(name="get_antigravity_usage")
    async def get_antigravity_usage(self, event: AstrMessageEvent) -> str:
        """仅管理员私聊：查询部署机器的 Antigravity 历史配额快照，并非实时余额。"""
        return await self._read_usage(event, "antigravity", antigravity_usage_snapshot)

    @filter.llm_tool(name="get_codex_usage")
    async def get_codex_usage(self, event: AstrMessageEvent) -> str:
        """仅管理员私聊：查询部署机器的 Codex 线程统计与历史限额，不能推算账户余额。"""
        return await self._read_usage(event, "codex", codex_usage_snapshot)

    @filter.on_llm_response()
    async def on_llm_response(self, event: AstrMessageEvent, response):
        if self._is_enabled(event):
            sanitize_llm_response(response)

    @filter.on_decorating_result()
    async def on_decorating_result(self, event: AstrMessageEvent):
        if not self._is_enabled(event):
            return
        result = event.get_result()
        if result is not None:
            sanitize_chain(getattr(result, "chain", None))
