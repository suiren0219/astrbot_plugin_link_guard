from __future__ import annotations

import json
import os
import stat
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MAX_FILE_SIZE = 2 * 1024 * 1024
_MAX_CACHE_SIZE = 8 * 1024 * 1024
_DEFAULT_RELATIVE_PATH = Path("AntigravityContextMeter") / "accounts_v1.json"
_POOL_LABELS = {"shared_gemini_main": "Gemini", "shared_3p_pool": "Claude / GPT"}
_WINDOWS = {"5h": (300, "5 小时"), "weekly": (10080, "每周")}


def _bounded_json(source: Path, limit: int) -> dict:
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise FileNotFoundError
    if info.st_size > limit:
        raise OverflowError
    with source.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise OverflowError
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _fraction(item: dict) -> float | None:
    value = item.get("remainingFraction")
    if type(value) in (float, int) and 0 <= value <= 1:
        return value
    return None


def _reset(item: dict) -> str:
    if item.get("hasResetTime") is False:
        return ""
    iso = _reset_time(item.get("resetTimeIso"))
    ms = _iso_time(item.get("resetAtMs")).replace("+00:00", "Z")
    if ms and iso and ms != iso:
        return ""
    return iso or ms


def _windows(pool: dict) -> list[dict]:
    buckets = pool.get("buckets")
    if not isinstance(buckets, list) or len(buckets) > 16:
        return []
    windows = []
    for key, (minutes, label) in _WINDOWS.items():
        records = [b for b in buckets if isinstance(b, dict) and b.get("windowKey") == key]
        if len(records) != 1:
            continue
        item = records[0]
        windows.append(
            {"minutes": minutes, "label": label, "fraction": _fraction(item), "reset": _reset(item)}
        )
    return windows


def _model_slots(pools: list) -> dict[str, int]:
    slots: dict[str, int] = {}
    for index, pool in enumerate(pools[:16], 1):
        if not isinstance(pool, dict) or pool.get("noPermission"):
            continue
        models = pool.get("models")
        if not isinstance(models, list):
            continue
        for model in models[:64]:
            if not isinstance(model, dict) or model.get("noPermission"):
                continue
            ids = model.get("modelIds")
            if not isinstance(ids, list):
                continue
            for key in ids[:64]:
                if isinstance(key, str) and 0 < len(key) <= 256:
                    slots[key] = index if slots.get(key, index) == index else 0
    return slots


def _history(source: Path, active: str, pools: list, plan: str) -> dict:
    try:
        if source.resolve(strict=True) != source.absolute():
            return {}
        data = _bounded_json(source, _MAX_CACHE_SIZE)
    except (OSError, ValueError, OverflowError, RuntimeError):
        return {}
    out = data.get("out")
    if (
        not isinstance(out, dict)
        or out.get("accountScopeVerified") is not True
        or out.get("isAccountSwitched") is not False
        or out.get("currentAccountEmail") != active
    ):
        return {}
    # 只使用原始套餐记录自己的时间，不把文件落盘或统计更新时间当成额度采集时间。
    status = out.get("rawPlanStatus")
    if (
        not isinstance(status, dict)
        or status.get("status") != "identified"
        or plan == "未标注"
        or status.get("tierName") != plan
    ):
        return {}
    updated = _reset_time(status.get("updatedAt"))
    configs = status.get("cascadeModelConfigs")
    if not updated or not isinstance(configs, list) or len(configs) > 256:
        return {}
    slots = _model_slots(pools)
    seen = set()
    groups: Counter = Counter()
    for model in configs:
        if not isinstance(model, dict) or any(
            model.get(k) for k in ("disabled", "unavailable", "isHistorical")
        ):
            continue
        key = model.get("modelId")
        info = model.get("quotaInfo")
        if not isinstance(key, str) or not slots.get(key) or not isinstance(info, dict):
            continue
        if key in seen:
            return {}
        seen.add(key)
        fraction = _fraction(info)
        if fraction is not None:
            groups[slots[key], fraction, _reset_time(info.get("resetTime"))] += 1
    result = {"updated": updated, "groups": groups}
    summary = out.get("summary")
    saved = _iso_time(data.get("savedAt"))
    if isinstance(summary, dict) and saved:
        try:
            day = datetime.fromisoformat(saved).astimezone().date().isoformat()
        except (OSError, ValueError, OverflowError):
            return result
        if day == data.get("todayKey"):
            result["day"] = day
            result["saved"] = saved
            for field in ("todayTokens", "monthTokens"):
                value = summary.get(field)
                if type(value) is int and 0 <= value <= 10**15:
                    result[field] = value
    return result


def read_quota(path: Path | None = None, *, history: Path | None = None) -> dict | str:
    """只返回已校验的活动账户配额字段，或固定的失败提示。"""
    source = path or _configured_path()
    try:
        payload = _bounded_json(source, _MAX_FILE_SIZE)
    except FileNotFoundError:
        return "没有找到 AntigravityContextMeter 的本地用量快照。"
    except OverflowError:
        return "本地用量快照超过安全读取上限，未读取。"
    except (OSError, ValueError, RecursionError):
        return "无法读取 AntigravityContextMeter 的本地用量快照。"

    accounts = payload.get("accounts")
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
    threshold = snapshot.get("staleThresholdMs")
    ttl = min(3600, threshold / 1000) if type(threshold) is int and threshold > 0 else 3600
    quota: dict = {"plan": plan, "observed_at": fetched_at, "pools": [], "ttl": ttl}
    pools = snapshot.get("pools")
    if isinstance(pools, list):
        for index, pool in enumerate(pools[:16], 1):
            if not isinstance(pool, dict) or pool.get("noPermission"):
                continue
            reset_at = _reset(pool)
            buckets = pool.get("buckets")
            if not reset_at and isinstance(buckets, list) and 0 < len(buckets) <= 16:
                resets = {_reset(b) if isinstance(b, dict) else "" for b in buckets}
                if len(resets) == 1 and pool.get("hasResetTime") is not False:
                    reset_at = resets.pop()
            key = pool.get("poolKey")
            label = _POOL_LABELS.get(key, "") if isinstance(key, str) else ""
            quota["pools"].append(
                {
                    "slot": index,
                    "label": label,
                    "fraction": _fraction(pool),
                    "reset": reset_at,
                    "windows": _windows(pool),
                }
            )
        if history is not None and isinstance(active, str) and active.strip():
            quota["history"] = _history(history, active, pools, plan)
    return quota


def _seconds(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()) if value else 0


def read_windows(path: Path | None = None) -> list[dict]:
    quota = read_quota(path)
    if isinstance(quota, str) or not quota["observed_at"]:
        return []
    observed = _seconds(quota["observed_at"])
    now = int(time.time())
    if not -60 <= now - observed <= quota["ttl"]:
        return []
    rows = []
    for pool in quota["pools"]:
        for item in pool["windows"] or [pool]:
            reset = _seconds(item["reset"])
            if item["fraction"] is None or reset <= max(now, observed):
                continue
            row = {
                "slot": pool["slot"],
                "remaining": round(item["fraction"] * 100, 1),
                "observed_at": observed,
                "reset_at": reset,
            }
            if "minutes" in item:
                row["minutes"] = item["minutes"]
            rows.append(row)
    return rows


def local_snapshot() -> str:
    # 自定义账户文件不得混入默认用户的统计缓存。只在本机 MCP 使用此补充来源。
    alternate = os.environ.get("ANTIGRAVITY_USAGE_CACHE_FILE", "").strip()
    history = Path(alternate).expanduser() if alternate else None
    if not history and not os.environ.get("ANTIGRAVITY_CONTEXT_METER_FILE", "").strip():
        history = Path.home() / ".gemini" / "antigravity" / "token_history_snapshot_cache_v1.json"
    return usage_snapshot(history=history)


def _age(observed: int, now: int, ttl: float) -> str:
    if not observed or observed > now + 60:
        return "采集时间缺失或异常，当前剩余未知"
    elapsed = max(0, now - observed)
    label = "快照已过期，当前剩余未知" if elapsed > ttl else "仅代表记录时刻"
    return f"距今 {elapsed // 60} 分钟；{label}"


def _detail(fraction: float | None, reset: str, now: int) -> str:
    pct = f"{fraction * 100:.2f}%" if fraction is not None else "未知"
    passed = "（重置时间已过）" if reset and _seconds(reset) <= now else ""
    return f"记录时剩余 {pct}；重置时间 {reset or '未提供'}{passed}"


def usage_snapshot(path: Path | None = None, *, history: Path | None = None) -> str:
    quota = read_quota(path, history=history)
    if isinstance(quota, str):
        return quota
    fetched_at = quota["observed_at"]
    observed = _seconds(fetched_at)
    now = int(time.time())
    lines = [
        "Antigravity 本机用量快照（ContextMeter 历史采集，非实时）：",
        f"套餐 {quota['plan']}；采集时间 {fetched_at or '未知'}",
        f"分窗快照：{_age(observed, now, quota['ttl'])}。",
    ]
    labels = {}
    if not quota["pools"]:
        lines.append("暂无配额池数据。")
    for pool in quota["pools"]:
        index = pool["slot"]
        labels[index] = pool["label"] or f"配额池 {index}"
        fraction = pool["fraction"]
        remaining = f"{fraction * 100:.1f}%" if fraction is not None else "未知"
        reset = pool["reset"]
        lines.append(f"  配额池 {index}：剩余 {remaining}；重置时间 {reset or '未提供'}")
        if reset and _seconds(reset) <= now:
            lines.append("  该池原定重置时间已过，当前剩余未知。")
        for window in pool["windows"]:
            detail = _detail(window["fraction"], window["reset"], now)
            lines.append(f"  {labels[index]} · {window['label']}：{detail}")
    cache = quota.get("history")
    if cache:
        if cache["groups"]:
            stamp = cache["updated"]
            lines.append(f"模型配置缓存：{stamp}；{_age(_seconds(stamp), now, quota['ttl'])}。")
            lines.append("窗口类型未标明，不替代分窗额度。相同记录合并显示，不累加。")
            for (slot, fraction, reset), count in list(cache["groups"].items())[:32]:
                lines.append(f"  {labels[slot]}（{count} 项配置）：{_detail(fraction, reset, now)}")
        if "todayTokens" in cache and "monthTokens" in cache:
            lines.append(
                f"本机统计（{cache['day']}，缓存于 {cache['saved']}）："
                f"当日 {cache['todayTokens']:,} token；"
                f"当月 {cache['monthTokens']:,} token。统计不等于余额。"
            )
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
