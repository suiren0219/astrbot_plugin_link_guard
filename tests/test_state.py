import json

import pytest
from astrbot_plugin_link_guard.state import SessionStore, valid_session


def test_persists_enabled_sessions_atomically(tmp_path) -> None:
    path = tmp_path / "state" / "sessions.json"
    store = SessionStore(path)
    store.set_enabled("aiocqhttp:bot:GroupMessage:123", True)

    loaded = SessionStore(path)
    loaded.load()
    assert loaded.is_enabled("aiocqhttp:bot:GroupMessage:123")

    loaded.set_enabled("aiocqhttp:bot:GroupMessage:123", False)
    assert not loaded.is_enabled("aiocqhttp:bot:GroupMessage:123")
    assert list(path.parent.glob(".link-guard-*.tmp")) == []


def test_rejects_corrupt_state_without_overwriting(tmp_path) -> None:
    path = tmp_path / "sessions.json"
    path.write_text("{bad", encoding="utf-8")
    store = SessionStore(path)

    with pytest.raises(json.JSONDecodeError):
        store.load()
    assert path.read_text(encoding="utf-8") == "{bad"


def test_rejects_invalid_session_values() -> None:
    assert valid_session("platform:bot:GroupMessage:123")
    assert not valid_session("")
    assert not valid_session("group\n123")
