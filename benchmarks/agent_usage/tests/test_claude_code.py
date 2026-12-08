"""Check the Claude Code settings, start-event check, caps, records and token handling without Docker."""

# unittest keeps host-side verification runnable with Python's standard library.
# ruff: noqa: PT009, PT027

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import claude_code  # noqa: E402 - the harness directory is not a package

MODEL = "claude-test-model"
TOKEN = "sk-ant-oat01-" + "A1b2C3d4" * 10
ALLOWLIST = claude_code.load_allowlist("citry")


def init_event(**changes: object) -> dict:
    """An init event shaped like the pinned Claude Code's, using only allowed names."""
    event: dict = {
        "type": "system",
        "subtype": "init",
        "cwd": "/workspace",
        "session_id": "00000000-0000-0000-0000-000000000000",
        "tools": list(claude_code.TOOLS),
        "mcp_servers": [],
        "model": MODEL,
        "permissionMode": ALLOWLIST["permissionMode"][0],
        "slash_commands": list(ALLOWLIST["slash_commands"]),
        "apiKeySource": ALLOWLIST["apiKeySource"][0],
        "output_style": ALLOWLIST["output_style"][0],
        "claude_code_version": ALLOWLIST["claude_code_version"][0],
        "analytics_disabled": True,
        "agents": list(ALLOWLIST["agents"]),
        "skills": list(ALLOWLIST["skills"]),
        "plugins": [],
    }
    event.update(changes)
    return event


def assistant(message_id: str, *, text: str = "", tool: str = "", **usage: object) -> dict:
    content: list[dict] = []
    if text:
        content.append({"type": "text", "text": text})
    if tool:
        content.append({"type": "tool_use", "id": "toolu_1", "name": tool, "input": {}})
    return {"type": "assistant", "message": {"id": message_id, "content": content, "usage": usage}}


def monitor(max_input: int = 1_000, max_output: int = 100) -> claude_code.StreamMonitor:
    return claude_code.StreamMonitor(
        max_input_tokens=max_input,
        max_output_tokens=max_output,
        allowlist=ALLOWLIST,
        model=MODEL,
        secrets=(TOKEN,),
    )


def feed(stream: claude_code.StreamMonitor, *events: object) -> list[str | None]:
    return [stream.feed(json.dumps(event)) for event in events]


class StartEventTests(unittest.TestCase):
    """The start-event check marks anything outside the allowlist."""

    def test_clean_start_has_no_findings(self) -> None:
        self.assertEqual(claude_code.check_init(init_event(), ALLOWLIST, MODEL), [])

    def test_extra_skill_is_contamination(self) -> None:
        event = init_event(skills=[*ALLOWLIST["skills"], "synced-account-skill"])
        self.assertEqual(claude_code.check_init(event, ALLOWLIST, MODEL), ["skills: synced-account-skill"])

    def test_extra_mcp_server_is_contamination(self) -> None:
        event = init_event(mcp_servers=[{"name": "claude.ai Gmail", "status": "connected"}])
        self.assertEqual(claude_code.check_init(event, ALLOWLIST, MODEL), ["mcp_servers: claude.ai Gmail"])

    def test_extra_tool_plugin_or_command_is_contamination(self) -> None:
        event = init_event(
            tools=[*claude_code.TOOLS, "WebSearch"],
            plugins=[{"name": "helper", "path": "/x"}],
            slash_commands=[*ALLOWLIST["slash_commands"], "my-command"],
        )
        findings = claude_code.check_init(event, ALLOWLIST, MODEL)
        self.assertEqual(findings, ["tools: WebSearch", "slash_commands: my-command", "plugins: helper"])

    def test_api_key_login_wrong_model_and_bad_shape_are_contamination(self) -> None:
        event = init_event(apiKeySource="ANTHROPIC_API_KEY", model="other-model", tools="Bash")
        findings = claude_code.check_init(event, ALLOWLIST, MODEL)
        self.assertIn("apiKeySource: ANTHROPIC_API_KEY", findings)
        self.assertIn("model: other-model", findings)
        self.assertIn("tools: expected a list", findings)

    def test_other_version_is_contamination_and_missing_tool_is_recorded(self) -> None:
        event = init_event(claude_code_version="0.0.1", tools=["Bash", "Read"])
        self.assertEqual(claude_code.check_init(event, ALLOWLIST, MODEL), ["claude_code_version: 0.0.1"])
        stream = monitor()
        feed(stream, init_event(tools=[tool for tool in claude_code.TOOLS if tool != "WebFetch"]))
        self.assertIsNone(stream.stop_reason)
        self.assertEqual(stream.missing_tools, ["WebFetch"])

    def test_monitor_stops_on_first_or_later_contaminated_start(self) -> None:
        stream = monitor()
        feed(stream, init_event())
        self.assertIsNone(stream.stop_reason)
        feed(stream, init_event(mcp_servers=[{"name": "connector", "status": "pending"}]))
        self.assertEqual(stream.stop_reason, "contaminated")
        self.assertEqual(stream.findings, ["mcp_servers: connector"])
        self.assertEqual(len(stream.init_events), 2)


class CapTests(unittest.TestCase):
    """Token caps are read from usage as each line arrives."""

    def test_usage_is_counted_once_per_message(self) -> None:
        stream = monitor(max_input=10_000, max_output=10_000)
        # One API response split into two content-block events repeats its usage.
        cached: dict[str, Any] = {
            "input_tokens": 5,
            "cache_creation_input_tokens": 100,
            "cache_read_input_tokens": 400,
        }
        feed(
            stream,
            assistant("msg_1", text="Thinking", output_tokens=3, **cached),
            assistant("msg_1", tool="Bash", output_tokens=9, **cached),
            assistant("msg_2", text="Done", input_tokens=7, cache_read_input_tokens=500, output_tokens=4),
        )
        totals = stream.usage()
        self.assertEqual(totals["input_including_cached"], 5 + 100 + 400 + 7 + 500)
        self.assertEqual(totals["output_tokens"], 13)
        self.assertEqual(totals["api_responses"], 2)
        self.assertEqual(stream.tool_uses, {"Bash": 1})
        self.assertIsNone(stream.stop_reason)

    def test_input_cap_counts_cached_input(self) -> None:
        stream = monitor(max_input=1_000, max_output=100)
        feed(stream, assistant("msg_1", input_tokens=1, cache_read_input_tokens=600, output_tokens=1))
        self.assertIsNone(stream.stop_reason)
        feed(stream, assistant("msg_2", input_tokens=1, cache_read_input_tokens=398, output_tokens=1))
        self.assertEqual(stream.stop_reason, "input_tokens")

    def test_output_cap_reads_raw_api_events(self) -> None:
        # Claude Code prints a response's `assistant` events before the final
        # output count is known; the raw `message_delta` events carry it.
        stream = monitor(max_input=1_000_000, max_output=100)
        start = {"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 5, "output_tokens": 1}}}
        feed(
            stream,
            {"type": "stream_event", "event": start},
            assistant("msg_1", text="part", input_tokens=5, output_tokens=1),
            {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 60}}},
        )
        self.assertEqual(stream.usage()["output_tokens"], 60)
        self.assertIsNone(stream.stop_reason)
        feed(stream, {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 120}}})
        self.assertEqual(stream.stop_reason, "output_tokens")
        self.assertEqual(stream.usage()["api_responses"], 1)

    def test_wrong_workspace_or_telemetry_is_contamination(self) -> None:
        event = init_event(cwd="/home/agent", analytics_disabled=False)
        self.assertEqual(
            claude_code.check_init(event, ALLOWLIST, MODEL), ["cwd: /home/agent", "analytics_disabled: False"]
        )

    def test_output_cap_is_separate(self) -> None:
        stream = monitor(max_input=1_000_000, max_output=100)
        feed(stream, *(assistant(f"msg_{n}", input_tokens=1, output_tokens=30) for n in range(4)))
        self.assertEqual(stream.stop_reason, "output_tokens")

    def test_first_cap_reached_is_kept(self) -> None:
        stream = monitor(max_input=10, max_output=10)
        feed(stream, assistant("msg_1", input_tokens=20, output_tokens=1), assistant("msg_2", output_tokens=50))
        self.assertEqual(stream.stop_reason, "input_tokens")

    def test_malformed_lines_are_counted_not_fatal(self) -> None:
        stream = monitor()
        stream.feed("not json")
        stream.feed("[]")
        stream.feed("")
        self.assertEqual(stream.malformed_lines, 2)


class RecordTests(unittest.TestCase):
    """The transcript loses the token, and the finished rule is fixed."""

    def test_token_is_removed_from_transcript_lines(self) -> None:
        stream = monitor()
        tool_result = {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "content": f"{claude_code.TOKEN_VARIABLE}={TOKEN}\n"}]},
        }
        line = stream.feed(json.dumps(tool_result))
        assert line is not None  # noqa: S101 - a tool result is always kept
        self.assertNotIn(TOKEN, line)
        self.assertIn(claude_code.REDACTED, line)
        # A token the harness did not hand out is removed too.
        other = "sk-ant-api03-" + "Z" * 40
        self.assertNotIn(other, claude_code.redact(f"key {other}", ()))

    def test_content_deltas_are_left_out_of_the_transcript(self) -> None:
        # A token split across small deltas would pass redaction piece by piece.
        stream = monitor(max_input=1_000_000, max_output=1_000)
        start = {"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 5}}}
        pieces = [TOKEN[index : index + 9] for index in range(0, len(TOKEN), 9)]
        deltas = [
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}}
            for piece in pieces
        ]
        lines = feed(
            stream,
            {"type": "stream_event", "event": start},
            *({"type": "stream_event", "event": delta} for delta in deltas),
            {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 30}}},
        )
        kept = [line for line in lines if line is not None]
        self.assertEqual(len(kept), 2)
        self.assertNotIn(pieces[1], "".join(kept))
        self.assertEqual(stream.dropped_deltas, len(pieces))
        self.assertEqual(stream.usage()["output_tokens"], 30)

    def test_finished_rule(self) -> None:
        success = {"type": "result", "subtype": "success", "is_error": False}
        self.assertTrue(claude_code.finished("completed", success, "Implemented the page and ran the tests."))
        for message in (
            "The filter is not yet implemented.",
            "Most of it works, but the dialog isn't finished.",
            "Remaining work: the empty state.",
            "I ran out of time before the export.",
            "TODO: wire the button.",
            "I still need to add tests.",
        ):
            with self.subTest(message=message):
                self.assertIsNotNone(claude_code.unfinished_statement(message))
                self.assertFalse(claude_code.finished("completed", success, message))
        for message in (
            "No remaining issues.",
            "Nothing is incomplete; all six tests pass.",
            "Done, with no outstanding problems.",
        ):
            with self.subTest(message=message):
                self.assertTrue(claude_code.finished("completed", success, message))
        # A negation in an earlier sentence or clause does not hide a later admission.
        self.assertFalse(claude_code.finished("completed", success, "No errors. The export is not finished."))
        self.assertFalse(claude_code.finished("completed", success, "No tests yet; remaining work: the export."))
        self.assertTrue(claude_code.finished("completed", success, "Built the todo list page."))
        self.assertFalse(claude_code.finished("completed", success, "  "))
        self.assertFalse(claude_code.finished("token_cap", success, "Done."))
        self.assertFalse(claude_code.finished("timeout", success, "Done."))
        self.assertFalse(claude_code.finished("completed", success | {"is_error": True}, "Done."))
        self.assertFalse(claude_code.finished("completed", success | {"subtype": "error_max_turns"}, "Done."))
        self.assertFalse(claude_code.finished("completed", None, "Done."))

    def test_final_message_prefers_result_text(self) -> None:
        stream = monitor()
        feed(
            stream,
            assistant("msg_1", text="Working on it", output_tokens=1),
            {"type": "result", "subtype": "success", "is_error": False, "result": "All done."},
        )
        self.assertEqual(stream.final_message(), "All done.")


class SettingsTests(unittest.TestCase):
    """The settings and command give the agent only the chosen tools and hosts."""

    def test_web_fetch_is_limited_to_the_stack_docs(self) -> None:
        for stack, hosts in claude_code.STACK_DOCS.items():
            with self.subTest(stack=stack):
                permissions = claude_code.managed_settings(stack)["permissions"]
                assert isinstance(permissions, dict)  # noqa: S101 - narrows the type for the checks below
                fetch = [rule for rule in permissions["allow"] if rule.startswith("WebFetch")]
                self.assertEqual(fetch, [f"WebFetch(domain:{host})" for host in hosts])
                self.assertNotIn("WebFetch", permissions["allow"])
                for tool in ("Agent", "Task", "WebSearch"):
                    self.assertIn(tool, permissions["deny"])
                self.assertEqual(permissions["defaultMode"], "dontAsk")

    def test_proxy_hosts_match_the_stack(self) -> None:
        hosts = claude_code.stack_hosts("django")
        self.assertEqual(hosts["tunnel"], ["api.anthropic.com"])
        self.assertIn("docs.djangoproject.com", hosts["inspect"])
        self.assertNotIn("citry.dev", hosts["inspect"])

    def test_command_carries_no_secret_and_removes_api_keys(self) -> None:
        command = claude_code.command(MODEL, "high")
        self.assertNotIn(TOKEN, " ".join(command))
        self.assertEqual(command[0], "env")
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
            self.assertIn(name, command[: command.index("claude")])
        self.assertIn("--strict-mcp-config", command)
        self.assertNotIn("--dangerously-skip-permissions", command)
        environment = claude_code.container_environment()
        self.assertNotIn(claude_code.TOKEN_VARIABLE, environment)
        self.assertEqual(environment["CLAUDE_CONFIG_DIR"], claude_code.CONFIG_DIR)
        self.assertEqual(claude_code.mcp_config(), {"mcpServers": {}})


class TokenFileTests(unittest.TestCase):
    """The login token is stored with mode 600 outside the repository."""

    def test_store_and_read(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config" / "token"
            claude_code.store_token(path, f"  {TOKEN}\n", repository=ROOT)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(claude_code.read_token(path), TOKEN)
            # Storing again replaces the token.
            claude_code.store_token(path, TOKEN + "x", repository=ROOT)
            self.assertEqual(claude_code.read_token(path), TOKEN + "x")

    def test_refuses_readable_file_repository_path_and_bad_input(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "token"
            path.write_text(TOKEN)
            os.chmod(path, 0o644)  # noqa: PTH101 - set the mode the check refuses
            with self.assertRaises(ValueError):
                claude_code.read_token(path)
            with self.assertRaises(ValueError):
                claude_code.read_token(Path(temporary) / "missing")
            with self.assertRaises(ValueError):
                claude_code.store_token(Path(temporary) / "other", "two words", repository=ROOT)
        with self.assertRaises(ValueError):
            claude_code.store_token(ROOT / "runs" / "token", TOKEN, repository=ROOT)


if __name__ == "__main__":
    unittest.main()
