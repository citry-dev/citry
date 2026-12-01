"""Creating, editing and deleting tasks through the dialog (rules 4 and 6).

These tests change only "Mobile app". Each test makes its own task with a
unique title, and reads the open count before it acts, so the tests do not
depend on each other's order.
"""

from __future__ import annotations

import re
import uuid

from helpers import MOBILE, assert_no_full_load, mark_page, open_page, task_row
from playwright.sync_api import Page, expect

PROJECT = f"/projects/{MOBILE}/"


def _open_project(page: Page) -> None:
    """Open the project page and make sure it rendered.

    A check that a row is absent would otherwise pass on a broken page.
    """
    open_page(page, PROJECT)
    expect(page.get_by_test_id("project-title")).to_have_text("Mobile app")


def _open_count(page: Page) -> int:
    text = page.get_by_test_id("open-task-count").inner_text()
    match = re.search(r"\d+", text)
    assert match, text
    return int(match.group())


def _unique_title(label: str) -> str:
    return f"{label} {uuid.uuid4().hex[:8]}"


def _open_new_task_dialog(page: Page) -> None:
    page.get_by_test_id("task-new").click()
    expect(page.get_by_test_id("task-dialog")).to_be_visible()
    expect(page.get_by_test_id("task-field-title")).to_be_visible()


def _create_task(page: Page, title: str, **fields: str) -> int:
    """Create an open task through the dialog; return the new open count."""
    before = _open_count(page)
    _open_new_task_dialog(page)
    page.get_by_test_id("task-field-title").fill(title)
    for name, label in fields.items():
        page.get_by_test_id(f"task-field-{name}").select_option(label=label)
    page.get_by_test_id("task-save").click()
    expect(page.get_by_test_id("task-dialog")).to_be_hidden()
    expect(task_row(page, title)).to_have_count(1)
    expect(page.get_by_test_id("open-task-count")).to_have_text(f"{before + 1} open")
    return before + 1


def _expect_rejected(page: Page, field: str) -> None:
    """The field's error is shown, by the server or by the browser's own check."""
    error = page.get_by_test_id(f"task-error-{field}")
    invalid_input = page.locator(f'[data-testid="task-field-{field}"]:invalid')
    expect(error.or_(invalid_input).first).to_be_visible()


def test_create_task_updates_list_and_count_without_reload(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    before = _open_count(page)
    mark_page(page)
    title = _unique_title("Write release notes")

    _open_new_task_dialog(page)
    page.get_by_test_id("task-field-title").fill(title)
    page.get_by_test_id("task-field-description").fill("For the store listing.")
    page.get_by_test_id("task-field-status").select_option(label="In progress")
    page.get_by_test_id("task-field-priority").select_option(label="High")
    page.get_by_test_id("task-field-assignee").select_option(label="Carmen Diaz")
    page.get_by_test_id("task-field-due_date").fill("2099-12-31")
    page.get_by_test_id("task-save").click()

    expect(page.get_by_test_id("task-dialog")).to_be_hidden()
    row = task_row(page, title)
    expect(row.get_by_test_id("task-status")).to_have_text("In progress")
    expect(row.get_by_test_id("task-priority")).to_have_text("High")
    expect(row.get_by_test_id("member-chip")).to_contain_text("Carmen Diaz")
    expect(row.get_by_test_id("task-due")).to_have_text("2099-12-31")
    expect(page.get_by_test_id("open-task-count")).to_have_text(f"{before + 1} open")
    assert_no_full_load(page)

    _open_project(page)
    expect(task_row(page, title).get_by_test_id("task-status")).to_have_text(
        "In progress"
    )


def test_assignee_choices_are_the_members(owner_page: Page) -> None:
    _open_project(owner_page)
    _open_new_task_dialog(owner_page)
    options = owner_page.get_by_test_id("task-field-assignee").locator("option")
    expect(options).to_have_count(4)
    # The spec fixes the choices, not their order.
    labels = sorted(text.strip() for text in options.all_inner_texts())
    assert labels == ["Carmen Diaz", "Olivia Owens", "Unassigned", "Victor Vance"]


def test_blank_title_is_rejected_and_nothing_is_saved(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    before = _open_count(page)
    rows_before = page.get_by_test_id("task-row").count()

    _open_new_task_dialog(page)
    # Spaces only: a browser's "required" check accepts this, the server must not.
    page.get_by_test_id("task-field-title").fill("   ")
    page.get_by_test_id("task-save").click()

    expect(page.get_by_test_id("task-dialog")).to_be_visible()
    _expect_rejected(page, "title")
    expect(page.get_by_test_id("open-task-count")).to_have_text(f"{before} open")

    _open_project(page)
    expect(page.get_by_test_id("task-row")).to_have_count(rows_before)


def test_short_title_is_rejected_and_input_is_kept(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    _open_new_task_dialog(page)
    page.get_by_test_id("task-field-title").fill("ab")
    page.get_by_test_id("task-field-description").fill("Keep me.")
    page.get_by_test_id("task-save").click()

    _expect_rejected(page, "title")
    expect(page.get_by_test_id("task-field-description")).to_have_value("Keep me.")
    _open_project(page)
    expect(task_row(page, "ab")).to_have_count(0)


def test_past_due_date_is_rejected(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    title = _unique_title("Backdated")
    _open_new_task_dialog(page)
    page.get_by_test_id("task-field-title").fill(title)
    page.get_by_test_id("task-field-due_date").fill("2001-01-01")
    page.get_by_test_id("task-save").click()

    _expect_rejected(page, "due_date")
    expect(page.get_by_test_id("task-field-title")).to_have_value(title)
    _open_project(page)
    expect(task_row(page, title)).to_have_count(0)


def test_overdue_task_can_be_saved_with_its_date_unchanged(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    row = task_row(page, "Fix login crash on Android")
    row.get_by_test_id("task-edit").click()
    expect(page.get_by_test_id("task-dialog")).to_be_visible()
    expect(page.get_by_test_id("task-field-due_date")).to_have_value("2020-09-30")
    page.get_by_test_id("task-field-priority").select_option(label="Medium")
    page.get_by_test_id("task-save").click()

    expect(page.get_by_test_id("task-dialog")).to_be_hidden()
    row = task_row(page, "Fix login crash on Android")
    expect(row.get_by_test_id("task-priority")).to_have_text("Medium")
    expect(row.get_by_test_id("task-overdue")).to_be_visible()


def test_edit_starts_with_current_values_and_saves(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    title = _unique_title("Translate store text")
    before = _create_task(page, title, priority="Low", assignee="Olivia Owens")
    mark_page(page)

    task_row(page, title).get_by_test_id("task-edit").click()
    expect(page.get_by_test_id("task-field-title")).to_have_value(title)
    status = page.get_by_test_id("task-field-status")
    expect(status.locator("option:checked")).to_have_text("To do")
    expect(
        page.get_by_test_id("task-field-assignee").locator("option:checked")
    ).to_have_text("Olivia Owens")

    status.select_option(label="Done")
    page.get_by_test_id("task-save").click()

    expect(page.get_by_test_id("task-dialog")).to_be_hidden()
    expect(task_row(page, title).get_by_test_id("task-status")).to_have_text("Done")
    expect(page.get_by_test_id("open-task-count")).to_have_text(f"{before - 1} open")
    assert_no_full_load(page)


def test_cancel_and_escape_close_without_saving(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    title = _unique_title("Never saved")

    _open_new_task_dialog(page)
    page.get_by_test_id("task-field-title").fill(title)
    page.get_by_test_id("task-cancel").click()
    expect(page.get_by_test_id("task-dialog")).to_be_hidden()

    _open_new_task_dialog(page)
    page.get_by_test_id("task-field-title").fill(title)
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("task-dialog")).to_be_hidden()

    _open_project(page)
    expect(task_row(page, title)).to_have_count(0)


def test_delete_asks_and_removes_without_reload(owner_page: Page) -> None:
    page = owner_page
    _open_project(page)
    title = _unique_title("Delete me")
    before = _create_task(page, title)
    mark_page(page)

    task_row(page, title).get_by_test_id("task-edit").click()
    confirmations: list[str] = []
    page.on("dialog", lambda dialog: confirmations.append(dialog.type))
    page.get_by_test_id("task-delete").click()

    expect(page.get_by_test_id("task-dialog")).to_be_hidden()
    expect(task_row(page, title)).to_have_count(0)
    expect(page.get_by_test_id("open-task-count")).to_have_text(f"{before - 1} open")
    assert confirmations == ["confirm"]
    assert_no_full_load(page)

    _open_project(page)
    expect(task_row(page, title)).to_have_count(0)
