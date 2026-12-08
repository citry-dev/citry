"""Check the first round's analysis script on made-up result rows."""

# unittest keeps host-side verification runnable with Python's standard library.
# ruff: noqa: PT009, PT027

from __future__ import annotations

import contextlib
import importlib.util
import io
import itertools
import json
import random
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("agent_usage_runner_analysis", ROOT / "run.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
first_round = runner.first_round

import first_round_analysis as analysis  # noqa: E402 - after the path is set

TASKS = [f"task-{n}" for n in range(1, 7)]
HEADLINE = "claude-sonnet-5-5/medium"
SECOND = "claude-haiku-5-5/medium"


def row(
    number: int,
    task: str,
    stack: str,
    failed: int,
    *,
    units: int = 100,
    setting: str = HEADLINE,
    stage: str = "scored",
    **changes: object,
) -> dict:
    """A graded row as `run.py report` prints it, with made-up values."""
    model, effort = setting.split("/")
    values = {
        "id": f"{setting}-{task}-{stack}-{number:03d}",
        "task": task,
        "stack": stack,
        "model": model,
        "effort": effort,
        "stage": stage,
        "plan": "plan-test",
        "status": "completed",
        "contaminated": False,
        "finished": True,
        "cap_fired": None,
        "elapsed_seconds": 600.0,
        "tokens": 1_000_000,
        "rerun_of": None,
        "rerun_by": None,
        "rerun_reason": None,
        "graded": True,
        "patch_applied": True,
        "app_started": True,
        "every_page_failed": False,
        "failed_units": failed,
        "units": units,
        "failed_share": round(failed / units, 6),
        "requirements": {f"r{n}": n >= failed for n in range(units)},
        "flaky": [],
        "case_sha256": f"case-{task}",
        "grader_sha256": "grader",
        "starter_sha256": f"starter-{stack}",
        "images": {"base": "sha256:base", "django": "sha256:django", "citry": "sha256:citry"},
    }
    return values | changes


def batch(shares: dict[str, tuple[list[int], list[int]]], **changes: object) -> list[dict]:
    """Rows for each task: failed units per Citry attempt, then per Django attempt."""
    rows = []
    for task, (citry, django) in shares.items():
        for stack, failed in ((analysis.CITRY, citry), (analysis.DJANGO, django)):
            rows.extend(row(n, task, stack, value, **changes) for n, value in enumerate(failed))
    return rows


def even(citry: int, django: int, tasks: list[str] = TASKS, attempts: int = 6) -> dict:
    """Every attempt of a side fails the same number of units (of 100) on every task."""
    return {task: ([citry] * attempts, [django] * attempts) for task in tasks}


def judge(rows: list[dict], setting: str = HEADLINE, **options: object) -> dict:
    selection = analysis.select(rows, stage=options.pop("stage", "scored"))
    values = {"tasks": None, "attempts_per_task": None, "seed": 7, "draws": 2_000} | options
    return analysis.judge(selection.settings[setting], **values)


class RuleOneTest(unittest.TestCase):
    """Rule 1's two thresholds, decided on exact fractions."""

    def test_thirty_percent_edge(self) -> None:
        self.assertTrue(analysis.rule_one(Fraction(35, 100), Fraction(50, 100)))
        self.assertFalse(analysis.rule_one(Fraction(3501, 10000), Fraction(50, 100)))
        # In floats 0.14 is above (1 - 0.3) * 0.2, which would refuse this edge.
        self.assertGreater(0.14, (1 - 0.3) * 0.2)
        self.assertTrue(analysis.rule_one(Fraction(14, 100), Fraction(20, 100)))

    def test_five_point_edge(self) -> None:
        self.assertTrue(analysis.rule_one(Fraction(5, 100), Fraction(10, 100)))
        self.assertFalse(analysis.rule_one(Fraction(501, 10000), Fraction(10, 100)))
        # 50% lower but only 4 points lower.
        self.assertFalse(analysis.rule_one(Fraction(4, 100), Fraction(8, 100)))
        # In floats 0.06 - 0.01 is below 0.05.
        self.assertLess(0.06 - 0.01, 0.05)
        self.assertTrue(analysis.rule_one(Fraction(1, 100), Fraction(6, 100)))

    def test_zero_loser_never_wins(self) -> None:
        self.assertFalse(analysis.rule_one(Fraction(0), Fraction(0)))

    def test_edges_end_to_end_in_both_directions(self) -> None:
        at_edge = judge(batch(even(14, 20)))
        self.assertTrue(at_edge["directions"]["citry"]["rules"]["rule_1"])
        past_edge = judge(batch(even(15, 20)))
        self.assertFalse(past_edge["directions"]["citry"]["rules"]["rule_1"])
        five_points = judge(batch(even(1, 6)))
        self.assertTrue(five_points["directions"]["citry"]["rules"]["rule_1"])
        swapped = judge(batch(even(20, 14)))
        self.assertTrue(swapped["directions"]["django"]["rules"]["rule_1"])
        self.assertFalse(swapped["directions"]["citry"]["rules"]["rule_1"])


class OutcomeTest(unittest.TestCase):
    """Each outcome the design names, from made-up rows."""

    def test_citry_win(self) -> None:
        result = judge(batch(even(10, 40)))
        self.assertEqual(result["outcome"], "Citry left fewer bugs")
        self.assertEqual(result["means"], {"django": 0.4, "citry": 0.1, "django_minus_citry": 0.3})
        self.assertTrue(all(result["directions"]["citry"]["rules"].values()))
        self.assertTrue(result["directions"]["citry"]["cost"]["passed"])
        self.assertFalse(any(result["directions"]["django"]["rules"][k] for k in ("rule_1", "rule_2", "rule_3")))

    def test_django_win(self) -> None:
        result = judge(batch(even(40, 10)))
        self.assertEqual(result["outcome"], "Django left fewer bugs")

    def test_tie(self) -> None:
        result = judge(batch(even(20, 20)))
        self.assertEqual(result["outcome"], "no demonstrated difference")
        # Every shuffle has the same gap, 0, which counts as at least as large.
        self.assertEqual(result["permutation"]["p"], {"citry": 1.0, "django": 1.0})

    def test_citry_win_at_a_cost(self) -> None:
        rows = batch(even(10, 40))
        for item in rows:
            if item["stack"] == "citry":
                item["tokens"] = 1_250_001
        result = judge(rows)
        self.assertEqual(result["outcome"], "Citry left fewer bugs, at a cost")
        self.assertEqual(
            result["directions"]["citry"]["cost"],
            {"finish_rate": True, "median_tokens": False, "median_seconds": True, "passed": False},
        )

    def test_django_win_at_a_cost(self) -> None:
        rows = batch(even(40, 10))
        for item in rows:
            if item["stack"] == "django":
                item["elapsed_seconds"] = 900.0
        self.assertEqual(judge(rows)["outcome"], "Django left fewer bugs, at a cost")

    def test_cost_edges(self) -> None:
        rows = batch(even(10, 40))
        citry = [item for item in rows if item["stack"] == "citry"]
        # Exactly 25% more tokens and time pass; 6 of 36 unfinished is 16.7
        # points lower, past the 10-point limit.
        for item in citry:
            item["tokens"] = 1_250_000
            item["elapsed_seconds"] = 750.0
        self.assertEqual(judge(rows)["outcome"], "Citry left fewer bugs")
        for item in citry[:6]:
            item["finished"] = False
        self.assertFalse(judge(rows)["directions"]["citry"]["cost"]["finish_rate"])
        # 6 of 60 unfinished is exactly 10 points lower and passes; 7 of 60 does not.
        rows = batch(even(10, 40, attempts=10))
        for item in [item for item in rows if item["stack"] == "citry"][:6]:
            item["finished"] = False
        self.assertTrue(judge(rows)["directions"]["citry"]["cost"]["finish_rate"])
        for item in [item for item in rows if item["stack"] == "citry"][:7]:
            item["finished"] = False
        self.assertFalse(judge(rows)["directions"]["citry"]["cost"]["finish_rate"])

    def test_win_that_rests_on_one_task(self) -> None:
        shares = even(10, 12, tasks=TASKS[1:]) | {TASKS[0]: ([0] * 6, [90] * 6)}
        result = judge(batch(shares))
        rules = result["directions"]["citry"]["rules"]
        self.assertEqual(rules, {"rule_1": True, "rule_2": True, "rule_3": True, "rule_4": False})
        self.assertTrue(result["directions"]["citry"]["rests_on_one_task"])
        self.assertFalse(result["leave_one_out"][TASKS[0]]["rule_1_citry"])
        self.assertEqual(result["outcome"], "no demonstrated difference")

    def test_win_on_fewer_than_three_tasks(self) -> None:
        shares = even(20, 20, tasks=TASKS[2:]) | {task: ([0] * 6, [90] * 6) for task in TASKS[:2]}
        result = judge(batch(shares))
        citry = result["directions"]["citry"]
        self.assertEqual(citry["tasks_lower"], 2)
        self.assertEqual(citry["rules"], {"rule_1": True, "rule_2": True, "rule_3": False, "rule_4": True})
        self.assertEqual(result["outcome"], "no demonstrated difference")
        # One more task where Citry is lower makes three.
        shares[TASKS[2]] = ([19] * 6, [20] * 6)
        self.assertEqual(judge(batch(shares))["outcome"], "Citry left fewer bugs")

    def test_a_task_level_tie_is_not_lower(self) -> None:
        shares = even(10, 10, tasks=TASKS[3:]) | {task: ([0] * 6, [90] * 6) for task in TASKS[:3]}
        self.assertEqual(judge(batch(shares))["directions"]["citry"]["tasks_lower"], 3)

    def test_the_task_average_weights_tasks_equally(self) -> None:
        # Task 1 has 6 Citry attempts and 2 Django attempts left after reruns
        # failed; each task still counts once in the side's mean.
        shares = even(10, 40) | {TASKS[0]: ([10] * 6, [100, 0])}
        result = judge(batch(shares))
        self.assertEqual(result["per_task"][TASKS[0]]["django"]["mean"], 0.5)
        self.assertAlmostEqual(result["means"]["django"], (0.5 + 5 * 0.4) / 6, places=6)


class PermutationTest(unittest.TestCase):
    """The design's p: shuffles with a gap at least as large, plus one, over draws plus one."""

    def test_hand_checked_p(self) -> None:
        # One task: Citry fails 0 and 0, Django 1 and 1 (of 1 unit). Of the 6
        # ways to pick which two attempts are Django's, only the real one gives
        # Django both failures, so about 1 in 6 shuffles reach the real gap,
        # and every shuffle's gap is at most the real one.
        rows = [
            row(n, "only", stack, failed, units=1)
            for n, (stack, failed) in enumerate([("citry", 0), ("citry", 0), ("django", 1), ("django", 1)])
        ]
        setting = analysis.select(rows, stage="scored").settings[HEADLINE]
        result = analysis.permutation_test(setting, ["only"], seed=11, draws=10_000)
        # The same shuffles by hand: attempts in id order, the first two places are Django's.
        pooled = [item["failed_units"] for item in sorted(rows, key=lambda item: item["id"])]
        rng = random.Random(11)  # noqa: S311 - the test's own copy of the seeded shuffles
        hits = 0
        for _ in range(10_000):
            shuffled = pooled[:]
            rng.shuffle(shuffled)
            hits += shuffled[:2] == [1, 1]
        self.assertEqual(result["shuffles_at_least_as_large"]["citry"], hits)
        self.assertEqual(result["p"]["citry"], Fraction(hits + 1, 10_001))
        self.assertLess(abs(float(result["p"]["citry"]) - 1 / 6), 0.015)
        self.assertEqual(result["p"]["django"], 1)

    def test_seed_decides_and_row_order_does_not(self) -> None:
        shares = {task: ([0, 10, 20, 30, 40, 50], [5, 15, 30, 40, 60, 70]) for task in TASKS}
        rows = batch(shares)
        first = judge(rows, seed=3)["permutation"]
        again = judge(list(reversed(rows)), seed=3)["permutation"]
        self.assertEqual(first, again)
        self.assertNotEqual(
            first["shuffles_at_least_as_large"], judge(rows, seed=4)["permutation"]["shuffles_at_least_as_large"]
        )

    def test_each_direction_counts_its_own_side(self) -> None:
        # With one attempt per side the only gaps are +1 (the real one) and
        # -1. For Citry about half the shuffles reach +1; for Django every
        # shuffle's Citry-minus-Django gap is at least the real -1.
        rows = [row(1, "only", "citry", 0, units=1), row(2, "only", "django", 1, units=1)]
        setting = analysis.select(rows, stage="scored").settings[HEADLINE]
        result = analysis.permutation_test(setting, ["only"], seed=5, draws=1_000)
        self.assertEqual(result["shuffles_at_least_as_large"]["django"], 1_000)
        self.assertLess(abs(result["shuffles_at_least_as_large"]["citry"] - 500), 60)

    def test_p_matches_an_exact_count_with_unequal_sizes(self) -> None:
        # Two tasks whose sides hold different numbers of attempts and whose
        # shares have different denominators, as after a missing attempt.
        # The test lists every split itself to get the exact chance of a gap at
        # least as large; 10,000 shuffles must land within 4 standard errors.
        tasks = {
            "a": ([Fraction(0), Fraction(1, 2)], [Fraction(1, 2), Fraction(1), Fraction(1)]),
            "b": ([Fraction(0), Fraction(0), Fraction(1, 3)], [Fraction(1, 3), Fraction(2, 3)]),
        }
        rows = []
        for task, (citry, django) in tasks.items():
            for stack, shares in (("citry", citry), ("django", django)):
                for n, share in enumerate(shares):
                    units = share.denominator * 6
                    rows.append(row(n, task, stack, int(share * units), units=units))

        def gap(split: dict[str, tuple[list[Fraction], list[Fraction]]]) -> Fraction:
            return sum(
                (sum(django) / len(django) - sum(citry) / len(citry) for citry, django in split.values()), Fraction(0)
            ) / len(split)

        real = gap(tasks)
        per_task = []
        for citry, django in tasks.values():
            pooled = citry + django
            per_task.append(
                [
                    ([pooled[i] for i in range(len(pooled)) if i not in chosen], [pooled[i] for i in chosen])
                    for chosen in itertools.combinations(range(len(pooled)), len(django))
                ]
            )
        splits = list(itertools.product(*per_task))
        exact = Fraction(sum(gap(dict(zip(tasks, split, strict=True))) >= real for split in splits), len(splits))
        self.assertEqual(len(splits), 100)
        setting = analysis.select(rows, stage="scored").settings[HEADLINE]
        result = analysis.permutation_test(setting, list(tasks), seed=2026, draws=10_000)
        error = (float(exact) * (1 - float(exact)) / 10_000) ** 0.5
        self.assertLess(abs(float(result["p"]["citry"]) - float(exact)), 4 * error)
        self.assertGreater(float(exact), 0.01)

    def test_task_order_does_not_change_p(self) -> None:
        shares = {task: ([0, 10, 20, 30, 40, 50], [5, 15, 30, 40, 60, 70]) for task in TASKS}
        setting = analysis.select(batch(shares), stage="scored").settings[HEADLINE]
        forward = analysis.permutation_test(setting, TASKS, seed=3, draws=500)
        backward = analysis.permutation_test(setting, list(reversed(TASKS)), seed=3, draws=500)
        self.assertEqual(forward, backward)

    def test_the_design_uses_ten_thousand_draws(self) -> None:
        self.assertEqual(analysis.DRAWS, 10_000)


class ExcludedRowsTest(unittest.TestCase):
    """Contaminated attempts, infrastructure reruns and missing attempts."""

    def rerun(
        self,
        rows: list[dict],
        index: int,
        *,
        reason: str = "outage",
        status: str = "harness_error",
        ending: str = "graded",
    ) -> dict:
        """
        Make rows[index] an infrastructure failure and append its rerun, as run.py writes them.

        `ending` says how the rerun ended: graded, reported missing with
        `run.py missing`, contaminated, a harness crash, or undecided.
        """
        original = rows[index]
        # run.py's `rerun` copies the reason onto the new attempt too.
        fresh = dict(original, id=original["id"] + "-rerun", rerun_of=original["id"], rerun_reason=reason)
        original.update(
            graded=False,
            status=status,
            contaminated=status == "contaminated",
            rerun_by=fresh["id"],
            rerun_reason=reason,
        )
        ungraded = {"graded": False, "status": "agent_error"}
        fresh.update(
            {
                "graded": {},
                "missing": ungraded | {"missing_reason": "provider outage"},
                "contaminated": ungraded | {"status": "contaminated", "contaminated": True},
                "crash": ungraded | {"status": "harness_error"},
                "undecided": ungraded,
            }[ending]
        )
        rows.append(fresh)
        return fresh

    def test_contaminated_attempt_rerun_is_excluded_and_counted(self) -> None:
        rows = batch(even(10, 40))
        self.rerun(rows, 0, reason="start-event check", status="contaminated")["failed_units"] = 0
        result = judge(rows)
        citry = result["sides"]["citry"]
        self.assertEqual(citry["contaminated"], 1)
        self.assertEqual(citry["infrastructure_reruns"], {"contaminated": 1})
        self.assertEqual(citry["rerun_original_statuses"], {"contaminated": 1})
        self.assertEqual(citry["scored"], 36)
        self.assertEqual(citry["missing"], 0)
        # The rerun's 0 replaced the original's 10.
        self.assertEqual(citry["spread"]["zero_failed"], 1)

    def test_rerun_that_fails_again_is_missing(self) -> None:
        django = 6  # batch() writes task 1's six Citry rows first
        for ending, cause, contaminated in (
            ("missing", "provider outage", 0),
            ("contaminated", "contaminated", 1),
            ("crash", "harness_error", 0),
        ):
            rows = batch(even(10, 40))
            self.rerun(rows, django, reason="usage limit", status="agent_error", ending=ending)
            result = judge(rows)
            side = result["sides"]["django"]
            with self.subTest(ending):
                self.assertEqual(side["infrastructure_reruns"], {"usage limit": 1})
                self.assertEqual(side["missing_causes"], {cause: 1})
                self.assertEqual(side["contaminated"], contaminated)
                self.assertEqual(result["attempts"]["missing"], 1)
                self.assertEqual(result["outcome"], "Citry left fewer bugs")

    def test_undecided_rerun_stops_the_analysis(self) -> None:
        # The agent may have broken the rerun; only a person can say it was the infrastructure.
        rows = batch(even(10, 40))
        self.rerun(rows, 0, ending="undecided")
        with self.assertRaisesRegex(analysis.AnalysisError, "run.py missing"):
            judge(rows)

    def test_a_scored_ending_cannot_be_rerun_or_reported_missing(self) -> None:
        for status in ("completed", "token_cap", "timeout"):
            rows = batch(even(10, 40))
            self.rerun(rows, 0, status=status)
            with self.subTest(status), self.assertRaisesRegex(analysis.AnalysisError, "which the design scores"):
                judge(rows)

    def test_reported_missing_needs_an_unscored_ending(self) -> None:
        rows = batch(even(10, 40))
        self.rerun(rows, 0, ending="missing")["status"] = "completed"
        with self.assertRaisesRegex(analysis.AnalysisError, "not graded yet"):
            judge(rows)
        rows = batch(even(10, 40))
        self.rerun(rows, 0)["missing_reason"] = "looked bad"
        with self.assertRaisesRegex(analysis.AnalysisError, "graded and reported missing"):
            judge(rows)

    def test_an_interrupted_rerun_needs_a_recorded_reason(self) -> None:
        rows = batch(even(10, 40))
        fresh = self.rerun(rows, 0, ending="undecided")
        fresh["status"] = "interrupted"
        # A rerun gets no rerun, so the message points at `run.py missing`.
        with self.assertRaisesRegex(analysis.AnalysisError, "report it with `run.py missing`"):
            judge(rows)
        fresh["missing_reason"] = "operator stopped the batch"
        self.assertEqual(judge(rows)["sides"]["citry"]["missing_causes"], {"operator stopped the batch": 1})

    def test_missing_share_edge(self) -> None:
        # 5 tasks, 60 places: 6 missing is exactly 10%, which still gives a result.
        rows = batch(even(10, 40, tasks=TASKS[:5]))
        for index in range(6):
            self.rerun(rows, index * 6, ending="missing")
        result = judge(rows)
        self.assertEqual(result["attempts"]["missing_share"], 0.1)
        self.assertEqual(result["outcome"], "Citry left fewer bugs")
        self.rerun(rows, 1, ending="missing")
        result = judge(rows)
        self.assertEqual(result["outcome"], "no result")
        self.assertIn("more than 10.0%", result["reason"])

    def test_task_never_run_is_missing(self) -> None:
        rows = batch(even(10, 40, tasks=TASKS[:5]))
        result = judge(rows, tasks=TASKS, attempts_per_task=6)
        self.assertEqual(result["attempts"], {"places": 72, "scored": 60, "missing": 12, "missing_share": 0.166667})
        self.assertEqual(result["sides"]["citry"]["missing_causes"], {"never run": 6})
        self.assertEqual(result["outcome"], "no result")
        # Without --tasks the script knows only the five tasks that have rows.
        self.assertEqual(judge(rows)["task_count"], 5)

    def test_a_side_with_nothing_scored_on_a_task_gives_no_result(self) -> None:
        rows = batch(even(10, 40))
        citry_task_one = [i for i, item in enumerate(rows) if item["task"] == TASKS[0] and item["stack"] == "citry"]
        for index in citry_task_one:
            self.rerun(rows, index, ending="missing")
        result = judge(rows)
        self.assertEqual(result["attempts"]["missing"], 6)
        self.assertEqual(result["outcome"], "no result")
        self.assertIn("task-1 on citry", result["reason"])

    def test_too_many_attempts_for_the_design(self) -> None:
        with self.assertRaises(analysis.AnalysisError):
            judge(batch(even(10, 40, attempts=7)), attempts_per_task=6)

    def test_undecided_and_unfinished_rows_stop_the_analysis(self) -> None:
        cases = [
            ("grade it with --agent-caused or rerun it", {"graded": False, "status": "agent_error"}),
            ("infrastructure failure: rerun it", {"graded": False, "status": "contaminated", "contaminated": True}),
            ("infrastructure failure: rerun it", {"graded": False, "status": "harness_error"}),
            ("infrastructure failure, but was graded", {"status": "harness_error"}),
            ("not graded yet", {"graded": False, "status": "completed"}),
            ("has not ended", {"graded": False, "status": "prepared"}),
            ("must be int", {"failed_units": None}),
            ("must be bool", {"finished": None}),
            ("must be str", {"case_sha256": None}),
            ("is impossible", {"failed_units": 101}),
            ("that row is missing", {"graded": False, "status": "harness_error", "rerun_by": "gone"}),
        ]
        for message, change in cases:
            rows = batch(even(10, 40))
            rows[0].update(change)
            with self.subTest(message), self.assertRaisesRegex(analysis.AnalysisError, message):
                judge(rows)

    def test_graded_and_rerun_is_refused(self) -> None:
        rows = batch(even(10, 40))
        self.rerun(rows, 0, status="agent_error")
        rows[0]["graded"] = True
        with self.assertRaisesRegex(analysis.AnalysisError, "both graded and rerun"):
            judge(rows)

    def test_duplicate_ids_are_refused(self) -> None:
        rows = batch(even(10, 40))
        rows.append(dict(rows[0]))
        with self.assertRaisesRegex(analysis.AnalysisError, "appears twice"):
            judge(rows)

    def test_other_stages_plans_and_legacy_rows_are_left_out(self) -> None:
        rows = batch(even(10, 40)) + batch(even(40, 10), stage="pilot") + [{"id": "old", "case": "cards"}]
        selection = analysis.select(rows, stage="scored")
        self.assertEqual((selection.other_rows, selection.other_stages), (1, 72))
        result = analysis.judge(selection.settings[HEADLINE], tasks=None, attempts_per_task=None, seed=1, draws=100)
        self.assertEqual(result["outcome"], "Citry left fewer bugs")
        self.assertEqual(analysis.select(rows, stage="scored", plans=["other"]).settings, {})

    def test_a_task_run_again_after_a_grader_fix(self) -> None:
        # The design voids a task after a grader bug and runs it again on
        # both sides; the report gives the headline both ways.
        first = batch(even(10, 40), case_sha256="old")
        again = batch(even(30, 30, tasks=TASKS[:1]), plan="plan-again", case_sha256="new")
        for item in again:
            item["id"] += "-again"
        rows = first + again
        with self.assertRaisesRegex(analysis.AnalysisError, "different case, grader, image or starter"):
            analysis.select(rows, stage="scored")
        with self.assertRaisesRegex(analysis.AnalysisError, "matches no row"):
            analysis.select(rows, stage="scored", leave_out=[("plan-tset", TASKS[0])])
        # A plan of another stage leaves nothing out of this one, so it is refused too.
        pilot = batch(even(10, 40), stage="pilot", plan="plan-pilot")
        for item in pilot:
            item["id"] += "-pilot"
        with self.assertRaisesRegex(analysis.AnalysisError, "matches no row"):
            analysis.select(first + pilot, stage="scored", leave_out=[("plan-pilot", TASKS[0])])
        # A changed starter on one stack is caught too, as after a calibration growth step.
        changed = [dict(item) for item in first]
        changed[0]["starter_sha256"] = "starter-grown"
        with self.assertRaisesRegex(analysis.AnalysisError, "starter"):
            analysis.select(changed, stage="scored")
        original = analysis.select(rows, stage="scored", plans=["plan-test"])
        corrected = analysis.select(rows, stage="scored", leave_out=[("plan-test", TASKS[0])])
        self.assertEqual(len(original.settings[HEADLINE].scored(TASKS[0], "citry")), 6)
        corrected_result = analysis.judge(
            corrected.settings[HEADLINE], tasks=TASKS, attempts_per_task=6, seed=1, draws=100
        )
        self.assertEqual(corrected_result["per_task"][TASKS[0]]["citry"]["mean"], 0.3)


class SideCountsTest(unittest.TestCase):
    def test_flake_rate_and_did_not_start(self) -> None:
        rows = batch(even(10, 40))
        rows[0]["flaky"] = ["r1", "r2"]
        rows[1]["flaky"] = ["r3"]
        rows[2].update(app_started=False, failed_units=100)
        rows[3].update(every_page_failed=True, failed_units=100)
        rows[4].update(patch_applied=False, app_started=False, failed_units=100)
        citry = judge(rows)["sides"]["citry"]
        self.assertEqual(
            citry["flake"],
            {
                "flaky_requirement_results": 3,
                "requirement_results": 3_600,
                "rate": round(3 / 3_600, 6),
                "attempts_with_a_flaky_requirement": 2,
            },
        )
        self.assertEqual(
            citry["did_not_start"],
            {"total": 3, "patch_not_applied": 1, "app_not_started": 1, "every_page_failed": 1},
        )
        self.assertEqual(citry["spread"]["all_failed"], 3)

    def test_spread_reports_the_distribution(self) -> None:
        shares = {task: ([0, 0, 10, 20, 30, 60], [40] * 6) for task in TASKS}
        result = judge(batch(shares))
        spread = result["per_task"][TASKS[0]]["citry"]["spread"]
        self.assertEqual(spread["shares"], {"0.000000": 2, "0.100000": 1, "0.200000": 1, "0.300000": 1, "0.600000": 1})
        self.assertEqual((spread["min"], spread["median"], spread["max"]), (0.0, 0.15, 0.6))
        # sqrt(((0.2)^2 * 2 + 0.1^2 + 0 + 0.1^2 + 0.4^2) / 5) = sqrt(0.052)
        self.assertAlmostEqual(spread["standard_deviation"], 0.228035, places=6)
        self.assertEqual(result["sides"]["citry"]["spread"]["attempts"], 36)


class SettingsTest(unittest.TestCase):
    def test_settings_are_judged_separately(self) -> None:
        rows = batch(even(10, 40)) + batch(even(40, 10), setting=SECOND)
        selection = analysis.select(rows, stage="scored")
        report = analysis.verdict_report(
            selection, headline=HEADLINE, stage="scored", seed=1, tasks=None, attempts_per_task=6, draws=500
        )
        self.assertEqual(report["headline_outcome"], "Citry left fewer bugs")
        self.assertEqual(report["settings"][SECOND]["outcome"], "Django left fewer bugs")
        self.assertEqual(report["settings"][SECOND]["role"], "other")
        self.assertTrue(report["settings_disagree"])
        self.assertIn("The settings disagree", analysis.verdict_markdown(report))

    def test_headline_must_have_rows(self) -> None:
        selection = analysis.select(batch(even(10, 40)), stage="scored")
        with self.assertRaisesRegex(analysis.AnalysisError, "headline"):
            analysis.verdict_report(
                selection, headline=SECOND, stage="scored", seed=1, tasks=None, attempts_per_task=None
            )

    def test_pilot_checks(self) -> None:
        shares = {task: ([0], [0]) for task in TASKS}
        rows = batch(shares, stage="pilot")
        for item in rows[:2]:
            item["failed_units"] = 5
        selection = analysis.select(rows, stage="pilot")
        report = analysis.verdict_report(
            selection, headline=HEADLINE, stage="pilot", seed=1, tasks=None, attempts_per_task=None, draws=100
        )
        self.assertEqual(report["pilot"]["headline_clean"], 10)
        self.assertTrue(report["pilot"]["add_reserve_requirements"])
        self.assertFalse(report["pilot"]["double_the_cap"])
        rows[2]["failed_units"] = 5
        rows[3]["cap_fired"] = "output_tokens"
        rows[4]["cap_fired"] = "input_tokens"
        report = analysis.verdict_report(
            analysis.select(rows, stage="pilot"),
            headline=HEADLINE,
            stage="pilot",
            seed=1,
            tasks=None,
            attempts_per_task=None,
            draws=100,
        )
        self.assertFalse(report["pilot"]["add_reserve_requirements"])
        # 2 of 12 reached the cap: more than 10%.
        self.assertTrue(report["pilot"]["double_the_cap"])


def rates(*clean: int) -> dict[str, Fraction]:
    """Clean rates out of 12 for the design's ladder."""
    return {setting: Fraction(n, 12) for setting, n in zip(analysis.LADDER, clean, strict=True)}


class CalibrationTest(unittest.TestCase):
    ladder = analysis.LADDER

    def pick(self, *clean: int) -> dict:
        return analysis.pick_settings(self.ladder, rates(*clean))

    def test_rule_two_closest_to_half_and_furthest_second(self) -> None:
        self.assertEqual(self.pick(1, 4, 6, 11), {"rule": 2, "headline": self.ladder[2], "second": self.ladder[1]})

    def test_rule_two_ties_go_to_the_weaker_setting(self) -> None:
        # 25% and 75% are equally close to 50%.
        self.assertEqual(self.pick(0, 3, 9, 12)["headline"], self.ladder[1])
        # 4 and 8 of 12 are equally far from 6 of 12.
        self.assertEqual(self.pick(4, 6, 8, 12), {"rule": 2, "headline": self.ladder[1], "second": self.ladder[0]})

    def test_qualifying_range_edges(self) -> None:
        # 3 and 9 of 12 qualify, 2 and 10 do not.
        self.assertEqual(self.pick(2, 3, 9, 10)["rule"], 2)
        self.assertEqual(self.pick(0, 2, 10, 12)["rule"], 4)
        # Exactly 20% and 80% qualify.
        ladder = ["a/low", "b/low"]
        exact = analysis.pick_settings(ladder, {"a/low": Fraction(1, 5), "b/low": Fraction(4, 5)})
        self.assertEqual(exact, {"rule": 2, "headline": "a/low", "second": "b/low"})

    def test_rule_three_neighbour_closer_to_the_range(self) -> None:
        self.assertEqual(self.pick(0, 0, 5, 10), {"rule": 3, "headline": self.ladder[2], "second": self.ladder[3]})
        # 1 and 11 of 12 are equally far from the range: the weaker one.
        self.assertEqual(self.pick(0, 1, 5, 11)["second"], self.ladder[1])
        # At the bottom of the ladder there is one neighbour.
        self.assertEqual(self.pick(6, 11, 12, 12), {"rule": 3, "headline": self.ladder[0], "second": self.ladder[1]})

    def test_rule_four_jump_across_the_range(self) -> None:
        # 2 and 10 of 12 are equally close to 50%: the weaker one is the headline.
        self.assertEqual(self.pick(0, 2, 10, 12), {"rule": 4, "headline": self.ladder[1], "second": self.ladder[2]})
        self.assertEqual(self.pick(0, 1, 10, 12), {"rule": 4, "headline": self.ladder[2], "second": self.ladder[1]})
        # Two jumps whose averages are equally close to 50%: the weaker pair.
        self.assertEqual(self.pick(0, 11, 1, 12), {"rule": 4, "headline": self.ladder[1], "second": self.ladder[0]})

    def test_rules_five_and_six(self) -> None:
        self.assertEqual(self.pick(10, 11, 12, 12)["rule"], 5)
        six = self.pick(0, 1, 2, 2)
        self.assertEqual(six["rule"], 6)
        self.assertIn(f"add {analysis.EXTRA_SETTING}", six["action"])
        extended = [*self.ladder, analysis.EXTRA_SETTING]
        stop = analysis.pick_settings(extended, rates(0, 1, 2, 2) | {analysis.EXTRA_SETTING: Fraction(1, 12)})
        self.assertIn("stop the round", stop["action"])

    def test_a_jump_downwards_is_not_covered(self) -> None:
        self.assertEqual(
            analysis.pick_settings(["a/x", "b/x"], {"a/x": Fraction(11, 12), "b/x": Fraction(1, 12)})["rule"], None
        )

    def test_clean_rate_pools_both_sides(self) -> None:
        rows = []
        # Each setting: 2 calibration tasks, 3 attempts per side; clean counts per setting.
        for setting, clean in zip(self.ladder, (1, 4, 6, 11), strict=True):
            for index in range(12):
                task, stack = f"cal-{index % 2}", "citry" if index < 6 else "django"
                rows.append(row(index, task, stack, 0 if index < clean else 10, setting=setting, stage="calibration"))
        rows[-1]["cap_fired"] = "input_tokens"
        report = analysis.calibrate(analysis.select(rows, stage="calibration"), self.ladder)
        self.assertEqual(report["pick"], {"rule": 2, "headline": self.ladder[2], "second": self.ladder[1]})
        sides = report["settings"][self.ladder[2]]["sides"]
        self.assertEqual((sides["citry"]["clean"], sides["django"]["clean"]), (6, 0))
        self.assertEqual(report["settings"][self.ladder[2]]["clean_rate"], 0.5)
        # The capped attempt is at a setting that was not chosen.
        self.assertEqual(report["token_cap"], {"share_at_chosen_settings": 0.0, "double_the_cap": False})

    def test_settings_off_the_ladder_are_refused(self) -> None:
        rows = [row(1, "cal-0", "citry", 0, setting="other/low", stage="calibration")]
        with self.assertRaisesRegex(analysis.AnalysisError, "not on the ladder"):
            analysis.calibrate(analysis.select(rows, stage="calibration"), self.ladder)


class CommandTest(unittest.TestCase):
    def test_verdict_and_calibration_write_both_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "rows.json").write_text(json.dumps(batch(even(10, 40))))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = analysis.main(
                    [
                        "verdict",
                        str(directory / "rows.json"),
                        "--out",
                        str(directory / "out"),
                        "--headline",
                        HEADLINE,
                        "--seed",
                        "1",
                        "--tasks",
                        *TASKS,
                        "--attempts-per-task",
                        "6",
                    ]
                )
            self.assertEqual(code, 0)
            report = json.loads((directory / "out/analysis.json").read_text())
            self.assertEqual(report["headline_outcome"], "Citry left fewer bugs")
            self.assertEqual(report["settings"][HEADLINE]["permutation"]["draws"], 10_000)
            self.assertEqual(report["provenance"]["inputs"][0]["name"], "rows.json")
            self.assertIn("**Citry left fewer bugs**", (directory / "out/summary.md").read_text())
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                code = analysis.main(["calibration", str(directory / "rows.json"), "--out", str(directory / "cal")])
            # These rows are scored rows, so calibration finds none and says so.
            self.assertEqual(code, 2)
            self.assertIn("has no scored calibration attempt", errors.getvalue())
            self.assertFalse((directory / "cal").exists())
            # The scored stage needs the design's tasks and attempt count, so a missing task is counted.
            with contextlib.redirect_stderr(errors):
                code = analysis.main(
                    [
                        "verdict",
                        str(directory / "rows.json"),
                        "--out",
                        str(directory / "x"),
                        "--headline",
                        HEADLINE,
                        "--seed",
                        "1",
                    ]
                )
            self.assertEqual(code, 2)
            self.assertIn("--tasks and --attempts-per-task", errors.getvalue())


class RowContractTest(unittest.TestCase):
    """The analysis reads what run.py and the grader write."""

    def test_constants_match_the_harness(self) -> None:
        self.assertEqual(set(analysis.STACKS), set(first_round.STACKS))
        self.assertEqual(analysis.SCORED_STATUSES, frozenset(runner.SCORED_STATUSES))

    def test_result_row_carries_what_the_analysis_reads(self) -> None:
        case = first_round.load_case(ROOT / "sample_cases", "footer")
        results = {
            requirement: {"passed": requirement != "footer-on-project-page", "tries": [], "flaky": False}
            for requirement in case.requirement_ids()
        }
        failed, units = first_round.failed_units(results, case)
        self.assertEqual((failed, units), (1, len(case.requirement_ids())))
        grade = {
            "patch_applied": True,
            "app_started": True,
            "every_page_failed": False,
            "all_failed": False,
            "failed_share": first_round.failed_share(results, case),
            "failed_units": failed,
            "units": units,
            "failed": ["footer-on-project-page"],
            "flaky": [],
            "flake_reruns": 2,
            "grader_sha256": "x",
            "requirements": results,
        }
        manifest = {
            "id": "a",
            "task": "footer",
            "stack": "citry",
            "model": "m",
            "effort": "low",
            "status": "completed",
            "finished": True,
            "elapsed_seconds": 1.5,
            "usage": {"output_tokens": 3},
            "rerun_reason": "outage",
            "rerun_by": "b",
            "case_sha256": "case",
            "starter_sha256": "starter",
            "images": {"base": "sha256:base"},
        }
        built = runner.result_row(manifest, grade)
        attempt = analysis.graded_attempt(built)
        self.assertEqual(attempt.share, Fraction(failed, units))
        self.assertEqual((built["rerun_by"], built["rerun_reason"]), ("b", "outage"))


if __name__ == "__main__":
    unittest.main()
