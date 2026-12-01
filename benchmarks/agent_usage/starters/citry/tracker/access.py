"""Who is calling a Citry event, and whether they may change the project.

Every component whose events change a project uses these two functions as
its `_context` and `_guard` hooks, which Citry runs before each handler
(EventsBase is `citry.Events`, imported under another name because a
component's `citry` attribute hides the `citry` module inside its body):

    class Events(EventsBase[State]):
        def _context(self) -> ProjectAccess:
            return project_access(self.request, self.state.project_id)

        def _guard(self) -> EventError | None:
            return owners_only(self.context)

A handler that declares a `context` parameter then gets the ProjectAccess.
"""

from __future__ import annotations

from dataclasses import dataclass

from citry import RouteRequest
from citry.ext.events import EventError
from django.contrib.auth.models import User
from django.http import Http404

from tracker import rules
from tracker.models import Project


@dataclass(frozen=True)
class ProjectAccess:
    user: User
    project: Project
    can_edit: bool


def project_access(request: RouteRequest, project_id: int) -> ProjectAccess:
    """Load the project for the person making the call.

    Raises EventError: 403 when the session has ended, and 404 when the
    person is not a member, so a non-member cannot tell whether the project
    exists (spec rule 2).
    """
    # On Django, request.native is the HttpRequest, so the logged-in user
    # comes from Django's session as on any other view.
    user = request.native.user
    if not isinstance(user, User) or not user.is_authenticated:
        raise EventError(
            "Your session has ended. Reload the page to log in again.", status=403
        )
    try:
        project = rules.get_project_for(user, project_id)
    except Http404:
        raise EventError("No such project.", status=404) from None
    return ProjectAccess(
        user=user, project=project, can_edit=rules.can_edit(user, project)
    )


def owners_only(access: ProjectAccess) -> EventError | None:
    """Refuse a change from anyone who is not an owner of the project (rule 3).

    A guard refuses a call when it returns an EventError. The guard runs
    before Citry reads the call's data, so a viewer gets 403 whether or not
    the task or member the call names exists.
    """
    if access.can_edit:
        return None
    return EventError("Only project owners can make changes.", status=403)
