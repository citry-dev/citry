"""A few end-to-end checks in a real browser.

The app runs through start.sh (see base_url in conftest.py), so these tests
see what a visitor sees: htmx and Alpine running, the dialog opening and the
list updating in place.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect


@pytest.fixture
def errors(page: Page) -> list[str]:
    """Uncaught script errors; each test asserts there are none."""
    found: list[str] = []
    page.on("pageerror", lambda exc: found.append(str(exc)))
    page.on("dialog", lambda dialog: dialog.accept())
    return found


def _log_in(page: Page, username: str, password: str) -> None:
    page.goto("/login/")
    page.get_by_test_id("login-username").fill(username)
    page.get_by_test_id("login-password").fill(password)
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("current-user")).to_be_visible()


def test_owner_adds_a_task_in_the_dialog(page: Page, errors: list[str]) -> None:
    _log_in(page, "owner", "owner-password")
    page.goto("/projects/2/")
    page.wait_for_load_state("networkidle")
    count = page.get_by_test_id("open-task-count")
    before = int(re.findall(r"\d+", count.inner_text())[0])

    page.get_by_test_id("task-new").click()
    page.get_by_test_id("task-field-title").fill("ab")
    page.get_by_test_id("task-save").click()
    expect(page.get_by_test_id("task-error-title")).to_be_visible()
    # The swap replaced the focused Save button; focus moves to the first
    # field with an error.
    expect(page.get_by_test_id("task-field-title")).to_be_focused()
    # A 422 with a target is an answer, not a failed request.
    expect(page.locator("#request-error")).to_be_hidden()

    page.get_by_test_id("task-field-title").fill("Browser test task")
    page.get_by_test_id("task-save").click()
    expect(page.get_by_test_id("task-dialog")).to_be_hidden()
    expect(
        page.get_by_test_id("task-title").filter(has_text="Browser test task")
    ).to_be_visible()
    expect(count).to_have_text(f"{before + 1} open")
    assert errors == []


def test_viewer_sees_no_controls(page: Page, errors: list[str]) -> None:
    _log_in(page, "viewer", "viewer-password")
    page.goto("/projects/1/")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_test_id("task-row")).to_have_count(6)
    expect(page.get_by_test_id("task-new")).to_have_count(0)
    expect(page.get_by_test_id("task-edit")).to_have_count(0)
    assert errors == []


def test_member_added_without_reload(page: Page, errors: list[str]) -> None:
    _log_in(page, "owner", "owner-password")
    page.goto("/projects/1/members/")
    page.wait_for_load_state("networkidle")
    page.get_by_test_id("member-field-user").select_option(label="Dan Evans")
    page.get_by_test_id("member-add").click()
    expect(
        page.get_by_test_id("member-row").filter(has_text="Dan Evans")
    ).to_have_count(1)
    assert errors == []
