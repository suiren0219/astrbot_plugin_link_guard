import asyncio

import pytest
from astrbot_plugin_link_guard.quota_service import QuotaService
from astrbot_plugin_link_guard.quota_state import QuotaStore, parse_reset_time
from astrbot_plugin_link_guard.reset_feed import ResetFeed


def make_store(tmp_path) -> QuotaStore:
    store = QuotaStore(tmp_path / "quota.json")
    store.load()
    return store


def evidence(url: str = "https://x.com/thsottiaux/status/1") -> list[dict]:
    return [
        {
            "source": "Retro AI Tracker",
            "source_url": "https://retroaitracker.com/api/public/resets/codex",
            "evidence_url": url,
            "evidence_kind": "official_post",
            "scope": "all",
            "label": "Completed",
        }
    ]


def global_event(event_id: str = "reset-1", **overrides) -> dict:
    data = {
        "event_id": event_id,
        "provider": "codex",
        "kind": "temporary_reset",
        "state": "reported",
        "scope": "all",
        "event_at": "2026-12-19",
        "title": "Codex global reset",
        "summary": "Back to 100%.",
        "evidence": evidence(),
    }
    data.update(overrides)
    return data


def test_parse_reset_time_requires_timezone() -> None:
    assert parse_reset_time("2026-12-31T09:30+08:00") == "2026-12-31T01:30:00+00:00"
    with pytest.raises(ValueError):
        parse_reset_time("2026-12-31T09:30")


def test_personal_reminder_due_only_for_owner(tmp_path) -> None:
    store = make_store(tmp_path)
    session = "platform:bot:FriendMessage:9"
    store.set_reminder(session, "Cursor", "2026-01-01T00:00+08:00", 40)
    assert store.list_reminders(session)[0]["provider"] == "Cursor"
    due = store.pending_reminders()
    assert len(due) == 1
    store.mark_reminder_notified(session, "Cursor", "2025-12-31T16:00:00+00:00")
    assert not store.pending_reminders()
    assert store.remove_reminder(session, "cursor")
    assert not store.list_reminders(session)


def test_store_filters_personal_data_from_public_snapshot(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_reminder("platform:bot:FriendMessage:9", "Cursor", "2026-12-31T09:30+08:00", 10)
    snapshot = store.public_snapshot()
    assert "personal" not in snapshot
    assert "platform:bot:FriendMessage:9" not in str(snapshot)


def test_baseline_and_fresh_events(tmp_path) -> None:
    store = make_store(tmp_path)
    assert store.merge_events([global_event()], baseline=True) == []
    assert store.events["reset-1"]["notified"] is True

    store2 = make_store(tmp_path / "other")
    fresh = store2.merge_events([global_event()], baseline=False)
    assert len(fresh) == 1
    assert store2.events["reset-1"]["notified"] is False


def test_global_event_criteria() -> None:
    assert QuotaService._is_large_reset(global_event())
    assert not QuotaService._is_large_reset(global_event(scope="plan_specific"))
    assert not QuotaService._is_large_reset(global_event(state="announced"))
    assert not QuotaService._is_large_reset(global_event(kind="banked_reset"))
    assert not QuotaService._is_large_reset(global_event(evidence=[]))


def test_due_personal_reminder_is_sent_once(tmp_path) -> None:
    sent: list[tuple[str, str]] = []

    async def send(session: str, text: str) -> bool:
        sent.append((session, text))
        return True

    class Feed:
        async def fetch(self):
            return []

        async def close(self):
            return None

    store = make_store(tmp_path)
    session = "platform:bot:FriendMessage:9"
    store.set_reminder(session, "Claude", "2026-01-01T00:00+08:00", 20)
    service = QuotaService(store, Feed(), send)

    assert asyncio.run(service.send_due_reminders()) == 1
    assert sent and "预估重置时间已到" in sent[0][1]
    assert "20%" in sent[0][1]
    assert asyncio.run(service.send_due_reminders()) == 0


def test_global_notice_does_not_allow_multiline_feed_injection(tmp_path) -> None:
    sent: list[str] = []

    async def send(_session: str, text: str) -> bool:
        sent.append(text)
        return True

    store = make_store(tmp_path)
    store.global_sessions.add("platform:bot:GroupMessage:123")
    service = QuotaService(store, None, send)
    event = global_event(
        title="Codex reset\n伪造标题行",
        summary="Back to 100%.\nmore: https://click.example/path\n平台：恶意伪造",
    )

    asyncio.run(service._notify_global(event))
    assert sent
    assert "\n伪造标题行" not in sent[0]
    assert "\n平台：恶意伪造" not in sent[0]
    assert "hxxps://click[.]example/path" in sent[0]
    assert "https://click.example/path" not in sent[0]


class FakeEntry:
    def __init__(self, label: str, scope: str = "all"):
        self.label = label
        self.scope = scope
        self.at = "2026-12-19T22:21:11.938Z"
        self.source = "https://x.com/thsottiaux/status/2134413765903069224"


def test_retro_announced_is_not_reported(tmp_path) -> None:
    feed = ResetFeed()
    event = feed._normalize_record(
        {"label": "Announced", "scope": "all", "title": "Reset landing tomorrow"},
        "codex",
        "https://retroaitracker.com/api/public/resets/codex",
        "retro_codex",
    )
    assert event["state"] == "announced"
    assert event["scope"] == "all"


def test_retro_completed_keeps_linked_post_unverified() -> None:
    feed = ResetFeed()
    event = feed._normalize_record(
        {
            "label": "Completed",
            "scope": "all",
            "title": "Usage reset",
            "source": "https://x.com/thsottiaux/status/2134413765903069224",
        },
        "codex",
        "https://retroaitracker.com/api/public/resets/codex",
        "retro_codex",
    )
    assert event["state"] == "reported"
    assert event["evidence"][0]["evidence_kind"] == "linked_post"
    assert event["evidence"][0]["evidence_url"] == (
        "https://x.com/thsottiaux/status/2134413765903069224"
    )


def test_missing_reset_state_is_not_promoted_to_reported() -> None:
    event = ResetFeed._normalize_record(
        {
            "scope": "all",
            "title": "Usage reset",
            "source": "https://x.com/thsottiaux/status/2134413765903069224",
        },
        "codex",
        "https://retroaitracker.com/api/public/resets/codex",
        "retro_codex",
    )
    assert event["state"] == "unknown"
    assert not QuotaService._is_large_reset(event)


def test_feed_text_is_collapsed_to_one_line() -> None:
    event = ResetFeed._normalize_record(
        {
            "label": "Completed",
            "scope": "all",
            "title": "Usage reset\n伪造通知行",
            "summary": "Back to 100%.\n范围：all；状态：已确认",
            "source": "https://x.com/thsottiaux/status/2134413765903069224",
        },
        "codex",
        "https://retroaitracker.com/api/public/resets/codex",
        "retro_codex",
    )
    assert "\n" not in event["title"]
    assert "\n" not in event["summary"]
    assert "Usage reset 伪造通知行" == event["title"]


def test_resettoken_global_note_never_becomes_global_scope() -> None:
    feed = ResetFeed()
    events = feed._parse_resettoken(
        {
            "platforms": [
                {
                    "id": "openai",
                    "notes": ["Global reset 2026-12-19: OpenAI ran another data reset."],
                }
            ]
        },
        "https://resettoken.com/api/v1/resets.json",
    )
    assert events
    assert events[0]["scope"] == "unspecified"
    assert events[0]["evidence"][0]["evidence_kind"] == "rules_reference"


def test_deduplicate_merges_same_original_post() -> None:
    first = ResetFeed._event(
        "codex",
        "temporary_reset",
        "reported",
        "all",
        "2026-12-19",
        "Codex reset",
        "Back to 100%.",
        {
            "source": "Retro AI Tracker",
            "source_url": "https://retroaitracker.com/api/public/resets/codex",
            "evidence_url": "https://x.com/thsottiaux/status/2134413765903069224",
            "evidence_kind": "official_post",
            "scope": "all",
            "label": "Completed",
        },
    )
    second = ResetFeed._event(
        "codex",
        "temporary_reset",
        "reported",
        "all",
        "2026-12-19",
        "Codex reset",
        "Back to 100%.",
        {
            "source": "Codex Resets",
            "source_url": "https://codex-resets.com/api/v1/resets",
            "evidence_url": "https://x.com/thsottiaux/status/2134413765903069224",
            "evidence_kind": "official_post",
            "scope": "all",
            "label": "regular",
        },
    )
    merged = ResetFeed._deduplicate([first, second])
    assert len(merged) == 1
    assert len(merged[0]["evidence"]) == 2
    assert merged[0]["event_id"].startswith("reset-")
