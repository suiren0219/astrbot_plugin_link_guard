import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_link_guard import main


class Plain:
    type = "Plain"

    def __init__(self, text: str):
        self.text = text


class FakeFeed:
    async def fetch(self):
        return []

    async def close(self):
        return None


class FakeEvent:
    def __init__(
        self,
        session: str,
        message: str = "链接净化 开启",
        admin: bool = True,
        private: bool = False,
    ):
        self.unified_msg_origin = session
        self.message_str = message
        self.admin = admin
        self.private = private
        self.stopped = False

    def stop_event(self):
        self.stopped = True

    def is_admin(self) -> bool:
        return self.admin

    def is_private_chat(self) -> bool:
        return self.private

    def plain_result(self, text: str) -> str:
        return text


async def collect(generator) -> list[str]:
    return [item async for item in generator]


def prepare_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main.StarTools, "get_data_dir", lambda _name: tmp_path)
    monkeypatch.setattr(main, "ResetFeed", FakeFeed)
    return main.LinkGuard(SimpleNamespace(send_message=None))


def test_admin_toggles_only_the_current_session_and_filters_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()

        event = FakeEvent("platform:bot:GroupMessage:123")
        assert await collect(plugin.link_guard(event)) == ["已为当前会话开启链接净化。"]
        assert event.stopped

        plain = Plain("访问 https://example.com")
        result = SimpleNamespace(chain=[plain])
        await plugin.on_decorating_result(
            SimpleNamespace(unified_msg_origin=event.unified_msg_origin, get_result=lambda: result)
        )
        assert plain.text == "访问 hxxps://example[.]com"

        other = Plain("example.org")
        other_result = SimpleNamespace(chain=[other])
        await plugin.on_decorating_result(
            SimpleNamespace(
                unified_msg_origin="platform:bot:GroupMessage:456",
                get_result=lambda: other_result,
            )
        )
        assert other.text == "example.org"
        await plugin.terminate()

    asyncio.run(run())


def test_non_admin_cannot_change_session_state(tmp_path: Path, monkeypatch) -> None:
    async def run() -> None:
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()

        event = FakeEvent("platform:bot:GroupMessage:123", admin=False)
        assert await collect(plugin.link_guard(event)) == [
            "仅 AstrBot 管理员可以管理当前会话的链接净化。"
        ]
        assert not plugin.store.is_enabled(event.unified_msg_origin)
        await plugin.terminate()

    asyncio.run(run())


def test_llm_response_is_sanitized_for_enabled_session(tmp_path: Path, monkeypatch) -> None:
    async def run() -> None:
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()
        session = "platform:bot:GroupMessage:123"
        plugin.store.set_enabled(session, True)

        response = SimpleNamespace(completion_text="https://example.com", result_chain=[])
        await plugin.on_llm_response(SimpleNamespace(unified_msg_origin=session), response)
        assert response.completion_text == "hxxps://example[.]com"
        await plugin.terminate()

    asyncio.run(run())


def test_personal_reminder_only_in_private_chat(tmp_path: Path, monkeypatch) -> None:
    async def run() -> None:
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()

        group = FakeEvent(
            "platform:bot:GroupMessage:1", message="/额度 设置 Cursor 2026-12-31T09:30+08:00 40"
        )
        replies = await collect(plugin.quota_command(group))
        assert "仅允许在私聊" in replies[0]
        assert group.stopped

        private = FakeEvent(
            "platform:bot:FriendMessage:9",
            message="/额度 设置 Cursor 2026-12-31T09:30+08:00 40",
            private=True,
        )
        replies = await collect(plugin.quota_command(private))
        assert "已保存 Cursor 的个人重置提醒" in replies[0]
        reminders = plugin.quota_service.store.list_reminders(private.unified_msg_origin)
        assert reminders[0]["provider"] == "Cursor"
        assert reminders[0]["estimate_percent"] == 40
        await plugin.terminate()

    asyncio.run(run())


def test_admin_controls_global_subscription(tmp_path: Path, monkeypatch) -> None:
    async def run() -> None:
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()
        session = "platform:bot:GroupMessage:7"

        member = FakeEvent(session, message="/额度 全局订阅", admin=False)
        assert "仅 AstrBot 管理员" in (await collect(plugin.quota_command(member)))[0]
        assert not plugin.quota_service.store.global_sessions

        admin = FakeEvent(session, message="/额度 全局订阅")
        assert "已订阅公开的一次性全局重置提醒" in (await collect(plugin.quota_command(admin)))[0]
        assert plugin.quota_service.store.global_sessions == {session}

        off = FakeEvent(session, message="/额度 全局退订")
        assert "已取消当前会话" in (await collect(plugin.quota_command(off)))[0]
        assert not plugin.quota_service.store.global_sessions
        await plugin.terminate()

    asyncio.run(run())
