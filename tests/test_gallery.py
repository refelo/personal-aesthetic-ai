import base64
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from personal_aesthetic_ai.gallery import export_gallery

try:
    from PIL import Image
except ImportError:
    Image = None


@unittest.skipUnless(Image, "图册需要 Pillow")
class Gallery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.target = self.root / "交付"
        self.library = self.root / "图库"
        example = Path(__file__).resolve().parents[1] / "examples" / "gallery.json"
        self.plan = json.loads(example.read_text(encoding="utf8"))
        buf = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = "private-author"
        exif[34853] = {1: "N", 2: (35, 10, 20)}
        Image.new("RGB", (24, 12), "orange").save(buf, "JPEG", exif=exif)
        self.raw = buf.getvalue()
        self.fetch = Mock(return_value=self.raw)

    def export(self):
        return export_gallery(self.target, self.plan, self.fetch, protected_roots=[self.library])

    def test_page(self):
        self.plan["title"] = "</title><script>alert(1)</script>\n![x](https://invalid.example/)"
        result = self.export()
        page = Path(result["html"]).read_text(encoding="utf8")
        self.assertEqual(page.count("<script>"), 1)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn(result["mapping"]["1"], page)
        md = (self.target / "gallery.md").read_text(encoding="utf8")
        self.assertIn("\n    ![x]", md)
        pics = re.findall('src="data:image/jpeg;base64,([^"]+)"', page)
        self.assertEqual(len(pics), 2)
        for pic in pics:
            with Image.open(io.BytesIO(base64.b64decode(pic))) as image:
                self.assertEqual(image.size, (12, 24))
                self.assertFalse(image.getexif())

    def test_order(self):
        first = self.export()
        self.plan["sections"].reverse()
        second = self.export()
        self.assertEqual(first["mapping"], second["mapping"])
        self.assertEqual(second["items"][0]["number"], 2)
        self.plan["sections"][0]["items"][0]["asset_id"] = "新图"
        self.assertEqual(self.export()["mapping"]["3"], "新图")

    def test_unowned(self):
        self.export()
        for name in ("gallery.md", "gallery.json", "index.html", "其他"):
            path = self.target / name
            original = path.read_bytes() if path.exists() else b""
            path.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                self.export()
            self.assertEqual(path.read_bytes(), original + b" ")
            path.write_bytes(original)

    def test_validation(self):
        self.plan["attachments"] = [{"path": "file"}]
        with self.assertRaises(ValueError):
            self.export()
        del self.plan["attachments"]
        item = self.plan["sections"][1]["items"][0]
        item["path"] = "file"
        with self.assertRaises(ValueError):
            self.export()
        del item["path"]
        item["asset_id"] = self.plan["sections"][0]["items"][0]["asset_id"]
        with self.assertRaises(ValueError):
            self.export()
        self.fetch.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_failure(self):
        self.export()
        before = {p: p.read_bytes() for p in self.target.iterdir()}
        self.fetch.side_effect = [self.raw, b"bad"]
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual(before, {p: p.read_bytes() for p in self.target.iterdir()})

    def test_paths(self):
        for path in (
            self.library / "child",
            self.root / ".." / "other",
            Path("relative"),
        ):
            self.target = path
            with self.assertRaises(ValueError):
                self.export()
        self.fetch.assert_not_called()

    def test_link(self):
        self.export()
        os.link(self.target / "gallery.md", self.root / "copy")
        with self.assertRaises(ValueError):
            self.export()

    def test_path_as_id(self):
        for key in ("../photo.jpg", r"C:\photo.jpg", "file:///photo.jpg"):
            self.plan["sections"][0]["items"][0]["asset_id"] = key
            with self.assertRaises(ValueError):
                self.export()
        self.fetch.assert_not_called()

    def test_during_fetch(self):
        self.export()
        previous = (self.target / "index.html").read_bytes()

        def changed(_):
            (self.target / "gallery.md").write_bytes(b"edited")
            return self.raw

        self.fetch.side_effect = changed
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual((self.target / "gallery.md").read_bytes(), b"edited")
        self.assertEqual((self.target / "index.html").read_bytes(), previous)

    def test_minimal_empty_target(self):
        self.target.mkdir()
        self.plan = {"sections": [{"items": [{"asset_id": "moment:one"}]}]}
        result = self.export()
        self.assertEqual(result["mapping"], {"1": "moment:one"})
        self.fetch.assert_called_once_with("moment:one")

    def test_folder_sources_and_permission(self):
        from personal_aesthetic_ai.catalog import Catalog
        from personal_aesthetic_ai.project import Project

        project = Project(self.root)
        self.library.mkdir()
        for name in ("first", "second"):
            folder = self.library / name
            folder.mkdir()
            (folder / "private-photo.jpg").write_bytes(self.raw)
            project.add(name, "folder", folder, preview=name == "first")
        ids = [r["asset_id"] for r in Catalog(project).pending()["results"]]
        self.assertEqual(len(set(ids)), 2)
        self.plan = {"sections": [{"items": [{"asset_id": k} for k in ids]}]}
        self.fetch = Catalog(project).preview
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.target.exists())
        project.change("second", preview=True)
        self.fetch = Catalog(project).preview
        result = self.export()
        self.assertEqual(list(result["mapping"].values()), ids)
        for path in self.target.iterdir():
            self.assertNotIn(b"private-photo", path.read_bytes())
        (self.library / "first" / "private-photo.jpg").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.export()

    def test_references(self):
        self.plan["sections"].reverse()
        self.export()
        self.plan["sections"].reverse()
        result = self.export()
        page = Path(result["html"]).read_text(encoding="utf8")
        self.assertIn('<a href="#p1">#1</a>', page)
        self.assertLess(page.index('id="p2"'), page.index('id="p1"'))
        self.assertIn("脚跟抬起", page.split('id="p1"')[1].split("</figure>")[0])
        self.plan["sections"].pop()
        self.export()
        page = Path(result["html"]).read_text(encoding="utf8")
        self.assertNotIn('href="#p1"', page)

    def test_symlink(self):
        self.library.mkdir()
        try:
            self.target.symlink_to(self.library, target_is_directory=True)
        except OSError:
            self.skipTest("当前环境不允许创建符号链接")
        self.target /= "子目录"
        with self.assertRaises(ValueError):
            self.export()
        self.fetch.assert_not_called()
