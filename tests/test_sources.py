"""Isolated local sources; no installed clients or existing libraries."""

import json
import os
import sqlite3
import stat
import tempfile
import unittest
import zlib
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from personal_aesthetic_ai import sources
from personal_aesthetic_ai.models import Asset, Source
from personal_aesthetic_ai.sources import check_path, read_asset, scan, validate_source


def png():
    def chunk(tag, data):
        return len(data).to_bytes(4) + tag + data + zlib.crc32(tag + data).to_bytes(4)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", (1).to_bytes(4) * 2 + bytes([8, 0, 0, 0, 0]))
        + chunk(b"IDAT", zlib.compress(b"\0\x80"))
        + chunk(b"IEND", b"")
    )


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "图库"
        self.root.mkdir()
        self.source = Source("test", "folder", self.root)
        self.warnings = []

    def put(self, rel, data=None):
        path = self.root / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(png() if data is None else data)
        return path

    def rows(self):
        return list(scan(self.source, self.warnings))

    def snapshot(self):
        return {
            p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in self.root.rglob("*")
        }

    def redirect(self, link, target):
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(target, target_is_directory=True)

    def test_folder_scope_and_no_original_reads(self):
        for path in (
            "灯.PNG",
            "海/灯.PNG",
            "图.svg",
            "图.png.exe",
            ".隐藏.png",
            ".git/图.png",
            "private/图.png",
            "node_modules/图.png",
            "cache/图.png",
            "$RECYCLE.BIN/图.png",
            "相册.library/images/条目.info/图.png",
        ):
            self.put(path)
        validate_source(self.source)
        with (
            patch.object(os, "open", side_effect=AssertionError),
            patch.object(Path, "open", side_effect=AssertionError),
        ):
            self.assertEqual([a.key for a in self.rows()], ["灯.PNG"])
            self.source = replace(self.source, recursive=True)
            rows = self.rows()
            self.assertEqual({a.key for a in rows}, {"灯.PNG", "海/灯.PNG"})
            self.assertEqual(check_path(rows[0]).st_size, len(png()))
        self.assertEqual(read_asset(rows[0]), png())

    def test_recursive_multilevel_same_name_and_io(self):
        files = [self.put(f"收藏/海/{when}/窗.png") for when in ("清晨", "正午", "深夜")]
        text = self.put("收藏/海/说明.txt", b"words")
        for folder in (
            "System Volume Information",
            ".cache",
            "Credentials",
            "Sensitive",
            "回收站",
            "临时.lrdata",
            "Build",
        ):
            self.put(f"收藏/{folder}/图.png")
        probes = Counter()
        original = Path.lstat

        def record(path):
            probes[path] += 1
            return original(path)

        with (
            patch.object(Path, "lstat", new=record),
            patch.object(os, "scandir", wraps=os.scandir) as walk,
            patch.object(sources, "_read", side_effect=AssertionError),
        ):
            self.assertEqual(self.rows(), [])
            self.assertEqual(walk.call_count, 1)
            walk.reset_mock()
            self.source = replace(self.source, recursive=True)
            result = self.rows()
            visited = [call.args[0] for call in walk.call_args_list]
        self.assertEqual(
            Counter(visited),
            Counter(
                {self.root, self.root / "收藏", self.root / "收藏/海", *(p.parent for p in files)}
            ),
        )
        self.assertEqual(probes[text], 0)
        self.assertEqual([probes[p] for p in files], [1, 1, 1])
        self.assertEqual({a.path for a in result}, set(files))
        self.assertEqual(len({a.key for a in result}), 3)
        for item in result:
            self.assertEqual(item.folders, item.path.relative_to(self.root).parts[:-1])
            self.assertEqual(item.key, item.relative)
            self.assertEqual(read_asset(item), png())

    def test_folder_cannot_expose_hidden_billfish_records(self):
        self.generation(v2=True)
        self.sql("UPDATE bf_file SET is_hide=1 WHERE id=10;")
        self.assertEqual([row.key for row in self.rows()], ["11"])
        folder = Source("plain", "folder", self.root, recursive=True)
        with (
            patch.object(sqlite3, "connect", side_effect=AssertionError),
            patch.object(sources, "_read", side_effect=AssertionError),
        ):
            for root in (self.root, self.root / "海", self.root / "海/夜"):
                plain = replace(folder, root=root)
                with self.subTest(name=root.name), self.assertRaises(ValueError):
                    validate_source(plain)
                with self.assertRaises(ValueError):
                    list(scan(plain, []))
            outer = replace(folder, root=self.base)
            self.assertEqual(list(scan(outer, [])), [])

    def test_folder_boundaries_on_registration_and_cached_reads(self):
        self.source = replace(self.source, recursive=True)
        markers = (".bf", ".billfish", "billfish.db", "eagle")
        for label in markers:
            self.put(f"库-{label}/子/下一层/图.png")
        cached = self.rows()
        self.assertEqual(len(cached), len(markers))
        for label in markers:
            library = self.root / f"库-{label}"
            if label == "eagle":
                (library / "images").mkdir()
                self.put(f"库-{label}/metadata.json", b"not parsed")
            elif label == "billfish.db":
                self.put(f"库-{label}/billfish.db", b"not opened")
            else:
                self.put(f"库-{label}/{label}/billfish.db", b"not opened")

        original = Path.lstat

        def probe(path):
            if path.parent.name in (".bf", ".billfish"):
                raise AssertionError("must not probe inside a library marker")
            return original(path)

        with (
            patch.object(Path, "lstat", new=probe),
            patch.object(os, "open", side_effect=AssertionError),
            patch.object(Path, "open", side_effect=AssertionError),
            patch.object(sqlite3, "connect", side_effect=AssertionError),
        ):
            for item in cached:
                with self.subTest(item=item.relative):
                    for root in (item.path.parents[2], item.path.parent):
                        with self.assertRaises(ValueError):
                            validate_source(replace(self.source, root=root))
                    with self.assertRaises(ValueError):
                        check_path(item)
                    with self.assertRaises(ValueError):
                        read_asset(item)

    def test_folder_skips_nested_libraries_before_any_image_probe(self):
        self.source = replace(self.source, recursive=True)
        self.put("普通/images/图.png")
        self.put("独立/metadata.json", b"not read")
        self.put("独立/图.png")
        for name, marker in (
            ("甲", ".bf"),
            ("乙", ".billfish"),
            ("丙", "billfish.db"),
            ("丁", "metadata.json"),
        ):
            self.put(f"混合/{name}/{marker}", b"not read")
            self.put(f"混合/{name}/01.png")
            self.put(f"混合/{name}/images/图.png")
        with (
            patch.object(os, "scandir", wraps=os.scandir) as walk,
            patch.object(sources, "_image_stat", wraps=sources._image_stat) as probe,
            patch.object(sources, "_read", side_effect=AssertionError),
        ):
            self.assertEqual(
                {a.relative for a in self.rows()}, {"普通/images/图.png", "独立/图.png"}
            )
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(walk.call_count, 9)

    def test_offline_system_hidden_and_recall_flags(self):
        path = self.put("子/图.png")
        self.source = replace(self.source, recursive=True)
        (item,) = self.rows()
        original = Path.lstat
        for flag in (
            stat.FILE_ATTRIBUTE_OFFLINE,
            stat.FILE_ATTRIBUTE_SYSTEM,
            stat.FILE_ATTRIBUTE_HIDDEN,
            stat.FILE_ATTRIBUTE_REPARSE_POINT,
            stat.FILE_ATTRIBUTE_DEVICE,
            0x40000,
            0x400000,
        ):
            for blocked in (path, path.parent, self.root):

                def mark(candidate, blocked=blocked, flag=flag):
                    if candidate == blocked:
                        return SimpleNamespace(st_file_attributes=flag)
                    return original(candidate)

                with (
                    self.subTest(flag=flag, blocked=blocked),
                    patch.object(Path, "lstat", new=mark),
                    patch.object(sources, "_read", side_effect=AssertionError),
                ):
                    if blocked == self.root:
                        with self.assertRaises(ValueError):
                            validate_source(self.source)
                    else:
                        self.assertEqual(self.rows(), [])
                    with self.assertRaises(ValueError):
                        read_asset(item)

    def test_unavailable_library_never_falls_back_or_creates_files(self):
        self.put("灯.png")
        before = self.snapshot()
        for kind in ("folder", "billfish", "eagle"):
            root = self.root / "缺失" if kind == "folder" else self.root
            self.source = replace(self.source, kind=kind, root=root)
            with self.subTest(kind=kind), self.assertRaises((OSError, ValueError)):
                validate_source(self.source)
            with self.assertRaises((OSError, ValueError)):
                self.rows()
        self.assertEqual(self.snapshot(), before)

    def test_outside_hidden_stream_and_nested_paths(self):
        self.put("../外.png")
        for path in (
            self.base / "外.png",
            self.root / "../外.png",
            self.put("海/图.png"),
            self.put(".图.png"),
            self.root / "图.png:流.png",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                read_asset(Asset(self.source, "bad", path, "bad"))
        for root in (Path("relative"), Path("//host/share/dir"), Path("C:relative")):
            with (
                patch.object(Path, "lstat", side_effect=AssertionError),
                self.assertRaises(ValueError),
            ):
                validate_source(replace(self.source, root=root))

    def test_bad_header_size_and_replacement(self):
        for name, data in (
            ("图.png", b"plain text file"),
            ("图.webp", b"RIFF1234WAVE"),
            ("截断.png", png()[:24]),
            ("图.bmp", b"BM" + bytes(60)),
        ):
            with self.assertRaises(ValueError):
                read_asset(Asset(self.source, name, self.put(name, data), "bad"))
        asset = Asset(self.source, "ok.png", self.put("ok.png"), "ok")
        with patch.object(sources, "MAX_IMAGE_BYTES", 16), self.assertRaises(ValueError):
            read_asset(asset)
        original = sources._read

        def swap(*args):
            data = original(*args)
            before = asset.path.stat()
            replacement = self.put("替换.png")
            os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
            replacement.replace(asset.path)
            return data

        with patch.object(sources, "_read", side_effect=swap), self.assertRaises(ValueError):
            read_asset(asset)

    def test_file_changed_before_first_read(self):
        self.put("灯.png")
        (item,) = self.rows()
        real_open = os.open

        def swap(name, flags):
            self.put("替换.png").replace(item.path)
            return real_open(name, flags)

        with patch.object(os, "open", side_effect=swap), self.assertRaises(ValueError):
            read_asset(item)

    def test_redirected_ancestor(self):
        link = self.root / "子目录"
        target = self.base / "其他"
        self.put("子目录/子/图.png")
        self.source = replace(self.source, recursive=True)
        (item,) = self.rows()
        link.rename(target)
        self.redirect(link, target)
        self.assertEqual(self.rows(), [])
        with self.assertRaises(ValueError):
            validate_source(replace(self.source, root=link / "子"))
        with self.assertRaises(ValueError):
            read_asset(item)

    def test_library_data_directory_redirected(self):
        self.billfish()
        self.eagle("A")
        for kind, name in (("billfish", ".bf"), ("eagle", "images")):
            self.source = replace(self.source, kind=kind)
            link = self.root / name
            outside = self.base / name
            link.rename(outside)
            self.redirect(link, outside)
            with (
                patch.object(sqlite3, "connect", side_effect=AssertionError),
                patch.object(sources, "_read", side_effect=AssertionError),
                self.assertRaises(ValueError),
            ):
                self.rows()

    def eagle(self, key, **changes):
        self.source = replace(self.source, kind="eagle")
        data = dict(
            id=key,
            name="灯",
            ext="png",
            tags=["侧光"],
            folders=["b"],
            star=0,
            url="https://example.invalid",
            annotation="保留原文\n下一行",
            comments=[{"annotation": "左上角"}, "远景"],
        )
        data.update(changes)
        self.put(f"images/{key}.info/metadata.json", json.dumps(data).encode())
        self.put(f"images/{key}.info/灯.png")

    def test_eagle_context_and_deleted(self):
        folders = [{"name": "海", "id": "a", "children": [{"name": "夜", "id": "b"}]}]
        self.put("metadata.json", json.dumps({"folders": folders}).encode())
        self.eagle("A-1")
        self.eagle("B", isDeleted=True)
        self.eagle("C", deleted=True)
        self.eagle("D", name="../灯")
        self.eagle("E", id="A-1")
        self.put("images/F.info/metadata.json", b"bad")
        validate_source(self.source)
        (asset,) = self.rows()
        self.assertEqual(asset.key, "A-1")
        self.assertEqual(asset.tags, ("侧光",))
        self.assertEqual(asset.folders, ("海 / 夜",))
        self.assertEqual(asset.comments, ("左上角", "远景"))
        self.assertEqual(asset.note, "保留原文\n下一行")
        self.assertEqual(asset.rating, 0)
        self.assertEqual(asset.origin, "https://example.invalid")
        self.assertEqual(read_asset(asset), png())
        with self.assertRaises(ValueError):
            read_asset(replace(asset, key="B"))

    def test_eagle_human_fields_exact_readonly_and_live(self):
        note = "  只参考窗上这道光。\r\n\r\n保留  间距。  \n"
        mark = {"x": 1, "y": 2, "width": 20, "height": 30, "annotation": " 亮边\n在这里 "}
        self.eagle("A", annotation=note, comments=[mark], tags=["逆光", "人 像"], star=5)
        self.eagle("B", annotation="同名图另有备注")
        self.put("metadata.json", b'{"folders":[]}')
        before = self.snapshot()
        with patch.object(sources, "_read", wraps=sources._read) as opened:
            a, b = self.rows()
            self.assertEqual(
                [call.args[0].name for call in opened.call_args_list], ["metadata.json"] * 3
            )
        self.assertNotEqual(a.key, b.key)
        self.assertEqual(a.note, note)
        self.assertEqual(a.comments, (mark["annotation"],))
        self.assertEqual(a.tags, ("逆光", "人 像"))
        self.assertEqual(a.rating, 5)
        self.assertEqual(b.note, "同名图另有备注")
        self.assertEqual(read_asset(a), png())
        self.assertEqual(self.snapshot(), before)
        self.eagle("A", annotation="新备注")
        self.assertEqual(self.rows()[0].note, "新备注")
        self.eagle("A", isDeleted=True)
        with self.assertRaises(ValueError):
            read_asset(a)
        self.assertEqual([item.key for item in self.rows()], ["B"])

    def test_eagle_duplicate_fields_ambiguous_note_and_linked_metadata(self):
        self.eagle("A")
        self.eagle("B", annotation=["不是字符串"])
        self.eagle("C")
        self.put(
            "images/A.info/metadata.json",
            b'{"id":"A","name":"a","ext":"png","isDeleted":true,"isDeleted":false}',
        )
        self.put("images/A.info/a.png")
        os.link(self.root / "images/C.info/metadata.json", self.base / "外.json")
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.warnings)

    def test_eagle_missing_original_never_uses_thumbnail(self):
        self.eagle("A")
        (self.root / "images/A.info/灯.png").rename(self.root / "images/A.info/灯_thumbnail.png")
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.warnings)

    def test_large_eagle_scan_keeps_order_and_rejects_invalid_entries(self):
        self.put("metadata.json", b"{}")
        for i in reversed(range(150)):
            self.eagle(f"A{i:03}", isDeleted=i % 23 == 0)
        self.put("images/A051.info/metadata.json", b"invalid")
        expected = [f"A{i:03}" for i in range(150) if i % 23 != 0 and i != 51]
        self.assertEqual([a.key for a in self.rows()], expected)
        self.assertEqual(self.warnings, ["已跳过 1 个无法核对的 Eagle 条目。"])
        with self.assertRaises(ValueError):
            sources.eagle_entry(self.source, "../A000", [])

    def sql(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(sql)

    def billfish(self):
        self.source = replace(self.source, kind="billfish")
        self.db = self.root / ".bf/billfish.db"
        self.db.parent.mkdir()
        self.sql("""
            CREATE TABLE bf_folder(id, name, pid);
            CREATE TABLE bf_file(id, name, pid);
            CREATE TABLE bf_material_userdata(file_id, score, note, origin);
            CREATE TABLE bf_tag_v2(id, name, pid);
            CREATE TABLE bf_tag_join_file(file_id, tag_id);
            INSERT INTO bf_folder VALUES (1,'海',NULL),(2,'夜',1),(3,'晨',1);
            INSERT INTO bf_file VALUES (10,'灯.png',2),(11,'灯.png',3);
            INSERT INTO bf_material_userdata VALUES (10,0,'手写备注','https://example.invalid');
            INSERT INTO bf_tag_v2 VALUES (1,'用光',0),(2,'逆光',1);
            INSERT INTO bf_tag_join_file VALUES (10,2);
        """)
        self.put("海/夜/灯.png")
        self.put("海/晨/灯.png")

    def test_billfish_same_name_readonly(self):
        self.billfish()
        before = self.snapshot()
        with (
            patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect,
            patch.object(sources, "_read", side_effect=AssertionError),
        ):
            validate_source(self.source)
            a, b = self.rows()
            for call in connect.call_args_list:
                self.assertEqual(call.args, (self.db.as_uri() + "?mode=ro&immutable=1",))
                self.assertTrue(call.kwargs["uri"])
        self.assertNotEqual(a.key, b.key)
        self.assertEqual(a.relative, "海/夜/灯.png")
        self.assertEqual(b.relative, "海/晨/灯.png")
        self.assertEqual(a.tags, ("逆光", "用光 / 逆光"))
        self.assertEqual((a.note, a.rating, a.origin), ("手写备注", 0, "https://example.invalid"))
        self.assertEqual(b.tags, ())
        self.assertEqual(read_asset(a), png())
        self.assertEqual(self.snapshot(), before)

    def test_billfish_deep_tags_and_duplicate_paths(self):
        self.billfish()
        self.sql("""
            INSERT INTO bf_folder VALUES (4,'夜',1);
            INSERT INTO bf_file VALUES (12,'灯.PNG',4);
            INSERT INTO bf_tag_v2 VALUES (3,'侧逆光',2),(4,'孤立',99),(5,'环',5);
            INSERT INTO bf_tag_join_file VALUES (11,3),(11,3),(11,4),(11,5);
        """)
        (item,) = self.rows()
        self.assertEqual(item.relative, "海/晨/灯.png")
        self.assertEqual(item.tags, ("侧逆光", "用光 / 逆光 / 侧逆光", "孤立", "环"))
        self.assertTrue(self.warnings)
        self.sql("INSERT INTO bf_material_userdata VALUES (10,1,'另一条备注','');")
        with self.assertRaises(ValueError):
            self.rows()

    def test_billfish_hidden_status_and_ancestors_before_file_access(self):
        self.billfish()
        self.sql("""
            ALTER TABLE bf_file ADD COLUMN is_hide DEFAULT 0;
            ALTER TABLE bf_folder ADD COLUMN is_hide DEFAULT 0;
            ALTER TABLE bf_file ADD COLUMN is_recycle DEFAULT 0;
            ALTER TABLE bf_folder ADD COLUMN is_deleted DEFAULT 0;
            UPDATE bf_file SET is_hide=1 WHERE id=10;
        """)
        with patch.object(sources, "_image_stat", wraps=sources._image_stat) as checked:
            self.assertEqual([a.key for a in self.rows()], ["11"])
            self.assertEqual(
                [c.args[0] for c in checked.call_args_list], [self.root / "海/晨/灯.png"]
            )
        self.assertEqual(self.warnings, [])
        for value in ("NULL", "-1", "'0'", "'false'"):
            self.sql(f"UPDATE bf_file SET is_hide={value} WHERE id=10;")
            self.assertEqual([a.key for a in self.rows()], ["11"])
        self.sql("UPDATE bf_file SET is_hide=0; UPDATE bf_folder SET is_hide=1 WHERE id=1;")
        with patch.object(sources, "_image_stat", side_effect=AssertionError):
            self.assertEqual(self.rows(), [])
        self.sql("""
            UPDATE bf_folder SET is_hide=0;
            UPDATE bf_folder SET is_deleted=1 WHERE id=2;
            UPDATE bf_file SET is_recycle=1 WHERE id=11;
        """)
        self.assertEqual(self.rows(), [])
        self.sql("""
            UPDATE bf_folder SET is_deleted=0;
            UPDATE bf_file SET is_recycle=0;
            INSERT INTO bf_file (id,name,pid,is_hide) VALUES (12,'灯.png',2,1);
        """)
        self.assertEqual([a.key for a in self.rows()], ["11"])

    def test_billfish_exact_legacy_tags_only(self):
        self.billfish()
        self.sql("ALTER TABLE bf_tag_v2 RENAME TO bf_tag;")
        validate_source(self.source)
        self.assertEqual(self.rows()[0].tags, ("逆光", "用光 / 逆光"))
        self.assertTrue(any("is_hide" in warning for warning in self.warnings))
        self.sql("CREATE VIEW bf_tag_v2 AS SELECT * FROM bf_tag;")
        with self.assertRaises(ValueError):
            self.rows()
        self.sql("DROP VIEW bf_tag_v2; DROP TABLE bf_tag; CREATE TABLE bf_tag(id,name,parentId);")
        with self.assertRaises(ValueError):
            self.rows()

    def generation(self, *, v2):
        """Synthetic subset of the two observed layouts. No external fixtures."""
        self.source = replace(self.source, kind="billfish")
        self.db = self.root / ".bf/billfish.db"
        self.db.parent.mkdir()
        self.sql("""
            CREATE TABLE bf_file(id INTEGER, name TEXT, pid INTEGER, is_hide INTEGER, is_link INTEGER);
            CREATE TABLE bf_folder(id INTEGER, name TEXT, pid INTEGER, hide INTEGER, is_recycle INTEGER);
            CREATE TABLE bf_recycle(id INTEGER, file_id INTEGER, folder_id INTEGER,
                                    born INTEGER, original_name TEXT, recycle_name TEXT);
            CREATE TABLE bf_tag(id INTEGER, name TEXT, color TEXT, born INTEGER);
            CREATE TABLE bf_tag_join_file(file_id INTEGER, tag_id INTEGER);
            CREATE TABLE bf_material_userdata(file_id INTEGER, score INTEGER, note TEXT, origin TEXT);
            INSERT INTO bf_folder VALUES (1,'海',0,0,0),(2,'夜',1,0,0);
            INSERT INTO bf_file VALUES (10,'灯.png',2,0,0),(11,'船.png',2,0,0);
            INSERT INTO bf_tag VALUES (5,'旧标签',NULL,0);
            INSERT INTO bf_tag_join_file VALUES (10,5);
            INSERT INTO bf_material_userdata VALUES (10,3,'合成备注','');
        """)
        if v2:
            self.sql("""
                CREATE TABLE bf_tag_v2(id INTEGER, name TEXT, pid INTEGER, seq INTEGER,
                                       icon TEXT, color TEXT, born INTEGER);
                INSERT INTO bf_tag_v2(id,name,pid) VALUES (4,'颜色',0),(5,'蓝色',4);
            """)
        self.put("海/夜/灯.png")
        self.put("海/夜/船.png")

    def test_billfish_flat_legacy_tags(self):
        self.generation(v2=False)
        before = self.snapshot()
        validate_source(self.source)
        lamp, boat = self.rows()
        self.assertEqual(lamp.tags, ("旧标签",))
        self.assertEqual(boat.tags, ())
        self.assertEqual(read_asset(lamp), png())
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.warnings, [])

    def test_billfish_direct_lookup_checks_only_referenced_files_and_never_loses_guards(self):
        from personal_aesthetic_ai.catalog import Catalog
        from personal_aesthetic_ai.project import Project

        self.generation(v2=True)
        studio = self.base / "studio"
        studio.mkdir()
        project = Project(studio)
        project.add("local", "billfish", self.root, preview=True)
        a, b = [r["asset_id"] for r in Catalog(project).pending()["results"]]
        self.sql("UPDATE bf_material_userdata SET note='新备注' WHERE file_id=10;")
        fresh = Catalog(project)
        with patch.object(sources, "_image_stat", wraps=sources._image_stat) as probe:
            self.assertEqual(fresh.get(a)["context"]["annotation"], "新备注")
            self.assertEqual(
                {c.args[0] for c in probe.call_args_list}, {self.root / "海/夜/灯.png"}
            )
        with patch.object(sources, "_billfish_rows", side_effect=AssertionError):
            self.assertEqual(fresh.preview(b), png())
        self.sql("UPDATE bf_file SET is_hide=1 WHERE id=10;")
        with patch.object(sources, "_read", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                fresh.preview(a)
            with self.assertRaises(ValueError):
                Catalog(project).preview(a)
            self.sql("INSERT INTO bf_file VALUES (12,'船.png',2,1,0);")
            with self.assertRaises(ValueError):
                Catalog(project).preview(b)
        self.sql("DELETE FROM bf_file WHERE id=12; UPDATE bf_file SET is_hide=0;")
        self.assertEqual(len(Catalog(project).collect()), 2)
        (self.root / "海/夜/灯.png").unlink()
        with self.assertRaises((ValueError, OSError)):
            Catalog(project).preview(a)
        remaining = Catalog(project).collect()
        self.assertEqual([v.key for v in remaining.values()], ["11"])

    def test_billfish_two_tag_tables_link_and_hidden_ancestor(self):
        self.generation(v2=True)
        self.sql("UPDATE bf_file SET is_link=1 WHERE id=11;")
        before = self.snapshot()
        with patch.object(sources, "_image_stat", wraps=sources._image_stat) as probe:
            (lamp,) = self.rows()
            self.assertEqual(lamp.tags, ("蓝色", "颜色 / 蓝色"))
            self.assertEqual(probe.call_count, 1)
        self.assertEqual(self.warnings, [])
        self.assertEqual(self.snapshot(), before)
        self.sql("UPDATE bf_file SET is_link=NULL WHERE id=11;")
        self.assertEqual([item.key for item in self.rows()], ["10"])
        for flags in ("hide=1", "hide=NULL", "hide=0,is_recycle=1"):
            self.sql(f"UPDATE bf_folder SET {flags} WHERE id=1;")
            with patch.object(sources, "_image_stat", side_effect=AssertionError):
                self.assertEqual(self.rows(), [])

    def test_billfish_recycle_matches_file_not_its_siblings(self):
        self.generation(v2=True)
        self.sql("""
            INSERT INTO bf_recycle(id,file_id,folder_id) VALUES (1,10,2),(2,NULL,2);
        """)
        before = self.snapshot()
        with patch.object(sources, "_image_stat", wraps=sources._image_stat) as probe:
            (boat,) = self.rows()
            self.assertEqual(boat.key, "11")
            self.assertEqual(probe.call_count, 1)
        self.assertEqual(read_asset(boat), png())
        self.assertEqual(self.snapshot(), before)
        self.sql("DROP TABLE bf_recycle; CREATE VIEW bf_recycle AS SELECT * FROM bf_file;")
        with self.assertRaises(ValueError):
            self.rows()

    def test_billfish_stale_after_scan_even_if_times_restored(self):
        self.generation(v2=True)
        lamp, boat = self.rows()
        self.assertEqual(read_asset(lamp), png())
        previous = {p: p.stat() for p in (self.db, self.db.parent)}
        self.sql("UPDATE bf_material_userdata SET score=4 WHERE file_id=10;")
        for path, info in previous.items():
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(self.db.stat().st_size, previous[self.db].st_size)
        with self.assertRaisesRegex(ValueError, "变化"):
            check_path(boat)
        with (
            patch.object(sources, "_read", side_effect=AssertionError),
            self.assertRaisesRegex(ValueError, "变化"),
        ):
            read_asset(lamp)
        updated, unchanged = self.rows()
        self.assertEqual(boat, unchanged)
        self.assertNotEqual(boat.snapshot, unchanged.snapshot)
        self.assertNotIn("snapshot", repr(updated))
        self.assertEqual(updated.rating, 4)
        self.assertEqual(read_asset(updated), png())
        with self.assertRaisesRegex(ValueError, "变化"):
            read_asset(lamp)
        with self.assertRaises(ValueError):
            check_path(replace(updated, snapshot=()))

    def test_billfish_changed_while_reading_image(self):
        self.generation(v2=True)
        item = self.rows()[0]
        original = sources._read

        def interrupt(*args):
            data = original(*args)
            self.sql("UPDATE bf_file SET is_hide=1 WHERE id=10;")
            return data

        with (
            patch.object(sources, "_read", side_effect=interrupt),
            self.assertRaisesRegex(ValueError, "变化"),
        ):
            read_asset(item)

    def test_billfish_unsafe_ambiguous_or_missing(self):
        self.billfish()
        self.put("../外.png")
        self.put("灯.png")
        (self.root / "海/晨/灯.png").unlink()
        self.sql(r"""
            INSERT INTO bf_folder VALUES (4,'..',0),(5,'循环',5),(6,'.bf',0);
            INSERT INTO bf_file VALUES (12,'灯.png',2),(13,'外.png',4),(14,'灯.png',5),
                (15,'灯.png',99),(16,'../外.png',0),(17,'灯.png',6),
                (18,'..\外.png',0),(19,'C:\外.png',0),(20,'\\host\share\外.png',0),
                (21,'NUL.png',0),(22,'灯.png:流.png',0);
        """)
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.warnings)

    def test_hardlinks(self):
        self.billfish()
        os.link(self.root / "海/夜/灯.png", self.base / "外.png")
        self.assertEqual(len(self.rows()), 1)
        os.link(self.db, self.base / "外.db")
        with self.assertRaises(ValueError):
            self.rows()

    def test_billfish_unknown_schema(self):
        self.billfish()
        for sql in (
            "DROP TABLE bf_tag_v2;",
            "CREATE TABLE bf_tag_v2(id,name);",
            "DROP TABLE bf_tag_v2; CREATE VIEW bf_tag_v2 AS SELECT * FROM bf_file;",
        ):
            self.sql(sql)
            with self.assertRaises(ValueError):
                self.rows()

    def test_billfish_sidecar_before_and_during_query(self):
        self.billfish()
        item = self.rows()[0]
        for suffix in ("-wal", "-shm", "-journal"):
            path = self.db.with_name(self.db.name + suffix)
            path.touch()
            with (
                patch.object(sqlite3, "connect", side_effect=AssertionError),
                self.assertRaisesRegex(ValueError, "WAL"),
            ):
                self.rows()
            with (
                patch.object(sources, "_read", side_effect=AssertionError),
                self.assertRaisesRegex(ValueError, "WAL"),
            ):
                read_asset(item)
            path.unlink()
        original = sources._image_stat

        def interrupt(*args):
            self.db.with_name("billfish.db-wal").touch()
            return original(*args)

        with (
            patch.object(sources, "_image_stat", side_effect=interrupt),
            self.assertRaisesRegex(ValueError, "WAL"),
        ):
            next(iter(scan(self.source, self.warnings)))

    def test_billfish_database_changed_during_scan(self):
        self.billfish()
        original = sources._image_stat

        def touch(*args):
            old = self.db.stat()
            os.utime(self.db, ns=(old.st_atime_ns, old.st_mtime_ns + 2_000_000_000))
            return original(*args)

        with (
            patch.object(sources, "_image_stat", side_effect=touch),
            self.assertRaisesRegex(ValueError, "变化"),
        ):
            next(iter(scan(self.source, self.warnings)))
