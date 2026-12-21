import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_link_guard import main


class Plain:
    type = "Plain"

    def __init__(self, text: str):
        self.text = text


class FakeEvent:
    def __init__(self, session: str, message: str = "链接净化 开启", admin: bool = True):
        self.unified_msg_origin = session
        self.message_str = message
        self.admin = admin
        self.stopped = False

    def stop_event(self):
        self.stopped = True

    def is_admin(self) -> bool:
        return self.admin

    def plain_result(self, text: str) -> str:
        return text


async def collect(generator) -> list[str]:
    return [item async for item in generator]


def test_admin_toggles_only_the_current_session_and_filters_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        monkeypatch.setattr(main.StarTools, "get_data_dir", lambda _name: tmp_path)
        plugin = main.LinkGuard(SimpleNamespace())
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
        monkeypatch.setattr(main.StarTools, "get_data_dir", lambda _name: tmp_path)
        plugin = main.LinkGuard(SimpleNamespace())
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
        monkeypatch.setattr(main.StarTools, "get_data_dir", lambda _name: tmp_path)
        plugin = main.LinkGuard(SimpleNamespace())
        await plugin.initialize()
        session = "platform:bot:GroupMessage:123"
        plugin.store.set_enabled(session, True)

        response = SimpleNamespace(completion_text="https://example.com", result_chain=[])
        await plugin.on_llm_response(SimpleNamespace(unified_msg_origin=session), response)
        assert response.completion_text == "hxxps://example[.]com"
        await plugin.terminate()

    asyncio.run(run())
