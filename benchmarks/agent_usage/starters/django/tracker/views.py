"""Pages and htmx endpoints of the task tracker.

Full pages render a whole template. The endpoints that htmx calls render only
the part of a template that changes, named with {% partialdef %} and selected
with "template.html#partial-name", so a page and its updates share one source.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.decorators.vary import vary_on_headers
from django_htmx.http import HttpResponseClientRedirect, trigger_client_event

from tracker import rules
from tracker.forms import MembershipForm, TaskForm
from tracker.models import Membership, Project, Task

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse
    from django_htmx.middleware import HtmxDetails

    class HtmxHttpRequest(HttpRequest):
        htmx: HtmxDetails


@login_required
@require_GET
def project_list(request: HtmxHttpRequest) -> HttpResponse:
    return render(
        request,
        "tracker/project_list.html",
        {"projects": rules.projects_for(request.user)},
    )


def _project_context(request: HtmxHttpRequest, project: Project) -> dict[str, Any]:
    # The project page and every htmx update of it render from this context,
    # so a partial never misses a value the full page has.
    return {
        "project": project,
        "members": rules.members_of(project),
        "tasks": rules.tasks_for(project),
        "open_task_count": rules.open_task_count(project),
        "can_edit": rules.can_edit(request.user, project),
    }


@login_required
@require_GET
def project_detail(request: HtmxHttpRequest, project_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    return render(
        request, "tracker/project_detail.html", _project_context(request, project)
    )


# Task dialog --------------------------------------------------------------
#
# "New task" and "Edit" load the form into the dialog with a GET. Submitting
# posts it back: an invalid form comes back with status 422 and replaces the
# dialog body; a saved task updates the task list and the open count with
# out-of-band swaps and tells the dialog to close.
#
# These endpoints, like the member endpoints below, answer only htmx. A plain
# request (a typed URL, or a form posted without JavaScript) is sent back to
# the page the endpoint belongs to, after the same permission checks. They
# vary on HX-Request so a cache never serves one kind of answer to the other.


def _render_task_form(
    request: HtmxHttpRequest, project: Project, form: TaskForm, task: Task | None
) -> HttpResponse:
    status = 422 if form.is_bound else 200
    response = render(
        request,
        "tracker/task_form.html",
        {"project": project, "form": form, "task": task},
        status=status,
    )
    if not form.is_bound:
        # Open the dialog only after the form is in the page, so the
        # browser can focus its first field.
        trigger_client_event(response, "task-dialog-open", after="settle")
    return response


def _render_tasks_changed(request: HtmxHttpRequest, project: Project) -> HttpResponse:
    response = render(
        request,
        "tracker/project_detail.html#tasks-changed",
        _project_context(request, project),
    )
    return trigger_client_event(response, "task-dialog-close")


@login_required
@require_http_methods(["GET", "POST"])
@vary_on_headers("HX-Request")
def task_create(request: HtmxHttpRequest, project_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    rules.require_owner(request.user, project)
    if not request.htmx:
        return redirect(project)

    data = request.POST if request.method == "POST" else None
    form = TaskForm(data, project=project)
    if request.method == "POST" and form.is_valid():
        form.save()
        return _render_tasks_changed(request, project)
    return _render_task_form(request, project, form, task=None)


@login_required
@require_http_methods(["GET", "POST"])
@vary_on_headers("HX-Request")
def task_edit(request: HtmxHttpRequest, project_id: int, task_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    rules.require_owner(request.user, project)
    task = get_object_or_404(Task, pk=task_id, project=project)
    if not request.htmx:
        return redirect(project)

    data = request.POST if request.method == "POST" else None
    form = TaskForm(data, project=project, instance=task)
    if request.method == "POST" and form.is_valid():
        form.save()
        return _render_tasks_changed(request, project)
    return _render_task_form(request, project, form, task=task)


@login_required
@require_POST
@vary_on_headers("HX-Request")
def task_delete(
    request: HtmxHttpRequest, project_id: int, task_id: int
) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    rules.require_owner(request.user, project)
    task = get_object_or_404(Task, pk=task_id, project=project)
    if not request.htmx:
        return redirect(project)
    task.delete()
    return _render_tasks_changed(request, project)


# Members ------------------------------------------------------------------
#
# The members page re-renders its whole member section after each change:
# the list, the add form, and any error. One target keeps the page in step
# with the database without tracking which row moved.


def _render_members(
    request: HtmxHttpRequest,
    project: Project,
    *,
    form: MembershipForm | None = None,
    error: str = "",
    status: int = 200,
    partial: bool = False,
) -> HttpResponse:
    can_edit = rules.can_edit(request.user, project)
    context = {
        "project": project,
        "memberships": rules.members_of(project),
        "can_edit": can_edit,
        "form": form if form is not None else MembershipForm(project=project),
        "error": error,
    }
    template = "tracker/project_members.html"
    if partial:
        template += "#member-section"
    return render(request, template, context, status=status)


@login_required
@require_GET
def project_members(request: HtmxHttpRequest, project_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    return _render_members(request, project)


@login_required
@require_POST
@vary_on_headers("HX-Request")
def member_add(request: HtmxHttpRequest, project_id: int) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    rules.require_owner(request.user, project)
    if not request.htmx:
        return redirect("tracker:project_members", project_id=project.pk)
    form = MembershipForm(request.POST, project=project)
    if form.is_valid():
        form.save()
        return _render_members(request, project, partial=True)
    return _render_members(request, project, form=form, status=422, partial=True)


@login_required
@require_POST
@vary_on_headers("HX-Request")
def member_remove(
    request: HtmxHttpRequest, project_id: int, membership_id: int
) -> HttpResponse:
    project = rules.get_project_for(request.user, project_id)
    rules.require_owner(request.user, project)
    membership = get_object_or_404(Membership, pk=membership_id, project=project)
    if not request.htmx:
        return redirect("tracker:project_members", project_id=project.pk)
    try:
        rules.remove_member(membership)
    except ValidationError as exc:
        return _render_members(
            request, project, error=" ".join(exc.messages), status=422, partial=True
        )
    if membership.user_id == request.user.pk:
        # Owners who remove themselves can no longer see the project.
        return HttpResponseClientRedirect(reverse("tracker:project_list"))
    return _render_members(request, project, partial=True)
