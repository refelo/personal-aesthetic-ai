"""One temporary creative project, two sources. No dependency on a user's library."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from personal_aesthetic_ai import cli, connect
from personal_aesthetic_ai.catalog import Catalog
from personal_aesthetic_ai.project import Project
from personal_aesthetic_ai.server import Tools


def jpeg(path: Path, color: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    exif[271] = "Synthetic only"
    with Image.new("RGB", (120, 80), color) as image:
        image.save(path, exif=exif)


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "封面 project"
        self.root.mkdir()
        self.state = self.root / ".personal-aesthetic-ai"
        self.refs = self.base / "参考"
        self.other = self.base / "别组"
        jpeg(self.refs / "人物 车站 暖光.jpg", "#cc4433")
        jpeg(self.refs / "车站.jpg", "#113377")
        jpeg(self.refs / "雨窗" / "倒影.jpg", "#bb4433")
        jpeg(self.other / "车站.jpg", "#118811")

    def run_cli(self, *args, fail=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--project", str(self.root), *map(str, args)])
        self.assertEqual(code, 2 if fail else 0, err.getvalue())
        if fail:
            self.assertEqual(out.getvalue(), "")
            return json.loads(err.getvalue())["error"]
        return json.loads(out.getvalue())

    def add(self, *flags):
        return self.run_cli("source", "add", "refs", "folder", self.refs, *flags)

    def record(self, obj):
        path = self.base / "record.json"
        path.write_text(json.dumps(obj), encoding="utf-8")
        return path

    def test_first_use_no_writes_or_scans(self):
        with patch("personal_aesthetic_ai.catalog.scan", side_effect=AssertionError):
            self.assertEqual(self.run_cli("status")["sources"], [])
            self.assertEqual(self.run_cli("record", "get", "PK003")["scope"], "method")
            self.assertTrue(self.run_cli("find", "裁切")["groups"]["knowledge"])
            self.run_cli("search", "车站", fail=True)
            self.assertFalse(self.state.exists())

    def test_same_title_in_three_libraries_round_trips_to_three_distinct_pixels(self):
        eagle = self.base / "refs.library"
        item = eagle / "images" / "EXAMPLE.info"
        billfish = self.base / "local"
        (billfish / ".bf").mkdir(parents=True)
        for src, color in [(item, "red"), (billfish, "blue"), (self.refs, "green")]:
            jpeg(src / "灯.jpg", color)
        (eagle / "metadata.json").write_bytes(b"{}")
        (item / "metadata.json").write_text(
            json.dumps(
                {"id": "EXAMPLE", "name": "灯", "ext": "jpg", "annotation": "雨夜", "star": 4}
            ),
            encoding="utf-8",
        )
        db = sqlite3.connect(billfish / ".bf/billfish.db")
        try:
            db.executescript("""
                CREATE TABLE bf_file(id, name, pid, is_hide, is_link);
                CREATE TABLE bf_folder(id, pid, name, hide, is_recycle);
                CREATE TABLE bf_recycle(file_id, folder_id);
                CREATE TABLE bf_material_userdata(file_id, score, note, origin);
                CREATE TABLE bf_tag_v2(id, pid, name);
                CREATE TABLE bf_tag_join_file(file_id, tag_id);
                INSERT INTO bf_file VALUES(1, '灯.jpg', 0, 0, 0);
                INSERT INTO bf_material_userdata VALUES(1, 0, '街角 雨夜', '');
            """)
        finally:
            db.close()

        def snapshot():
            return {
                p: p.read_bytes()
                for d in (eagle, billfish, self.refs)
                for p in d.rglob("*")
                if p.is_file()
            }

        original = snapshot()
        self.add("--preview")
        self.run_cli("source", "add", "e", "eagle", eagle, "--preview")
        self.run_cli("source", "add", "b", "billfish", billfish, "--preview")
        rows = self.run_cli("search", "灯", "--sheet", self.base / "three.jpg")["results"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({r["asset_id"] for r in rows}), 3)
        self.assertEqual(len(self.run_cli("search", "雨夜")["results"]), 2)
        for row in rows:
            preview = self.base / f"{row['source']}.jpg"
            data = self.run_cli("get", row["asset_id"], "--preview", preview)
            self.assertEqual(
                data["context"]["rating"], {"e": 4, "b": 0, "refs": None}[row["source"]]
            )
            with Image.open(preview) as im:
                pixel = im.getpixel((30, 40))
                self.assertEqual(
                    pixel.index(max(pixel)), {"e": 0, "b": 2, "refs": 1}[row["source"]]
                )
        plan = self.record({"sections": [{"items": [{"asset_id": r["asset_id"]} for r in rows]}]})
        mapping = self.run_cli("gallery", plan, self.base / "three")["mapping"]
        self.assertEqual(list(mapping.values()), [r["asset_id"] for r in rows])
        self.assertEqual(original, snapshot())

    def test_no_abbreviated_write_or_online_permissions(self):
        for command in [
            ["eagle-note", "ref", "--text", "look", "--ap", "--co", "digest"],
            ["note", "ref", "--text", "look", "--app"],
            ["record", "save", "r.json", "--con", "--ap"],
            ["index", "refs", "--allow-on", "--max-requests", "1"],
            ["source", "add", "refs", "folder", "here", "--pre"],
        ]:
            with (
                self.subTest(command=command),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                cli._commands().parse_args(["--project", str(self.root), *command])

    def test_confirmed_feedback_only_follows_the_original_image_on_request(self):
        self.add()
        item = self.run_cli("search", "车站 -人物")["results"][0]
        ref = item["asset_id"]
        file = Path(__file__).resolve().parents[1] / "examples/feedback.json"
        args = ("record", "save", file, "--asset-id", ref)
        self.run_cli(*args, "--apply", fail=True)
        draft = self.run_cli(*args, "--confirmed")["record"]
        saved = self.run_cli(*args, "--confirmed", "--apply")
        self.assertEqual(saved, draft)
        self.assertNotIn("feedback", self.run_cli("get", ref))
        tools = Tools(Project(self.root))
        fetched, _ = tools.call(
            "get_image", {"asset_id": ref, "preview": False, "allow_feedback": True}
        )
        row = fetched["feedback"]["items"][0]
        self.assertTrue(row["display"])
        self.assertFalse(row["adopt"])
        self.assertEqual(row["id"], saved["id"])
        self.assertEqual(fetched, self.run_cli("get", ref, "--allow-feedback"))
        self.run_cli("record", "save", self.record(saved), "--confirmed", "--apply", fail=True)
        jpeg(self.refs / item["path"], "pink")
        self.run_cli("get", ref, "--allow-feedback", fail=True)
        new = self.run_cli("search", "车站 -人物")["results"][0]
        self.assertFalse(
            self.run_cli("get", new["asset_id"], "--allow-feedback")["feedback"]["items"]
        )

    def test_empty_string_does_not_grant_a_project_or_folder(self):
        for command in (
            ["--project", "", "status"],
            ["--project", ".", "source", "add", "refs", "folder", "  "],
            ["--project", ".", "serve", "--gallery-root", ""],
        ):
            with (
                self.subTest(command=command),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                cli._commands().parse_args(command)

    def test_moved_project_cannot_reuse_media_permissions(self):
        self.run_cli("moment", "save", self.record({"work": "临时", "note": "时间线"}), "--apply")
        copy = self.base / "copy"
        shutil.copytree(self.root, copy)
        with self.assertRaises(ValueError):
            Project(copy)
        self.assertEqual(self.run_cli("find", "时间线")["groups"]["moments"][0]["work"], "临时")

    def test_change_of_library_directory_requires_reauthorization(self):
        self.add("--preview")
        self.refs.rename(self.base / "retired")
        jpeg(self.refs / "新图.jpg", "purple")
        self.run_cli("search", "新图", fail=True)
        self.run_cli("source", "remove", "refs")
        self.add()
        self.assertFalse(self.run_cli("search", "新图")["results"][0]["preview_allowed"])

    def test_revoke_without_losing_unrelated_configuration(self):
        self.add("--preview")
        config = self.state / "config.json"
        data = json.loads(config.read_bytes())
        data.update(user_extension=123)
        data["sources"][0]["custom"] = "keep"
        config.write_text(json.dumps(data), encoding="utf-8")
        (self.state / ".gitignore").write_text("*\n!config.json\n", encoding="utf-8")
        self.run_cli("source", "preview", "refs", "off")
        saved = json.loads(config.read_bytes())
        self.assertFalse(saved["sources"][0]["preview"])
        self.assertEqual(saved["sources"][0]["custom"], "keep")
        self.run_cli("source", "preview", "refs", "on", fail=True)
        self.run_cli("source", "remove", "refs")
        self.assertEqual(json.loads(config.read_bytes())["user_extension"], 123)

    def test_unrelated_json_is_not_echoed(self):
        data = self.record({"extra": "unrelated field"})
        for kind in ("moment", "record"):
            self.assertNotIn("unrelated field", self.run_cli(kind, "save", data, fail=True))
        self.assertFalse(self.state.exists())

    def test_bound_server_rejects_a_copied_start_command(self):
        with patch("personal_aesthetic_ai.server.serve", side_effect=AssertionError("started")):
            self.run_cli("serve", "--bound", fail=True)

    def test_context_excludes_incidental_url_credentials(self):
        from personal_aesthetic_ai.catalog import context
        from personal_aesthetic_ai.models import Asset, Source

        source = Source("images", "folder", self.refs)
        item = Asset(
            source,
            "x",
            self.refs / "x.png",
            "x",
            origin="https://" + "user:example" + "@example.invalid/photo?id=3&token=test#preview",
        )
        self.assertEqual(context(item, {})["origin"], "https://example.invalid/photo")

    def test_metadata_then_sheet_then_second_photo_then_gallery(self):
        self.add("--recursive")
        sheet = self.base / "联系表.jpg"
        query = ("search", "人物|人像 车站", "--also", "倒影 车站", "--sheet", sheet)
        self.run_cli(*query, fail=True)
        self.assertFalse(sheet.exists())
        self.run_cli("source", "preview", "refs", "on")
        rows = self.run_cli(*query)["results"]
        self.assertEqual([(x["number"], x["group"]) for x in rows], [(1, 1), (2, 1), (3, 2)])
        self.assertEqual(rows[1]["path"], "车站.jpg")
        self.assertEqual(rows[1]["missing"], ["人物|人像"])
        with Image.open(sheet) as im:
            self.assertEqual(im.width, 3 * 272)
            self.assertFalse(im.getexif())
        selected = rows[1]["asset_id"]
        large = self.base / "detail.jpg"
        info = self.run_cli("get", selected, "--preview", large)
        self.assertEqual(info["asset_id"], selected)
        self.assertEqual(info["title"], rows[1]["title"])
        with Image.open(large) as im:
            self.assertFalse(im.getexif())
            self.assertGreater(im.getpixel((44, 44))[2], 90)
        plan = self.record(
            {"sections": [{"items": [{"asset_id": selected, "purpose": "只看窗框"}]}]}
        )
        output = self.base / "现场"
        data = self.run_cli("gallery", plan, output)
        self.assertEqual(data["mapping"]["1"], selected)
        self.assertIn("只看窗框", (output / "index.html").read_text("utf-8"))
        self.run_cli("source", "preview", "refs", "off")
        self.run_cli("gallery", plan, self.base / "不能导出", fail=True)
        self.assertFalse((self.base / "不能导出").exists())

    def test_scope_isolation_overlaps_and_same_filename(self):
        self.add()
        self.run_cli("source", "add", "second", "folder", self.other)
        self.run_cli("source", "add", "shadow", "folder", self.refs / "雨窗", fail=True)
        self.run_cli("source", "add", "refs", "folder", self.other, fail=True)
        self.run_cli("source", "add", "parent", "folder", self.base, fail=True)
        self.run_cli("source", "add", "internal", "folder", self.state, fail=True)
        self.run_cli("search", "车站", "--source", "typo", fail=True)
        self.assertEqual(self.run_cli("search", "倒影")["results"], [])
        rows = self.run_cli("search", "车站 -人物")["results"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["asset_id"] for row in rows}), 2)
        key = self.run_cli("search", "车站", "--source", "second")["results"][0]["asset_id"]
        with self.assertRaises(ValueError):
            Catalog(Project(self.root), ["refs"]).get(key)
        self.run_cli("source", "remove", "second")
        self.run_cli("get", key, fail=True)
        self.assertTrue((self.other / "车站.jpg").is_file())

    def test_local_notes_are_attributed_versioned_and_searchable(self):
        self.add()
        ref = self.run_cli("search", "车站 -人物")["results"][0]["asset_id"]
        self.assertFalse(self.run_cli("note", ref, "--text", "留白")["applied"])
        self.assertFalse((self.state / "notes").exists())
        first = self.run_cli("note", ref, "--text", "边缘留白", "--apply")
        self.run_cli("note", ref, "--text", "并发编辑", "--apply", fail=True)
        self.run_cli(
            "note",
            ref,
            "--author",
            "user",
            "--text",
            "快到了",
            "--expected",
            first["revision"],
            "--apply",
        )
        self.assertEqual(self.run_cli("search", "快到了")["results"][0]["asset_id"], ref)
        context = self.run_cli("get", ref)["context"]
        self.assertEqual((context["agent_note"], context["user_note"]), ("边缘留白", "快到了"))
        self.assertNotIn(ref, [r["asset_id"] for r in self.run_cli("pending")["results"]])
        jpeg(self.refs / "车站.jpg", "yellow")
        self.run_cli("get", ref, fail=True)
        self.assertEqual(self.run_cli("search", "快到了")["results"], [])
        self.assertEqual(len(self.run_cli("pending")["results"]), 2)

    def test_incremental_index_similar_and_changed_file(self):
        self.add("--recursive")
        part = self.run_cli("index", "refs", "--limit", 1)
        self.assertTrue(part["partial"])
        full = self.run_cli("index", "refs")
        self.assertEqual((full["encoded"], full["reused"]), (2, 1))
        self.assertEqual(self.run_cli("index", "refs")["encoded"], 0)
        status = self.run_cli("status", "--scan")
        self.assertEqual(status["sources"][0]["indexes"]["visual"]["matching_locators"], 3)
        key = self.run_cli("search", "暖光")["results"][0]["asset_id"]
        related = self.run_cli("search", "--like", key)
        self.assertEqual(related["results"][0]["path"], "雨窗/倒影.jpg")
        self.assertEqual(related["effective_route"], "vector")
        self.assertNotIn(key, [r["asset_id"] for r in related["results"]])
        reverse = self.run_cli("search", "--image", self.refs / "车站.jpg")
        self.assertEqual(reverse["results"][0]["path"], "车站.jpg")
        jpeg(self.refs / "雨窗" / "倒影.jpg", "green")
        changed = self.run_cli("search", "--like", key)
        self.assertEqual(len(changed["results"]), 1)
        self.assertTrue(changed["warnings"])
        self.assertEqual(self.run_cli("index", "refs")["encoded"], 1)
        jpeg(self.refs / "人物 车站 暖光.jpg", "#eeeeee")
        self.run_cli("search", "--like", key, fail=True)

    def test_paid_encoder_cannot_be_triggered_by_a_default_search(self):
        self.add()
        with patch("personal_aesthetic_ai.vectors.make_encoder", side_effect=AssertionError):
            self.run_cli("index", "refs", "--provider", "voyage", fail=True)
            self.run_cli("index", "refs", "--provider", "voyage", "--allow-online", fail=True)
            self.run_cli("search", "车站")
            tools = Tools(Project(self.root))
            with self.assertRaises(ValueError):
                tools.call("search_images", {"provider": "voyage", "query": "暖光"})

    def test_invalid_gallery_and_preview_targets_never_replace_files(self):
        self.add("--preview")
        row = self.run_cli("search", "暖光")["results"][0]
        key = row["asset_id"]
        self.run_cli("get", key, "--preview", self.refs / "export.jpg", fail=True)
        self.assertFalse((self.refs / "export.jpg").exists())
        keep = self.base / "occupied.jpg"
        keep.write_bytes(b"original")
        self.run_cli("get", key, "--preview", keep, fail=True)
        self.assertEqual(keep.read_bytes(), b"original")
        plan = self.record({"sections": [{"items": [{"asset_id": key}]}]})
        self.run_cli("gallery", plan, self.refs / "export", fail=True)
        self.assertFalse((self.refs / "export").exists())

    def test_versioned_guides_and_feedback(self):
        guide = self.base / "film.md"
        guide.write_text("# 封面\n灯的倒影看不清\n", encoding="utf-8")
        doc = self.run_cli("record", "link", guide, "--workspace", "film")
        result = self.run_cli("find", "倒影", "--scope", "guide", "--workspace", "film")
        section = result["groups"]["knowledge"][0]["id"]
        self.assertEqual(self.run_cli("record", "get", section)["line"], 1)
        guide.write_text("# 封面\n改为日景\n", encoding="utf-8")
        self.run_cli("record", "get", section, fail=True)
        self.run_cli("record", "unlink", doc["id"])
        self.assertTrue(guide.is_file())
        item = self.record(
            {
                "scope": "feedback",
                "title": "封面",
                "source": "作者",
                "project": "film",
                "body": "水珠",
                "display": True,
                "adopt": False,
                "confirmed": True,
                "purpose": "封面",
                "conditions": "小图",
            }
        )
        self.run_cli("record", "save", item, "--apply", fail=True)
        record = self.run_cli("record", "save", item, "--apply", "--confirmed")
        self.run_cli("record", "get", record["id"], fail=True)
        self.assertFalse(self.run_cli("record", "get", record["id"], "--allow-feedback")["adopt"])
        self.assertNotIn(record["id"], str(self.run_cli("find", "水珠")))
        self.assertIn(record["id"], str(self.run_cli("find", "水珠", "--scope", "feedback")))

    def test_untrusted_moment_input_cannot_grant_file_access(self):
        data = {"work": "测试", "note": "剪点", "source_s": 12, "recording_s": 30}
        bad = self.record({**data, "source_path": "arbitrary.mp4", "preview": True})
        self.run_cli("moment", "save", bad, "--apply", fail=True)
        self.assertFalse(self.state.exists())
        rec = self.run_cli("moment", "save", self.record(data), "--apply")
        self.assertIn(rec["id"], str(self.run_cli("find", "剪点 00:12")))
        self.assertNotIn(rec["id"], str(self.run_cli("find", "剪点 00:30")))
        self.assertEqual(self.run_cli("moment", "get", rec["id"])["recording_s"], 30)
        self.run_cli("moment", "get", rec["id"], "--frame", self.base / "x.jpg", fail=True)

    def test_project_receipt_and_paths(self):
        self.add()
        self.assertEqual((self.state / ".gitignore").read_text().strip(), "*")
        self.assertFalse(Project(self.root).opinions())
        (self.state / "install.json").write_text('{"opinions":true}', encoding="utf-8")
        self.assertFalse(Project(self.root).opinions())
        protected = self.base / "local.library" / "nested"
        protected.mkdir(parents=True)
        with self.assertRaises(ValueError):
            Project(protected)
        link = self.base / "config-link"
        os.link(self.state / "config.json", link)
        self.run_cli("status", fail=True)

    def test_reincluded_data_and_unbound_opinion_settings(self):
        self.state.mkdir()
        (self.state / ".gitignore").write_text("*\n!config.json\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            Project(self.root).ensure_state()
        self.assertFalse((self.state / "config.json").exists())
        receipt = self.state / "install.json"
        receipt.write_text('{"project":"other","version":1,"opinions":"enable"}', encoding="utf-8")
        self.assertFalse(Project(self.root).opinions())

    def test_preview_revocation_also_applies_to_existing_catalogs(self):
        self.add("--preview")
        row = self.run_cli("search", "暖光")["results"][0]
        project = Project(self.root)
        old = Catalog(project)
        old.preview(row["asset_id"])
        project.change("refs", preview=False)
        with self.assertRaises(ValueError):
            old.preview(row["asset_id"])

    def test_preview_revoked_while_reading_must_not_be_returned(self):
        from personal_aesthetic_ai.sources import read_asset

        self.add("--preview")
        ref = self.run_cli("search", "暖光")["results"][0]["asset_id"]
        project = Project(self.root)

        def revoke(asset):
            pixels = read_asset(asset)
            project.change("refs", preview=False)
            return pixels

        with patch("personal_aesthetic_ai.catalog.read_asset", side_effect=revoke):
            with self.assertRaisesRegex(ValueError, "许可已更改"):
                Catalog(project).preview(ref)

    def test_revocation_during_batch_withholds_earlier_previews(self):
        from personal_aesthetic_ai.preview import image_bytes

        self.add("--preview")
        keys = [r["asset_id"] for r in self.run_cli("search", "车站")["results"]]
        self.assertEqual(len(keys), 2)
        project = Project(self.root)
        seen = []

        def revoke_on_second(pixels):
            seen.append(True)
            if len(seen) == 2:
                project.change("refs", preview=False)
            return image_bytes(pixels)

        with patch("personal_aesthetic_ai.preview.image_bytes", side_effect=revoke_on_second):
            with self.assertRaisesRegex(ValueError, "许可已更改"):
                Tools(project).call("get_image", {"asset_ids": keys})

    def test_cli_checks_permissions_before_saving_a_rendered_preview(self):
        from personal_aesthetic_ai import preview

        self.add("--preview")
        ref = self.run_cli("search", "暖光")["results"][0]["asset_id"]
        project = Project(self.root)
        photo, sheet = self.base / "one.jpg", self.base / "sheet.jpg"

        def revoke(*args):
            project.change("refs", preview=False)
            return b"rendered"

        with patch.object(preview, "image_bytes", side_effect=revoke):
            self.run_cli("get", ref, "--preview", photo, fail=True)
            self.assertFalse(photo.exists())
        project.change("refs", preview=True)
        with patch.object(preview, "contact_sheet", side_effect=revoke):
            self.run_cli("search", "暖光", "--sheet", sheet, fail=True)
            self.assertFalse(sheet.exists())

    def test_recent_eagle_hit_reopens_only_its_live_entry(self):
        eagle = self.base / "album.library"
        local = eagle / "images/A.info"
        other = eagle / "images/B.info"
        for folder in (local, other):
            jpeg(folder / "灯.jpg", "blue")
            (folder / "metadata.json").write_text(
                json.dumps({"name": "灯", "ext": "jpg", "id": folder.stem}), "utf-8"
            )
        (eagle / "metadata.json").write_bytes(b"{}")
        project = Project(self.root)
        project.add("album", "eagle", eagle, preview=True)
        tools = Tools(project, gallery_root=self.base)
        rows, _ = tools.call("search_images", {"queries": ["灯", "A.info"]})
        ref = rows["results"][0]["asset_id"]
        self.assertEqual(rows["results"][0]["path"], "images/A.info/灯.jpg")
        meta = local / "metadata.json"
        updated = dict(name="灯", ext="jpg", id="A", annotation="刚改的备注", folders=["X"])
        meta.write_text(json.dumps(updated), "utf-8")
        (eagle / "metadata.json").write_text(
            json.dumps({"folders": [{"id": "X", "name": "新分组"}]}), "utf-8"
        )
        with patch("personal_aesthetic_ai.catalog.scan", side_effect=AssertionError("full scan")):
            row, image = tools.call("get_image", {"asset_id": ref})
            self.assertEqual(row["context"]["annotation"], "刚改的备注")
            self.assertEqual(row["context"]["folders"], ["新分组"])
            self.assertTrue(image.startswith(b"\xff\xd8"))
            plan = {"sections": [{"items": [{"asset_id": ref}]}]}
            gallery, _ = tools.call("export_gallery", {"folder": "selected", "plan": plan})
            self.assertEqual(gallery["mapping"], {"1": ref})
            project.change("album", preview=False)
            with self.assertRaises(ValueError):
                tools.call("get_image", {"asset_id": ref})
            self.assertIsNone(tools.call("get_image", {"asset_id": ref, "preview": False})[1])
            project.change("album", preview=True)
            meta.write_text(json.dumps(dict(updated, isDeleted=True)), "utf-8")
            with self.assertRaises(ValueError):
                tools.call("get_image", {"asset_id": ref})
            meta.write_text(json.dumps(updated), "utf-8")
            jpeg(local / "灯.jpg", "red")
            with self.assertRaises(ValueError):
                tools.call("get_image", {"asset_id": ref})
            project.change("album", preview=None)
            with self.assertRaises(ValueError):
                tools.call("get_image", {"asset_id": ref})

    def test_revoking_during_gallery_preparation_stops_before_publishing(self):
        from personal_aesthetic_ai import gallery

        self.add("--preview")
        project = Project(self.root)
        tools = Tools(project, gallery_root=self.base)
        rows, _ = tools.call("search_images", {"query": "车站"})
        ref = rows["results"][0]["asset_id"]
        plan = {"sections": [{"items": [{"asset_id": ref}]}]}
        render = gallery.render

        def revoke(*args):
            page = render(*args)
            project.change("refs", preview=False)
            return page

        with patch.object(gallery, "render", side_effect=revoke):
            with self.assertRaises(ValueError):
                tools.call("export_gallery", {"folder": "cancelled", "plan": plan})
        self.assertFalse((self.base / "cancelled").exists())

    def test_index_mixed_static_and_animated_images(self):
        self.add()
        Image.new("RGB", (16, 16), "red").save(
            self.refs / "animated.gif",
            save_all=True,
            append_images=[Image.new("RGB", (16, 16), "blue")],
        )
        result = self.run_cli("index", "refs")
        self.assertEqual(result["indexed"], 2)
        self.assertEqual(result["unreadable"], 1)
        self.assertTrue(result["partial"])
        self.assertTrue(result["warnings"])

    def test_connect_is_project_only_and_preserves_hand_edits(self):
        target = self.root / ".opencode/opencode.jsonc"
        args = ("connect", "--client", "opencode")
        self.assertEqual(self.run_cli(*args)["action"], "create")
        self.assertFalse(target.exists())
        self.assertTrue(self.run_cli(*args, "--apply")["applied"])
        doc = json.loads(target.read_text("utf-8"))
        command = doc["mcp"]["servers"][connect.NAME]["command"]
        self.assertIn(str(self.root), command)
        self.assertEqual(self.run_cli(*args, "--apply")["action"], "unchanged")
        self.run_cli(*args, "--remove", "--apply")
        self.assertFalse(target.exists())
        target.write_text("// owner's file", encoding="utf-8")
        self.assertEqual(self.run_cli(*args, "--apply")["action"], "manual_merge")
        self.assertEqual(target.read_text("utf-8"), "// owner's file")
        self.run_cli("connect", "--client", "codex", "--apply")
        config = self.root / ".codex/config.toml"
        import tomllib

        parsed = tomllib.loads(config.read_text("utf-8"))
        self.assertEqual(parsed["mcp_servers"][connect.NAME]["args"], command[1:])
        config.write_text("custom = true\n", encoding="utf-8")
        self.run_cli("connect", "--client", "codex", "--remove", "--apply", fail=True)
        self.assertEqual(config.read_text("utf-8"), "custom = true\n")
