"""CI-only Linux smoke test. No host mounts, real profiles, model prompts or tool calls."""

import base64
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib

BINARIES = {
    "opencode": (
        "@opencode/cli-linux-x64-baseline/-/cli-linux-x64-baseline-2.6.7.tgz",
        "Eyx9g0Exkm1EukCL8FWOSwBVfuNxOUHBJz/hsJjizjj+oBD86utXfJ8cs9ucGoJ+vippZe3UfqFSaQS6+39RmA==",
    ),
    "codex": (
        "@openai/codex/-/codex-0.180.0-linux-x64.tgz",
        "J4NDVus5omTCK+onN+a8KFUcXmP2ddc3FB/FPikrGQfIU5eJyMZ/5gu5bvp49+9pbbvx2YwO6VDMqmT+arcyQg==",
    ),
}
SERVICE = "personal-aesthetic-ai"
EXPECTED = {"library_status", "find", "get_record", "inspect_moment", "search_images", "get_image"}
SOURCE = Path("/opt/release")


def prepare():
    """Fetch only the verified executable from each archive. No npm lifecycle hooks."""
    for name, (url, expected) in BINARIES.items():
        with tempfile.TemporaryFile() as f:
            conn = http.client.HTTPSConnection("registry.npmjs.org", timeout=120)
            conn.request("GET", "/" + url)
            response = conn.getresponse()
            assert response.status == 200
            shutil.copyfileobj(response, f)
            conn.close()
            f.seek(0)
            if hashlib.file_digest(f, "sha512").digest() != base64.b64decode(expected):
                raise RuntimeError("CLI archive integrity check failed")
            f.seek(0)
            with tarfile.open(fileobj=f) as archive:
                (binary,) = [
                    m
                    for m in archive
                    if m.isfile() and Path(m.name).name == name and m.size > 10_000_000
                ]
                dest = Path("/usr/local/bin") / name
                with dest.open("xb") as out:
                    shutil.copyfileobj(archive.extractfile(binary), out)
                dest.chmod(0o755)


def observe(marker, command):
    """Relay the generated command, recording only successful MCP milestones."""
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    ids = {}

    def send():
        for line in sys.stdin.buffer:
            msg = json.loads(line)
            if "id" in msg:
                ids[msg["id"]] = msg.get("method")
            if msg.get("method") in {"notifications/initialized", "tools/call"}:
                with marker.open("a") as f:
                    print(msg["method"], file=f)
            child.stdin.write(line)
            child.stdin.flush()
        child.stdin.close()

    threading.Thread(target=send, daemon=True).start()
    for line in child.stdout:
        msg = json.loads(line)
        method, result = ids.pop(msg.get("id"), None), msg.get("result", {})
        if (method == "initialize" and result.get("protocolVersion")) or (
            method == "tools/list" and {t["name"] for t in result.get("tools", [])} == EXPECTED
        ):
            with marker.open("a") as f:
                print(method, file=f)
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    return child.wait()


class Client:
    def __init__(self, name, root, env):
        self.messages = queue.Queue()
        self.commands = {}
        self.counter = 0
        self.child = subprocess.Popen(
            [name, "acp" if name == "opencode" else "app-server"],
            cwd=root,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            for line in self.child.stdout:
                self.messages.put(json.loads(line))
        finally:
            self.messages.put(None)

    def next(self, deadline):
        msg = self.messages.get(timeout=max(0, deadline - time.monotonic()))
        if msg is None:
            raise RuntimeError("Client closed its output")
        if msg.get("method") == "session/update":
            update = msg["params"]["update"]
            if update["sessionUpdate"] == "available_commands_update":
                self.commands = {
                    r["name"]: r.get("description") for r in update["availableCommands"]
                }
        return msg

    def send(self, method, params, *, notify=False):
        assert method in (
            "initialize",
            "initialized",
            "session/new",
            "thread/start",
            "skills/list",
            "mcpServerStatus/list",
        )
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.counter += 1
            message["id"] = self.counter
        self.child.stdin.write(json.dumps(message).encode() + b"\n")
        self.child.stdin.flush()
        if notify:
            return
        deadline = time.monotonic() + 60
        while True:
            msg = self.next(deadline)
            if msg.get("id") == self.counter and "method" not in msg:
                if "result" not in msg:
                    raise RuntimeError(f"{method} rejected: {msg.get('error', {}).get('code')}")
                return msg["result"]

    def close(self):
        self.child.stdin.close()
        try:
            self.child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()


def test_catalog(project, env, descriptions):
    """Test the published directory layout over local HTTP, without local Skill copies."""
    files = {
        "/skills/" + path: (SOURCE / "skills" / path).read_bytes()
        for path in ["index.json", *(f"{name}/SKILL.md" for name in descriptions)]
    }
    requested = set()

    class Catalog(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.partition("?")[0]
            if path not in files:
                self.send_error(404)
                return
            requested.add(path)
            self.send_response(200)
            self.send_header(
                "Content-Type", "application/json" if path.endswith(".json") else "text/markdown"
            )
            self.send_header("Content-Length", str(len(files[path])))
            self.end_headers()
            self.wfile.write(files[path])

        def log_message(self, *args):
            return

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Catalog) as server:
        url = f"http://127.0.0.1:{server.server_port}/skills/"
        (project / ".opencode").mkdir()
        (project / ".opencode/opencode.jsonc").write_text(json.dumps({"skills": [url]}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        rpc = Client("opencode", project, env)
        try:
            found = acp_commands(rpc, project)
            check_descriptions(found, descriptions)
            assert requested == set(files)
        finally:
            rpc.close()
            server.shutdown()
            print("HTTP catalog: fetched", len(requested), "of", len(files), flush=True)


def acp_commands(rpc, project):
    rpc.send("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
    rpc.send("session/new", {"cwd": str(project), "mcpServers": []})
    deadline = time.monotonic() + 45
    while not rpc.commands:
        rpc.next(deadline)
    return rpc.commands


def check_descriptions(found, descriptions):
    matches = sorted(n for n, desc in descriptions.items() if found.get(n) == desc)
    print("Skills:", matches, "of", len(descriptions), flush=True)
    assert len(matches) == 4


def test(root, client, mode):
    project, home = root / "studio", root / "home"
    project.mkdir()
    home.mkdir()
    env = dict(
        HOME=str(home),
        PATH="/usr/local/bin:/usr/bin:/bin",
        LANG="C.UTF-8",
        CODEX_HOME=str(home / ".codex"),
        NO_COLOR="1",
        GIT_CONFIG_NOSYSTEM="1",
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_DISABLE_MODELS_FETCH="1",
    )
    print(f"Test {client} ({mode})", flush=True)
    if client == "codex":
        subprocess.run(["git", "init", "-q"], cwd=project, env=env, check=True)
        cfg = home / ".codex"
        cfg.mkdir(exist_ok=True)
        (cfg / "config.toml").write_text(
            f"check_for_update_on_startup = false\n[analytics]\nenabled = false\n"
            f'[projects."{project}"]\ntrust_level = "trusted"\n'
        )
    subprocess.run([client, "--version"], cwd=project, env=env, check=True)
    core = [sys.executable, "-I", "-B"]
    descriptions = {}
    install = [*core, SOURCE / "install.py", "--project", project, "--client", mode, "--tools"]
    for file in sorted(SOURCE.glob("skills/*/SKILL.md")):
        descriptions[file.parent.name] = (
            file.read_text().split("\ndescription: ")[1].splitlines()[0]
        )
        install.extend(["--skill", file.parent.name])
    assert len(descriptions) == 4
    if mode == "http":
        return test_catalog(project, env, descriptions)
    subprocess.run(
        [*install, "--apply"], cwd=project, env=env, check=True, stdout=subprocess.DEVNULL
    )
    run = project / ".personal-aesthetic-ai/runtime/run.py"
    info = json.loads(
        subprocess.check_output(
            [*core, run, "--project", project, "connect", "--client", client, "--apply"],
            cwd=project,
            env=env,
        )
    )
    assert info["applied"]
    # Instrument only this disposable project. Preserve the server argv and cwd.
    target = Path(info["target"])
    raw = target.read_text()
    assert raw == info["snippet"]
    trace = root / "events"
    observer = [sys.executable, "-I", "-B", __file__, "--observe", str(trace)]
    if client == "opencode":
        data = json.loads(raw)
        command = data["mcp"]["servers"][SERVICE]["command"]
        command[:0] = observer
        target.write_text(json.dumps(data))
    else:
        entry = tomllib.loads(raw)["mcp_servers"][SERVICE]
        args = [*observer[1:], entry["command"], *entry["args"]]
        target.write_text(
            f'[mcp_servers."{SERVICE}"]\ncommand = {json.dumps(observer[0])}\n'
            f"args = {json.dumps(args)}\n"
        )
    rpc = Client(client, project, env)
    try:
        if client == "codex":
            rpc.send("initialize", {"clientInfo": {"name": "reference_test", "version": "0.1.0"}})
            rpc.send("initialized", {}, notify=True)
            rows = rpc.send("skills/list", {"cwds": [str(project)], "forceReload": True})["data"]
            found = {
                s["name"]: s["description"]
                for row in rows
                for s in row["skills"]
                if s.get("enabled", True) and Path(s["path"]).is_relative_to(project)
            }
            check_descriptions(found, descriptions)
            # Without a thread, Codex returns the non-project MCP configuration.
            # An empty ephemeral thread loads the trusted test project; never start a turn.
            thread = rpc.send(
                "thread/start",
                {"cwd": str(project), "ephemeral": True, "sandbox": "read-only"},
            )["thread"]
            servers = rpc.send(
                "mcpServerStatus/list",
                {"detail": "full", "threadId": thread["id"], "serverName": SERVICE},
            )["data"]
            tools = {
                t["name"] for s in servers if s["name"] == SERVICE for t in s["tools"].values()
            }
            print("Codex project tools:", sorted(tools & EXPECTED), flush=True)
            assert tools == EXPECTED
        else:
            check_descriptions(acp_commands(rpc, project), descriptions)
        deadline = time.monotonic() + 30
        while True:
            marks = trace.read_text().splitlines() if trace.exists() else []
            if "tools/list" in marks or time.monotonic() > deadline:
                break
            time.sleep(0.25)
        print("MCP:", marks, flush=True)
        stream = iter(marks)
        assert all(
            mark in stream for mark in ("initialize", "notifications/initialized", "tools/list")
        )
        assert "tools/call" not in marks
    finally:
        rpc.close()


def main():
    # BuildKit build steps need not have /.dockerenv. The runtime must.
    if sys.platform != "linux" or Path(__file__) != Path("/opt/check_clients.py") or not __debug__:
        raise RuntimeError("Only run in the dedicated test container")
    if sys.argv[1:] == ["--prepare"]:
        prepare()
        return 0
    if (
        not Path("/.dockerenv").is_file()
        or set(os.listdir("/sys/class/net")) != {"lo"}
        or os.geteuid() == 0
    ):
        raise RuntimeError("An offline unprivileged container is required")
    if sys.argv[1] == "--observe":
        return observe(Path(sys.argv[2]), sys.argv[3:])
    assert sys.argv[1:] == ["--check"]
    failures = []
    for client, mode in [
        ("codex", "codex"),
        ("opencode", "opencode"),
        ("opencode", "shared"),
        ("opencode", "http"),
    ]:
        try:
            with tempfile.TemporaryDirectory(dir="/tmp") as root:
                test(Path(root), client, mode)
        except Exception as exc:
            print("Failed:", type(exc).__name__, str(exc)[:130], flush=True)
            failures.append((client, mode))
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
