from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone

from .link_guard import neutralize_links
from .quota_state import QuotaStore

_MAX_NOTICES = 8
_MAX_BATCH_CHARS = 3500
_NOTICE_FOOTER = "\n\n实际额度以个人账户为准。"
_BEIJING = timezone(timedelta(hours=8))
_PROVIDER_NAMES = {"antigravity": "Antigravity", "codex": "Codex", "claude": "Claude"}


def _timestamp(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def _single_line(value: object, limit: int = 500) -> str:
    if not isinstance(value, str):
        return ""
    return neutralize_links(" ".join(value.split()))[:limit]


def _notice_time(value: object) -> str:
    # 来源可能给出的是发帖或观测时间，不能当作个人到账时间。
    if not isinstance(value, str) or not value:
        return ""
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if len(value) == 10:
            return f"记录日期：{stamp.date().isoformat()}"
        if stamp.tzinfo is None:
            return f"记录时间：{stamp:%Y-%m-%d %H:%M}（未注明时区）"
        return f"记录时间：{stamp.astimezone(_BEIJING):%Y-%m-%d %H:%M}（北京时间）"
    except (ValueError, OverflowError):
        return ""


def _notice_details(event: dict) -> list[str]:
    title = _single_line(event.get("title"))
    text = event.get("summary") or ""
    sources = {item.get("source") for item in event.get("evidence", [])}
    lines = []
    if "AGY Resets" in sources:
        # 兼容存档中由采集器追加的模型、套餐后缀，仅在展示时拆出。
        suffix = re.search(r"（(?:模型范围：([^；（）]+)；)?套餐范围：all。）$", text)
        if suffix:
            text = text[: suffix.start()]
            if suffix[1]:
                lines.append("模型：" + _single_line(suffix[1].replace(", ", "、"), 160))
    if "RadarUltra" in sources:
        # 采集时已合并换行，展示时只取 Release 引文，不改动存档原文。
        text = re.split(
            r"(?:^|\s)(?:[—–-]\s*@|\[Original post\]\(|Original post:|-[ ]+Type:)",
            text,
            maxsplit=1,
            flags=re.I,
        )[0]
        text = text.strip(" >")
        if text.startswith("**") and " > " in text:
            text = text.partition(" > ")[2]
        text = text.replace("**", "").replace(r"\_", "_").replace(" > ", " ")

    summary = neutralize_links(" ".join(text.split()))
    # 已在首行展示平台和重置类型，只保留能补充信息的标题。
    generic = re.fullmatch(
        r"(?:Antigravity|Codex|Claude) (?:全体额度重置|额度重置|(?:global )?reset)|"
        r"(?:Antigravity|Codex|Claude)(?: usage limit)? · Hard reset confirmed"
        r"(?: · [A-Za-z]+ \d{1,2}, \d{4})?",
        title,
        re.I,
    )
    if title and not generic and title.casefold() != summary.casefold():
        lines.append(f"主题：{title}")
    if summary and not (generic and summary == title):
        lines.append("说明：" + _shorten_summary(summary))
    return lines


def _shorten_summary(text: str, limit: int = 500) -> str:
    if len(text) <= limit:
        return text
    preview = text[: limit - 1]
    endings = re.finditer(r"[。！？]|[.!?](?=\s)", preview)
    end = max((match.end() for match in endings), default=0)
    if end:
        return preview[:end] + "…"
    return (preview.rpartition(" ")[0] or preview).rstrip() + "…"


def _notice_evidence(evidence: list[dict]) -> list[str]:
    # 仅按通知中的地址合并展示；同一原帖的多个角色和来源仍完整保存在事件里。
    links: dict[str, list[str]] = {}
    credits: dict[str, str] = {}
    for item in evidence:
        address = item.get("evidence_url") or item.get("source_url")
        if not address:
            continue
        source = _single_line(item.get("source"), 120) or "公开追踪源"
        if item.get("evidence_kind") == "attribution":
            credits[address] = source
            continue
        sources = links.setdefault(address, [])
        if source not in sources:
            sources.append(source)

    lines = []
    for address, sources in list(links.items())[:4]:
        post = re.match(
            r"https://(?:www\.)?(?:x|twitter)\.com/(?:[^/]+/)?status/\d+\b", address, re.I
        )
        shared = "（同一原帖）" if post and len(sources) > 1 else ""
        lines.append(f"来源：{'、'.join(sources)}{shared}")
        lines.append(f"{'原帖' if post else '参考'}：{_single_line(address, 2048)}")
    for address, source in credits.items():
        lines.append(f"署名：{source} · {_single_line(address, 2048)}")
    return lines


def _notice_batches(notices: dict[str, str]):
    # 为每条序号和批末提示留出空间，纯文本回退时还要计入两次换行。
    prefix_size = len(f"{_MAX_NOTICES}/{_MAX_NOTICES} ")
    budget = _MAX_BATCH_CHARS - len(_NOTICE_FOOTER)
    batch = {}
    size = 0
    for key, text in notices.items():
        cost = len(text) + prefix_size
        if batch and (len(batch) >= _MAX_NOTICES or size + cost > budget):
            yield batch
            batch = {}
            size = 0
        batch[key] = text
        size += cost + 2
    if batch:
        yield batch


def _batch_texts(batch: dict[str, str], *, split_single: bool = False) -> list[str]:
    count = len(batch)
    texts = list(batch.values())
    if count > 1:
        texts = [f"{i}/{count} {text}" for i, text in enumerate(texts, 1)]
    elif split_single:
        # 最后一段是来源。文本回退用同一分隔符拼回，保留原来的单条排版。
        texts = texts[0].rsplit("\n\n", 1)
    texts[-1] += _NOTICE_FOOTER
    return texts


class QuotaService:
    def __init__(self, store: QuotaStore, feed, send, on_error=None, *, send_batch=None):
        self.store = store
        self.feed = feed
        self.send = send
        self.send_batch = send_batch
        self.on_error = on_error or (lambda _message: None)
        self.task: asyncio.Task | None = None
        self._check_task: asyncio.Task | None = None
        self._reminder_task: asyncio.Task | None = None
        self._reminder_lock = asyncio.Lock()
        self.closed = False
        self.last_check = 0.0
        self.last_error = ""

    async def start(self) -> None:
        if self.closed:
            raise RuntimeError("已关闭的额度服务不能重新启动")
        if self.task is not None:
            return
        self.store.load(notify_if=self._is_large_reset)
        self._reminder_task = asyncio.create_task(self._run_reminders(), name="quota-reminders")
        self.task = asyncio.create_task(self._run(), name="quota-reset-monitor")

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        tasks = [task for task in (self.task, self._reminder_task, self._check_task) if task]
        self.task = self._reminder_task = self._check_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        close = getattr(self.feed, "close", None)
        if callable(close):
            await close()

    def snapshot(self) -> dict:
        statuses = getattr(self.feed, "last_status", {})
        default_status = "unavailable" if self.last_check or self.last_error else "idle"
        sources = [
            {"name": name, "status": statuses.get(name, default_status)}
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
        if self.closed:
            return {"ok": False, "error": "额度服务已停止"}
        if self._check_task is None or self._check_task.done():
            self._check_task = asyncio.create_task(self._check_sources(), name="quota-source-check")
        return await asyncio.shield(self._check_task)

    async def _check_sources(self) -> dict:
        try:
            incoming = await self.feed.fetch()
            self.store.merge_events(
                incoming, baseline=not self.store.events, notify_if=self._is_large_reset
            )
            self.last_check = time.time()
            self.last_error = ""
        except Exception as exc:
            self.last_error = type(exc).__name__
            self.on_error(f"公开重置源读取失败（{type(exc).__name__}）")
            return {"ok": False, "error": "暂时无法读取公开重置来源"}
        try:
            await self._notify_global()
        except (OSError, ValueError) as exc:
            self.on_error(f"全局投递状态保存失败（{type(exc).__name__}）")
            return {"ok": False, "error": "全局投递状态未保存，请检查插件数据目录"}
        return {"ok": True, "events_seen": len(incoming)}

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

    @staticmethod
    def _format_notice(event: dict) -> str:
        provider = _PROVIDER_NAMES.get(event.get("provider"), "其他平台")
        status = "已确认" if event.get("state") == "confirmed" else "已报告"
        header = [f"【{provider}】临时额度重置", f"全体用户 · 追踪站{status}"]
        recorded = _notice_time(event.get("event_at"))
        if recorded:
            header.append(recorded)
        sections = (header, _notice_details(event), _notice_evidence(event.get("evidence", [])))
        return "\n\n".join("\n".join(section) for section in sections if section)

    async def _notify_global(self) -> None:
        notices = {
            key: self._format_notice(self.store.events[key])
            for key in self.store.pending_global
            if self._is_large_reset(self.store.events[key])
        }
        if not notices:
            return
        for session in sorted(self.store.global_sessions):
            selected = {
                key: text
                for key, text in notices.items()
                if session in self.store.pending_global.get(key, ())
            }
            for batch in _notice_batches(selected):
                if not all(session in self.store.pending_global.get(key, ()) for key in batch):
                    break
                texts = _batch_texts(batch, split_single=session in self.store.forward_single)
                try:
                    if len(texts) > 1 and self.send_batch is not None:
                        accepted = await self.send_batch(session, texts)
                    else:
                        accepted = await self.send(session, "\n\n".join(texts))
                except Exception as exc:
                    self.on_error(f"全局额度提醒发送失败（{type(exc).__name__}）")
                    break
                if not accepted:
                    self.on_error("全局额度提醒未被适配器接收")
                    break
                self.store.mark_global_sent(session, batch)

    async def send_due_reminders(self, now: float | None = None) -> int:
        async with self._reminder_lock:
            return await self._send_due_reminders(time.time() if now is None else now)

    async def _send_due_reminders(self, effective_now: float) -> int:
        delivered = 0
        for session, reminder in self.store.pending_reminders(effective_now):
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

        for session, reminder in self.store.pending_five_hour_reminders(effective_now):
            refresh_at = reminder["next_refresh_at"]
            local_time = datetime.fromisoformat(refresh_at.replace("Z", "+00:00")).astimezone()
            text = (
                f"【五小时额度提醒】{reminder['provider']} 的预计刷新时间："
                f"{local_time.strftime('%Y-%m-%d %H:%M %Z')}。"
                "这是按你填写的最近刷新时间每 5 小时推算的结果，"
                "不是服务商实时额度，请自行核对账户。"
            )
            try:
                if await self.send(session, text):
                    self.store.mark_five_hour_notified(
                        session,
                        reminder["provider"],
                        refresh_at,
                        reminder["anchor_at"],
                        reminder["advance_minutes"],
                    )
                    delivered += 1
            except Exception as exc:
                self.on_error(f"五小时额度提醒发送失败（{type(exc).__name__}）")
        return delivered

    async def _run(self) -> None:
        while not self.closed:
            await self.check_now()
            await asyncio.sleep(self.store.settings["poll_interval"])

    async def _run_reminders(self) -> None:
        while not self.closed:
            try:
                await self.send_due_reminders()
            except Exception as exc:
                self.on_error(f"额度提醒后台任务异常（{type(exc).__name__}）")
            await asyncio.sleep(30)
