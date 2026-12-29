import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "install.py"
SPEC = importlib.util.spec_from_file_location("installer", SCRIPT)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.source = self.base / "release"
        self.root = self.base / "工作 项目"
        self.root.mkdir()
        self.skill = self.source / "skills/personal-aesthetic-ai/SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"---\nname: personal-aesthetic-ai\n---\nfirst")
        self.dest = self.root / ".agents/skills/personal-aesthetic-ai/SKILL.md"
        self.private = self.root / ".personal-aesthetic-ai"
        self.record = self.private / "install.json"
        self.enterContext(patch.object(installer, "SOURCE", self.source))

    def call(self, *flags, client="codex", project=None, code=0):
        args = ["--project", str(project or self.root), "--client", client, *flags]
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            result = installer.main(args)
        self.assertEqual(result, code, out.getvalue())
        return out.getvalue()

    def state(self):
        return json.loads(self.record.read_bytes())

    def test_isolated_script_and_default_preview(self):
        script = shutil.copy(SCRIPT, self.source)
        args = [
            sys.executable,
            "-I",
            "-B",
            script,
            "--project",
            self.root,
            "--client",
            "shared",
        ]
        subprocess.run(args, check=True, capture_output=True, cwd=self.base)
        self.assertEqual(list(self.root.iterdir()), [])
        subprocess.run([*args, "--apply"], check=True, capture_output=True, cwd=self.base)
        self.assertEqual(self.dest.read_bytes(), self.skill.read_bytes())
        self.assertEqual(self.state()["opinions"], "unanswered")
        self.assertEqual((self.private / ".gitignore").read_bytes(), b"*\n")
        self.assertFalse((self.private / "runtime").exists())
        self.assertFalse((self.private / "config.json").exists())
        self.call("--status")

    def test_choice_update_and_uninstall(self):
        self.private.mkdir()
        config = self.private / "config.json"
        ignore = self.private / ".gitignore"
        config.write_bytes(b"local")
        ignore.write_bytes(b"*\n# local")
        self.call("--opinions", "enable", "--apply")
        self.skill.write_bytes(self.skill.read_bytes() + b" update")
        self.call("--apply", client="shared")
        self.assertEqual(self.state()["opinions"], "enable")
        self.assertEqual(self.dest.read_bytes(), self.skill.read_bytes())
        self.call("--opinions", "disable", "--apply")
        self.call("--uninstall")
        self.assertTrue(self.dest.exists())
        self.call("--uninstall", "--apply")
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.state()["opinions"], "disable")
        self.assertEqual(config.read_bytes(), b"local")
        self.assertEqual(ignore.read_bytes(), b"*\n# local")

    def test_repeat_and_adjacent_resources(self):
        self.call("--opinions", "enable", "--apply")
        note = self.dest.with_name("notes.md")
        note.write_bytes(b"manual")
        with patch.object(installer, "commit", side_effect=AssertionError("rewritten")):
            self.call("--apply")
            self.call("--apply", "--uninstall", client="claude")
        self.assertTrue(self.dest.exists())
        self.call("--apply", "--uninstall")
        self.call("--apply", "--uninstall")
        self.assertEqual(note.read_bytes(), b"manual")
        self.assertEqual(self.state()["opinions"], "enable")
        self.call("--apply", code=1)
        self.assertFalse(self.dest.exists())

    def test_existing_ignore_does_not_exclude_state(self):
        self.private.mkdir()
        ignore = self.private / ".gitignore"
        ignore.write_bytes(b"*.db\n")
        self.call("--apply", code=1)
        self.assertEqual(ignore.read_bytes(), b"*.db\n")
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.record.exists())

    def test_unmanaged_and_modified(self):
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(self.skill.read_bytes())
        self.call("--apply", code=1)
        self.call("--uninstall", "--apply")
        self.assertTrue(self.dest.exists())
        self.dest.unlink()
        self.call("--apply")
        original = self.record.read_bytes()
        self.dest.write_bytes(b"mine")
        self.call("--status", code=1)
        self.call("--apply", code=1)
        self.call("--uninstall", "--apply", code=1)
        self.assertEqual(self.record.read_bytes(), original)
        self.assertEqual(self.dest.read_bytes(), b"mine")

    def test_client_scope_and_selection(self):
        extra = self.source / "skills/example/SKILL.md"
        extra.parent.mkdir()
        extra.write_bytes(b"---\nname: example\n---\n")
        self.call("--apply", client="claude")
        self.call("--apply", client="opencode", code=1)
        self.call("--skill", "example", "--apply", client="opencode")
        self.assertTrue((self.root / ".opencode/skills/example/SKILL.md").exists())
        self.call("--uninstall", "--apply", client="claude")
        self.call(
            "--skill",
            "example",
            "--skill",
            "personal-aesthetic-ai",
            "--apply",
            client="opencode",
        )
        self.assertEqual(len(self.state()["files"]), 2)

    def test_invalid_roots_and_ids(self):
        for skill in ("../other", "a/b", "a\\b", "CON", ".", "Z:other"):
            self.call("--skill", skill, "--apply", code=1)
        self.call("--apply", project=self.base / "missing", code=1)
        self.call("--apply", project=self.source, code=1)
        self.call("--apply", project=self.skill.parent, code=1)
        self.call("--apply", project=self.skill, code=1)
        with patch.object(Path, "home", return_value=self.root):
            self.call("--apply", code=1)
        self.assertFalse(list(self.root.iterdir()))
        for name in ("album.library", "billfish"):
            folder = self.base / name
            nested = folder / "sub"
            nested.mkdir(parents=True)
            if name == "billfish":
                (folder / ".bf").mkdir()
            self.call("--apply", project=nested, code=1)
            self.assertFalse(list(nested.iterdir()))
        (self.dest.parent / ".git").mkdir(parents=True)
        self.call("--apply", code=1)
        self.assertFalse(self.private.exists())

    def test_invalid_and_moved_state(self):
        self.call("--apply")
        other = self.base / "copy"
        shutil.copytree(self.root, other)
        self.call("--uninstall", "--apply", project=other, code=1)
        data = self.state()
        data["files"]["../../outside"] = "0" * 64
        self.record.write_text(json.dumps(data), encoding="utf-8")
        self.call("--uninstall", "--apply", code=1)
        self.record.write_bytes(b"{")
        self.call("--apply", code=1)
        self.assertTrue(self.dest.exists())

    def test_hardlinks(self):
        self.call("--apply")
        os.link(self.dest, self.base / "copy")
        self.call("--uninstall", "--apply", code=1)
        self.assertTrue(self.dest.exists())
        (self.base / "copy").unlink()
        os.link(self.record, self.base / "record")
        self.call("--apply", "--opinions", "enable", code=1)
        self.assertEqual(self.state()["opinions"], "unanswered")
        (self.base / "record").unlink()
        os.link(self.skill, self.base / "source")
        self.call("--apply", code=1)

    def test_linked_parent(self):
        try:
            (self.root / ".agents").symlink_to(self.source, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.call("--apply", code=1)
        self.assertFalse(self.private.exists())

    @unittest.skipUnless(os.name == "nt", "NTFS junctions")
    def test_windows_junction(self):
        import _winapi

        other = self.base / "external"
        other.mkdir()
        _winapi.CreateJunction(str(other), str(self.private))
        try:
            self.call("--apply", code=1)
            self.assertFalse(self.dest.exists())
            self.assertFalse(list(other.iterdir()))
        finally:
            self.private.rmdir()

    def test_swapped_directory_on_uninstall(self):
        self.call("--apply")
        actual = self.base / "detached"
        self.dest.parent.rename(actual)
        try:
            self.dest.parent.symlink_to(actual, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.call("--uninstall", "--apply", code=1)
        self.assertEqual((actual / "SKILL.md").read_bytes(), self.skill.read_bytes())

    def test_rollback_and_retry(self):
        self.call("--apply")
        before = self.dest.read_bytes()
        record = self.record.read_bytes()
        self.skill.write_bytes(before + b" new")
        real_replace = os.replace

        def fail(src, dest):
            if dest == self.record:
                raise PermissionError("simulated failure")
            real_replace(src, dest)

        with patch.object(os, "replace", fail):
            self.call("--apply", code=1)
        self.assertEqual(self.dest.read_bytes(), before)
        self.assertEqual(self.record.read_bytes(), record)
        self.call("--apply")
        self.assertEqual(self.dest.read_bytes(), self.skill.read_bytes())

    def test_interrupted_uninstall_and_retry(self):
        self.call("--apply", "--opinions", "enable")
        record = self.record.read_bytes()
        real_replace = os.replace
        interrupted = False

        def interrupt(src, dest):
            nonlocal interrupted
            real_replace(src, dest)
            if dest == self.record and not interrupted:
                interrupted = True
                raise KeyboardInterrupt

        with patch.object(os, "replace", interrupt):
            self.call("--uninstall", "--apply", code=130)
        self.assertEqual(self.record.read_bytes(), record)
        self.assertEqual(self.dest.read_bytes(), self.skill.read_bytes())
        self.call("--uninstall", "--apply")
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.state()["opinions"], "enable")

    def test_race_and_interrupted_first_install(self):
        real_replace = installer.replace

        def race(path, before, after):
            if path == self.dest:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"manual")
            real_replace(path, before, after)

        with patch.object(installer, "replace", race):
            self.call("--apply", code=1)
        self.assertEqual(self.dest.read_bytes(), b"manual")
        self.assertFalse(self.record.exists())
        self.dest.unlink()

        def interrupt(path, before, after):
            if path == self.record:
                raise KeyboardInterrupt
            real_replace(path, before, after)

        with patch.object(installer, "replace", interrupt):
            self.call("--apply", code=130)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.record.exists())
        self.call("--apply")

    def runtime_package(self):
        module = self.source / "personal_aesthetic_ai/__init__.py"
        module.parent.mkdir()
        module.write_bytes(b"")
        methods = module.parent / "knowledge_data/__init__.py"
        methods.parent.mkdir()
        methods.write_bytes(b"METHODS = []")
        runner = self.source / "run.py"
        runner.write_bytes(b"raise AssertionError")
        licenses = [self.source / name for name in ("LICENSE", "NOTICE.md")]
        for path in licenses:
            path.write_text("Test-only license", encoding="utf-8")
        files = {
            p.relative_to(self.source).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (runner, module, methods, self.skill, *licenses)
        }
        manifest = self.source / "RELEASE_MANIFEST.json"
        manifest.write_text(json.dumps({"version": "0.1.0", "files": files}), encoding="utf-8")
        return module, methods, runner, licenses, files, manifest

    def test_disconnect_all_managed_clients_before_removing_runtime(self):
        self.runtime_package()
        self.call("--tools", "--apply")
        entry = self.private / "runtime/run.py"
        managed = self.root / ".mcp.json"
        managed.write_bytes(b'{"mcpServers":{}}')
        other = self.root / ".codex/config.toml"
        other.parent.mkdir()
        other.write_bytes(b"owner = true\n")
        receipts = []
        for client, target in (("claude", ".mcp.json"), ("opencode", ".opencode/opencode.jsonc")):
            receipt = self.private / f"mcp-{client}.json"
            receipt.write_text(
                json.dumps(
                    {
                        "project": str(self.root),
                        "target": target,
                        "sha256": hashlib.sha256(managed.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            receipts.append(receipt)
        before = self.record.read_bytes(), self.dest.read_bytes(), entry.read_bytes()
        for flags in ([], ["--apply"]):
            output = self.call("--tools", "--uninstall", *flags, code=1)
            self.assertIn("断开", output)
            self.assertIn("claude", output)
            self.assertIn("opencode", output)
            after = self.record.read_bytes(), self.dest.read_bytes(), entry.read_bytes()
            self.assertEqual(after, before)
            self.assertTrue(all(p.is_file() for p in receipts))
            self.assertEqual(managed.read_bytes(), b'{"mcpServers":{}}')
        managed.unlink()
        receipts[0].unlink()
        self.call("--tools", "--uninstall", "--apply", code=1)
        self.call("--uninstall", "--apply")
        self.assertFalse(self.dest.exists())
        self.assertTrue(entry.exists())
        receipts[1].unlink()
        self.call("--tools", "--uninstall", "--apply")
        self.assertFalse(entry.exists())
        self.assertEqual(other.read_bytes(), b"owner = true\n")

    def test_busy_connection_blocks_runtime_uninstall(self):
        self.runtime_package()
        self.call("--tools", "--apply")
        lock = self.private / "mcp.lock"
        lock.mkdir()
        self.call("--tools", "--uninstall", "--apply", code=1)
        self.assertTrue(lock.is_dir())
        self.assertTrue((self.private / "runtime/run.py").is_file())
        self.assertTrue(self.dest.is_file())

    def test_runtime_manifest(self):
        self.call("--tools", "--apply", code=1)
        module, methods, runner, licenses, files, manifest = self.runtime_package()
        module.write_bytes(b"changed")
        self.call("--tools", "--apply", code=1)
        self.assertFalse(self.private.exists())
        module.write_bytes(b"")
        installed = self.private / "runtime/run.py"
        installed.parent.mkdir(parents=True)
        installed.write_bytes(b"manual")
        self.call("--tools", "--apply", code=1)
        self.assertFalse(self.dest.exists())
        self.assertEqual(installed.read_bytes(), b"manual")
        installed.unlink()
        extra = installed.with_name("json.py")
        extra.write_bytes(b"manual")
        self.call("--tools", "--apply", code=1)
        self.assertFalse(installed.exists())
        self.assertEqual(extra.read_bytes(), b"manual")
        extra.unlink()
        self.call("--tools", "--apply")
        self.assertEqual(
            (installed.parent / methods.relative_to(self.source)).read_bytes(),
            methods.read_bytes(),
        )
        self.assertEqual(installed.read_bytes(), runner.read_bytes())
        for path in licenses:
            self.assertEqual((installed.parent / path.name).read_bytes(), path.read_bytes())
        self.call("--tools", "--uninstall", "--apply", client="claude", code=1)
        self.assertTrue(installed.exists())
        installed.write_bytes(b"modified")
        self.call("--tools", "--uninstall", "--apply", code=1)
        self.assertTrue(self.dest.exists())
        self.assertEqual(installed.read_bytes(), b"modified")
        installed.write_bytes(runner.read_bytes())
        self.call("--uninstall", "--apply")
        self.assertTrue(installed.exists())
        self.call("--tools", "--uninstall", "--apply")
        self.assertFalse(installed.exists())
        files["personal_aesthetic_ai/../other.py"] = files["run.py"]
        manifest.write_text(json.dumps({"files": files}), encoding="utf-8")
        self.call("--tools", "--apply", code=1)
