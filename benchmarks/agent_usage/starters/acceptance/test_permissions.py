"""Rule 3: the server refuses a viewer's change even when it is sent by hand.

The test does not know how a build sends its changes. It lets the owner's
browser make a real change, stops that request before it leaves the browser,
and sends the same request again, first as the viewer and then as the owner.
The owner's copy must work; that shows the copied request was a valid one,
so the viewer's refusal comes from the role check.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from helpers import MOBILE, open_page, task_row
from playwright.sync_api import Browser, Page, Request, Route, expect

PROJECT = f"/projects/{MOBILE}/"
# Headers the browser sets itself; the replay lets each context add its own.
SKIPPED_HEADERS = {"cookie", "content-length", "host", "connection"}


def _replay(page: Page, request: Request) -> int:
    """Send `request` again from `page`'s session, with that session's CSRF token.

    Both starters are Django projects, so the token travels in the
    X-CSRFToken header or the csrfmiddlewaretoken form field, and the
    csrftoken cookie's value is a valid token for that session.
    """
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    token = cookies.get("csrftoken", "")
    headers = {
        name: (token if name.lower() == "x-csrftoken" else value)
        for name, value in request.all_headers().items()
        if name.lower() not in SKIPPED_HEADERS and not name.startswith(":")
    }
    body = request.post_data_buffer or b""
    body = re.sub(rb"(csrfmiddlewaretoken=)[^&]*", rb"\g<1>" + token.encode(), body)
    response = page.request.fetch(
        request.url, method=request.method, headers=headers, data=body
    )
    return response.status


def _capture_save(page: Page, new_title: str) -> Request:
    """Edit "Add dark mode" in the dialog and catch the save request unsent."""
    page.get_by_test_id("task-row").filter(has_text="Add dark mode").get_by_test_id(
        "task-edit"
    ).click()
    expect(page.get_by_test_id("task-dialog")).to_be_visible()
    page.get_by_test_id("task-field-title").fill(new_title)

    def stop_writes(route: Route) -> None:
        if route.request.method == "GET":
            route.continue_()
        else:
            route.abort()

    page.route("**/*", stop_writes)
    with page.expect_request(lambda r: r.method != "GET") as captured:
        page.get_by_test_id("task-save").click()
    page.unroute("**/*")
    return captured.value


def test_viewer_cannot_replay_an_owner_change(
    browser: Browser, base_url: str, auth_state: Callable[[str], str]
) -> None:
    # Fresh contexts without the error watch: the stopped request may make a
    # build report a network error, which is expected here.
    owner = browser.new_context(base_url=base_url, storage_state=auth_state("owner"))
    viewer = browser.new_context(base_url=base_url, storage_state=auth_state("viewer"))
    owner_page, viewer_page = owner.new_page(), viewer.new_page()
    owner_page.on("dialog", lambda dialog: dialog.accept())
    try:
        open_page(viewer_page, PROJECT)
        open_page(owner_page, PROJECT)
        new_title = "Add dark mode and a light theme"
        request = _capture_save(owner_page, new_title)

        status = _replay(viewer_page, request)
        assert 400 <= status < 500, f"viewer's replay answered {status}"
        open_page(owner_page, PROJECT)
        expect(owner_page.get_by_test_id("project-title")).to_have_text("Mobile app")
        expect(task_row(owner_page, "Add dark mode")).to_have_count(1)
        expect(task_row(owner_page, new_title)).to_have_count(0)

        # The same replay as the owner must work, or the viewer's refusal
        # above could come from a broken copy rather than the role check.
        status = _replay(owner_page, request)
        assert status < 400, f"owner's replay answered {status}; check is void"
        open_page(owner_page, PROJECT)
        expect(task_row(owner_page, new_title)).to_have_count(1)
    finally:
        owner.close()
        viewer.close()
