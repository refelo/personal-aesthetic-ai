"""Copy from the source bundle, run outside the checkout, update, disconnect and remove."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]


@unittest.skipUnless((SOURCE / "RELEASE_MANIFEST.json").exists(), "requires a source bundle")
class DistributionTests(unittest.TestCase):
    def test_clean_project_from_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            installer = SOURCE / "install.py"
            runtime = project / ".personal-aesthetic-ai/runtime"
            skill = project / ".agents/skills/personal-aesthetic-ai/SKILL.md"
            options = ("--project", str(project), "--client", "shared", "--tools")

            def run(*args, site=False):
                cmd = [sys.executable, "-I", "-B", "-X", "utf8"]
                if not site:
                    cmd.append("-S")
                return subprocess.run(
                    [*cmd, *args],
                    check=True,
                    capture_output=True,
                    encoding="utf-8",
                    cwd=project,
                    timeout=60,
                ).stdout

            run(installer, *options)
            self.assertFalse(any(project.iterdir()))
            run(installer, *options, "--opinions", "disable", "--apply")
            self.assertEqual(
                skill.read_bytes(),
                (SOURCE / "skills" / skill.parent.name / "SKILL.md").read_bytes(),
            )
            run(installer, *options, "--apply")
            run(installer, *options, "--status")
            cli = (runtime / "run.py", "--project", ".")
            self.assertEqual(json.loads(run(*cli, "record", "get", "PK001"))["id"], "PK001")
            self.assertFalse(json.loads(run(*cli, "status"))["author_opinions"])
            setup = (*cli, "connect", "--client", "opencode", "--apply")
            config = json.loads(run(*setup, site=True))
            self.assertTrue(config["applied"])
            self.assertIn(
                str(runtime / "run.py"),
                json.loads(config["snippet"])["mcp"]["servers"]["personal-aesthetic-ai"]["command"],
            )
            run(*setup, "--remove", site=True)
            run(installer, *options, "--uninstall", "--apply")
            self.assertFalse(skill.exists())
            self.assertFalse((runtime / "run.py").exists())
            self.assertFalse((project / ".opencode/opencode.jsonc").exists())
            self.assertTrue((project / ".personal-aesthetic-ai/install.json").exists())
