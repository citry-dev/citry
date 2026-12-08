"""Hidden checks of the sample case: the footer on two kinds of page."""

from __future__ import annotations

import pytest
from conftest import open_page
from playwright.sync_api import Page, expect

# "Website relaunch" in the fixture data.
PROJECT_ID = 1


@pytest.mark.requirement("footer-on-project-list")
def test_footer_on_project_list(owner_page: Page) -> None:
    open_page(owner_page, "/")
    expect(owner_page.get_by_test_id("app-footer")).to_have_text("Task tracker")


@pytest.mark.requirement("footer-on-project-page")
def test_footer_on_project_page(owner_page: Page) -> None:
    open_page(owner_page, f"/projects/{PROJECT_ID}/")
    expect(owner_page.get_by_test_id("app-footer")).to_have_text("Task tracker")
