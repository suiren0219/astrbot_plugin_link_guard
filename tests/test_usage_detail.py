from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_link_guard import antigravity_usage as agy
from astrbot_plugin_link_guard import codex_usage as codex
from astrbot_plugin_link_guard import usage_mcp

NOW = 1798000000


@pytest.fixture
def sources(tmp_path, monkeypatch):
    meter = tmp_path / "meter.json"
    cache = tmp_path / "history.json"
    monkeypatch.setenv("ANTIGRAVITY_CONTEXT_METER_FILE", str(meter))
    monkeypatch.setenv("ANTIGRAVITY_USAGE_CACHE_FILE", str(cache))
    monkeypatch.setattr(agy, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: NOW))
    pool = {
        "poolKey": "shared_gemini_main",
        "remainingFraction": 0.4,
        "models": [{"modelIds": ["private-a", "private-b"]}],
        "title": "private-title",
        "buckets": [
            {"windowKey": "weekly", "remainingFraction": 0.6401, "resetAtMs": (NOW + 9000) * 1000},
            {"windowKey": "5h", "remainingFraction": 0.4, "resetAtMs": (NOW + 900) * 1000},
        ],
    }
    snap = {
        "staleThresholdMs": 180000,
        "fetchedAtMs": (NOW - 180) * 1000,
        "planTierName": "Google AI Pro",
        "pools": [pool],
    }
    data = {
        "activeAccountEmail": "private-active",
        "accounts": {"private-active": {"quotaSnapshot": snap}},
    }
    info = {"remainingFraction": 0.9164, "resetTime": "2026-12-23T06:00:00Z"}
    status = {
        "status": "identified",
        "tierName": "Google AI Pro",
        "updatedAt": "2026-12-23T04:25:40Z",
        "cascadeModelConfigs": [
            {"modelId": "private-a", "quotaInfo": info},
            {"modelId": "private-b", "quotaInfo": info},
            {"modelId": "private-unmatched", "quotaInfo": {"remainingFraction": 0.2222}},
        ],
    }
    history = {
        "todayKey": datetime.fromtimestamp(NOW).date().isoformat(),
        "savedAt": NOW * 1000,
        "out": {
            "accountScopeVerified": True,
            "isAccountSwitched": False,
            "currentAccountEmail": "private-active",
            "rawPlanStatus": status,
            "recentRequestLogs": ["private-body"],
            "summary": {"todayTokens": 12345, "monthTokens": 78900, "id": "private-id"},
        },
    }
    meter.write_text(json.dumps(data), encoding="utf-8")
    cache.write_text(json.dumps(history), encoding="utf-8")
    return meter, cache, data, history


def test_separate_windows_cache_and_aggregate(sources, monkeypatch):
    meter, _, _, _ = sources
    text = usage_mcp.TOOLS["get_antigravity_usage"][1]()
    assert "Gemini · 5 小时：记录时剩余 40.00%" in text
    assert "Gemini · 每周：记录时剩余 64.01%" in text
    assert "Gemini（2 项配置）：记录时剩余 91.64%" in text
    assert "22.22%" not in text and "private" not in text
    assert "12,345" in text and "78,900" in text
    assert "模型配置缓存" not in agy.usage_snapshot(meter)
    assert "快照已过期" not in text
    assert [(r["slot"], r["minutes"]) for r in agy.read_windows(meter)] == [(1, 300), (1, 10080)]
    monkeypatch.setattr(agy, "time", SimpleNamespace(time=lambda: NOW + 1))
    assert "快照已过期" in agy.local_snapshot()
    assert not agy.read_windows(meter)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("currentAccountEmail", "private-other"),
        ("accountScopeVerified", 1),
        ("isAccountSwitched", True),
        ("isAccountSwitched", None),
        ("rawPlanStatus", {}),
    ],
)
def test_cache_scope_must_be_verified(sources, field, value):
    _, cache, _, history = sources
    history["out"][field] = value
    cache.write_text(json.dumps(history), encoding="utf-8")
    text = agy.local_snapshot()
    assert "模型配置缓存" not in text and "本机统计" not in text
    assert "64.01%" in text and "private" not in text


def test_history_is_optional_and_never_changes_window_times(sources, monkeypatch):
    meter, cache, data, history = sources
    pool = data["accounts"]["private-active"]["quotaSnapshot"]["pools"][0]
    pool["buckets"][1]["hasResetTime"] = False
    pool["buckets"][1]["remainingFraction"] = 1
    meter.write_text(json.dumps(data), encoding="utf-8")
    assert "5 小时：记录时剩余 100.00%；重置时间 未提供" in agy.local_snapshot()
    assert [r["minutes"] for r in agy.read_windows()] == [10080]
    history["out"]["rawPlanStatus"]["updatedAt"] = "invalid-private"
    cache.write_text(json.dumps(history), encoding="utf-8")
    assert "模型配置缓存" not in agy.local_snapshot()
    cache.write_text("{", encoding="utf-8")
    assert "64.01%" in agy.local_snapshot()
    monkeypatch.setattr(agy, "_MAX_CACHE_SIZE", 1)
    cache.write_text(json.dumps(history), encoding="utf-8")
    assert "64.01%" in agy.local_snapshot()
    monkeypatch.delenv("ANTIGRAVITY_USAGE_CACHE_FILE")
    monkeypatch.setattr(agy, "_history", lambda *args: pytest.fail("不得访问默认缓存"))
    assert "64.01%" in agy.local_snapshot()


def _usage_event() -> dict:
    return {
        "type": "event_msg",
        "timestamp": "2026-12-23T04:26:40Z",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {
                    "input_tokens": 4500,
                    "cached_input_tokens": 4300,
                    "output_tokens": 42,
                    "reasoning_output_tokens": 9,
                    "total_tokens": 4542,
                    "title": "private-title",
                },
                "total_token_usage": {"total_tokens": 99999},
            },
            "rate_limits": {"limit_id": "private-limit", "primary": None, "secondary": None},
        },
    }


def test_usage_is_not_a_limit_or_a_bill(tmp_path: Path, sources):
    path = tmp_path / "recent.jsonl"
    rec = _usage_event()
    path.write_text(json.dumps(rec), encoding="utf-8")
    text = codex.usage_snapshot(tmp_path / "absent.sqlite", tmp_path)
    assert "输入 4,500" in text and "缓存输入 4,300" in text
    assert "输出 42" in text and "推理输出 9" in text and "合计 4,542" in text
    assert "剩余额度未知" in text and "99,999" not in text and "private" not in text
    assert not codex.read_windows(tmp_path)
    rec["payload"]["info"]["last_token_usage"] = {"input_tokens": True, "output_tokens": -1}
    path.write_text(json.dumps(rec), encoding="utf-8")
    assert "近期单次" not in codex.usage_snapshot(tmp_path / "absent.sqlite", tmp_path)


@pytest.mark.parametrize("same_file", [True, False])
def test_token_only_events_preserve_older_windows(tmp_path, sources, same_file, monkeypatch):
    late = tmp_path / "newest.jsonl"
    early = tmp_path / "older.jsonl"
    older = _usage_event()
    older["timestamp"] = "2026-12-23T04:25:40Z"
    older["payload"].pop("info")
    older["payload"]["rate_limits"]["primary"] = {
        "used_percent": 74,
        "window_minutes": 300,
        "resets_at": NOW + 1800,
    }
    first = json.dumps(older).encode() + b"\n"
    last = json.dumps(_usage_event()).encode() + b"\n"
    if same_file:
        late.write_bytes(first + b"x" * codex._TAIL_BYTES + b"\n" + last)
    else:
        early.write_bytes(first)
        os.utime(early, (NOW - 100, NOW - 100))
        late.write_bytes(last)
        os.utime(late, (NOW, NOW))
    text = codex.usage_snapshot(tmp_path / "absent.sqlite", tmp_path)
    assert "合计 4,542" in text and "采集时剩余 26.0%" in text
    assert codex.read_windows(tmp_path)[0]["remaining"] == 26
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: NOW + 1800))
    assert not codex.read_windows(tmp_path)
