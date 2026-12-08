"""
pytest plugin the grader loads into every run of a task's hidden checks.

It does three things the same way for every task and both stacks, so a
task's own checks need not do them:

- accept every browser dialog, as the design asks;
- record each uncaught browser error (Playwright's `pageerror`) against the
  check that was running, without failing that check: an uncaught error is
  a requirement of its own, scored by the harness;
- record the HTTP status of each page a check loads, so the harness can
  tell an app where every page fails from one that lacks a feature;
- write one JSON report with each check's outcome and requirement id.

A task's checks must leave dialogs and `pageerror` to this plugin.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Browser, BrowserContext, Page

REPORT = Path(os.environ.get("GRADER_REPORT", "/results/report.json"))
# The acceptance suite watches dialogs and page errors itself, so the
# preflight turns the watch off and keeps only the report.
WATCH = os.environ.get("GRADER_WATCH", "1") == "1"

# The check running now; page errors that arrive while it runs belong to it.
_current: dict[str, str | None] = {"nodeid": None}
_checks: dict[str, dict[str, Any]] = {}
_collection_errors: list[str] = []


def _on_page_error(error: object) -> None:
    nodeid = _current["nodeid"] or "<outside a check>"
    entry = _checks.setdefault(nodeid, {"requirement": None, "phases": {}, "page_errors": []})
    entry["page_errors"].append(str(error)[:2000])


def _accept(dialog: Any) -> None:
    dialog.accept()


def _on_response(page: Page, response: Any) -> None:
    # Only a page load in the main frame counts; scripts, styles and
    # background requests do not.
    if not response.request.is_navigation_request() or response.frame != page.main_frame:
        return
    nodeid = _current["nodeid"] or "<outside a check>"
    entry = _checks.setdefault(nodeid, {"requirement": None, "phases": {}, "page_errors": []})
    entry.setdefault("pages", []).append({"path": urlsplit(response.url).path, "status": response.status})


def watch(page: Page) -> None:
    page.on("pageerror", _on_page_error)
    page.on("dialog", _accept)
    page.on("response", lambda response: _on_response(page, response))


def _watch_context(context: BrowserContext) -> BrowserContext:
    # Every page a context opens later, including through new_page(), fires
    # the context's "page" event before the check can load anything in it.
    context.on("page", watch)
    return context


def _install() -> None:
    """Wrap the two ways a check gets a browser page, so every page is watched."""
    new_context = Browser.new_context
    new_page = Browser.new_page

    def watched_context(self: Browser, *args: Any, **kwargs: Any) -> BrowserContext:
        return _watch_context(new_context(self, *args, **kwargs))

    def watched_page(self: Browser, *args: Any, **kwargs: Any) -> Page:
        # Browser.new_page opens its own context without going through the
        # public new_context, so its page is watched directly. It is still
        # blank here, so no error can have been missed.
        page = new_page(self, *args, **kwargs)
        watch(page)
        return page

    Browser.new_context = watched_context  # type: ignore[method-assign]
    Browser.new_page = watched_page  # type: ignore[method-assign]


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "requirement(id): the hidden requirement this check proves")
    if WATCH:
        _install()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        marks = [mark.args[0] if mark.args else None for mark in item.iter_markers("requirement")]
        # One requirement per check keeps the score simple: a check that
        # fails fails exactly one requirement.
        requirement = marks[0] if len(marks) == 1 and isinstance(marks[0], str) else None
        _checks[item.nodeid] = {
            "requirement": requirement,
            "marks": [str(mark) for mark in marks],
            "phases": {},
            "page_errors": [],
        }


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Any:  # noqa: ARG001
    _current["nodeid"] = item.nodeid
    try:
        yield
    finally:
        _current["nodeid"] = None


def write_report(exit_status: int | None = None) -> None:
    """
    Write the report now, replacing the last one in one step.

    The report is written after collection and after each check, not only
    at the end, so a run the harness stops at its time limit still shows
    which checks finished. A check that never finished has not passed.
    """
    checks = {}
    for nodeid, entry in _checks.items():
        phases = entry["phases"]
        # A check passes only when its setup, call and teardown all passed; a
        # skipped or unfinished check does not count as a pass.
        passed = phases.get("call") == "passed" and all(value == "passed" for value in phases.values())
        checks[nodeid] = entry | {"passed": passed}
    report = {"checks": checks, "collection_errors": _collection_errors, "exit_status": exit_status}
    temporary = REPORT.with_name(REPORT.name + ".partial")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(REPORT)


def pytest_collection_finish(session: pytest.Session) -> None:  # noqa: ARG001
    write_report()


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    entry = _checks.setdefault(report.nodeid, {"requirement": None, "phases": {}, "page_errors": []})
    entry["phases"][report.when] = report.outcome
    if report.failed:
        entry.setdefault("failure", report.longreprtext[-4000:])
    if report.when == "teardown":
        write_report()


def pytest_collectreport(report: pytest.CollectReport) -> None:
    if report.failed:
        _collection_errors.append(f"{report.nodeid}: {report.longreprtext[-2000:]}")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:  # noqa: ARG001
    write_report(int(exitstatus))
