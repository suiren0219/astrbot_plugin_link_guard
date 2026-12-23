from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MAX_FILE_SIZE = 2 * 1024 * 1024
_DEFAULT_RELATIVE_PATH = Path("AntigravityContextMeter") / "accounts_v1.json"


def usage_snapshot(path: Path | None = None) -> str:
    """Return a private, redacted Antigravity quota summary from ContextMeter."""
    source = path or _configured_path()
    try:
        if source.is_symlink() or not source.is_file():
            return "没有找到 AntigravityContextMeter 的本地用量快照。"
        if source.stat().st_size > _MAX_FILE_SIZE:
            return "本地用量快照超过安全读取上限，未读取。"
        with source.open("rb") as handle:
            raw = handle.read(_MAX_FILE_SIZE + 1)
        if len(raw) > _MAX_FILE_SIZE:
            return "本地用量快照超过安全读取上限，未解析。"
        payload = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return "无法读取 AntigravityContextMeter 的本地用量快照。"

    accounts = payload.get("accounts") if isinstance(payload, dict) else None
    if not isinstance(accounts, dict) or not accounts:
        return "本地快照中没有可用的 Antigravity 用量。"

    active = payload.get("activeAccountEmail")
    account = accounts.get(active) if isinstance(active, str) else None
    if account is None and not active and len(accounts) == 1:
        account = next(iter(accounts.values()))
    snapshot = account.get("quotaSnapshot") if isinstance(account, dict) else None
    if not isinstance(snapshot, dict):
        return "没有可用的活动账户快照，请在 ContextMeter 确认当前账户并刷新。"

    fetched_at = _iso_time(snapshot.get("fetchedAtMs"))
    plan = snapshot.get("planTierName")
    if plan not in ("Google AI Pro", "Google AI Ultra", "Google AI Plus", "Free", "Google AI Free"):
        plan = "未标注"
    lines = [
        "Antigravity 本机用量快照（ContextMeter 历史采集，非实时）：",
        f"套餐 {plan}；采集时间 {fetched_at or '未知'}",
    ]
    pools = snapshot.get("pools")
    if not isinstance(pools, list) or not pools:
        lines.append("暂无配额池数据。")
    else:
        for index, pool in enumerate(pools[:16], 1):
            if not isinstance(pool, dict):
                continue
            remaining = _fraction_text(pool.get("remainingFraction"))
            reset_at = _reset_time(pool.get("resetTimeIso"))
            if not reset_at and isinstance(pool.get("buckets"), list):
                resets = {
                    _reset_time(bucket.get("resetTimeIso"))
                    for bucket in pool["buckets"]
                    if isinstance(bucket, dict)
                }
                if len(resets) == 1:
                    reset_at = resets.pop()
            lines.append(f"  配额池 {index}：剩余 {remaining}；重置时间 {reset_at or '未提供'}")
    lines.append("上述比例仅代表采集时刻。本工具未上传用量到 AGY Resets。")
    return "\n".join(lines)


def _configured_path() -> Path:
    override = os.environ.get("ANTIGRAVITY_CONTEXT_METER_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / _DEFAULT_RELATIVE_PATH
    return Path.home() / "AppData" / "Local" / _DEFAULT_RELATIVE_PATH


def _fraction_text(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "未知"
    if not 0 <= value <= 1:
        return "未知"
    return f"{value * 100:.1f}%"


def _iso_time(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return ""
    try:
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


def _reset_time(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 40:
        return ""
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return ""
        return stamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OverflowError, ValueError):
        return ""
