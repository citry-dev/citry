"""
Turn first-round result rows into a result, by the rules the design fixes before any run.

The first round (docs/design/ai_development_benchmarks.md, "First round")
gives Claude Code the same Django app built two ways, Citry or Django
templates with htmx and Alpine.js, and counts the hidden requirements each
attempt leaves failing. `run.py report` prints one JSON row per attempt.
This script reads those rows and applies the design's rules:

- `verdict` judges a stage's attempts (normally `--stage scored`) by the
  four rules, the cost check and the outcome wording in "What counts as a
  win". A setting is one model at one effort level, such as
  `claude-sonnet-5-5/medium`; each is judged on its own, never combined;
- `calibration` computes each setting's clean rate (the share of its
  attempts that pass every requirement) and picks the two settings by the
  rule in "Calibration picks the models".

Each subcommand writes `analysis.json` (every number the rules read) and
`summary.md` (the same result for a person). The script uses only Python's
standard library and makes no model or Docker calls. Its file is hashed
into the pre-registration manifest, so the choices the design leaves
open are fixed in this file or given on the command line.

Fractions are compared exactly: each graded row carries the whole numbers
`failed_units` and `units`, so a gap of exactly 30% or exactly 5 points is
not moved across a threshold by rounding.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import random
import statistics
import sys
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

# --- Values the design fixes -----------------------------------------------------

CITRY = "citry"
DJANGO = "django"
# The same pair as first_round.STACKS; a test checks they agree.
STACKS = (DJANGO, CITRY)
NAMES = {CITRY: "Citry", DJANGO: "Django"}

# Rule 1: the winner's mean is at least 30% lower, and at least 5 points lower.
RELATIVE_GAP = Fraction(30, 100)
ABSOLUTE_GAP = Fraction(5, 100)
# Rule 2: a one-sided within-task permutation test with 10,000 shuffles, p < 0.05.
DRAWS = 10_000
ALPHA = Fraction(5, 100)
# Rule 3: the winner's mean is strictly lower on at least 3 tasks.
TASKS_LOWER = 3
# The design runs six tasks; a different count is reported, not refused.
DESIGN_TASKS = 6
# The cost check: the finish rate at most 10 points lower, the median tokens
# and median time at most 25% higher.
FINISH_RATE_SLACK = Fraction(10, 100)
COST_RATIO = Fraction(125, 100)
# More than 10% of a setting's attempts missing gives no result for it.
MISSING_LIMIT = Fraction(10, 100)

# Calibration: a setting qualifies with a clean rate from 20% to 80%, and the
# headline setting is the one closest to 50%.
CLEAN_LOW = Fraction(20, 100)
CLEAN_HIGH = Fraction(80, 100)
CLEAN_TARGET = Fraction(50, 100)
# The design's ladder, weakest first. The pre-registration lists the final
# one; pass it with --ladder when it differs.
LADDER = (
    "claude-haiku-5-5/low",
    "claude-haiku-5-5/medium",
    "claude-sonnet-5-5/low",
    "claude-sonnet-5-5/medium",
)
# Calibration rule 6 adds this setting when every setting is below 20%.
EXTRA_SETTING = "claude-sonnet-5-5/high"
# The token cap doubles when more than 10% of the attempts reach it.
TOKEN_CAP_LIMIT = Fraction(10, 100)
# The pilot proves the tasks too easy when at least 10 of the headline
# setting's 12 attempts pass every requirement.
PILOT_TOO_EASY = 10

# Statuses as run.py writes them. These two mean the attempt has not ended.
NOT_ENDED = frozenset({"prepared", "running"})
# run.py grades these without asking, so the design scores them. For any
# other status a person decides first: grade with --agent-caused, or rerun.
SCORED_STATUSES = frozenset({"completed", "timeout", "token_cap"})
# The design counts a harness crash or a stopped harness as an
# infrastructure failure, so such an attempt is never scored.
INFRASTRUCTURE_STATUSES = frozenset({"harness_error", "preflight_error", "cleanup_error", "interrupted"})
# A rerun that ends with one of these harness errors is missing without a
# person's decision. `interrupted` is left out: a person stopped the run,
# so a person records why with `run.py missing`.
HARNESS_ERRORS = frozenset({"harness_error", "preflight_error", "cleanup_error"})
# `cap_fired` values that mean a token cap stopped the attempt.
TOKEN_CAPS = frozenset({"input_tokens", "output_tokens"})

OUTCOME_NO_DIFFERENCE = "no demonstrated difference"
OUTCOME_NO_RESULT = "no result"


class AnalysisError(ValueError):
    """The rows cannot be analysed as they are; the message says what to fix."""


# --- Reading rows ---------------------------------------------------------------


@dataclass(frozen=True)
class Attempt:
    """One graded attempt: the values the rules read."""

    id: str
    task: str
    stack: str
    share: Fraction
    finished: bool
    tokens: int
    seconds: Fraction
    requirements: int
    flaky: int
    patch_applied: bool
    app_started: bool
    every_page_failed: bool
    token_cap: bool
    # The task, grader and images it was graded with; one task's attempts must share them.
    version: tuple[str, str, str]
    # The starter it began from; one task's attempts on one stack must share it.
    starter: str

    @property
    def clean(self) -> bool:
        return self.share == 0

    @property
    def did_not_start(self) -> bool:
        """The design's "app does not start, or every page fails", which scores every requirement failed."""
        return not self.patch_applied or not self.app_started or self.every_page_failed


@dataclass
class SideCounts:
    """What one side lost before scoring, and why."""

    contaminated: int = 0
    # Reruns by the reason a person gave, and by the status the original ended with.
    reruns: Counter[str] = field(default_factory=Counter)
    rerun_statuses: Counter[str] = field(default_factory=Counter)
    missing: Counter[str] = field(default_factory=Counter)


@dataclass
class Setting:
    """The rows of one model setting in one stage, sorted into scored and excluded attempts."""

    name: str
    attempts: list[Attempt] = field(default_factory=list)
    counts: dict[str, SideCounts] = field(default_factory=lambda: {stack: SideCounts() for stack in STACKS})
    # Original attempts per (task, stack). The design plans a fixed number
    # of attempts per task and side; each is one place, which the attempt
    # or its rerun fills.
    places: Counter[tuple[str, str]] = field(default_factory=Counter)

    def scored(self, task: str, stack: str) -> list[Attempt]:
        return [a for a in self.attempts if a.task == task and a.stack == stack]

    def side(self, stack: str) -> list[Attempt]:
        return [a for a in self.attempts if a.stack == stack]

    @property
    def tasks(self) -> list[str]:
        return sorted({task for task, _ in self.places})


def setting_name(row: dict) -> str:
    return f"{row.get('model')}/{row.get('effort')}"


def exact(value: object, what: str) -> Fraction:
    """A JSON number as an exact fraction; floats go through their shortest decimal text."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AnalysisError(f"{what} must be a number, not {value!r}")
    return Fraction(str(value)) if isinstance(value, float) else Fraction(value)


def is_first_round(row: object) -> bool:
    # `report` also prints the earlier harness's rows, which have a `case` field and no `task`.
    return isinstance(row, dict) and "task" in row and "graded" in row


def graded_attempt(row: dict) -> Attempt:
    """Read the values the rules need from a graded row, refusing a row that lacks one."""
    label = f"Row {row.get('id')}"
    for key, kind in (
        ("failed_units", int),
        ("units", int),
        ("finished", bool),
        ("tokens", int),
        ("patch_applied", bool),
        ("app_started", bool),
        ("every_page_failed", bool),
        ("requirements", dict),
        ("flaky", list),
        # The hashes that tell one version of a task, its checks and its app from another.
        ("case_sha256", str),
        ("grader_sha256", str),
        ("starter_sha256", str),
        ("images", dict),
    ):
        value = row.get(key)
        # bool is an int in Python; a count must not be one.
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise AnalysisError(f"{label}: `{key}` must be {kind.__name__}, not {value!r}")
    if not 0 <= row["failed_units"] <= row["units"] or row["units"] == 0:
        raise AnalysisError(f"{label}: failed_units {row['failed_units']} of {row['units']} is impossible")
    return Attempt(
        id=row["id"],
        task=row["task"],
        stack=row["stack"],
        share=Fraction(row["failed_units"], row["units"]),
        finished=row["finished"],
        tokens=row["tokens"],
        seconds=exact(row.get("elapsed_seconds"), f"{label}: elapsed_seconds"),
        requirements=len(row["requirements"]),
        flaky=len(row["flaky"]),
        patch_applied=row["patch_applied"],
        app_started=row["app_started"],
        every_page_failed=row["every_page_failed"],
        token_cap=row.get("cap_fired") in TOKEN_CAPS,
        version=(row["case_sha256"], row["grader_sha256"], json.dumps(row["images"], sort_keys=True)),
        starter=row["starter_sha256"],
    )


def load_rows(paths: Sequence[Path]) -> list[dict]:
    rows: list[dict] = []
    for path in paths:
        data = json.loads(path.read_text())
        if not isinstance(data, list):
            raise AnalysisError(f"{path} must hold a JSON list of rows, as `run.py report` prints")
        rows.extend(data)
    return rows


@dataclass
class Selection:
    """The rows of one stage, sorted by setting, and what was left out of the stage."""

    settings: dict[str, Setting]
    other_rows: int
    other_stages: int


def select(
    rows: Iterable[Any],
    *,
    stage: str,
    plans: Sequence[str] | None = None,
    leave_out: Sequence[tuple[str, str]] = (),
) -> Selection:
    """
    Sort one stage's rows into settings, scored attempts, and attempts lost before scoring.

    The design gives an infrastructure failure one rerun, which takes the
    failed attempt's place. So each original attempt is one place in the
    design: it is scored when it, or its rerun, was graded. A rerun that
    was contaminated, ended with a harness error, or that a person reported
    missing with `run.py missing`, leaves its place missing. An attempt that has not ended, was
    not graded yet, or still waits for a person's decision stops the
    analysis, because guessing would change the result.
    """
    rows = list(rows)
    first_round = [row for row in rows if is_first_round(row)]
    other_rows = len(rows) - len(first_round)
    chosen = [row for row in first_round if row.get("stage") == stage and (not plans or row.get("plan") in plans)]
    for plan, task in leave_out:
        # A mistyped plan or task would leave the rows in and give a wrong report quietly.
        if not any(row.get("plan") == plan and row.get("task") == task for row in chosen):
            raise AnalysisError(f"--leave-out {plan}:{task} matches no row")
    in_stage = [row for row in chosen if (row.get("plan"), row.get("task")) not in leave_out]
    by_id: dict[str, dict] = {}
    for row in in_stage:
        if not isinstance(row.get("id"), str) or row["id"] in by_id:
            raise AnalysisError(f"Row id {row.get('id')!r} is missing or appears twice")
        if row.get("stack") not in STACKS:
            raise AnalysisError(f"Row {row['id']}: unknown stack {row.get('stack')!r}")
        if row.get("status") in NOT_ENDED:
            raise AnalysisError(f"Row {row['id']} has not ended (status {row['status']}); finish the batch first")
        if row["graded"] and row.get("status") in INFRASTRUCTURE_STATUSES:
            raise AnalysisError(f"Row {row['id']} ended {row['status']}, an infrastructure failure, but was graded")
        if row["graded"] and row.get("missing_reason"):
            raise AnalysisError(f"Row {row['id']} was both graded and reported missing; only one may count")
        by_id[row["id"]] = row
    reruns: dict[str, dict] = {}
    for row in by_id.values():
        original = row.get("rerun_of")
        if original is None:
            continue
        if original not in by_id:
            raise AnalysisError(f"Row {row['id']} reruns {original}, which is not among the rows read")
        if by_id[original].get("rerun_of") is not None:
            raise AnalysisError(f"Row {row['id']} reruns a rerun; the design gives one rerun")
        if original in reruns:
            raise AnalysisError(f"Attempt {original} was rerun twice")
        for key in ("task", "stack", "model", "effort"):
            if row.get(key) != by_id[original].get(key):
                raise AnalysisError(f"Row {row['id']} reruns {original} with a different {key}")
        reruns[original] = row
    settings: dict[str, Setting] = {}
    for row in sorted(by_id.values(), key=lambda row: row["id"]):
        if row.get("rerun_of") is not None:
            continue
        setting = settings.setdefault(setting_name(row), Setting(setting_name(row)))
        counts = setting.counts[row["stack"]]
        setting.places[row["task"], row["stack"]] += 1
        rerun = reruns.get(row["id"])
        if rerun is None and row.get("rerun_by"):
            raise AnalysisError(f"Row {row['id']} was rerun as {row['rerun_by']}, but that row is missing")
        if rerun is None:
            setting.attempts.append(scored_attempt(row))
            continue
        # The original failed for an infrastructure reason; the rerun takes its place.
        if row["graded"]:
            raise AnalysisError(f"Row {row['id']} was both graded and rerun; only one may count")
        if row.get("status") in SCORED_STATUSES:
            raise AnalysisError(f"Row {row['id']} ended {row['status']}, which the design scores, but was rerun")
        counts.reruns["contaminated" if row.get("contaminated") else str(row.get("rerun_reason"))] += 1
        counts.rerun_statuses[str(row.get("status"))] += 1
        counts.contaminated += bool(row.get("contaminated"))
        if rerun["graded"]:
            setting.attempts.append(scored_attempt(rerun))
        elif rerun.get("contaminated"):
            # The start-event check voided the rerun too: an infrastructure failure by the design.
            counts.missing["contaminated"] += 1
            counts.contaminated += 1
        elif rerun.get("status") in HARNESS_ERRORS:
            # The harness itself failed again, which the design never scores.
            counts.missing[str(rerun["status"])] += 1
        elif rerun.get("missing_reason") and rerun.get("status") not in SCORED_STATUSES:
            counts.missing[str(rerun["missing_reason"])] += 1
        else:
            scored_attempt(rerun)  # raises with what to decide
    for setting in settings.values():
        for task in setting.tasks:
            versions = {a.version for a in setting.attempts if a.task == task}
            # The two stacks start from different starters, so compare those per stack.
            starters = [{a.starter for a in setting.scored(task, stack)} for stack in STACKS]
            if len(versions) > 1 or any(len(starter) > 1 for starter in starters):
                raise AnalysisError(
                    f"{setting.name}: {task} has attempts graded with different case, grader, image or "
                    "starter hashes; pick one run with --plan or --leave-out"
                )
    return Selection(settings, other_rows, len(first_round) - len(in_stage))


def scored_attempt(row: dict) -> Attempt:
    """Read a graded row, or stop with what a person must decide about an ungraded one."""
    if row["graded"]:
        return graded_attempt(row)
    status = row.get("status")
    if status in SCORED_STATUSES:
        raise AnalysisError(f"Row {row['id']} ended {status} but is not graded yet")
    if row.get("rerun_of") is not None:
        # A rerun gets no rerun of its own, so the choice is a grade or `run.py missing`.
        if status in INFRASTRUCTURE_STATUSES:
            raise AnalysisError(f"Row {row['id']} ended {status}: report it with `run.py missing` and the reason")
        raise AnalysisError(
            f"Row {row['id']} ended {status}: decide before analysis, grade it with --agent-caused, "
            "or report it with `run.py missing` if it failed for an infrastructure reason"
        )
    if row.get("contaminated") or status in INFRASTRUCTURE_STATUSES:
        # `grade` refuses these, so a rerun is the only way forward.
        raise AnalysisError(f"Row {row['id']} ended {status}, an infrastructure failure: rerun it")
    raise AnalysisError(
        f"Row {row['id']} ended {status}: decide before analysis, grade it with --agent-caused or rerun it"
    )


# --- Numbers --------------------------------------------------------------------


def mean(values: Iterable[Fraction]) -> Fraction:
    values = list(values)
    return sum(values, Fraction(0)) / len(values)


def number(value: Fraction | float | None, places: int = 6) -> float | None:
    """A value for the JSON output; every rule was already decided on the exact value."""
    return None if value is None else round(float(value), places)


def percent(value: Fraction | None) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.1f}%"


def distribution(values: Sequence[Fraction]) -> dict[str, Any]:
    """The spread of failed shares: summary statistics and how many attempts had each share."""
    if not values:
        return {"attempts": 0}
    floats = sorted(float(value) for value in values)
    result: dict[str, Any] = {
        "attempts": len(values),
        "mean": number(mean(values)),
        # The sample standard deviation, comparable with the spread the
        # design's detectable-difference figure assumes for single attempts.
        "standard_deviation": number(statistics.stdev(floats)) if len(floats) > 1 else None,
        "min": number(floats[0]),
        "median": number(statistics.median(floats)),
        "max": number(floats[-1]),
        "zero_failed": sum(1 for value in values if value == 0),
        "all_failed": sum(1 for value in values if value == 1),
    }
    if len(floats) > 1:
        quartiles = statistics.quantiles(floats, n=4, method="inclusive")
        result["quartiles"] = [number(quartiles[0]), number(quartiles[2])]
    result["shares"] = {f"{float(share):.6f}": count for share, count in sorted(Counter(values).items())}
    return result


# --- The win rules ----------------------------------------------------------------


def other(stack: str) -> str:
    return CITRY if stack == DJANGO else DJANGO


def rule_one(winner: Fraction, loser: Fraction) -> bool:
    """Rule 1: the winner's mean is at least 30% lower than the loser's, and at least 5 points lower."""
    return winner <= (1 - RELATIVE_GAP) * loser and loser - winner >= ABSOLUTE_GAP


def task_means(setting: Setting, tasks: Sequence[str]) -> dict[str, dict[str, Fraction]]:
    return {task: {stack: mean(a.share for a in setting.scored(task, stack)) for stack in STACKS} for task in tasks}


def side_means(means: dict[str, dict[str, Fraction]], tasks: Iterable[str]) -> dict[str, Fraction]:
    """The task-averaged mean: each side's attempts averaged within each task, then the tasks averaged."""
    tasks = list(tasks)
    return {stack: mean(means[task][stack] for task in tasks) for stack in STACKS}


def permutation_test(setting: Setting, tasks: Sequence[str], *, seed: int, draws: int = DRAWS) -> dict[str, Any]:
    """
    Run the design's one-sided permutation test for both directions from the same shuffles.

    Each shuffle reassigns which side each attempt belongs to within its
    task, keeping each side's number of attempts there. The gap is Django's
    task-averaged mean minus Citry's. For Citry, p counts the shuffles whose
    gap is at least the real one; for Django, those whose gap is at most the
    real one (Citry's mean minus Django's at least as large). Both add one
    and divide by draws + 1, as the design says.

    The sums are whole numbers scaled by a common denominator, so a shuffle
    whose gap equals the real one counts, with no rounding in between.
    """
    if draws <= 0:
        raise AnalysisError("draws must be positive")
    # Every share is k/n with a small n, so scaling by the common
    # denominator makes each share a whole number. Multiplying each side's
    # sum by size / (its attempts in the task) turns it into that side's task
    # mean times size, so the gap times a constant is a whole number and a
    # shuffle that ties the real gap is counted exactly.
    scale = math.lcm(*(a.share.denominator for a in setting.attempts))
    size = math.lcm(*(len(setting.scored(task, stack)) for task in tasks for stack in STACKS))
    pools: list[tuple[list[int], int, int, int]] = []
    real_gap = 0
    # Tasks in name order and attempts in id order, so the shuffles depend
    # on neither the order of the input rows nor the order of --tasks.
    for task in sorted(tasks):
        pooled = sorted((a for stack in STACKS for a in setting.scored(task, stack)), key=lambda a: a.id)
        values = [int(a.share * scale) for a in pooled]
        django_size = len(setting.scored(task, DJANGO))
        django_weight, citry_weight = size // django_size, size // (len(pooled) - django_size)
        pools.append((values, django_size, django_weight, citry_weight))
        real_gap += sum(v for v, a in zip(values, pooled, strict=True) if a.stack == DJANGO) * django_weight
        real_gap -= sum(v for v, a in zip(values, pooled, strict=True) if a.stack == CITRY) * citry_weight
    rng = random.Random(seed)  # noqa: S311 - a reproducible test, not a secret
    citry_count = django_count = 0
    for _ in range(draws):
        drawn = 0
        for values, django_size, django_weight, citry_weight in pools:
            shuffled = values[:]
            rng.shuffle(shuffled)
            # The first django_size values go to Django, the rest to Citry.
            drawn += sum(shuffled[:django_size]) * django_weight - sum(shuffled[django_size:]) * citry_weight
        citry_count += drawn >= real_gap
        django_count += drawn <= real_gap
    return {
        "draws": draws,
        "seed": seed,
        "shuffles_at_least_as_large": {CITRY: citry_count, DJANGO: django_count},
        "p": {CITRY: Fraction(citry_count + 1, draws + 1), DJANGO: Fraction(django_count + 1, draws + 1)},
    }


def cost_numbers(attempts: Sequence[Attempt]) -> dict[str, Fraction]:
    """Finish rate, median tokens and median time per attempt, pooled over the side's scored attempts."""
    return {
        "finish_rate": Fraction(sum(a.finished for a in attempts), len(attempts)),
        "median_tokens": Fraction(statistics.median(Fraction(a.tokens) for a in attempts)),
        "median_seconds": Fraction(statistics.median(a.seconds for a in attempts)),
    }


def cost_check(winner: dict[str, Fraction], loser: dict[str, Fraction]) -> dict[str, bool]:
    """The design's cost check for the side that left fewer bugs."""
    checks = {
        "finish_rate": winner["finish_rate"] >= loser["finish_rate"] - FINISH_RATE_SLACK,
        "median_tokens": winner["median_tokens"] <= COST_RATIO * loser["median_tokens"],
        "median_seconds": winner["median_seconds"] <= COST_RATIO * loser["median_seconds"],
    }
    return checks | {"passed": all(checks.values())}


def judge(
    setting: Setting, *, tasks: Sequence[str] | None, attempts_per_task: int | None, seed: int, draws: int = DRAWS
) -> dict:
    """Apply "What counts as a win" to one setting's rows and return every number it read."""
    tasks = sorted(tasks) if tasks else setting.tasks
    unknown = sorted(set(setting.tasks) - set(tasks))
    if unknown:
        raise AnalysisError(f"{setting.name}: rows for tasks not in --tasks: {', '.join(unknown)}")
    # Places the design planned but no row holds (a task never run) are missing too.
    never_run: dict[str, int] = dict.fromkeys(STACKS, 0)
    if attempts_per_task is not None:
        for task in tasks:
            for stack in STACKS:
                present = setting.places[task, stack]
                if present > attempts_per_task:
                    raise AnalysisError(
                        f"{setting.name}: {present} attempts of {task} on {stack}, more than --attempts-per-task"
                    )
                never_run[stack] += attempts_per_task - present
    sides: dict[str, dict[str, Any]] = {}
    for stack in STACKS:
        counts = setting.counts[stack]
        attempts = setting.side(stack)
        missing = sum(counts.missing.values()) + never_run[stack]
        sides[stack] = {
            "places": sum(n for (_, s), n in setting.places.items() if s == stack) + never_run[stack],
            "scored": len(attempts),
            "missing": missing,
            "missing_causes": dict(sorted((counts.missing + Counter({"never run": never_run[stack]})).items())),
            "contaminated": counts.contaminated,
            "infrastructure_reruns": dict(sorted(counts.reruns.items())),
            "rerun_original_statuses": dict(sorted(counts.rerun_statuses.items())),
            "did_not_start": {
                "total": sum(a.did_not_start for a in attempts),
                "patch_not_applied": sum(not a.patch_applied for a in attempts),
                "app_not_started": sum(a.patch_applied and not a.app_started for a in attempts),
                "every_page_failed": sum(a.app_started and a.every_page_failed for a in attempts),
            },
            "clean": sum(a.clean for a in attempts),
            "token_cap": sum(a.token_cap for a in attempts),
            "flake": {
                "flaky_requirement_results": sum(a.flaky for a in attempts),
                "requirement_results": sum(a.requirements for a in attempts),
                "rate": number(
                    Fraction(sum(a.flaky for a in attempts), sum(a.requirements for a in attempts))
                    if attempts
                    else None
                ),
                "attempts_with_a_flaky_requirement": sum(a.flaky > 0 for a in attempts),
            },
            "spread": distribution([a.share for a in attempts]),
        }
    places = sum(int(side["places"]) for side in sides.values())
    missing = sum(int(side["missing"]) for side in sides.values())
    result: dict[str, Any] = {
        "setting": setting.name,
        "tasks": tasks,
        "task_count": len(tasks),
        "design_task_count": DESIGN_TASKS,
        "attempts": {
            "places": places,
            "scored": places - missing,
            "missing": missing,
            "missing_share": number(Fraction(missing, places) if places else None),
        },
        "sides": sides,
    }
    # No result when too many attempts are missing, or when a task has no
    # scored attempt on one side, because the task-averaged mean needs a
    # mean for every task.
    empty = [f"{task} on {stack}" for task in tasks for stack in STACKS if not setting.scored(task, stack)]
    if not places or Fraction(missing, places) > MISSING_LIMIT:
        return result | {
            "outcome": OUTCOME_NO_RESULT,
            "reason": f"more than {percent(MISSING_LIMIT)} of attempts are missing",
        }
    if empty:
        return result | {"outcome": OUTCOME_NO_RESULT, "reason": f"no scored attempt for {', '.join(empty)}"}

    means = task_means(setting, tasks)
    overall = side_means(means, tasks)
    permutation = permutation_test(setting, tasks, seed=seed, draws=draws)
    leave_one_out = (
        {task: side_means(means, [t for t in tasks if t != task]) for task in tasks} if len(tasks) > 1 else {}
    )
    costs = {stack: cost_numbers(setting.side(stack)) for stack in STACKS}
    directions: dict[str, dict[str, Any]] = {}
    for winner in (CITRY, DJANGO):
        loser = other(winner)
        rules = {
            "rule_1": rule_one(overall[winner], overall[loser]),
            "rule_2": permutation["p"][winner] < ALPHA,
            "rule_3": sum(means[task][winner] < means[task][loser] for task in tasks) >= TASKS_LOWER,
            # With one task there is no way to leave one out, so the rule cannot hold.
            "rule_4": bool(leave_one_out) and all(rule_one(m[winner], m[loser]) for m in leave_one_out.values()),
        }
        cost = cost_check(costs[winner], costs[loser])
        directions[winner] = {
            "rules": rules,
            "tasks_lower": sum(means[task][winner] < means[task][loser] for task in tasks),
            "p": number(permutation["p"][winner]),
            "cost": cost,
            "fewer_bugs": all(rules.values()),
            # The design names this case: the gap rests on one task.
            "rests_on_one_task": rules["rule_1"] and rules["rule_2"] and rules["rule_3"] and not rules["rule_4"],
        }
    outcome = OUTCOME_NO_DIFFERENCE
    for winner in (CITRY, DJANGO):
        if directions[winner]["fewer_bugs"]:
            outcome = f"{NAMES[winner]} left fewer bugs"
            if not directions[winner]["cost"]["passed"]:
                outcome += ", at a cost"
    return result | {
        "outcome": outcome,
        "means": {stack: number(overall[stack]) for stack in STACKS}
        | {"django_minus_citry": number(overall[DJANGO] - overall[CITRY])},
        "per_task": {
            task: {
                stack: {"mean": number(means[task][stack])}
                | {"spread": distribution([a.share for a in setting.scored(task, stack)])}
                for stack in STACKS
            }
            | {"django_minus_citry": number(means[task][DJANGO] - means[task][CITRY])}
            for task in tasks
        },
        "permutation": {
            "draws": permutation["draws"],
            "seed": permutation["seed"],
            "shuffles_at_least_as_large": permutation["shuffles_at_least_as_large"],
            "p": {stack: number(p) for stack, p in permutation["p"].items()},
        },
        "leave_one_out": {
            task: {stack: number(m[stack]) for stack in STACKS}
            | {f"rule_1_{winner}": rule_one(m[winner], m[other(winner)]) for winner in (CITRY, DJANGO)}
            for task, m in leave_one_out.items()
        },
        "cost": {stack: {key: number(value) for key, value in costs[stack].items()} for stack in STACKS},
        "directions": directions,
    }


# --- Calibration -------------------------------------------------------------------


def distance_to_range(rate: Fraction) -> Fraction:
    return max(CLEAN_LOW - rate, rate - CLEAN_HIGH, Fraction(0))


def weakest(indexes: Iterable[int], key: Callable[[int], Fraction]) -> int:
    """The index with the smallest key; every tie goes to the weaker (lower) setting, as the design says."""
    return min(indexes, key=lambda index: (key(index), index))


def pick_settings(ladder: Sequence[str], rates: dict[str, Fraction]) -> dict[str, Any]:
    """
    Apply the calibration rule to the pooled clean rates, ladder weakest first.

    Returns the rule that decided, the headline and second settings, and
    what to do when no pair can be picked.
    """
    rate = [rates[setting] for setting in ladder]
    indexes = range(len(ladder))
    qualifying = [i for i in indexes if CLEAN_LOW <= rate[i] <= CLEAN_HIGH]
    # Rule 2 needs a pair of qualifying settings.
    if len(qualifying) >= 2:
        headline = weakest(qualifying, lambda i: abs(rate[i] - CLEAN_TARGET))
        second = weakest((i for i in qualifying if i != headline), lambda i: -abs(rate[i] - rate[headline]))
        return {"rule": 2, "headline": ladder[headline], "second": ladder[second]}
    if len(qualifying) == 1:
        headline = qualifying[0]
        neighbours = [i for i in (headline - 1, headline + 1) if 0 <= i < len(ladder)]
        if not neighbours:
            # A one-setting ladder has no neighbour to add.
            return {"rule": 3, "headline": ladder[headline], "second": None}
        neighbour = weakest(neighbours, lambda i: distance_to_range(rate[i]))
        return {"rule": 3, "headline": ladder[headline], "second": ladder[neighbour]}
    # The ladder jumps across the range: one setting below 20%, the next
    # stronger one above 80%.
    jumps = [i for i in indexes[:-1] if rate[i] < CLEAN_LOW and rate[i + 1] > CLEAN_HIGH]
    if jumps:
        low = weakest(jumps, lambda i: abs((rate[i] + rate[i + 1]) / 2 - CLEAN_TARGET))
        headline = weakest((low, low + 1), lambda i: abs(rate[i] - CLEAN_TARGET))
        second = low + 1 if headline == low else low
        return {"rule": 4, "headline": ladder[headline], "second": ladder[second]}
    if all(r > CLEAN_HIGH for r in rate):
        return {
            "rule": 5,
            "headline": None,
            "second": None,
            "action": "grow the app by the next pre-registered growth step and calibrate again; "
            "if no growth step is left, stop the round and publish the calibration results",
        }
    if all(r < CLEAN_LOW for r in rate):
        if ladder[-1] == EXTRA_SETTING:
            action = f"{EXTRA_SETTING} is below 20% too: stop the round and publish the calibration results"
        else:
            action = f"add {EXTRA_SETTING} to the top of the ladder and calibrate it"
        return {"rule": 6, "headline": None, "second": None, "action": action}
    # Only a jump from above 80% down to below 20% is left, which the design does not cover.
    return {
        "rule": None,
        "headline": None,
        "second": None,
        "action": "the design's rule picks no setting for these rates; the maintainers decide and log it",
    }


def calibrate(selection: Selection, ladder: Sequence[str]) -> dict:
    """Each setting's clean rate, pooled over both sides, and the settings the design's rule picks."""
    unknown = sorted(set(selection.settings) - set(ladder))
    if unknown:
        raise AnalysisError(f"Settings not on the ladder: {', '.join(unknown)}")
    if len(set(ladder)) != len(ladder):
        raise AnalysisError("The ladder names a setting twice")
    settings: dict[str, dict[str, Any]] = {}
    rates: dict[str, Fraction] = {}
    for name in ladder:
        setting = selection.settings.get(name)
        if setting is None or not setting.attempts:
            raise AnalysisError(f"{name} has no scored calibration attempt")
        attempts = setting.attempts
        clean = sum(a.clean for a in attempts)
        rates[name] = Fraction(clean, len(attempts))
        settings[name] = {
            "scored": len(attempts),
            "clean": clean,
            "clean_rate": number(rates[name]),
            "qualifies": CLEAN_LOW <= rates[name] <= CLEAN_HIGH,
            "missing": sum(sum(setting.counts[stack].missing.values()) for stack in STACKS),
            "token_cap": sum(a.token_cap for a in attempts),
            "sides": {
                stack: {
                    "scored": len(setting.side(stack)),
                    "clean": sum(a.clean for a in setting.side(stack)),
                    "contaminated": setting.counts[stack].contaminated,
                    "infrastructure_reruns": dict(sorted(setting.counts[stack].reruns.items())),
                    "missing": sum(setting.counts[stack].missing.values()),
                }
                for stack in STACKS
            },
        }
    pick = pick_settings(ladder, rates)
    chosen = [name for name in (pick["headline"], pick["second"]) if name]
    chosen_attempts = [a for name in chosen for a in selection.settings[name].attempts]
    cap_share = Fraction(sum(a.token_cap for a in chosen_attempts), len(chosen_attempts)) if chosen_attempts else None
    return {
        "ladder": list(ladder),
        "settings": settings,
        "pick": pick,
        "token_cap": {
            "share_at_chosen_settings": number(cap_share),
            # The design doubles the cap when more than 10% of these attempts reach it.
            "double_the_cap": cap_share is not None and cap_share > TOKEN_CAP_LIMIT,
        },
    }


# --- Output -------------------------------------------------------------------------


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def provenance(paths: Sequence[Path]) -> dict[str, Any]:
    return {
        "script_sha256": sha256(Path(__file__)),
        "python": platform.python_version(),
        "inputs": [{"name": path.name, "sha256": sha256(path)} for path in paths],
    }


def verdict_report(
    selection: Selection,
    *,
    headline: str,
    stage: str,
    seed: int,
    tasks: Sequence[str] | None,
    attempts_per_task: int | None,
    draws: int = DRAWS,
) -> dict:
    if headline not in selection.settings:
        raise AnalysisError(f"No {stage} rows for the headline setting {headline}")
    order = [headline, *sorted(name for name in selection.settings if name != headline)]
    results = {
        name: judge(selection.settings[name], tasks=tasks, attempts_per_task=attempts_per_task, seed=seed, draws=draws)
        | {"role": "headline" if name == headline else "other"}
        for name in order
    }
    report: dict[str, Any] = {
        "kind": "verdict",
        "stage": stage,
        "headline": headline,
        "headline_outcome": results[headline]["outcome"],
        # The design reports a disagreement and keeps the headline result as it is.
        "settings_disagree": len({result["outcome"] for result in results.values()}) > 1,
        "settings": results,
        "rows_left_out": {"not_first_round": selection.other_rows, "other_stage_or_plan": selection.other_stages},
    }
    if stage == "pilot":
        attempts = [a for setting in selection.settings.values() for a in setting.attempts]
        clean = sum(a.clean for a in selection.settings[headline].attempts)
        cap_share = Fraction(sum(a.token_cap for a in attempts), len(attempts)) if attempts else None
        report["pilot"] = {
            "headline_clean": clean,
            "headline_scored": len(selection.settings[headline].attempts),
            # At least 10 of 12 clean means the tasks are too easy: add every reserve requirement.
            "add_reserve_requirements": clean >= PILOT_TOO_EASY,
            "token_cap_share": number(cap_share),
            "double_the_cap": cap_share is not None and cap_share > TOKEN_CAP_LIMIT,
        }
    return report


def side_table(result: dict) -> list[str]:
    sides = result["sides"]
    lines = [
        "| | Citry | Django |",
        "|---|---|---|",
        f"| Places in the design | {sides[CITRY]['places']} | {sides[DJANGO]['places']} |",
        f"| Scored | {sides[CITRY]['scored']} | {sides[DJANGO]['scored']} |",
        f"| Missing | {sides[CITRY]['missing']} | {sides[DJANGO]['missing']} |",
        f"| Contaminated | {sides[CITRY]['contaminated']} | {sides[DJANGO]['contaminated']} |",
        "| Infrastructure reruns | "
        + " | ".join(
            ", ".join(f"{cause}: {n}" for cause, n in sides[stack]["infrastructure_reruns"].items()) or "0"
            for stack in (CITRY, DJANGO)
        )
        + " |",
        "| App did not start, or every page failed | "
        f"{sides[CITRY]['did_not_start']['total']} | {sides[DJANGO]['did_not_start']['total']} |",
        f"| Clean (every requirement passed) | {sides[CITRY]['clean']} | {sides[DJANGO]['clean']} |",
        f"| Flake rate | {percent(sides[CITRY]['flake']['rate'])} | {percent(sides[DJANGO]['flake']['rate'])} |",
        "| Standard deviation of one attempt's failed share | "
        f"{sides[CITRY]['spread'].get('standard_deviation')} | {sides[DJANGO]['spread'].get('standard_deviation')} |",
    ]
    return lines


def verdict_markdown(report: dict) -> str:
    lines = [
        f"# First round: {report['stage']} result",
        "",
        f"Headline setting `{report['headline']}`: **{report['headline_outcome']}**.",
        "",
    ]
    if report["settings_disagree"]:
        lines += ["The settings disagree. The headline result stands as it is.", ""]
    for name, result in report["settings"].items():
        lines += [f"## {name} ({result['role']})", "", f"Outcome: **{result['outcome']}**."]
        if result.get("reason"):
            lines += ["", f"Reason: {result['reason']}."]
        if result["task_count"] != result["design_task_count"]:
            lines += [
                "",
                f"These rows hold {result['task_count']} tasks; the design runs {result['design_task_count']}.",
            ]
        lines += ["", *side_table(result), ""]
        if "means" not in result:
            continue
        lines += [
            "| Task | Citry mean | Django mean | Django minus Citry |",
            "|---|---|---|---|",
        ]
        for task, row in result["per_task"].items():
            lines.append(
                f"| {task} | {percent(row[CITRY]['mean'])} | {percent(row[DJANGO]['mean'])} "
                f"| {percent(row['django_minus_citry'])} |"
            )
        lines.append(
            f"| **All tasks** | {percent(result['means'][CITRY])} | {percent(result['means'][DJANGO])} "
            f"| {percent(result['means']['django_minus_citry'])} |"
        )
        lines += ["", "| Rule | Citry fewer bugs | Django fewer bugs |", "|---|---|---|"]
        labels = {
            "rule_1": "1. Mean at least 30% and 5 points lower",
            "rule_2": "2. Permutation test p < 0.05",
            "rule_3": "3. Lower on at least 3 tasks",
            "rule_4": "4. Rule 1 holds with any one task left out",
        }
        directions = result["directions"]
        for key, label in labels.items():
            lines.append(
                f"| {label} | {yes(directions[CITRY]['rules'][key])} | {yes(directions[DJANGO]['rules'][key])} |"
            )
        lines.append(f"| p | {directions[CITRY]['p']} | {directions[DJANGO]['p']} |")
        citry_cost, django_cost = directions[CITRY]["cost"], directions[DJANGO]["cost"]
        lines.append(f"| Cost check | {yes(citry_cost['passed'])} | {yes(django_cost['passed'])} |")
        citry, django = result["cost"][CITRY], result["cost"][DJANGO]
        lines += [
            "",
            "| Cost | Citry | Django |",
            "|---|---|---|",
            f"| Finish rate | {percent(citry['finish_rate'])} | {percent(django['finish_rate'])} |",
            f"| Median tokens | {citry['median_tokens']:,.0f} | {django['median_tokens']:,.0f} |",
            f"| Median time (s) | {citry['median_seconds']:.1f} | {django['median_seconds']:.1f} |",
            "",
            f"Permutation test: {result['permutation']['draws']:,} shuffles, seed {result['permutation']['seed']}.",
            "",
        ]
        for winner in (CITRY, DJANGO):
            if directions[winner]["rests_on_one_task"]:
                lines += [f"{NAMES[winner]} meets rules 1 to 3 but not rule 4: the gap rests on one task.", ""]
    if "pilot" in report:
        pilot = report["pilot"]
        lines += [
            "## Pilot checks",
            "",
            f"- Headline setting clean attempts: {pilot['headline_clean']} of {pilot['headline_scored']}"
            f" (add every reserve requirement: {yes(pilot['add_reserve_requirements'])}).",
            f"- Attempts that reached the token cap: {percent(pilot['token_cap_share'])}"
            f" (double the cap: {yes(pilot['double_the_cap'])}).",
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def calibration_markdown(report: dict) -> str:
    pick = report["pick"]
    lines = ["# First round: calibration", ""]
    if pick["headline"]:
        lines.append(f"Rule {pick['rule']} picks headline `{pick['headline']}` and second `{pick['second']}`.")
    else:
        rule = f"Rule {pick['rule']}" if pick["rule"] else "No rule"
        lines.append(f"{rule}: {pick['action']}.")
    lines += [
        "",
        "| Setting | Clean | Scored | Clean rate | Qualifies | Citry clean | Django clean |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, setting in report["settings"].items():
        sides = setting["sides"]
        lines.append(
            f"| `{name}` | {setting['clean']} | {setting['scored']} | {percent(setting['clean_rate'])} "
            f"| {yes(setting['qualifies'])} | {sides[CITRY]['clean']} of {sides[CITRY]['scored']} "
            f"| {sides[DJANGO]['clean']} of {sides[DJANGO]['scored']} |"
        )
    cap = report["token_cap"]
    lines += [
        "",
        f"Attempts at the chosen settings that reached the token cap: {percent(cap['share_at_chosen_settings'])}"
        f" (double the cap: {yes(cap['double_the_cap'])}).",
    ]
    return "\n".join(lines) + "\n"


def yes(value: object) -> str:
    return "yes" if value else "no"


def write(out: Path, report: dict, markdown: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "analysis.json").write_text(json.dumps(report, indent=2, sort_keys=False) + "\n")
    (out / "summary.md").write_text(markdown)


def parse(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("verdict", "Judge a stage's attempts by the design's win rule, per setting"),
        ("calibration", "Compute clean rates and pick the headline and second settings"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("rows", type=Path, nargs="+", help="JSON files that `run.py report` printed")
        command.add_argument("--out", type=Path, required=True, help="Directory for analysis.json and summary.md")
        command.add_argument("--plan", action="append", help="Use only rows of this plan id (repeatable)")
        command.add_argument(
            "--leave-out",
            action="append",
            default=[],
            metavar="PLAN:TASK",
            help="Leave out one task's rows from one plan, such as a task a grader bug voided (repeatable)",
        )
        if name == "verdict":
            command.add_argument("--stage", default="scored", help="Stage to judge: scored (default) or pilot")
            command.add_argument("--headline", required=True, help="The headline setting, MODEL/EFFORT")
            command.add_argument("--seed", type=int, required=True, help="Seed for the permutation test's shuffles")
            command.add_argument(
                "--tasks",
                nargs="+",
                help="Every task the design ran; with --attempts-per-task, a task without rows counts as missing",
            )
            command.add_argument(
                "--attempts-per-task", type=int, help="Attempts per task per side the design planned (6 when scored)"
            )
        else:
            command.add_argument(
                "--ladder", nargs="+", default=list(LADDER), help="Settings MODEL/EFFORT, weakest first"
            )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse(argv)
    try:
        leave_out = [tuple(entry.split(":", 1)) for entry in args.leave_out]
        if any(len(entry) != 2 for entry in leave_out):
            raise AnalysisError("--leave-out takes PLAN:TASK")
        rows = load_rows(args.rows)
        filters = {"plans": args.plan, "leave_out": args.leave_out}
        if args.command == "verdict":
            if args.stage == "scored" and (not args.tasks or args.attempts_per_task is None):
                # Without them a task that never ran would vanish instead of counting as missing.
                raise AnalysisError("The scored stage needs --tasks and --attempts-per-task from the pre-registration")
            selection = select(rows, stage=args.stage, plans=args.plan, leave_out=leave_out)
            report = verdict_report(
                selection,
                headline=args.headline,
                stage=args.stage,
                seed=args.seed,
                tasks=args.tasks,
                attempts_per_task=args.attempts_per_task,
            )
            markdown = verdict_markdown(report)
        else:
            selection = select(rows, stage="calibration", plans=args.plan, leave_out=leave_out)
            report = calibrate(selection, args.ladder) | {"kind": "calibration"}
            markdown = calibration_markdown(report)
    except AnalysisError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    write(args.out, report | {"filters": filters, "provenance": provenance(args.rows)}, markdown)
    print(args.out / "summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
