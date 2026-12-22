from __future__ import annotations

import argparse
import ast
import hashlib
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
    "metadata.yaml",
    "requirements.txt",
    "README.md",
    "LICENSE",
    "views/dashboard/index.html",
    "views/dashboard/style.css",
    "views/dashboard/app.js",
)
FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def sources() -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for name in FILES:
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"缺少普通文件或发现符号链接：{name}")
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"不是普通文件：{name}")
        result[name] = path.read_bytes()
    return result


def validate(files: dict[str, bytes]) -> None:
    for name, body in files.items():
        if name.endswith(".py"):
            ast.parse(body.decode("utf-8"), filename=name, feature_version=(3, 10))
    metadata = files["metadata.yaml"].decode("utf-8")
    required = {
        "name": "astrbot_plugin_link_guard",
        "display_name": "会话链接净化",
        "version": "v0.3.0",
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
    page = files["views/dashboard/index.html"].decode("utf-8")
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
        for name in FILES:
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.create_system = 3
            info.external_attr = (0o100644 & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name])
    return output.getvalue()


def verify(path: Path) -> tuple[int, str]:
    files = sources()
    validate(files)
    body = path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None or archive.namelist() != list(FILES):
            raise ValueError("ZIP 完整性或白名单顺序不一致")
        if any(archive.read(name) != files[name] for name in FILES):
            raise ValueError("ZIP 内容与当前源码不一致")
    if body != payload(files):
        raise ValueError("归档不是当前源码的确定性产物")
    return len(body), hashlib.sha256(body).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="检查或打包会话链接净化与额度提醒插件")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--output", type=Path)
    mode.add_argument("--verify", type=Path)
    args = parser.parse_args()
    try:
        if args.check:
            files = sources()
            validate(files)
            print(f"检查通过：{len(FILES)} 个文件，{sum(map(len, files.values()))} 字节")
        elif args.output:
            files = sources()
            validate(files)
            body = payload(files)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("xb") as handle:
                handle.write(body)
            print(
                f"已创建：{args.output}，{len(body)} 字节，"
                f"SHA-256 {hashlib.sha256(body).hexdigest()}"
            )
        else:
            size, digest = verify(args.verify)
            print(f"验证通过：{args.verify}，{size} 字节，SHA-256 {digest}")
    except (OSError, ValueError, SyntaxError, UnicodeError, zipfile.BadZipFile) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
