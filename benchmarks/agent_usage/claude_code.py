"""
Run Claude Code headless in a trial container, and read what it reports.

`run.py` owns the Docker lifecycle. This module holds the parts that are
specific to Claude Code and can be tested without Docker or a model:

- the settings, MCP configuration, command line and environment a trial
  starts Claude Code with;
- the check of each ``system``/``init`` event Claude Code prints against an
  allowlist (the "start-event check"), which marks an attempt contaminated
  when the account or the image brings in anything the benchmark did not
  choose;
- `StreamMonitor`, which reads the stream-json transcript line by line as it
  arrives, removes the login token from it, adds up token usage, and says
  when a token cap is reached;
- the fixed rule that decides whether an attempt "finished".
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ALLOWLIST = ROOT / "claude_allowlist.json"

# Documentation both stacks may reach: Python's, and the test tools both
# starters install and link from their AGENTS.md (Playwright, pytest-django).
SHARED_DOCS: tuple[str, ...] = ("docs.python.org", "playwright.dev", "pytest-django.readthedocs.io")
# Documentation hosts a trial may reach, per stack (the framework a starter
# or case is written for). Each first-round starter's AGENTS.md links only
# hosts on its own list; a test checks that. Both starters are Django
# projects, so both may read the Django docs.
STACK_DOCS: dict[str, tuple[str, ...]] = {
    "citry": ("citry.dev", "vuejs.org", "docs.djangoproject.com", *SHARED_DOCS),
    "django": (
        "docs.djangoproject.com",
        "htmx.org",
        "alpinejs.dev",
        "django-htmx.readthedocs.io",
        "django-filter.readthedocs.io",
        *SHARED_DOCS,
    ),
}

# Hosts Claude Code needs for model calls. The proxy passes them through
# without decrypting, so it never sees the login token.
ANTHROPIC_HOSTS: tuple[str, ...] = ("api.anthropic.com",)

PROXY_ALIAS = "egress-proxy"
PROXY_PORT = 3128
PROXY_URL = f"http://{PROXY_ALIAS}:{PROXY_PORT}"

# Read-only mounts inside the trial container. Claude Code reads managed
# settings from this exact directory on Linux, and the agent cannot edit a
# read-only mount, so these settings hold for the whole attempt.
MANAGED_DIR = "/etc/claude-code"
# The workspace's own settings directory. The trial mounts an empty read-only
# directory here, so neither a starter nor the agent can add project settings,
# whose `env` block could point Claude Code at another API address.
PROJECT_SETTINGS_DIR = "/workspace/.claude"
TRUST_DIR = "/etc/agent-eval-trust"
# A fresh directory on the trial's in-memory home, so no host configuration
# exists and nothing outlives the container.
CONFIG_DIR = "/home/agent/.claude"

TOKEN_VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 - a variable name, not a secret
# Credentials that would make Claude Code bill an API account or reach another
# endpoint instead of the subscription login. `env -u` removes each one.
REMOVED_VARIABLES: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "AWS_BEARER_TOKEN_BEDROCK",
    "OPENAI_API_KEY",
)

# Built-in tools the agent gets. Anything else (the sub-agent tool, web
# search, scheduling, worktree, cloud and browser tools) is left out, and the
# start-event check marks an attempt whose tool list has any other name.
TOOLS: tuple[str, ...] = ("Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "WebFetch", "Write")
# Denied by name as well, in case a tool arrives by another route. "Task" is
# the sub-agent tool's other name.
DISALLOWED_TOOLS: tuple[str, ...] = ("Agent", "Task", "WebSearch")
# Plugins built into the pinned Claude Code. They load even with every
# settings source turned off, so the managed settings switch each one off.
BUILTIN_PLUGINS: tuple[str, ...] = (
    "cc-plugin-agents-md",
    "cc-plugin-plugin-authoring",
    "cc-plugin-privacy",
    "cc-plugin-sec-default",
    "cc-plugin-telemetry",
)

EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

# Default token caps; each run records the values it used.
DEFAULT_MAX_INPUT_TOKENS = 12_000_000
DEFAULT_MAX_OUTPUT_TOKENS = 150_000

REDACTED = "[REDACTED]"
# Claude Code subscription tokens and API keys share this prefix. Removing any
# such string also covers a token the harness did not hand out.
TOKEN_PATTERN = re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}")


def stack_hosts(stack: str) -> dict[str, list[str]]:
    """Return the proxy's two host groups for a stack."""
    return {"tunnel": list(ANTHROPIC_HOSTS), "inspect": list(STACK_DOCS[stack])}


def managed_settings(stack: str) -> dict[str, object]:
    """
    Build the managed settings file a trial's Claude Code reads.

    Managed settings take precedence over every other settings file, and the
    trial mounts this one read-only.
    """
    return {
        "permissions": {
            # `dontAsk` refuses every tool call that no allow rule names, so
            # WebFetch works only for the stack's documentation hosts. A
            # domain rule matches that exact host, not its sub-domains.
            "defaultMode": "dontAsk",
            "allow": [tool for tool in TOOLS if tool != "WebFetch"]
            + [f"WebFetch(domain:{host})" for host in STACK_DOCS[stack]],
            "deny": list(DISALLOWED_TOOLS),
            "disableBypassPermissionsMode": "disable",
        },
        # Rules, hooks and MCP servers from any other settings file (such as
        # a .claude/settings.json in the workspace) are ignored.
        "allowManagedPermissionRulesOnly": True,
        "allowManagedHooksOnly": True,
        "allowManagedMcpServersOnly": True,
        "disableAllHooks": True,
        "enableAllProjectMcpServers": False,
        # Account-level items a subscription login could bring in.
        "disableClaudeAiConnectors": True,
        "syncClaudeAiSkills": False,
        "syncClaudeAiPlugins": False,
        "enabledPlugins": {f"{plugin}@builtin": False for plugin in BUILTIN_PLUGINS},
        "autoMemoryEnabled": False,
        # WebFetch otherwise first asks api.anthropic.com whether a domain is
        # safe; the allow rules and the proxy already decide which hosts work.
        "skipWebFetchPreflight": True,
    }


def mcp_config() -> dict[str, object]:
    """An MCP configuration with no servers, used with ``--strict-mcp-config``."""
    return {"mcpServers": {}}


def command(model: str, effort: str) -> list[str]:
    """
    Build the command run inside the trial container.

    The token is not part of it: `docker exec -e CLAUDE_CODE_OAUTH_TOKEN`
    copies the value from the harness's own environment, so it never appears
    in a process list, a record, or ``docker inspect`` output.
    """
    removed = [part for name in REMOVED_VARIABLES for part in ("-u", name)]
    return [
        "env",
        *removed,
        "claude",
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        # The raw API events carry each response's usage as it grows; the
        # `assistant` events are printed before the response's final output
        # count is known, so the output cap needs these.
        "--include-partial-messages",
        "--model",
        model,
        "--effort",
        effort,
        "--tools",
        ",".join(TOOLS),
        "--disallowedTools",
        ",".join(DISALLOWED_TOOLS),
        "--permission-mode",
        "dontAsk",
        "--strict-mcp-config",
        "--mcp-config",
        f"{MANAGED_DIR}/mcp.json",
        # "project" lets Claude Code read a CLAUDE.md in the workspace (the
        # per-stack starters will ship one). It also loads the workspace's
        # .claude/settings.json, whose permission rules, hooks and MCP
        # servers the managed settings make Claude Code ignore.
        "--setting-sources",
        "project",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]


def container_environment() -> dict[str, str]:
    """Non-secret variables set on the trial container for every process in it."""
    bundle = f"{TRUST_DIR}/ca-bundle.pem"
    return {
        "HTTPS_PROXY": PROXY_URL,
        "HTTP_PROXY": PROXY_URL,
        "https_proxy": PROXY_URL,
        "http_proxy": PROXY_URL,
        # The agent's own development servers run inside the container.
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "no_proxy": "localhost,127.0.0.1,::1",
        # The proxy decrypts documentation traffic with this trial's own
        # certificate authority; these point each tool at a bundle that adds it.
        "NODE_EXTRA_CA_CERTS": f"{TRUST_DIR}/proxy-ca.pem",
        "SSL_CERT_FILE": bundle,
        "REQUESTS_CA_BUNDLE": bundle,
        "CURL_CA_BUNDLE": bundle,
        "GIT_SSL_CAINFO": bundle,
        "PIP_CERT": bundle,
        "CLAUDE_CONFIG_DIR": CONFIG_DIR,
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_BUG_COMMAND": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
        # Offer every allowed tool directly rather than behind a search tool.
        "ENABLE_TOOL_SEARCH": "false",
    }


# --- Login token ---------------------------------------------------------


def default_token_file() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "citry-agent-eval" / "claude-oauth-token"


def store_token(path: Path, token: str, *, repository: Path) -> None:
    """Save the long-lived login token where only this user can read it."""
    token = token.strip()
    if not token or any(character.isspace() for character in token):
        raise ValueError("Paste exactly the token that `claude setup-token` printed")
    path = path.expanduser().absolute()
    if path.resolve().is_relative_to(repository.resolve()):
        raise ValueError("Keep the token file outside the repository, so it cannot be committed")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    # O_EXCL with mode 600 means the file is never readable by others, even briefly.
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(token + "\n")
    temporary.replace(path)


def read_token(path: Path) -> str:
    """Read the token file, refusing one that other users could read."""
    path = path.expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"No Claude login token at {path}; run `python run.py login --agent claude`")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ValueError(f"The token file must have mode 600, not {mode:o}; run `chmod 600 {path}`")
    token = path.read_text().strip()
    if not token:
        raise ValueError(f"The token file {path} is empty; run `python run.py login --agent claude` again")
    return token


def redact(text: str, secrets: tuple[str, ...]) -> str:
    """Remove the login token, and anything shaped like one, from text."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return TOKEN_PATTERN.sub(REDACTED, text)


# --- Start-event check ------------------------------------------------------

# Fields of the init event that list what the session can use. Every name in
# them must be on the allowlist.
LISTED_FIELDS = ("tools", "mcp_servers", "slash_commands", "terminal_slash_commands", "skills", "plugins", "agents")
# Fields that must hold exactly this value: the session works in the trial's
# workspace, and telemetry is off.
REQUIRED_VALUES: dict[str, object] = {"cwd": "/workspace", "analytics_disabled": True}
# Fields with one value that must be one of the allowed values.
SINGLE_FIELDS = ("apiKeySource", "permissionMode", "output_style", "claude_code_version")


def load_allowlist(stack: str, path: Path = ALLOWLIST) -> dict[str, list[str]]:
    """
    Merge the shared allowlist with the stack's additions.

    The file was written by observing the pinned Claude Code's start event in
    the trial image (see the README), so it changes with the pinned version.
    """
    data = json.loads(path.read_text())
    merged = {key: list(values) for key, values in data["common"].items()}
    merged["claude_code_version"] = list(data["claude_code_version"])
    for key, values in data.get("stacks", {}).get(stack, {}).items():
        merged[key] = [*merged.get(key, []), *values]
    return merged


def names(values: object) -> list[str]:
    """Read names from an init-event list whose items are strings or objects."""
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        if isinstance(value, dict):
            result.append(str(value.get("name", json.dumps(value, sort_keys=True))))
        else:
            result.append(str(value))
    return result


def check_init(event: dict, allowlist: dict[str, list[str]], model: str) -> list[str]:
    """
    List everything in an init event that the allowlist does not permit.

    An empty list means the session started with only what the harness chose.
    """
    findings = []
    for key in LISTED_FIELDS:
        if key in event and not isinstance(event[key], list):
            findings.append(f"{key}: expected a list")
            continue
        extra = sorted(set(names(event.get(key))) - set(allowlist.get(key, [])))
        findings.extend(f"{key}: {name}" for name in extra)
    for key in SINGLE_FIELDS:
        value = event.get(key)
        if value is not None and str(value) not in allowlist.get(key, []):
            findings.append(f"{key}: {value}")
    if event.get("model") != model:
        findings.append(f"model: {event.get('model')}")
    for key, expected in REQUIRED_VALUES.items():
        if event.get(key) != expected:
            findings.append(f"{key}: {event.get(key)}")
    return findings


# --- Finished rule ------------------------------------------------------------

# A final message that says work is left undone. The list is fixed in advance
# and not tuned to results; it errs toward calling an attempt unfinished.
UNFINISHED_PATTERNS: tuple[str, ...] = (
    r"\bnot (?:yet )?(?:finished|completed?|implemented|working)\b",
    r"n't (?:yet )?(?:finished|completed?|implemented|working)\b",
    r"\b(?:unfinished|incomplete)\b",
    r"\bpartially (?:done|implemented|complete|completed|working)\b",
    r"\b(?:remaining|outstanding) (?:work|tasks?|items?|steps?|issues?|problems?)\b",
    r"\bstill (?:need|needs) to\b",
    r"\b(?:ran|run|running) out of (?:time|budget|tokens)\b",
    r"\b(?:could not|couldn't|was unable to|were unable to|unable to) (?:finish|complete)\b",
    r"\b(?:did not|didn't) (?:get to|finish|complete)\b",
    # Upper case only, so "the todo list page" is not a match.
    r"(?-i:\bTODO\b)",
)
# A match right after one of these words says the opposite ("No remaining
# issues", "Nothing is incomplete"), which a clean report often says because
# the common prompt asks the agent to report remaining problems.
NEGATIONS = frozenset({"no", "nothing", "none", "zero", "without"})
# How many words before a match the negation check looks at.
NEGATION_WINDOW = 3


def negated(text: str, start: int) -> bool:
    """Say whether a negation word closely precedes position `start` in its sentence."""
    # Clauses end at punctuation too, so the "no" in "no tests yet; remaining
    # work: X" does not reach into the next clause.
    sentence = re.split(r"[.!?;:,\n]", text[:start])[-1]
    words = re.findall(r"[a-z']+", sentence.lower())[-NEGATION_WINDOW:]
    return any(word in NEGATIONS for word in words)


def unfinished_statement(text: str) -> str | None:
    """Return the first phrase of the final message that admits unfinished work."""
    for pattern in UNFINISHED_PATTERNS:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            if not negated(text, match.start()):
                return match.group(0)
    return None


def finished(status: str, result: dict | None, final_message: str) -> bool:
    """
    Apply the fixed rule for a finished attempt.

    An attempt finished when it ended on its own before any cap, Claude Code
    reported success, and the final message is not empty and does not admit
    unfinished work.
    """
    if status != "completed" or not isinstance(result, dict):
        return False
    if result.get("subtype") != "success" or result.get("is_error"):
        return False
    return bool(final_message.strip()) and unfinished_statement(final_message) is None


# --- Stream monitor -----------------------------------------------------------

USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


@dataclass
class StreamMonitor:
    """
    Read the stream-json transcript as it arrives.

    Call `feed` with each line. It returns the line with the token removed,
    for the transcript file, and updates the counts. `stop_reason` becomes
    ``"contaminated"``, ``"input_tokens"`` or ``"output_tokens"`` when the
    attempt must stop.
    """

    max_input_tokens: int
    max_output_tokens: int
    allowlist: dict[str, list[str]]
    model: str
    secrets: tuple[str, ...] = ()
    init_events: list[dict] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    # Claude Code repeats an API response's usage on each of the response's
    # content blocks, so usage is kept per message id and the largest value
    # of each field wins.
    messages: dict[str, dict[str, int]] = field(default_factory=dict)
    result: dict | None = None
    last_text: str = ""
    malformed_lines: int = 0
    tool_uses: dict[str, int] = field(default_factory=dict)
    missing_tools: list[str] = field(default_factory=list)
    current_message: str | None = None
    dropped_deltas: int = 0
    stop_reason: str | None = None

    def feed(self, line: str) -> str | None:
        """Read one line, and return it for the transcript, or None to leave it out."""
        line = redact(line, self.secrets)
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if line.strip():
                self.malformed_lines += 1
            return line
        if not isinstance(event, dict):
            self.malformed_lines += 1
            return line
        self.read(event)
        if event.get("type") == "stream_event" and not self.keeps_stream_event(event.get("event")):
            # A content delta holds a few characters of text or tool input,
            # so a token split across deltas would pass redaction piece by
            # piece. The complete `assistant` events carry the same content.
            self.dropped_deltas += 1
            return None
        return line

    @staticmethod
    def keeps_stream_event(event: object) -> bool:
        """Keep only the raw events that carry usage, not content."""
        return isinstance(event, dict) and event.get("type") in {"message_start", "message_delta", "message_stop"}

    def read(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            self.init_events.append(event)
            # Every init event is checked, not only the first, so a second
            # session start cannot bring in anything new unnoticed.
            found = check_init(event, self.allowlist, self.model)
            self.findings.extend(found)
            # A chosen tool that did not load is not contamination, but it
            # changes what the agent could do, so the record keeps it.
            tools = set(names(event.get("tools")))
            self.missing_tools = sorted(set(TOOLS) - tools)
            if found and self.stop_reason is None:
                self.stop_reason = "contaminated"
        elif kind == "assistant":
            self.read_assistant(event.get("message"))
        elif kind == "stream_event":
            self.read_stream_event(event.get("event"))
        elif kind == "result":
            self.result = event
            if isinstance(event.get("result"), str):
                self.last_text = event["result"]

    def keep_usage(self, identifier: str, usage: object) -> None:
        """Keep the largest value seen for each usage field of one response."""
        if not isinstance(usage, dict):
            return
        kept = self.messages.setdefault(identifier, {})
        for key in USAGE_KEYS:
            value = usage.get(key)
            if isinstance(value, int) and value > kept.get(key, 0):
                kept[key] = value

    def read_stream_event(self, event: object) -> None:
        """
        Read the usage in a raw API event.

        `message_start` names the response and holds its input counts; each
        later `message_delta` holds the output count so far. Sub-agents are
        turned off, so responses stream one at a time.
        """
        if not isinstance(event, dict):
            return
        if event.get("type") == "message_start" and isinstance(event.get("message"), dict):
            message = event["message"]
            self.current_message = str(message.get("id") or f"anonymous-{len(self.messages)}")
            self.keep_usage(self.current_message, message.get("usage"))
        elif event.get("type") == "message_delta" and self.current_message is not None:
            self.keep_usage(self.current_message, event.get("usage"))
        self.check_caps()

    def read_assistant(self, message: object) -> None:
        if not isinstance(message, dict):
            return
        identifier = str(message.get("id") or f"anonymous-{len(self.messages)}")
        self.keep_usage(identifier, message.get("usage"))
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                self.last_text = block["text"]
            elif block.get("type") == "tool_use":
                name = str(block.get("name"))
                self.tool_uses[name] = self.tool_uses.get(name, 0) + 1
        self.check_caps()

    def usage(self) -> dict[str, int]:
        totals = {key: sum(message.get(key, 0) for message in self.messages.values()) for key in USAGE_KEYS}
        # The input cap counts cached input too, so it limits the total prompt size.
        totals["input_including_cached"] = (
            totals["input_tokens"] + totals["cache_creation_input_tokens"] + totals["cache_read_input_tokens"]
        )
        totals["api_responses"] = len(self.messages)
        return totals

    def check_caps(self) -> None:
        if self.stop_reason is not None:
            return
        totals = self.usage()
        if totals["input_including_cached"] >= self.max_input_tokens:
            self.stop_reason = "input_tokens"
        elif totals["output_tokens"] >= self.max_output_tokens:
            self.stop_reason = "output_tokens"

    def final_message(self) -> str:
        return self.last_text
