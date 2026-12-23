from __future__ import annotations

import heapq
import json
import os
import re
import sqlite3
import stat
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

try:
    from compression import zstd
except ImportError:
    try:
        from backports import zstd
    except ImportError:
        zstd = None

_MAX_DB_SIZE = 64 * 1024 * 1024
_MAX_SESSION_FILES = 32
_MAX_SESSION_WORKERS = 4
_MAX_ENTRIES_PER_ROOT = 8192
_TAIL_BYTES = 256 * 1024
_MAX_ZSTD_BYTES = 8 * 1024 * 1024
_PLANS = {"free", "go", "plus", "pro", "team", "business", "enterprise", "edu"}
_TOKEN_LABELS = (
    ("input_tokens", "输入"),
    ("cached_input_tokens", "其中缓存输入"),
    ("output_tokens", "输出"),
    ("reasoning_output_tokens", "其中推理输出"),
    ("total_tokens", "合计"),
)


def _last_usage(payload: dict, timestamp: str) -> dict | None:
    info = payload.get("info")
    usage = info.get("last_token_usage") if isinstance(info, dict) else None
    if not isinstance(usage, dict) or not timestamp:
        return None
    safe = {}
    for key, _ in _TOKEN_LABELS:
        value = usage.get(key)
        if type(value) is int and 0 <= value <= 10**15:
            safe[key] = value
    if not safe or safe.get("cached_input_tokens", 0) > safe.get("input_tokens", 0):
        return None
    if safe.get("reasoning_output_tokens", 0) > safe.get("output_tokens", 0):
        return None
    return {"timestamp": timestamp, **safe}


def usage_snapshot(db_path: Path | None = None, sessions_dir: Path | None = None) -> str:
    """Return local thread aggregates and the latest available limit snapshot."""
    database_summary = _read_database(db_path or _configured_db())
    rate_summary, usage = _read_session_data(sessions_dir)
    lines = ["Codex 本地用量快照（非实时）："]
    if database_summary is None and not rate_summary and not usage:
        lines.append("没有找到可用的 Codex 本地用量记录。")
    if database_summary is None and db_path is None and not os.getenv("CODEX_STATE_DB"):
        root = Path(os.getenv("CODEX_SQLITE_HOME") or _codex_home()).expanduser()
        try:
            if _is_link(root.lstat()):
                lines.append(
                    "数据库目录为联接或符号链接，已跳过。可用 CODEX_STATE_DB 指定可信的真实文件。"
                )
        except OSError:
            pass
    if database_summary is not None:
        threads, tokens, updated_at = database_summary
        lines.append(
            f"本地会话：{threads} 个；线程 token 合计：{tokens:,}；最近更新：{updated_at or '未知'}"
        )
    if usage:
        parts = [f"{label} {usage[field]:,}" for field, label in _TOKEN_LABELS if field in usage]
        lines.append(f"近期单次 token 记录（{usage['timestamp']}）：" + "；".join(parts))
        lines.append("缓存输入包含在输入中，推理输出包含在输出中；不重复相加。")
    if rate_summary:
        lines.append(f"限额记录时间：{rate_summary.get('timestamp') or '未知'}")
        if plan := rate_summary.get("plan_type"):
            lines.append(f"会话限额计划：{plan}")
        if reached := rate_summary.get("rate_limit_reached_type"):
            lines.append(f"最近限额状态：{reached}")
        for scope in ("primary", "secondary", "credits", "individual_limit"):
            if fields := rate_summary.get(scope):
                lines.append(f"{scope}：" + ", ".join(f"{k}={v}" for k, v in fields.items()))
        now = int(time.time())
        for key, remaining, observed, reset, _minutes in quota_windows(rate_summary):
            if not observed or not reset or remaining is None:
                status = "采集时间、重置时间或比例不完整，当前剩余未知"
            elif not -60 <= now - observed <= 3600 or reset <= max(now, observed):
                status = "快照已过期或时间异常，当前剩余未知"
            else:
                status = f"采集时剩余 {remaining:.1f}%"
            lines.append(f"{key}：{status}。")
        if not any(rate_summary.get(k) for k in ("primary", "secondary", "individual_limit")):
            lines.append("记录中没有可用的限额窗口，剩余额度未知。")
    else:
        lines.append("近期会话未记录有效的限额窗口，剩余额度未知。请在 Codex 用 /status 核对。")
    lines.append("本地统计不等于账户余额或账单；本工具不读取 auth.json。")
    return "\n".join(lines)


def quota_windows(summary: dict) -> Iterator[tuple[str, float | None, int, int, int | None]]:
    """从脱敏限额元数据提取窗口，绝不使用累计 token 或余额估算。"""

    def seconds(stamp: str | None) -> int:
        if not stamp:
            return 0
        return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())

    observed = seconds(summary.get("timestamp"))
    for scope in ("primary", "secondary", "individual_limit"):
        fields = summary.get(scope)
        if not fields:
            continue
        remaining = fields.get("remaining_percent")
        if (used := fields.get("used_percent")) is not None:
            if remaining is not None and abs(remaining + used - 100) > 0.1:
                remaining = None
            else:
                remaining = 100 - used
        reset = fields.get("resets_at") or fields.get("reset_at") or fields.get("reset_at_ms")
        minutes = fields.get("window_minutes")
        duration = fields.get("window_seconds")
        if minutes is None and type(duration) is int and duration % 60 == 0:
            minutes = duration // 60
        yield scope, remaining, observed, seconds(reset), minutes


def read_windows(sessions_dir: Path | None = None) -> list[dict]:
    summary = _read_rate_limits(sessions_dir) or {}
    rows = []
    now = int(time.time())
    for slot, remaining, observed, reset, minutes in quota_windows(summary):
        if remaining is None or not observed or not -60 <= now - observed <= 3600:
            continue
        if reset <= max(now, observed):
            continue
        row = {
            "slot": slot,
            "remaining": round(remaining, 1),
            "observed_at": observed,
            "reset_at": reset,
        }
        if type(minutes) is int and 0 < minutes <= 525600:
            row["minutes"] = minutes
        rows.append(row)
    return rows


def _codex_home() -> Path:
    override = os.environ.get("CODEX_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".codex"


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _configured_db() -> Path | None:
    override = os.environ.get("CODEX_STATE_DB", "").strip()
    if override:
        return Path(override).expanduser()
    sqlite_home = os.environ.get("CODEX_SQLITE_HOME", "").strip()
    root = Path(sqlite_home).expanduser() if sqlite_home else _codex_home()
    try:
        if _is_link(root.lstat()):
            return None
        candidates = []
        for path in root.glob("state_*.sqlite"):
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and not _is_link(info) and info.st_size <= _MAX_DB_SIZE:
                candidates.append((info.st_mtime_ns, path))
        return max(candidates)[1] if candidates else None
    except OSError:
        return None


def _read_database(path: Path | None) -> tuple[int, int, str] | None:
    if path is None:
        return None
    try:
        info = path.lstat()
        if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_DB_SIZE:
            return None
        uri = path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as connection:
            row = connection.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(tokens_used) FILTER (
                           WHERE typeof(tokens_used) = 'integer' AND tokens_used >= 0
                       ), 0),
                       MAX(updated_at_ms)
                FROM threads
                """
            ).fetchone()
    except (OSError, sqlite3.Error, ValueError):
        return None
    return row[0], row[1], _iso_time(row[2], milliseconds=True)


def _session_roots(directory: Path | None) -> tuple[Path, ...]:
    override = os.environ.get("CODEX_SESSIONS_DIR", "").strip()
    if directory is not None or override:
        root = directory or Path(override).expanduser()
        if not (root / "sessions").is_dir() and not (root / "archived_sessions").is_dir():
            return (root,)
    else:
        root = _codex_home()
    if root.is_symlink():
        return ()
    return root / "sessions", root / "archived_sessions"


def _session_files(root: Path) -> Iterator[tuple[int, Path]]:
    # Codex 按年月日建目录；优先遍历新日期，限制每个根目录的枚举成本。
    pending = [(root, 0)]
    remaining = _MAX_ENTRIES_PER_ROOT
    while pending and remaining:
        folder, depth = pending.pop()
        children = []
        try:
            if _is_link(folder.lstat()):
                continue
            with os.scandir(folder) as entries:
                for entry in islice(entries, remaining):
                    remaining -= 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if _is_link(info):
                        continue
                    if stat.S_ISDIR(info.st_mode) and depth < 5:
                        children.append((Path(entry.path), depth + 1))
                    elif stat.S_ISREG(info.st_mode) and (
                        entry.name.endswith(".jsonl")
                        or (
                            zstd
                            and entry.name.endswith(".jsonl.zst")
                            and info.st_size <= _MAX_ZSTD_BYTES
                        )
                    ):
                        yield info.st_mtime_ns, Path(entry.path)
        except OSError:
            continue
        pending.extend(sorted(children))


def _read_session_data(root: Path | None) -> tuple[dict | None, dict | None]:
    candidates = (item for folder in _session_roots(root) for item in _session_files(folder))
    files = [path for _, path in heapq.nlargest(_MAX_SESSION_FILES, candidates)]
    if not files:
        return None, None
    # 单次 token 分项不能遮蔽其他文件或同一文件较早的有效限额。
    latest = _read_rate_limits_file(files[0]) or {}
    usage = latest.get("last_usage")
    if latest.get("limits") or len(files) == 1:
        return latest.get("limits"), usage
    with ThreadPoolExecutor(max_workers=_MAX_SESSION_WORKERS) as pool:
        for start in range(1, len(files), _MAX_SESSION_WORKERS):
            batch = files[start : start + _MAX_SESSION_WORKERS]
            for result in pool.map(_read_rate_limits_file, batch):
                if not result:
                    continue
                candidate = result.get("last_usage")
                if candidate and (not usage or candidate["timestamp"] > usage["timestamp"]):
                    usage = candidate
                if result.get("limits"):
                    return result["limits"], usage
    return None, usage


def _read_rate_limits(root: Path | None) -> dict[str, Any] | None:
    return _read_session_data(root)[0]


def _read_rate_limits_file(path: Path) -> dict[str, Any] | None:
    try:
        info = path.lstat()
        if _is_link(info) or not stat.S_ISREG(info.st_mode):
            return None
        if path.name.endswith(".jsonl.zst"):
            if zstd is None or info.st_size > _MAX_ZSTD_BYTES:
                return None
            options = {zstd.DecompressionParameter.window_log_max: 23}
            tail = bytearray()
            total = 0
            try:
                with zstd.open(path, options=options) as handle:
                    while chunk := handle.read(64 * 1024):
                        total += len(chunk)
                        if total > _MAX_ZSTD_BYTES:
                            return None
                        tail.extend(chunk)
                        del tail[: -(_TAIL_BYTES + 1)]
            except (zstd.ZstdError, EOFError):
                return None
            return _parse_tail(tail, total > len(tail))
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            offset = max(0, size - _TAIL_BYTES - 1)
            handle.seek(offset)
            tail = handle.read(_TAIL_BYTES + 1)
            result = _parse_tail(tail, offset > 0)
            if (result and result.get("limits")) or not offset:
                return result
            # 最后一条记录可能跨过初始边界。只再向前读取一次，合计最多约 1 MiB。
            start = max(0, size - 4 * _TAIL_BYTES - 1)
            handle.seek(start)
            return _parse_tail(handle.read(offset - start) + tail, start > 0)
    except OSError:
        return None


def _parse_tail(tail: bytes | bytearray, truncated: bool) -> dict[str, Any] | None:
    if b'"rate_limits"' not in tail and b'"last_token_usage"' not in tail:
        return None
    if truncated:
        tail = tail.partition(b"\n")[2]
    result = {}
    for line in reversed(tail.splitlines()):
        if b'"rate_limits"' not in line and b'"last_token_usage"' not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type", "event_msg") != "event_msg":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict) or payload.get("type", "token_count") != "token_count":
            continue
        stamp = _iso_time(event.get("timestamp"))
        if (
            "last_usage" not in result
            and event.get("type") == "event_msg"
            and payload.get("type") == "token_count"
        ):
            if usage := _last_usage(payload, stamp):
                result["last_usage"] = usage
        raw = payload.get("rate_limits")
        if isinstance(raw, dict) and (limits := _redact_rate_limits(raw)):
            limits["timestamp"] = stamp
            result["limits"] = limits
            break
    return result or None


def _redact_rate_limits(value: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in ("primary", "secondary", "credits", "individual_limit"):
        item = value.get(key)
        if not isinstance(item, dict):
            continue
        safe = {}
        for field in (
            "used_percent",
            "remaining_percent",
            "used",
            "remaining",
            "limit",
            "window_minutes",
            "window_seconds",
            "balance",
        ):
            number = item.get(field)
            if field == "balance" and isinstance(number, str):
                if re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", number):
                    safe[field] = number
                continue
            maximum = 100 if field.endswith("_percent") else 10**15
            if type(number) in (int, float) and 0 <= number <= maximum:
                safe[field] = number
        for field in ("is_reached", "has_credits", "unlimited"):
            if type(item.get(field)) is bool:
                safe[field] = item[field]
        for field in ("resets_at", "reset_at", "reset_at_ms"):
            if reset := _iso_time(item.get(field), milliseconds=field == "reset_at_ms"):
                safe[field] = reset
        if safe:
            result[key] = safe
    reached = value.get("rate_limit_reached_type")
    if reached in ("primary", "secondary", "credits", "usage_limit_reached", "rate_limit_reached"):
        result["rate_limit_reached_type"] = reached
    plan = value.get("plan_type")
    if result and isinstance(plan, str) and plan.lower().removeprefix("chatgpt ") in _PLANS:
        result["plan_type"] = plan
    return result


def _iso_time(value: Any, *, milliseconds: bool = False) -> str:
    try:
        if type(value) in (int, float) and value > 0:
            stamp = datetime.fromtimestamp(value / 1000 if milliseconds else value, timezone.utc)
        elif isinstance(value, str) and len(value) <= 40:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return ""
        else:
            return ""
        return stamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return ""
