from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest
from astrbot_plugin_link_guard.quota_service import QuotaService
from astrbot_plugin_link_guard.quota_state import QuotaStore

SESSION = "platform:bot:FriendMessage:owner-1"
OTHER_SESSION = "platform:bot:FriendMessage:owner-2"
ANCHOR = "2026-01-01T00:00:00+00:00"
FIRST_REFRESH = "2026-01-01T05:00:00+00:00"
FIRST_REMINDER = datetime.fromisoformat(FIRST_REFRESH).timestamp() - 30 * 60
FIRST_REFRESH_TS = datetime.fromisoformat(FIRST_REFRESH).timestamp()


def make_store(tmp_path) -> QuotaStore:
    store = QuotaStore(tmp_path / "quota.json")
    store.load()
    return store


def test_version_one_data_without_rolling_reminders_still_loads(tmp_path) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({"version": 1}), encoding="utf-8")

    store = QuotaStore(path)
    store.load()

    assert store.list_five_hour_reminders(SESSION) == []
    assert store.pending_five_hour_reminders(0) == []


def test_equivalent_utc_offsets_normalize_and_persist(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", "2026-01-01T08:00:00+08:00")
    store.set_five_hour_reminder(SESSION, "Claude", "2026-01-01T00:00:00Z")

    reminders = store.list_five_hour_reminders(SESSION)
    assert len(reminders) == 1
    assert reminders[0]["anchor_at"] == ANCHOR
    assert reminders[0]["advance_minutes"] == 30

    loaded = QuotaStore(tmp_path / "quota.json")
    loaded.load()
    assert loaded.list_five_hour_reminders(SESSION) == reminders


def test_future_anchor_is_rejected(tmp_path) -> None:
    store = make_store(tmp_path)
    future = "2026-12-24T12:00:00+00:00"

    with pytest.raises(ValueError):
        store.set_five_hour_reminder(SESSION, "Claude", future)


@pytest.mark.parametrize("advance", [-1, 241, True, 30.0])
def test_advance_must_be_an_integer_in_supported_range(tmp_path, advance) -> None:
    store = make_store(tmp_path)

    with pytest.raises(ValueError):
        store.set_five_hour_reminder(SESSION, "Claude", ANCHOR, advance)


def test_anchor_must_include_timezone(tmp_path) -> None:
    store = make_store(tmp_path)

    with pytest.raises(ValueError):
        store.set_five_hour_reminder(SESSION, "Claude", "2026-01-01T00:00:00")


def test_reminders_are_session_scoped_and_provider_replacement_is_case_insensitive(
    tmp_path,
) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
    store.set_five_hour_reminder(SESSION, "claude", "2026-01-01T01:00:00+01:00", 45)
    store.set_five_hour_reminder(OTHER_SESSION, "Claude", "2026-01-02T00:00:00Z")

    owner_reminders = store.list_five_hour_reminders(SESSION)
    assert len(owner_reminders) == 1
    assert owner_reminders[0]["advance_minutes"] == 45
    assert owner_reminders[0]["anchor_at"] == ANCHOR
    assert len(store.list_five_hour_reminders(OTHER_SESSION)) == 1
    assert store.remove_five_hour_reminder(SESSION, "CLAUDE")
    assert store.list_five_hour_reminders(SESSION) == []
    assert len(store.list_five_hour_reminders(OTHER_SESSION)) == 1
    assert not store.remove_five_hour_reminder(SESSION, "Claude")


def test_next_refresh_uses_anchor_slots_and_includes_the_exact_slot(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
    reminder = store.list_five_hour_reminders(SESSION)[0]

    assert store.next_five_hour_refresh(reminder, FIRST_REFRESH_TS - 1) == FIRST_REFRESH
    assert store.next_five_hour_refresh(reminder, FIRST_REFRESH_TS) == FIRST_REFRESH
    assert (
        store.next_five_hour_refresh(reminder, FIRST_REFRESH_TS + 1) == "2026-01-01T10:00:00+00:00"
    )


def test_default_advance_is_due_at_threshold_and_not_before(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)

    assert store.pending_five_hour_reminders(FIRST_REMINDER - 1) == []
    pending = store.pending_five_hour_reminders(FIRST_REMINDER)
    assert len(pending) == 1
    assert pending[0][0] == SESSION
    assert pending[0][1]["next_refresh_at"] == FIRST_REFRESH
    assert pending[0][1]["advance_minutes"] == 30


def test_zero_advance_allows_late_scans_through_ninety_second_grace(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR, 0)

    for delay in (0, 1, 30, 90):
        pending = store.pending_five_hour_reminders(FIRST_REFRESH_TS + delay)
        assert len(pending) == 1
        assert pending[0][1]["next_refresh_at"] == FIRST_REFRESH

    assert store.pending_five_hour_reminders(FIRST_REFRESH_TS + 91) == []


def test_long_downtime_skips_old_slots_instead_of_backfilling(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR, 0)
    now = FIRST_REFRESH_TS + 3 * 5 * 60 * 60 + 2 * 60
    reminder = store.list_five_hour_reminders(SESSION)[0]

    assert store.next_five_hour_refresh(reminder, now) == "2026-01-02T01:00:00+00:00"
    assert store.pending_five_hour_reminders(now) == []


def test_marked_slot_is_sent_once_and_next_slot_remains_eligible(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)

    store.mark_five_hour_notified(SESSION, "claude", "2026-01-01T13:00:00+08:00", ANCHOR, 30)
    assert store.pending_five_hour_reminders(FIRST_REMINDER) == []

    next_threshold = FIRST_REMINDER + 5 * 60 * 60
    pending = store.pending_five_hour_reminders(next_threshold)
    assert len(pending) == 1
    assert pending[0][1]["next_refresh_at"] == "2026-01-01T10:00:00+00:00"


def test_reapplying_same_reminder_does_not_reset_notified_slot(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
    store.mark_five_hour_notified(SESSION, "Claude", FIRST_REFRESH, ANCHOR, 30)

    store.set_five_hour_reminder(SESSION, "Claude", "2026-01-01T08:00:00+08:00")

    assert store.pending_five_hour_reminders(FIRST_REMINDER) == []
    assert store.list_five_hour_reminders(SESSION)[0]["notified_slot"] == FIRST_REFRESH
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR, 20)
    assert store.pending_five_hour_reminders(FIRST_REFRESH_TS - 20 * 60) == []
    assert make_store(tmp_path).pending_five_hour_reminders(FIRST_REFRESH_TS + 5 * 3600)


def test_recent_anchor_is_not_itself_a_refresh_to_notify(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
    anchor_ts = datetime.fromisoformat(ANCHOR).timestamp()
    reminder = store.list_five_hour_reminders(SESSION)[0]
    assert store.next_five_hour_refresh(reminder, anchor_ts) == FIRST_REFRESH
    assert store.pending_five_hour_reminders(anchor_ts + 1) == []


def test_concurrent_scans_do_not_repeat_or_roll_back_a_slot(tmp_path) -> None:
    async def run() -> None:
        store = make_store(tmp_path)
        store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
        sent = []

        async def send(_session: str, text: str) -> bool:
            await asyncio.sleep(0)
            sent.append(text)
            return True

        service = QuotaService(store, None, send)
        outcomes = await asyncio.gather(
            *(service.send_due_reminders(FIRST_REMINDER) for _ in range(8))
        )
        assert sum(outcomes) == len(sent) == 1
        assert await service.send_due_reminders(FIRST_REMINDER + 5 * 3600) == 1
        store.mark_five_hour_notified(SESSION, "Claude", FIRST_REFRESH, ANCHOR, 30)
        assert not store.pending_five_hour_reminders(FIRST_REMINDER)
        assert not make_store(tmp_path).pending_five_hour_reminders(FIRST_REMINDER + 5 * 3600)

    asyncio.run(run())


def test_changed_config_during_send_keeps_new_slot_pending(tmp_path) -> None:
    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)

    async def send(session: str, text: str) -> bool:
        store.set_five_hour_reminder(session, "Claude", ANCHOR, 45)
        return True

    service = QuotaService(store, None, send)
    assert asyncio.run(service.send_due_reminders(FIRST_REMINDER)) == 1
    assert (
        make_store(tmp_path).pending_five_hour_reminders(FIRST_REMINDER)[0][1]["advance_minutes"]
        == 45
    )


def test_failed_send_is_retryable_and_success_marks_the_slot(tmp_path) -> None:
    outcomes = iter((False, True))
    sent: list[tuple[str, str]] = []

    async def send(session: str, text: str) -> bool:
        sent.append((session, text))
        return next(outcomes)

    store = make_store(tmp_path)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
    service = QuotaService(store, None, send)

    assert asyncio.run(service.send_due_reminders(FIRST_REMINDER)) == 0
    assert len(store.pending_five_hour_reminders(FIRST_REMINDER)) == 1
    assert asyncio.run(service.send_due_reminders(FIRST_REMINDER)) == 1
    assert len(sent) == 2
    assert "五小时额度提醒" in sent[0][1]
    assert store.pending_five_hour_reminders(FIRST_REMINDER) == []


def test_fixed_reminders_remain_independent_and_public_snapshot_has_no_personal_data(
    tmp_path,
) -> None:
    store = make_store(tmp_path)
    store.set_reminder(SESSION, "Cursor", "2026-01-01T00:00:00Z", 50)
    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)

    assert store.remove_five_hour_reminder(SESSION, "Claude")
    assert store.list_reminders(SESSION)[0]["provider"] == "Cursor"
    assert store.list_five_hour_reminders(SESSION) == []

    store.set_five_hour_reminder(SESSION, "Claude", ANCHOR)
    snapshot = QuotaService(store, None, lambda _session, _text: None).snapshot()
    assert "personal" not in snapshot
    assert "rolling" not in snapshot
    serialized = json.dumps(snapshot)
    assert SESSION not in serialized
    assert "Cursor" not in serialized
    assert "Claude" not in serialized
    assert store.list_reminders(SESSION)[0]["provider"] == "Cursor"
