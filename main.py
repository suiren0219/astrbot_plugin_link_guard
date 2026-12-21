from __future__ import annotations

from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .messages import sanitize_chain, sanitize_llm_response
from .state import SessionStore, valid_session

PLUGIN_NAME = "astrbot_plugin_link_guard"
HELP = """会话链接净化
/链接净化 开启 — 为当前会话开启
/链接净化 关闭 — 为当前会话关闭
/链接净化 状态 — 查看当前会话状态
别名：/linkguard
仅 AstrBot 管理员可以切换。"""


class LinkGuard(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.store: SessionStore | None = None

    async def initialize(self) -> None:
        data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        store = SessionStore(data_dir / "sessions.json")
        try:
            store.load()
        except Exception as exc:
            logger.error(f"会话链接净化配置读取失败（{type(exc).__name__}）")
            raise
        self.store = store
        logger.info("会话链接净化已加载")

    async def terminate(self) -> None:
        self.store = None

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
