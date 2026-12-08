"""The members page: listing, adding, removing, and rules 7 and 8.

These tests change "Research notes", whose only owner is Olivia, and add and
remove Dan Evans in "Mobile app". Each leaves the members as it found them.
"""

from __future__ import annotations

import uuid

from helpers import (
    MOBILE,
    RESEARCH,
    WEBSITE,
    assert_no_full_load,
    mark_page,
    member_row,
    open_page,
    task_row,
)
from playwright.sync_api import Page, expect


def test_members_are_listed_owners_first(viewer_page: Page) -> None:
    open_page(viewer_page, f"/projects/{WEBSITE}/members/")
    rows = viewer_page.get_by_test_id("member-row")
    expect(rows.get_by_test_id("member-chip")).to_contain_text(
        ["Paula Brown", "Olivia Owens", "Bob Young", "Victor Vance"]
    )
    expect(rows.get_by_test_id("role-badge")).to_have_text(
        ["Owner", "Owner", "Viewer", "Viewer"]
    )


def test_viewer_sees_no_member_controls(viewer_page: Page) -> None:
    open_page(viewer_page, f"/projects/{WEBSITE}/members/")
    expect(viewer_page.get_by_test_id("member-row")).to_have_count(4)
    expect(viewer_page.get_by_test_id("member-form")).to_have_count(0)
    expect(viewer_page.get_by_test_id("member-remove")).to_have_count(0)


def test_members_page_links_back(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{WEBSITE}/")
    owner_page.get_by_test_id("project-members-link").click()
    expect(owner_page.get_by_test_id("member-row")).to_have_count(4)
    owner_page.get_by_test_id("members-back").click()
    expect(owner_page.get_by_test_id("project-title")).to_have_text("Website relaunch")


def test_add_and_remove_a_member_without_reload(owner_page: Page) -> None:
    page = owner_page
    open_page(page, f"/projects/{RESEARCH}/members/")
    mark_page(page)
    person = page.get_by_test_id("member-field-user")
    expect(person.locator("option", has_text="Dan Evans")).to_have_count(1)

    person.select_option(label="Dan Evans")
    page.get_by_test_id("member-field-role").select_option(label="Viewer")
    page.get_by_test_id("member-add").click()

    dan = member_row(page, "Dan Evans")
    expect(dan.get_by_test_id("role-badge")).to_have_text("Viewer")
    # Dan is a member now, so the form no longer offers him.
    expect(
        page.get_by_test_id("member-field-user").locator("option", has_text="Dan Evans")
    ).to_have_count(0)
    assert_no_full_load(page)

    confirmations: list[str] = []
    page.on("dialog", lambda dialog: confirmations.append(dialog.type))
    dan.get_by_test_id("member-remove").click()
    expect(member_row(page, "Dan Evans")).to_have_count(0)
    assert confirmations == ["confirm"]
    assert_no_full_load(page)

    open_page(page, f"/projects/{RESEARCH}/members/")
    expect(member_row(page, "Olivia Owens")).to_have_count(1)
    expect(member_row(page, "Dan Evans")).to_have_count(0)


def test_removed_member_tasks_become_unassigned(owner_page: Page) -> None:
    # Rule 8. Dan joins "Mobile app", gets a task, and is removed again.
    page = owner_page
    title = f"Dan's task {uuid.uuid4().hex[:8]}"
    open_page(page, f"/projects/{MOBILE}/members/")
    page.get_by_test_id("member-field-user").select_option(label="Dan Evans")
    page.get_by_test_id("member-field-role").select_option(label="Viewer")
    page.get_by_test_id("member-add").click()
    expect(member_row(page, "Dan Evans")).to_have_count(1)

    open_page(page, f"/projects/{MOBILE}/")
    page.get_by_test_id("task-new").click()
    page.get_by_test_id("task-field-title").fill(title)
    page.get_by_test_id("task-field-assignee").select_option(label="Dan Evans")
    page.get_by_test_id("task-save").click()
    expect(task_row(page, title).get_by_test_id("member-chip")).to_contain_text(
        "Dan Evans"
    )

    open_page(page, f"/projects/{MOBILE}/members/")
    member_row(page, "Dan Evans").get_by_test_id("member-remove").click()
    expect(member_row(page, "Dan Evans")).to_have_count(0)

    open_page(page, f"/projects/{MOBILE}/")
    row = task_row(page, title)
    expect(row.get_by_test_id("task-unassigned")).to_have_text("Unassigned")
    expect(row.get_by_test_id("member-chip")).to_have_count(0)


def test_last_owner_cannot_be_removed(owner_page: Page) -> None:
    page = owner_page
    open_page(page, f"/projects/{RESEARCH}/members/")
    olivia = member_row(page, "Olivia Owens")
    olivia.get_by_test_id("member-remove").click()

    expect(page.get_by_test_id("member-error-form")).to_have_text(
        "A project must keep at least one owner."
    )
    expect(member_row(page, "Olivia Owens")).to_have_count(1)
    open_page(page, f"/projects/{RESEARCH}/members/")
    expect(member_row(page, "Olivia Owens")).to_have_count(1)
