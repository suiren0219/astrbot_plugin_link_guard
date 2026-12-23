import json
import zipfile
from io import BytesIO

import pytest
from astrbot_plugin_link_guard.tools import package


def test_mcp_config_is_packaged_and_matches_both_guides() -> None:
    files = package.sources()
    package.validate(files)
    with zipfile.ZipFile(BytesIO(package.payload(files))) as archive:
        config = json.loads(archive.read("mcp.json"))
    assert list(config["mcpServers"]) == ["agy-resets"]
    snippet = json.dumps(config, separators=(",", ":")).encode()
    assert snippet in files["README.md"]
    assert snippet in files["views/dashboard/index.html"]


def test_local_package_is_independent_and_uses_a_local_template() -> None:
    files = package.sources("local-mcp")
    package.validate(files, "local-mcp")
    assert set(files) == {
        "README.md",
        "LICENSE",
        "usage_mcp.py",
        "codex_usage.py",
        "antigravity_usage.py",
        "mcp.json",
    }
    plugin = package.sources()
    assert "usage_mcp.py" not in plugin and "main.py" in plugin
    for name in ("codex_usage.py", "antigravity_usage.py"):
        assert files[name] == plugin[name]
    files["mcp.json"] = plugin["mcp.json"]
    with pytest.raises(ValueError, match="本机 MCP 模板"):
        package.validate(files, "local-mcp")


def test_two_archives_are_deterministic_and_not_interchangeable(tmp_path) -> None:
    for target, other in (("astrbot", "local-mcp"), ("local-mcp", "astrbot")):
        files = package.sources(target)
        data = package.payload(files)
        path = tmp_path / f"{target}.zip"
        path.write_bytes(data)
        size, _ = package.verify(path, target)
        assert size == len(data)
        with pytest.raises(ValueError):
            package.verify(path, other)


@pytest.mark.parametrize(
    "invalid",
    [
        b"{}",
        b"not-json",
        b'{"mcpServers":{"extra":{}}}',
        b'{"mcpServers":{},"mcpServers":{"agy-resets":{"transport":"streamable_http",'
        b'"url":"https://agyresets.com/mcp"}}}',
    ],
)
def test_packaging_rejects_invalid_or_ambiguous_config(invalid: bytes) -> None:
    files = package.sources()
    files["mcp.json"] = invalid
    with pytest.raises(ValueError):
        package.validate(files)
