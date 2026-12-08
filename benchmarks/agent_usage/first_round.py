"""
The first round's images, workspace, prompt, batch order, grading and checks.

The first round (docs/design/ai_development_benchmarks.md, "First round")
gives Claude Code one of two starter apps (the same small Django app, built
once with Django templates and once with Citry), asks it for a feature, and
counts the hidden requirements its change breaks. A requirement is one
behaviour the task asks for; each hidden browser check proves one. run.py
calls these pieces from its commands:

- the images: one shared base layer and one image per stack (`build_stacks`);
- the agent's workspace, a copy of its stack's starter, and the one prompt
  both stacks share;
- the order of a batch: blocks that hold both stacks of one task, shuffled
  with a fixed seed;
- the private case directories that hold each task's hidden checks and the
  patches that prove them;
- grading: export the agent's change as a patch, apply it to a clean copy of
  the starter, start the app with the starter's own `start.sh`, wait until
  it answers, and run the hidden checks with no network. A requirement that
  fails is run twice more and fails when it failed in 2 of 3 tries (the
  design's rule for flaky requirements);
- the checks that run before any attempt (`preflight`, `check_cases`).

Docker calls go through the `Tools` object run.py passes in, so the pure
parts can be tested without Docker.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT.parents[1]
STARTERS = ROOT / "starters"
STACKS: tuple[str, ...] = ("django", "citry")
STACK_IMAGE_CONTEXT = ROOT / "stack_image"
PROMPT_TEMPLATE = ROOT / "first_round_prompt.md"
GRADER_PLUGIN = ROOT / "first_round_grader"
SAMPLE_CASES = ROOT / "sample_cases"

BASE_IMAGE = "citry-agent-eval-base:local"
STACK_IMAGES = {stack: f"citry-agent-eval-{stack}:local" for stack in STACKS}

# The design fixes 25 minutes per attempt.
TIME_CAP_SECONDS = 25 * 60
# The requirement every task has besides its own: no uncaught browser error
# (Playwright's `pageerror`) on any page the hidden checks open.
BROWSER_ERRORS = "no-uncaught-browser-errors"
# A failed requirement is checked twice more and fails if it fails in 2 of 3.
FLAKE_TRIES = 3
FAILS_NEEDED = 2
# How many fresh starts an app gets to answer before it counts as not
# started, so one slow start on a busy machine does not fail every
# requirement. Separate from FLAKE_TRIES: changing one must not move the other.
START_ATTEMPTS = 3
# The app counts as started once /login/ answers 200. The same limit holds on
# both sides; a starter starts in a few seconds, so this leaves room for a
# slow machine without letting a hung app stall the batch.
READY_TIMEOUT_SECONDS = 120
READY_PATH = "/login/"
# A page load answered with this status or higher failed.
HTTP_ERROR = 400
APP_PORT = 8000
# The CPU share check-cases grades every reference patch with a second time,
# to show that the hidden checks still pass on a slow machine.
SLOW_CPUS = "0.5"
# One run of the hidden checks may take this long before it is stopped. The
# checks that finished keep their results; every requirement without a
# result counts as failed.
TESTS_TIMEOUT_SECONDS = 900
# Names a task directory or a requirement may use.
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
# Words the shared prompt must not contain, so it names no framework.
FRAMEWORK_WORDS = ("citry", "django", "htmx", "alpine", "vue", "jinja", "react")


# --- Images ------------------------------------------------------------------


def lock_pins(path: Path) -> dict[str, str]:
    """Read `name==version` lines from a requirements file, ignoring comments."""
    pins = {}
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if "==" in line:
            name, version = line.split("==", 1)
            pins[name.strip().lower()] = version.strip()
    return pins


def shared_pins() -> dict[str, str]:
    """The packages both starters pin at the same version; the base layer holds them."""
    locks = [lock_pins(STARTERS / stack / "requirements.lock") for stack in STACKS]
    first, *others = locks
    return {name: version for name, version in sorted(first.items()) if all(o.get(name) == version for o in others)}


def write_build_context(target: Path) -> None:
    """
    Fill an empty directory with exactly the files the stack images build from.

    Building from a temporary directory keeps the checkout, the starters'
    code and every case out of the images: only package pins enter them.
    """
    for name in ("Dockerfile", "record_versions.py"):
        shutil.copy2(STACK_IMAGE_CONTEXT / name, target / name)
    shared = "".join(f"{name}=={version}\n" for name, version in shared_pins().items())
    (target / "shared-requirements.txt").write_text(
        "# Generated by run.py build: the pins both starters' requirements.lock share.\n" + shared
    )
    # The grader's own pins, plus a constraint file, so any package it shares
    # with the starters gets the starters' version.
    grader = (STARTERS / "acceptance/requirements.txt").read_text()
    (target / "grader-requirements.txt").write_text(grader + "-c shared-requirements.txt\n")
    for stack in STACKS:
        shutil.copy2(STARTERS / stack / "requirements.lock", target / f"{stack}.lock")


def build_stacks(docker: Callable[..., subprocess.CompletedProcess], base: str, images: dict[str, str]) -> None:
    """Build the base image and one image per stack from a fresh context."""
    with tempfile.TemporaryDirectory(prefix="citry-stack-image-") as temporary:
        context = Path(temporary)
        write_build_context(context)
        docker("build", "--target", "base", "-t", base, str(context))
        for stack in STACKS:
            docker("build", "--target", stack, "-t", images[stack], str(context))


# --- Hashes ------------------------------------------------------------------


def tree_hash(path: Path) -> str:
    """Hash a directory by relative names and contents, refusing symbolic links."""
    result = hashlib.sha256()
    for file in sorted(path.rglob("*")):
        if file.is_symlink():
            raise ValueError(f"Input contains a symbolic link: {file}")
        if file.is_file() and not any(part in {"__pycache__", ".pytest_cache", ".ruff_cache"} for part in file.parts):
            result.update(file.relative_to(path).as_posix().encode() + b"\0")
            result.update(file.read_bytes())
    return result.hexdigest()


def grader_hash() -> str:
    """Hash the code that grades an attempt, so a record says which grader scored it."""
    result = hashlib.sha256()
    result.update(Path(__file__).read_bytes())
    result.update(tree_hash(GRADER_PLUGIN).encode())
    return result.hexdigest()


# --- Workspace and prompt ----------------------------------------------------


def starter_files(stack: str) -> list[str]:
    """
    List the starter's files as git tracks them.

    A maintainer who ran start.sh or the tests in the checkout leaves a
    database and caches behind; copying only tracked files keeps those out
    of the agent's workspace and of the clean copy grading starts from.
    """
    if stack not in STACKS:
        raise ValueError(f"Unknown stack {stack!r}; use one of: {', '.join(STACKS)}")
    listed = subprocess.run(
        ["git", "-C", str(STARTERS / stack), "ls-files", "-z", "--", "."],  # noqa: S607 - the host's git
        check=True,
        capture_output=True,
    ).stdout.decode()
    files = [name for name in listed.split("\0") if name]
    if "start.sh" not in files or "AGENTS.md" not in files:
        raise ValueError(f"{STARTERS / stack} is not a starter: start.sh or AGENTS.md is not tracked")
    return files


def copy_starter(stack: str, target: Path) -> None:
    """Copy the starter's tracked files, with their modes, into a new directory."""
    source = STARTERS / stack
    target.mkdir(parents=True)
    for name in starter_files(stack):
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Starter file is not a regular file: {path}")
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target / name)


def framework_words(text: str) -> list[str]:
    """Return the framework names a text mentions, as whole words in any case."""
    return [word for word in FRAMEWORK_WORDS if re.search(rf"\b{word}\b", text, flags=re.IGNORECASE)]


def prompt_text(task: str, timeout_seconds: int) -> str:
    """Build the one prompt both stacks get: the fixed instructions, then the task."""
    template = PROMPT_TEMPLATE.read_text().strip()
    minutes = max(1, timeout_seconds // 60)
    return template.replace("{minutes}", str(minutes)) + "\n\n" + task.strip() + "\n"


# --- Cases -------------------------------------------------------------------


@dataclass(frozen=True)
class KnownBad:
    """A patch the hidden checks must reject, and the requirements it must fail."""

    patch: Path
    must_fail: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    """One task's private directory, read and checked."""

    name: str
    directory: Path
    task: str
    requirements: dict[str, str]
    groups: tuple[tuple[str, ...], ...]
    known_bad: dict[str, tuple[KnownBad, ...]]
    sha256: str

    @property
    def tests(self) -> Path:
        return self.directory / "tests"

    def reference(self, stack: str) -> Path:
        return self.directory / "reference" / f"{stack}.patch"

    def requirement_ids(self) -> list[str]:
        """Every requirement the grader scores: the task's own, then the browser-error one."""
        return [*self.requirements, BROWSER_ERRORS]


def case_names(cases_dir: Path) -> list[str]:
    """The task directories under a case directory, in name order."""
    return sorted(path.name for path in cases_dir.iterdir() if (path / "case.json").is_file())


def load_case(cases_dir: Path, name: str) -> Case:
    """Read one task directory and refuse anything the layout in the README does not allow."""
    if not NAME.fullmatch(name):
        raise ValueError(f"Task name {name!r} must be lower-case letters, digits and hyphens")
    directory = (cases_dir / name).resolve()
    sha256 = tree_hash(directory)  # also refuses symbolic links anywhere in the case
    config = json.loads((directory / "case.json").read_text())
    if not isinstance(config, dict) or set(config) - {"requirements", "groups", "known_bad"}:
        raise ValueError(f"{name}/case.json may hold only requirements, groups and known_bad")
    requirements = config.get("requirements")
    if not isinstance(requirements, dict) or not requirements:
        raise ValueError(f"{name}/case.json must list at least one requirement")
    for requirement, text in requirements.items():
        if not NAME.fullmatch(requirement) or requirement == BROWSER_ERRORS or not isinstance(text, str):
            raise ValueError(f"{name}: bad requirement {requirement!r}")
    known = set(requirements) | {BROWSER_ERRORS}
    groups = tuple(tuple(group) for group in config.get("groups", []))
    grouped = [requirement for group in groups for requirement in group]
    if any(requirement not in known for requirement in grouped) or len(grouped) != len(set(grouped)):
        raise ValueError(f"{name}: a group names an unknown requirement or one already in another group")
    known_bad: dict[str, tuple[KnownBad, ...]] = {}
    for stack in STACKS:
        entries = []
        for entry in config.get("known_bad", {}).get(stack, []):
            patch = (directory / entry["patch"]).resolve()
            must_fail = tuple(entry["must_fail"])
            if not patch.is_relative_to(directory) or not patch.is_file():
                raise ValueError(f"{name}: known-bad patch {entry['patch']!r} is missing")
            if not must_fail or any(requirement not in known for requirement in must_fail):
                raise ValueError(f"{name}: known-bad patch {entry['patch']!r} must name requirements it fails")
            entries.append(KnownBad(patch, must_fail))
        if not entries:
            raise ValueError(f"{name}: needs at least one known-bad patch for {stack}")
        known_bad[stack] = tuple(entries)
    task = (directory / "task.md").read_text()
    if framework_words(task):
        # Both stacks get the same task text, so it must not name either one.
        raise ValueError(f"{name}/task.md names a framework: {', '.join(framework_words(task))}")
    case = Case(
        name=name,
        directory=directory,
        task=task,
        requirements=dict(requirements),
        groups=groups,
        known_bad=known_bad,
        sha256=sha256,
    )
    for stack in STACKS:
        if not case.reference(stack).is_file():
            raise ValueError(f"{name}: reference/{stack}.patch is missing")
    if not any(case.tests.glob("test_*.py")):
        raise ValueError(f"{name}: tests/ holds no test_*.py file")
    return case


# --- Order of a batch ----------------------------------------------------------


def block_order(tasks: Iterable[str], attempts: int, seed: int) -> list[list[dict[str, object]]]:
    """
    Order a batch in blocks that each hold both stacks of one task.

    The design asks for a shuffle with a fixed seed in such blocks, so the two
    sides of a task run close in time and a change in the model service hits
    both. The order of the stacks inside each block is shuffled too, so
    neither stack always runs first.
    """
    if attempts <= 0:
        raise ValueError("attempts per task must be positive")
    rng = random.Random(seed)  # noqa: S311 - a reproducible order, not a secret
    blocks = [
        [{"task": task, "stack": stack, "repetition": repetition} for stack in STACKS]
        for task in tasks
        for repetition in range(1, attempts + 1)
    ]
    rng.shuffle(blocks)
    for block in blocks:
        rng.shuffle(block)
    return blocks


# --- Scoring -------------------------------------------------------------------


class GraderError(ValueError):
    """The hidden checks themselves are broken; the attempt is not scored."""


def requirement_outcomes(report: dict, case: Case, *, full_run: bool) -> dict[str, bool]:
    """
    Turn one run's report into pass (True) or fail (False) per requirement.

    A requirement passes when every check marked with it passed; a check the
    time limit stopped before it finished has not passed. The browser
    requirement passes when at least one check finished and none saw an
    uncaught browser error. On the first, full run every requirement must
    have at least one check; a rerun holds only the checks it reran, and only
    those requirements are read.
    """
    if not report.get("found", True):
        # The plugin writes a report as soon as the checks are collected, so
        # no report means pytest itself did not start: a harness failure.
        raise GraderError("the hidden checks wrote no report; see output.log in the grade directory")
    if report.get("collection_errors"):
        raise GraderError("the hidden checks did not load: " + "; ".join(report["collection_errors"])[:2000])
    checks = report.get("checks", {})
    outcomes: dict[str, bool] = {}
    seen: set[str] = set()
    browser_errors = False
    finished = 0
    for nodeid, check in checks.items():
        requirement = check.get("requirement")
        if check.get("page_errors"):
            browser_errors = True
        if nodeid == "<outside a check>":
            continue
        if requirement not in case.requirements:
            raise GraderError(
                f"{nodeid} must carry exactly one requirement marker from case.json, not {requirement!r}"
            )
        if "teardown" in check.get("phases", {}):
            finished += 1
        seen.add(requirement)
        outcomes[requirement] = outcomes.get(requirement, True) and bool(check.get("passed"))
    if full_run:
        missing = sorted(set(case.requirements) - seen)
        if missing:
            raise GraderError(f"no check covers: {', '.join(missing)}")
    # A run in which no check finished saw no page at all, so it cannot show
    # that the pages are free of errors.
    outcomes[BROWSER_ERRORS] = finished > 0 and not browser_errors
    return outcomes


def every_page_failed(report: dict) -> bool:
    """
    Tell whether every page the first run loaded failed, apart from the login page.

    The design scores such an app like one that does not start. The login
    page is left out because it answered before the checks began, and a
    run that loaded no other page at all does not count: there is nothing
    to judge it by.
    """
    statuses = [
        page["status"]
        for check in report.get("checks", {}).values()
        for page in check.get("pages", [])
        if page.get("path") != READY_PATH
    ]
    return bool(statuses) and all(status >= HTTP_ERROR for status in statuses)


def checks_for(report: dict, requirements: set[str]) -> list[str]:
    """The checks to run again for these failed requirements."""
    rerun = []
    for nodeid, check in report.get("checks", {}).items():
        if nodeid == "<outside a check>":
            continue
        # A failed browser requirement reruns the checks that saw the errors.
        if check.get("requirement") in requirements or (BROWSER_ERRORS in requirements and check.get("page_errors")):
            rerun.append(nodeid)
    return rerun


def final_results(tries: dict[str, list[bool]]) -> dict[str, dict[str, object]]:
    """Apply the flake rule: a requirement fails when it failed in at least 2 of its tries."""
    results = {}
    for requirement, outcomes in tries.items():
        failures = outcomes.count(False)
        results[requirement] = {
            "passed": failures == 0 or (len(outcomes) == FLAKE_TRIES and failures < FAILS_NEEDED),
            "tries": outcomes,
            # Flaky: it both passed and failed across its tries.
            "flaky": 0 < failures < len(outcomes),
        }
    return results


def failed_units(results: dict[str, dict[str, object]], case: Case) -> tuple[int, int]:
    """
    Count the task's failed requirements and all of them, with each group counted once.

    Requirements that share one root cause are grouped before any run; a
    group fails when any requirement in it failed. The analysis script
    divides these two whole numbers itself, so its thresholds are exact.
    """
    grouped = {requirement for group in case.groups for requirement in group}
    units = [list(group) for group in case.groups] + [[r] for r in case.requirement_ids() if r not in grouped]
    failed = sum(1 for unit in units if any(not results[r]["passed"] for r in unit))
    return failed, len(units)


def failed_share(results: dict[str, dict[str, object]], case: Case) -> float:
    """The share of the task's requirements that failed, rounded for reading."""
    failed_count, unit_count = failed_units(results, case)
    return round(failed_count / unit_count, 6)


# --- Docker ------------------------------------------------------------------


@dataclass(frozen=True)
class Tools:
    """
    The Docker command and the container limits run.py uses for trials.

    run.py passes these in, so this module does not import run.py and
    grading containers get the same limits as the agent's container.
    """

    executable: str
    limits: Callable[[], list[str]]
    bind: Callable[..., list[str]]

    def docker(self, *args: str, capture: bool = False, check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run([self.executable, *args], check=False, text=True, capture_output=capture)
        if check and result.returncode != 0:
            # Docker's own message says why (a name in use, a missing image),
            # which a bare exit status does not.
            detail = (result.stderr or "").strip()[-1000:] if capture else ""
            raise subprocess.CalledProcessError(result.returncode, [self.executable, args[0]], stderr=detail)
        return result

    def remove(self, name: str) -> None:
        """Remove a container that may or may not exist."""
        self.docker("rm", "-f", name, capture=True, check=False)

    def container_limits(self, cpus: str | None = None) -> list[str]:
        """The trial's resource limits, with the CPU share replaced when one is given."""
        values = self.limits()
        if cpus is None:
            return values
        # Grading with fewer CPUs checks that the hidden checks still pass on a
        # slow machine, as the design asks of each side's reference patch.
        return [value for value in values if not value.startswith("--cpus")] + [f"--cpus={cpus}"]


def check_starter(copy: Path, expected: str | None) -> None:
    """Refuse a starter that changed in the checkout since the attempt was prepared."""
    if expected is not None and tree_hash(copy) != expected:
        raise ValueError(
            "The starter in this checkout differs from the one the attempt started from; "
            "grade from the checkout the attempt was prepared in"
        )


def export_patch(
    tools: Tools,
    image: str,
    workspace: Path,
    stack: str,
    out: Path,
    name: str,
    starter_sha256: str | None = None,
) -> dict[str, object]:
    """
    Export the agent's final workspace as one patch against the clean starter.

    Runs in a container with no network, from the attempt's own stack image,
    so the host never runs git on files the agent controlled. Writes
    changes.patch, files.txt and export-warnings.log into `out`.
    """
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="citry-starter-") as temporary:
        starter = Path(temporary) / "starter"
        copy_starter(stack, starter)
        check_starter(starter, starter_sha256)
        tools.docker(
            "run",
            "--rm",
            "--name",
            name,
            "--network=none",
            *tools.container_limits(),
            *tools.bind(starter, "/starter", readonly=True),
            *tools.bind(workspace, "/submission", readonly=True),
            *tools.bind(GRADER_PLUGIN, "/grader", readonly=True),
            *tools.bind(out, "/out"),
            image,
            "/grader/export_patch.sh",
            capture=True,
        )
    patch = out / "changes.patch"
    data = patch.read_bytes()
    warnings = (out / "export-warnings.log").read_text(errors="replace").strip()
    return {
        "status": "exported",
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "files": len((out / "files.txt").read_text().splitlines()),
        "warnings": warnings[:2000],
    }


@dataclass
class Suite:
    """The settings for starting an app and running a test suite against it."""

    stack: str
    stack_image: str
    base_image: str
    tests: Path
    patch: Path | None
    out: Path
    name: str
    cpus: str | None = None
    static_probe: str | None = None
    # Watch dialogs and page errors (the hidden checks); the acceptance suite
    # does both itself.
    watch: bool = True
    timeout: int = TESTS_TIMEOUT_SECONDS
    # The starter's hash when the attempt was prepared, if there was one.
    starter_sha256: str | None = None


def container_state(tools: Tools, name: str) -> str:
    result = tools.docker("inspect", "--format", "{{.State.Status}}", name, capture=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else "missing"


def wait_ready(tools: Tools, name: str, timeout: int = READY_TIMEOUT_SECONDS) -> tuple[bool, float]:
    """
    Wait until the app answers HTTP 200 on /login/, or give up.

    The probe runs inside the app's container, the only place the app is
    reachable, and stops early when the app's process has exited.
    """
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if container_state(tools, name) != "running":
            return False, round(time.monotonic() - started, 3)
        probe = tools.docker(
            "exec",
            name,
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "--max-time",
            "5",
            f"http://127.0.0.1:{APP_PORT}{READY_PATH}",
            capture=True,
            check=False,
        )
        if probe.stdout.strip() == "200":
            return True, round(time.monotonic() - started, 3)
        time.sleep(0.5)
    return False, round(time.monotonic() - started, 3)


def apply_patch(tools: Tools, suite: Suite) -> tuple[bool, Path]:
    """
    Build the tree the app is graded from: a clean starter copy with the patch applied.

    A separate container does this with git alone, before any of the
    agent's code runs, so the app's own containers need no writable mount
    from the host. Returns whether the patch applied, and the tree.
    """
    work = suite.out / "apply"
    work.mkdir(parents=True)
    starter = work / "starter"
    copy_starter(suite.stack, starter)
    check_starter(starter, suite.starter_sha256)
    patch_dir = work / "patch"
    patch_dir.mkdir()
    (patch_dir / "changes.patch").write_bytes(suite.patch.read_bytes() if suite.patch else b"")
    applied = work / "tree"
    applied.mkdir()
    result = tools.docker(
        "run",
        "--rm",
        "--name",
        f"{suite.name}-apply",
        "--network=none",
        *tools.container_limits(),
        *tools.bind(starter, "/starter", readonly=True),
        *tools.bind(patch_dir, "/patch", readonly=True),
        *tools.bind(GRADER_PLUGIN, "/grader", readonly=True),
        *tools.bind(applied, "/applied"),
        *(["-e", f"STATIC_PROBE={suite.static_probe}"] if suite.static_probe else []),
        suite.stack_image,
        "/grader/apply_patch.sh",
        capture=True,
        check=False,
    )
    (work / "apply.log").write_text(((result.stdout or "") + (result.stderr or ""))[-20000:])
    if result.returncode not in (0, 97):
        raise ValueError(f"Building the app's tree failed in Docker (exit {result.returncode}); see {work}/apply.log")
    return result.returncode == 0, applied


def start_app(tools: Tools, suite: Suite, tree: Path, label: str) -> dict[str, object]:
    """
    Start the app once from the patched tree and wait until it answers.

    The container has no network at all; the test container later shares
    its network, which holds only the loopback interface.
    """
    name = f"{suite.name}-{label}-app"
    tools.docker(
        "run",
        "-d",
        "--name",
        name,
        "--network=none",
        *tools.container_limits(suite.cpus),
        *tools.bind(tree, "/app-src", readonly=True),
        *tools.bind(GRADER_PLUGIN, "/grader", readonly=True),
        "-e",
        f"PORT={APP_PORT}",
        suite.stack_image,
        "/grader/app_entry.sh",
        capture=True,
    )
    try:
        ready, seconds = wait_ready(tools, name)
    except BaseException:
        # Ctrl-C or a Docker failure while waiting must not leave the app running.
        tools.remove(name)
        raise
    return {"container": name, "ready": ready, "ready_seconds": seconds}


def save_app_log(tools: Tools, name: str, target: Path) -> None:
    # The app writes these logs, so only the end is kept: an app that prints
    # without stop cannot fill the host's memory or disk.
    logs = tools.docker("logs", "--tail", "2000", name, capture=True, check=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(((logs.stdout or "") + (logs.stderr or ""))[-1_000_000:], errors="replace")


def run_tests(tools: Tools, suite: Suite, app: str, label: str, targets: list[str]) -> dict:
    """Run the suite (or some of its checks) against the running app; return the plugin's report."""
    results = suite.out / label / "results"
    results.mkdir(parents=True)
    name = f"{suite.name}-{label}-tests"
    command = [
        tools.executable,
        "run",
        "--rm",
        "--name",
        name,
        # Join the app's network namespace: its loopback is the only network.
        f"--network=container:{app}",
        *tools.container_limits(suite.cpus),
        *tools.bind(suite.tests, "/hidden", readonly=True),
        *tools.bind(GRADER_PLUGIN, "/grader", readonly=True),
        *tools.bind(results, "/results"),
        "-e",
        f"BASE_URL=http://127.0.0.1:{APP_PORT}",
        "-e",
        "GRADER_REPORT=/results/report.json",
        "-e",
        f"GRADER_WATCH={'1' if suite.watch else '0'}",
        # The acceptance suite reads the name of the static file the apply
        # step added before the app started.
        *(["-e", f"STATIC_PROBE={suite.static_probe}"] if suite.static_probe else []),
        "-w",
        "/tmp",  # noqa: S108 - the container's own in-memory /tmp
        suite.base_image,
        "/opt/grader/bin/python",
        "-I",
        "/grader/run_tests.py",
        "-c",
        "/dev/null",
        "--rootdir=/hidden",
        "--confcutdir=/hidden",
        "-p",
        "no:cacheprovider",
        "-q",
        "--output=/tmp/playwright-output",
        *(["/hidden/" + target for target in targets] if targets else ["/hidden"]),
    ]
    started = time.monotonic()
    timed_out = False
    try:
        with (results / "output.log").open("w") as output:
            subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=suite.timeout, check=False)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        tools.remove(name)
    report_path = results / "report.json"
    report: dict = {"checks": {}, "collection_errors": [], "found": False}
    # Only the grader's own container writes here, but a report is read only
    # when it is a small regular file.
    if report_path.is_file() and not report_path.is_symlink() and report_path.stat().st_size < 50_000_000:
        report = json.loads(report_path.read_text()) | {"found": True}
    report["timed_out"] = timed_out
    report["seconds"] = round(time.monotonic() - started, 3)
    return report


def run_once(
    tools: Tools, suite: Suite, tree: Path, label: str, targets: list[str]
) -> tuple[dict[str, object], dict | None]:
    """
    Start a fresh app, run the given checks, stop the app.

    The app gets up to START_ATTEMPTS starts to become ready, so one slow
    start on a busy machine does not count as an app that does not start; an
    app that never answers on any of them did not start, and the report is
    None.
    """
    start: dict[str, object] = {}
    for number in range(1, START_ATTEMPTS + 1):
        start = start_app(tools, suite, tree, f"{label}-start{number}")
        name = str(start["container"])
        try:
            if start["ready"]:
                return start | {"starts": number}, run_tests(tools, suite, name, label, targets)
        finally:
            save_app_log(tools, name, suite.out / f"{label}-start{number}" / "app.log")
            tools.remove(name)
    return start | {"starts": START_ATTEMPTS}, None


def grade_patch(
    tools: Tools,
    *,
    case: Case,
    stack: str,
    stack_image: str,
    base_image: str,
    patch: Path | None,
    out: Path,
    name: str,
    cpus: str | None = None,
    tests_timeout: int = TESTS_TIMEOUT_SECONDS,
    starter_sha256: str | None = None,
) -> dict[str, object]:
    """
    Grade one patch on one stack with a task's hidden checks.

    The first run holds every check. Each requirement that failed is run
    twice more, each time on a freshly started app, and fails when it failed
    in 2 of the 3 tries. A patch that does not apply, an app that never
    answers, or an app where every page but the login page failed fails
    every requirement.
    """
    out.mkdir(parents=True, exist_ok=False)
    suite = Suite(
        stack=stack,
        stack_image=stack_image,
        base_image=base_image,
        tests=case.tests,
        patch=patch,
        out=out,
        name=name,
        cpus=cpus,
        timeout=tests_timeout,
        starter_sha256=starter_sha256,
    )
    started = time.monotonic()
    requirements = case.requirement_ids()
    runs: list[dict[str, object]] = []
    record: dict[str, object] = {
        "case": case.name,
        "case_sha256": case.sha256,
        "stack": stack,
        "stack_image": stack_image,
        "base_image": base_image,
        "grader_sha256": grader_hash(),
        "patch_sha256": hashlib.sha256(patch.read_bytes()).hexdigest() if patch else None,
        "cpus": cpus,
        "runs": runs,
    }
    applied, tree = apply_patch(tools, suite)
    record["patch_applied"] = applied
    report = None
    if applied:
        first, report = run_once(tools, suite, tree, "try1", [])
        runs.append(run_summary(1, first, report))
    record["app_started"] = report is not None
    if report is None:
        # Nothing ran: every requirement failed, and there is nothing to rerun.
        tries = {requirement: [False] * FLAKE_TRIES for requirement in requirements}
    else:
        outcomes = requirement_outcomes(report, case, full_run=True)
        tries = {requirement: [outcomes[requirement]] for requirement in requirements}
        failed = {requirement for requirement, passed in outcomes.items() if not passed}
        targets = checks_for(report, failed)
        for number in range(2, FLAKE_TRIES + 1):
            if not failed:
                break
            again, rerun = run_once(tools, suite, tree, f"try{number}", targets)
            runs.append(run_summary(number, again, rerun))
            rerun_outcomes = requirement_outcomes(rerun, case, full_run=False) if rerun is not None else {}
            for requirement in failed:
                # A rerun whose app did not start counts as a failure of each
                # requirement it was to check.
                tries[requirement].append(rerun_outcomes.get(requirement, False))
    results = final_results(tries)
    record["every_page_failed"] = report is not None and every_page_failed(report)
    if record["every_page_failed"]:
        # The design scores an app "where every page fails" like one that
        # does not start: every requirement fails, including the browser
        # one, which a page that never rendered cannot have failed.
        results = {requirement: result | {"passed": False} for requirement, result in results.items()}
    failed_count, unit_count = failed_units(results, case)
    record.update(
        requirements=results,
        failed=sorted(requirement for requirement, result in results.items() if not result["passed"]),
        flaky=sorted(requirement for requirement, result in results.items() if result["flaky"]),
        flake_reruns=len(runs) - 1 if runs else 0,
        failed_share=failed_share(results, case),
        failed_units=failed_count,
        units=unit_count,
        all_failed=all(not result["passed"] for result in results.values()),
        seconds=round(time.monotonic() - started, 3),
    )
    return record


def run_summary(number: int, start: dict[str, object], report: dict | None) -> dict[str, object]:
    summary = {key: start.get(key) for key in ("ready", "ready_seconds", "starts")} | {"try": number}
    if report is not None:
        checks = report.get("checks", {})
        summary.update(
            checks=len(checks),
            passed=sum(1 for check in checks.values() if check.get("passed")),
            page_errors=sum(len(check.get("page_errors", [])) for check in checks.values()),
            timed_out=report.get("timed_out"),
            seconds=report.get("seconds"),
        )
    return summary


# --- Checks before any attempt ---------------------------------------------------


def run_in_base(tools: Tools, base_image: str, name: str, command: list[str], log: Path) -> bool:
    """Run one check over the starters directory in a container with no network."""
    with log.open("w") as output:
        result = subprocess.run(
            [
                tools.executable,
                "run",
                "--rm",
                "--name",
                name,
                "--network=none",
                *tools.container_limits(),
                *tools.bind(STARTERS, "/starters", readonly=True),
                "-w",
                "/tmp",  # noqa: S108 - the container's own in-memory /tmp
                base_image,
                *command,
            ],
            stdout=output,
            stderr=subprocess.STDOUT,
            check=False,
        )
    tools.remove(name)
    return result.returncode == 0


def preflight(tools: Tools, *, base_image: str, stack_images: dict[str, str], out: Path, name: str) -> dict:
    """
    Check both starters before a batch starts any attempt.

    1. The files both starters must share are byte for byte the same.
    2. The acceptance suite's code (starters/acceptance/, the browser tests
       every starter must pass) passes `ruff check` and `ruff format --check`.
    3. Each starter, started fresh with one new static file added, passes
       the acceptance suite.

    Returns a record whose "passed" is True only when all of these passed.
    """
    out.mkdir(parents=True, exist_ok=False)
    checks: dict[str, bool] = {}
    checks["shared_files"] = run_in_base(
        tools,
        base_image,
        f"{name}-shared",
        [
            "/opt/grader/bin/python",
            "-I",
            "-m",
            "pytest",
            "-q",
            "-c",
            "/starters/pytest.ini",
            "--rootdir=/starters",
            "/starters/test_shared_files.py",
        ],
        out / "shared-files.log",
    )
    checks["acceptance_lint"] = run_in_base(
        tools,
        base_image,
        f"{name}-lint",
        [
            "sh",
            "-c",
            "ruff check --no-cache /starters/acceptance && ruff format --check --no-cache /starters/acceptance",
        ],
        out / "acceptance-lint.log",
    )
    for stack in STACKS:
        suite = Suite(
            stack=stack,
            stack_image=stack_images[stack],
            base_image=base_image,
            tests=STARTERS / "acceptance",
            patch=None,
            out=out / f"acceptance-{stack}",
            name=f"{name}-{stack}",
            static_probe="acceptance-probe.txt",
            watch=False,
        )
        suite.out.mkdir()
        applied, tree = apply_patch(tools, suite)
        report = run_once(tools, suite, tree, "run", [])[1] if applied else None
        passed = (
            report is not None
            and not report.get("collection_errors")
            and not report.get("timed_out")
            and bool(report.get("checks"))
            and all(check.get("passed") for check in report["checks"].values())
        )
        checks[f"acceptance_{stack}"] = passed
    return {"passed": all(checks.values()), "checks": checks}


def starter_hashes() -> dict[str, str]:
    """Hash each starter's tracked files, as an attempt's workspace starts from them."""
    hashes = {}
    with tempfile.TemporaryDirectory(prefix="citry-starter-hash-") as temporary:
        for stack in STACKS:
            copy = Path(temporary) / stack
            copy_starter(stack, copy)
            hashes[stack] = tree_hash(copy)
    return hashes


def check_cases(
    tools: Tools,
    *,
    cases_dir: Path,
    names: list[str],
    base_image: str,
    stack_images: dict[str, str],
    out: Path,
    name: str,
    slow_cpus: str = SLOW_CPUS,
) -> dict:
    """
    Prove each task's hidden checks on its own patches before any attempt.

    Every reference patch must pass every requirement on its stack, both
    with the attempt's CPUs and again with `slow_cpus`, as the design asks,
    so that the waiting in the checks holds on a slow machine. A reference
    with a requirement that failed even once is a problem too: that check
    would fail attempts at random. Every known-bad patch must fail each
    requirement it names. The record holds the case, starter and image
    hashes, so a batch can refuse to start when one changed after this check.
    """
    out.mkdir(parents=True, exist_ok=False)
    results: dict[str, dict] = {}
    problems: list[str] = []

    def grade(case: Case, stack: str, patch: Path, label: str, cpus: str | None) -> dict[str, object]:
        return grade_patch(
            tools,
            case=case,
            stack=stack,
            stack_image=stack_images[stack],
            base_image=base_image,
            patch=patch,
            out=out / case.name / stack / label,
            name=f"{name}-{case.name}-{stack}-{label}",
            cpus=cpus,
        )

    for case_name in names:
        case = load_case(cases_dir, case_name)
        entry: dict[str, object] = {"sha256": case.sha256, "stacks": {}}
        for stack in STACKS:
            stack_entry: dict[str, object] = {}
            for label, cpus in (("reference", None), ("reference-slow", slow_cpus)):
                result = grade(case, stack, case.reference(stack), label, cpus)
                stack_entry[label] = {"failed": result["failed"], "flaky": result["flaky"]}
                if result["failed"] or result["flaky"]:
                    problems.append(
                        f"{case_name} {stack} {label} fails or is flaky: "
                        + ", ".join(sorted(set(result["failed"]) | set(result["flaky"])))
                    )
            known = []
            for index, bad in enumerate(case.known_bad[stack], start=1):
                result = grade(case, stack, bad.patch, f"known-bad-{index}", None)
                missed = [requirement for requirement in bad.must_fail if requirement not in result["failed"]]
                known.append(
                    {
                        "patch": bad.patch.relative_to(case.directory).as_posix(),
                        "must_fail": list(bad.must_fail),
                        "failed": result["failed"],
                        "missed": missed,
                    }
                )
                if missed:
                    problems.append(
                        f"{case_name} {stack} {bad.patch.name} passes what it must fail: {', '.join(missed)}"
                    )
            stack_entry["known_bad"] = known
            entry["stacks"][stack] = stack_entry
        results[case_name] = entry
    return {
        "passed": not problems,
        "problems": problems,
        "cases": results,
        "cases_dir": str(cases_dir.resolve()),
        "images": {"base": base_image, **stack_images},
        "starters": starter_hashes(),
        "grader_sha256": grader_hash(),
        "slow_cpus": slow_cpus,
    }
