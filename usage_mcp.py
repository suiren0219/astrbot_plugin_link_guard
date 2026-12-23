from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__:
    from . import antigravity_usage, codex_usage
else:
    # -I 排除当前工作目录；只从已解压的程序目录加载两个读取器。
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import antigravity_usage
    import codex_usage

VERSION = "0.4.4"
SERVER = "link-guard-usage"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_LINE = 64 * 1024
TOOLS = {
    "get_codex_usage": (
        "只读本机 Codex 线程统计、近期 token 分项和历史限额窗口，不是账户余额或账单。",
        codex_usage.usage_snapshot,
    ),
    "get_antigravity_usage": (
        "只读本机反重力活动账户的配额池、分窗和同账户模型缓存。区分各自采集时间，非实时。",
        antigravity_usage.local_snapshot,
    ),
}


def client_config(kind: str) -> str:
    command = Path(sys.executable).as_posix()
    args = ["-I", "-B", Path(__file__).resolve().as_posix()]
    if kind == "codex":
        return (
            f"[mcp_servers.{SERVER}]\n"
            f"command = {json.dumps(command, ensure_ascii=False)}\n"
            f"args = {json.dumps(args, ensure_ascii=False)}"
        )
    return json.dumps({"mcpServers": {SERVER: {"command": command, "args": args}}}, indent=2)


def error(request_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def tool_result(text: str, *, failed: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


class UsageServer:
    def __init__(self) -> None:
        self.initialized = False
        self.ready = False

    def handle(self, message: object) -> dict | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error(None, -32600, "无效的 JSON-RPC 请求")
        method = message.get("method")
        if "id" not in message:
            if method == "notifications/initialized" and self.initialized:
                self.ready = True
            return None
        request_id = message["id"]
        if type(request_id) not in (int, str) or not isinstance(method, str):
            return error(None, -32600, "无效的请求编号或方法")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return error(request_id, -32602, "参数应为对象")
        if method == "initialize":
            requested = params.get("protocolVersion")
            if self.initialized or not isinstance(requested, str):
                return error(request_id, -32600, "初始化请求无效或重复")
            self.initialized = True
            result = {
                "protocolVersion": requested if requested in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER, "version": VERSION},
            }
        elif method == "ping":
            result = {}
        elif not self.ready:
            return error(request_id, -32002, "请先完成 MCP 初始化")
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": name,
                        "description": description,
                        "inputSchema": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                        "annotations": {"readOnlyHint": True, "openWorldHint": False},
                    }
                    for name, (description, _) in TOOLS.items()
                ]
            }
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS:
                return error(request_id, -32602, "未知的本机用量工具")
            if params.get("arguments", {}) != {}:
                result = tool_result("此工具不接受参数，请使用空对象。", failed=True)
            else:
                try:
                    result = tool_result(TOOLS[name][1]())
                except Exception:
                    result = tool_result("读取失败，请在本机检查数据文件和权限。", failed=True)
        else:
            return error(request_id, -32601, "不支持的方法")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve() -> None:
    server = UsageServer()
    stream = sys.stdin.buffer
    while line := stream.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = stream.readline(MAX_LINE + 1)
            response = error(None, -32600, "请求超过 64 KiB")
        else:
            try:
                message = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                response = error(None, -32700, "无法解析 JSON")
            else:
                response = server.handle(message)
        if response is not None:
            print(json.dumps(response, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="本机只读用量 MCP（stdio）")
    parser.add_argument("--config", choices=("json", "codex"), help="仅打印客户端配置并退出")
    args = parser.parse_args()
    if args.config:
        sys.stdout.buffer.write((client_config(args.config) + "\n").encode())
    else:
        serve()
