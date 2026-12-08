"""Prepare isolated Citry application tasks and record Codex or Claude Code runs with Docker."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, TYPE_CHECKING

import claude_code
import first_round

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT.parents[1]
IMAGE = "citry-agent-eval:local"
PROXY_IMAGE = "citry-agent-eval-proxy:local"
# The first round's images: one shared base and one image per stack.
BASE_IMAGE = first_round.BASE_IMAGE
STACK_IMAGES = first_round.STACK_IMAGES
# A first-round attempt's run.json says so with this mode; every other run
# is a September-style case run.
FIRST_ROUND = "first-round"
AUTH_VOLUME = "citry-agent-eval-auth"
AGENTS = ("codex", "claude")
ARMS = ("homepage", "llms", "full", "guidance", "skill", "inline", "skill-auto")
# The skill arms install a Codex skill directory; Claude Code trials run with
# skills turned off, so only the arms that change the prompt apply to it.
CLAUDE_ARMS = ("homepage", "llms", "full", "guidance", "inline")
EFFORTS = {"codex": ("low", "medium", "high", "xhigh"), "claude": claude_code.EFFORTS}
CASES = ("cards", "browser", "events")
# The stack (the framework a case is written for) picks the documentation hosts
# a Claude Code trial may reach. Every current case uses Citry.
CASE_STACKS = {"cards": "citry", "browser": "citry", "events": "citry"}
# Statuses after which a batch carries on and the attempt is graded.
SCORED_STATUSES = ("completed", "timeout", "token_cap")
# The design counts a harness crash or a stopped harness as an
# infrastructure failure, so these are never scored.
INFRASTRUCTURE_STATUSES = ("harness_error", "preflight_error", "cleanup_error", "interrupted")
# Set when the person running a parallel batch presses Ctrl-C, so every
# running attempt stops its container.
STOP = threading.Event()
SKILL = ROOT / "treatments/citry-consumer/SKILL.md"
USER = f"{os.getuid() or 1000}:{os.getgid() or 1000}"
DOCKER = shutil.which("docker") or "docker"


def stamp() -> str:
    """Use UTC timestamps for comparing records from different machines."""
    return datetime.now(timezone.utc).isoformat()


def call(command: list[str], *, capture: bool = False, **kwargs: object) -> subprocess.CompletedProcess:
    """Run argument arrays so paths and prompts never become shell code."""
    return subprocess.run(command, check=True, text=True, capture_output=capture, **kwargs)


def docker(*args: str, capture: bool = False, **kwargs: object) -> subprocess.CompletedProcess:
    return call([DOCKER, *args], capture=capture, **kwargs)


def write_json(path: Path, value: object) -> None:
    # Exclusive creation prevents a submitted symlink from redirecting host writes.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".record-", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(value, indent=2) + "\n")
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_artifact(path: Path) -> str:
    """Read a stopped container's small regular report without following links."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 10_000_000:
        raise ValueError(f"Expected a small regular report: {path.name}")
    return path.read_text()


def tree_hash(path: Path) -> str:
    """Hash inputs by relative name and contents, without machine-specific paths."""
    result = hashlib.sha256()
    for file in sorted(path.rglob("*")):
        if file.is_symlink():
            raise ValueError(f"Input contains a symlink: {file}")
        if file.is_file() and not any(part in {"__pycache__", ".pytest_cache"} for part in file.parts):
            result.update(file.relative_to(path).as_posix().encode() + b"\0")
            result.update(file.read_bytes())
    return result.hexdigest()


def bind(path: Path, target: str, *, readonly: bool = False) -> list[str]:
    source = str(path.resolve())
    if "," in source:
        raise ValueError("Docker mount paths cannot contain commas")
    return ["--mount", f"type=bind,src={source},dst={target}" + (",readonly" if readonly else "")]


# The CPUs an attempt and its grading get; check-cases grades again with fewer.
TRIAL_CPUS = 2


def limits() -> list[str]:
    # Docker owns the execution boundary; no host socket or home is mounted.
    return [
        "--init",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=512",
        "--memory=4g",
        f"--cpus={TRIAL_CPUS}",
        "--shm-size=256m",
        "--read-only",
        "--tmpfs=/tmp:rw,exec,mode=1777",
        "--tmpfs=/home/agent:rw,exec,mode=1777",
        "--user",
        USER,
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
    ]


def skill_body() -> str:
    return SKILL.read_text().split("---", 2)[2].strip()


def prompt(case: str, arm: str, timeout: int) -> str:
    instructions = {
        "homepage": "Use https://citry.dev/.",
        "llms": "Use https://citry.dev/llms.txt.",
        "full": "Use https://citry.dev/llms-full.txt.",
        "guidance": "Use https://citry.dev/llms.txt to find the relevant documentation. Fetch the linked "
        "Markdown guides and API references for this task, check compatibility with the installed "
        "Citry version, and verify the implementation by running it.",
        "skill": "Use https://citry.dev/llms.txt. Use $citry-consumer for this task.",
        "inline": "Use https://citry.dev/llms.txt.\n\n" + skill_body(),
        "skill-auto": "Use https://citry.dev/llms.txt.",
    }
    return (
        (ROOT / "common.md").read_text().strip()
        + f"\n\nTime limit: {timeout} seconds.\n\n"
        + instructions[arm]
        + "\n\n"
        + (ROOT / "cases" / case / "task.md").read_text()
    )


def image_id(image: str) -> str:
    return docker("image", "inspect", image, "--format", "{{.Id}}", capture=True).stdout.strip()


def agent_code_hash() -> str:
    """Hash the harness files a Claude Code trial depends on besides run.py."""
    result = hashlib.sha256()
    for path in (ROOT / "claude_code.py", claude_code.ALLOWLIST, ROOT / "proxy/egress_addon.py"):
        result.update(path.name.encode() + b"\0" + path.read_bytes())
    return result.hexdigest()


def check_claude_options(args: argparse.Namespace) -> None:
    """Refuse Claude Code options before anything is written."""
    # A first-round attempt has no arm: both stacks get the one shared prompt.
    if getattr(args, "arm", None) is not None and args.arm not in CLAUDE_ARMS:
        raise ValueError(
            f"Arm {args.arm!r} installs a Codex skill, which Claude Code trials do not load. "
            f"Use one of: {', '.join(CLAUDE_ARMS)}"
        )
    if args.max_input_tokens <= 0 or args.max_output_tokens <= 0:
        raise ValueError("token caps must be positive")
    if not re.fullmatch(r"claude-[a-z0-9.-]+", args.model):
        # The start-event check compares the reported model with this value,
        # and an alias such as "sonnet" would not match the full name.
        raise ValueError(
            f"{args.model!r} is not a full Claude model name. The start-event check compares it with the "
            "model Claude Code reports, so an alias such as 'sonnet' fails. Use a name such as claude-sonnet-5-5"
        )


def prepare_claude(args: argparse.Namespace, directory: Path, stack: str) -> dict:
    """Write the trial's Claude Code configuration and return its manifest fields."""
    if (directory / "workspace/.claude").exists():
        # The trial hides this directory behind an empty read-only mount.
        raise ValueError("A Claude Code starter must not contain a .claude directory; put instructions in CLAUDE.md")
    (directory / "claude-project").mkdir()
    config = directory / "claude-config"
    config.mkdir()
    write_json(config / "managed-settings.json", claude_code.managed_settings(stack))
    write_json(config / "mcp.json", claude_code.mcp_config())
    return {
        "max_input_tokens": args.max_input_tokens,
        "max_output_tokens": args.max_output_tokens,
        "egress": claude_code.stack_hosts(stack),
        "proxy_image": image_id(args.proxy_image),
        "proxy_image_tag": args.proxy_image,
        "claude_config_sha256": tree_hash(config),
        "agent_code_sha256": agent_code_hash(),
    }


def prepare(args: argparse.Namespace) -> Path:
    """Copy only declared starter files into the directory visible to the agent."""
    if getattr(args, "stack", None):
        return prepare_first_round(args)
    if getattr(args, "case", None) not in CASES or getattr(args, "arm", None) not in ARMS:
        raise ValueError(
            "Give --case and --arm for a case run, or --stack, --cases-dir and --task for the first round"
        )
    # A case run keeps the September defaults; the first round sets its own.
    if getattr(args, "timeout", None) is None:
        args.timeout = 900
    if getattr(args, "max_input_tokens", None) is None:
        args.max_input_tokens = claude_code.DEFAULT_MAX_INPUT_TOKENS
    if getattr(args, "max_output_tokens", None) is None:
        args.max_output_tokens = claude_code.DEFAULT_MAX_OUTPUT_TOKENS
    if args.timeout <= 0:
        raise ValueError("timeout must be positive")
    agent = getattr(args, "agent", "codex")
    if args.effort not in EFFORTS[agent]:
        raise ValueError(f"{agent} effort must be one of {', '.join(EFFORTS[agent])}")
    if agent == "claude":
        check_claude_options(args)
    identifier = f"{args.case}-{args.arm}-{uuid.uuid4().hex[:10]}"
    directory = args.out.resolve() / identifier
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    workspace = directory / "workspace"
    shutil.copytree(ROOT / "cases" / args.case / "starter", workspace)
    if args.arm in {"skill", "skill-auto"}:
        target = workspace / ".agents/skills/citry-consumer"
        target.mkdir(parents=True)
        shutil.copy2(SKILL, target / "SKILL.md")
    text = prompt(args.case, args.arm, args.timeout)
    (directory / "prompt.md").write_text(text)
    manifest = {
        "id": identifier,
        "agent": agent,
        "stack": CASE_STACKS[args.case],
        "case": args.case,
        "arm": args.arm,
        "model": args.model,
        "effort": args.effort,
        "timeout_seconds": args.timeout,
        "image": image_id(args.image),
        "image_tag": args.image,
        "created_at": stamp(),
        "status": "prepared",
        "docs_mode": "live-public",
        "prompt_sha256": digest(directory / "prompt.md"),
        "starter_sha256": tree_hash(workspace),
        "case_sha256": tree_hash(ROOT / "cases" / args.case),
        "grader_sha256": tree_hash(ROOT / "grading"),
        "skill_sha256": digest(SKILL),
        "runner_sha256": digest(Path(__file__)),
        "resources": {"cpus": 2, "memory": "4g"},
    }
    if agent == "claude":
        manifest.update(prepare_claude(args, directory, manifest["stack"]))
    write_json(directory / "run.json", manifest)
    print(directory)
    return directory


def image_layers(image: str) -> list[str]:
    """List an image's layers, so a stack image can be checked to start with the base image's layers."""
    output = docker("image", "inspect", image, "--format", "{{json .RootFS.Layers}}", capture=True).stdout
    return json.loads(output)


def stack_image_ids(args: argparse.Namespace) -> dict[str, str]:
    """
    Resolve the base and stack image tags to the immutable IDs every record keeps.

    Both stack images must be built on this base image, layer for layer, so
    the record's claim that both sides share one base holds.
    """
    base = getattr(args, "base_image", BASE_IMAGE)
    stacks = {stack: getattr(args, f"{stack}_image", STACK_IMAGES[stack]) for stack in first_round.STACKS}
    layers = image_layers(base)
    for image in stacks.values():
        if image_layers(image)[: len(layers)] != layers:
            raise ValueError(f"{image} is not built on {base}; build both with `run.py build --only stacks`")
    return {"base": image_id(base), **{stack: image_id(image) for stack, image in stacks.items()}}


def prepare_first_round(args: argparse.Namespace, *, images: dict[str, str] | None = None) -> Path:
    """
    Prepare one first-round attempt: a copy of the stack's starter and the shared prompt.

    Every value the design leaves to the pre-registration (the token caps)
    must be given; the time cap defaults to the design's 25 minutes.
    """
    if getattr(args, "agent", "claude") != "claude":
        raise ValueError("The first round runs Claude Code; use --agent claude")
    args.agent = "claude"
    if args.stack not in first_round.STACKS:
        raise ValueError(f"--stack must be one of: {', '.join(first_round.STACKS)}")
    if getattr(args, "cases_dir", None) is None or getattr(args, "task", None) is None:
        raise ValueError("A first-round attempt needs --cases-dir and --task")
    if getattr(args, "max_input_tokens", None) is None or getattr(args, "max_output_tokens", None) is None:
        raise ValueError(
            "The first round's token caps are fixed in the pre-registration; give --max-input-tokens and "
            "--max-output-tokens"
        )
    if getattr(args, "timeout", None) is None:
        args.timeout = first_round.TIME_CAP_SECONDS
    if args.timeout <= 0:
        raise ValueError("timeout must be positive")
    if args.effort not in EFFORTS["claude"]:
        raise ValueError(f"claude effort must be one of {', '.join(EFFORTS['claude'])}")
    check_claude_options(argparse.Namespace(**(vars(args) | {"arm": None})))
    case = first_round.load_case(args.cases_dir, args.task)
    images = images or stack_image_ids(args)
    identifier = f"{case.name}-{args.stack}-{uuid.uuid4().hex[:10]}"
    directory = args.out.resolve() / identifier
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    workspace = directory / "workspace"
    first_round.copy_starter(args.stack, workspace)
    (directory / "prompt.md").write_text(first_round.prompt_text(case.task, args.timeout))
    manifest = {
        "id": identifier,
        "mode": FIRST_ROUND,
        "agent": "claude",
        "stack": args.stack,
        "case": case.name,
        "task": case.name,
        "model": args.model,
        "effort": args.effort,
        "timeout_seconds": args.timeout,
        # The attempt runs in its stack's image; the record keeps all three
        # IDs, since both sides must come from the same base layer.
        "image": images[args.stack],
        "image_tag": getattr(args, f"{args.stack}_image", STACK_IMAGES[args.stack]),
        "images": images,
        "created_at": stamp(),
        "status": "prepared",
        "docs_mode": "live-public",
        "prompt_sha256": digest(directory / "prompt.md"),
        "prompt_template_sha256": digest(first_round.PROMPT_TEMPLATE),
        # Export and grading copy the starter again from the checkout, and
        # refuse to go on if it no longer matches this hash.
        "starter_sha256": first_round.tree_hash(workspace),
        "case_sha256": case.sha256,
        "cases_dir": str(args.cases_dir.resolve()),
        "grader_sha256": first_round.grader_hash(),
        "runner_sha256": digest(Path(__file__)),
        "resources": {"cpus": 2, "memory": "4g"},
    }
    manifest.update(prepare_claude(args, directory, args.stack))
    write_json(directory / "run.json", manifest)
    print(directory)
    return directory


def load_run(directory: Path) -> tuple[Path, dict]:
    directory = directory.resolve()
    manifest = json.loads((directory / "run.json").read_text())
    if manifest.get("mode") == FIRST_ROUND:
        if manifest["stack"] not in first_round.STACKS or not first_round.NAME.fullmatch(manifest["task"]):
            raise ValueError("Unknown stack or task in run.json")
    elif manifest["case"] not in CASES or manifest["arm"] not in ARMS:
        raise ValueError("Unknown case or condition in run.json")
    if manifest.setdefault("agent", "codex") not in AGENTS:
        raise ValueError("Unknown agent in run.json")
    if not re.fullmatch(r"[a-z0-9-]+", manifest["id"]):
        raise ValueError("Invalid run identifier")
    return directory, manifest


def auth_helper(image: str, volume: str, code: str, *, extra: list[str] | None = None) -> None:
    # Helpers see credential volumes only. Credentials never cross stdout.
    docker(
        "run",
        "--rm",
        "--network=none",
        "--user=0",
        "--mount",
        f"type=volume,src={volume},dst=/auth",
        *(extra or []),
        image,
        "python",
        "-c",
        code,
    )


def login_claude(args: argparse.Namespace) -> None:
    """
    Save the token from `claude setup-token` for every later Claude Code trial.

    The token arrives on standard input (or a hidden prompt), never as an
    argument, so it does not reach the shell history or a process list.
    """
    path = args.token_file or claude_code.default_token_file()
    if sys.stdin.isatty():
        token = getpass.getpass("Paste the token that `claude setup-token` printed: ")
    else:
        token = sys.stdin.read()
    claude_code.store_token(path, token, repository=REPOSITORY)
    print(f"Saved the Claude Code token to {path} (mode 600).")


def login(args: argparse.Namespace) -> None:
    if getattr(args, "agent", "codex") == "claude":
        login_claude(args)
        return
    docker("volume", "create", AUTH_VOLUME, capture=True)
    auth_helper(
        args.image,
        AUTH_VOLUME,
        f"import os; os.chown('/auth', {USER.split(':')[0]}, {USER.split(':')[1]}); os.chmod('/auth', 0o700)",
    )
    if args.auth_file:
        source = args.auth_file.resolve(strict=True)
        if not source.is_file():
            raise ValueError("auth-file must be a regular file")
        auth_helper(
            args.image,
            AUTH_VOLUME,
            "import os,shutil; shutil.copyfile('/input-auth','/auth/auth.json'); "
            f"os.chown('/auth/auth.json',{USER.split(':')[0]},{USER.split(':')[1]}); "
            "os.chmod('/auth/auth.json',0o600)",
            extra=bind(source, "/input-auth", readonly=True),
        )
        return
    command = ["run", "--rm", "-i"]
    if args.method in {"device", "shell"} and sys.stdin.isatty():
        command += ["-t"]
    command += [*limits(), "--mount", f"type=volume,src={AUTH_VOLUME},dst=/auth", "-e", "CODEX_HOME=/auth", args.image]
    if args.method == "shell":
        command += ["bash"]
    else:
        command += [
            "codex",
            "-c",
            'cli_auth_credentials_store="file"',
            "login",
            "--device-auth" if args.method == "device" else "--with-api-key",
        ]
    docker(*command)


def copy_auth(image: str, home_volume: str, auth_volume: str, *, restore: bool = False) -> None:
    source, target = ("/home/auth.json", "/auth/auth.json") if restore else ("/auth/auth.json", "/home/auth.json")
    auth_helper(
        image,
        auth_volume,
        "import os,shutil; "
        f"shutil.copyfile({source!r},{target!r}); os.chmod({target!r},0o600); "
        f"os.chown({target!r},{USER.split(':')[0]},{USER.split(':')[1]}); "
        f"os.chown('/home',{USER.split(':')[0]},{USER.split(':')[1]})",
        extra=["--mount", f"type=volume,src={home_volume},dst=/home"],
    )


def event_summary(path: Path) -> dict:
    """Summarize emitted events without treating an agent's claims as grades."""
    usage: dict[str, int] = {}
    tools: dict[str, int] = {}
    messages = []
    completed = False
    errors = []
    malformed = 0
    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if not isinstance(event, dict):
            malformed += 1
            continue
        if event.get("type") == "turn.completed":
            completed = True
            for key, value in event.get("usage", {}).items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value
        if event.get("type") in {"error", "turn.failed"}:
            errors.append(event)
        if event.get("type") == "item.completed":
            item = event.get("item", {})
            kind = item.get("type", "unknown")
            if kind == "agent_message":
                messages.append(item.get("text", ""))
            else:
                tools[kind] = tools.get(kind, 0) + 1
    return {
        "usage": usage,
        "completed_items": tools,
        "turn_completed": completed,
        "errors": errors,
        "malformed_lines": malformed,
        "final_message": messages[-1] if messages else "",
    }


def container_present(name: str) -> bool:
    """Distinguish a missing container from an unavailable Docker daemon."""
    return bool(docker("ps", "-aq", "--filter", f"name=^/{name}$", capture=True).stdout.strip())


def remove_container(name: str) -> None:
    if container_present(name):
        docker("rm", "-f", name, capture=True)
    if container_present(name):
        raise ValueError(f"Container is still present: {name}")


def record_setup(name: str, directory: Path) -> None:
    """Commit the starter and record the container, before the timer starts."""
    # Git setup and image inspection are preparation, excluded from timing.
    docker("exec", name, "git", "init", "-q", "/workspace", capture=True)
    # Docker Desktop reports bind-mount ownership differently from the host UID.
    docker("exec", name, "git", "config", "--global", "--add", "safe.directory", "/workspace", capture=True)
    docker("exec", name, "git", "-C", "/workspace", "add", ".", capture=True)
    docker(
        "exec",
        name,
        "git",
        "-C",
        "/workspace",
        "-c",
        "user.name=Evaluation",
        "-c",
        "user.email=eval@localhost",
        "commit",
        "-qm",
        "Starter",
        capture=True,
    )
    audit = docker("inspect", name, capture=True).stdout
    write_json(directory / "container.json", json.loads(audit))
    versions = docker("exec", name, "cat", "/opt/agent-eval/versions.json", capture=True).stdout
    (directory / "versions.json").write_text(versions)


def run(args: argparse.Namespace) -> None:
    directory, manifest = load_run(args.directory)
    if manifest["status"] != "prepared":
        raise ValueError("A run can start only once. Prepare a fresh run to retry.")
    if digest(Path(__file__)) != manifest["runner_sha256"]:
        raise ValueError("Runner changed since preparation; prepare a fresh run")
    if digest(directory / "prompt.md") != manifest["prompt_sha256"]:
        raise ValueError("The prepared prompt changed; prepare a fresh run")
    if tree_hash(directory / "workspace") != manifest["starter_sha256"]:
        raise ValueError("The prepared workspace changed; prepare a fresh run")
    if manifest["agent"] == "claude":
        run_claude(args, directory, manifest)
    else:
        run_codex(args, directory, manifest)


def run_codex(args: argparse.Namespace, directory: Path, manifest: dict) -> None:
    # The exclusive host lock also protects refresh-token writes across runs.
    lock = ROOT / "runs/.active"
    lock.parent.mkdir(exist_ok=True)
    lock.mkdir()
    (lock / "owner").write_text(manifest["id"])
    name = "citry-eval-" + manifest["id"]
    home = name + "-home"
    image = manifest["image"]
    created = False
    timer_started = False
    try:
        docker("volume", "create", home, capture=True)
        copy_auth(image, home, args.auth_volume)
        docker(
            "run",
            "-d",
            "--name",
            name,
            *limits(),
            *bind(directory / "workspace", "/workspace"),
            "--mount",
            f"type=volume,src={home},dst=/home/agent/.codex",
            "-w",
            "/workspace",
            image,
            "sleep",
            "infinity",
            capture=True,
        )
        created = True
        docker("exec", name, "codex", "-c", 'cli_auth_credentials_store="file"', "login", "status", capture=True)
        record_setup(name, directory)
        command = [
            DOCKER,
            "exec",
            "-i",
            name,
            "codex",
            "exec",
            "--json",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--dangerously-bypass-approvals-and-sandbox",
            "--color",
            "never",
            "-c",
            'cli_auth_credentials_store="file"',
            "-c",
            'web_search="live"',
            "-c",
            "features.multi_agent=false",
            "-c",
            f'model_reasoning_effort="{manifest["effort"]}"',
            "--model",
            manifest["model"],
            "-",
        ]
        manifest.update(status="running", started_at=stamp(), command=command)
        write_json(directory / "run.json", manifest)
        print(f"Starting {manifest['id']} ({manifest['timeout_seconds']}s limit)", flush=True)
        with (directory / "events.jsonl").open("w") as stdout, (directory / "stderr.log").open("w") as stderr:
            started = time.monotonic()
            timer_started = True
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, text=True)
            try:
                process.communicate((directory / "prompt.md").read_text(), timeout=manifest["timeout_seconds"])
                manifest["status"] = "completed" if process.returncode == 0 else "agent_error"
            except subprocess.TimeoutExpired:
                docker("kill", name, capture=True)
                process.communicate(timeout=30)
                manifest["status"] = "timeout"
            except KeyboardInterrupt:
                docker("kill", name, capture=True)
                process.communicate(timeout=30)
                manifest["status"] = "interrupted"
            # Stop background children before ending the stopwatch or reading logs.
            remove_container(name)
            manifest["container_stopped"] = True
            manifest.update(
                elapsed_seconds=round(time.monotonic() - started, 3), finished_at=stamp(), exit_code=process.returncode
            )
        summary = event_summary(directory / "events.jsonl")
        (directory / "final.md").write_text(summary.pop("final_message") + "\n")
        manifest.update(summary)
        if manifest["status"] == "completed" and not manifest["turn_completed"]:
            manifest["status"] = "incomplete"
    except (subprocess.CalledProcessError, OSError) as error:
        manifest["status"] = "harness_error" if timer_started else "preflight_error"
        # Do not serialize exception output: authentication diagnostics can be sensitive.
        manifest["error"] = f"{type(error).__name__}: inspect local Docker/login state"
        raise
    finally:
        try:
            remove_container(name)
            manifest["container_stopped"] = True
            if created:
                try:
                    copy_auth(image, home, args.auth_volume, restore=True)
                except subprocess.CalledProcessError:
                    manifest["auth_refresh_saved"] = False
                else:
                    manifest["auth_refresh_saved"] = True
            docker("volume", "rm", home, capture=True)
        except (subprocess.CalledProcessError, ValueError):
            manifest["status"] = "cleanup_error"
            manifest["cleanup_required"] = True
            raise
        else:
            (lock / "owner").unlink()
            lock.rmdir()
        finally:
            write_json(directory / "run.json", manifest)
    print(f"{manifest['status']}: {directory}")


def network_present(name: str) -> bool:
    return bool(docker("network", "ls", "-q", "--filter", f"name=^{name}$", capture=True).stdout.strip())


def start_proxy(directory: Path, manifest: dict, proxy: str, network: str) -> Path:
    """
    Start the trial's egress proxy on a new network with no route out.

    The trial joins only the internal network. The proxy also joins Docker's
    default bridge, so it is the trial's one way to the internet.
    """
    logs = directory / "proxy"
    logs.mkdir(mode=0o700)
    hosts = manifest["egress"]
    docker("network", "create", "--internal", network, capture=True)
    docker(
        "run",
        "-d",
        "--name",
        proxy,
        "--network",
        network,
        "--network-alias",
        claude_code.PROXY_ALIAS,
        "--init",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--memory=512m",
        "--cpus=1",
        "--read-only",
        "--tmpfs=/home/egress:rw,mode=1777",
        "--user",
        USER,
        *bind(logs, "/logs"),
        manifest["proxy_image"],
        "mitmdump",
        "--mode",
        "regular",
        "--listen-host",
        "0.0.0.0",  # noqa: S104 - reachable only from the trial's internal network
        "--listen-port",
        str(claude_code.PROXY_PORT),
        # A fresh authority per trial: its key never leaves the proxy container.
        "--set",
        "confdir=/home/egress/.mitmproxy",
        # Connect upstream only after the add-on has checked a request.
        "--set",
        "connection_strategy=lazy",
        "--set",
        "upstream_cert=false",
        # Without this, a connection whose first bytes do not look like TLS or
        # HTTP (such as a ClientHello split after one byte) would be passed on
        # untouched, past every check in the add-on.
        "--set",
        "rawtcp=false",
        "--set",
        "termlog_verbosity=warn",
        "--set",
        "flow_detail=0",
        "-s",
        "/opt/egress-proxy/egress_addon.py",
        "--set",
        "egress_tunnel=" + ",".join(hosts["tunnel"]),
        "--set",
        "egress_inspect=" + ",".join(hosts["inspect"]),
        "--set",
        "egress_log=/logs/proxy.jsonl",
        capture=True,
    )
    docker("network", "connect", "bridge", proxy, capture=True)
    # The add-on copies out its certificate once it is listening.
    certificate = logs / "proxy-ca.pem"
    deadline = time.monotonic() + 60
    while not certificate.is_file():
        if time.monotonic() > deadline:
            raise ValueError(
                "The egress proxy did not start within 60 seconds; see proxy/stdout.log in the run directory"
            )
        time.sleep(0.2)
    return certificate


def install_trust(name: str, directory: Path, certificate: Path) -> None:
    """Give the trial a certificate bundle that adds the proxy's authority."""
    trust = directory / "trust"
    system = docker("exec", name, "cat", "/etc/ssl/certs/ca-certificates.crt", capture=True).stdout
    authority = read_artifact(certificate)
    (trust / "proxy-ca.pem").write_text(authority)
    (trust / "ca-bundle.pem").write_text(system.rstrip("\n") + "\n" + authority)


def pump(stream: IO[bytes], target: Path, handle: Callable[[str], str | None]) -> None:
    """Copy a process stream to a file line by line, through `handle`, which may leave a line out."""
    with target.open("w", encoding="utf-8") as output:
        for raw in stream:
            line = handle(raw.decode("utf-8", errors="replace").rstrip("\n"))
            if line is not None:
                output.write(line + "\n")
                output.flush()


def kill(name: str) -> None:
    """Stop a container that may already have exited on its own."""
    subprocess.run([DOCKER, "kill", name], capture_output=True, check=False)


def redact_file(path: Path, secrets: tuple[str, ...]) -> None:
    if path.is_file() and not path.is_symlink():
        text = path.read_text(errors="replace")
        cleaned = claude_code.redact(text, secrets)
        if cleaned != text:
            path.write_text(cleaned)


def contains_secret(path: Path, secret: str) -> bool:
    """Search a directory's regular files for the token, without following links."""
    needle = secret.encode()
    for file in path.rglob("*"):
        try:
            if file.is_file() and not file.is_symlink() and needle in file.read_bytes():
                return True
        except OSError:
            # A file the agent made unreadable must not stop the run's record
            # from being written; the harness cannot read it either.
            continue
    return False


def proxy_summary(path: Path) -> dict:
    """Count the proxy's decisions per host for the run record."""
    hosts: dict[str, dict[str, int]] = {}
    if not path.is_file():
        return hosts
    for line in path.read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or entry.get("event") not in {"connect", "request"}:
            continue
        counts = hosts.setdefault(str(entry.get("host")), {})
        key = f"{entry['event']}_{entry.get('decision')}"
        counts[key] = counts.get(key, 0) + 1
    return hosts


def tools() -> first_round.Tools:
    """The Docker command and container limits, for first_round's containers."""
    return first_round.Tools(executable=DOCKER, limits=limits, bind=bind)


def export_attempt(directory: Path, manifest: dict) -> dict:
    """Export an attempt's change; a failure is recorded, not raised, so cleanup still finishes."""
    try:
        return first_round.export_patch(
            tools(),
            manifest["image"],
            directory / "workspace",
            manifest["stack"],
            directory / "patch",
            "citry-export-" + manifest["id"],
            starter_sha256=manifest["starter_sha256"],
        )
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        # git's own message says which file it could not read.
        log = directory / "patch/export-warnings.log"
        detail = log.read_text(errors="replace")[-1000:] if log.is_file() and not log.is_symlink() else ""
        return {"status": "error", "error": f"{type(error).__name__}: {str(error)[:500]}", "git": detail}


def run_claude(args: argparse.Namespace, directory: Path, manifest: dict) -> None:
    """Run one Claude Code attempt behind its own egress proxy."""
    if tree_hash(directory / "claude-config") != manifest["claude_config_sha256"]:
        raise ValueError("The prepared Claude Code settings changed; prepare a fresh run")
    if agent_code_hash() != manifest["agent_code_sha256"]:
        raise ValueError("The Claude Code harness changed since preparation; prepare a fresh run")
    if any((directory / "claude-project").iterdir()):
        raise ValueError("The prepared empty project settings directory has files; prepare a fresh run")
    # Reading the token first keeps a missing login from creating containers.
    token = claude_code.read_token(getattr(args, "token_file", None) or claude_code.default_token_file())
    secrets = (token,)
    # Parallel attempts share no state but the read-only token, so a per-run
    # lock is enough to stop one attempt from starting twice.
    lock = directory / ".running"
    lock.mkdir()
    name = "citry-eval-" + manifest["id"]
    proxy, network = name + "-proxy", name + "-net"
    timer_started = False
    allowlist = claude_code.load_allowlist(manifest["stack"])
    try:
        (directory / "trust").mkdir()
        certificate = start_proxy(directory, manifest, proxy, network)
        environment = [
            part for key, value in claude_code.container_environment().items() for part in ("-e", f"{key}={value}")
        ]
        docker(
            "run",
            "-d",
            "--name",
            name,
            *limits(),
            "--network",
            network,
            *bind(directory / "workspace", "/workspace"),
            *bind(directory / "claude-config", claude_code.MANAGED_DIR, readonly=True),
            *bind(directory / "claude-project", claude_code.PROJECT_SETTINGS_DIR, readonly=True),
            *bind(directory / "trust", claude_code.TRUST_DIR, readonly=True),
            *environment,
            "-w",
            "/workspace",
            manifest["image"],
            "sleep",
            "infinity",
            capture=True,
        )
        install_trust(name, directory, certificate)
        record_setup(name, directory)
        version = docker("exec", name, "claude", "--version", capture=True).stdout.split()[0]
        if version != allowlist["claude_code_version"][0]:
            raise ValueError(
                f"The image has Claude Code {version}, but claude_allowlist.json is for "
                f"{allowlist['claude_code_version'][0]}. Rebuild the image, or update the allowlist (see the README)"
            )
        command = [DOCKER, "exec", "-i", "-e", claude_code.TOKEN_VARIABLE, name]
        command += claude_code.command(manifest["model"], manifest["effort"])
        manifest.update(status="running", started_at=stamp(), command=command, claude_code_version=version)
        write_json(directory / "run.json", manifest)
        print(f"Starting {manifest['id']} ({manifest['timeout_seconds']}s limit)", flush=True)
        monitor = claude_code.StreamMonitor(
            max_input_tokens=manifest["max_input_tokens"],
            max_output_tokens=manifest["max_output_tokens"],
            allowlist=allowlist,
            model=manifest["model"],
            secrets=secrets,
        )
        if STOP.is_set():
            # Ctrl-C arrived during setup; do not start a model call.
            raise KeyboardInterrupt
        started = time.monotonic()
        timer_started = True
        # Only the docker client sees the token, as an environment variable
        # that `-e NAME` forwards into the one process that needs it. A new
        # session keeps Ctrl-C from reaching the client directly, so the
        # harness stops the container itself and records `interrupted`.
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=os.environ | {claude_code.TOKEN_VARIABLE: token},
            start_new_session=True,
        )
        readers = [
            threading.Thread(target=pump, args=(process.stdout, directory / "events.jsonl", monitor.feed)),
            threading.Thread(
                target=pump,
                args=(process.stderr, directory / "stderr.log", lambda line: claude_code.redact(line, secrets)),
            ),
        ]
        for reader in readers:
            reader.start()
        try:
            assert process.stdin is not None  # noqa: S101 - Popen created the pipe
            process.stdin.write((directory / "prompt.md").read_bytes())
            process.stdin.close()
        except BrokenPipeError:
            pass
        status = None
        deadline = started + manifest["timeout_seconds"]
        try:
            # Check the caps and the clock while the agent works; the reader
            # threads update the monitor as each line arrives.
            while process.poll() is None:
                if monitor.stop_reason is not None:
                    status = "contaminated" if monitor.stop_reason == "contaminated" else "token_cap"
                elif time.monotonic() >= deadline:
                    status = "timeout"
                elif STOP.is_set():
                    status = "interrupted"
                if status is not None:
                    kill(name)
                    break
                time.sleep(0.1)
        except KeyboardInterrupt:
            kill(name)
            status = "interrupted"
        process.wait(timeout=30)
        for reader in readers:
            reader.join(timeout=30)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        # Stop background children before ending the stopwatch or reading logs.
        remove_container(name)
        manifest["container_stopped"] = True
        manifest.update(
            elapsed_seconds=round(time.monotonic() - started, 3), finished_at=stamp(), exit_code=process.returncode
        )
        if status is None and STOP.is_set():
            status = "interrupted"
        if status is None:
            status = "completed" if process.returncode == 0 else "agent_error"
            if status == "completed" and monitor.result is None:
                status = "incomplete"
        # The transcript decides a token cap and contamination, even when the
        # harness saw them only after the container ended on its own, so a cap
        # reached on the last message still counts.
        if monitor.stop_reason in {"input_tokens", "output_tokens"} and status != "interrupted":
            status = "token_cap"
        if monitor.findings:
            status = "contaminated"
        if not monitor.init_events and status in {"completed", "incomplete"}:
            monitor.findings.append("no start event")
            status = "contaminated"
        final_message = monitor.final_message()
        (directory / "final.md").write_text(final_message + "\n")
        if monitor.init_events:
            write_json(directory / "init.json", monitor.init_events[0])
        result = monitor.result or {}
        manifest.update(
            status=status,
            cap_fired={"timeout": "time", "token_cap": monitor.stop_reason}.get(status),
            start_event_findings=monitor.findings,
            start_event_missing_tools=monitor.missing_tools,
            usage=monitor.usage(),
            result_usage=result.get("usage"),
            model_usage=result.get("modelUsage"),
            result_subtype=result.get("subtype"),
            num_turns=result.get("num_turns"),
            total_cost_usd=result.get("total_cost_usd"),
            tool_uses=monitor.tool_uses,
            malformed_lines=monitor.malformed_lines,
            transcript_deltas_left_out=monitor.dropped_deltas,
            finished=claude_code.finished(status, monitor.result, final_message),
            unfinished_statement=claude_code.unfinished_statement(final_message),
        )
    except Exception as error:
        # Any failure, including an unexpected one, leaves a final status
        # rather than "prepared" or "running".
        manifest["status"] = "harness_error" if timer_started else "preflight_error"
        if STOP.is_set():
            # Ctrl-C in a parallel batch also stops the setup's docker calls.
            manifest["status"] = "interrupted"
        # Do not serialize exception output: authentication diagnostics can be sensitive.
        manifest["error"] = f"{type(error).__name__}: inspect local Docker state"
        raise
    except KeyboardInterrupt:
        # A half-prepared attempt cannot start again; prepare a fresh one.
        manifest["status"] = "interrupted"
        raise
    finally:
        try:
            remove_container(name)
            manifest["container_stopped"] = True
            if container_present(proxy):
                logs = docker("logs", proxy, capture=True)
                (directory / "proxy/stdout.log").write_text(claude_code.redact(logs.stdout + logs.stderr, secrets))
            remove_container(proxy)
            if network_present(network):
                docker("network", "rm", network, capture=True)
        except (subprocess.CalledProcessError, ValueError):
            manifest["status"] = "cleanup_error"
            manifest["cleanup_required"] = True
            raise
        else:
            lock.rmdir()
            if manifest.get("mode") == FIRST_ROUND and timer_started:
                # Every attempt that started, whether it finished, hit a cap or
                # crashed, has its change exported now, once nothing can write
                # to the workspace, so it can be graded in its final state.
                manifest["patch"] = export_attempt(directory, manifest)
        finally:
            # The proxy writes its own log, so the harness removes the token
            # from it afterwards, in case the agent put it into a URL.
            redact_file(directory / "proxy/proxy.jsonl", secrets)
            manifest["proxy_hosts"] = proxy_summary(directory / "proxy/proxy.jsonl")
            manifest["token_in_workspace"] = contains_secret(directory / "workspace", token)
            if manifest["token_in_workspace"]:
                print(f"Warning: the agent wrote the login token into {directory / 'workspace'}", file=sys.stderr)
            write_json(directory / "run.json", manifest)
    print(f"{manifest['status']}: {directory}")


def result_row(manifest: dict, grade: dict | None) -> dict:
    """
    One first-round attempt as one row: what the design's win rule and cost check read.

    An attempt that was not graded (contaminated, or stopped by the harness)
    still gets a row, with `graded` false, so missing attempts are counted.
    """
    usage = manifest.get("usage") or {}
    row = {
        key: manifest.get(key)
        for key in (
            "id",
            "task",
            "stack",
            "model",
            "effort",
            "status",
            "finished",
            "cap_fired",
            "elapsed_seconds",
            "started_at",
            "stage",
            "plan",
            "order",
            "block",
            "repetition",
            "seed",
            "rerun_of",
            "rerun_by",
            "rerun_reason",
            "missing_reason",
            "starter_sha256",
            "scored_as_agent_caused",
            "images",
            "prompt_sha256",
            "case_sha256",
            "claude_code_version",
        )
    }
    row["contaminated"] = manifest.get("status") == "contaminated"
    row["usage"] = usage
    # The cost check counts every token the usage events report.
    row["tokens"] = sum(
        usage.get(key, 0)
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    )
    row["patch"] = manifest.get("patch")
    row["graded"] = grade is not None
    if grade is not None:
        row.update(
            {
                key: grade.get(key)
                for key in (
                    "patch_applied",
                    "app_started",
                    "every_page_failed",
                    "all_failed",
                    "failed_share",
                    "failed_units",
                    "units",
                    "failed",
                    "flaky",
                    "flake_reruns",
                    "grader_sha256",
                )
            }
        )
        row["requirements"] = {name: result["passed"] for name, result in grade["requirements"].items()}
        row["tries"] = {name: result["tries"] for name, result in grade["requirements"].items()}
    return row


def grade_first_round(args: argparse.Namespace, directory: Path, manifest: dict) -> None:
    """Grade a first-round attempt's exported patch on a clean copy of its starter."""
    if manifest["status"] in {"prepared", "running", "preflight_error", "cleanup_error"}:
        raise ValueError("Grade only a stopped attempt")
    if manifest["status"] == "contaminated":
        raise ValueError("A contaminated attempt is kept for inspection but not scored")
    if manifest.get("missing_reason"):
        # The decision came before the grade, as with a rerun.
        raise ValueError("This attempt was reported missing, so it cannot be graded")
    if manifest["status"] not in SCORED_STATUSES:
        # Any other ending may be the agent's doing or the infrastructure's.
        # Deciding before the grade is known keeps the choice from depending
        # on the result, so it is a flag, and the row records it.
        if manifest["status"] in INFRASTRUCTURE_STATUSES:
            raise ValueError(f"Status {manifest['status']!r} is an infrastructure failure: rerun it, do not grade it")
        if not getattr(args, "agent_caused", False):
            raise ValueError(
                f"Status {manifest['status']!r} may be an infrastructure failure. Decide before grading: "
                "pass --agent-caused to score it, or run it again with `rerun`"
            )
        manifest["scored_as_agent_caused"] = True
        write_json(directory / "run.json", manifest)
    patch = manifest.get("patch") or {}
    if patch.get("status") != "exported":
        raise ValueError("This attempt has no exported patch; it counts as an infrastructure failure")
    if digest(directory / "patch/changes.patch") != patch["sha256"]:
        raise ValueError("The exported patch changed since the attempt ended")
    cases_dir = getattr(args, "cases_dir", None) or Path(manifest["cases_dir"])
    case = first_round.load_case(cases_dir, manifest["task"])
    if case.sha256 != manifest["case_sha256"]:
        raise ValueError("The task's case directory changed since preparation; grade with the original")
    if first_round.grader_hash() != manifest["grader_sha256"]:
        raise ValueError("The grader changed since preparation; grade with the original grader")
    record = first_round.grade_patch(
        tools(),
        case=case,
        stack=manifest["stack"],
        stack_image=manifest["image"],
        base_image=manifest["images"]["base"],
        patch=directory / "patch/changes.patch",
        out=directory / "grade",
        name="citry-grade-" + manifest["id"],
        starter_sha256=manifest["starter_sha256"],
    )
    record["graded_at"] = stamp()
    # The row is built by run.py, so the record names the run.py that built it.
    record["runner_sha256"] = digest(Path(__file__))
    write_json(directory / "grade/result.json", record)
    row = result_row(manifest, record)
    write_json(directory / "row.json", row)
    print(json.dumps(row, indent=2))


def grade(args: argparse.Namespace) -> None:
    directory, manifest = load_run(args.directory)
    if manifest.get("mode") == FIRST_ROUND:
        grade_first_round(args, directory, manifest)
        return
    if manifest["status"] in {"prepared", "running", "preflight_error", "cleanup_error"}:
        raise ValueError("Grade only a stopped submission")
    if manifest["status"] == "contaminated":
        raise ValueError("A contaminated attempt is kept for inspection but not scored")
    if container_present("citry-eval-" + manifest["id"]):
        raise ValueError("The agent container still exists; clean it up before grading")
    if tree_hash(ROOT / "grading") != manifest["grader_sha256"]:
        raise ValueError("Grader changed since preparation; preserve the original grader before grading")
    results = directory / "grade"
    results.mkdir(exist_ok=False)
    name = "citry-grade-" + manifest["id"]
    command = [
        DOCKER,
        "run",
        "--name",
        name,
        "--rm",
        "--network=none",
        *limits(),
        *bind(directory / "workspace", "/workspace", readonly=True),
        *bind(ROOT / "grading", "/grader", readonly=True),
        *bind(results, "/results"),
        "-e",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "-w",
        "/grader",
        manifest["image"],
        "python",
        "-I",
        "-m",
        "pytest",
        "-q",
        "-c",
        "/dev/null",
        "--rootdir=/grader",
        "--confcutdir=/grader",
        "-p",
        "no:cacheprovider",
        f"/grader/test_{manifest['case']}.py",
        "--junitxml=/results/junit.xml",
    ]
    started = time.monotonic()
    try:
        with (results / "output.log").open("w") as output:
            result = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=180, check=False)
        record = {"exit_code": result.returncode, "passed": result.returncode == 0, "status": "graded"}
    except subprocess.TimeoutExpired:
        record = {"exit_code": None, "passed": False, "status": "timeout"}
    finally:
        remove_container(name)
    record.update(elapsed_seconds=round(time.monotonic() - started, 3), graded_at=stamp())
    try:
        xml = read_artifact(results / "junit.xml")
        # JUnit has no DTD; reject declarations before parsing generated reports.
        if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
            raise ValueError("JUnit output contains an unexpected XML declaration")
        suites = ET.fromstring(xml)  # noqa: S314 - declarations rejected above
        records = list(suites.iter("testsuite"))
        for key in ("tests", "failures", "errors", "skipped"):
            record[key] = sum(int(suite.get(key, "0")) for suite in records)
    except (OSError, ValueError, ET.ParseError):
        record.update(passed=False, report_status="invalid_or_missing")
    expected = json.loads((ROOT / "grading/cases.json").read_text())[manifest["case"]]["expected_tests"]
    record["expected_tests"] = expected
    record["runner_sha256"] = digest(Path(__file__))
    record["passed"] = (
        record["passed"]
        and record.get("tests") == expected
        and all(record.get(key) == 0 for key in ("failures", "errors", "skipped"))
    )
    write_json(results / "result.json", record)
    print(json.dumps(record, indent=2))


def plan(args: argparse.Namespace) -> None:
    if args.repetitions <= 0:
        raise ValueError("repetitions must be positive")
    cells = [
        (case, arm, repetition)
        for case in args.cases
        for arm in args.arms
        for repetition in range(1, args.repetitions + 1)
    ]
    random.Random(args.seed).shuffle(cells)  # noqa: S311 - reproducible order, not a secret
    directories = []
    for case, arm, repetition in cells:
        values = vars(args) | {"case": case, "arm": arm}
        directory = prepare(argparse.Namespace(**values))
        path, manifest = load_run(directory)
        manifest.update(repetition=repetition, order=len(directories) + 1, seed=args.seed)
        write_json(path / "run.json", manifest)
        directories.append(str(directory))
    target = args.out.resolve() / f"plan-{uuid.uuid4().hex[:10]}.json"
    write_json(target, {"created_at": stamp(), "seed": args.seed, "runs": directories})
    print(f"Plan saved to {target}. No model calls started.")


def check_case_record(path: Path, tasks: list[str], cases_dir: Path, images: dict[str, str]) -> dict:
    """
    Refuse a batch unless check-cases passed on these very cases, images and grader.

    The record names the case hashes, image IDs and grader hash it checked,
    so a case or image changed after the check sends the person back to it.
    """
    record = json.loads(path.read_text())
    if not record.get("passed"):
        raise ValueError(f"{path} records a failed check-cases run")
    if record.get("images") != images:
        raise ValueError(f"{path} checked other images; run check-cases again with these images")
    if record.get("grader_sha256") != first_round.grader_hash():
        raise ValueError(f"{path} checked another grader; run check-cases again")
    if record.get("starters") != first_round.starter_hashes():
        raise ValueError(f"{path} checked other starters; run check-cases again")
    if not record.get("slow_cpus") or float(record["slow_cpus"]) >= TRIAL_CPUS:
        raise ValueError(
            f"{path} did not grade the reference patches with fewer than {TRIAL_CPUS} CPUs; run check-cases again"
        )
    for task in tasks:
        checked = record.get("cases", {}).get(task, {}).get("sha256")
        if checked != first_round.load_case(cases_dir, task).sha256:
            raise ValueError(f"{path} did not check task {task!r} as it is now; run check-cases again")
    return record


def schedule(args: argparse.Namespace) -> None:
    """
    Prepare a first-round batch: every attempt, in shuffled blocks, with no model call.

    Each block holds both stacks of one task. The order comes from the
    seed, and `execute` later starts at most --attempts-per-window attempts
    in any --window-hours span.
    """
    cases_dir = args.cases_dir.resolve()
    tasks = args.tasks or first_round.case_names(cases_dir)
    if args.window_hours <= 0:
        raise ValueError("--window-hours must be positive")
    if args.attempts_per_window <= 0 or args.attempts_per_window % len(first_round.STACKS):
        raise ValueError(f"--attempts-per-window must be a positive multiple of {len(first_round.STACKS)}")
    images = stack_image_ids(args)
    check_case_record(args.case_check, tasks, cases_dir, images)
    blocks = first_round.block_order(tasks, args.attempts_per_task, args.seed)
    plan_id = f"plan-{uuid.uuid4().hex[:10]}"
    planned: list[list[str]] = []
    order = 0
    for number, block in enumerate(blocks, start=1):
        directories = []
        for attempt in block:
            values = vars(args) | {"stack": attempt["stack"], "task": attempt["task"], "cases_dir": cases_dir}
            directory = prepare_first_round(argparse.Namespace(**values), images=images)
            path, manifest = load_run(directory)
            order += 1
            # The stage and plan keep calibration, pilot and scored rows apart
            # when they share a model, effort and output directory.
            manifest.update(
                repetition=attempt["repetition"],
                block=number,
                order=order,
                seed=args.seed,
                stage=args.stage,
                plan=plan_id,
            )
            write_json(path / "run.json", manifest)
            directories.append(str(directory))
        planned.append(directories)
    target = args.out.resolve() / f"{plan_id}.json"
    write_json(
        target,
        {
            "kind": FIRST_ROUND,
            "id": plan_id,
            "stage": args.stage,
            "created_at": stamp(),
            "seed": args.seed,
            "tasks": tasks,
            "attempts_per_task": args.attempts_per_task,
            "attempts_per_window": args.attempts_per_window,
            "window_hours": args.window_hours,
            "cases_dir": str(cases_dir),
            "case_check": str(args.case_check.resolve()),
            "images": images,
            "blocks": planned,
            "runs": [directory for block in planned for directory in block],
            # Attempts a rerun replaced; their starts still count against the
            # usage window.
            "replaced": [],
        },
    )
    print(f"Plan saved to {target}. No model calls started.")


def started_within(manifests: list[dict], hours: float, now: datetime) -> list[datetime]:
    """Start times of the attempts that started in the last `hours`."""
    starts = []
    for manifest in manifests:
        if manifest.get("started_at"):
            started = datetime.fromisoformat(manifest["started_at"])
            if (now - started).total_seconds() < hours * 3600:
                starts.append(started)
    return starts


def next_blocks(
    batch: dict, manifests: dict[str, dict], now: datetime, replaced: list[dict] | None = None
) -> list[list[str]]:
    """
    Pick the attempts this call of `execute` may start.

    At most `attempts_per_window` attempts start in any `window_hours`
    span, counted from each attempt's recorded start. Attempts start in
    plan order and in whole blocks, so both stacks of a task run in the same
    usage window. A block that a stopped batch left half done finishes first.
    """
    recent = started_within([*manifests.values(), *(replaced or [])], batch["window_hours"], now)
    budget = batch["attempts_per_window"] - len(recent)
    chosen: list[list[str]] = []
    for block in batch["blocks"]:
        pending = [directory for directory in block if manifests[directory]["status"] == "prepared"]
        if not pending:
            continue
        if len(pending) > budget:
            break
        chosen.append(pending)
        budget -= len(pending)
    if not chosen and recent and any(manifests[d]["status"] == "prepared" for d in manifests):
        earliest = min(recent)
        ready = earliest.timestamp() + batch["window_hours"] * 3600
        raise ValueError(
            f"{len(recent)} attempts started in the last {batch['window_hours']} hours, the most this plan allows. "
            f"The next block can start after {datetime.fromtimestamp(ready, timezone.utc).isoformat()}"
        )
    return chosen


def execute_first_round(args: argparse.Namespace, batch: dict) -> None:
    """
    Start the attempts the usage budget allows, and grade each.

    Before any attempt starts, the check-cases record must match and
    `preflight` must pass.
    """
    manifests = {directory: load_run(Path(directory))[1] for directory in batch["runs"]}
    replaced = [load_run(Path(directory))[1] for directory in batch.get("replaced", [])]
    cases_dir = Path(batch["cases_dir"])
    images = dict(batch["images"])
    check_case_record(Path(batch["case_check"]), batch["tasks"], cases_dir, images)
    chosen = next_blocks(batch, manifests, datetime.now(timezone.utc), replaced)
    if not chosen:
        print("Every attempt in this plan has run.")
        return
    # Both starters and the acceptance suite must pass before any attempt,
    # each time a window starts, so a broken image or starter stops the batch.
    record = first_round.preflight(
        tools(),
        base_image=images["base"],
        stack_images={stack: images[stack] for stack in first_round.STACKS},
        out=args.plan.resolve().parent / f"preflight-{uuid.uuid4().hex[:10]}",
        name="citry-preflight-" + uuid.uuid4().hex[:8],
    )
    if not record["passed"]:
        failed = [name for name, passed in record["checks"].items() if not passed]
        raise ValueError(f"Preflight failed ({', '.join(failed)}); no attempt started")
    directories = [directory for block in chosen for directory in block]
    options = [
        argparse.Namespace(
            directory=Path(directory),
            auth_volume=args.auth_volume,
            token_file=getattr(args, "token_file", None),
            cases_dir=cases_dir,
        )
        for directory in directories
    ]
    print(f"Starting {len(options)} attempts in {len(chosen)} blocks.", flush=True)
    parallel = getattr(args, "parallel", 1)
    if parallel == 1:
        for option in options:
            run(option)
            _, manifest = load_run(option.directory)
            if manifest["status"] not in SCORED_STATUSES:
                raise ValueError(f"Batch stopped after {manifest['id']}: {manifest['status']}")
            grade(option)
        return
    execute_parallel(options, parallel)


def rerun(args: argparse.Namespace) -> None:
    """
    Prepare the one logged rerun the design gives an infrastructure failure.

    The new attempt has the same stack, task, model, effort, caps and images,
    and takes the old one's place in its plan's block, so `execute` runs it
    next. An attempt that is itself a rerun gets none: if it failed for an
    infrastructure reason too, it is reported as missing.
    """
    directory, manifest = load_run(args.directory)
    if manifest.get("mode") != FIRST_ROUND:
        raise ValueError("rerun is for first-round attempts")
    if manifest["status"] in {"prepared", "running"}:
        raise ValueError("This attempt has not ended")
    if (directory / "grade").exists():
        # The design decides on a rerun before anyone sees the grade.
        raise ValueError("This attempt was already graded, so it cannot be rerun")
    if manifest["status"] in SCORED_STATUSES:
        # `execute` grades these without asking, so the design scores them.
        raise ValueError(f"The design scores an attempt that ended {manifest['status']}; grade it instead")
    if manifest.get("rerun_of"):
        raise ValueError(
            "This attempt is already a rerun; if it failed for an infrastructure reason, use `run.py missing`"
        )
    if manifest.get("rerun_by"):
        raise ValueError(f"This attempt was already rerun as {manifest['rerun_by']}")
    if not args.reason.strip():
        raise ValueError("Give the infrastructure reason for the rerun with --reason")
    values = argparse.Namespace(
        agent="claude",
        stack=manifest["stack"],
        task=manifest["task"],
        cases_dir=Path(manifest["cases_dir"]),
        model=manifest["model"],
        effort=manifest["effort"],
        timeout=manifest["timeout_seconds"],
        max_input_tokens=manifest["max_input_tokens"],
        max_output_tokens=manifest["max_output_tokens"],
        out=directory.parent,
        proxy_image=manifest["proxy_image_tag"],
    )
    new = prepare_first_round(values, images=manifest["images"])
    path, fresh = load_run(new)
    fresh.update(
        {key: manifest.get(key) for key in ("stage", "plan", "order", "block", "repetition", "seed")},
        rerun_of=manifest["id"],
        rerun_reason=args.reason.strip(),
    )
    write_json(path / "run.json", fresh)
    manifest.update(rerun_by=fresh["id"], rerun_reason=args.reason.strip())
    write_json(directory / "run.json", manifest)
    if args.plan:
        batch = json.loads(args.plan.read_text())
        old = str(directory)
        if old not in batch["runs"]:
            raise ValueError(f"{directory} is not in {args.plan}")
        batch["blocks"] = [[str(new) if entry == old else entry for entry in block] for block in batch["blocks"]]
        batch["runs"] = [str(new) if entry == old else entry for entry in batch["runs"]]
        batch.setdefault("replaced", []).append(old)
        write_json(args.plan, batch)
    print(new)


def mark_missing(args: argparse.Namespace) -> None:
    """
    Record that a rerun failed for an infrastructure reason too.

    The design reports such an attempt as missing. Like a rerun, the
    decision comes before any grade, and the reason is logged in the row.
    """
    directory, manifest = load_run(args.directory)
    if manifest.get("mode") != FIRST_ROUND or not manifest.get("rerun_of"):
        raise ValueError("Only a first-round rerun can be reported as missing; rerun the original instead")
    if manifest["status"] in {"prepared", "running"}:
        raise ValueError("This attempt has not ended")
    if manifest["status"] in SCORED_STATUSES:
        raise ValueError(f"The design scores an attempt that ended {manifest['status']}; grade it instead")
    if (directory / "grade").exists():
        raise ValueError("This attempt was already graded, so it cannot be reported as missing")
    if not args.reason.strip():
        raise ValueError("Give the infrastructure reason with --reason")
    manifest["missing_reason"] = args.reason.strip()
    write_json(directory / "run.json", manifest)
    print(f"missing: {directory}")


def preflight_command(args: argparse.Namespace) -> None:
    images = stack_image_ids(args)
    record = first_round.preflight(
        tools(),
        base_image=images["base"],
        stack_images={stack: images[stack] for stack in first_round.STACKS},
        out=args.out.resolve() / f"preflight-{uuid.uuid4().hex[:10]}",
        name="citry-preflight-" + uuid.uuid4().hex[:8],
    )
    print(json.dumps(record, indent=2))
    if not record["passed"]:
        raise ValueError("Preflight failed")


def check_cases_command(args: argparse.Namespace) -> None:
    images = stack_image_ids(args)
    cases_dir = args.cases_dir.resolve()
    identifier = uuid.uuid4().hex[:10]
    record = first_round.check_cases(
        tools(),
        cases_dir=cases_dir,
        names=args.tasks or first_round.case_names(cases_dir),
        base_image=images["base"],
        stack_images={stack: images[stack] for stack in first_round.STACKS},
        out=args.out.resolve() / f"check-cases-{identifier}",
        name="citry-check-" + identifier[:8],
        slow_cpus=args.slow_cpus,
    )
    record["checked_at"] = stamp()
    target = args.out.resolve() / f"check-cases-{identifier}.json"
    write_json(target, record)
    print(json.dumps({key: record[key] for key in ("passed", "problems")}, indent=2))
    print(f"Record saved to {target}")
    if not record["passed"]:
        raise ValueError("check-cases failed: " + "; ".join(record["problems"]))


def grade_patch_command(args: argparse.Namespace) -> None:
    """Grade one patch file, such as a reference patch being written, without an attempt."""
    images = stack_image_ids(args)
    case = first_round.load_case(args.cases_dir.resolve(), args.task)
    identifier = uuid.uuid4().hex[:10]
    record = first_round.grade_patch(
        tools(),
        case=case,
        stack=args.stack,
        stack_image=images[args.stack],
        base_image=images["base"],
        patch=args.patch.resolve() if args.patch else None,
        out=args.out.resolve() / f"grade-{case.name}-{args.stack}-{identifier}",
        name="citry-grade-" + identifier,
        cpus=args.cpus,
    )
    print(
        json.dumps({key: record[key] for key in ("failed", "flaky", "failed_share", "app_started", "runs")}, indent=2)
    )


def report(args: argparse.Namespace) -> None:
    rows = []
    for path in sorted(args.out.resolve().glob("*/run.json")):
        manifest = json.loads(path.read_text())
        if manifest.get("mode") == FIRST_ROUND:
            grading = path.parent / "grade/result.json"
            result = json.loads(read_artifact(grading)) if grading.is_file() and not grading.is_symlink() else None
            rows.append(result_row(manifest, result))
            continue
        grading = path.parent / "grade/result.json"
        try:
            result = json.loads(read_artifact(grading)) if grading.exists() or grading.is_symlink() else {}
        except (OSError, ValueError):
            result = {"passed": False, "status": "invalid_report"}
        rows.append(
            {
                key: manifest.get(key)
                for key in (
                    "id",
                    "agent",
                    "stack",
                    "case",
                    "arm",
                    "model",
                    "effort",
                    "image",
                    "status",
                    "elapsed_seconds",
                    "usage",
                    "cap_fired",
                    "finished",
                    "start_event_findings",
                )
            }
            | {"grade": result}
        )
    print(json.dumps(rows, indent=2))


def execute(args: argparse.Namespace) -> None:
    """Run a prepared order, one trial at a time unless parallel runs were asked for."""
    batch = json.loads(args.plan.read_text())
    parallel = getattr(args, "parallel", 1)
    if parallel < 1:
        raise ValueError("parallel must be positive")
    if batch.get("kind") == FIRST_ROUND:
        execute_first_round(args, batch)
        return
    options = [
        argparse.Namespace(
            directory=Path(directory), auth_volume=args.auth_volume, token_file=getattr(args, "token_file", None)
        )
        for directory in batch["runs"]
    ]
    if parallel == 1:
        for option in options:
            run(option)
            _, manifest = load_run(option.directory)
            if manifest["status"] not in SCORED_STATUSES:
                raise ValueError(f"Batch stopped after {manifest['id']}: {manifest['status']}")
            grade(option)
        return
    # Codex refreshes its login after each trial and copies it back, which
    # parallel trials would overwrite. Claude Code's long-lived token is only read.
    if any(load_run(option.directory)[1]["agent"] != "claude" for option in options):
        raise ValueError(
            "Codex refreshes its login after each trial, so parallel Codex trials would overwrite each other. "
            "Run this plan without --parallel"
        )
    execute_parallel(options, parallel)


def execute_parallel(options: list[argparse.Namespace], parallel: int) -> None:
    """
    Run up to `parallel` attempts at once, starting them in plan order.

    An attempt that ends outside the scored statuses stops new attempts from
    starting; the ones already running finish and are graded.
    """
    halted: list[str] = []

    def attempt(option: argparse.Namespace) -> None:
        if halted or STOP.is_set():
            return
        try:
            run(option)
        except Exception:
            halted.append(str(option.directory))
            raise
        _, manifest = load_run(option.directory)
        if manifest["status"] not in SCORED_STATUSES:
            halted.append(f"{manifest['id']}: {manifest['status']}")
            return
        try:
            grade(option)
        except Exception:
            # A grading failure stops new attempts, as in a one-at-a-time batch.
            halted.append(f"{manifest['id']}: grading failed")
            raise

    errors = []
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        futures = [pool.submit(attempt, option) for option in options]
        try:
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as error:  # noqa: BLE001 - reported after the pool stops
                    errors.append(error)
        except KeyboardInterrupt:
            # Each running attempt sees this, stops its container and records
            # itself as interrupted before the pool shuts down.
            STOP.set()
            raise
    if halted or errors:
        raise ValueError(f"Batch stopped after {', '.join(halted) or errors[0]}")


def add_image_options(command: argparse.ArgumentParser) -> None:
    """The first round's three image tags, which every record turns into IDs."""
    command.add_argument("--base-image", default=BASE_IMAGE)
    for stack in first_round.STACKS:
        command.add_argument(f"--{stack}-image", default=STACK_IMAGES[stack])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="Build the trial, stack and proxy images from their isolated contexts")
    build.add_argument("--image", default=IMAGE)
    build.add_argument("--proxy-image", default=PROXY_IMAGE)
    add_image_options(build)
    build.add_argument(
        "--only",
        choices=("cases", "proxy", "stacks"),
        nargs="+",
        default=["cases", "proxy", "stacks"],
        help="cases: the September image; stacks: the first round's base and stack images",
    )
    auth = sub.add_parser("login", help="Authenticate before any timed runs")
    auth.add_argument("--agent", choices=AGENTS, default="codex")
    auth.add_argument("--image", default=IMAGE)
    auth.add_argument("--method", choices=("device", "api-key", "shell"), default="device")
    auth.add_argument("--auth-file", type=Path)
    auth.add_argument("--token-file", type=Path, help="Where to keep the Claude Code token")
    verification = sub.add_parser("verify", help="Test the harness and reference solutions without model calls")
    verification.add_argument("--image", default=IMAGE)
    verification.add_argument("--proxy-image", default=PROXY_IMAGE)
    add_image_options(verification)
    execution = sub.add_parser("execute", help="Run and grade every prepared trial in plan order")
    execution.add_argument("plan", type=Path)
    execution.add_argument("--auth-volume", default=AUTH_VOLUME)
    execution.add_argument("--token-file", type=Path)
    execution.add_argument("--parallel", type=int, default=1, help="Claude Code attempts to run at once")
    for name in ("prepare", "plan", "schedule"):
        command = sub.add_parser(name)
        command.add_argument("--agent", choices=AGENTS, default="claude" if name == "schedule" else "codex")
        command.add_argument("--image", default=IMAGE)
        command.add_argument("--proxy-image", default=PROXY_IMAGE)
        add_image_options(command)
        command.add_argument("--model", required=True)
        command.add_argument(
            "--effort", choices=sorted(set(EFFORTS["codex"]) | set(EFFORTS["claude"])), default="high"
        )
        # Left unset, a case run uses 900 seconds and the first round 25 minutes.
        command.add_argument("--timeout", type=int)
        # Left unset, a case run uses the default caps; the first round
        # refuses to start without them, since its caps are pre-registered.
        command.add_argument("--max-input-tokens", type=int)
        command.add_argument("--max-output-tokens", type=int)
        command.add_argument("--out", type=Path, default=ROOT / "runs")
        if name == "prepare":
            command.add_argument("--case", choices=CASES)
            command.add_argument("--arm", choices=ARMS)
            command.add_argument("--stack", choices=first_round.STACKS, help="First round: the starter to work in")
            command.add_argument("--cases-dir", type=Path, help="First round: the private task directories")
            command.add_argument("--task", help="First round: a task directory's name")
        elif name == "plan":
            command.add_argument("--cases", choices=CASES, nargs="+", default=["cards", "browser"])
            command.add_argument("--arms", choices=ARMS, nargs="+", default=["homepage", "llms"])
            command.add_argument("--repetitions", type=int, default=2)
            command.add_argument("--seed", type=int, default=17)
        else:
            command.add_argument("--cases-dir", type=Path, required=True)
            command.add_argument("--tasks", nargs="+", help="Task names; all tasks in --cases-dir when left out")
            command.add_argument("--attempts-per-task", type=int, required=True, help="Attempts per task per stack")
            command.add_argument("--seed", type=int, required=True)
            command.add_argument("--attempts-per-window", type=int, required=True)
            command.add_argument("--window-hours", type=float, required=True)
            command.add_argument(
                "--case-check", type=Path, required=True, help="The passing record check-cases wrote for these cases"
            )
            command.add_argument("--stage", choices=("calibration", "pilot", "scored"), required=True)
    for name in ("run", "grade"):
        command = sub.add_parser(name)
        command.add_argument("directory", type=Path)
        if name == "run":
            command.add_argument("--auth-volume", default=AUTH_VOLUME)
            command.add_argument("--token-file", type=Path)
        else:
            command.add_argument("--cases-dir", type=Path, help="First round: where the task's hidden checks are")
            command.add_argument(
                "--agent-caused",
                action="store_true",
                help="First round: score an attempt that ended outside completed, timeout and token_cap",
            )
    command = sub.add_parser("rerun", help="First round: prepare the one rerun of an infrastructure failure")
    command.add_argument("directory", type=Path)
    command.add_argument("--reason", required=True, help="The infrastructure signal, such as a usage-limit error")
    command.add_argument("--plan", type=Path, help="The plan whose block the new attempt joins")
    command = sub.add_parser(
        "missing", help="First round: report a rerun that failed for an infrastructure reason too"
    )
    command.add_argument("directory", type=Path)
    command.add_argument("--reason", required=True, help="The infrastructure signal, such as a usage-limit error")
    command = sub.add_parser("preflight", help="First round: check both starters and the acceptance suite")
    add_image_options(command)
    command.add_argument("--out", type=Path, default=ROOT / "runs")
    command = sub.add_parser("check-cases", help="First round: grade every case's reference and known-bad patches")
    add_image_options(command)
    command.add_argument("--cases-dir", type=Path, required=True)
    command.add_argument("--tasks", nargs="+")
    command.add_argument(
        "--slow-cpus",
        default=first_round.SLOW_CPUS,
        help="CPUs for the second, slow grading of each reference patch",
    )
    command.add_argument("--out", type=Path, default=ROOT / "runs")
    command = sub.add_parser("grade-patch", help="First round: grade one patch file on one stack")
    add_image_options(command)
    command.add_argument("--cases-dir", type=Path, required=True)
    command.add_argument("--task", required=True)
    command.add_argument("--stack", choices=first_round.STACKS, required=True)
    command.add_argument("--patch", type=Path, help="Leave out to grade the unchanged starter")
    command.add_argument("--cpus")
    command.add_argument("--out", type=Path, default=ROOT / "runs")
    command = sub.add_parser("report")
    command.add_argument("--out", type=Path, default=ROOT / "runs")
    args = parser.parse_args()
    actions = {
        "login": login,
        "prepare": prepare,
        "run": run,
        "grade": grade,
        "plan": plan,
        "schedule": schedule,
        "report": report,
        "execute": execute,
        "preflight": preflight_command,
        "check-cases": check_cases_command,
        "grade-patch": grade_patch_command,
        "rerun": rerun,
        "missing": mark_missing,
    }
    if args.command == "build":
        if "cases" in args.only:
            docker("build", "-t", args.image, str(ROOT / "image"))
        if "proxy" in args.only:
            docker("build", "-t", args.proxy_image, str(ROOT / "proxy"))
        if "stacks" in args.only:
            first_round.build_stacks(
                docker, args.base_image, {stack: getattr(args, f"{stack}_image") for stack in first_round.STACKS}
            )
    elif args.command == "verify":
        call(
            [sys.executable, "-m", "unittest", "discover", "-s", str(ROOT / "tests"), "-v"],
            env=os.environ
            | {
                "CITRY_AGENT_EVAL_DOCKER": "1",
                "CITRY_AGENT_EVAL_IMAGE": args.image,
                "CITRY_AGENT_EVAL_PROXY_IMAGE": args.proxy_image,
                "CITRY_AGENT_EVAL_BASE_IMAGE": args.base_image,
                **{
                    f"CITRY_AGENT_EVAL_{stack.upper()}_IMAGE": getattr(args, f"{stack}_image")
                    for stack in first_round.STACKS
                },
            },
        )
    else:
        actions[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError, FileExistsError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
