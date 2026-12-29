"""Generate a project-local stdio entry. Never rewrite unrelated host settings."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys

from .project import Project, atomic_json, check_node, exclusive, json_file

NAME = "personal-aesthetic-ai"
FILES = {
    "opencode": ".opencode/opencode.jsonc",
    "codex": ".codex/config.toml",
    "claude": ".mcp.json",
}


def _launch(project: Project) -> tuple[str, list[str]]:
    # Preserve the venv entry point: resolving a POSIX symlink could change Python.
    python = str(Path(sys.executable).absolute())
    args = ["-I", "-B", "-X", "utf8"]
    checkout = Path(__file__).resolve().parents[1]
    if (checkout / "run.py").is_file() and (checkout / "personal_aesthetic_ai").is_dir():
        check_node(checkout / "run.py")
        args.append(str(checkout / "run.py"))
    else:
        args.extend(["-m", "personal_aesthetic_ai"])
    # Inherit the host's working directory so a copied entry cannot force a match.
    args.extend(["--project", str(project.root), "serve", "--bound"])
    return python, args


def snippet(project: Project, client: str) -> str:
    cmd, args = _launch(project)
    if client == "opencode":
        doc = {"mcp": {"servers": {NAME: {"type": "local", "command": [cmd, *args]}}}}
    elif client == "codex":
        return (
            f'[mcp_servers."{NAME}"]\n'
            f"command = {json.dumps(cmd, ensure_ascii=False)}\n"
            f"args = {json.dumps(args, ensure_ascii=False)}\n"
        )
    elif client == "claude":
        doc = {"mcpServers": {NAME: {"command": cmd, "args": args}}}
    else:
        raise ValueError("客户端应为 opencode、codex 或 claude")
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def configure(project: Project, client: str, *, apply: bool = False, remove: bool = False) -> dict:
    if client not in FILES:
        raise ValueError("客户端应为 opencode、codex 或 claude")
    content = "" if remove else snippet(project, client)
    root = project.root
    path = root / FILES[client]
    receipt = project.state / f"mcp-{client}.json"
    result = {"client": client, "target": str(path), "applied": False}
    if not remove:
        result["snippet"] = content

    def inspect() -> tuple[str, dict | None]:
        for folder in (project.state, path.parent):
            try:
                check_node(folder, directory=True)
            except FileNotFoundError:
                pass
        try:
            saved = json_file(receipt)
        except FileNotFoundError:
            saved = None
        if saved is not None:
            if (
                set(saved) != {"project", "target", "sha256"}
                or saved["project"] != str(root)
                or saved["target"] != FILES[client]
                or not isinstance(saved["sha256"], str)
                or not re.fullmatch("[0-9a-f]{64}", saved["sha256"])
            ):
                raise ValueError("MCP 配置记录与项目不符")
            try:
                info = check_node(path)
            except FileNotFoundError:
                if remove:
                    return "cleanup_receipt", saved
                raise ValueError(
                    f"原配置已移除，请先用 connect --client {client} --remove 预览清理连接记录"
                ) from None
            if info.st_size > 32768 or _digest(path.read_bytes()) != saved["sha256"]:
                raise ValueError("配置已手改，保留原文件。请只核对本服务项")
            if remove:
                return "remove", saved
            if saved["sha256"] != _digest(content.encode()):
                raise ValueError("启动命令已变，请先移除原有的受管项，再重新连接")
            return "unchanged", saved
        if remove:
            return "unmanaged", None
        conflicts = [path]
        if client == "opencode":
            conflicts += [
                root / "opencode.json",
                root / "opencode.jsonc",
                path.parent / "opencode.json",
            ]
        if any(os.path.lexists(other) for other in conflicts):
            return "manual_merge", None
        return "create", None

    action, original = inspect()
    result["action"] = action
    if action == "cleanup_receipt":
        result["receipt"] = str(receipt)
    if not apply or action not in ("create", "remove", "cleanup_receipt"):
        return result
    # Revoking an existing connection must not create state or repair ignore rules.
    state = project.state if remove else project.ensure_state()
    with exclusive(state / "mcp.lock"):
        if inspect() != (action, original):
            raise ValueError("状态已变化，请重新预览")
        if remove:
            if action == "remove":
                path.unlink()
            receipt.unlink()
        else:
            from importlib.util import find_spec

            if snippet(project, client) != content:
                raise ValueError("启动入口已变化，请重新预览连接")
            if not find_spec("mcp") or not find_spec("PIL"):
                raise ValueError("请先在用于启动服务的 Python 环境里准备 mcp 和 Pillow")
            path.parent.mkdir(exist_ok=True)
            check_node(path.parent, directory=True)
            payload = content.encode()
            with path.open("xb") as handle:
                handle.write(payload)
            try:
                atomic_json(
                    receipt,
                    {"project": str(root), "target": FILES[client], "sha256": _digest(payload)},
                )
            except BaseException:
                if check_node(path) and path.read_bytes() == payload:
                    path.unlink()
                raise
    result["applied"] = True
    return result
