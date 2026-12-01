"""The project page as a reader sees it: rows, order, badges and details.

These tests only read "Website relaunch", which no other test changes.
"""

from __future__ import annotations

from helpers import HIRING, RESEARCH, WEBSITE, chip_names, open_page, task_row
from playwright.sync_api import Page, expect


def test_header_and_member_strip(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{WEBSITE}/")
    expect(owner_page.get_by_test_id("project-title")).to_have_text("Website relaunch")
    expect(owner_page.get_by_test_id("open-task-count")).to_have_text("4 open")
    assert chip_names(owner_page.get_by_test_id("project-members")) == [
        "Alice Brown",
        "Olivia Owens",
        "Bob Chen",
        "Victor Vance",
    ]


def test_task_order(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{WEBSITE}/")
    # Open before done; then priority high to low; then earliest due date,
    # undated last; then oldest first.
    expect(owner_page.get_by_test_id("task-title")).to_have_text(
        [
            "Draft homepage copy",
            "Write the launch announcement",
            "Choose a font pairing",
            "Set up redirects",
            "Audit image sizes",
            "Collect stakeholder feedback",
        ]
    )


def test_row_contents(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{WEBSITE}/")

    overdue = task_row(owner_page, "Choose a font pairing")
    expect(overdue.get_by_test_id("task-status")).to_have_text("To do")
    expect(overdue.get_by_test_id("task-priority")).to_have_text("Medium")
    expect(overdue.get_by_test_id("member-chip")).to_contain_text("Bob Chen")
    expect(overdue.get_by_test_id("task-due")).to_have_text("2020-05-01")
    expect(overdue.get_by_test_id("task-overdue")).to_have_text("Overdue")

    # Done tasks are never overdue, even with a past due date.
    done = task_row(owner_page, "Audit image sizes")
    expect(done.get_by_test_id("task-status")).to_have_text("Done")
    expect(done.get_by_test_id("task-due")).to_have_text("2020-02-01")
    expect(done.get_by_test_id("task-overdue")).to_have_count(0)

    unassigned = task_row(owner_page, "Set up redirects")
    expect(unassigned.get_by_test_id("task-unassigned")).to_have_text("Unassigned")
    expect(unassigned.get_by_test_id("member-chip")).to_have_count(0)
    expect(unassigned.get_by_test_id("task-due")).to_have_count(0)

    future = task_row(owner_page, "Draft homepage copy")
    expect(future.get_by_test_id("task-status")).to_have_text("In progress")
    expect(future.get_by_test_id("task-priority")).to_have_text("High")
    expect(future.get_by_test_id("task-overdue")).to_have_count(0)


def test_details_toggle_without_a_request(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{WEBSITE}/")
    requests: list[str] = []
    owner_page.on("request", lambda request: requests.append(request.url))

    row = task_row(owner_page, "Set up redirects")
    details = row.get_by_test_id("task-details")
    expect(details).to_be_hidden()
    row.get_by_test_id("task-toggle").click()
    expect(details).to_be_visible()
    expect(details).to_contain_text("Map every old URL to its new page.")
    row.get_by_test_id("task-toggle").click()
    expect(details).to_be_hidden()

    other = task_row(owner_page, "Choose a font pairing")
    other.get_by_test_id("task-toggle").click()
    expect(other.get_by_test_id("task-details")).to_contain_text("No description.")
    assert requests == []


def test_empty_project(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{RESEARCH}/")
    expect(owner_page.get_by_test_id("task-list-empty")).to_have_text("No tasks yet.")
    expect(owner_page.get_by_test_id("open-task-count")).to_have_text("0 open")
    expect(owner_page.get_by_test_id("task-row")).to_have_count(0)


def test_owner_sees_controls(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{WEBSITE}/")
    expect(owner_page.get_by_test_id("task-new")).to_be_visible()
    expect(owner_page.get_by_test_id("task-edit")).to_have_count(6)


def test_viewer_sees_no_controls(viewer_page: Page) -> None:
    open_page(viewer_page, f"/projects/{WEBSITE}/")
    expect(viewer_page.get_by_test_id("task-row")).to_have_count(6)
    expect(viewer_page.get_by_test_id("task-new")).to_have_count(0)
    expect(viewer_page.get_by_test_id("task-edit")).to_have_count(0)


def test_role_is_per_project(owner_page: Page) -> None:
    # Olivia owns other projects but only views "Hiring plan".
    open_page(owner_page, f"/projects/{HIRING}/")
    expect(owner_page.get_by_test_id("task-row")).to_have_count(3)
    expect(owner_page.get_by_test_id("task-new")).to_have_count(0)
    expect(owner_page.get_by_test_id("task-edit")).to_have_count(0)
