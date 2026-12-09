from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import resolve_url
from django_htmx.http import HttpResponseClientRedirect

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse


class HtmxLoginRedirectMiddleware:
    """Send the whole page to the login page when an htmx request needs a login.

    Without this, a request made after the session expired follows the
    redirect inside htmx, and the login page lands in whatever element the
    request targets (for example the hidden task dialog). After logging in,
    the person returns to the page they were on, not to the htmx endpoint,
    which may accept only POST.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        self.login_path = resolve_url(settings.LOGIN_URL)

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        htmx = getattr(request, "htmx", None)
        if (
            htmx
            and response.status_code == 302
            and response["Location"].startswith(self.login_path)
        ):
            login = redirect_to_login(htmx.current_url_abs_path or "/")
            return HttpResponseClientRedirect(login.url)
        return response
