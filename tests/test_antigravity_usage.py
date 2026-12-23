from __future__ import annotations

import json
from pathlib import Path

from astrbot_plugin_link_guard.antigravity_usage import usage_snapshot


def test_usage_snapshot_returns_only_redacted_quota_fields(tmp_path: Path) -> None:
    source = tmp_path / "accounts.json"
    source.write_text(
        json.dumps(
            {
                "activeAccountEmail": "private@example.test",
                "accounts": {
                    "private@example.test": {
                        "privateMetadata": "must-not-be-returned",
                        "quotaSnapshot": {
                            "fetchedAtMs": 1797658388896,
                            "planTierName": "Google AI Pro",
                            "pools": [
                                {
                                    "remainingFraction": 0.42,
                                    "resetTimeIso": "2026-12-22T12:00:00Z",
                                }
                            ],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    result = usage_snapshot(source)

    assert "Google AI Pro" in result
    assert "剩余 42.0%" in result
    assert "2026-12-22T12:00:00Z" in result
    assert "private@example.test" not in result
    assert "must-not-be-returned" not in result
    assert "未上传" in result


def test_usage_snapshot_rejects_symlink(tmp_path: Path) -> None:
    source = tmp_path / "accounts.json"
    target = tmp_path / "target.json"
    target.write_text('{"accounts":{}}', encoding="utf-8")
    try:
        source.symlink_to(target)
    except OSError:
        return

    assert "没有找到" in usage_snapshot(source)


def test_only_active_snapshot_and_validated_fields_are_returned(tmp_path: Path) -> None:
    source = tmp_path / "accounts.json"
    data = {
        "activeAccountEmail": "active",
        "accounts": {
            "inactive": {"quotaSnapshot": {"pools": [{"remainingFraction": 0.11}]}},
            "active": {
                "quotaSnapshot": {
                    "planTierName": "do-not-return",
                    "pools": [
                        {"remainingFraction": 0.27, "resetTimeIso": "do-not-return"},
                        {
                            "remainingFraction": True,
                            "buckets": [
                                {"resetTimeIso": "2026-01-01T01:00:00Z"},
                                {"resetTimeIso": "2026-01-02T01:00:00Z"},
                            ],
                        },
                    ],
                }
            },
        },
    }
    source.write_text(json.dumps(data), encoding="utf-8")
    result = usage_snapshot(source)
    assert "27.0%" in result and "11.0%" not in result
    assert "do-not-return" not in result and "2026-01" not in result
    assert "非实时" in result
    del data["activeAccountEmail"]
    source.write_text(json.dumps(data), encoding="utf-8")
    assert "确认当前账户" in usage_snapshot(source)


def test_usage_snapshot_handles_missing_or_invalid_data(tmp_path: Path) -> None:
    assert "没有找到" in usage_snapshot(tmp_path / "missing.json")
    source = tmp_path / "accounts.json"
    source.write_text("not-json", encoding="utf-8")
    assert "无法读取" in usage_snapshot(source)
