from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from django.conf import settings
from django.shortcuts import resolve_url
from django_htmx.http import HttpResponseClientRedirect

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse


class HtmxLoginRedirectMiddleware:
    """Send the whole page to the login page when an htmx request needs a login.

    Without this, a request made after the session expired follows the
    redirect inside htmx, and the login page lands in whatever element the
    request targets (for example the hidden task dialog).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        self.login_path = resolve_url(settings.LOGIN_URL)

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if (
            getattr(request, "htmx", False)
            and response.status_code == 302
            and response["Location"].startswith(self.login_path)
        ):
            return HttpResponseClientRedirect(response["Location"])
        return response
