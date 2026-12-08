"""Check the first round's workspace, prompt, order, cases and scoring without Docker."""

# unittest keeps host-side verification runnable with Python's standard library.
# ruff: noqa: PT009, PT027

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("agent_usage_runner_first_round", ROOT / "run.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
first_round = runner.first_round
claude_code = runner.claude_code

SAMPLE = ROOT / "sample_cases"
IMAGES = {"base": "sha256:base", "django": "sha256:django", "citry": "sha256:citry"}


def options(directory: Path, **changes: object) -> argparse.Namespace:
    values = {
        "agent": "claude",
        "stack": "django",
        "cases_dir": SAMPLE,
        "task": "footer",
        "model": "claude-test-model",
        "effort": "medium",
        "timeout": None,
        "max_input_tokens": 1000,
        "max_output_tokens": 100,
        "out": directory,
        "proxy_image": "proxy",
    }
    return argparse.Namespace(**(values | changes))


class StarterTests(unittest.TestCase):
    """Both starters reach the agent in the same form."""

    def test_instructions_have_the_same_form(self) -> None:
        for stack in first_round.STACKS:
            with self.subTest(stack=stack):
                files = first_round.starter_files(stack)
                self.assertEqual((first_round.STARTERS / stack / "CLAUDE.md").read_text().strip(), "@AGENTS.md")
                self.assertIn("start.sh", files)
                # The trial hides .claude/ behind an empty read-only mount.
                self.assertFalse(any(name.startswith(".claude/") for name in files))

    def test_every_linked_docs_host_is_reachable(self) -> None:
        # A link in AGENTS.md that the proxy refuses would cost one side a
        # wasted fetch, so each starter may link only its own stack's hosts.
        for stack in first_round.STACKS:
            with self.subTest(stack=stack):
                text = (first_round.STARTERS / stack / "AGENTS.md").read_text()
                hosts = set(re.findall(r"https://([a-z0-9.-]+)", text))
                self.assertTrue(hosts)
                self.assertLessEqual(hosts, set(claude_code.STACK_DOCS[stack]))

    def test_copy_has_only_tracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "copy"
            first_round.copy_starter("citry", target)
            copied = sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file())
            self.assertEqual(copied, sorted(first_round.starter_files("citry")))
            self.assertTrue((target / "start.sh").stat().st_mode & 0o100)

    def test_shared_pins_hold_only_what_both_locks_pin_alike(self) -> None:
        pins = first_round.shared_pins()
        self.assertEqual(pins["django"], "6.1.3")
        self.assertIn("pytest", pins)
        self.assertIn("playwright", pins)
        for name in ("citry", "django-htmx", "django-filter", "djlint"):
            self.assertNotIn(name, pins)

    def test_build_context_holds_only_pins_and_build_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            first_round.write_build_context(Path(temporary))
            self.assertEqual(
                sorted(path.name for path in Path(temporary).iterdir()),
                [
                    "Dockerfile",
                    "citry.lock",
                    "django.lock",
                    "grader-requirements.txt",
                    "record_versions.py",
                    "shared-requirements.txt",
                ],
            )


class PromptTests(unittest.TestCase):
    def test_prompt_names_no_framework(self) -> None:
        template = first_round.PROMPT_TEMPLATE.read_text()
        self.assertEqual(first_round.framework_words(template), [])
        self.assertEqual(first_round.framework_words("Use Django or VUE"), ["django", "vue"])

    def test_prompt_is_the_template_then_the_task(self) -> None:
        text = first_round.prompt_text("Add a footer.\n", 1500)
        self.assertIn("You have 25 minutes.", text)
        self.assertTrue(text.endswith("## Task\n\nAdd a footer.\n"))


class CaseTests(unittest.TestCase):
    def test_sample_case_loads(self) -> None:
        case = first_round.load_case(SAMPLE, "footer")
        self.assertEqual(
            case.requirement_ids(), ["footer-on-project-list", "footer-on-project-page", first_round.BROWSER_ERRORS]
        )
        self.assertEqual(len(case.known_bad["django"]), 2)
        self.assertEqual(first_round.case_names(SAMPLE), ["footer"])

    def copy_sample(self, temporary: str) -> Path:
        cases = Path(temporary) / "cases"
        shutil.copytree(SAMPLE, cases)
        return cases

    def test_bad_layouts_are_refused(self) -> None:
        def missing_reference(case: Path) -> None:
            (case / "reference/citry.patch").unlink()

        def unknown_requirement(case: Path) -> None:
            config = json.loads((case / "case.json").read_text())
            config["known_bad"]["django"][0]["must_fail"] = ["no-such-requirement"]
            (case / "case.json").write_text(json.dumps(config))

        def no_known_bad(case: Path) -> None:
            config = json.loads((case / "case.json").read_text())
            config["known_bad"]["citry"] = []
            (case / "case.json").write_text(json.dumps(config))

        def reserved_name(case: Path) -> None:
            config = json.loads((case / "case.json").read_text())
            config["requirements"][first_round.BROWSER_ERRORS] = "taken"
            (case / "case.json").write_text(json.dumps(config))

        def symbolic_link(case: Path) -> None:
            (case / "tests/link.py").symlink_to("/etc/hostname")

        def task_names_a_framework(case: Path) -> None:
            (case / "task.md").write_text("Add a footer with an htmx swap.")

        for change in (
            missing_reference,
            unknown_requirement,
            no_known_bad,
            reserved_name,
            symbolic_link,
            task_names_a_framework,
        ):
            with self.subTest(change=change.__name__), tempfile.TemporaryDirectory() as temporary:
                cases = self.copy_sample(temporary)
                change(cases / "footer")
                with self.assertRaises(ValueError):
                    first_round.load_case(cases, "footer")


class OrderTests(unittest.TestCase):
    def test_blocks_hold_both_stacks_of_one_task(self) -> None:
        blocks = first_round.block_order(["a", "b", "c"], 6, seed=11)
        self.assertEqual(len(blocks), 18)
        for block in blocks:
            self.assertEqual(sorted(attempt["stack"] for attempt in block), sorted(first_round.STACKS))
            self.assertEqual(len({attempt["task"] for attempt in block}), 1)
        # Each task and stack runs exactly six times.
        attempts = [(attempt["task"], attempt["stack"]) for block in blocks for attempt in block]
        self.assertTrue(all(attempts.count(pair) == 6 for pair in set(attempts)))

    def test_seed_fixes_the_order_and_neither_stack_always_leads(self) -> None:
        first = first_round.block_order(["a", "b"], 6, seed=3)
        self.assertEqual(first, first_round.block_order(["a", "b"], 6, seed=3))
        self.assertNotEqual(first, first_round.block_order(["a", "b"], 6, seed=4))
        self.assertEqual({block[0]["stack"] for block in first}, set(first_round.STACKS))

    def test_window_budget_starts_whole_blocks(self) -> None:
        now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
        blocks = [["a1", "a2"], ["b1", "b2"], ["c1", "c2"]]
        batch = {"window_hours": 5, "attempts_per_window": 4, "blocks": blocks}
        manifests = {name: {"status": "prepared"} for block in blocks for name in block}
        self.assertEqual(runner.next_blocks(batch, manifests, now), [["a1", "a2"], ["b1", "b2"]])
        # Two attempts started an hour ago: room for one more block only.
        for name in ("a1", "a2"):
            manifests[name] = {"status": "completed", "started_at": (now - timedelta(hours=1)).isoformat()}
        self.assertEqual(runner.next_blocks(batch, manifests, now), [["b1", "b2"]])
        for name in ("b1", "b2"):
            manifests[name] = {"status": "completed", "started_at": (now - timedelta(minutes=30)).isoformat()}
        with self.assertRaisesRegex(ValueError, "next block can start after 2026-12-08T16:00"):
            runner.next_blocks(batch, manifests, now)
        # Six hours later the first two starts no longer count.
        self.assertEqual(runner.next_blocks(batch, manifests, now + timedelta(hours=4, minutes=1)), [["c1", "c2"]])

    def test_half_done_block_finishes_first(self) -> None:
        now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
        batch = {"window_hours": 5, "attempts_per_window": 2, "blocks": [["a1", "a2"], ["b1", "b2"]]}
        manifests = {name: {"status": "prepared"} for name in ("a2", "b1", "b2")}
        manifests["a1"] = {"status": "agent_error", "started_at": (now - timedelta(hours=6)).isoformat()}
        self.assertEqual(runner.next_blocks(batch, manifests, now), [["a2"]])


class ScoringTests(unittest.TestCase):
    case = first_round.load_case(SAMPLE, "footer")

    @staticmethod
    def report(**checks: dict) -> dict:
        return {"checks": checks, "collection_errors": []}

    def test_flake_rule(self) -> None:
        results = first_round.final_results(
            {"a": [True], "b": [False, True, True], "c": [False, True, False], "d": [False, False, False]}
        )
        self.assertEqual(
            {name: result["passed"] for name, result in results.items()},
            dict.fromkeys("ab", True) | dict.fromkeys("cd", False),
        )
        self.assertEqual([name for name, result in results.items() if result["flaky"]], ["b", "c"])

    def test_outcomes_per_requirement_and_browser_errors(self) -> None:
        done = {"setup": "passed", "call": "passed", "teardown": "passed"}
        report = self.report(
            one={"requirement": "footer-on-project-list", "passed": True, "page_errors": ["boom"], "phases": done},
            two={"requirement": "footer-on-project-page", "passed": False, "page_errors": [], "phases": done},
        )
        outcomes = first_round.requirement_outcomes(report, self.case, full_run=True)
        self.assertEqual(
            outcomes,
            {"footer-on-project-list": True, "footer-on-project-page": False, first_round.BROWSER_ERRORS: False},
        )
        rerun = first_round.checks_for(report, {"footer-on-project-page", first_round.BROWSER_ERRORS})
        self.assertEqual(rerun, ["one", "two"])

    def test_run_stopped_by_the_time_limit(self) -> None:
        # The plugin wrote the report after collection; the first check
        # finished, the second never did.
        report = self.report(
            one={
                "requirement": "footer-on-project-list",
                "passed": True,
                "page_errors": [],
                "phases": {"setup": "passed", "call": "passed", "teardown": "passed"},
            },
            two={"requirement": "footer-on-project-page", "passed": False, "page_errors": [], "phases": {}},
        ) | {"timed_out": True, "found": True}
        outcomes = first_round.requirement_outcomes(report, self.case, full_run=True)
        self.assertEqual(outcomes["footer-on-project-page"], False)
        self.assertEqual(outcomes["footer-on-project-list"], True)
        self.assertEqual(outcomes[first_round.BROWSER_ERRORS], True)
        # A rerun in which no check finished cannot pass the browser requirement.
        unfinished = self.report(
            two={"requirement": "footer-on-project-page", "passed": False, "page_errors": [], "phases": {}}
        )
        outcomes = first_round.requirement_outcomes(unfinished, self.case, full_run=False)
        self.assertEqual(outcomes[first_round.BROWSER_ERRORS], False)

    def test_every_page_failed_reads_the_page_loads(self) -> None:
        def run(*statuses: int) -> dict:
            pages = [{"path": "/login/", "status": 200}] + [
                {"path": f"/{n}/", "status": s} for n, s in enumerate(statuses)
            ]
            return self.report(one={"requirement": "footer-on-project-list", "pages": pages})

        self.assertTrue(first_round.every_page_failed(run(500, 404)))
        self.assertFalse(first_round.every_page_failed(run(500, 200)))
        # Only the login page loaded: nothing to judge by.
        self.assertFalse(first_round.every_page_failed(run()))

    def test_broken_checks_are_a_grader_error(self) -> None:
        bad = {
            "no marker": self.report(one={"requirement": None, "passed": True}),
            "unknown": self.report(one={"requirement": "other", "passed": True}),
            "uncovered": self.report(one={"requirement": "footer-on-project-list", "passed": True}),
            "not loaded": {"checks": {}, "collection_errors": ["test_x.py: SyntaxError"]},
            "no report": {"checks": {}, "collection_errors": [], "found": False},
        }
        for name, report in bad.items():
            with self.subTest(name=name), self.assertRaises(first_round.GraderError):
                first_round.requirement_outcomes(report, self.case, full_run=True)

    def test_failed_share_counts_a_group_once(self) -> None:
        results = first_round.final_results(
            {
                "footer-on-project-list": [False] * 3,
                "footer-on-project-page": [False] * 3,
                first_round.BROWSER_ERRORS: [True],
            }
        )
        self.assertAlmostEqual(first_round.failed_share(results, self.case), 2 / 3, places=5)
        grouped = first_round.Case(
            **(vars(self.case) | {"groups": (("footer-on-project-list", "footer-on-project-page"),)})
        )
        self.assertAlmostEqual(first_round.failed_share(results, grouped), 1 / 2, places=5)


class PrepareTests(unittest.TestCase):
    def test_prepare_records_what_the_win_rule_needs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            directory = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            manifest = json.loads((directory / "run.json").read_text())
            self.assertEqual(manifest["mode"], runner.FIRST_ROUND)
            self.assertEqual((manifest["stack"], manifest["task"]), ("django", "footer"))
            self.assertEqual(manifest["image"], "sha256:django")
            self.assertEqual(manifest["images"], IMAGES)
            self.assertEqual(manifest["timeout_seconds"], 25 * 60)
            self.assertEqual(manifest["egress"]["inspect"], list(claude_code.STACK_DOCS["django"]))
            self.assertEqual(manifest["prompt_template_sha256"], runner.digest(first_round.PROMPT_TEMPLATE))
            self.assertEqual(manifest["case_sha256"], first_round.load_case(SAMPLE, "footer").sha256)
            workspace = directory / "workspace"
            self.assertEqual((workspace / "CLAUDE.md").read_text().strip(), "@AGENTS.md")
            self.assertFalse((workspace / "db.sqlite3").exists())
            # The hidden checks never enter the attempt's directory.
            self.assertFalse(any(path.name == "test_footer.py" for path in directory.rglob("*")))
            # The prompt is the same for the other stack.
            other = runner.prepare_first_round(options(Path(temporary), stack="citry"), images=IMAGES)
            self.assertEqual((other / "prompt.md").read_text(), (directory / "prompt.md").read_text())

    def test_prepare_refuses_missing_pre_registered_values(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            for change in (
                {"max_input_tokens": None},
                {"max_output_tokens": None},
                {"agent": "codex"},
                {"task": "missing"},
                {"model": "sonnet"},
            ):
                with self.subTest(change=change), self.assertRaises((ValueError, FileNotFoundError)):
                    runner.prepare_first_round(options(Path(temporary), **change), images=IMAGES)

    def test_rerun_takes_the_old_attempts_place_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            old = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            path, manifest = runner.load_run(old)
            manifest.update(status="agent_error", started_at="2026-12-08T10:00:00+00:00", block=1, stage="scored")
            runner.write_json(path / "run.json", manifest)
            plan = Path(temporary) / "plan.json"
            plan.write_text(json.dumps({"blocks": [[str(old), "other"]], "runs": [str(old), "other"]}))
            arguments = argparse.Namespace(directory=old, reason="usage limit reached", plan=plan)
            runner.rerun(arguments)
            batch = json.loads(plan.read_text())
            new = Path(batch["blocks"][0][0])
            self.assertNotEqual(new, old)
            self.assertEqual(batch["replaced"], [str(old)])
            fresh = json.loads((new / "run.json").read_text())
            self.assertEqual((fresh["status"], fresh["rerun_of"], fresh["block"]), ("prepared", manifest["id"], 1))
            self.assertEqual((fresh["stage"], fresh["images"]), ("scored", IMAGES))
            # The old attempt's start still counts against the usage window.
            manifests = {str(new): fresh, "other": {"status": "prepared"}}
            now = datetime(2026, 12, 8, 11, tzinfo=timezone.utc)
            window = {"window_hours": 5, "attempts_per_window": 2, "blocks": batch["blocks"]}
            with self.assertRaises(ValueError):
                runner.next_blocks(window, manifests, now, [json.loads((old / "run.json").read_text())])
            # Only one rerun, and none of a rerun.
            with self.assertRaises(ValueError):
                runner.rerun(arguments)
            # Nor of an attempt someone already graded.
            graded = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            path, manifest = runner.load_run(graded)
            manifest["status"] = "completed"
            runner.write_json(path / "run.json", manifest)
            (graded / "grade").mkdir()
            with self.assertRaisesRegex(ValueError, "already graded"):
                runner.rerun(argparse.Namespace(directory=graded, reason="late", plan=None))
            path, fresh = runner.load_run(new)
            fresh["status"] = "agent_error"
            runner.write_json(path / "run.json", fresh)
            with self.assertRaises(ValueError):
                runner.rerun(argparse.Namespace(directory=new, reason="again", plan=None))

    def test_grade_refuses_an_undecided_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            directory = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            path, manifest = runner.load_run(directory)
            manifest["status"] = "agent_error"
            runner.write_json(path / "run.json", manifest)
            with self.assertRaisesRegex(ValueError, "--agent-caused"):
                runner.grade(argparse.Namespace(directory=directory, cases_dir=SAMPLE, agent_caused=False))

    def test_grade_refuses_an_infrastructure_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            directory = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            path, manifest = runner.load_run(directory)
            manifest["status"] = "harness_error"
            runner.write_json(path / "run.json", manifest)
            with self.assertRaisesRegex(ValueError, "infrastructure failure"):
                runner.grade(argparse.Namespace(directory=directory, cases_dir=SAMPLE, agent_caused=True))

    def test_capped_and_timed_out_attempts_are_scored_not_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            directory = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            path, manifest = runner.load_run(directory)
            for status in ("completed", "token_cap", "timeout"):
                manifest["status"] = status
                runner.write_json(path / "run.json", manifest)
                with self.subTest(status), self.assertRaisesRegex(ValueError, "grade it instead"):
                    runner.rerun(argparse.Namespace(directory=directory, reason="outage", plan=None))

    def test_missing_marks_only_an_ungraded_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(runner, "image_id", return_value="sha256:proxy"):
            old = runner.prepare_first_round(options(Path(temporary)), images=IMAGES)
            path, manifest = runner.load_run(old)
            manifest["status"] = "agent_error"
            runner.write_json(path / "run.json", manifest)
            # An original gets a rerun, not a missing mark.
            with self.assertRaisesRegex(ValueError, "Only a first-round rerun"):
                runner.mark_missing(argparse.Namespace(directory=old, reason="outage"))
            runner.rerun(argparse.Namespace(directory=old, reason="usage limit", plan=None))
            # An attempt's directory is named after its id.
            new = old.parent / json.loads((old / "run.json").read_text())["rerun_by"]
            path, fresh = runner.load_run(new)
            with self.assertRaisesRegex(ValueError, "has not ended"):
                runner.mark_missing(argparse.Namespace(directory=new, reason="outage"))
            fresh["status"] = "agent_error"
            runner.write_json(path / "run.json", fresh)
            runner.mark_missing(argparse.Namespace(directory=new, reason="provider outage"))
            fresh = json.loads((new / "run.json").read_text())
            self.assertEqual(fresh["missing_reason"], "provider outage")
            self.assertEqual(runner.result_row(fresh, None)["missing_reason"], "provider outage")
            # Once reported missing, it cannot be graded after all.
            with self.assertRaisesRegex(ValueError, "reported missing"):
                runner.grade(argparse.Namespace(directory=new, cases_dir=SAMPLE, agent_caused=True))
            # The design scores a completed attempt, so it cannot be reported missing.
            fresh["status"] = "completed"
            runner.write_json(path / "run.json", fresh)
            with self.assertRaisesRegex(ValueError, "grade it instead"):
                runner.mark_missing(argparse.Namespace(directory=new, reason="looked bad"))

    def test_row_counts_every_token_kind(self) -> None:
        manifest = {
            "id": "x",
            "status": "token_cap",
            "usage": {
                "input_tokens": 1,
                "cache_creation_input_tokens": 10,
                "cache_read_input_tokens": 100,
                "output_tokens": 1000,
                "input_including_cached": 111,
            },
        }
        row = runner.result_row(manifest, None)
        self.assertEqual(row["tokens"], 1111)
        self.assertFalse(row["graded"])
        self.assertFalse(row["contaminated"])

    def test_case_check_record_must_match(self) -> None:
        case = first_round.load_case(SAMPLE, "footer")
        record = {
            "passed": True,
            "images": IMAGES,
            "grader_sha256": first_round.grader_hash(),
            "cases": {"footer": {"sha256": case.sha256}},
            "starters": first_round.starter_hashes(),
            "slow_cpus": "0.5",
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "check.json"
            path.write_text(json.dumps(record))
            runner.check_case_record(path, ["footer"], SAMPLE, IMAGES)
            for change in (
                {"passed": False},
                {"images": IMAGES | {"citry": "sha256:other"}},
                {"grader_sha256": "other"},
                {"cases": {"footer": {"sha256": "other"}}},
                {"starters": {"django": "other", "citry": "other"}},
                {"slow_cpus": None},
                {"slow_cpus": "2"},
            ):
                with self.subTest(change=change):
                    path.write_text(json.dumps(record | change))
                    with self.assertRaises(ValueError):
                        runner.check_case_record(path, ["footer"], SAMPLE, IMAGES)


if __name__ == "__main__":
    unittest.main()
