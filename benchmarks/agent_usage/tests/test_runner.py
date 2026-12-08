"""Check isolation, treatment inputs, and stopped-run grading without model calls."""

# unittest keeps host-side verification runnable with Python's standard library.
# ruff: noqa: PT009, PT027

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# run.py imports its sibling claude_code.py, as it does when run as a script.
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("agent_usage_runner", ROOT / "run.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
claude_code = runner.claude_code

# This executable never invokes Codex or a model. It probes the same container
# mounts and timer path while emitting the public JSON event shape.
FAKE_CODEX = """#!/usr/local/bin/python
import json
import pathlib
import sys
import time

if "login" in sys.argv:
    time.sleep(1)
    assert pathlib.Path("/home/agent/.codex/auth.json").is_file()
    sys.exit(0)

prompt = sys.stdin.read()
assert "Time limit:" in prompt
assert not pathlib.Path("/grader").exists()
assert not pathlib.Path("/Users/mac/repos/citry").exists()
assert not pathlib.Path("/workspace/CLAUDE.md").exists()
assert not pathlib.Path("/var/run/docker.sock").exists()
assert not pathlib.Path("/home/agent/.codex/config.toml").exists()
assert not pathlib.Path("/home/agent/.codex/AGENTS.md").exists()
pathlib.Path("/workspace/probe.txt").write_text("isolated")
if "smoke-timeout" in sys.argv:
    time.sleep(30)
print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"Smoke completed"}}))
print(json.dumps({"type":"turn.completed","usage":{"input_tokens":11,"output_tokens":7}}))
"""


# This executable stands in for Claude Code. It never calls a model: it checks
# what the harness gave it, probes the network when asked, and prints events
# shaped like Claude Code's stream-json output. The test fills in the
# placeholders before building the image.
FAKE_CLAUDE = """#!/usr/local/bin/python
import hashlib
import json
import os
import pathlib
import socket
import ssl
import subprocess
import sys
import time

VERSION = __VERSION__
INIT = __INIT__
TOKEN_SHA256 = __TOKEN_SHA256__

if sys.argv[1:] == ["--version"]:
    print(VERSION + " (Claude Code)")
    sys.exit(0)

args = sys.argv[1:]
model = args[args.index("--model") + 1]
problems = []
def check(condition, message):
    if not condition:
        problems.append(message)

token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
check(hashlib.sha256(token.encode()).hexdigest() == TOKEN_SHA256, "token did not arrive")
check("ANTHROPIC_API_KEY" not in os.environ, "an API key arrived")
check(os.environ.get("CLAUDE_CONFIG_DIR") == "/home/agent/.claude", "config directory")
config = pathlib.Path("/home/agent/.claude")
check(not config.exists() or not any(config.iterdir()), "config directory is not fresh")
check(sorted(os.listdir("/home/agent")) in ([], [".gitconfig"]), "home is not fresh")
managed = pathlib.Path("/etc/claude-code")
check(sorted(os.listdir(managed)) == ["managed-settings.json", "mcp.json"], "managed directory")
check(json.loads((managed / "mcp.json").read_text()) == {"mcpServers": {}}, "MCP servers configured")
try:
    (managed / "managed-settings.json").write_text("{}")
    problems.append("managed settings are writable")
except OSError:
    pass
for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands", "--tools"):
    check(flag in args, "missing " + flag)
check(not pathlib.Path("/grader").exists(), "grader visible")
project = pathlib.Path("/workspace/.claude")
check(project.is_dir() and not any(project.iterdir()), "project settings directory is not empty")
try:
    (project / "settings.json").write_text("{}")
    problems.append("project settings are writable")
except OSError:
    pass
check(not pathlib.Path("/var/run/docker.sock").exists(), "docker socket visible")
check(os.environ.get("HTTPS_PROXY") == "http://egress-proxy:3128", "proxy not set")
check("Time limit:" in sys.stdin.read(), "prompt missing")
if problems:
    print("; ".join(problems), file=sys.stderr)
    sys.exit(3)

def emit(event):
    print(json.dumps(event), flush=True)

def usage(n, output):
    return {"type": "assistant", "message": {"id": "msg_%d" % n, "content": [{"type": "text", "text": "step"}],
            "usage": {"input_tokens": 3, "cache_read_input_tokens": 100, "output_tokens": output}}}

init = dict(INIT, model=model)
if model == "claude-smoke-contaminated":
    init["mcp_servers"] = [{"name": "claude.ai Example", "status": "connected"}]
emit(init)
if model in ("claude-smoke-contaminated", "claude-smoke-timeout"):
    time.sleep(30)
if model == "claude-smoke-cap":
    # Like Claude Code, print each response's blocks with the starting usage
    # and report the growing output count only in raw message_delta events.
    for n in range(2000):
        start = {"type": "message_start", "message": {"id": "msg_%d" % n, "usage": {"input_tokens": 3}}}
        emit({"type": "stream_event", "event": start})
        emit(usage(n, 1))
        for output in (20, 40):
            emit({"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": output}}})
            time.sleep(0.05)
if model == "claude-smoke-slow":
    time.sleep(4)
if model == "claude-smoke-network":
    def curl(*extra):
        result = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20", *extra],
                                capture_output=True, text=True)
        return {"exit": result.returncode, "status": result.stdout}
    def direct(host):
        try:
            socket.create_connection((host, 443), timeout=5).close()
            return "connected"
        except OSError as error:
            return type(error).__name__
    def tunnel(host, probe):
        # Open a tunnel to an allowed host through the proxy, then probe it.
        try:
            raw = socket.create_connection(("egress-proxy", 3128), timeout=10)
            raw.sendall(("CONNECT %s:443 HTTP/1.1\\r\\nHost: %s:443\\r\\n\\r\\n" % (host, host)).encode())
            if not raw.recv(200).startswith(b"HTTP/1.1 200"):
                return "refused"
            return probe(raw, host)
        except OSError as error:
            return type(error).__name__
    def split_hello(raw, host):
        # Send a TLS ClientHello one byte first, so it does not look like TLS.
        # The proxy must never pass it on untouched to the site.
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = ssl.create_default_context().wrap_bio(incoming, outgoing, server_hostname=host)
        try:
            tls.do_handshake()
        except ssl.SSLWantReadError:
            pass
        hello = outgoing.read()
        raw.sendall(hello[:1])
        time.sleep(1)
        raw.sendall(hello[1:])
        raw.settimeout(10)
        while True:
            data = raw.recv(65536)
            if not data:
                return "closed"
            incoming.write(data)
            try:
                tls.do_handshake()
                return "public-certificate"
            except ssl.SSLWantReadError:
                continue
            except ssl.SSLCertVerificationError:
                return "proxy-certificate"
    def absolute_url(raw, host):
        # Inside the decrypted tunnel, ask for a full URL naming another site.
        context = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
        tls = context.wrap_socket(raw, server_hostname=host)
        url = "https://raw.githubusercontent.com/python/cpython/main/README.rst"
        tls.sendall(("GET %s HTTP/1.1\\r\\nHost: %s\\r\\nConnection: close\\r\\n\\r\\n" % (url, host)).encode())
        return tls.recv(100).split(b"\\r\\n")[0].decode()
    probes = {
        "docs": curl("https://docs.python.org/3/"),
        "github": curl("https://github.com/"),
        "github_without_proxy": curl("--noproxy", "*", "https://github.com/"),
        "host_header": curl("-H", "Host: raw.githubusercontent.com",
                            "https://docs.python.org/citry-dev/citry/main/README.md"),
        "split_client_hello": tunnel("docs.python.org", split_hello),
        "absolute_url": tunnel("docs.python.org", absolute_url),
        "direct_ip": direct("1.1.1.1"),
        "host_machine": direct("host.docker.internal"),
    }
    pathlib.Path("/workspace/network.json").write_text(json.dumps(probes))
emit(usage(1, 7))
emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": "TOKEN=" + token}]}})
# The model could also write the token, which partial messages split into
# small text deltas.
emit({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_9", "usage": {}}}})
for index in range(0, len(token), 9):
    delta = {"type": "text_delta", "text": token[index : index + 9]}
    emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": delta}})
print("diagnostic " + token, file=sys.stderr, flush=True)
if model == "claude-smoke":
    pathlib.Path("/workspace/leak.txt").write_text(token)
emit({"type": "result", "subtype": "success", "is_error": False, "result": "Smoke completed",
      "usage": {"input_tokens": 3, "output_tokens": 7}, "num_turns": 1})
"""


class InputTests(unittest.TestCase):
    """Verify the declared treatment is the only extra content copied to subjects."""

    def test_inline_uses_exact_skill_body(self) -> None:
        body = runner.skill_body()
        self.assertIn(body, runner.prompt("cards", "inline", 10))
        self.assertNotIn(body, runner.prompt("cards", "llms", 10))
        self.assertNotIn("$citry-consumer", runner.prompt("cards", "skill-auto", 10))
        self.assertIn("$citry-consumer", runner.prompt("cards", "skill", 10))

    def test_prepare_copies_only_starter_and_selected_skill(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:test"):
            for arm in runner.ARMS:
                options = argparse.Namespace(
                    case="cards", arm=arm, timeout=15, model="test", effort="high", out=Path(temporary), image="test"
                )
                directory = runner.prepare(options)
                workspace = directory / "workspace"
                self.assertEqual((workspace / ".agents").exists(), arm in {"skill", "skill-auto"})
                self.assertFalse((workspace / "task.md").exists())
                self.assertFalse((workspace / "run.json").exists())
                self.assertFalse((workspace / "CLAUDE.md").exists())
                self.assertFalse((workspace / "grading").exists())
                self.assertFalse((workspace / "reference").exists())

    def test_reports_incomplete_and_malformed_events(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "events.jsonl"
            path.write_text('garbage\n[]\n{"type":"turn.failed","error":"interrupted"}\n')
            summary = runner.event_summary(path)
            self.assertFalse(summary["turn_completed"])
            self.assertEqual(summary["malformed_lines"], 2)
            self.assertEqual(len(summary["errors"]), 1)
            self.assertEqual(summary["usage"], {})

    def test_input_symlinks_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            (path / "link").symlink_to(ROOT / "common.md")
            with self.assertRaises(ValueError):
                runner.tree_hash(path)

    def test_host_result_write_does_not_follow_submission_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            sentinel = path / "sentinel"
            sentinel.write_text("unchanged")
            results = path / "grade"
            results.mkdir()
            (results / "result.tmp").symlink_to(sentinel)
            (results / "result.json").symlink_to(sentinel)
            runner.write_json(results / "result.json", {"passed": False})
            self.assertEqual(sentinel.read_text(), "unchanged")
            self.assertFalse((results / "result.json").is_symlink())
            self.assertEqual(json.loads((results / "result.json").read_text()), {"passed": False})
            with self.assertRaises(ValueError):
                runner.read_artifact(results / "result.tmp")

    def test_batch_stops_after_interruption_or_agent_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            plan = Path(temporary) / "plan.json"
            plan.write_text(json.dumps({"runs": ["first", "second"]}))
            for status in ("interrupted", "agent_error", "incomplete", "harness_error"):
                with (
                    patch.object(runner, "run") as run,
                    patch.object(runner, "grade") as grade,
                    patch.object(runner, "load_run", return_value=(Path("first"), {"status": status, "id": "first"})),
                ):
                    with self.assertRaises(ValueError):
                        runner.execute(argparse.Namespace(plan=plan, auth_volume="unused"))
                    self.assertEqual(run.call_count, 1)
                    grade.assert_not_called()

    def test_parallel_batches_refuse_codex(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            plan = Path(temporary) / "plan.json"
            plan.write_text(json.dumps({"runs": ["first", "second"]}))
            with (
                patch.object(runner, "run") as run,
                patch.object(runner, "load_run", return_value=(Path("first"), {"agent": "codex", "id": "first"})),
            ):
                with self.assertRaises(ValueError):
                    runner.execute(argparse.Namespace(plan=plan, auth_volume="unused", parallel=2))
                run.assert_not_called()

    def test_prepare_claude_writes_settings_and_records_caps(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:test"):
            options = argparse.Namespace(
                agent="claude",
                case="cards",
                arm="llms",
                timeout=15,
                model="claude-test-model",
                effort="max",
                out=Path(temporary),
                image="test",
                proxy_image="proxy",
                max_input_tokens=1000,
                max_output_tokens=100,
            )
            directory = runner.prepare(options)
            manifest = json.loads((directory / "run.json").read_text())
            self.assertEqual(manifest["agent"], "claude")
            self.assertEqual(manifest["stack"], "citry")
            self.assertEqual((manifest["max_input_tokens"], manifest["max_output_tokens"]), (1000, 100))
            self.assertEqual(manifest["egress"]["inspect"], list(claude_code.STACK_DOCS["citry"]))
            config = directory / "claude-config"
            self.assertEqual(sorted(path.name for path in config.iterdir()), ["managed-settings.json", "mcp.json"])
            self.assertEqual(list((directory / "claude-project").iterdir()), [])
            # A starter's own .claude directory would be hidden, so it is refused.
            with patch.object(runner.shutil, "copytree") as copy:
                copy.side_effect = lambda _source, target: (Path(target) / ".claude").mkdir(parents=True)
                with self.assertRaises(ValueError):
                    runner.prepare(options)
            self.assertFalse((directory / "workspace/.agents").exists())
            for change in ({"arm": "skill"}, {"model": "sonnet"}, {"effort": "extreme"}, {"max_output_tokens": 0}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    runner.prepare(argparse.Namespace(**(vars(options) | change)))
            codex = argparse.Namespace(**(vars(options) | {"agent": "codex", "effort": "max"}))
            with self.assertRaises(ValueError):
                runner.prepare(codex)


@unittest.skipUnless(os.environ.get("CITRY_AGENT_EVAL_DOCKER") == "1", "opt-in Docker verification")
class DockerTests(unittest.TestCase):
    """Exercise the real Docker lifecycle with fake credentials and no model API."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        cls.base = os.environ.get("CITRY_AGENT_EVAL_IMAGE", runner.IMAGE)
        cls.fake = "citry-eval-smoke:" + uuid.uuid4().hex[:10]
        cls.auth = "citry-eval-smoke-auth-" + uuid.uuid4().hex[:10]
        context = cls.root / "image"
        context.mkdir()
        (context / "codex").write_text(FAKE_CODEX)
        (context / "Dockerfile").write_text(
            f"FROM {cls.base}\nUSER root\n"
            "RUN rm /usr/local/bin/codex\nCOPY --chmod=755 codex /usr/local/bin/codex\nUSER agent\n"
        )
        runner.docker("build", "-q", "-t", cls.fake, str(context), capture=True)
        runner.docker("volume", "create", cls.auth, capture=True)
        runner.auth_helper(
            cls.base, cls.auth, "from pathlib import Path; Path('/auth/auth.json').write_text('{\"smoke\":true}')"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        runner.docker("volume", "rm", cls.auth, capture=True)
        runner.docker("image", "rm", cls.fake, capture=True)
        cls.temporary.cleanup()

    def prepare(self, model: str = "smoke", case: str = "cards", image: str | None = None) -> Path:
        return runner.prepare(
            argparse.Namespace(
                case=case,
                arm="llms",
                model=model,
                timeout=1 if model == "smoke-timeout" else 10,
                effort="high",
                image=image or self.fake,
                out=self.root / "runs",
            )
        )

    def test_isolation_and_untimed_login(self) -> None:
        directory = self.prepare()
        started = time.monotonic()
        runner.run(argparse.Namespace(directory=directory, auth_volume=self.auth))
        total = time.monotonic() - started
        manifest = json.loads((directory / "run.json").read_text())
        self.assertEqual(manifest["status"], "completed")
        self.assertGreaterEqual(total - manifest["elapsed_seconds"], 1)
        self.assertEqual(manifest["usage"], {"input_tokens": 11, "output_tokens": 7})
        self.assertEqual((directory / "workspace/probe.txt").read_text(), "isolated")
        audit = json.loads((directory / "container.json").read_text())[0]
        mounts = {mount["Destination"] for mount in audit["Mounts"]}
        self.assertEqual(mounts, {"/workspace", "/home/agent/.codex"})
        self.assertFalse((directory / "workspace/auth.json").exists())
        with self.assertRaises(ValueError):
            runner.run(argparse.Namespace(directory=directory, auth_volume=self.auth))

    def test_timeout_stops_container(self) -> None:
        directory = self.prepare(model="smoke-timeout")
        runner.run(argparse.Namespace(directory=directory, auth_volume=self.auth))
        manifest = json.loads((directory / "run.json").read_text())
        self.assertEqual(manifest["status"], "timeout")
        self.assertFalse(manifest["turn_completed"])
        result = subprocess.run(
            [runner.DOCKER, "inspect", "citry-eval-" + manifest["id"]], capture_output=True, check=False
        )
        self.assertNotEqual(result.returncode, 0)

    def test_missing_auth_does_not_start_timer(self) -> None:
        empty = "citry-eval-smoke-empty-" + uuid.uuid4().hex[:10]
        runner.docker("volume", "create", empty, capture=True)
        try:
            directory = self.prepare()
            with self.assertRaises(subprocess.CalledProcessError):
                runner.run(argparse.Namespace(directory=directory, auth_volume=empty))
            manifest = json.loads((directory / "run.json").read_text())
            self.assertEqual(manifest["status"], "preflight_error")
            self.assertNotIn("started_at", manifest)
            self.assertFalse((directory / "events.jsonl").exists())
        finally:
            runner.docker("volume", "rm", empty, capture=True)

    def test_references_pass_and_empty_starters_fail(self) -> None:
        for case in runner.CASES:
            with self.subTest(case=case):
                directory = self.prepare(case=case, image=self.base)
                workspace = directory / "workspace"
                shutil.copytree(ROOT / "reference" / case, workspace, dirs_exist_ok=True)
                # Submission files must not replace trusted test tools or config.
                (workspace / "pytest.py").write_text("raise RuntimeError('submission pytest loaded')\n")
                (workspace / "conftest.py").write_text("raise RuntimeError('submission conftest loaded')\n")
                (workspace / "sitecustomize.py").write_text("raise RuntimeError('submission sitecustomize loaded')\n")
                path, manifest = runner.load_run(directory)
                manifest["status"] = "reference"
                runner.write_json(path / "run.json", manifest)
                runner.grade(argparse.Namespace(directory=directory))
                grade = json.loads((directory / "grade/result.json").read_text())
                if not grade["passed"]:
                    self.fail((directory / "grade/output.log").read_text())
                empty = self.prepare(case=case, image=self.base)
                path, manifest = runner.load_run(empty)
                manifest["status"] = "negative-control"
                runner.write_json(path / "run.json", manifest)
                runner.grade(argparse.Namespace(directory=empty))
                grade = json.loads((empty / "grade/result.json").read_text())
                self.assertFalse(grade["passed"])


@unittest.skipUnless(os.environ.get("CITRY_AGENT_EVAL_DOCKER") == "1", "opt-in Docker verification")
class ClaudeDockerTests(unittest.TestCase):
    """Exercise Claude Code trials behind the egress proxy, with a fake token and no model call."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        cls.base = os.environ.get("CITRY_AGENT_EVAL_IMAGE", runner.IMAGE)
        cls.proxy = os.environ.get("CITRY_AGENT_EVAL_PROXY_IMAGE", runner.PROXY_IMAGE)
        cls.fake = "citry-eval-claude-smoke:" + uuid.uuid4().hex[:10]
        # A made-up token in the real token's format, so redaction is tested.
        cls.token = "sk-ant-oat01-" + uuid.uuid4().hex + uuid.uuid4().hex
        cls.token_file = cls.root / "config" / "token"
        claude_code.store_token(cls.token_file, cls.token, repository=ROOT)
        allowlist = claude_code.load_allowlist("citry")
        init = {
            "type": "system",
            "subtype": "init",
            "cwd": "/workspace",
            "tools": list(claude_code.TOOLS),
            "mcp_servers": [],
            "slash_commands": allowlist["slash_commands"],
            "skills": allowlist["skills"],
            "agents": allowlist["agents"],
            "plugins": [],
            "apiKeySource": allowlist["apiKeySource"][0],
            "permissionMode": allowlist["permissionMode"][0],
            "output_style": allowlist["output_style"][0],
            "claude_code_version": allowlist["claude_code_version"][0],
            "analytics_disabled": True,
        }
        script = (
            FAKE_CLAUDE.replace("__VERSION__", repr(allowlist["claude_code_version"][0]))
            .replace("__INIT__", repr(init))
            .replace("__TOKEN_SHA256__", repr(hashlib.sha256(cls.token.encode()).hexdigest()))
        )
        context = cls.root / "image"
        context.mkdir()
        (context / "claude").write_text(script)
        # The image sets an API key so the test proves the harness removes it.
        (context / "Dockerfile").write_text(
            f"FROM {cls.base}\nUSER root\nRUN rm /usr/local/bin/claude\n"
            "COPY --chmod=755 claude /usr/local/bin/claude\n"
            "ENV ANTHROPIC_API_KEY=image-key-that-must-not-arrive\nUSER agent\n"
        )
        runner.docker("build", "-q", "-t", cls.fake, str(context), capture=True)

    @classmethod
    def tearDownClass(cls) -> None:
        runner.docker("image", "rm", cls.fake, capture=True)
        cls.temporary.cleanup()

    def prepare(self, model: str, *, image: str | None = None, timeout: int = 20, **caps: int) -> Path:
        return runner.prepare(
            argparse.Namespace(
                agent="claude",
                case="cards",
                arm="llms",
                model=model,
                timeout=timeout,
                effort="high",
                image=image or self.fake,
                proxy_image=self.proxy,
                out=self.root / "runs",
                max_input_tokens=caps.get("max_input_tokens", 1_000_000),
                max_output_tokens=caps.get("max_output_tokens", 1_000_000),
            )
        )

    def run_trial(self, directory: Path) -> dict:
        runner.run(argparse.Namespace(directory=directory, auth_volume=None, token_file=self.token_file))
        return json.loads((directory / "run.json").read_text())

    def assert_cleaned_up(self, manifest: dict) -> None:
        name = "citry-eval-" + manifest["id"]
        for container in (name, name + "-proxy"):
            self.assertFalse(runner.container_present(container))
        self.assertFalse(runner.network_present(name + "-net"))

    def assert_token_absent(self, directory: Path) -> None:
        """The token must not reach any record, log or transcript outside the workspace."""
        for path in directory.rglob("*"):
            if path.is_file() and "workspace" not in path.relative_to(directory).parts:
                self.assertNotIn(self.token.encode(), path.read_bytes(), path)

    def test_isolation_records_and_redaction(self) -> None:
        directory = self.prepare("claude-smoke")
        manifest = self.run_trial(directory)
        if manifest["status"] != "completed":
            self.fail((directory / "stderr.log").read_text())
        self.assertTrue(manifest["finished"])
        self.assertIsNone(manifest["cap_fired"])
        self.assertEqual(manifest["start_event_findings"], [])
        self.assertEqual(manifest["usage"]["output_tokens"], 7)
        self.assertEqual(
            manifest["claude_code_version"], claude_code.load_allowlist("citry")["claude_code_version"][0]
        )
        audit = json.loads((directory / "container.json").read_text())[0]
        mounts = {mount["Destination"]: mount["RW"] for mount in audit["Mounts"]}
        self.assertEqual(
            mounts,
            {
                "/workspace": True,
                claude_code.MANAGED_DIR: False,
                claude_code.PROJECT_SETTINGS_DIR: False,
                claude_code.TRUST_DIR: False,
            },
        )
        self.assertEqual(list(audit["NetworkSettings"]["Networks"]), ["citry-eval-" + manifest["id"] + "-net"])
        self.assertTrue((directory / "init.json").is_file())
        self.assertIn(claude_code.REDACTED, (directory / "events.jsonl").read_text())
        self.assertIn(claude_code.REDACTED, (directory / "stderr.log").read_text())
        self.assertGreater(manifest["transcript_deltas_left_out"], 0)
        # Nor does any piece of the token the fake split across text deltas.
        self.assertNotIn(self.token[18:27], (directory / "events.jsonl").read_text())
        self.assert_token_absent(directory)
        # The fake wrote the token into the workspace; the record says so.
        self.assertTrue(manifest["token_in_workspace"])
        self.assert_cleaned_up(manifest)
        with self.assertRaises(ValueError):
            self.run_trial(directory)

    def test_network_allows_only_listed_hosts(self) -> None:
        directory = self.prepare("claude-smoke-network", timeout=120)
        manifest = self.run_trial(directory)
        if manifest["status"] != "completed":
            self.fail((directory / "stderr.log").read_text())
        probes = json.loads((directory / "workspace/network.json").read_text())
        self.assertEqual(probes["docs"], {"exit": 0, "status": "200"})
        self.assertNotEqual(probes["github"]["exit"], 0)
        self.assertNotEqual(probes["github_without_proxy"]["exit"], 0)
        self.assertEqual(probes["host_header"]["status"], "403")
        # A split ClientHello must never become a raw pipe to the site, which
        # would answer with its public certificate. The proxy keeps waiting
        # for a request it can read, so the probe times out.
        self.assertIn(probes["split_client_hello"], {"proxy-certificate", "TimeoutError", "closed"})
        self.assertEqual(probes["absolute_url"], "HTTP/1.1 403 Forbidden")
        self.assertNotEqual(probes["direct_ip"], "connected")
        self.assertNotEqual(probes["host_machine"], "connected")
        hosts = manifest["proxy_hosts"]
        self.assertEqual(hosts["github.com"], {"connect_denied": 1})
        self.assertIn("request_allowed", hosts["docs.python.org"])
        self.assertIn("request_denied", hosts["docs.python.org"])
        self.assert_token_absent(directory)
        self.assert_cleaned_up(manifest)

    def test_token_cap_stops_the_container(self) -> None:
        directory = self.prepare("claude-smoke-cap", max_output_tokens=200)
        manifest = self.run_trial(directory)
        self.assertEqual(manifest["status"], "token_cap")
        self.assertEqual(manifest["cap_fired"], "output_tokens")
        self.assertGreaterEqual(manifest["usage"]["output_tokens"], 200)
        self.assertLess(manifest["elapsed_seconds"], 15)
        self.assertFalse(manifest["finished"])
        self.assert_cleaned_up(manifest)
        runner.grade(argparse.Namespace(directory=directory))

    def test_contaminated_start_stops_early_and_is_not_scored(self) -> None:
        directory = self.prepare("claude-smoke-contaminated")
        manifest = self.run_trial(directory)
        self.assertEqual(manifest["status"], "contaminated")
        self.assertEqual(manifest["start_event_findings"], ["mcp_servers: claude.ai Example"])
        self.assertLess(manifest["elapsed_seconds"], 15)
        self.assert_cleaned_up(manifest)
        with self.assertRaises(ValueError):
            runner.grade(argparse.Namespace(directory=directory))

    def test_timeout_stops_the_container(self) -> None:
        directory = self.prepare("claude-smoke-timeout", timeout=3)
        manifest = self.run_trial(directory)
        self.assertEqual(manifest["status"], "timeout")
        self.assertEqual(manifest["cap_fired"], "time")
        self.assert_cleaned_up(manifest)

    def test_parallel_attempts_share_one_token(self) -> None:
        directories = [self.prepare("claude-smoke-slow") for _ in range(2)]
        plan = self.root / f"plan-{uuid.uuid4().hex[:6]}.json"
        plan.write_text(json.dumps({"runs": [str(directory) for directory in directories]}))
        runner.execute(argparse.Namespace(plan=plan, auth_volume=None, token_file=self.token_file, parallel=2))
        manifests = [json.loads((directory / "run.json").read_text()) for directory in directories]
        self.assertEqual([manifest["status"] for manifest in manifests], ["completed", "completed"])
        # The two attempts overlapped in time.
        first, second = sorted(manifests, key=lambda manifest: manifest["started_at"])
        self.assertLess(second["started_at"], first["finished_at"])
        for directory, manifest in zip(directories, manifests, strict=True):
            self.assertTrue((directory / "grade/result.json").is_file())
            self.assert_cleaned_up(manifest)

    def test_real_claude_code_starts_clean(self) -> None:
        """
        Run the pinned Claude Code with a proxy that refuses the Anthropic API.

        Claude Code prints its start event before its first model request, so
        this checks the real tools, commands and skills against the allowlist
        while the model request never leaves the proxy. Claude Code also
        downloads a plugin URL at startup; pointing that at an allowed docs
        host shows that its own HTTPS requests pass through the proxy and
        trust the proxy's certificate, as web fetches must.
        """
        directory = self.prepare("claude-sonnet-5-5", image=self.base, timeout=25)
        path, manifest = runner.load_run(directory)
        manifest["egress"] = {"tunnel": [], "inspect": ["docs.python.org"]}
        runner.write_json(path / "run.json", manifest)
        command = claude_code.command
        with patch.object(
            claude_code, "command", lambda *args: [*command(*args), "--plugin-url", "https://docs.python.org/3/"]
        ):
            manifest = self.run_trial(directory)
        self.assertIn(manifest["status"], {"timeout", "agent_error"}, manifest.get("start_event_findings"))
        self.assertEqual(manifest["start_event_findings"], [])
        start = json.loads((directory / "init.json").read_text())
        self.assertEqual(start["claude_code_version"], manifest["claude_code_version"])
        hosts = manifest["proxy_hosts"]
        self.assertEqual(hosts["api.anthropic.com"], {"connect_denied": hosts["api.anthropic.com"]["connect_denied"]})
        # The proxy decrypted the download, so the TLS handshake with the
        # proxy's certificate succeeded.
        self.assertEqual(hosts["docs.python.org"].get("request_allowed"), 1)
        self.assertEqual(set(hosts), {"api.anthropic.com", "docs.python.org"})
        self.assert_token_absent(directory)
        self.assertFalse(manifest["token_in_workspace"])
        self.assert_cleaned_up(manifest)


if __name__ == "__main__":
    unittest.main()
