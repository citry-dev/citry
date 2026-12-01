"""Shared fixtures for the acceptance suite.

The suite drives a running app at BASE_URL through a real browser. It knows
only what spec.md promises: URLs, `data-testid` values, visible text and HTTP
responses. Every page is opened the same way (load, then network idle), and
every check is a retrying `expect` assertion, so no build needs its own
waiting rule.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from helpers import log_in
from playwright.sync_api import Browser, BrowserContext, Page

@pytest.fixture(scope="session")
def base_url() -> str:
    # Overrides pytest-base-url's fixture, so pytest-playwright resolves
    # relative URLs such as page.goto("/login/") against the app.
    url = os.environ.get("BASE_URL")
    if not url:
        pytest.exit("Set BASE_URL to the running app, e.g. http://127.0.0.1:8000")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def auth_state(
    browser: Browser, base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> Callable[[str], str]:
    """Log each person in once through the login page and reuse the cookies."""
    paths: dict[str, str] = {}

    def state_for(username: str) -> str:
        if username not in paths:
            context = browser.new_context(base_url=base_url)
            log_in(context.new_page(), username)
            path = tmp_path_factory.mktemp("auth") / f"{username}.json"
            context.storage_state(path=path)
            context.close()
            paths[username] = str(path)
        return paths[username]

    return state_for


def _watch(page: Page) -> list[str]:
    """Collect uncaught script errors and accept confirmation dialogs."""
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("dialog", lambda dialog: dialog.accept())
    return errors


@pytest.fixture
def page(context: BrowserContext) -> Iterator[Page]:
    # Replaces pytest-playwright's page fixture to add the error watch.
    page = context.new_page()
    errors = _watch(page)
    yield page
    assert errors == [], f"uncaught script errors: {errors}"


def _page_for(
    browser: Browser, base_url: str, state: str
) -> Iterator[Page]:
    context = browser.new_context(base_url=base_url, storage_state=Path(state))
    page = context.new_page()
    errors = _watch(page)
    yield page
    context.close()
    assert errors == [], f"uncaught script errors: {errors}"


@pytest.fixture
def owner_page(
    browser: Browser, base_url: str, auth_state: Callable[[str], str]
) -> Iterator[Page]:
    """A page logged in as `owner` (Olivia Owens)."""
    yield from _page_for(browser, base_url, auth_state("owner"))


@pytest.fixture
def viewer_page(
    browser: Browser, base_url: str, auth_state: Callable[[str], str]
) -> Iterator[Page]:
    """A page logged in as `viewer` (Victor Vance)."""
    yield from _page_for(browser, base_url, auth_state("viewer"))
