from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest
from astrbot_plugin_link_guard import codex_usage
from astrbot_plugin_link_guard.codex_usage import usage_snapshot


def _make_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY,
            tokens_used INTEGER,
            updated_at_ms INTEGER
        );
        INSERT INTO threads VALUES ('thread-a', 1200, 1797658388896);
        INSERT INTO threads VALUES ('thread-b', 800, 1797658488896);
        """
    )
    connection.close()


def test_usage_snapshot_returns_local_tokens_and_redacted_limits(tmp_path: Path) -> None:
    database = tmp_path / "state_5.sqlite"
    _make_database(database)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "rollout.jsonl").write_text(
        json.dumps(
            {
                "payload": {
                    "rate_limits": {
                        "limit_id": "private-limit-id",
                        "plan_type": "ChatGPT Plus",
                        "rate_limit_reached_type": None,
                        "primary": {"remaining_percent": 62, "reset_at": "2026-12-22T12:00:00Z"},
                        "credits": {"remaining": 7},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    result = usage_snapshot(database, sessions)

    assert "2 个" in result
    assert "2,000" in result
    assert "ChatGPT Plus" in result
    assert "remaining_percent=62" in result
    assert "private-limit-id" not in result
    assert "auth.json" in result


def _record(percent: int) -> bytes:
    return (
        json.dumps(
            {
                "type": "event_msg",
                "timestamp": "2026-01-01T08:00:00+08:00",
                "payload": {
                    "type": "token_count",
                    "rate_limits": {
                        "primary": {
                            "used_percent": percent,
                            "window_minutes": 300,
                            "resets_at": 1767243600,
                        },
                        "credits": {"balance": "10.5", "has_credits": True, "unlimited": False},
                    },
                },
            }
        )
        + "\n"
    ).encode()


def test_home_and_archived_sessions(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CODEX_STATE_DB", raising=False)
    monkeypatch.delenv("CODEX_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    database_dir = tmp_path / "db #1"
    database_dir.mkdir()
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(database_dir))
    _make_database(database_dir / "state_5.sqlite")
    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    (archive / "old.jsonl").write_bytes(_record(75))
    text = usage_snapshot()
    assert "2,000" in text and "used_percent=75" in text
    assert "window_minutes=300" in text and "resets_at=2026-01-01T05:00:00Z" in text
    assert "2026-01-01T00:00:00Z" in text and "balance=10.5" in text
    assert "has_credits=True" in text and "unlimited=False" in text
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "new.jsonl").write_bytes(_record(22))
    monkeypatch.setenv("CODEX_SESSIONS_DIR", str(custom))
    monkeypatch.setenv("CODEX_STATE_DB", str(tmp_path / "missing.sqlite"))
    text = usage_snapshot()
    assert "used_percent=22" in text and "2,000" not in text and "used_percent=75" not in text


def test_empty_or_bad_limits_do_not_hide_last_valid_record(tmp_path: Path) -> None:
    path = tmp_path / "rollout.jsonl"
    invalid = {
        "payload": {
            "rate_limits": {
                "plan_type": "private-value",
                "rate_limit_reached_type": "private-value",
                "primary": {"used_percent": 101, "remaining": True, "reset_at": "private-value"},
                "credits": {"balance": "private-value"},
            }
        }
    }
    path.write_bytes(
        _record(18) + _record(39) + json.dumps(invalid).encode() + b'\n{"rate_limits":'
    )
    text = usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    assert "used_percent=39" in text and "used_percent=18" not in text
    assert "private-value" not in text
    path.write_bytes(json.dumps(invalid).encode())
    assert "没有找到" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)


def test_scan_prioritizes_recent_files_and_stops_in_batches(tmp_path: Path, monkeypatch) -> None:
    for n in range(40):
        path = tmp_path / f"{n}.jsonl"
        path.write_bytes(_record(n))
        os.utime(path, (1700000000 + n,) * 2)
    seen = []
    original = codex_usage._read_rate_limits_file

    def read(path):
        seen.append(path)
        return original(path)

    monkeypatch.setattr(codex_usage, "_read_rate_limits_file", read)
    text = usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    assert "used_percent=39" in text and len(seen) == 1
    seen.clear()
    (tmp_path / "39.jsonl").write_bytes(b'{"payload":{"rate_limits":{}}}\n')
    text = usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    assert "used_percent=38" in text and len(seen) <= 5
    seen.clear()
    monkeypatch.setattr(codex_usage, "_read_rate_limits_file", seen.append)
    assert "没有找到" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    assert len(seen) == 32


def test_plain_tail_expands_once_but_is_bounded(tmp_path: Path) -> None:
    path = tmp_path / "large.jsonl"
    padding = b"x" * codex_usage._TAIL_BYTES
    path.write_bytes(_record(11) + padding + b"\n")
    assert "used_percent=11" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    path.write_bytes(_record(11) + padding * 5 + b"\n")
    assert "没有找到" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)


@pytest.mark.skipif(codex_usage.zstd is None, reason="未安装可选 zstd 解码器")
def test_compressed_session_and_output_limit(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "archive.jsonl.zst"
    path.write_bytes(codex_usage.zstd.compress(b"x" * 320000 + b"\n" + _record(64)))
    assert "used_percent=64" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    monkeypatch.setattr(codex_usage, "_MAX_ZSTD_BYTES", 200000)
    assert "没有找到" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)
    path.write_bytes(b"invalid")
    assert "没有找到" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path)


def test_usage_snapshot_handles_missing_files(tmp_path: Path) -> None:
    assert "没有找到" in usage_snapshot(tmp_path / "missing.sqlite", tmp_path / "sessions")
