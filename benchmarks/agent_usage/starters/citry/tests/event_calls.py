"""Call a component's Citry event over HTTP from a test.

The browser sends each call with the component's State token, which Citry
signs when it renders the component. A test builds that token itself from the
State values it wants (with `mint_state_token`, which Citry's docs do not
cover), so it can call a handler without rendering a page.

The call goes to the handler's own URL, which puts the error's status (403,
404, 422) on the HTTP response. The browser sends its calls to one shared
URL, `/citry/ext/events/call`, which answers 200 and puts the status in the
result.
"""

from __future__ import annotations

import json
from typing import Any

from citry import Component
from citry.contrib.django import secret
from citry.ext.events import X_CITRY_EVENTS_HEADER, get_event_url
from citry.ext.events.tokens import mint_state_token
from django.test import Client
from django.urls import get_resolver


def call_event(
    client: Client,
    component: type[Component],
    handler: str,
    *,
    state: dict[str, Any],
    args: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Call `handler` on `component`; return the HTTP status and the result.

    The result is {"ok": True, "actions": [...]} or
    {"ok": False, "error": {"status", "code", "message", "fieldErrors"}}.
    It is empty when Django refused the request before Citry saw it, as its
    CSRF check does.
    """
    # Django loads the URL patterns, which mount Citry's routes, on the first
    # request; get_event_url() needs them mounted before that.
    get_resolver().url_patterns  # noqa: B018
    state_class: Any = component.State
    token = mint_state_token(
        state_class(**state),
        class_id=component.class_id,
        secret=secret(),
        max_age=None,
        max_bytes=None,
    )
    envelope = {
        "protocol": "citry-events/1",
        "requestId": "test",
        "calls": [
            {
                "componentClassId": component.class_id,
                "handlerName": handler,
                # The page's id for the component; a handler that returns a
                # component renders it in this one's place.
                "callerRenderId": "ctest",
                "args": args or {},
                "stateToken": token,
                "sendSequence": 1,
            }
        ],
    }
    response = client.post(
        get_event_url(component, handler),
        data=json.dumps(envelope),
        content_type="application/citry-events+json",
        headers={X_CITRY_EVENTS_HEADER: "1"},
    )
    if "json" not in response["Content-Type"]:
        return response.status_code, {}
    return response.status_code, response.json()["results"][0]


def actions_of(result: dict[str, Any]) -> list[str]:
    """The kinds of action a successful call returned, such as "render"."""
    assert result["ok"], result
    return [action["action"] for action in result["actions"]]
