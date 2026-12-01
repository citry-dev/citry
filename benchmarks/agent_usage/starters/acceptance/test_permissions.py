"""Rule 3: the server refuses a viewer's change even when it is sent by hand.

The test does not know how a build sends its changes. It lets the owner's
browser make a real change, stops that request before it leaves the browser,
and sends the same request again by hand, as the viewer and as the owner. It
judges the refusal by its effect: after the viewer's copy, the page must show
the task as it was. The answer to the viewer's copy must also say no, in one
of the two forms spec.md rule 3 allows (see `_is_refused`).

The owner replays every captured request, and each one must change the task.
That shows the copies were valid requests, so the viewer's refusal comes from
the role check and not from a broken copy.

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


def _ok_flags(body: object) -> list[bool]:
    """Every `"ok"` flag in a decoded JSON body, at any depth."""
    if isinstance(body, dict):
        own = [body["ok"]] if isinstance(body.get("ok"), bool) else []
        return own + [flag for value in body.values() for flag in _ok_flags(value)]
    if isinstance(body, list):
        return [flag for item in body for flag in _ok_flags(item)]
    return []


def _is_refused(response: APIResponse) -> bool:
    """Whether the answer says no: an HTTP 4xx, or JSON whose "ok" flags are all false.

    Builds report a refusal in different places. The Django starter answers
    403. The Citry starter sends every event call through one shared route,
    which answers 200 and puts each call's result, such as `{"ok": false}`,
    in the body. The effect check proves the refusal; this only makes sure
    the answer says no, so it reads every `"ok"` flag rather than one
    framework's format. One `"ok": true` anywhere means some call worked.
    """
    if response.status >= 400:
        # A server error is a crash, not a refusal, and its body is not read.
        return response.status < 500
    try:
        flags = _ok_flags(response.json())
    except ValueError:
        return False
    return bool(flags) and not any(flags)


def _assert_worked(response: APIResponse, whose: str) -> None:
    """Fail unless the owner's copy of a request got a success answer."""
    said = f"{whose} answered {response.status}: {response.text()[:200]}"
    assert response.ok, said
    assert not _is_refused(response), said


def _capture_save(page: Page, old_title: str, new_title: str) -> Request:
    """Rename the task `old_title` in the dialog and catch the save request unsent."""
    task_row(page, old_title).get_by_test_id("task-edit").click()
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
        open_page(owner_page, PROJECT)

        # Replay the owner's first save as the owner before the viewer tries
        # anything, so a replay that cannot work fails here with a clear message.
        first, second = "Add dark mode and a light theme", "Add a contrast theme"
        control = _replay(owner_page, _capture_save(owner_page, "Add dark mode", first))
        _assert_worked(control, "owner's first replay")
        open_page(owner_page, PROJECT)
        expect(task_row(owner_page, first)).to_have_count(1)

        # Capture a second rename, from the new title, for the viewer to replay:
        # the owner's copy above already made the first change, so the page
        # could not show whether a viewer's copy of it did anything.
        request = _capture_save(owner_page, first, second)
        # An ended session also gets a refusal, and not from the role check, so
        # the viewer must still be logged in, and not an owner, at this point.
        open_page(viewer_page, PROJECT)
        expect(viewer_page.get_by_test_id("project-title")).to_have_text("Mobile app")
        expect(viewer_page.get_by_test_id("task-edit")).to_have_count(0)
        refused = _replay(viewer_page, request)
        assert _is_refused(refused), (
            f"viewer's replay answered {refused.status}: {refused.text()[:200]}"
        )
        # Django also answers 403 when the CSRF token is wrong; that would
        # mean the replay never reached the role check.
        assert "CSRF verification failed" not in refused.text()
        open_page(owner_page, PROJECT)
        expect(owner_page.get_by_test_id("project-title")).to_have_text("Mobile app")
        expect(task_row(owner_page, first)).to_have_count(1)
        expect(task_row(owner_page, second)).to_have_count(0)

        # The same request as the owner must work, or the refusal above could
        # come from a request that was broken from the start.
        _assert_worked(_replay(owner_page, request), "owner's second replay")
        open_page(owner_page, PROJECT)
        expect(task_row(owner_page, second)).to_have_count(1)
    finally:
        owner.close()
        viewer.close()
