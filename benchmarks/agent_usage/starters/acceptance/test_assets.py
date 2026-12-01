"""Every page loads all of its files: no failed request, no error status."""

from __future__ import annotations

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
