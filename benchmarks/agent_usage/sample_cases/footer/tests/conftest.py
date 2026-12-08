"""
Fixtures for the sample case's hidden checks.

The grader's plugin accepts dialogs and records uncaught browser errors, so
these fixtures only log in and open pages.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import Browser, Page, expect

if TYPE_CHECKING:
    from collections.abc import Iterator

PASSWORDS = {"owner": "owner-password", "viewer": "viewer-password"}


@pytest.fixture(scope="session")
def base_url() -> str:
    # Overrides pytest-base-url's fixture, so page.goto("/") reaches the app.
    return os.environ["BASE_URL"].rstrip("/")


def open_page(page: Page, path: str) -> None:
    """Load a page and wait until the network is quiet, as every check does."""
    page.goto(path, wait_until="load")
    page.wait_for_load_state("networkidle")


@pytest.fixture
def owner_page(browser: Browser, base_url: str) -> Iterator[Page]:
    """A page logged in as the fixture data's owner."""
    context = browser.new_context(base_url=base_url)
    page = context.new_page()
    open_page(page, "/login/")
    page.get_by_test_id("login-username").fill("owner")
    page.get_by_test_id("login-password").fill(PASSWORDS["owner"])
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("current-user")).to_be_visible()
    yield page
    context.close()
