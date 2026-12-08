"""The pages of the task tracker.

Each view checks who may see the page, then renders one page component.
Changes do not go through these views: they are Citry events on the
components (see tracker/components/), which check permissions themselves.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import get_token
from django.views.decorators.http import require_GET

from tracker import rules
from tracker.components.login_page import LoginPage
from tracker.components.members_page import MembersPage
from tracker.components.project_list_page import ProjectListPage
from tracker.components.project_page import ProjectPage


def _user(request: HttpRequest) -> User:
    # login_required has already sent anonymous visitors to the login page.
    assert isinstance(request.user, User)
    return request.user


def _page_inputs(request: HttpRequest) -> dict[str, Any]:
    # Every page shows the logged-in person in the top bar, and the log out
    # form needs the CSRF token. get_token() also sets the csrftoken cookie,
    # which Citry's browser code sends with each event call.
    return {"user": _user(request), "csrf_token": get_token(request)}


class LoginView(auth_views.LoginView):
    """Django's login view, drawn with the LoginPage component."""

    redirect_authenticated_user = True

    def render_to_response(
        self, context: dict[str, Any], **response_kwargs: Any
    ) -> HttpResponse:
        form = context["form"]
        page = LoginPage(
            csrf_token=get_token(self.request),
            next_url=context.get("next", ""),
            username=form["username"].value() or "",
            failed=bool(form.non_field_errors()),
        )
        return HttpResponse(str(page))


@login_required
@require_GET
def project_list(request: HttpRequest) -> HttpResponse:
    projects = list(rules.projects_for(request.user))
    return HttpResponse(
        str(ProjectListPage(projects=projects, **_page_inputs(request)))
    )


@login_required
@require_GET
def project_detail(request: HttpRequest, project_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    page = ProjectPage(
        project=project,
        can_edit=rules.can_edit(request.user, project),
        **_page_inputs(request),
    )
    return HttpResponse(str(page))


@login_required
@require_GET
def project_members(request: HttpRequest, project_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    page = MembersPage(
        project=project,
        can_edit=rules.can_edit(request.user, project),
        **_page_inputs(request),
    )
    return HttpResponse(str(page))
