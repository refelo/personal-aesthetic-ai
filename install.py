"""Project-local Skill installer. Python 3.11+, standard library only."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).absolute().parent
CLIENTS = {
    "opencode": ".opencode",
    "codex": ".agents",
    "shared": ".agents",
    "claude": ".claude",
}
DEFAULT = "personal-aesthetic-ai"
PRIVATE = ".personal-aesthetic-ai"
STATE = f"{PRIVATE}/install.json"
IGNORE = f"{PRIVATE}/.gitignore"
RUNTIME = f"{PRIVATE}/runtime/"
MCP_CLIENTS = ("opencode", "codex", "claude")
ID = r"[a-z0-9]+(?:-[a-z0-9]+)*"
MODULE = r"LICENSE|NOTICE\.md|run\.py|personal_aesthetic_ai/(?:[a-zA-Z_]\w*/)*[a-zA-Z_]\w*\.py"
DEVICE = re.compile(r"con|prn|aux|nul|com\d|lpt\d", re.I)
BLOCKED = {
    ".bf",
    ".billfish",
    ".git",
    ".ssh",
    ".config",
    ".codex",
    PRIVATE,
    *CLIENTS.values(),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(path):
    """Do not resolve a link before checking the path components."""
    if ".." in path.parts:
        raise ValueError("请提供不含 .. 的路径")
    for part in [*reversed(path.parents), path]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"跳过链接或重解析点：{part}")
        if stat.S_ISDIR(info.st_mode):
            continue
        if part != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"拒绝硬链接或异常文件：{part}")
    return info


def read(path):
    info = check(path)
    if info is None:
        return None
    if info.st_size > 8 * 1024 * 1024:
        raise ValueError(f"文件过大，请手动核对：{path}")
    return path.read_bytes()


def project_root(value):
    path = Path(value).expanduser()
    if not value.strip() or ".." in path.parts or path.anchor.startswith(("\\", "//")):
        raise ValueError("请提供不含 .. 的本地项目路径")
    root = path.absolute()
    if os.name == "nt":
        import ctypes

        if (
            (path.drive and not path.is_absolute())
            or not re.fullmatch("[a-zA-Z]:", root.drive)
            or ctypes.windll.kernel32.GetDriveTypeW(root.anchor) not in (2, 3)
            or any(p.endswith((" ", ".")) or ":" in p for p in root.parts[1:])
        ):
            raise ValueError("请使用本机磁盘上的完整项目路径")
    check(root)
    if not root.is_dir() or root == root.parent or root.resolve() == Path.home().resolve():
        raise ValueError("请指定已存在的独立项目目录")
    root = root.resolve(strict=True)
    if root.samefile(SOURCE) or any(
        root.is_relative_to(SOURCE / folder) for folder in ("skills", "personal_aesthetic_ai")
    ):
        raise ValueError("请将项目与安装源分开")
    for part in [root, *root.parents]:
        name = part.name.lower()
        if name.endswith((".library", ".photoslibrary", ".lrdata", ".info")) or name in BLOCKED:
            raise ValueError("不能安装到图库或内部目录")
        if any(check(part / marker) for marker in (".bf", ".billfish", "billfish.db")):
            raise ValueError("检测到 Billfish 图库")
        if check(part / "metadata.json") and check(part / "images"):
            raise ValueError("检测到 Eagle 图库")
    return root


def target(root, name):
    path = root / name
    device = root.stat().st_dev
    for parent in path.parents:
        if parent == root:
            break
        info = check(parent)
        if info is not None and info.st_dev != device:
            raise ValueError(f"目标目录跨文件系统：{parent}")
        if any(check(parent / marker) for marker in (".git", ".bf", "metadata.json")):
            raise ValueError(f"目标内可能另有项目或图库：{parent}")
    return path


def runtime_file(name):
    return bool(re.fullmatch(MODULE, name, re.ASCII)) and not any(
        DEVICE.fullmatch(p.split(".")[0]) for p in name.split("/")
    )


def check_runtime(root, selected):
    """Keep untracked modules out of the entry point's import path."""
    runtime = root / RUNTIME
    paths = {root / k for k in selected if k.startswith(RUNTIME)}
    folders = {p for path in paths for p in path.parents if p.is_relative_to(runtime)}
    for folder in sorted(folders):
        if check(folder) is None:
            continue
        for entry in folder.iterdir():
            if entry.name == "__pycache__":
                check(entry)
            elif entry not in paths and entry not in folders:
                raise ValueError(f"工具目录有额外资源，请先核对：{entry}")


def require_disconnected(root):
    # Only inspect this project's receipt names. Client settings may contain secrets.
    commands = [
        f"connect --client {client} --remove"
        for client in MCP_CLIENTS
        if check(root / PRIVATE / f"mcp-{client}.json") is not None
    ]
    if commands:
        raise ValueError(
            "卸载工具前请先断开本项目的 MCP 连接。逐项预览："
            + "；".join(commands)
            + "。核对后追加 --apply。"
        )


def uninstall_runtime(root, identity, changes):
    # Share the connector's lock and recheck after preparing the uninstall plan.
    lock = target(root, f"{PRIVATE}/mcp.lock")
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError("MCP 连接操作尚未完成，请核实锁的归属后再卸载工具") from None
    try:
        require_disconnected(root)
        commit(root, identity, changes)
    finally:
        lock.rmdir()


def managed(name):
    if name.startswith(RUNTIME):
        return runtime_file(name[len(RUNTIME) :])
    return any(
        re.fullmatch(rf"{re.escape(folder)}/skills/{ID}/SKILL\.md", name)
        for folder in CLIENTS.values()
    )


def load(root, raw):
    if raw is None:
        return {
            "version": 1,
            "project": str(root),
            "opinions": "unanswered",
            "files": {},
        }
    state = json.loads(raw)
    if not isinstance(state, dict) or state.get("project") != str(root):
        raise ValueError("安装记录与项目不符")
    if state.get("version") != 1 or state.get("opinions") not in (
        "enable",
        "disable",
        "unanswered",
    ):
        raise ValueError("无法识别安装记录")
    files = state.get("files")
    if not isinstance(files, dict) or not all(
        managed(k) and isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
        for k, v in files.items()
    ):
        raise ValueError("安装文件记录异常")
    return state


def payload(skills, tools):
    raw = read(SOURCE / "RELEASE_MANIFEST.json")
    manifest = {} if raw is None else json.loads(raw)
    hashes = manifest.get("files") if isinstance(manifest, dict) else None
    if (tools or raw is not None) and not isinstance(hashes, dict):
        raise ValueError("需要含 files 摘要的 RELEASE_MANIFEST.json")

    def verified(name):
        data = read(SOURCE / name)
        if data is None or (hashes is not None and hashes.get(name) != digest(data)):
            raise ValueError(f"源文件缺失或校验失败：{name}")
        return data

    result = {}
    for dest, skill in skills.items():
        data = verified(f"skills/{skill}/SKILL.md")
        lines = data.decode("utf-8-sig").splitlines()
        if (
            not lines
            or lines[0] != "---"
            or "---" not in lines[1:]
            or f"name: {skill}" not in lines[1 : lines.index("---", 1)]
        ):
            raise ValueError(f"Skill 文件头异常：{skill}")
        result[dest] = data
    if tools:
        names = {"LICENSE", "NOTICE.md", "run.py", "personal_aesthetic_ai/__init__.py"}
        names.update(n for n in hashes if n.startswith("personal_aesthetic_ai/"))
        if len(set(map(str.lower, names))) != len(names) or not all(map(runtime_file, names)):
            raise ValueError("工具清单路径冲突或类型不支持")
        for name in sorted(names):
            result[RUNTIME + name] = verified(name)
    return result


def replace(path, before, after):
    if after is None:
        if read(path) != before:
            raise ValueError(f"文件发生变化：{path}")
        path.unlink()
        return
    check(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    check(path)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(after)
        if read(path) != before:
            raise ValueError(f"文件发生变化：{path}")
        if before is not None:
            os.replace(tmp, path)
        elif os.name == "nt":
            os.rename(tmp, path)  # Windows rename never overwrites an existing file.
        else:
            os.link(tmp, path)  # Exclusive publish; unlink the temporary name below.
    finally:
        tmp.unlink(missing_ok=True)


def commit(root, identity, changes):
    done = []
    try:
        for path, before, after in changes:
            if not os.path.samestat(root.stat(), identity):
                raise ValueError("项目目录已更换")
            try:
                replace(path, before, after)
            except KeyboardInterrupt:
                if read(path) == after:
                    done.append((path, before, after))
                raise
            done.append((path, before, after))
            if read(path) != after:
                raise ValueError(f"回读失败：{path}")
    except (OSError, ValueError, KeyboardInterrupt):
        for path, before, after in reversed(done):
            try:
                if not os.path.samestat(root.stat(), identity):
                    raise ValueError("项目目录已更换")
                replace(path, after, before)
            except (OSError, ValueError):
                print(f"回滚失败，请人工核对：{path}", file=sys.stderr)
        raise


def run(args):
    root = project_root(args.project)
    identity = root.stat()
    folder = CLIENTS[args.client]
    print(f"项目：{root}，客户端：{args.client}")
    raw = read(target(root, STATE))
    state = load(root, raw)
    files = state["files"]
    skills = {}
    for skill in args.skill or [DEFAULT]:
        if not re.fullmatch(ID, skill) or len(skill) > 64 or DEVICE.fullmatch(skill):
            raise ValueError("Skill 名称无效")
        skills[f"{folder}/skills/{skill}/SKILL.md"] = skill

    if args.opinions:
        state["opinions"] = args.opinions
    if not (raw or args.status or args.uninstall or args.opinions):
        print("是否启用可选作者观点？未答复保持关闭。可选 --opinions enable 或 disable。")
    print("作者观点：", state["opinions"])
    if args.status:
        if not files:
            print("没有受管文件")
        good = True
        for name, expected in sorted(files.items()):
            content = read(target(root, name))
            ok = content is not None and digest(content) == expected
            print("正常" if ok else "缺失或已修改", name)
            good &= ok
        return 0 if good else 1

    desired = {}
    runtime = {k for k in files if k.startswith(RUNTIME)}
    if args.tools and runtime and state.get("tools_client") != folder:
        raise ValueError("工具已由其他客户端安装，请使用原客户端管理")
    removing_tools = args.tools and args.uninstall and bool(runtime)
    if removing_tools:
        require_disconnected(root)
    if not args.uninstall:
        for skill in skills.values():
            for other in sorted(set(CLIENTS.values()) - {folder}):
                name = f"{other}/skills/{skill}/SKILL.md"
                if name in files or check(root / name):
                    raise ValueError(f"其他范围已有同名 Skill：{name}")
        desired = payload(skills, args.tools)
    selected = set(skills) | set(desired)
    if args.tools:
        selected.update(runtime)
        if args.uninstall:
            state.pop("tools_client", None)
        else:
            state["tools_client"] = folder
    changes = []
    for name in sorted(selected):
        path = target(root, name)
        after = desired.get(name)
        if name not in files:
            if args.uninstall:
                print("未管理，跳过", name)
                continue
            if check(path) or (
                name in skills and check(path.parent) and any(path.parent.iterdir())
            ):
                raise ValueError(f"已有手动资源，保留原件：{path.parent}")
        before = read(path)
        if before is not None and digest(before) != files.get(name):
            raise ValueError(f"已有文件或手动修改，保留原件：{path}")
        if after is None:
            del files[name]
        else:
            files[name] = digest(after)
        if before != after:
            changes.append((path, before, after))

    if args.tools and not args.uninstall:
        check_runtime(root, selected)
    if raw is not None or files:
        ignore = read(root / IGNORE)
        if ignore is None and not args.uninstall:
            changes.insert(0, (root / IGNORE, None, b"*\n"))
        elif ignore is not None and not args.uninstall:
            rules = ignore.decode("utf-8-sig").splitlines()
            if "*" not in rules or any(rule.startswith("!") for rule in rules):
                raise ValueError("保留已有 .gitignore，请先确认其排除全部私有文件")
        if raw is None or json.loads(raw) != state:
            data = (json.dumps(state, indent=2, sort_keys=True) + "\n").encode()
            changes.append((root / STATE, raw, data))
    for path, before, after in changes:
        print("删除" if after is None else "新增" if before is None else "更新", path)
    if not changes:
        print("无需更改")
    elif args.apply:
        if removing_tools:
            uninstall_runtime(root, identity, changes)
        else:
            commit(root, identity, changes)
        print("已应用并回读")
    else:
        print("仅预览。确认后追加 --apply。")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", required=True)
    parser.add_argument("--client", required=True, choices=CLIENTS)
    parser.add_argument("--skill", action="append")
    parser.add_argument("--opinions", choices=("enable", "disable"))
    for flag in ("tools", "apply", "uninstall", "status"):
        parser.add_argument("--" + flag, action="store_true")
    args = parser.parse_args(argv)
    if args.status and (args.apply or args.uninstall or args.opinions):
        parser.error("--status 只读")
    if args.uninstall and args.opinions:
        parser.error("卸载保留原有选择")
    try:
        return run(args)
    except KeyboardInterrupt:
        print("操作中断，请用 --status 核对。", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as error:
        print(f"已停止：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
