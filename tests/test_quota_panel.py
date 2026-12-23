import asyncio
import json

from astrbot_plugin_link_guard.quota_panel import MAX_BODY, QuotaPanel
from astrbot_plugin_link_guard.quota_state import QuotaStore


class FakeRequest:
    def __init__(self, body: bytes = b"", username: str = "admin"):
        self.headers = {"Content-Type": "application/json"}
        self.username = username
        self._request = self
        self._body = body
        self.total_read = 0

    @property
    def _body(self) -> bytes:
        return self.body_data

    @_body.setter
    def _body(self, body: bytes) -> None:
        self.body_data = body
        self.total_read = 0
        self.headers["Content-Length"] = str(len(body))

    async def stream(self):
        offset = 0
        while offset < len(self.body_data):
            chunk = self.body_data[offset : offset + 4096]
            offset += len(chunk)
            self.total_read += len(chunk)
            yield chunk


class FakeWeb:
    def __init__(self, request: FakeRequest):
        self.request = request

    def json_response(self, data: dict, status_code: int = 200, headers=None):
        return {"status": status_code, "data": data, "headers": headers or {}}


class FakeService:
    def __init__(self, store: QuotaStore):
        self.store = store
        self.last_check = 0

    def snapshot(self):
        return {
            **self.store.public_snapshot(),
            "last_check": self.last_check,
            "source_error": "",
            "sources": [
                {"name": "retro_codex", "status": "ok"},
                {"name": "retro_claude", "status": "ok"},
                {"name": "codex_resets", "status": "unavailable"},
                {"name": "resettoken", "status": "ok"},
            ],
        }

    async def check_now(self):
        self.last_check = 1
        return {"ok": True, "events_seen": 3}


class FakePlugin:
    def __init__(self, store: QuotaStore):
        self.quota_service = FakeService(store)


def make_panel(tmp_path) -> tuple[QuotaPanel, FakePlugin]:
    store = QuotaStore(tmp_path / "quota.json")
    store.load()
    plugin = FakePlugin(store)
    web = FakeWeb(FakeRequest())
    return QuotaPanel(plugin, web), plugin


def test_status_returns_csrf_and_sources(tmp_path) -> None:
    panel, _plugin = make_panel(tmp_path)
    response = asyncio.run(panel.dispatch("GET", "status"))
    assert response["status"] == 200
    assert response["data"]["sources"][0]["name"] == "retro_codex"
    assert response["data"]["version"] == "0.4.4"
    assert response["data"]["csrf"]
    assert response["headers"]["Cache-Control"] == "no-store"


def test_settings_requires_csrf_and_valid_interval(tmp_path) -> None:
    panel, plugin = make_panel(tmp_path)
    status = asyncio.run(panel.dispatch("GET", "status"))
    token = status["data"]["csrf"]

    panel.web.request._body = json.dumps({"poll_interval": 600, "csrf": "wrong"}).encode()
    denied = asyncio.run(panel.dispatch("POST", "settings"))
    assert denied["status"] == 403
    assert plugin.quota_service.store.settings["poll_interval"] == 900

    panel.web.request._body = json.dumps({"poll_interval": 600, "csrf": token}).encode()
    saved = asyncio.run(panel.dispatch("POST", "settings"))
    assert saved["status"] == 200
    assert plugin.quota_service.store.settings["poll_interval"] == 600


def test_refresh_requires_json_and_csrf(tmp_path) -> None:
    panel, _plugin = make_panel(tmp_path)
    status = asyncio.run(panel.dispatch("GET", "status"))
    token = status["data"]["csrf"]

    panel.web.request._body = json.dumps({"csrf": token}).encode()
    response = asyncio.run(panel.dispatch("POST", "refresh"))
    assert response == {
        "status": 200,
        "data": {"ok": True, "events_seen": 3},
        "headers": {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    }


def test_unauthenticated_dashboard_is_rejected(tmp_path) -> None:
    panel, _plugin = make_panel(tmp_path)
    panel.web.request.username = ""
    response = asyncio.run(panel.dispatch("GET", "status"))
    assert response["status"] == 401


def test_chunked_oversized_body_is_bounded_and_rejected(tmp_path) -> None:
    panel, _plugin = make_panel(tmp_path)
    request = panel.web.request
    request._body = b"x" * (MAX_BODY + 100)
    request.headers.pop("Content-Length", None)

    response = asyncio.run(panel.dispatch("POST", "settings"))
    assert response["status"] == 413
    assert request.total_read <= MAX_BODY + 4096


def test_cross_origin_post_is_rejected_before_body_read(tmp_path) -> None:
    panel, _plugin = make_panel(tmp_path)
    request = panel.web.request
    request.headers["Origin"] = "https://evil.example"
    request.headers["Host"] = "astrbot.example"
    request._body = json.dumps({"poll_interval": 600}).encode()

    response = asyncio.run(panel.dispatch("POST", "settings"))
    assert response["status"] == 403
    assert request.total_read == 0


def test_status_never_exposes_personal_reminder_data(tmp_path) -> None:
    panel, plugin = make_panel(tmp_path)
    plugin.quota_service.store.set_reminder(
        "platform:bot:FriendMessage:private-42",
        "SecretTool",
        "2026-12-31T09:30+08:00",
        12,
    )

    response = asyncio.run(panel.dispatch("GET", "status"))
    assert "SecretTool" not in json.dumps(response)
    assert "private-42" not in json.dumps(response)
