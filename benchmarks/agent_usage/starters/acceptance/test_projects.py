"""The project list, and who can see which project (rule 2)."""

from __future__ import annotations

import pytest
from helpers import BUDGET, WEBSITE, expect_chips, open_page
from playwright.sync_api import Page, expect


def test_owner_sees_their_projects_with_counts_roles_and_members(
    owner_page: Page,
) -> None:
    open_page(owner_page, "/")
    cards = owner_page.get_by_test_id("project-card")
    expect(cards.get_by_test_id("project-name")).to_have_text(
        ["Hiring plan", "Mobile app", "Research notes", "Website relaunch"]
    )
    expect(cards.get_by_test_id("role-badge")).to_have_text(
        ["Viewer", "Owner", "Owner", "Owner"]
    )

    website = cards.filter(has_text="Website relaunch")
    expect(website.get_by_test_id("project-open-count")).to_have_text("4 open")
    # Owners first, then by username: brown, owner, bob, viewer. Sorting by
    # first name or by last name gives a different order.
    expect_chips(website, ["Paula Brown", "Olivia Owens", "Bob Young", "Victor Vance"])
    research = cards.filter(has_text="Research notes")
    expect(research.get_by_test_id("project-open-count")).to_have_text("0 open")


def test_viewer_sees_only_their_projects(viewer_page: Page) -> None:
    open_page(viewer_page, "/")
    cards = viewer_page.get_by_test_id("project-card")
    expect(cards.get_by_test_id("project-name")).to_have_text(
        ["Hiring plan", "Mobile app", "Research notes", "Website relaunch"]
    )
    expect(cards.get_by_test_id("role-badge")).to_have_text(["Viewer"] * 4)


def test_project_name_links_to_the_project_page(owner_page: Page) -> None:
    open_page(owner_page, "/")
    owner_page.get_by_test_id("project-name").get_by_text("Website relaunch").click()
    expect(owner_page.get_by_test_id("project-title")).to_have_text("Website relaunch")
    assert owner_page.url.rstrip("/").endswith(f"/projects/{WEBSITE}")


@pytest.mark.parametrize(
    "path", [f"/projects/{BUDGET}/", f"/projects/{BUDGET}/members/", "/projects/999/"]
)
def test_other_projects_answer_404(owner_page: Page, path: str) -> None:
    response = owner_page.request.get(path)
    assert response.status == 404


def test_project_pages_need_login(page: Page) -> None:
    open_page(page, f"/projects/{WEBSITE}/")
    expect(page.get_by_test_id("login-submit")).to_be_visible()
