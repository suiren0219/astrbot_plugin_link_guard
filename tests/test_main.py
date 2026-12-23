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


def test_five_hour_reminder_only_in_private_chat(tmp_path: Path, monkeypatch) -> None:
    async def run() -> None:
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()

        group = FakeEvent(
            "platform:bot:GroupMessage:1",
            message="/额度 五小时设置 Claude 2026-12-22T08:00+08:00 30",
        )
        assert "仅允许在私聊" in (await collect(plugin.quota_command(group)))[0]

        private = FakeEvent(
            "platform:bot:FriendMessage:9",
            message="/额度 五小时设置 Claude 2026-12-22T08:00+08:00 30",
            private=True,
        )
        reply = (await collect(plugin.quota_command(private)))[0]
        assert "已保存 Claude 的五小时刷新提醒" in reply
        reminders = plugin.quota_service.store.list_five_hour_reminders(private.unified_msg_origin)
        assert reminders[0]["advance_minutes"] == 30

        listed = (
            await collect(
                plugin.quota_command(
                    FakeEvent(
                        private.unified_msg_origin,
                        message="/额度 五小时列表",
                        private=True,
                    )
                )
            )
        )[0]
        assert "下次预计" in listed
        await plugin.terminate()

    asyncio.run(run())


def test_agent_usage_tool_is_private_only_and_reads_local_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    import json

    import astrbot_plugin_link_guard.main as plugin_main
    from astrbot_plugin_link_guard.antigravity_usage import usage_snapshot

    source = tmp_path / "accounts.json"
    source.write_text(
        json.dumps(
            {
                "accounts": {
                    "private@example.test": {
                        "privateMetadata": "not-for-agent",
                        "quotaSnapshot": {
                            "planTierName": "Google AI Pro",
                            "pools": [{"remainingFraction": 0.5}],
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(plugin_main, "antigravity_usage_snapshot", lambda: usage_snapshot(source))
    plugin = prepare_plugin(tmp_path, monkeypatch)

    private = asyncio.run(plugin.get_antigravity_usage(FakeEvent("private", private=True)))
    group = asyncio.run(plugin.get_antigravity_usage(FakeEvent("group", private=False)))

    assert "剩余 50.0%" in private
    assert "private@example.test" not in private
    assert "not-for-agent" not in private
    assert "只允许在私聊" in group


def test_codex_usage_tool_is_private_only(tmp_path: Path, monkeypatch) -> None:
    import astrbot_plugin_link_guard.main as plugin_main

    monkeypatch.setattr(plugin_main, "codex_usage_snapshot", lambda: "Codex 本地用量：2,000 token")
    plugin = prepare_plugin(tmp_path, monkeypatch)

    private = asyncio.run(plugin.get_codex_usage(FakeEvent("private", private=True)))
    group = asyncio.run(plugin.get_codex_usage(FakeEvent("group", private=False)))

    assert private == "Codex 本地用量：2,000 token"
    assert "只允许在私聊" in group


@pytest.mark.parametrize("tool", ["codex", "antigravity"])
def test_usage_denied_before_read_and_concurrent_calls_share_work(
    tmp_path: Path, monkeypatch, tool: str
) -> None:
    import threading

    async def run() -> None:
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        calls = []

        def read():
            calls.append(threading.get_ident())
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(3):
                raise TimeoutError
            return "合成快照"

        monkeypatch.setattr(main, f"{tool}_usage_snapshot", read)
        plugin = prepare_plugin(tmp_path, monkeypatch)
        query = getattr(plugin, f"get_{tool}_usage")
        denied = FakeEvent("other", private=True, admin=False)
        assert "管理员" in await query(denied)
        assert "只允许在私聊" in await query(FakeEvent("group"))
        assert not calls
        admin = FakeEvent("owner", private=True)
        requests = [asyncio.create_task(query(admin)) for _ in range(12)]
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert "管理员" in await query(denied)
            requests[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await requests[0]
        finally:
            release.set()
        assert await asyncio.gather(*requests[1:]) == ["合成快照"] * 11
        assert len(calls) == 1 and calls[0] != threading.get_ident()
        assert await query(admin) == "合成快照"
        assert len(calls) == 2
        await plugin.terminate()
        assert "正在停止" in await query(admin)
        assert len(calls) == 2 and not plugin._usage_tasks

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
