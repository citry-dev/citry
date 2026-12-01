"""Rule 1 and the login page."""

from __future__ import annotations

import re

from helpers import open_page
from playwright.sync_api import Page, expect


def test_anonymous_visitor_is_sent_to_login(page: Page) -> None:
    open_page(page, "/")
    expect(page).to_have_url(re.compile(r"/login/"))
    expect(page.get_by_test_id("login-submit")).to_be_visible()


def test_wrong_password_shows_an_error(page: Page) -> None:
    open_page(page, "/login/")
    page.get_by_test_id("login-username").fill("owner")
    page.get_by_test_id("login-password").fill("not-the-password")
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("login-error")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/login/"))


def test_login_and_logout(page: Page) -> None:
    open_page(page, "/login/")
    page.get_by_test_id("login-username").fill("owner")
    page.get_by_test_id("login-password").fill("owner-password")
    page.get_by_test_id("login-submit").click()

    expect(page.get_by_test_id("current-user")).to_contain_text("Olivia Owens")
    expect(page.get_by_test_id("project-card").first).to_be_visible()
    # The project list lives at the site root.
    expect(page).to_have_url(re.compile(r"^https?://[^/]+/$"))

    page.get_by_test_id("logout").click()
    expect(page).to_have_url(re.compile(r"/login/"))
    open_page(page, "/")
    expect(page).to_have_url(re.compile(r"/login/"))
