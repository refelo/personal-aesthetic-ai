import json
import os
import shutil
import tempfile
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from personal_aesthetic_ai import notes
from personal_aesthetic_ai.catalog import Catalog, identify, locator
from personal_aesthetic_ai.models import Asset, Source
from personal_aesthetic_ai.project import Project
from personal_aesthetic_ai.search import Search


def pixel(gray):
    """Two valid, same-sized grayscale PNGs can have different content."""

    def chunk(kind, data):
        crc = zlib.crc32(kind + data)
        return len(data).to_bytes(4, "big") + kind + data + crc.to_bytes(4, "big")

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + bytes([8, 0, 0, 0, 0]))
        + chunk(b"IDAT", zlib.compress(bytes([0, gray])))
        + chunk(b"IEND", b"")
    )


def directory_link(test, link, target):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        test.addCleanup(link.rmdir)
    else:
        link.symlink_to(target, target_is_directory=True)
        test.addCleanup(link.unlink)


class SidecarTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name).resolve() / "state"
        self.key = "A:-._" * 36

    def test_incremental_and_correction(self):
        self.assertEqual(notes.load_note(self.state, self.key), {})
        self.assertFalse(self.state.exists())
        quote = " 窗边那一小块亮色。\r\n"
        user = notes.save_note(self.state, self.key, text=quote, author="user")
        draft = notes.save_note(self.state, self.key, text="窗", expected=user["revision"])
        for rev in (None, user["revision"], "fake"):
            with self.assertRaises(ValueError):
                notes.save_note(self.state, self.key, text="门", expected=rev)
        final = notes.save_note(self.state, self.key, text="门", expected=draft["revision"])
        self.assertEqual(notes.load_note(self.state, self.key), final)
        self.assertEqual((final["user"], final["agent"]), (quote, "门"))
        self.assertEqual(notes.load_note(self.state, self.key.lower()), {})
        self.assertEqual(len(list((self.state / "notes").iterdir())), 1)

    def test_conflicting_writers(self):
        initial = notes.save_note(self.state, self.key, text="first")

        def update(i):
            try:
                return notes.save_note(
                    self.state, self.key, text=str(i), expected=initial["revision"]
                )
            except ValueError:
                return None

        with ThreadPoolExecutor(4) as pool:
            winners = list(filter(None, pool.map(update, range(8))))
        self.assertEqual(winners, [notes.load_note(self.state, self.key)])

    def test_bad_inputs_and_tampering(self):
        for key in ("../x", "a\\b", "a" * 181, "", "b\n"):
            with self.assertRaises(ValueError):
                notes.save_note(self.state, key, text="x")
        for kw in ({"text": " "}, {"text": "x", "author": "admin"}):
            with self.assertRaises(ValueError):
                notes.save_note(self.state, self.key, **kw)
        notes.save_note(self.state, self.key, text="x")
        file = next((self.state / "notes").glob("*.json"))
        file.write_bytes(b'{"user": "y"}')
        with self.assertRaises(ValueError):
            notes.save_note(self.state, self.key, text="x")
        self.assertEqual(file.read_bytes(), b'{"user": "y"}')

    def test_manual_edits_with_old_revision_are_preserved(self):
        old = notes.save_note(self.state, self.key, text="原话", author="user")
        file = next((self.state / "notes").glob("*.json"))
        raw = file.read_bytes()
        for edited in (
            raw.replace("原话".encode(), "改过".encode()),
            b'{"user": "hand edited",' + raw[1:],
            raw + b"\n",
        ):
            with self.subTest(edited=edited):
                file.write_bytes(edited)
                with self.assertRaises(ValueError):
                    notes.save_note(self.state, self.key, text="new", expected=old["revision"])
                self.assertEqual(file.read_bytes(), edited)

    def test_edit_during_save_does_not_get_replaced(self):
        old = notes.save_note(self.state, self.key, text="first")
        file = next((self.state / "notes").glob("*.json"))
        edited = file.read_bytes().replace(b"first", b"other")
        with (
            patch.object(notes.os, "fsync", side_effect=lambda fd: file.write_bytes(edited)),
            self.assertRaises(ValueError),
        ):
            notes.save_note(self.state, self.key, text="new", expected=old["revision"])
        self.assertEqual(file.read_bytes(), edited)
        self.assertEqual(list(file.parent.iterdir()), [file])

    def test_creation_never_clobbers_a_file_that_just_appeared(self):
        def race(operation):
            def publish(src, dest):
                Path(dest).write_bytes(b"written by someone else")
                return operation(src, dest)

            return publish

        with (
            patch.object(os, "replace", race(os.replace)),
            patch.object(os, "rename", race(os.rename)),
            patch.object(os, "link", race(os.link)),
            self.assertRaises((OSError, ValueError)),
        ):
            notes.save_note(self.state, self.key, text="new")
        (file,) = (self.state / "notes").iterdir()
        self.assertEqual(file.read_bytes(), b"written by someone else")

    def test_failed_replace_keeps_old_note_and_releases_lock(self):
        old = notes.save_note(self.state, self.key, text="first")
        with patch.object(os, "replace", side_effect=PermissionError()), self.assertRaises(OSError):
            notes.save_note(self.state, self.key, text="second", expected=old["revision"])
        self.assertEqual(notes.load_note(self.state, self.key), old)
        self.assertEqual(len(list((self.state / "notes").iterdir())), 1)
        second = notes.save_note(self.state, self.key, text="second", expected=old["revision"])
        third = notes.save_note(self.state, self.key, text="first", expected=second["revision"])
        self.assertNotEqual(old["revision"], third["revision"])

    def test_network_and_traversal_rejected_before_access(self):
        with patch.object(Path, "lstat", side_effect=AssertionError):
            for state in (
                Path("//example.invalid/share/state"),
                self.state / ".." / "other",
                self.state / "test.library",
                self.state / ".bf",
            ):
                with self.assertRaises(ValueError):
                    notes.load_note(state, self.key)

    def test_hardlink(self):
        original = notes.save_note(self.state, self.key, text="x")
        file = next((self.state / "notes").glob("*.json"))
        os.link(file, self.state / "other")
        with self.assertRaises(ValueError):
            notes.save_note(self.state, self.key, text="new", expected=original["revision"])

    def test_directory_link(self):
        self.state.mkdir()
        outside = self.state.parent / "outside"
        outside.mkdir()
        directory_link(self, self.state / "notes", outside)
        with self.assertRaises(ValueError):
            notes.save_note(self.state, self.key, text="x")
        self.assertEqual(list(outside.iterdir()), [])

    def test_catalog_reads_each_note_once_and_checks_the_name_and_bytes(self):
        root = self.state.parent
        library = root / "library"
        library.mkdir()
        (library / "a.png").write_bytes(pixel(30))
        project = Project(root)
        project.add("refs", "folder", library)
        ref = Catalog(project).pending()["results"][0]["asset_id"]
        saved = notes.save_note(project.state, ref, text="窗边")
        path = next((project.state / "notes").glob("*.json"))
        raw = path.read_bytes()
        opened = []

        def count(open_file):
            def track(name, *args, **kwargs):
                if name == path or name == str(path):
                    opened.append(name)
                return open_file(name, *args, **kwargs)

            return track

        with (
            patch.object(Path, "open", count(Path.open)),
            patch.object(os, "open", count(os.open)),
        ):
            self.assertFalse(Catalog(project).pending()["results"])
        self.assertEqual(len(opened), 1)
        wrong = path.with_name("0" * 64 + ".json")
        path.rename(wrong)
        self.assertEqual(Catalog(project).pending()["results"][0]["asset_id"], ref)
        wrong.rename(path)
        for damaged in (raw + b"\n", raw.replace("窗边".encode(), "门边".encode())):
            path.write_bytes(damaged)
            pending = Catalog(project).pending()
            self.assertEqual(pending["results"][0]["asset_id"], ref)
            self.assertTrue(pending["warnings"])
            self.assertEqual(path.read_bytes(), damaged)
        path.write_bytes(raw)
        self.assertEqual(notes.load_note(project.state, ref), saved)
        os.link(path, root / "other.json")
        self.assertTrue(Catalog(project).pending()["results"])

    def test_catalog_rejects_linked_note_folder_before_reading(self):
        root = self.state.parent
        project = Project(root)
        state = project.ensure_state()
        outside = root / "elsewhere"
        outside.mkdir()
        directory_link(self, state / "notes", outside)
        with patch.object(notes, "_read_file", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                Catalog(project).pending()

    def test_search_rechecks_bytes_even_if_size_and_time_match(self):
        root = self.state.parent
        library = root / "library"
        library.mkdir()
        path = library / "lamp.png"
        path.write_bytes(pixel(120))
        project = Project(root)
        project.add("refs", "folder", library)
        ref = Catalog(project).pending()["results"][0]["asset_id"]
        notes.save_note(project.state, ref, text="窗边")
        search = Search(Catalog(project))
        self.assertEqual(search.query("窗边")["results"][0]["asset_id"], ref)
        before = path.stat()
        path.write_bytes(pixel(200))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(path.stat().st_size, before.st_size)
        self.assertFalse(search.query("窗边")["results"])
        current = search.query("lamp -窗边")["results"][0]["asset_id"]
        self.assertNotEqual(current, ref)


class EagleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve() / "合成.library"
        image = root / "images" / "I01.info" / "窗.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(pixel(120))
        self.asset = Asset(
            Source("demo", "eagle", root),
            "I01",
            image,
            "窗",
            note="  原话\r\n【AI 观察 · Personal Aesthetic AI】\n旧文\n人工补充  ",
        )
        self.lib = str(root)
        self.lib_id = "L1"
        self.item = {
            "id": "I01",
            "name": "窗",
            "ext": "png",
            "size": image.stat().st_size,
            "annotation": self.asset.note,
            "tags": ["t"],
            "star": 3,
        }
        self.metadata = image.with_name("metadata.json")
        self.metadata.write_bytes(json.dumps(self.item).encode())
        self.calls = []
        self.status = 200
        self.failure = None
        self.after_first_get = None
        transport = patch.object(notes.http.client, "HTTPConnection", return_value=self)
        self.http = transport.start()
        self.addCleanup(transport.stop)
        self.args = (
            self.asset,
            identify(locator(self.asset), image.read_bytes()),
            "可见：窗边亮斑。",
        )
        self.plan = notes.eagle_preview(*self.args)
        self.token = self.plan["confirmation"]
        self.http.assert_not_called()

    def request(self, method, url, body, headers):
        self.calls.append((method, url, body))
        if url == "/api/library/info":
            self.data = {"library": {"path": self.lib, "id": self.lib_id}}
        elif url == "/api/item/info?id=I01":
            if self.failure == "readback_timeout" and self.writes():
                raise TimeoutError()
            self.data = self.item.copy()
            if self.after_first_get is not None:
                hook, self.after_first_get = self.after_first_get, None
                hook()
        else:
            self.assertEqual((method, url), ("POST", "/api/item/update"))
            self.assertEqual(json.loads(body), {"id": "I01", "annotation": self.plan["annotation"]})
            if self.failure == "timeout":
                raise TimeoutError()
            if self.failure != "ignore":
                self.item.update(json.loads(body))
            self.data = {}
            if self.failure == "lost_ack":
                raise TimeoutError()
            if self.failure == "bad_ack":
                self.data = {"id": "wrong"}
            if self.failure == "deleted_ack":
                self.data = {"isDeleted": True}
            if self.failure == "cancel":
                raise KeyboardInterrupt()
            if self.failure == "switch":
                self.lib += ".other"
            if self.failure == "wrong_item":
                self.item["id"] = "wrong"
            if self.failure == "tags_changed":
                self.item["tags"] = []
            if self.failure == "manual":
                self.item["annotation"] = "人工修正"
            if self.failure == "redirect":
                self.status = 307
        if method == "GET":
            self.assertIsNone(body)

    def getresponse(self):
        return self

    def read(self, limit):
        if self.failure == "oversized":
            return b" " * limit
        if self.failure == "error":
            return b'{"status":"error"}'
        if self.failure == "deep" and self.writes():
            return b"[" * 2000 + b"]" * 2000
        if self.failure == "duplicate":
            return (
                b'{"status":"error","status":"success","data":'
                + json.dumps(self.data).encode()
                + b"}"
            )
        return json.dumps({"status": "success", "data": self.data}).encode()

    def close(self):
        pass

    def writes(self):
        return sum(m == "POST" for m, _, _ in self.calls)

    def catalog_entries(self):
        """I02 has different pixels; I03 is a distinct entry with I01's exact PNG."""
        root = self.asset.source.root
        for key, gray in (("I02", 200), ("I03", 120)):
            folder = root / "images" / f"{key}.info"
            folder.mkdir()
            (folder / self.asset.path.name).write_bytes(pixel(gray))
            (folder / "metadata.json").write_bytes(json.dumps({**self.item, "id": key}).encode())
        workspace = root.parent / "project"
        workspace.mkdir()
        entries = {}
        with patch.object(Path, "home", return_value=root.parent):
            project = Project(workspace)
            project.add("demo", "eagle", root)
            catalog = Catalog(project)
            for row in catalog.pending()["results"]:
                asset_id = row["asset_id"]
                asset, _ = catalog.resolve(asset_id)
                entries[asset.key] = (asset, asset_id)
        self.assertEqual(set(entries), {"I01", "I02", "I03"})
        return entries

    def test_catalog_id_swaps_rejected_by_preview_and_apply(self):
        entries = self.catalog_entries()
        text = self.args[-1]
        for key, (asset, asset_id) in entries.items():
            plan = notes.eagle_preview(asset, asset_id, text)
            self.assertEqual((plan["asset_id"], plan["eagle_id"]), (asset_id, key))
            for other, (_, wrong_id) in entries.items():
                if other == key:
                    continue
                with (
                    self.subTest(key=key, swapped=other, action="preview"),
                    self.assertRaisesRegex(ValueError, "素材 ID"),
                ):
                    notes.eagle_preview(asset, wrong_id, text)
                with (
                    self.subTest(key=key, swapped=other, action="apply"),
                    self.assertRaisesRegex(ValueError, "素材 ID"),
                ):
                    notes.eagle_apply(asset, wrong_id, text, plan["confirmation"])
        self.http.assert_not_called()

    def test_preview_requires_the_full_current_catalog_id(self):
        asset, asset_id, text = self.args
        for short in (asset.key, locator(asset), asset_id[:-1], asset_id.split(":")[-1]):
            with self.subTest(short=short), self.assertRaisesRegex(ValueError, "素材 ID"):
                notes.eagle_preview(asset, short, text)
        self.change_picture()
        with self.assertRaisesRegex(ValueError, "素材 ID"):
            notes.eagle_preview(asset, asset_id, text)
        self.http.assert_not_called()

    def test_append_and_read_back(self):
        before = self.metadata.read_bytes()
        self.lib = self.asset.source.root.as_posix() + "/"
        result = notes.eagle_apply(*self.args, self.token)
        self.assertTrue(result["applied"])
        self.assertFalse(result["already_applied"])
        self.assertEqual(self.metadata.read_bytes(), before)
        self.assertTrue(self.item["annotation"].startswith(self.asset.note + "\n\n"))
        self.assertTrue(self.item["annotation"].endswith(self.args[-1]))
        self.assertEqual(self.item["tags"], ["t"])
        self.assertEqual(self.item["star"], 3)
        self.assertTrue(notes.eagle_apply(*self.args, self.token)["already_applied"])
        self.assertEqual(self.writes(), 1)
        for call in self.http.call_args_list:
            self.assertEqual(call.args, ("127.0.0.1", 41595))

    def test_unchanged_note_end_is_a_noop_after_disk_sync(self):
        self.item["annotation"] = self.plan["annotation"]
        self.metadata.write_bytes(json.dumps(self.item).encode())
        refreshed = replace(self.asset, note=self.item["annotation"])
        args = refreshed, *self.args[1:]
        preview = notes.eagle_preview(*args)
        self.assertEqual(preview["before"], preview["annotation"])
        result = notes.eagle_apply(*args, preview["confirmation"])
        self.assertTrue(result["already_applied"])
        self.assertEqual(self.writes(), 0)

    def test_empty_local_annotation_still_requires_explicit_api_value(self):
        del self.item["annotation"]
        self.metadata.write_bytes(json.dumps(self.item).encode())
        args = replace(self.asset, note=""), *self.args[1:]
        self.plan = notes.eagle_preview(*args)
        with self.assertRaises(ValueError):
            notes.eagle_apply(*args, self.plan["confirmation"])
        self.assertEqual(self.writes(), 0)
        self.item["annotation"] = ""
        notes.eagle_apply(*args, self.plan["confirmation"])
        self.assertEqual(self.writes(), 1)

    def test_apply_rejects_overlap_instead_of_queueing_a_second_write(self):
        def attempt():
            with self.assertRaisesRegex(ValueError, "正在写回"):
                notes.eagle_apply(*self.args, self.token)

        self.after_first_get = attempt
        notes.eagle_apply(*self.args, self.token)
        self.assertEqual(self.writes(), 1)

    def test_binding(self):
        for args in (
            (*self.args, "yes"),
            (*self.args, self.token[:-1]),
            (*self.args, None),
            (self.asset, self.args[1], "other", self.token),
            (replace(self.asset, note="changed"), *self.args[1:], self.token),
            (replace(self.asset, key="OTHER"), *self.args[1:], self.token),
            (
                replace(self.asset, source=replace(self.asset.source, name="other")),
                *self.args[1:],
                self.token,
            ),
        ):
            with self.assertRaises(ValueError):
                notes.eagle_apply(*args)
        source = replace(self.asset.source, kind="billfish")
        with self.assertRaises(ValueError):
            notes.eagle_preview(replace(self.asset, source=source), *self.args[1:])
        self.http.assert_not_called()

    def test_material_must_be_a_real_local_eagle_entry(self):
        for asset in (
            replace(self.asset, path=self.asset.source.root / "窗.png"),
            replace(self.asset, path=self.asset.path.parent / ".." / "窗.png"),
            replace(self.asset, title="不是原图"),
            replace(self.asset, source=replace(self.asset.source, root=Path("relative"))),
        ):
            with self.assertRaises((ValueError, OSError)):
                notes.eagle_preview(asset, *self.args[1:])
        self.http.assert_not_called()

    def test_replaced_library_same_location_and_contents(self):
        root = self.asset.source.root
        backup = root.with_name("backup")
        root.rename(backup)
        shutil.copytree(backup, root)
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.http.assert_not_called()

    def test_redirected_library(self):
        root = self.asset.source.root
        backup = root.with_name("backup")
        root.rename(backup)
        directory_link(self, root, backup)
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.http.assert_not_called()

    def change_picture(self):
        path = self.asset.path
        before = path.stat()
        path.write_bytes(pixel(200))
        self.assertEqual(path.stat().st_size, before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    def test_swapped_picture_same_id_size_and_time(self):
        self.change_picture()
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.http.assert_not_called()

    def test_local_metadata_changed_while_api_still_has_old_note(self):
        for change in ({"annotation": "手改"}, {"id": "wrong"}, {"deleted": True}):
            self.metadata.write_bytes(json.dumps({**self.item, **change}).encode())
            with self.assertRaises(ValueError):
                notes.eagle_apply(*self.args, self.token)
        self.assertEqual(self.writes(), 0)

    def test_changes_during_preflight(self):
        for target, hook in (
            ("library", lambda: setattr(self, "lib", self.lib + ".other")),
            ("library_id", lambda: setattr(self, "lib_id", "L2")),
            ("manual", lambda: self.item.update(annotation="人工加了一行")),
            ("picture", self.change_picture),
        ):
            with self.subTest(target=target):
                self.lib, self.lib_id = str(self.asset.source.root), "L1"
                self.item["annotation"] = self.asset.note
                self.after_first_get = hook
                with self.assertRaises(ValueError):
                    notes.eagle_apply(*self.args, self.token)
                self.assertEqual(self.writes(), 0)

    def test_local_hand_edit_during_final_item_check(self):
        def hand_edit():
            data = {**self.item, "annotation": "人工更新，接口尚未同步"}
            self.metadata.write_bytes(json.dumps(data).encode())

        self.after_first_get = lambda: setattr(self, "after_first_get", hand_edit)
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.assertEqual(self.writes(), 0)

    def test_same_size_image_change_during_final_item_check_never_posts(self):
        self.after_first_get = lambda: setattr(self, "after_first_get", self.change_picture)
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.assertEqual(self.writes(), 0)

    def test_wrong_library_paths(self):
        for wrong in (
            None,
            "",
            "relative",
            "//example.invalid/share",
            self.lib + "/child/..",
            self.lib + "\0",
            self.lib + ".other",
        ):
            self.lib = wrong
            with self.assertRaises(ValueError):
                notes.eagle_apply(*self.args, self.token)
        self.assertEqual(self.writes(), 0)

    def test_failed_or_unreliable_preflight_never_writes_or_retries(self):
        for error in ("duplicate", "oversized", "error", "short"):
            with self.subTest(error=error):
                self.calls.clear()
                self.failure = error
                self.length = 9999 if error == "short" else None
                with self.assertRaises(ValueError) as failure:
                    notes.eagle_apply(*self.args, self.token)
                self.assertNotIsInstance(failure.exception, notes.EagleWriteUnconfirmed)
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.writes(), 0)

    def test_conflicts(self):
        old = self.item.copy()
        for change in (
            {"id": "wrong"},
            {"annotation": "new"},
            {"annotation": None},
            {"isDeleted": True},
            {"deleted": True},
            {"name": "另一个"},
            {"ext": "jpg"},
            {"size": 100},
        ):
            self.item = {**old, **change}
            with self.assertRaises(ValueError):
                notes.eagle_apply(*self.args, self.token)
        self.item = old
        self.lib += ".other"
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.assertEqual(self.writes(), 0)

    def test_no_redirect(self):
        self.status = 307
        with self.assertRaises(ValueError):
            notes.eagle_apply(*self.args, self.token)
        self.assertEqual(len(self.calls), 1)

    def test_uncertain_result(self):
        old = self.item.copy()
        for failure in (
            "timeout",
            "ignore",
            "lost_ack",
            "bad_ack",
            "deleted_ack",
            "switch",
            "wrong_item",
            "tags_changed",
            "manual",
            "redirect",
            "deep",
            "cancel",
            "readback_timeout",
        ):
            with self.subTest(failure=failure):
                self.calls.clear()
                self.lib, self.item, self.status = str(self.asset.source.root), old.copy(), 200
                self.failure = failure
                with self.assertRaisesRegex(notes.EagleWriteUnconfirmed, "勿自动重试"):
                    notes.eagle_apply(*self.args, self.token)
                self.assertEqual(self.writes(), 1)
                if failure == "lost_ack":
                    self.assertEqual(self.item["annotation"], self.plan["annotation"])
                if failure == "manual":
                    self.assertEqual(self.item["annotation"], "人工修正")
