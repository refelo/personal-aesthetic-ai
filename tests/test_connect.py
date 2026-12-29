"""Project-only connection lifecycle, using synthetic client files."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from personal_aesthetic_ai import connect
from personal_aesthetic_ai.project import Project


class ConnectTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(tmp).resolve()
        root = self.base / "示例 project"
        root.mkdir()
        self.project = Project(root)
        self.enterContext(patch("importlib.util.find_spec", return_value=object()))

    def create(self, client):
        result = connect.configure(self.project, client, apply=True)
        self.assertTrue(result["applied"])
        return Path(result["target"]), self.project.state / f"mcp-{client}.json"

    def test_commands_bind_to_the_explicit_project_without_setting_cwd(self):
        for client in ("opencode", "codex", "claude"):
            with self.subTest(client=client):
                path, receipt = self.create(client)
                content = path.read_text(encoding="utf-8")
                if client == "opencode":
                    entry = json.loads(content)["mcp"]["servers"][connect.NAME]
                    args = entry["command"][1:]
                elif client == "codex":
                    entry = tomllib.loads(content)["mcp_servers"][connect.NAME]
                    args = entry["args"]
                else:
                    entry = json.loads(content)["mcpServers"][connect.NAME]
                    args = entry["args"]
                self.assertNotIn("cwd", entry)
                expected = ["--project", str(self.project.root), "serve", "--bound"]
                self.assertEqual(args[-4:], expected)
                saved = json.loads(receipt.read_bytes())
                self.assertEqual(saved["project"], str(self.project.root))
                again = connect.configure(self.project, client, apply=True)
                self.assertEqual(again["action"], "unchanged")

    def test_copy_does_not_own_config_or_receipt(self):
        path, receipt = self.create("claude")
        other = self.base / "copy"
        other.mkdir()
        copy = Project(other)
        target = other / path.name
        shutil.copyfile(path, target)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("unmanaged config")):
            create = connect.configure(copy, "claude", apply=True)
            self.assertEqual(create["action"], "manual_merge")
            remove = connect.configure(copy, "claude", remove=True, apply=True)
            self.assertEqual(remove["action"], "unmanaged")
        self.assertFalse(copy.state.exists())
        copied = copy.ensure_state() / receipt.name
        shutil.copyfile(receipt, copied)
        with self.assertRaises(ValueError):
            connect.configure(copy, "claude", remove=True, apply=True)
        self.assertEqual(target.read_bytes(), path.read_bytes())
        self.assertEqual(copied.read_bytes(), receipt.read_bytes())

    def test_old_unbound_entry_requires_explicit_disconnect(self):
        path, receipt = self.create("claude")
        doc = json.loads(path.read_bytes())
        doc["mcpServers"][connect.NAME]["args"].remove("--bound")
        old = json.dumps(doc).encode()
        path.write_bytes(old)
        record = json.loads(receipt.read_bytes())
        record["sha256"] = hashlib.sha256(old).hexdigest()
        receipt.write_bytes(json.dumps(record).encode())
        with self.assertRaises(ValueError):
            connect.configure(self.project, "claude", apply=True)
        self.assertEqual(path.read_bytes(), old)
        connect.configure(self.project, "claude", remove=True, apply=True)
        self.assertFalse(path.exists() or receipt.exists())
        self.create("claude")

    def test_missing_config_only_cleans_its_receipt_after_apply(self):
        path, receipt = self.create("codex")
        other, other_receipt = self.create("claude")
        before = other.read_bytes(), other_receipt.read_bytes()
        path.unlink()
        path.parent.rmdir()
        with self.assertRaisesRegex(ValueError, "--remove"):
            connect.configure(self.project, "codex", apply=True)
        preview = connect.configure(self.project, "codex", remove=True)
        self.assertEqual(preview["action"], "cleanup_receipt")
        self.assertFalse(preview["applied"])
        self.assertTrue(receipt.exists())
        result = connect.configure(self.project, "codex", remove=True, apply=True)
        self.assertTrue(result["applied"])
        self.assertFalse(path.parent.exists())
        self.assertFalse(receipt.exists())
        self.assertEqual((other.read_bytes(), other_receipt.read_bytes()), before)
        again = connect.configure(self.project, "codex", remove=True)
        self.assertEqual(again["action"], "unmanaged")
        self.create("codex")

    def test_disconnect_does_not_need_launch_dependencies_or_change_ignore_rules(self):
        for client in ("opencode", "claude"):
            path, receipt = self.create(client)
            if client == "claude":
                path.unlink()
            ignore = self.project.state / ".gitignore"
            old = ignore.read_bytes()
            ignore.write_bytes(b"*.json\n")
            with patch.object(connect, "_launch", side_effect=AssertionError("launch dependency")):
                result = connect.configure(self.project, client, remove=True, apply=True)
            self.assertTrue(result["applied"])
            self.assertFalse(path.exists() or receipt.exists())
            self.assertEqual(ignore.read_bytes(), b"*.json\n")
            ignore.write_bytes(old)

    def test_invalid_receipt_cannot_authorize_cleanup(self):
        path, receipt = self.create("claude")
        path.unlink()
        saved = json.loads(receipt.read_bytes())
        for change in ({"project": "elsewhere"}, {"target": "other.json"}, {"sha256": "bad"}):
            data = json.dumps({**saved, **change}).encode()
            receipt.write_bytes(data)
            with self.subTest(change=change), self.assertRaises(ValueError):
                connect.configure(self.project, "claude", remove=True, apply=True)
            self.assertEqual(receipt.read_bytes(), data)

    def test_reappearing_config_is_preserved(self):
        path, receipt = self.create("codex")
        raw = path.read_bytes()
        path.unlink()
        lock = connect.exclusive

        @contextmanager
        def reappear(folder):
            with lock(folder):
                path.write_bytes(raw)
                yield

        with patch.object(connect, "exclusive", reappear), self.assertRaises(ValueError):
            connect.configure(self.project, "codex", remove=True, apply=True)
        self.assertEqual(path.read_bytes(), raw)
        self.assertTrue(receipt.exists())
        path.write_bytes(b"owner = true\n")
        with self.assertRaises(ValueError):
            connect.configure(self.project, "codex", remove=True, apply=True)
        self.assertEqual(path.read_bytes(), b"owner = true\n")
        self.assertTrue(receipt.exists())

    def test_runtime_removed_before_connect_acquires_lock(self):
        runtime = self.project.ensure_state() / "runtime"
        module = runtime / "personal_aesthetic_ai/connect.py"
        module.parent.mkdir(parents=True)
        module.touch()
        runner = runtime / "run.py"
        runner.touch()
        lock = connect.exclusive

        @contextmanager
        def uninstall_first(folder):
            runner.unlink()
            with lock(folder):
                yield

        with (
            patch.object(connect, "__file__", str(module)),
            patch.object(connect, "exclusive", uninstall_first),
            self.assertRaises(ValueError),
        ):
            connect.configure(self.project, "claude", apply=True)
        self.assertFalse((self.project.root / ".mcp.json").exists())
        self.assertFalse((self.project.state / "mcp-claude.json").exists())
