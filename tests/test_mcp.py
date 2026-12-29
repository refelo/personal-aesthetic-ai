"""Start a separate stdio process for each project. Never use a desktop profile."""

import base64
from contextlib import asynccontextmanager
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

from personal_aesthetic_ai import __version__
from personal_aesthetic_ai.knowledge import save_record
from personal_aesthetic_ai.moments import save_moment
from personal_aesthetic_ai.project import Project
from tests.test_workflow import jpeg

ROOT = Path(__file__).resolve().parents[1]


class StdioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.output = self.base / "out"
        self.output.mkdir()
        self.root = self.base / "studio"
        self.root.mkdir()
        self.project = Project(self.root)
        self.library = self.base / "drawings"
        jpeg(self.library / "窗边 01.jpg", "red")
        jpeg(self.library / "窗边 02.jpg", "blue")
        jpeg(self.library / "窗边 03.jpg", "green")

    @asynccontextmanager
    async def connect(self, *options):
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-I",
                "-B",
                "-X",
                "utf8",
                str(ROOT / "run.py"),
                "--project",
                str(self.root),
                "serve",
                *options,
            ],
            cwd=str(self.root),
            env={
                "HOME": str(self.base),
                "USERPROFILE": str(self.base),
                "PATH": os.environ.get("PATH", ""),
            },
        )
        # AnyIO cancel scopes must open and close in the same asyncio task.
        async with stdio_client(params) as stream, ClientSession(*stream) as client:
            handshake = await client.initialize()
            self.assertEqual(handshake.serverInfo.name, "Personal Aesthetic AI")
            self.assertEqual(handshake.serverInfo.version, __version__)
            self.client = client
            yield

    async def invoke(self, name, params=None, *, image=False):
        result = await self.client.call_tool(name, params or {})
        self.assertFalse(result.isError, str(result.content[0])[:300])
        self.assertEqual(json.loads(result.content[0].text), result.structuredContent)
        self.assertEqual(len(result.content), 2 if image else 1)
        if image:
            item = result.content[1]
            self.assertEqual(item.mimeType, "image/jpeg")
            with Image.open(io.BytesIO(base64.b64decode(item.data))) as im:
                self.assertFalse(im.getexif())
                im.load()
                self.pixels = im.copy()
        return result.structuredContent

    async def rejected(self, name, params):
        result = await self.client.call_tool(name, params)
        self.assertTrue(result.isError)
        self.assertFalse(any(item.type == "image" for item in result.content))

    async def test_read_only_no_gallery_no_network_no_unbound_paths(self):
        async with self.connect():
            await self._check_read_only()

    async def _check_read_only(self):
        tools = (await self.client.list_tools()).tools
        self.assertEqual(
            {t.name for t in tools},
            {
                "library_status",
                "find",
                "get_record",
                "inspect_moment",
                "search_images",
                "get_image",
            },
        )
        self.assertTrue(
            all(t.annotations.readOnlyHint and not t.annotations.openWorldHint for t in tools)
        )
        self.assertFalse((await self.invoke("library_status"))["scanned"])
        knowledge = (await self.invoke("find", {"query": "构图"}))["groups"]["knowledge"]
        self.assertIn("PK001", {r["id"] for r in knowledge})
        self.assertIn("limits", await self.invoke("get_record", {"record_id": "PK001"}))
        await self.rejected("search_images", {"image": str(self.library / "窗边 01.jpg")})
        await self.rejected("search_images", {"query": "窗边", "allow_online": True})
        await self.rejected("export_gallery", {"folder": "test", "plan": {}})
        self.assertFalse(self.project.state.exists())

    async def test_retrieval_preview_revocation_and_export(self):
        self.project.add("refs", "folder", self.library)
        async with self.connect("--gallery-root", str(self.output)):
            await self._check_gallery()

    async def _check_gallery(self):
        tools = {tool.name: tool for tool in (await self.client.list_tools()).tools}
        self.assertFalse(tools["export_gallery"].annotations.readOnlyHint)
        found = await self.invoke("search_images", {"query": "窗边"})
        second = found["results"][1]
        self.assertEqual(second["number"], 2)
        ref = second["asset_id"]
        await self.rejected("get_image", {"asset_id": ref})
        self.assertIn(
            "context", await self.invoke("get_image", {"asset_id": ref, "preview": False})
        )
        self.project.change("refs", preview=True)
        sheet = await self.invoke(
            "search_images", {"queries": ["窗边", "01"], "sheet": True}, image=True
        )
        self.assertEqual(len(sheet["results"]), 3)
        self.assertEqual(sheet["results"][1]["asset_id"], ref)
        full = await self.invoke("get_image", {"asset_id": ref}, image=True)
        self.assertEqual(full["path"], "窗边 02.jpg")
        self.assertGreater(self.pixels.getpixel((40, 30))[2], 230)
        await self.rejected("get_image", {})
        await self.rejected("get_image", {"asset_id": ref, "asset_ids": [ref]})
        first = found["results"][0]["asset_id"]
        batch = await self.client.call_tool("get_image", {"asset_ids": [ref, "missing", first]})
        self.assertFalse(batch.isError)
        self.assertEqual(
            [p.type for p in batch.content], ["text", "text", "image", "text", "image"]
        )
        self.assertIn(ref, batch.content[1].text)
        self.assertIn(first, batch.content[3].text)
        self.assertEqual(batch.structuredContent["errors"][0]["position"], 2)
        self.assertEqual([r["position"] for r in batch.structuredContent["results"]], [1, 3])
        with Image.open(io.BytesIO(base64.b64decode(batch.content[2].data))) as a:
            self.assertGreater(a.getpixel((40, 30))[2], 230)
        plan = {"sections": [{"items": [{"asset_id": ref, "caption": "雨窗"}]}]}
        await self.rejected("export_gallery", {"folder": "../outside", "plan": plan})
        exported = await self.invoke("export_gallery", {"folder": "test", "plan": plan})
        self.assertEqual(exported["mapping"], {"1": ref})
        self.assertEqual(Path(exported["html"]), self.output / "test" / "index.html")
        self.project.change("refs", preview=False)
        await self.rejected("get_image", {"asset_id": ref})
        self.project.change("refs", preview=True)
        jpeg(self.library / second["path"], "black")
        await self.rejected("get_image", {"asset_id": ref})
        await self.rejected("export_gallery", {"folder": "other", "plan": plan})
        self.assertFalse((self.output / "other").exists())

    async def test_feedback_requires_explicit_scope_and_moment_has_its_own_clock(self):
        state = self.project.ensure_state()
        record = save_record(
            state,
            {
                "scope": "feedback",
                "project": "稿件",
                "title": "展板",
                "purpose": "选片",
                "body": "窄窗",
                "conditions": "竖屏",
                "confirmed": True,
                "display": True,
                "adopt": False,
                "source": "对话",
            },
        )
        moment = save_moment(
            state,
            {"project": "稿件", "work": "分镜", "note": "窄窗", "source_s": 17, "recording_s": 80},
        )
        async with self.connect():
            await self._check_feedback(record, moment)

    async def _check_feedback(self, record, moment):
        first = await self.invoke("find", {"query": "窄窗", "workspace": "稿件"})
        self.assertEqual(first["groups"]["knowledge"], [])
        self.assertEqual(first["groups"]["moments"][0]["id"], moment["id"])
        item = await self.invoke("inspect_moment", {"moment_id": moment["id"]})
        self.assertEqual(item["source_s"], 17)
        await self.rejected("inspect_moment", {"moment_id": moment["id"], "frame": True})
        await self.rejected("get_record", {"record_id": record["id"]})
        user = await self.invoke("get_record", {"record_id": record["id"], "allow_feedback": True})
        self.assertTrue(user["display"])
        self.assertFalse(user["adopt"])
