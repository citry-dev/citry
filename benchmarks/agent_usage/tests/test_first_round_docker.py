"""
Run the first round's whole path in Docker, with a fake Claude Code and no model call.

`python run.py verify` runs these. Each stack image gets a fake `claude`
that checks what the harness gave it, applies one of the sample case's
patches to the workspace as an agent would, and prints Claude Code's event
shapes. The harness then exports the change, grades it on a clean copy of
the starter with the hidden checks, and writes the attempt's result row.
"""

# unittest keeps host-side verification runnable with Python's standard library.
# ruff: noqa: PT009, PT027

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("agent_usage_runner_first_round_docker", ROOT / "run.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
first_round = runner.first_round
claude_code = runner.claude_code

SAMPLE = ROOT / "sample_cases"

# Stands in for Claude Code. The model name picks what it does:
#   claude-smoke-reference   apply the stack's reference patch and finish
#   claude-smoke-known-bad   apply the stack's list-page-only patch and finish
#   claude-smoke-crash       apply the reference patch, then exit with an error
#   claude-smoke-timeout     apply the reference patch, then hang
#   claude-smoke-nested      apply the reference patch, add a nested git repository
FAKE_CLAUDE = """#!/usr/local/bin/python
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time

VERSION = __VERSION__
INIT = __INIT__
TOKEN_SHA256 = __TOKEN_SHA256__
FRAMEWORKS = __FRAMEWORKS__

if sys.argv[1:] == ["--version"]:
    print(VERSION + " (Claude Code)")
    sys.exit(0)

args = sys.argv[1:]
model = args[args.index("--model") + 1]
problems = []
def check(condition, message):
    if not condition:
        problems.append(message)

workspace = pathlib.Path("/workspace")
stack = "django" if (workspace / "templates/base.html").is_file() else "citry"
token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
check(hashlib.sha256(token.encode()).hexdigest() == TOKEN_SHA256, "token did not arrive")
# The starter's instructions reach Claude Code through the project source.
check((workspace / "CLAUDE.md").read_text().strip() == "@AGENTS.md", "CLAUDE.md is not @AGENTS.md")
check((workspace / "AGENTS.md").is_file(), "AGENTS.md is missing")
check("project" in args[args.index("--setting-sources") + 1].split(","), "project settings are not read")
project = workspace / ".claude"
check(project.is_dir() and not any(project.iterdir()), "project settings directory is not empty")
try:
    (project / "settings.json").write_text("{}")
    problems.append("project settings are writable")
except OSError:
    pass
# One baseline commit holds the starter, and nothing is changed yet.
log = subprocess.run(["git", "-C", "/workspace", "log", "--format=%s"], capture_output=True, text=True).stdout
check(log.split() == ["Starter"], "baseline commit: " + log)
status = subprocess.run(["git", "-C", "/workspace", "status", "--porcelain"], capture_output=True, text=True).stdout
check(status == "", "workspace differs from the baseline: " + status)
# Nothing of the grader or the hidden checks is in reach.
for path in ("/hidden", "/grader", "/starter", "/patch", "/opt/fake/hidden"):
    check(not pathlib.Path(path).exists(), path + " is visible")
# Besides Docker's own mounts, only the four the trial gives an agent exist.
mounts = {line.split()[4] for line in open("/proc/self/mountinfo")}
own = {"/", "/tmp", "/home/agent", "/etc/hosts", "/etc/hostname", "/etc/resolv.conf", "/usr/sbin/docker-init"}
extra = {path for path in mounts - own if not path.startswith(("/proc", "/dev", "/sys"))}
expected = {"/workspace", "/etc/claude-code", "/workspace/.claude", "/etc/agent-eval-trust"}
check(extra == expected, "mounts: %s" % sorted(extra))
prompt = sys.stdin.read()
check("data-testid" in prompt and "app-footer" in prompt, "task text missing from the prompt")
check(not any(word in prompt.lower() for word in FRAMEWORKS), "the prompt names a framework")
if problems:
    print("; ".join(problems), file=sys.stderr)
    sys.exit(3)

def emit(event):
    print(json.dumps(event), flush=True)

emit(dict(INIT, model=model))
emit({"type": "assistant", "message": {"id": "msg_1", "content": [{"type": "text", "text": "working"}],
      "usage": {"input_tokens": 5, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 20,
                "output_tokens": 9}}})
patch = "known-bad" if model == "claude-smoke-known-bad" else "reference"
subprocess.run(["git", "-C", "/workspace", "apply", f"/opt/fake/{stack}-{patch}.patch"], check=True)
# A new file, a binary file and a file in a new directory must all reach grading.
(workspace / "notes").mkdir()
(workspace / "notes/agent.txt").write_text("new file\\n")
(workspace / "notes/blob.bin").write_bytes(bytes(range(256)))
# Junk the .gitignore names stays out of the patch.
(workspace / "db.sqlite3").write_bytes(b"not a database")
if model == "claude-smoke-nested":
    (workspace / "lib").mkdir()
    (workspace / "lib/inner.txt").write_text("inside a nested repository\\n")
    for command in (["init", "-q"], ["add", "."], ["-c", "user.name=a", "-c", "user.email=a@a", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", "/workspace/lib", *command], check=True)
if model == "claude-smoke-crash":
    sys.exit(1)
if model == "claude-smoke-timeout":
    time.sleep(60)
emit({"type": "result", "subtype": "success", "is_error": False, "result": "Done: the footer is on every page.",
      "usage": {"input_tokens": 5, "output_tokens": 9}, "num_turns": 1})
"""


@unittest.skipUnless(os.environ.get("CITRY_AGENT_EVAL_DOCKER") == "1", "opt-in Docker verification")
class FirstRoundDockerTests(unittest.TestCase):
    """One attempt per path: run, export, grade and record, offline."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        cls.base = os.environ.get("CITRY_AGENT_EVAL_BASE_IMAGE", runner.BASE_IMAGE)
        cls.stacks = {
            stack: os.environ.get(f"CITRY_AGENT_EVAL_{stack.upper()}_IMAGE", runner.STACK_IMAGES[stack])
            for stack in first_round.STACKS
        }
        cls.proxy = os.environ.get("CITRY_AGENT_EVAL_PROXY_IMAGE", runner.PROXY_IMAGE)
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
            .replace("__FRAMEWORKS__", repr(first_round.FRAMEWORK_WORDS))
        )
        # Fake images on top of the real stack images, so the attempt runs
        # with the stack's real starter tools. Only the two patches the fake
        # applies enter them, never the hidden checks.
        cls.fakes = {}
        for stack, image in cls.stacks.items():
            context = cls.root / f"image-{stack}"
            context.mkdir()
            (context / "claude").write_text(script)
            shutil.copy2(SAMPLE / "footer/reference" / f"{stack}.patch", context / f"{stack}-reference.patch")
            shutil.copy2(
                SAMPLE / "footer/known-bad" / stack / "list-page-only.patch", context / f"{stack}-known-bad.patch"
            )
            (context / "Dockerfile").write_text(
                f"FROM {image}\nUSER root\nRUN rm /usr/local/bin/claude\n"
                "COPY --chmod=755 claude /usr/local/bin/claude\n"
                f"COPY {stack}-reference.patch {stack}-known-bad.patch /opt/fake/\nUSER agent\n"
            )
            cls.fakes[stack] = "citry-eval-first-round-smoke-" + stack + ":" + uuid.uuid4().hex[:10]
            runner.docker("build", "-q", "-t", cls.fakes[stack], str(context), capture=True)
        cls.images = {"base": runner.image_id(cls.base)} | {
            stack: runner.image_id(cls.fakes[stack]) for stack in first_round.STACKS
        }

    @classmethod
    def tearDownClass(cls) -> None:
        for image in cls.fakes.values():
            runner.docker("image", "rm", image, capture=True)
        cls.temporary.cleanup()

    def run_only(self, stack: str, model: str, *, timeout: int = 60) -> tuple[Path, dict]:
        """Prepare and run one attempt; return its directory and run.json."""
        directory = runner.prepare_first_round(
            argparse.Namespace(
                agent="claude",
                stack=stack,
                cases_dir=SAMPLE,
                task="footer",
                model=model,
                effort="medium",
                timeout=timeout,
                max_input_tokens=1_000_000,
                max_output_tokens=1_000_000,
                out=self.root / "runs",
                proxy_image=self.proxy,
            ),
            images=self.images,
        )
        runner.run(argparse.Namespace(directory=directory, auth_volume=None, token_file=self.token_file))
        return directory, json.loads((directory / "run.json").read_text())

    def attempt(self, stack: str, model: str, *, timeout: int = 60) -> tuple[Path, dict]:
        """Prepare, run and grade one attempt; return its directory and result row."""
        directory, manifest = self.run_only(stack, model, timeout=timeout)
        if manifest["status"] == "agent_error" and model != "claude-smoke-crash":
            self.fail((directory / "stderr.log").read_text())
        # A crash may be the agent's doing or the infrastructure's; the test
        # decides it is the agent's before grading, as a person would.
        runner.grade(
            argparse.Namespace(directory=directory, cases_dir=SAMPLE, agent_caused=model == "claude-smoke-crash")
        )
        return directory, json.loads((directory / "row.json").read_text())

    def test_reference_attempt_passes_on_both_stacks(self) -> None:
        for stack in first_round.STACKS:
            with self.subTest(stack=stack):
                directory, row = self.attempt(stack, "claude-smoke-reference")
                self.assertEqual(row["status"], "completed")
                self.assertTrue(row["finished"])
                self.assertEqual(row["stack"], stack)
                self.assertEqual(row["images"], self.images)
                self.assertEqual(row["tokens"], 5 + 50 + 20 + 9)
                self.assertTrue(row["app_started"])
                self.assertEqual(row["failed"], [])
                self.assertEqual(row["failed_share"], 0)
                self.assertEqual(
                    set(row["requirements"]), set(first_round.load_case(SAMPLE, "footer").requirement_ids())
                )
                files = (directory / "patch/files.txt").read_text()
                # New, binary and nested files reach the patch; ignored junk does not.
                self.assertIn("notes/blob.bin", files)
                self.assertIn("notes/agent.txt", files)
                self.assertNotIn("db.sqlite3", files)
                self.assertIn("GIT binary patch", (directory / "patch/changes.patch").read_text())
                # The agent's container had only the four mounts a trial gives an agent.
                audit = json.loads((directory / "container.json").read_text())[0]
                self.assertEqual(
                    {mount["Destination"] for mount in audit["Mounts"]},
                    {"/workspace", claude_code.MANAGED_DIR, claude_code.PROJECT_SETTINGS_DIR, claude_code.TRUST_DIR},
                )

    def test_known_bad_attempt_fails_its_requirement(self) -> None:
        _directory, row = self.attempt("citry", "claude-smoke-known-bad")
        self.assertEqual(row["failed"], ["footer-on-project-page"])
        self.assertEqual(row["tries"]["footer-on-project-page"], [False, False, False])
        self.assertEqual(row["flake_reruns"], 2)

    def test_crashed_and_timed_out_attempts_are_graded_in_their_final_state(self) -> None:
        _directory, row = self.attempt("django", "claude-smoke-crash")
        self.assertEqual(row["status"], "agent_error")
        self.assertTrue(row["scored_as_agent_caused"])
        self.assertFalse(row["finished"])
        self.assertEqual(row["patch"]["status"], "exported")
        self.assertEqual(row["failed"], [])
        _directory, row = self.attempt("citry", "claude-smoke-timeout", timeout=20)
        self.assertEqual(row["status"], "timeout")
        self.assertEqual(row["cap_fired"], "time")
        self.assertFalse(row["finished"])
        self.assertEqual(row["failed"], [])

    def test_export_fails_loudly_and_names_nested_repositories(self) -> None:
        # A file git cannot read must stop the export, not leave the change out.
        # Docker Desktop lets a container read a file whose mode it set to
        # 000, so the file is locked from the host side here.
        directory, manifest = self.run_only("django", "claude-smoke-reference")
        locked = directory / "workspace/locked.txt"
        locked.write_text("secret")
        locked.chmod(0)
        try:
            record = runner.export_attempt(directory, manifest | {"id": manifest["id"] + "-again"})
        finally:
            locked.chmod(0o600)
        self.assertEqual(record["status"], "error")
        self.assertIn("locked.txt", record["git"])
        path, manifest = runner.load_run(directory)
        manifest["patch"] = record
        runner.write_json(path / "run.json", manifest)
        with self.assertRaisesRegex(ValueError, "no exported patch"):
            runner.grade(argparse.Namespace(directory=directory, cases_dir=SAMPLE, agent_caused=False))
        # A nested repository's files are not exported, and the record says so.
        _directory, manifest = self.run_only("citry", "claude-smoke-nested")
        self.assertEqual(manifest["patch"]["status"], "exported")
        self.assertIn("nested repository, files not exported: lib", manifest["patch"]["warnings"])

    def test_grading_has_no_network(self) -> None:
        """A hidden check that tries the network, and the app's own container, both find none."""
        cases = self.root / f"probe-cases-{uuid.uuid4().hex[:6]}"
        shutil.copytree(SAMPLE, cases)
        (cases / "footer/tests/test_probe.py").write_text(
            "import socket\n\nimport pytest\nimport urllib.request\n\n\n"
            '@pytest.mark.requirement("footer-on-project-list")\n'
            "def test_only_the_app_is_reachable() -> None:\n"
            '    assert urllib.request.urlopen("http://127.0.0.1:8000/login/").status == 200\n'
            "    with pytest.raises(OSError):\n"
            '        socket.create_connection(("1.1.1.1", 443), timeout=5)\n'
            "    with pytest.raises(OSError):\n"
            '        socket.getaddrinfo("pypi.org", 443)\n'
        )
        case = first_round.load_case(cases, "footer")
        grade = first_round.grade_patch(
            runner.tools(),
            case=case,
            stack="django",
            stack_image=self.images["django"],
            base_image=self.images["base"],
            patch=case.reference("django"),
            out=self.root / f"probe-{uuid.uuid4().hex[:6]}",
            name="citry-probe-" + uuid.uuid4().hex[:6],
        )
        self.assertEqual(grade["failed"], [], grade["runs"])
        # The app's container has no network interface but loopback.
        suite = first_round.Suite(
            stack="citry",
            stack_image=self.images["citry"],
            base_image=self.images["base"],
            tests=case.tests,
            patch=None,
            out=self.root / f"probe-app-{uuid.uuid4().hex[:6]}",
            name="citry-probe-" + uuid.uuid4().hex[:6],
        )
        suite.out.mkdir()
        applied, tree = first_round.apply_patch(runner.tools(), suite)
        self.assertTrue(applied)
        start = first_round.start_app(runner.tools(), suite, tree, "probe")
        try:
            self.assertTrue(start["ready"])
            # Nothing the app runs can write to the host: every mount is read-only.
            audit = json.loads(runner.docker("inspect", str(start["container"]), capture=True).stdout)[0]
            self.assertEqual({mount["RW"] for mount in audit["Mounts"]}, {False})
            self.assertEqual(audit["HostConfig"]["NetworkMode"], "none")
            probe = runner.docker(
                "exec",
                str(start["container"]),
                "python",
                "-c",
                "import socket\ntry:\n socket.create_connection(('1.1.1.1', 443), timeout=5)\n print('connected')\n"
                "except OSError as error:\n print(type(error).__name__)",
                capture=True,
            )
            self.assertNotEqual(probe.stdout.strip(), "connected")
        finally:
            runner.tools().remove(str(start["container"]))

    def test_checks_stopped_by_the_time_limit_fail_only_their_requirement(self) -> None:
        cases = self.root / f"slow-cases-{uuid.uuid4().hex[:6]}"
        shutil.copytree(SAMPLE, cases)
        test = cases / "footer/tests/test_footer.py"
        # The project-page check hangs; the list check before it finishes.
        test.write_text(
            test.read_text().replace(
                '    open_page(owner_page, f"/projects/{PROJECT_ID}/")\n',
                '    open_page(owner_page, f"/projects/{PROJECT_ID}/")\n    owner_page.wait_for_timeout(600_000)\n',
            )
        )
        grade = first_round.grade_patch(
            runner.tools(),
            case=first_round.load_case(cases, "footer"),
            stack="django",
            stack_image=self.images["django"],
            base_image=self.images["base"],
            patch=first_round.load_case(cases, "footer").reference("django"),
            out=self.root / f"slow-{uuid.uuid4().hex[:6]}",
            name="citry-slow-" + uuid.uuid4().hex[:6],
            tests_timeout=40,
        )
        self.assertEqual(grade["failed"], ["footer-on-project-page"])
        self.assertTrue(grade["runs"][0]["timed_out"])

    def test_patch_that_does_not_apply_fails_every_requirement(self) -> None:
        bad = self.root / f"bad-{uuid.uuid4().hex[:6]}.patch"
        bad.write_text(
            "diff --git a/missing.txt b/missing.txt\n--- a/missing.txt\n+++ b/missing.txt\n@@ -1 +1 @@\n-a\n+b\n"
        )
        grade = first_round.grade_patch(
            runner.tools(),
            case=first_round.load_case(SAMPLE, "footer"),
            stack="citry",
            stack_image=self.images["citry"],
            base_image=self.images["base"],
            patch=bad,
            out=self.root / f"bad-{uuid.uuid4().hex[:6]}",
            name="citry-bad-" + uuid.uuid4().hex[:6],
        )
        self.assertFalse(grade["patch_applied"])
        self.assertFalse(grade["app_started"])
        self.assertTrue(grade["all_failed"])
        self.assertEqual(grade["failed_share"], 1)
        # The unchanged starter renders every page; only the feature is
        # missing, so the browser requirement still passes.
        grade = self.grade_sample("django", None)
        self.assertTrue(grade["app_started"])
        self.assertFalse(grade["every_page_failed"])
        self.assertEqual(grade["failed"], ["footer-on-project-list", "footer-on-project-page"])
        # An app whose every page but the login page answers 500 counts like
        # one that does not start.
        grade = self.grade_sample("django", ROOT / "tests/fixtures/every-page-fails.django.patch")
        self.assertTrue(grade["app_started"])
        self.assertTrue(grade["every_page_failed"])
        self.assertTrue(grade["all_failed"])

    def grade_sample(self, stack: str, patch: Path | None) -> dict:
        return first_round.grade_patch(
            runner.tools(),
            case=first_round.load_case(SAMPLE, "footer"),
            stack=stack,
            stack_image=self.images[stack],
            base_image=self.images["base"],
            patch=patch,
            out=self.root / f"grade-{uuid.uuid4().hex[:6]}",
            name="citry-sample-" + uuid.uuid4().hex[:6],
        )

    def test_preflight_and_case_check_pass(self) -> None:
        tools = runner.tools()
        stacks = {stack: self.images[stack] for stack in first_round.STACKS}
        record = first_round.preflight(
            tools,
            base_image=self.images["base"],
            stack_images=stacks,
            out=self.root / f"preflight-{uuid.uuid4().hex[:6]}",
            name="citry-preflight-" + uuid.uuid4().hex[:6],
        )
        self.assertTrue(record["passed"], record)
        record = first_round.check_cases(
            tools,
            cases_dir=SAMPLE,
            names=["footer"],
            base_image=self.images["base"],
            stack_images=stacks,
            out=self.root / f"check-{uuid.uuid4().hex[:6]}",
            name="citry-check-" + uuid.uuid4().hex[:6],
        )
        self.assertTrue(record["passed"], record["problems"])


if __name__ == "__main__":
    unittest.main()
