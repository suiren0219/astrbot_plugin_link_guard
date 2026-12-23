from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import stat
import sys
import zipfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "__init__.py",
    "main.py",
    "messages.py",
    "state.py",
    "link_guard.py",
    "quota_state.py",
    "quota_service.py",
    "quota_panel.py",
    "reset_feed.py",
    "antigravity_usage.py",
    "codex_usage.py",
    "metadata.yaml",
    "requirements.txt",
    "mcp.json",
    "README.md",
    "LICENSE",
    "views/dashboard/index.html",
    "views/dashboard/style.css",
    "views/dashboard/app.js",
)
LOCAL_MCP_FILES = (
    "usage_mcp.py",
    "antigravity_usage.py",
    "codex_usage.py",
    "local_mcp/mcp.json",
    "local_mcp/README.md",
    "LICENSE",
)
PACKAGES = {"astrbot": FILES, "local-mcp": LOCAL_MCP_FILES}
FIXED_TIME = (2020, 1, 1, 0, 0, 0)
VERSION = "0.4.4"


def sources(target: str = "astrbot") -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for name in PACKAGES[target]:
        path = ROOT / name
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            raise ValueError(f"缺少普通文件或发现符号链接：{name}")
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"不是普通文件：{name}")
        result[name.removeprefix("local_mcp/")] = path.read_bytes()
    return result


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("MCP 配置不允许重复键")
    return mapping


def validate(files: dict[str, bytes], target: str = "astrbot") -> None:
    names = [name.removeprefix("local_mcp/") for name in PACKAGES[target]]
    if list(files) != names:
        raise ValueError("文件清单与目标包不一致")
    for name, body in files.items():
        if name.endswith(".py"):
            ast.parse(body.decode("utf-8"), filename=name, feature_version=(3, 10))
    if f"v{VERSION}" not in files["README.md"].decode("utf-8"):
        raise ValueError("教程缺少当前版本")
    config = json.loads(files["mcp.json"], object_pairs_hook=_unique_keys)
    if target == "local-mcp":
        template = {
            "command": "python",
            "args": ["-I", "-B", "D:/Apps/LinkGuard/usage_mcp.py"],
        }
        if config != {"mcpServers": {"link-guard-usage": template}}:
            raise ValueError("本机 MCP 模板只能启动指定的 stdio 入口")
        if f'VERSION = "{VERSION}"' not in files["usage_mcp.py"].decode("utf-8"):
            raise ValueError("本机 MCP 版本不一致")
        return
    metadata = files["metadata.yaml"].decode("utf-8")
    required = {
        "name": "astrbot_plugin_link_guard",
        "display_name": "会话链接净化",
        "version": f"v{VERSION}",
        "author": "suiren0219",
    }
    for key, value in required.items():
        if not re.search(
            rf"^{re.escape(key)}:\s*['\"]?{re.escape(value)}['\"]?\s*$", metadata, re.M
        ):
            raise ValueError(f"metadata.yaml 中 {key} 字段缺失或与源码不一致")
    if 'astrbot_version: ">=4.30.0,<5"' not in metadata:
        raise ValueError("Dashboard 插件页要求 AstrBot >=4.30.0")
    if "- name: dashboard\n    target: plugin_page\n    title: 额度与重置" not in metadata:
        raise ValueError("metadata.yaml 中缺少 Dashboard 插件页声明")
    if "@filter.on_decorating_result()" not in files["main.py"].decode("utf-8"):
        raise ValueError("缺少发送前结果净化钩子")
    expected_mcp = {
        "mcpServers": {
            "agy-resets": {"transport": "streamable_http", "url": "https://agyresets.com/mcp"}
        }
    }
    if config != expected_mcp:
        raise ValueError("mcp.json 只能包含 AGY Resets 的公开只读配置")
    page = files["views/dashboard/index.html"].decode("utf-8")
    guide_config = re.search(r'<code id="mcp-config">([^<]+)</code>', page)
    if (
        not guide_config
        or json.loads(guide_config[1], object_pairs_hook=_unique_keys) != expected_mcp
    ):
        raise ValueError("Dashboard 的 MCP 示例与 mcp.json 不一致")
    script = files["views/dashboard/app.js"].decode("utf-8")
    style = files["views/dashboard/style.css"].decode("utf-8")
    if not re.search(r'<script\s+type="module"\s+src="\./app\.js"', page):
        raise ValueError("视图脚本入口不正确")
    if not re.search(r'<link\s+rel="stylesheet"\s+href="\./style\.css"', page):
        raise ValueError("视图样式入口不正确")
    if re.search(
        r"<\s*(?:script|link|img|iframe|source|video|audio|object|embed)\b[^>]*\b(?:src|href)\s*=\s*['\"]\s*(?:https?:)?//",
        page,
        re.I,
    ):
        raise ValueError("视图页面包含外部资源")
    if re.search(r"@import|url\s*\(\s*['\"]?\s*(?:https?:)?//", style, re.I):
        raise ValueError("视图样式包含外部资源")
    if re.search(
        r"^\s*import\s|\bimport\s*\(|\bimportScripts\s*\(|new\s+(?:WebSocket|EventSource)\s*\(",
        script,
        re.M,
    ):
        raise ValueError("视图脚本包含外部导入或连接")
    for required_marker in ("status-hero", "events-list", "settings-form", "personal-card"):
        if required_marker not in page:
            raise ValueError(f"缺少必要界面契约：{required_marker}")
    for required_url in (
        "https://retroaitracker.com/api/public/resets/codex",
        "https://retroaitracker.com/api/public/resets/claude",
        "https://codex-resets.com/api/v1/resets",
        "https://resettoken.com/api/v1/resets.json",
        "https://api.github.com/repos/radarultra/usage-limit-resets/releases?per_page=100",
        "https://agyresets.com/mcp",
    ):
        if required_url not in files["reset_feed.py"].decode("utf-8"):
            raise ValueError(f"缺少固定公开来源：{required_url}")


def payload(files: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.create_system = 3
            info.external_attr = (0o100644 & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    return output.getvalue()


def verify(path: Path, target: str = "astrbot") -> tuple[int, str]:
    files = sources(target)
    validate(files, target)
    body = path.read_bytes()
    if body != payload(files):
        raise ValueError("归档不是当前源码的确定性产物")
    with zipfile.ZipFile(BytesIO(body)) as archive:
        if archive.namelist() != list(files):
            raise ValueError("ZIP 文件清单或顺序不一致")
        if any(archive.read(name) != files[name] for name in files):
            raise ValueError("ZIP 内容与当前源码不一致")
    return len(body), hashlib.sha256(body).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="检查或打包 AstrBot 插件与本机用量 MCP")
    parser.add_argument("--target", choices=PACKAGES, default="astrbot")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--output", type=Path)
    mode.add_argument("--verify", type=Path)
    args = parser.parse_args()
    try:
        if args.verify:
            size, digest = verify(args.verify, args.target)
            print(f"验证通过：{args.verify}，{size} 字节，SHA-256 {digest}")
            return 0
        files = sources(args.target)
        validate(files, args.target)
        if args.check:
            print(f"检查通过：{len(files)} 个文件，{sum(map(len, files.values()))} 字节")
        else:
            body = payload(files)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("xb") as handle:
                handle.write(body)
            print(
                f"已创建：{args.output}，{len(body)} 字节，"
                f"SHA-256 {hashlib.sha256(body).hexdigest()}"
            )
    except (OSError, ValueError, SyntaxError, UnicodeError, zipfile.BadZipFile) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
