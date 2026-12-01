"""Rule 3: the server refuses a viewer's change even when it is sent by hand.

The test does not know how a build sends its changes. It lets the owner's
browser make a real change, stops that request before it leaves the browser,
and sends the same request again, first as the viewer and then as the owner.
The owner's copy must work; that shows the copied request was a valid one,
so the viewer's refusal comes from the role check.

The test renames the fixture task "Add dark mode", so a second run needs a
freshly started app.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from helpers import MOBILE, open_page, task_row
from playwright.sync_api import APIResponse, Browser, Page, Request, Route, expect

PROJECT = f"/projects/{MOBILE}/"
# Headers Playwright's request client sets for each request it sends.
SKIPPED_HEADERS = {"cookie", "content-length", "host", "connection"}


def _replay(page: Page, request: Request) -> APIResponse:
    """Send `request` again from `page`'s session, with that session's CSRF token.

    Both starters are Django projects, so the token travels in the
    X-CSRFToken header or in a csrfmiddlewaretoken field of a URL-encoded
    body, and the csrftoken cookie's value is a valid token for that session.
    A multipart body is not rewritten, so the test refuses one.
    """
    content_type = request.all_headers().get("content-type", "")
    assert not content_type.startswith("multipart/"), (
        "the replay cannot put a new CSRF token into a multipart body"
    )
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    token = cookies.get("csrftoken", "")
    assert token, "this session has no csrftoken cookie to send"
    headers = {
        name: (token if name.lower() == "x-csrftoken" else value)
        for name, value in request.all_headers().items()
        if name.lower() not in SKIPPED_HEADERS and not name.startswith(":")
    }
    body = request.post_data_buffer or b""
    body = re.sub(rb"(csrfmiddlewaretoken=)[^&]*", rb"\g<1>" + token.encode(), body)
    return page.request.fetch(
        request.url, method=request.method, headers=headers, data=body
    )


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

        refused = _replay(viewer_page, request)
        assert refused.status == 403, f"viewer's replay answered {refused.status}"
        # Django also answers 403 when the CSRF token is wrong; that would
        # mean the replay never reached the role check.
        assert "CSRF verification failed" not in refused.text()
        open_page(owner_page, PROJECT)
        expect(owner_page.get_by_test_id("project-title")).to_have_text("Mobile app")
        expect(task_row(owner_page, "Add dark mode")).to_have_count(1)
        expect(task_row(owner_page, new_title)).to_have_count(0)

        # The same replay as the owner must work, or the viewer's refusal
        # above could come from a broken copy rather than the role check.
        accepted = _replay(owner_page, request)
        assert accepted.ok, f"owner's replay answered {accepted.status}"
        open_page(owner_page, PROJECT)
        expect(task_row(owner_page, new_title)).to_have_count(1)
    finally:
        owner.close()
        viewer.close()
