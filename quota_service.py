from __future__ import annotations

import asyncio
import time
from datetime import datetime

from .link_guard import neutralize_links
from .quota_state import QuotaStore


def _timestamp(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def _obfuscate_url(value: str) -> str:
    return value.replace("https://", "hxxps://").replace("http://", "hxxp://").replace(".", "[.]")


def _single_line(value: object, limit: int = 500) -> str:
    if not isinstance(value, str):
        return ""
    return neutralize_links(" ".join(value.split()))[:limit]


class QuotaService:
    def __init__(self, store: QuotaStore, feed, send, on_error=None):
        self.store = store
        self.feed = feed
        self.send = send
        self.on_error = on_error or (lambda _message: None)
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.closed = False
        self.last_check = 0.0
        self.last_error = ""

    async def start(self) -> None:
        self.store.load()
        self.task = asyncio.create_task(self._run(), name="quota-reset-monitor")

    async def close(self) -> None:
        self.closed = True
        task, self.task = self.task, None
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        close = getattr(self.feed, "close", None)
        if callable(close):
            await close()

    def snapshot(self) -> dict:
        statuses = getattr(self.feed, "last_status", {})
        sources = [
            {"name": name, "status": statuses.get(name, "unavailable")}
            for name in (
                "retro_codex",
                "retro_claude",
                "codex_resets",
                "resettoken",
                "radarultra_releases",
                "agyresets_mcp",
            )
        ]
        return {
            **self.store.public_snapshot(),
            "last_check": self.last_check,
            "source_error": self.last_error,
            "sources": sources,
        }

    async def check_now(self) -> dict:
        async with self.lock:
            try:
                incoming = await self.feed.fetch()
                before = {key: dict(value) for key, value in self.store.events.items()}
                merged = self.store.merge_events(incoming, baseline=not before)
                self.last_check = time.time()
                self.last_error = ""
                for event in merged:
                    if self._is_large_reset(event):
                        await self._notify_global(event)
                for raw in incoming:
                    prior = before.get(raw.get("event_id"))
                    current = self.store.events.get(raw.get("event_id"))
                    if (
                        prior
                        and current
                        and not prior.get("notified")
                        and self._is_large_reset(current)
                    ):
                        await self._notify_global(current)
                return {"ok": True, "events_seen": len(incoming)}
            except Exception as exc:
                self.last_error = type(exc).__name__
                self.on_error(f"公开重置源读取失败（{type(exc).__name__}）")
                return {"ok": False, "error": "暂时无法读取公开重置来源"}

    @staticmethod
    def _is_large_reset(event: dict) -> bool:
        evidence = event.get("evidence")
        has_actionable_evidence = isinstance(evidence, list) and any(
            isinstance(item, dict)
            and item.get("evidence_kind") != "attribution"
            and bool(item.get("evidence_url") or item.get("source_url"))
            for item in evidence
        )
        return (
            event.get("kind") == "temporary_reset"
            and event.get("scope") == "all"
            and event.get("state") in {"reported", "confirmed"}
            and has_actionable_evidence
        )

    async def _notify_global(self, event: dict) -> None:
        if event.get("notified"):
            return
        kind = (
            "临时额度重置完成报告"
            if event.get("state") in {"reported", "confirmed"}
            else "额度重置公告"
        )
        state_label = "已报告完成；实际到账时间与套餐范围仍以平台账户为准"
        title = _single_line(event.get("title")) or "发现一次性重置事件"
        provider = _single_line(event.get("provider"), 80) or "其他"
        summary = _single_line(event.get("summary")) or state_label
        lines = [
            f"【额度重置情报】{title}",
            f"平台：{provider}；范围：{event.get('scope', '未说明')}；状态：{kind}",
            f"说明：{summary}",
        ]
        evidence = event.get("evidence", [])
        if evidence:
            lines.append("证据来源：")
            for item in evidence[:4]:
                source = _single_line(item.get("source"), 120) or "公开追踪源"
                label = _single_line(item.get("label") or item.get("evidence_kind"), 300) or "记录"
                address = _single_line(item.get("evidence_url") or item.get("source_url"), 2048)
                address_text = f"（{_obfuscate_url(address)}）" if address else ""
                lines.append(f"- {source}：{label}{address_text}")
        lines.append(
            "注意：不同追踪站可能引用同一原始公告，不等于多份独立确认；个人额度请自行查看服务商账户。"
        )
        sessions = tuple(self.store.global_sessions)
        if not sessions:
            return
        delivered_all = True
        for session in sessions:
            try:
                if not await self.send(session, "\n".join(lines)):
                    delivered_all = False
            except Exception as exc:
                delivered_all = False
                self.on_error(f"全局额度提醒发送失败（{type(exc).__name__}）")
        if delivered_all:
            self.store.mark_event_notified(event["event_id"])

    async def send_due_reminders(self, now: float | None = None) -> int:
        delivered = 0
        for session, reminder in self.store.pending_reminders(now):
            reset_at = reminder["reset_at"]
            estimate = reminder.get("estimate_percent")
            local_time = datetime.fromisoformat(reset_at.replace("Z", "+00:00")).astimezone()
            text = (
                f"【个人额度提醒】{reminder['provider']} 的预估重置时间已到："
                f"{local_time.strftime('%Y-%m-%d %H:%M %Z')}。"
            )
            if estimate is not None:
                text += f"你手动填写的重置前剩余估算为 {estimate}%；这不是服务商实时额度。"
            text += "本提醒只按你在私聊中填写的时间发送；请到服务商账户核对实际额度。"
            try:
                if await self.send(session, text):
                    self.store.mark_reminder_notified(session, reminder["provider"], reset_at)
                    delivered += 1
            except Exception as exc:
                self.on_error(f"个人额度提醒发送失败（{type(exc).__name__}）")
        return delivered

    async def _run(self) -> None:
        next_poll = 0.0
        while not self.closed:
            try:
                await self.send_due_reminders()
                now = time.time()
                if now >= next_poll:
                    await self.check_now()
                    next_poll = time.time() + self.store.settings["poll_interval"]
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.on_error(f"额度提醒后台任务异常（{type(exc).__name__}）")
                await asyncio.sleep(30)
