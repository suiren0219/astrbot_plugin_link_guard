from __future__ import annotations

import json
import secrets
import time
from urllib.parse import urlsplit

MAX_BODY = 16 * 1024


class PayloadTooLarge(ValueError):
    pass


class QuotaPanel:
    GET_ROUTES = ("status",)
    POST_ROUTES = ("settings", "refresh")

    def __init__(self, plugin, web_api=None):
        if web_api is None:
            from astrbot.api import web as web_api
        self.plugin = plugin
        self.web = web_api
        self.tokens: dict[str, str] = {}
        self.last_action = 0.0
        self.busy = False

    def response(self, data: dict, status: int = 200):
        return self.web.json_response(
            data,
            status_code=status,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    async def payload(self) -> dict:
        request = self.web.request
        content_type = request.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type != "application/json":
            raise ValueError("请求必须使用 JSON")
        content_length = request.headers.get("Content-Length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except (TypeError, ValueError):
                raise ValueError("请求长度无效") from None
            if declared_length < 0:
                raise ValueError("请求长度无效")
            if declared_length > MAX_BODY:
                raise PayloadTooLarge("请求内容过大")
        raw_request = getattr(request, "_request", request)
        stream = getattr(raw_request, "stream", None)
        if not callable(stream):
            raise ValueError("请求体无法安全读取")
        raw = bytearray()
        async for chunk in stream():
            if not isinstance(chunk, (bytes, bytearray)):
                raise ValueError("请求体格式无效")
            if len(raw) + len(chunk) > MAX_BODY:
                raise PayloadTooLarge("请求内容过大")
            raw.extend(chunk)
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ValueError("请求必须是有效 JSON") from None
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    async def dispatch(self, method: str, endpoint: str):
        request = self.web.request
        username = request.username
        if not isinstance(username, str) or not username.strip():
            return self.response({"error": "请先登录 AstrBot Dashboard"}, 401)
        service = self.plugin.quota_service
        if service is None:
            return self.response({"error": "额度服务尚未初始化或正在停止"}, 503)
        endpoint = endpoint.strip("/")
        if method == "GET" and endpoint == "status":
            if username not in self.tokens:
                if len(self.tokens) >= 64:
                    self.tokens.clear()
                self.tokens[username] = secrets.token_urlsafe(32)
            return self.response(
                {**service.snapshot(), "csrf": self.tokens[username], "version": "0.3.0"}
            )
        if method != "POST" or endpoint not in self.POST_ROUTES:
            return self.response({"error": "接口不存在"}, 404)
        try:
            origin = request.headers.get("Origin")
            host = request.headers.get("Host")
            if origin and (not host or urlsplit(origin).netloc != host):
                return self.response({"error": "不允许跨站操作"}, 403)
            data = await self.payload()
            token = data.pop("csrf", None)
            expected = self.tokens.get(username)
            if (
                not isinstance(token, str)
                or not token.isascii()
                or not expected
                or not secrets.compare_digest(token, expected)
            ):
                return self.response({"error": "页面授权已过期，请刷新管理页"}, 403)
            if self.busy or time.monotonic() - self.last_action < 1:
                return self.response({"error": "操作正在处理，请稍后再试"}, 429)
            self.busy = True
            self.last_action = time.monotonic()
            try:
                if endpoint == "settings":
                    if set(data) != {"poll_interval"}:
                        raise ValueError("设置字段无效")
                    self.plugin.quota_service.store.update_settings(data["poll_interval"])
                    return self.response({"ok": True, "settings": dict(service.store.settings)})
                if data:
                    raise ValueError("刷新请求不能包含额外字段")
                return self.response(await service.check_now())
            finally:
                self.busy = False
        except PayloadTooLarge:
            return self.response({"error": "请求内容过大"}, 413)
        except (ValueError, TypeError):
            return self.response({"error": "参数无效，请检查提交内容和取值范围"}, 400)
        except Exception as exc:
            return self.response(
                {"error": f"操作失败（{type(exc).__name__}），请检查插件日志"}, 503
            )
