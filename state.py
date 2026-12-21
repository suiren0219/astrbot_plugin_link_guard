from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def valid_session(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        self.enabled: set[str] = set()

    def load(self) -> None:
        if not self.path.exists():
            self.enabled = set()
            return
        if self.path.stat().st_size > 1024 * 1024:
            raise ValueError("会话配置文件超过大小限制")
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, dict)
            or payload.get("version") != 1
            or not isinstance(payload.get("enabled_sessions"), list)
        ):
            raise ValueError("会话配置文件格式无效")
        sessions = payload["enabled_sessions"]
        if len(sessions) > 10_000 or any(not valid_session(item) for item in sessions):
            raise ValueError("会话配置包含无效数据")
        self.enabled = set(sessions)

    def set_enabled(self, session: str, enabled: bool) -> None:
        if not valid_session(session):
            raise ValueError("无法取得有效的会话标识")
        updated = set(self.enabled)
        if enabled:
            updated.add(session)
        else:
            updated.discard(session)
        self._save(updated)
        self.enabled = updated

    def is_enabled(self, session: object) -> bool:
        return valid_session(session) and session in self.enabled

    def _save(self, sessions: set[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(
            {"version": 1, "enabled_sessions": sorted(sessions)},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        fd, temporary = tempfile.mkstemp(prefix=".link-guard-", suffix=".tmp", dir=self.path.parent)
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
