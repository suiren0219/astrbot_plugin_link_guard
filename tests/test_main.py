import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_link_guard import main
from astrbot_plugin_link_guard.reset_feed import ResetFeed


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


def test_reset_notice_from_both_trackers_reaches_each_session_once(tmp_path, monkeypatch) -> None:
    url = "https://x.com/example/status/42"
    quote = (
        "Resetting Gemini quota on Antigravity🎅 Your weekly refresh time is unchanged. "
        "Happy holidays everyone ❤️"
    )
    release = {
        "name": "Antigravity usage limit · Hard reset confirmed · Dec 24, 2026",
        "published_at": "2026-12-24T22:51:00Z",
        "body": (
            "**Hard reset confirmed.** Check your account to see when your limits update.\n\n"
            f"> {quote}\n>\n> — @example · Dec 24, 2026, 22:51 UTC · [Original post]({url})\n"
            "- Type: Hard reset\n- This reset " + "more text " * 60
        ),
    }
    source = {"author": "example", "url": url}
    radar = ResetFeed._parse_radarultra(
        [release], "https://api.github.com/repos/radarultra/usage-limit-resets/releases"
    )
    agy = ResetFeed._parse_agyresets(
        {
            "data": [
                {
                    "text": quote,
                    "plans": ["all"],
                    "source": source,
                    "sources": [dict(source, role="primary")],
                }
            ]
        }
    )
    (event,) = ResetFeed._deduplicate(radar + agy)
    sessions = ["platform:bot:GroupMessage:1", "platform:bot:GroupMessage:2"]
    sent = []

    async def capture(session, chain):
        sent.append((session, chain.parts[0]))
        return True

    async def fetch():
        return [event]

    async def run():
        plugin = prepare_plugin(tmp_path, monkeypatch)
        plugin.context.send_message = capture
        await plugin.initialize()
        try:
            service = plugin.quota_service
            await service.check_now()
            service.store.merge_events([{"event_id": "baseline"}], baseline=True)
            service.store.global_sessions.update(sessions)
            plugin.store.set_enabled(sessions[0], True)
            monkeypatch.setattr(service.feed, "fetch", fetch)
            for _ in range(2):
                assert (await service.check_now())["ok"]
            stored = service.store.events[event["event_id"]]
            assert stored["notified"] and len(stored["evidence"]) == 4
            assert "[Original post]" in stored["summary"]
        finally:
            await plugin.terminate()

    asyncio.run(run())
    assert sorted(session for session, _ in sent) == sessions
    assert sent[0][1] == sent[1][1]
    text = sent[0][1]
    assert text.count("hxxps://x[.]com/example/status/42") == 1
    assert text.count("hxxps://agyresets[.]com/") == 1
    assert text.count("/status/42") == 1 and "[[.]]" not in text and "https://" not in text
    assert text.startswith(
        "【Antigravity】临时额度重置\n"
        "全体用户 · 追踪站已确认\n"
        "记录时间：2026-12-25 06:51（北京时间）\n\n"
    )
    assert "usage limit" not in text and "范围：all" not in text
    assert "来源：RadarUltra、AGY Resets（同一原帖）\n原帖：" in text
    assert "署名：AGY Resets · hxxps://agyresets[.]com/" in text
    assert f"说明：{quote}\n" in text
    assert text.endswith("实际额度以个人账户为准。")
    assert "**" not in text and "[Original post]" not in text and "- Type:" not in text


@pytest.fixture
def forward_components(monkeypatch):
    import sys
    from dataclasses import dataclass
    from types import ModuleType

    @dataclass
    class Node:
        name: str
        uin: str
        content: list

    @dataclass
    class Nodes:
        nodes: list

    components = ModuleType("astrbot.api.message_components")
    components.Plain = Plain
    components.Node = Node
    components.Nodes = Nodes
    monkeypatch.setitem(sys.modules, components.__name__, components)
    return components


@pytest.mark.parametrize("kind", ["GroupMessage", "FriendMessage"])
def test_onebot_batch_is_one_forward_and_does_not_include_private_reminders(
    tmp_path, monkeypatch, forward_components, kind
) -> None:
    session = f"custom-adapter:{kind}:10001"
    private = "custom-adapter:FriendMessage:99999"
    sent = []
    actions = []

    async def call_action(action):
        actions.append(action)
        return {"user_id": 12345, "nickname": "不可展示"}

    async def capture(umo, chain):
        sent.append((umo, chain))
        return True

    async def fetch():
        return ResetFeed._deduplicate(
            ResetFeed._parse_agyresets(
                {
                    "data": [
                        {
                            "text": f"第{i}次刷新 https://example.com/{i}",
                            "plans": ["all"],
                            "source": {"url": f"https://x.com/example/status/{i}"},
                            "observed_at": f"2026-12-2{i}T00:00:00Z",
                        }
                        for i in (1, 2)
                    ]
                }
            )
        )

    async def run():
        plugin = prepare_plugin(tmp_path, monkeypatch)
        adapter = SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp"),
            get_client=lambda: SimpleNamespace(call_action=call_action),
        )
        plugin.context.get_platform_inst = {"custom-adapter": adapter}.get
        plugin.context.send_message = capture
        await plugin.initialize()
        try:
            service = plugin.quota_service
            await service.check_now()
            service.store.merge_events([{"event_id": "baseline"}], baseline=True)
            service.store.set_global_subscription(session, True)
            plugin.store.set_enabled(session, True)
            service.store.set_reminder(private, "仅限私聊", "2026-01-01T00:00Z", 17)
            monkeypatch.setattr(service.feed, "fetch", fetch)
            for _ in range(2):
                assert (await service.check_now())["ok"]
            assert not service.store.pending_global
            assert await service.send_due_reminders() == 1
        finally:
            await plugin.terminate()

    asyncio.run(run())
    assert actions == ["get_login_info"]
    assert [target for target, _ in sent] == [session, private]
    (forward,) = sent[0][1].chain
    assert isinstance(forward, forward_components.Nodes) and len(forward.nodes) == 2
    for i, node in enumerate(forward.nodes, 1):
        assert node.name == "额度重置情报" and node.uin == "12345"
        (part,) = node.content
        assert isinstance(part, Plain) and f"第{i}次刷新" in part.text
        assert part.text.startswith(f"{i}/2 【Antigravity】临时额度重置\n")
        assert f"记录时间：2026-12-2{i} 08:00（北京时间）" in part.text
        assert "套餐范围：all" not in part.text
        assert ("实际额度以个人账户为准。" in part.text) == (i == 2)
        assert f"hxxps://example[.]com/{i}" in part.text and "[[.]]" not in part.text
        assert "仅限私聊" not in part.text and "不可展示" not in part.text
    assert "仅限私聊" in sent[1][1].parts[0]


@pytest.mark.parametrize("mode", ["other", "missing", "invalid", "timeout", "unsubscribed"])
def test_forward_unavailable_sends_one_text_unless_unsubscribed(
    tmp_path, monkeypatch, forward_components, mode
) -> None:
    session = "my-adapter:GroupMessage:42"
    sent = []
    actions = []
    plugin = prepare_plugin(tmp_path, monkeypatch)

    async def call_action(action):
        actions.append(action)
        if mode == "timeout":
            raise TimeoutError
        if mode == "unsubscribed":
            plugin.quota_service.store.set_global_subscription(session, False)
            return {"user_id": 12345}
        return {"user_id": "invalid"}

    async def capture(umo, chain):
        sent.append((umo, chain.parts))
        return True

    async def run():
        adapter = SimpleNamespace(
            meta=lambda: SimpleNamespace(name="webchat" if mode == "other" else "aiocqhttp"),
            get_client=lambda: SimpleNamespace(call_action=call_action),
        )
        plugin.context.get_platform_inst = lambda _: None if mode == "missing" else adapter
        plugin.context.send_message = capture
        await plugin.initialize()
        try:
            plugin.quota_service.store.set_global_subscription(session, True)
            plugin.store.set_enabled(session, True)
            accepted = await plugin._send_batch(session, ["A https://example.com", "B"])
            assert accepted == (mode != "unsubscribed")
        finally:
            await plugin.terminate()

    asyncio.run(run())
    assert actions == ([] if mode in {"other", "missing"} else ["get_login_info"])
    assert sent == ([] if mode == "unsubscribed" else [(session, ["A hxxps://example[.]com\n\nB"])])


@pytest.mark.parametrize("platform", ["aiocqhttp", "webchat"])
def test_single_notice_forwarding_is_opt_in_and_session_local(
    tmp_path, monkeypatch, forward_components, platform
) -> None:
    session = "qq:GroupMessage:1"
    other = "qq:GroupMessage:2"
    sent = {}
    actions = []

    async def command(plugin, mode, admin=True):
        event = FakeEvent(session, message=f"/额度 合并发送 {mode}", admin=admin)
        return (await collect(plugin.quota_command(event)))[0]

    async def call_action(action):
        actions.append(action)
        return {"user_id": 12345}

    async def capture(umo, chain):
        assert umo not in sent
        sent[umo] = chain
        return True

    async def fetch():
        return ResetFeed._deduplicate(
            ResetFeed._parse_agyresets(
                {
                    "data": [
                        {
                            "text": "本周刷新时间不变。",
                            "plans": ["all"],
                            "source": {"url": "https://x.com/example/status/42"},
                        }
                    ]
                }
            )
        )

    async def run():
        plugin = prepare_plugin(tmp_path, monkeypatch)
        await plugin.initialize()
        try:
            store = plugin.quota_service.store
            assert "全局订阅" in await command(plugin, "始终")
            store.set_global_subscription(session, True)
            store.set_global_subscription(other, True)
            assert "管理员" in await command(plugin, "始终", admin=False)
            assert "自动" in await command(plugin, "状态")
            assert "用法" in await command(plugin, "未知模式")
            assert "始终" in await command(plugin, "始终")
            store.merge_events([{"event_id": "baseline"}], baseline=True)
        finally:
            await plugin.terminate()

        plugin = prepare_plugin(tmp_path, monkeypatch)
        adapter = SimpleNamespace(
            meta=lambda: SimpleNamespace(name=platform),
            get_client=lambda: SimpleNamespace(call_action=call_action),
        )
        plugin.context.get_platform_inst = {"qq": adapter}.get
        plugin.context.send_message = capture
        await plugin.initialize()
        try:
            service = plugin.quota_service
            await service.check_now()
            assert "始终" in await command(plugin, "状态")
            assert session not in str(service.snapshot())
            monkeypatch.setattr(service.feed, "fetch", fetch)
            for _ in range(2):
                assert (await service.check_now())["ok"]
            assert not service.store.pending_global
            assert "自动" in await command(plugin, "自动")
            assert "始终" in await command(plugin, "始终")
            service.store.set_global_subscription(session, False)
            service.store.set_global_subscription(session, True)
            assert "自动" in await command(plugin, "状态")
        finally:
            await plugin.terminate()

    asyncio.run(run())
    assert set(sent) == {session, other}
    (plain,) = sent[other].parts
    assert plain.startswith("【Antigravity】") and plain.count("/status/42") == 1
    if platform == "aiocqhttp":
        assert actions == ["get_login_info"]
        (forward,) = sent[session].chain
        assert isinstance(forward, forward_components.Nodes)
        body, sources = [node.content[0].text for node in forward.nodes]
        assert "本周刷新时间不变。" in body and "来源：" not in body
        assert sources.startswith("来源：") and "hxxps://x[.]com/example/status/42" in sources
        assert f"{body}\n\n{sources}" == plain
    else:
        assert not actions and sent[session].parts == [plain]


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
