from __future__ import annotations

import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ALLOWED_EVIDENCE_HOSTS = {
    "retroaitracker.com",
    "codex-resets.com",
    "resettoken.com",
    "x.com",
    "twitter.com",
    "openai.com",
    "anthropic.com",
    "claude.ai",
    "github.com",
    "google.com",
    "support.claude.com",
    "help.openai.com",
    "api.github.com",
    "agyresets.com",
}
MAX_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 2000
MAX_USER_REMINDERS = 32
MAX_FIVE_HOUR_ADVANCE_MINUTES = 240
FIVE_HOUR_SECONDS = 5 * 60 * 60
FIVE_HOUR_GRACE_SECONDS = 90
EVENT_STATE_RANK = {"observing": 1, "announced": 2, "reported": 3, "confirmed": 4}


def safe_evidence_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        return ""
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower().rstrip(".")
        if (
            parts.scheme != "https"
            or not host
            or parts.username is not None
            or "@" in parts.netloc
            or parts.port not in (None, 443)
            or not any(
                host == allowed or host.endswith("." + allowed)
                for allowed in ALLOWED_EVIDENCE_HOSTS
            )
        ):
            return ""
        return parts._replace(fragment="").geturl()
    except ValueError:
        return ""


def valid_session(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def parse_reset_time(value: str) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("时间格式不正确")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("请输入带时区的 ISO 日期时间，例如 2026-12-31T09:30+08:00") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("时间必须包含时区偏移，例如 +08:00 或 Z")
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


class QuotaStore:
    def __init__(self, path: Path):
        self.path = path
        self.personal: dict[str, list[dict]] = {}
        self.rolling: dict[str, list[dict]] = {}
        self.global_sessions: set[str] = set()
        self.events: dict[str, dict] = {}
        self.settings = {"poll_interval": 900}

    def load(self) -> None:
        if not self.path.exists():
            return
        if self.path.stat().st_size > MAX_BYTES:
            raise ValueError("额度监控数据文件超过大小限制")
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeError):
            raise ValueError("额度监控数据格式无效") from None
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError("额度监控数据版本无效")

        personal = payload.get("personal", {})
        if not isinstance(personal, dict) or len(personal) > 10000:
            raise ValueError("个人提醒数据无效")
        checked_personal: dict[str, list[dict]] = {}
        for session, reminders in personal.items():
            if (
                not valid_session(session)
                or not isinstance(reminders, list)
                or len(reminders) > MAX_USER_REMINDERS
            ):
                raise ValueError("个人提醒数据无效")
            checked = []
            names = set()
            for item in reminders:
                if not isinstance(item, dict):
                    raise ValueError("个人提醒数据无效")
                provider = item.get("provider")
                reset_at = item.get("reset_at")
                estimate = item.get("estimate_percent")
                if (
                    not isinstance(provider, str)
                    or not provider
                    or len(provider) > 48
                    or any(ord(char) < 32 for char in provider)
                    or provider.casefold() in names
                    or not isinstance(reset_at, str)
                    or type(estimate) not in (int, type(None))
                    or (estimate is not None and not 0 <= estimate <= 100)
                    or type(item.get("notified", False)) is not bool
                ):
                    raise ValueError("个人提醒数据无效")
                try:
                    parsed = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
                except ValueError:
                    raise ValueError("个人提醒时间无效") from None
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    raise ValueError("个人提醒时间无效")
                names.add(provider.casefold())
                checked.append(
                    {
                        "provider": provider,
                        "reset_at": parsed.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        "estimate_percent": estimate,
                        "notified": item.get("notified", False),
                    }
                )
            checked_personal[session] = checked

        rolling = payload.get("rolling", {})
        if not isinstance(rolling, dict) or len(rolling) > 10000:
            raise ValueError("五小时提醒数据无效")
        checked_rolling: dict[str, list[dict]] = {}
        for session, reminders in rolling.items():
            if (
                not valid_session(session)
                or not isinstance(reminders, list)
                or len(reminders) > MAX_USER_REMINDERS
            ):
                raise ValueError("五小时提醒数据无效")
            checked = []
            names = set()
            for item in reminders:
                if not isinstance(item, dict):
                    raise ValueError("五小时提醒数据无效")
                provider = item.get("provider")
                anchor_at = item.get("anchor_at")
                advance_minutes = item.get("advance_minutes", 30)
                notified_slot = item.get("notified_slot", "")
                if (
                    not isinstance(provider, str)
                    or not provider
                    or len(provider) > 48
                    or any(ord(char) < 32 for char in provider)
                    or provider.casefold() in names
                    or not isinstance(anchor_at, str)
                    or type(advance_minutes) is not int
                    or not 0 <= advance_minutes <= MAX_FIVE_HOUR_ADVANCE_MINUTES
                    or not isinstance(notified_slot, str)
                    or len(notified_slot) > 64
                ):
                    raise ValueError("五小时提醒数据无效")
                try:
                    anchor = datetime.fromisoformat(anchor_at.replace("Z", "+00:00"))
                    if anchor.tzinfo is None or anchor.utcoffset() is None:
                        raise ValueError
                    if notified_slot:
                        slot = datetime.fromisoformat(notified_slot.replace("Z", "+00:00"))
                        if slot.tzinfo is None or slot.utcoffset() is None:
                            raise ValueError
                        normalized_slot = slot.astimezone(timezone.utc).isoformat(
                            timespec="seconds"
                        )
                    else:
                        normalized_slot = ""
                except ValueError:
                    raise ValueError("五小时提醒时间无效") from None
                names.add(provider.casefold())
                checked.append(
                    {
                        "provider": provider,
                        "anchor_at": anchor.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        "advance_minutes": advance_minutes,
                        "notified_slot": normalized_slot,
                    }
                )
            checked_rolling[session] = checked

        global_sessions = payload.get("global_sessions", [])
        if not isinstance(global_sessions, list) or len(global_sessions) > 10000:
            raise ValueError("全局重置会话列表无效")
        if any(not valid_session(session) for session in global_sessions):
            raise ValueError("全局重置会话列表无效")

        raw_events = payload.get("events", [])
        if not isinstance(raw_events, list) or len(raw_events) > MAX_EVENTS:
            raise ValueError("重置事件列表无效")
        checked_events = {}
        for event in raw_events:
            clean = self._validate_event(event)
            checked_events[clean["event_id"]] = clean

        settings = payload.get("settings", {})
        if not isinstance(settings, dict):
            raise ValueError("监控设置无效")
        interval = settings.get("poll_interval", 900)
        if type(interval) is not int or not 300 <= interval <= 3600:
            raise ValueError("轮询间隔无效")
        self.personal = checked_personal
        self.rolling = checked_rolling
        self.global_sessions = set(global_sessions)
        self.events = checked_events
        self.settings = {"poll_interval": interval}

    @staticmethod
    def _validate_event(event: object) -> dict:
        if not isinstance(event, dict):
            raise ValueError("重置事件无效")
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id or len(event_id) > 180:
            raise ValueError("重置事件 ID 无效")
        provider = event.get("provider", "other")
        kind = event.get("kind", "unknown")
        state = event.get("state", "announced")
        scope = event.get("scope", "unspecified")
        if provider not in {"codex", "claude", "antigravity", "other"}:
            provider = "other"
        if kind not in {"temporary_reset", "banked_reset", "limit_change", "unknown"}:
            kind = "unknown"
        if state not in {"announced", "reported", "confirmed", "observing"}:
            state = "announced"
        if scope not in {"all", "plan_specific", "unspecified"}:
            scope = "unspecified"
        title = event.get("title", "")
        summary = event.get("summary", "")
        if not isinstance(title, str) or not isinstance(summary, str):
            raise ValueError("重置事件文本无效")
        evidence = event.get("evidence", [])
        if not isinstance(evidence, list) or len(evidence) > 12:
            raise ValueError("重置事件证据无效")
        safe_evidence = []
        for item in evidence:
            if not isinstance(item, dict):
                continue
            source_url = safe_evidence_url(item.get("source_url", ""))
            evidence_url = safe_evidence_url(item.get("evidence_url", ""))
            safe_evidence.append(
                {
                    "source": str(item.get("source", ""))[:80],
                    "source_url": source_url,
                    "evidence_url": evidence_url,
                    "evidence_kind": str(item.get("evidence_kind", "tracker_record"))[:40],
                    "scope": str(item.get("scope", "unspecified"))[:80],
                    "label": str(item.get("label", ""))[:160],
                }
            )
        event_at = event.get("event_at", "")
        if not isinstance(event_at, str) or len(event_at) > 64:
            event_at = ""
        return {
            "event_id": event_id,
            "provider": provider,
            "kind": kind,
            "state": state,
            "scope": scope,
            "event_at": event_at,
            "title": title[:240],
            "summary": summary[:2000],
            "evidence": safe_evidence,
            "first_seen": float(event.get("first_seen", time.time())),
            "last_seen": float(event.get("last_seen", time.time())),
            "notified": bool(event.get("notified", False)),
        }

    def set_reminder(
        self, session: str, provider: str, reset_at: str, estimate_percent: int | None
    ) -> None:
        if not valid_session(session):
            raise ValueError("无法取得有效私聊会话")
        provider = provider.strip()
        if not provider or len(provider) > 48 or any(ord(char) < 32 for char in provider):
            raise ValueError("工具名称长度须为 1–48 个字符")
        reset_at = parse_reset_time(reset_at)
        if estimate_percent is not None and (
            type(estimate_percent) is not int or not 0 <= estimate_percent <= 100
        ):
            raise ValueError("估算剩余比例须为 0–100")
        reminders = list(self.personal.get(session, []))
        index = next(
            (
                i
                for i, item in enumerate(reminders)
                if item["provider"].casefold() == provider.casefold()
            ),
            None,
        )
        record = {
            "provider": provider,
            "reset_at": reset_at,
            "estimate_percent": estimate_percent,
            "notified": False,
        }
        if index is None:
            if len(reminders) >= MAX_USER_REMINDERS:
                raise ValueError(f"每个私聊最多保存 {MAX_USER_REMINDERS} 项提醒")
            reminders.append(record)
        else:
            reminders[index] = record
        updated = dict(self.personal)
        updated[session] = reminders
        self._commit(personal=updated)

    def list_reminders(self, session: str) -> list[dict]:
        return [dict(item) for item in self.personal.get(session, [])]

    def remove_reminder(self, session: str, provider: str) -> bool:
        before = self.personal.get(session, [])
        after = [item for item in before if item["provider"].casefold() != provider.casefold()]
        if len(after) == len(before):
            return False
        updated = dict(self.personal)
        if after:
            updated[session] = after
        else:
            updated.pop(session, None)
        self._commit(personal=updated)
        return True

    def clear_reminders(self, session: str) -> int:
        count = len(self.personal.get(session, []))
        if count:
            updated = dict(self.personal)
            updated.pop(session, None)
            self._commit(personal=updated)
        return count

    def pending_reminders(self, now: float | None = None) -> list[tuple[str, dict]]:
        now = time.time() if now is None else now
        result = []
        for session, reminders in self.personal.items():
            for item in reminders:
                if item["notified"]:
                    continue
                reset_at = datetime.fromisoformat(item["reset_at"].replace("Z", "+00:00"))
                if reset_at.timestamp() <= now:
                    result.append((session, dict(item)))
        return result

    def mark_reminder_notified(self, session: str, provider: str, reset_at: str) -> None:
        for index, item in enumerate(self.personal.get(session, [])):
            if (
                item["provider"].casefold() == provider.casefold()
                and item["reset_at"] == reset_at
                and not item["notified"]
            ):
                reminders = self.personal[session].copy()
                reminders[index] = {**item, "notified": True}
                self._commit(personal={**self.personal, session: reminders})
                return

    def set_five_hour_reminder(
        self, session: str, provider: str, anchor_at: str, advance_minutes: int = 30
    ) -> None:
        if not valid_session(session):
            raise ValueError("无法取得有效私聊会话")
        provider = provider.strip()
        if not provider or len(provider) > 48 or any(ord(char) < 32 for char in provider):
            raise ValueError("工具名称长度须为 1–48 个字符")
        if (
            type(advance_minutes) is not int
            or not 0 <= advance_minutes <= MAX_FIVE_HOUR_ADVANCE_MINUTES
        ):
            raise ValueError(f"提前分钟须为 0–{MAX_FIVE_HOUR_ADVANCE_MINUTES} 的整数")
        anchor_at = parse_reset_time(anchor_at)
        if datetime.fromisoformat(anchor_at.replace("Z", "+00:00")).timestamp() > time.time():
            raise ValueError("最近刷新时间不能晚于当前时间")
        reminders = list(self.rolling.get(session, []))
        index = next(
            (
                i
                for i, item in enumerate(reminders)
                if item["provider"].casefold() == provider.casefold()
            ),
            None,
        )
        notified_slot = ""
        if index is not None:
            previous = reminders[index]
            if previous["anchor_at"] == anchor_at:
                notified_slot = previous["notified_slot"]
                if (
                    previous["advance_minutes"] == advance_minutes
                    and previous["provider"] == provider
                ):
                    return
        record = {
            "provider": provider,
            "anchor_at": anchor_at,
            "advance_minutes": advance_minutes,
            "notified_slot": notified_slot,
        }
        if index is None:
            if len(reminders) >= MAX_USER_REMINDERS:
                raise ValueError(f"每个私聊最多保存 {MAX_USER_REMINDERS} 项五小时提醒")
            reminders.append(record)
        else:
            reminders[index] = record
        updated = dict(self.rolling)
        updated[session] = reminders
        self._commit(rolling=updated)

    def list_five_hour_reminders(self, session: str) -> list[dict]:
        return [dict(item) for item in self.rolling.get(session, [])]

    def remove_five_hour_reminder(self, session: str, provider: str) -> bool:
        before = self.rolling.get(session, [])
        after = [item for item in before if item["provider"].casefold() != provider.casefold()]
        if len(after) == len(before):
            return False
        updated = dict(self.rolling)
        if after:
            updated[session] = after
        else:
            updated.pop(session, None)
        self._commit(rolling=updated)
        return True

    @staticmethod
    def _next_five_hour_timestamp(anchor_at: str, now: float) -> float:
        anchor = datetime.fromisoformat(anchor_at.replace("Z", "+00:00")).timestamp()
        # 锚点是已发生的刷新，首次提醒从下一个周期开始。
        cycles = max(1, math.ceil((now - anchor) / FIVE_HOUR_SECONDS))
        return anchor + cycles * FIVE_HOUR_SECONDS

    def next_five_hour_refresh(self, reminder: dict, now: float | None = None) -> str:
        now = time.time() if now is None else now
        timestamp = self._next_five_hour_timestamp(reminder["anchor_at"], now)
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")

    def pending_five_hour_reminders(self, now: float | None = None) -> list[tuple[str, dict]]:
        now = time.time() if now is None else now
        result = []
        for session, reminders in self.rolling.items():
            for item in reminders:
                # 从宽限窗口起点查找最近刷新，不回补更早的周期。
                refresh_timestamp = self._next_five_hour_timestamp(
                    item["anchor_at"], now - FIVE_HOUR_GRACE_SECONDS
                )
                next_refresh_at = datetime.fromtimestamp(refresh_timestamp, timezone.utc).isoformat(
                    timespec="seconds"
                )
                reminder_timestamp = refresh_timestamp - item["advance_minutes"] * 60
                if now >= reminder_timestamp and item["notified_slot"] < next_refresh_at:
                    pending = dict(item)
                    pending["next_refresh_at"] = next_refresh_at
                    result.append((session, pending))
        return result

    def mark_five_hour_notified(
        self,
        session: str,
        provider: str,
        next_refresh_at: str,
        anchor_at: str,
        advance_minutes: int,
    ) -> None:
        slot = parse_reset_time(next_refresh_at)
        for index, item in enumerate(self.rolling.get(session, [])):
            if (
                item["provider"].casefold() == provider.casefold()
                and item["anchor_at"] == anchor_at
                and item["advance_minutes"] == advance_minutes
                and item["notified_slot"] < slot
            ):
                reminders = self.rolling[session].copy()
                reminders[index] = {**item, "notified_slot": slot}
                self._commit(rolling={**self.rolling, session: reminders})
                return

    def set_global_subscription(self, session: str, enabled: bool) -> None:
        if not valid_session(session):
            raise ValueError("无效会话")
        updated = set(self.global_sessions)
        (updated.add if enabled else updated.discard)(session)
        self._commit(global_sessions=updated)

    def merge_events(self, incoming: list[dict], baseline: bool = False) -> list[dict]:
        if not incoming:
            return []
        now = time.time()
        updated = self.events.copy()
        fresh = []
        for raw in incoming:
            event = self._validate_event(raw)
            previous = updated.get(event["event_id"])
            if previous:
                merged = {**previous, **event}
                if EVENT_STATE_RANK.get(previous["state"], 0) > EVENT_STATE_RANK.get(
                    event["state"], 0
                ):
                    merged["state"] = previous["state"]
                evidence = previous["evidence"] + [
                    item for item in event["evidence"] if item not in previous["evidence"]
                ]
                merged["evidence"] = evidence[:12]
                merged["first_seen"] = previous["first_seen"]
                merged["notified"] = previous["notified"]
                merged["last_seen"] = previous["last_seen"]
                elapsed = now - previous["last_seen"]
                if merged != previous or not 0 <= elapsed < self.settings["poll_interval"]:
                    merged["last_seen"] = now
                updated[event["event_id"]] = merged
            else:
                event["first_seen"] = now
                event["last_seen"] = now
                event["notified"] = baseline
                updated[event["event_id"]] = event
                if not baseline:
                    fresh.append(event)
        if len(updated) > MAX_EVENTS:
            seen = {raw["event_id"] for raw in incoming}
            updated = dict(
                sorted(updated.items(), key=lambda pair: (pair[0] in seen, pair[1]["last_seen"]))[
                    -MAX_EVENTS:
                ]
            )
        if updated != self.events:
            self._commit(events=updated)
        return fresh

    def mark_event_notified(self, event_id: str) -> None:
        event = self.events.get(event_id)
        if event and not event["notified"]:
            self._commit(events={**self.events, event_id: {**event, "notified": True}})

    def update_settings(self, poll_interval: int) -> None:
        if type(poll_interval) is not int or not 300 <= poll_interval <= 3600:
            raise ValueError("检查间隔须为 300–3600 秒")
        self._commit(settings={"poll_interval": poll_interval})

    def public_snapshot(self) -> dict:
        events = sorted(self.events.values(), key=lambda item: item["last_seen"], reverse=True)[:80]
        return {
            "settings": dict(self.settings),
            "global_subscribers": len(self.global_sessions),
            "events": [dict(item) for item in events],
        }

    def _commit(self, **changes) -> None:
        personal = changes.get("personal", self.personal)
        rolling = changes.get("rolling", self.rolling)
        global_sessions = changes.get("global_sessions", self.global_sessions)
        events = changes.get("events", self.events)
        settings = changes.get("settings", self.settings)
        payload = {
            "version": 1,
            "personal": personal,
            "rolling": rolling,
            "global_sessions": sorted(global_sessions),
            "events": list(events.values()),
            "settings": settings,
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(data.encode("utf-8")) > MAX_BYTES:
            raise ValueError("额度监控数据超过大小限制")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".quota-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        self.personal = personal
        self.rolling = rolling
        self.global_sessions = set(global_sessions)
        self.events = events
        self.settings = settings
