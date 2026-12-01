"""Every page loads all of its files, and a newly added static file is served."""

from __future__ import annotations

import os

import pytest
from helpers import WEBSITE, open_page
from playwright.sync_api import Page, Response


@pytest.mark.parametrize(
    "path", ["/", f"/projects/{WEBSITE}/", f"/projects/{WEBSITE}/members/"]
)
def test_page_files_load(owner_page: Page, path: str) -> None:
    failures: list[str] = []

    def check(response: Response) -> None:
        if response.status >= 400:
            failures.append(f"{response.status} {response.url}")

    owner_page.on("response", check)
    owner_page.on("requestfailed", lambda request: failures.append(request.url))
    open_page(owner_page, path)
    assert failures == []


def test_login_page_files_load(page: Page) -> None:
    failures: list[str] = []

    def check(response: Response) -> None:
        if response.status >= 400:
            failures.append(f"{response.status} {response.url}")

    page.on("response", check)
    page.on("requestfailed", lambda request: failures.append(request.url))
    open_page(page, "/login/")
    assert failures == []


# The text the runner writes into the probe file (see README.md).
PROBE_TEXT = "acceptance static probe"


def test_new_static_file_is_served(page: Page) -> None:
    # A starter must serve a file added to its static/ folder without any
    # other step, so an agent's new script or stylesheet reaches the page.
    # The runner adds the file before it starts the app and names it here.
    name = os.environ.get("STATIC_PROBE")
    if not name:
        pytest.fail("set STATIC_PROBE to a file the runner added to static/")
    response = page.request.get(f"/static/{name}")
    assert response.status == 200
    assert PROBE_TEXT in response.text()
