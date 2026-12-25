import asyncio
from datetime import datetime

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
    store.set_five_hour_reminder("platform:bot:FriendMessage:9", "Claude", "2026-01-01T09:30+08:00")
    snapshot = store.public_snapshot()
    assert "personal" not in snapshot
    assert "rolling" not in snapshot
    assert "platform:bot:FriendMessage:9" not in str(snapshot)


def test_baseline_and_fresh_events(tmp_path) -> None:
    store = make_store(tmp_path)
    assert store.merge_events([global_event()], baseline=True) == []
    assert store.events["reset-1"]["notified"] is True

    store2 = make_store(tmp_path / "other")
    fresh = store2.merge_events([global_event()], baseline=False)
    assert len(fresh) == 1
    assert store2.events["reset-1"]["notified"] is False


def test_store_does_not_downgrade_completed_event(tmp_path) -> None:
    store = make_store(tmp_path)
    store.merge_events([global_event(state="reported")], baseline=False)
    store.merge_events([global_event(state="announced")], baseline=False)
    assert store.events["reset-1"]["state"] == "reported"


def test_checks_share_work_and_reminders_do_not_wait_for_public_feed(tmp_path) -> None:
    async def run() -> None:
        checking = asyncio.Event()
        release = asyncio.Event()
        reminded = asyncio.Event()
        calls = []

        class Feed:
            async def fetch(self):
                calls.append(1)
                checking.set()
                await release.wait()
                return []

        async def send(session, _message):
            await checking.wait()
            reminded.set()
            return True

        store = make_store(tmp_path)
        store.set_reminder("platform:bot:FriendMessage:9", "test", "2026-01-01T00:00Z", 1)
        service = QuotaService(store, Feed(), send)
        assert service.snapshot()["sources"][-1]["status"] == "idle"
        await service.start()
        try:
            await asyncio.wait_for(reminded.wait(), 2)
            manual = [asyncio.create_task(service.check_now()) for _ in range(8)]
            await asyncio.sleep(0)
            manual[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await manual[0]
            release.set()
            assert await asyncio.gather(*manual[1:]) == [{"ok": True, "events_seen": 0}] * 7
            assert len(calls) == 1
        finally:
            await service.close()
        assert not (await service.check_now())["ok"]
        assert service.task is service._reminder_task is service._check_task is None

    asyncio.run(run())


def test_short_poll_skips_unchanged_writes_but_keeps_updated_events(tmp_path, monkeypatch) -> None:
    from astrbot_plugin_link_guard import quota_state

    store = make_store(tmp_path)
    monkeypatch.setattr(quota_state, "MAX_EVENTS", 2)
    now = 100.0
    monkeypatch.setattr(quota_state.time, "time", lambda: now)
    store.merge_events([global_event("one", state="announced")])
    now += 1
    store.merge_events([global_event("two")])
    previous = store.events
    now += 1
    store.merge_events([])
    store.merge_events([global_event("two")])
    assert store.events is previous
    store.merge_events([global_event("one"), global_event("three")])
    assert set(store.events) == {"one", "three"}
    assert store.events["one"]["last_seen"] == now
    assert store.events["one"]["state"] == "reported"


class NoticeFeed:
    def __init__(self, *events):
        self.events = list(events)

    async def fetch(self):
        return self.events


def test_global_notices_batch_only_eligible_events_once_per_session(tmp_path) -> None:
    store = make_store(tmp_path)
    store.global_sessions.update({"group-a", "group-b"})
    feed = NoticeFeed(global_event("old", title="历史记录"))
    sent = []

    async def send(session, text):
        sent.append((session, text))
        return True

    service = QuotaService(store, feed, send)
    assert asyncio.run(service.check_now())["ok"]
    assert not sent
    first = global_event("one", title="第一次刷新")
    second = global_event(
        "two",
        provider="claude",
        title="第二次刷新",
        evidence=evidence("https://x.com/user/status/2"),
    )
    feed.events.extend(
        [
            first,
            first,
            global_event("pro", scope="plan_specific"),
            second,
            global_event("soon", state="announced"),
        ]
    )
    for _ in range(2):
        assert asyncio.run(service.check_now())["ok"]
    assert sorted(session for session, _ in sent) == ["group-a", "group-b"]
    for _, text in sent:
        assert text.startswith("1/2 【Codex】临时额度重置\n")
        assert "\n\n2/2 【Claude】临时额度重置\n" in text
        assert text.count("实际额度以个人账户为准。") == 1 and "历史记录" not in text
        assert text.index("第一次刷新") < text.index("第二次刷新")
        assert "https://" not in text and "[[.]]" not in text
    assert not store.events["pro"]["notified"] and not store.events["soon"]["notified"]


@pytest.mark.parametrize("failure", ["rejected", "timeout"])
def test_global_retry_only_targets_failed_subscriber_after_reload(tmp_path, failure) -> None:
    store = make_store(tmp_path)
    store.global_sessions.update({"done-session", "retry-session"})
    store.merge_events([global_event("baseline")], baseline=True)
    feed = NoticeFeed(global_event("one", title="旧情报"), global_event("two", title="另一条"))
    calls = []
    errors = []

    async def send(session, text):
        calls.append((session, text))
        if session == "retry-session" and fail:
            if failure == "timeout":
                raise TimeoutError("retry-session")
            return False
        return True

    fail = True
    service = QuotaService(store, feed, send, errors.append)
    assert asyncio.run(service.check_now())["ok"]
    assert sorted(session for session, _ in calls) == ["done-session", "retry-session"]
    assert all(not store.events[key]["notified"] for key in ("one", "two"))
    assert "retry-session" not in str(service.snapshot()) + str(errors)
    assert "done-session" not in str(service.snapshot())

    store = make_store(tmp_path)
    store.set_global_subscription("new-session", True)
    feed.events = [global_event("three", title="最新情报")]
    fail = False
    calls.clear()
    service = QuotaService(store, feed, send)
    for _ in range(2):
        assert asyncio.run(service.check_now())["ok"]
    assert sorted(session for session, _ in calls) == [
        "done-session",
        "new-session",
        "retry-session",
    ]
    for session, text in calls:
        assert "最新情报" in text
        assert ("旧情报" in text and "另一条" in text) == (session == "retry-session")
    assert all(event["notified"] for event in make_store(tmp_path).events.values())


def test_unsubscribe_cancels_pending_notices_and_no_history_on_subscribe(tmp_path) -> None:
    store = make_store(tmp_path)
    store.merge_events([global_event("baseline")], baseline=True)
    feed = NoticeFeed(global_event("before"))
    sent = []

    async def send(session, text):
        sent.append((session, text))
        return False

    service = QuotaService(store, feed, send)
    assert asyncio.run(service.check_now())["ok"]
    store.set_global_subscription("subscriber", True)
    assert asyncio.run(service.check_now())["ok"]
    assert not sent
    feed.events.append(global_event("after"))
    assert asyncio.run(service.check_now())["ok"] and len(sent) == 1
    store.set_global_subscription("subscriber", False)
    store = make_store(tmp_path)
    store.set_global_subscription("subscriber", True)
    assert asyncio.run(QuotaService(store, feed, send).check_now())["ok"]
    assert len(sent) == 1


@pytest.mark.parametrize("existing", [[], ["original"]])
def test_upgrade_freezes_old_unnotified_events_before_new_subscription(tmp_path, existing) -> None:
    import json

    previous = global_event("unassigned", title="旧版待发")
    delivered = global_event("delivered", title="旧版已发", notified=True)
    announced = global_event("soon", title="旧版预告", state="announced")
    payload = {
        "version": 1,
        "global_sessions": existing,
        "events": [previous, delivered, announced],
    }
    path = tmp_path / "quota.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    sent = []

    async def send(session, text):
        sent.append((session, text))
        return True

    async def run():
        store = QuotaStore(path)
        service = QuotaService(store, NoticeFeed(previous, delivered, announced), send)
        await service.start()
        try:
            store.set_global_subscription("new", True)
            assert (await service.check_now())["ok"]
        finally:
            await service.close()

    asyncio.run(run())
    assert [session for session, _ in sent] == existing
    assert all("旧版待发" in text and text.count("【Codex】临时额度重置") == 1 for _, text in sent)
    store = make_store(tmp_path)
    assert store.events["unassigned"]["notified"] and not store.events["soon"]["notified"]


def test_global_batches_resume_after_the_last_accepted_batch(tmp_path) -> None:
    store = make_store(tmp_path)
    store.global_sessions.add("group")
    store.merge_events([global_event("baseline")], baseline=True)
    feed = NoticeFeed(*(global_event(str(i), title=f"通知{i:02}") for i in range(17)))
    calls = []

    async def send(_session, text):
        calls.append(text)
        return len(calls) != 2

    assert asyncio.run(QuotaService(store, feed, send).check_now())["ok"]
    assert [text.count("【Codex】临时额度重置") for text in calls] == [8, 8]
    for text in calls:
        assert text.startswith("1/8 ") and "\n\n8/8 " in text
        assert text.count("实际额度以个人账户为准。") == 1
    store = make_store(tmp_path)
    assert set(store.pending_global) == {str(i) for i in range(8, 17)}
    feed.events.clear()
    assert asyncio.run(QuotaService(store, feed, send).check_now())["ok"]
    assert calls[1] == calls[2] and "通知16" in calls[3]
    assert not make_store(tmp_path).pending_global


def test_global_batch_size_preserves_whole_notices(tmp_path) -> None:
    store = make_store(tmp_path)
    store.global_sessions.add("group")
    store.merge_events([global_event("baseline")], baseline=True)
    feed = NoticeFeed(
        *(global_event(str(i), title=f"公告{i}", summary="甲" * 500) for i in range(7))
    )
    sent = []

    async def send(_session, text):
        sent.append(text)
        return True

    assert asyncio.run(QuotaService(store, feed, send).check_now())["ok"]
    assert 1 < len(sent) < 7 and all(len(text) <= 3500 for text in sent)
    assert sum(text.count("甲" * 500) for text in sent) == 7
    assert all("".join(sent).count(f"公告{i}") == 1 for i in range(7))


def test_notice_batch_counts_numbering_separator_and_footer(tmp_path, monkeypatch) -> None:
    from astrbot_plugin_link_guard import quota_service

    first = global_event("one", title="第一条")
    second = global_event("two", title="第二条")
    combined = (
        f"1/2 {QuotaService._format_notice(first)}\n\n"
        f"2/2 {QuotaService._format_notice(second)}\n\n实际额度以个人账户为准。"
    )
    sent = []

    async def send(_session, text):
        sent.append(text)
        return True

    for limit in (len(combined), len(combined) - 1):
        sent.clear()
        monkeypatch.setattr(quota_service, "_MAX_BATCH_CHARS", limit)
        store = make_store(tmp_path / str(limit))
        store.global_sessions.add("group")
        store.merge_events([global_event("baseline")], baseline=True)
        service = QuotaService(store, NoticeFeed(first, second), send)
        assert asyncio.run(service.check_now())["ok"]
        assert all(len(text) <= limit for text in sent)
        if limit == len(combined):
            assert sent == [combined]
        else:
            assert len(sent) == 2 and all(text.startswith("【Codex】") for text in sent)
            assert all(text.endswith("实际额度以个人账户为准。") for text in sent)


def test_failed_forward_does_not_resend_text_and_respects_new_scope(tmp_path) -> None:
    store = make_store(tmp_path)
    store.global_sessions.add("group")
    store.merge_events([global_event("baseline")], baseline=True)
    feed = NoticeFeed(global_event("a", title="保留"), global_event("b", title="范围变更"))
    sent = []

    async def send(_session, text):
        sent.append(text)
        return True

    async def forward(_session, texts):
        sent.append(texts)
        raise TimeoutError

    service = QuotaService(store, feed, send, send_batch=forward)
    assert asyncio.run(service.check_now())["ok"]
    assert len(sent) == 1 and isinstance(sent[0], list) and len(sent[0]) == 2
    feed.events[1]["scope"] = "plan_specific"
    assert asyncio.run(service.check_now())["ok"]
    assert len(sent) == 2 and "保留" in sent[1] and "范围变更" not in sent[1]


def test_global_event_criteria() -> None:
    assert QuotaService._is_large_reset(global_event())
    assert not QuotaService._is_large_reset(global_event(scope="plan_specific"))
    assert not QuotaService._is_large_reset(global_event(state="announced"))
    assert not QuotaService._is_large_reset(global_event(kind="banked_reset"))
    assert not QuotaService._is_large_reset(global_event(evidence=[]))
    assert not QuotaService._is_large_reset(
        global_event(
            evidence=[
                {
                    "source": "AGY Resets",
                    "source_url": "https://agyresets.com/",
                    "evidence_url": "https://agyresets.com/",
                    "evidence_kind": "attribution",
                }
            ]
        )
    )


def test_five_hour_reminder_uses_next_slot_and_sends_once(tmp_path) -> None:
    sent: list[tuple[str, str]] = []

    async def send(session: str, text: str) -> bool:
        sent.append((session, text))
        return True

    store = make_store(tmp_path)
    session = "platform:bot:FriendMessage:9"
    store.set_five_hour_reminder(session, "Claude", "2026-12-22T08:00+08:00", 30)
    now = datetime.fromisoformat("2026-12-22T12:31+08:00").timestamp()
    pending = store.pending_five_hour_reminders(now)
    assert len(pending) == 1
    assert pending[0][1]["next_refresh_at"] == "2026-12-22T05:00:00+00:00"

    service = QuotaService(store, None, send)
    assert asyncio.run(service.send_due_reminders(now)) == 1
    assert sent and "五小时额度提醒" in sent[0][1]
    local_time = datetime.fromisoformat(pending[0][1]["next_refresh_at"]).astimezone()
    assert local_time.strftime("%Y-%m-%d %H:%M") in sent[0][1]
    assert asyncio.run(service.send_due_reminders(now)) == 0
    assert not store.pending_five_hour_reminders(now)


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


def deliver_notice(tmp_path, event) -> str:
    sent = []

    async def send(_session, text):
        sent.append(text)
        return True

    store = make_store(tmp_path)
    store.global_sessions.add("platform:bot:GroupMessage:123")
    store.merge_events([global_event("baseline")], baseline=True)
    service = QuotaService(store, NoticeFeed(event), send)
    assert asyncio.run(service.check_now())["ok"]
    (message,) = sent
    return message


@pytest.mark.parametrize(
    ("value", "line"),
    [
        ("2026-12-19", "记录日期：2026-12-19"),
        ("2026-12-19T21:02:00-05:00", "记录时间：2026-12-20 10:02（北京时间）"),
        ("2026-12-19T11:00:00", "记录时间：2026-12-19 11:00（未注明时区）"),
        ("", ""),
        ("2026-12-19\n伪造时间", ""),
    ],
)
def test_notice_time_respects_source_precision(tmp_path, value, line) -> None:
    text = deliver_notice(tmp_path, global_event(event_at=value))
    assert text.startswith("【Codex】临时额度重置\n全体用户 · 追踪站已报告\n")
    assert "Codex global reset" not in text and "伪造时间" not in text
    assert "说明：Back to 100%." in text
    times = [s for s in text.splitlines() if s.startswith(("记录时间：", "记录日期："))]
    assert times == ([line] if line else [])


def test_notice_keeps_meaningful_title_once_and_distinguishes_source_page(tmp_path) -> None:
    event = global_event(
        title="每周刷新时间不变", summary="每周刷新时间不变", evidence=evidence("")
    )
    text = deliver_notice(tmp_path, event)
    assert text.count("每周刷新时间不变") == 1
    assert "原帖：" not in text and "参考：hxxps://retroaitracker[.]com/" in text
    assert text.endswith("实际额度以个人账户为准。")


def test_notice_shows_qualified_details_for_agy_without_raw_plan_labels(tmp_path) -> None:
    data = {
        "text": "Weekly refresh time is unchanged.",
        "models": ["Gemini", "Argon"],
        "plans": ["all"],
        "source": {"url": "https://x.com/example/status/42"},
    }
    (event,) = ResetFeed._deduplicate(ResetFeed._parse_agyresets({"data": [data]}))
    text = deliver_notice(tmp_path, event)
    assert "模型：Gemini、Argon\n" in text
    assert "说明：Weekly refresh time is unchanged.\n" in text
    assert "套餐范围：all" not in text and "Antigravity 全体额度重置" not in text
    assert "套餐范围：all" in make_store(tmp_path).events[event["event_id"]]["summary"]


def test_global_notice_does_not_allow_multiline_feed_injection(tmp_path) -> None:
    event = global_event(
        title="Codex reset\n伪造标题行",
        summary="Back to 100%.\nmore: https://click.example/path\n平台：恶意伪造",
    )

    text = deliver_notice(tmp_path, event)
    assert "\n伪造标题行" not in text
    assert "\n平台：恶意伪造" not in text
    assert "hxxps://click[.]example/path" in text
    assert "https://click.example/path" not in text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Quota reset confirmed! Happy holidays everyone ❤️", False),
        ("Hi everyone! We reset quotas for Pro users.", False),
        ("Quota reset confirmed. Best wishes for everyone!", False),
        ("This reset is not for everyone.", False),
        ("Resetting Gemini quota for everyone!", True),
        ("We reset everyone's Gemini quota.", True),
        ("All users' limits have been reset.", True),
        ("Every user receives a quota reset.", True),
        ("All Antigravity users will receive a quota reset.", True),
        ("Hard reset confirmed for every user.", True),
    ],
)
def test_reset_scope_needs_an_explicit_audience(text, expected) -> None:
    assert ResetFeed._mentions_all_scope(text) is expected


def test_holiday_greeting_cannot_broaden_a_plan_specific_reset() -> None:
    url = "https://x.com/example/status/42"
    text = "Resetting Gemini quota on Antigravity! Happy holidays everyone ❤️"
    radar = ResetFeed._parse_radarultra(
        [{"name": "Antigravity · Hard reset confirmed", "body": f"{text} [Original post]({url})"}],
        "https://api.github.com/repos/radarultra/usage-limit-resets/releases",
    )
    agy = ResetFeed._parse_agyresets(
        {"data": [{"plans": ["pro"], "source": {"url": url}, "text": text}]}
    )
    assert radar[0]["scope"] == "unspecified"
    assert not QuotaService._is_large_reset(radar[0])
    for sources in (radar + agy, agy + radar):
        (event,) = ResetFeed._deduplicate(sources)
        assert event["scope"] == "plan_specific"
        assert not QuotaService._is_large_reset(event)


def test_global_notice_shortens_long_text_at_sentence_boundary(tmp_path) -> None:
    for first, rest in (
        ("Refresh time is unchanged.", " More details"),
        ("刷新时间不变。", "详情"),
    ):
        event = global_event(summary=first + rest * 280)
        text = deliver_notice(tmp_path / str(len(first)), event)
        assert f"说明：{first}…\n" in text


def test_global_notice_limits_unique_links_not_raw_records(tmp_path) -> None:
    records = evidence() * 4 + evidence("https://x.com/example/status/2")
    records.extend(ResetFeed._parse_agyresets({"data": [{"plans": ["all"]}]})[0]["evidence"])
    text = deliver_notice(tmp_path, global_event(evidence=records))
    assert text.count("/status/1") == 1
    assert text.count("/status/2") == 1
    assert text.count("hxxps://agyresets[.]com/") == 1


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


def test_deduplicate_prefers_completion_and_separates_providers() -> None:
    def make_event(provider: str, state: str, title: str) -> dict:
        return ResetFeed._event(
            provider,
            "temporary_reset",
            state,
            "all",
            "2026-12-19T00:00:00+00:00",
            title,
            title,
            {
                "source": "AGY Resets",
                "source_url": "https://agyresets.com/",
                "evidence_url": "https://x.com/example/status/1",
                "evidence_kind": "linked_post",
                "scope": "all",
                "label": title,
            },
        )

    announced = make_event("codex", "announced", "Codex reset announced")
    reported = make_event("codex", "reported", "Codex reset completed")
    for ordered in ((announced, reported), (reported, announced)):
        merged = ResetFeed._deduplicate(list(ordered))
        assert len(merged) == 1
        assert merged[0]["state"] == "reported"
        assert merged[0]["title"] == "Codex reset completed"

    antigravity = make_event("antigravity", "reported", "Antigravity reset")
    assert len(ResetFeed._deduplicate([reported, antigravity])) == 2


def test_radarultra_parses_antigravity_confirmed_reset() -> None:
    events = ResetFeed._parse_radarultra(
        [
            {
                "tag_name": "antigravity-confirmed-2026-12-05",
                "name": "Antigravity · Hard reset confirmed · Dec 5, 2026",
                "published_at": "2026-12-06T08:55:45Z",
                "body": (
                    "**Hard reset confirmed.** Resetting Gemini quota for everyone! "
                    "Original post: https://x.com/_mohansolo/status/2129336314948681895"
                ),
            }
        ],
        "https://api.github.com/repos/radarultra/usage-limit-resets/releases?per_page=100",
    )
    assert len(events) == 1
    assert events[0]["provider"] == "antigravity"
    assert events[0]["kind"] == "temporary_reset"
    assert events[0]["state"] == "confirmed"
    assert events[0]["scope"] == "all"
    assert events[0]["event_at"] == "2026-12-06T08:55:45+00:00"
    assert events[0]["evidence"][0]["source"] == "RadarUltra"
    assert events[0]["evidence"][0]["label"].startswith("RadarUltra ·")
    assert "{{PERSON_" not in events[0]["summary"]


def test_agyresets_mcp_preserves_attribution_and_original_post() -> None:
    events = ResetFeed._parse_agyresets(
        {
            "data": [
                {
                    "id": "2129336314948681895",
                    "announced_at": "2026-12-05T22:05:13Z",
                    "models": ["gemini"],
                    "plans": ["all"],
                    "text": "Resetting Gemini quota for everyone!",
                    "source": {
                        "type": "x_post",
                        "author": "_mohansolo",
                        "url": "https://x.com/_mohansolo/status/2129336314948681895",
                    },
                    "sources": [],
                }
            ],
            "scheduled_reset": {
                "announced_at": "2026-12-22T09:00:00Z",
                "text": "We will reset quotas for everyone tomorrow.",
                "source": {
                    "author": "_mohansolo",
                    "url": "https://x.com/_mohansolo/status/2130000000000000001",
                },
            },
            "active_watch": {
                "observed_at": "2026-12-22T10:00:00Z",
                "rule": "Model launch may be followed by a reset.",
                "track_record": "7 of 8 earlier watches had a reset.",
                "source": {
                    "author": "_mohansolo",
                    "url": "https://x.com/_mohansolo/status/2130000000000000002",
                },
            },
            "meta": {"attribution": "Data from AGY Resets (https://agyresets.com)."},
        }
    )
    assert len(events) == 3
    event = events[0]
    assert event["provider"] == "antigravity"
    assert event["scope"] == "all"
    assert event["state"] == "reported"
    assert event["evidence"][0]["evidence_kind"] == "attribution"
    assert event["evidence"][0]["evidence_url"] == "https://agyresets.com/"
    assert any(
        item["evidence_url"] == "https://x.com/_mohansolo/status/2129336314948681895"
        for item in event["evidence"]
    )
    scheduled, watch = events[1:]
    assert scheduled["state"] == "announced"
    assert scheduled["kind"] == "temporary_reset"
    assert scheduled["scope"] == "all"
    assert not QuotaService._is_large_reset(scheduled)
    assert watch["state"] == "observing"
    assert watch["kind"] == "unknown"
    assert watch["scope"] == "unspecified"
    assert not QuotaService._is_large_reset(watch)


def test_all_models_does_not_mean_all_users() -> None:
    event = ResetFeed._normalize_record(
        {
            "scope": "unspecified",
            "title": "All models received a quota reset",
            "source": "https://x.com/thsottiaux/status/2134413765903069224",
        },
        "antigravity",
        "https://agyresets.com/mcp",
        "agyresets_mcp",
    )
    assert event is not None
    assert event["scope"] == "unspecified"


def test_agyresets_mcp_follows_cursor_pages(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []
    started: set[str] = set()
    both_started = asyncio.Event()

    async def resolve_public(_hostname: str):
        return [("8.8.8.8", 2)]

    async def tool_call(_cls, _session, name, arguments, _call_id, _headers):
        calls.append((name, arguments))
        started.add(name)
        if {"list_resets", "get_status"}.issubset(started):
            both_started.set()
        if name == "get_status" or "cursor" not in arguments:
            await asyncio.wait_for(both_started.wait(), timeout=2)
        if name == "get_status":
            return {"scheduled_reset": None, "active_watch": None}
        if "cursor" not in arguments:
            return {
                "data": [{"id": "history-1"}],
                "pagination": {"has_more": True, "next_cursor": "cursor-2"},
            }
        return {"data": [{"id": "history-2"}], "pagination": {"has_more": False}}

    monkeypatch.setattr(ResetFeed, "_resolve_public", staticmethod(resolve_public))
    monkeypatch.setattr(ResetFeed, "_mcp_tool_call", classmethod(tool_call))

    async def run():
        return await ResetFeed()._fetch_mcp_resets()

    payload, status = asyncio.run(run())
    assert payload is not None
    assert [item["id"] for item in payload["data"]] == ["history-1", "history-2"]
    history_calls = [item for item in calls if item[0] == "list_resets"]
    assert history_calls == [
        ("list_resets", {"limit": 100}),
        ("list_resets", {"limit": 100, "cursor": "cursor-2"}),
    ]
    assert any(item[0] == "get_status" for item in calls)
    assert status == "ok"


def test_agyresets_missing_pagination_is_reported_as_partial(monkeypatch) -> None:
    async def resolve_public(_hostname: str):
        return [("8.8.8.8", 2)]

    async def tool_call(_cls, _session, name, _arguments, _call_id, _headers):
        if name == "list_resets":
            return {"data": [{"id": "history-1"}]}
        return {"scheduled_reset": None, "active_watch": None}

    monkeypatch.setattr(ResetFeed, "_resolve_public", staticmethod(resolve_public))
    monkeypatch.setattr(ResetFeed, "_mcp_tool_call", classmethod(tool_call))

    async def run():
        return await ResetFeed()._fetch_mcp_resets()

    payload, status = asyncio.run(run())
    assert payload is not None
    assert payload["data"] == [{"id": "history-1"}]
    assert status == "partial"


def test_agyresets_status_failure_is_reported_as_partial(monkeypatch) -> None:
    async def resolve_public(_hostname: str):
        return [("8.8.8.8", 2)]

    async def tool_call(_cls, _session, name, _arguments, _call_id, _headers):
        if name == "list_resets":
            return {"data": [{"id": "history-1"}], "meta": {}}
        raise OSError("status unavailable")

    monkeypatch.setattr(ResetFeed, "_resolve_public", staticmethod(resolve_public))
    monkeypatch.setattr(ResetFeed, "_mcp_tool_call", classmethod(tool_call))

    async def run():
        return await ResetFeed()._fetch_mcp_resets()

    payload, status = asyncio.run(run())
    assert payload is not None
    assert payload["data"] == [{"id": "history-1"}]
    assert status == "partial"


@pytest.mark.parametrize("failure", ["first", "later", "loop", "both"])
def test_mcp_partial_results_and_repeated_cursor(monkeypatch, failure) -> None:
    cursors = []

    async def resolve_public(_hostname):
        return [("8.8.8.8", 2)]

    async def call(_cls, _session, name, args, _call_id, _headers):
        if name == "get_status":
            if failure == "both":
                raise OSError
            return {"scheduled_reset": {"text": "planned"}}
        cursor = args.get("cursor")
        cursors.append(cursor)
        if failure in {"first", "both"} or failure == "later" and cursor:
            raise OSError
        return {
            "data": [{"id": len(cursors)}],
            "pagination": {"has_more": True, "next_cursor": "b" if cursor == "a" else "a"},
        }

    monkeypatch.setattr(ResetFeed, "_resolve_public", staticmethod(resolve_public))
    monkeypatch.setattr(ResetFeed, "_mcp_tool_call", classmethod(call))
    payload, status = asyncio.run(ResetFeed()._fetch_mcp_resets())
    if failure == "both":
        assert payload is None and status not in {"ok", "partial"}
        return
    assert status == "partial" and payload["scheduled_reset"]["text"] == "planned"
    assert len(payload["data"]) == {"first": 0, "later": 1, "loop": 3}[failure]
    if failure == "loop":
        assert cursors == [None, "a", "b"]


def test_mcp_response_must_match_request_and_not_be_tool_error(monkeypatch) -> None:
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace

    result = {"structuredContent": {"data": []}}
    message = {"jsonrpc": "2.0", "id": 1, "result": result}
    session = SimpleNamespace(post=lambda *args, **kwargs: nullcontext())

    async def response(_response):
        return json.dumps(message).encode(), "ok"

    async def run():
        async def call():
            return await ResetFeed._mcp_tool_call(session, "list_resets", {}, 1, {})

        assert await call() == {"data": []}
        message["id"] = 2
        assert await call() is None
        message["id"] = 1
        result["isError"] = True
        assert await call() is None
        message["result"] = {
            "content": [
                {"type": "text", "text": "explanation"},
                {"type": "text", "text": '{"data":[]}'},
            ]
        }
        assert await call() == {"data": []}

    monkeypatch.setattr(ResetFeed, "_read_response", staticmethod(response))
    asyncio.run(run())


def test_public_resolver_preserves_socket_families(monkeypatch) -> None:
    import socket

    from astrbot_plugin_link_guard.reset_feed import _PinnedResolver

    async def resolve(*_args, **_kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 443)),
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("2606:4700:4700::1111", 443, 0, 0),
            ),
        ]

    async def run():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        addresses = await ResetFeed._resolve_public("agyresets.com")
        resolver = _PinnedResolver("agyresets.com", addresses)
        for family in (socket.AF_INET, socket.AF_INET6):
            matches = await resolver.resolve("agyresets.com", 443, family)
            assert len(matches) == 1 and matches[0]["family"] == family
        await resolver.close()

    asyncio.run(run())


def test_fixed_new_source_urls_are_allowlisted() -> None:
    assert (
        ResetFeed._validated_fetch_host(
            "https://api.github.com/repos/radarultra/usage-limit-resets/releases?per_page=100"
        )
        == "api.github.com"
    )
    assert ResetFeed._validated_fetch_host("https://agyresets.com/mcp") == "agyresets.com"
    assert ResetFeed._validated_fetch_host("http://agyresets.com/mcp") is None
    assert (
        ResetFeed._validated_fetch_host("https://agyresets.com/mcp?next=http://127.0.0.1") is None
    )
