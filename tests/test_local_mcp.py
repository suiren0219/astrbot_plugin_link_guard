from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from io import BytesIO
from pathlib import Path

import pytest
from astrbot_plugin_link_guard import usage_mcp
from astrbot_plugin_link_guard.tools import package


def request(method, number, **params):
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


def initialize(version="2025-06-18"):
    return request(
        "initialize",
        0,
        protocolVersion=version,
        capabilities={},
        clientInfo={"name": "offline-test", "version": "1"},
    )


READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


@pytest.fixture
def local_program(tmp_path: Path):
    files = package.sources("local-mcp")
    package.validate(files, "local-mcp")
    directory = tmp_path / "本地 MCP"
    directory.mkdir()
    with zipfile.ZipFile(BytesIO(package.payload(files))) as archive:
        assert archive.namelist() == list(files)
        for name in files:
            assert Path(name).name == name and name not in {".", ".."}
            (directory / name).write_bytes(archive.read(name))
    return [sys.executable, "-I", "-B", str(directory / "usage_mcp.py")]


def test_generated_configs_point_to_extracted_server(local_program, tmp_path: Path):
    def generate(kind):
        return subprocess.check_output(
            [*local_program, "--config", kind], cwd=tmp_path, encoding="utf-8", timeout=10
        )

    config = json.loads(generate("json"))["mcpServers"]["link-guard-usage"]
    assert Path(config["command"]) == Path(sys.executable)
    assert config["args"][:2] == ["-I", "-B"]
    assert Path(config["args"][2]) == Path(local_program[-1])
    toml = generate("codex")
    assert toml.startswith("[mcp_servers.link-guard-usage]\n")
    if sys.version_info >= (3, 11):
        import tomllib

        assert tomllib.loads(toml)["mcp_servers"]["link-guard-usage"] == config


def test_extracted_server_handshake_and_queries(local_program, tmp_path: Path):
    db = tmp_path / "state_5.sqlite"
    with closing(sqlite3.connect(db)) as connection:
        connection.executescript(
            "CREATE TABLE threads(tokens_used INTEGER, updated_at_ms INTEGER, title TEXT);"
            "INSERT INTO threads VALUES(5432, 1750000000000, 'not-for-output');"
        )
    meter = tmp_path / "meter.json"
    meter.write_text(
        json.dumps(
            {
                "accounts": {
                    "not-for-output": {"quotaSnapshot": {"pools": [{"remainingFraction": 0.73}]}}
                }
            }
        ),
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "CODEX_HOME": str(tmp_path),
        "CODEX_STATE_DB": str(db),
        "CODEX_SESSIONS_DIR": str(tmp_path / "sessions"),
        "ANTIGRAVITY_CONTEXT_METER_FILE": str(meter),
    }
    messages = [
        request("tools/list", "before"),
        initialize(),
        READY,
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}},
        request("ping", "alive"),
        request("tools/list", 1),
        request("tools/call", 2, name="get_codex_usage"),
        request("tools/call", 3, name="get_antigravity_usage", arguments={}),
        request("tools/call", 4, name="get_codex_usage", arguments={"path": "not-for-output"}),
        request("tools/call", 5, name="submit_usage"),
        request("resources/read", 6),
    ]
    result = subprocess.run(
        local_program,
        cwd=tmp_path,
        env=env,
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=10,
    )
    assert not result.stderr and "not-for-output" not in result.stdout
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [msg["id"] for msg in replies] == ["before", 0, "alive", 1, 2, 3, 4, 5, 6]
    assert replies[0]["error"]["code"] == -32002
    assert replies[1]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[1]["result"]["serverInfo"]["version"] == package.VERSION
    assert replies[2]["result"] == {}
    tools = replies[3]["result"]["tools"]
    assert {tool["name"] for tool in tools} == {"get_codex_usage", "get_antigravity_usage"}
    assert all(tool["annotations"]["readOnlyHint"] for tool in tools)
    assert "5,432" in replies[4]["result"]["content"][0]["text"]
    assert "73.0%" in replies[5]["result"]["content"][0]["text"]
    assert replies[6]["result"]["isError"] is True
    assert replies[7]["error"]["code"] == -32602
    assert replies[8]["error"]["code"] == -32601


def test_invalid_frames_recover_and_eof_exits(local_program, tmp_path: Path):
    result = subprocess.run(
        local_program,
        cwd=tmp_path,
        input=b"{broken\n"
        + b"x" * 90000
        + b"\n"
        + json.dumps(request("ping", 23)).encode()
        + b"\n",
        capture_output=True,
        check=True,
        timeout=10,
    )
    first, second, ping = [json.loads(line) for line in result.stdout.splitlines()]
    assert first["error"]["code"] == -32700 and second["error"]["code"] == -32600
    assert ping == {"jsonrpc": "2.0", "id": 23, "result": {}}


def test_tool_error_does_not_echo_reader_details(monkeypatch):
    def fail():
        raise OSError("private-path")

    monkeypatch.setitem(usage_mcp.TOOLS, "get_codex_usage", ("mock", fail))
    server = usage_mcp.UsageServer()
    assert (
        server.handle(initialize("unsupported"))["result"]["protocolVersion"] in usage_mcp.PROTOCOLS
    )
    assert server.handle(READY) is None
    result = server.handle(request("tools/call", 2, name="get_codex_usage"))
    assert result["result"]["isError"] and "private-path" not in str(result)
