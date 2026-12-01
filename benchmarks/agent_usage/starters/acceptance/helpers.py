"""Helpers the acceptance tests share: the readiness rule, login, and locators."""

from __future__ import annotations

from playwright.sync_api import Locator, Page, expect

# The two people who can log in (spec.md, "People in the fixture data").
PASSWORDS = {"owner": "owner-password", "viewer": "viewer-password"}

# Project ids in the fixture data.
WEBSITE, MOBILE, HIRING, BUDGET, RESEARCH = 1, 2, 3, 4, 5


def open_page(page: Page, path: str) -> None:
    """Open a page with the one readiness rule every build shares."""
    page.goto(path, wait_until="load")
    page.wait_for_load_state("networkidle")


def log_in(page: Page, username: str) -> None:
    open_page(page, "/login/")
    page.get_by_test_id("login-username").fill(username)
    page.get_by_test_id("login-password").fill(PASSWORDS[username])
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("current-user")).to_be_visible()
    page.wait_for_load_state("networkidle")


def mark_page(page: Page) -> None:
    """Leave a value in the window that a full page load would erase."""
    page.evaluate("window.__acceptanceMarker = 'still here'")


def assert_no_full_load(page: Page) -> None:
    assert page.evaluate("window.__acceptanceMarker") == "still here", (
        "the page was reloaded; the spec asks for an update without a full load"
    )


def task_row(page: Page, title: str) -> Locator:
    """The task row whose title is exactly `title`."""
    return page.get_by_test_id("task-row").filter(
        has=page.get_by_test_id("task-title").get_by_text(title, exact=True)
    )


def member_row(page: Page, name: str) -> Locator:
    """The member row whose chip shows `name`."""
    return page.get_by_test_id("member-row").filter(
        has=page.get_by_test_id("member-chip").get_by_text(name)
    )


def chip_names(container: Locator) -> list[str]:
    """The names shown by the member chips inside `container`, in page order."""
    texts = container.get_by_test_id("member-chip").all_inner_texts()
    return [_without_initials(text) for text in texts]


def _without_initials(text: str) -> str:
    # A chip shows initials and then the full name; keep the name.
    lines = [part.strip() for part in text.split("\n") if part.strip()]
    return lines[-1] if lines else ""
