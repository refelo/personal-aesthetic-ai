"""Thin, project-scoped CLI. Normal output is UTF-8 JSON, errors go to stderr."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

from . import __version__, knowledge, notes, preview, service
from .catalog import Catalog
from .index import PROVIDERS, build_index
from .project import Project, json_file, local_path
from .search import Search


def _path_arg(value: str) -> Path:
    if not value.strip():
        raise argparse.ArgumentTypeError("路径不能为空；当前目录请明确写 .")
    return Path(value)


class _Parser(argparse.ArgumentParser):
    # Subparsers do not inherit allow_abbrev from their parent. Never interpret
    # an incomplete flag as permission to write, share a preview or spend money.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)
        self.register("type", Path, _path_arg)


def _vector_options(parser, default=None):
    parser.add_argument("--provider", choices=PROVIDERS, default=default)
    parser.add_argument("--model-path", help="本地 CLIP 模型目录")
    parser.add_argument("--allow-online", action="store_true", help="仅本次授权向 Voyage 发送输入")
    parser.add_argument("--max-requests", type=int, default=0, help="本次在线请求硬上限")


def _commands():
    root = _Parser(
        prog="personal-aesthetic-ai", description="Personal Aesthetic AI · 视觉参考与项目经验"
    )
    root.add_argument("--version", action="version", version=f"Personal Aesthetic AI {__version__}")
    root.add_argument("--project", required=True, type=Path, help="已存在的创作项目目录")
    cmds = root.add_subparsers(dest="cmd", required=True)

    p = cmds.add_parser("status", help="核对当前项目、授权和可用依赖")
    p.add_argument("--scan", action="store_true", help="读取已登记来源，核对索引覆盖")

    sub = cmds.add_parser("source", help="管理图库授权").add_subparsers(
        dest="action", required=True
    )
    p = sub.add_parser("add", help="登记一个本地来源")
    p.add_argument("name")
    p.add_argument("kind", choices=["folder", "billfish", "eagle"])
    p.add_argument("path", type=Path)
    p.add_argument("--recursive", action="store_true", help="普通目录也查子目录")
    p.add_argument("--preview", action="store_true", help="额外允许向助手返回图片预览")
    p = sub.add_parser("preview", help="修改来源的预览许可")
    p.add_argument("name")
    p.add_argument("choice", choices=["on", "off"])
    p = sub.add_parser("remove", help="断开来源，保留本地备注和索引")
    p.add_argument("name")

    p = cmds.add_parser("search", help="按文字或图像查询，返回稳定 ID")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--also", action="append", help="另一组文字条件，合并结果并去重")
    p.add_argument("--limit", default=6, type=int)
    p.add_argument("--source", action="append")
    p.add_argument("--tag", action="append")
    p.add_argument("--exclude", action="append", help="跳过已有素材 ID")
    p.add_argument("--like", action="append", help="以已建索引的素材 ID 找近似")
    p.add_argument("--image", type=Path, help="本次提供的参考图")
    p.add_argument("--sheet", type=Path, help="将获准的预览写入新的 .jpg 联系表")
    p.add_argument("--route", choices=["auto", "metadata", "vector", "hybrid"], default="auto")
    _vector_options(p)
    p = cmds.add_parser("get", help="按 ID 重取一张图的完整信息")
    p.add_argument("asset_id")
    p.add_argument("--preview", type=Path, help="预览保存到新 .jpg 文件")
    p.add_argument("--allow-feedback", action="store_true", help="另查同一张图片已确认的取舍")
    p = cmds.add_parser("index", help="为一个来源增量建立本地向量索引")
    p.add_argument("name")
    p.add_argument("--limit", type=int, help="最多新编码几张")
    p.add_argument("--rebuild", action="store_true", help="重建所选来源和模型的索引")
    _vector_options(p, "visual")
    p = cmds.add_parser("gallery", help="按计划导出已选择的参考图")
    p.add_argument("plan", type=Path)
    p.add_argument("output_dir", type=Path)
    p.add_argument("--allow-frames", action="store_true")

    p = cmds.add_parser("pending", help="列出尚无项目内 AI 观察的图片")
    p.add_argument("--source", action="append")
    p.add_argument("--limit", type=int, default=10)
    p = cmds.add_parser("note", help="在项目内保存单图备注，不写原图库")
    p.add_argument("asset_id")
    p.add_argument("--text", required=True)
    p.add_argument("--author", choices=["agent", "user"], default="agent")
    p.add_argument("--expected", help="更新时须提供旧 note_revision")
    p.add_argument("--apply", action="store_true")
    p = cmds.add_parser("eagle-note", help="预览向 Eagle 追加 AI 观察；写回另需明确授权")
    p.add_argument("asset_id")
    p.add_argument("--text", required=True)
    p.add_argument("--confirm", help="与本次素材和原备注绑定的确认摘要")
    p.add_argument("--apply", action="store_true")

    p = cmds.add_parser("find", help="查方法、项目笔记、反馈和视频时码")
    p.add_argument("query")
    p.add_argument("--scope", action="append", choices=[*knowledge.SCOPES, "moment"])
    p.add_argument("--workspace", help="只查这个项目名下的记录")
    p.add_argument("--limit", type=int, default=5)
    sub = cmds.add_parser("record", help="管理本地知识与反馈").add_subparsers(
        dest="action", required=True
    )
    p = sub.add_parser("get")
    p.add_argument("id")
    p.add_argument("--allow-feedback", action="store_true")
    p = sub.add_parser("save")
    p.add_argument("file", type=Path)
    p.add_argument("--expected")
    p.add_argument("--confirmed", action="store_true", help="已得到创作者对反馈和保存位置的确认")
    p.add_argument("--asset-id", help="只把反馈关联到本次确认的完整图片 ID")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("link")
    p.add_argument("file", type=Path)
    p.add_argument("--workspace", required=True)
    p.add_argument("--scope", choices=["project", "note", "guide"], default="guide")
    p = sub.add_parser("unlink")
    p.add_argument("id")

    sub = cmds.add_parser("moment", help="记录和回读带时码的笔记").add_subparsers(
        dest="action", required=True
    )
    p = sub.add_parser("save")
    p.add_argument("file", type=Path)
    p.add_argument("--bind", type=Path, help="明确绑定获准取帧的源片，独立于导入的 JSON")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("get")
    p.add_argument("id")
    p.add_argument("--frame", type=Path, help="把对应静帧预览保存到新 .jpg 文件")
    p = sub.add_parser("unbind", help="预览解除单条取帧绑定，保留文字和时码")
    p.add_argument("id", help="已绑定的完整笔记 ID")
    p.add_argument("--apply", action="store_true", help="保存纯文字版本并移除这条绑定")
    p = sub.add_parser("hex")
    p.add_argument("file", type=Path)
    sub = cmds.add_parser("lightroom", help="分析 XMP 或对照两份 JPEG 导出").add_subparsers(
        dest="action", required=True
    )
    p = sub.add_parser("analyze")
    p.add_argument("file", type=Path)
    p = sub.add_parser("compare")
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    p.add_argument("output", type=Path)

    p = cmds.add_parser("connect", help="预览或创建项目级 MCP 配置；不改写已有配置")
    p.add_argument("--client", required=True, choices=["opencode", "codex", "claude"])
    p.add_argument("--apply", action="store_true")
    p.add_argument("--remove", action="store_true")
    p = cmds.add_parser("serve", help="启动本地 MCP stdio 服务")
    p.add_argument("--bound", action="store_true", help="仅从配置时的项目根目录启动")
    p.add_argument("--gallery-root", type=Path, help="允许导出到该目录的直接子目录")
    p.add_argument("--allow-frames", action="store_true", help="允许预览已授权视频的指定帧")
    p.add_argument("--clip-model", help="允许用该本地 CLIP 编码查询")
    return root


def _input(path: Path) -> dict:
    if path.suffix.lower() != ".json":
        raise ValueError("请提供已审核的 .json 文件")
    return json_file(local_path(path))


def _record(project: Project, args):
    if args.action == "get":
        return knowledge.get_record(
            project.state,
            args.id,
            allow_opinions=project.opinions(),
            allow_feedback=args.allow_feedback,
        )
    if args.action == "link":
        return knowledge.link_document(
            project.ensure_state(), args.file, args.workspace, scope=args.scope
        )
    if args.action == "unlink":
        return knowledge.unlink_document(project.ensure_state(), args.id)
    record = _input(args.file)
    if record.get("scope") == "opinion" and not project.opinions():
        raise ValueError("本项目未启用作者观点")
    if "asset_id" in record and args.asset_id != record["asset_id"]:
        raise ValueError("请用 --asset-id 明确核对此次要关联的图片")
    if args.asset_id is not None:
        if record.get("scope") != "feedback":
            raise ValueError("--asset-id 仅用于明确的图片反馈")
        record["asset_id"] = args.asset_id
    if record.get("scope") == "feedback":
        if args.apply and not args.confirmed:
            raise ValueError("需要创作者确认后传入 --confirmed")
        if args.confirmed:
            record["confirmed"] = True
    validated = knowledge.validate_record(record)
    if args.asset_id is not None:
        Catalog(project).resolve(args.asset_id)
    if not args.apply:
        return {"applied": False, "record": validated}
    return knowledge.save_record(project.ensure_state(), record, expected=args.expected)


def _moment(project: Project, args):
    from . import moments

    if args.action == "hex":
        return {"marks": moments.hex_marks(local_path(args.file))}
    if args.action == "unbind":
        return moments.unbind_moment(project, args.id, apply=args.apply)
    if args.action == "get":
        item = moments.get_moment(project.state, args.id)
        if args.frame:
            key, raw = service.frame(project, args.id)
            item["asset_id"] = key
            item["frame_file"] = preview.save_preview(project, args.frame, preview.image_bytes(raw))
        return item
    record = _input(args.file)
    if {"source_path", "preview"} & record.keys():
        raise ValueError("导入文件不能授权打开其他文件，请单独使用 --bind")
    if args.bind:
        record.update(source_path=str(local_path(args.bind)), preview=True)
    record = moments.validate_moment(record)
    if not args.apply:
        return {"applied": False, "record": record}
    return moments.save_moment(project.ensure_state(), record)


def _search(project: Project, args):
    catalog = Catalog(project, args.source)
    if args.sheet:
        project.guard_output(args.sheet)
        if args.sheet.suffix.lower() not in (".jpg", ".jpeg"):
            raise ValueError("联系表目标必须是新 .jpg 或 .jpeg")
        if not all(s.preview for s in catalog.sources.values()):
            raise ValueError("生成联系表前请限定已允许预览的来源")
    search = Search(catalog)
    if args.also:
        if (
            args.image
            or args.like
            or args.tag
            or args.exclude
            or args.provider
            or args.route != "auto"
            or args.allow_online
            or args.max_requests
            or args.model_path
        ):
            raise ValueError("--also 仅配合普通文字、来源、条数和联系表使用")
        data = search.batch([args.query, *args.also], limit=args.limit)
    else:
        data = search.query(
            args.query,
            tags=args.tag,
            exclude_ids=args.exclude,
            limit=args.limit,
            reference_ids=args.like,
            image=args.image,
            provider=args.provider,
            route=args.route,
            model_path=args.model_path,
            allow_online=args.allow_online,
            max_requests=args.max_requests,
        )
    if args.sheet and data["results"]:
        sheet = preview.contact_sheet(data["results"], catalog.preview)
        catalog.confirm_results(data["results"])
        data["sheet"] = preview.save_preview(project, args.sheet, sheet)
    return data


def dispatch(args):
    if (
        args.cmd == "serve"
        and args.bound
        and local_path(args.project, directory=True) != Path.cwd().resolve()
    ):
        raise ValueError("客户端工作目录与登记项目不一致；请在指定项目根目录启动")
    project = Project(args.project)
    if args.cmd == "status":
        return service.status(project, scan=args.scan)
    if args.cmd == "source":
        if args.action == "add":
            source = project.add(
                args.name, args.kind, args.path, recursive=args.recursive, preview=args.preview
            )
            return {
                "name": source.name,
                "kind": source.kind,
                "preview": source.preview,
                "recursive": source.recursive,
            }
        return project.change(
            args.name, preview=args.choice == "on" if args.action == "preview" else None
        )
    if args.cmd == "index":
        return build_index(
            project,
            args.name,
            provider=args.provider,
            model_path=args.model_path,
            allow_online=args.allow_online,
            max_requests=args.max_requests,
            limit=args.limit,
            rebuild=args.rebuild,
        )
    if args.cmd == "search":
        return _search(project, args)
    if args.cmd == "get":
        catalog = Catalog(project)
        result, raw = catalog.inspect(args.asset_id, preview=args.preview is not None)
        if args.allow_feedback:
            result["feedback"] = knowledge.feedback_for(project.state, args.asset_id)
        if raw is not None:
            data = preview.image_bytes(raw)
            catalog.confirm_results([result])
            result["preview_file"] = preview.save_preview(project, args.preview, data)
        return result
    if args.cmd == "gallery":
        return service.export(
            project, args.output_dir.absolute(), _input(args.plan), allow_frames=args.allow_frames
        )
    if args.cmd == "pending":
        return Catalog(project, args.source).pending(limit=args.limit)
    if args.cmd in ("note", "eagle-note"):
        asset, _ = Catalog(project).resolve(args.asset_id)
        if args.cmd == "eagle-note":
            if not args.apply:
                return notes.eagle_preview(asset, args.asset_id, args.text)
            if not args.confirm:
                raise ValueError("先预览并经授权，再提供 --confirm 摘要")
            return notes.eagle_apply(asset, args.asset_id, args.text, args.confirm)
        if not args.apply:
            return {
                "applied": False,
                "previous": notes.load_note(project.state, args.asset_id),
                "author": args.author,
                "text": args.text,
            }
        return notes.save_note(
            project.ensure_state(),
            args.asset_id,
            text=args.text,
            author=args.author,
            expected=args.expected,
        )
    if args.cmd == "find":
        return service.discover(
            project, args.query, scopes=args.scope, workspace=args.workspace, limit=args.limit
        )
    if args.cmd == "record":
        return _record(project, args)
    if args.cmd == "moment":
        return _moment(project, args)
    if args.cmd == "lightroom":
        from . import lightroom

        if args.action == "analyze":
            return lightroom.analyze(local_path(args.file))
        out = project.guard_output(args.output)
        return {
            **lightroom.compare(local_path(args.before), local_path(args.after), out),
            "html": str(out),
        }
    if args.cmd == "connect":
        from .connect import configure

        return configure(project, args.client, apply=args.apply, remove=args.remove)
    if args.cmd == "serve":
        from .server import Tools, serve

        tools = Tools(
            project,
            gallery_root=args.gallery_root,
            allow_frames=args.allow_frames,
            clip_model=args.clip_model,
        )
        asyncio.run(serve(tools))
        return None
    raise ValueError("未知命令")


def main(argv=None) -> int:
    if argv is None:
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    args = _commands().parse_args(argv)
    try:
        data = dispatch(args)
        if data is not None:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, ImportError) as error:
        message = str(error)
        if isinstance(error, ImportError):
            message = f"请在当前 Python 环境安装缺少的可选依赖：{error.name}"
        elif isinstance(error, OSError) and args.cmd == "moment" and args.action == "unbind":
            message = "无法确认解绑结果，请核对项目、笔记 ID 和文件状态，勿自动重试"
        print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0
