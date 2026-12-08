"""The Citry events: who may call them, and what they change."""

from __future__ import annotations

from typing import Any

import pytest
from citry import Component
from django.contrib.auth.models import User
from django.test import Client
from event_calls import actions_of, call_event

from tracker.components.members_page import MemberSection
from tracker.components.project_page import TaskBoard, TaskEditor
from tracker.models import Membership, Project, Task


@pytest.fixture
def owner_client(client: Client, owner: User) -> Client:
    client.force_login(owner)
    return client


@pytest.fixture
def viewer_client(client: Client, viewer: User) -> Client:
    client.force_login(viewer)
    return client


def _task(project: Project, title: str) -> Task:
    return project.tasks.get(title=title)


def _write_calls(
    project: Project, task_id: int, membership_id: int
) -> list[tuple[type[Component], str, dict[str, Any], dict[str, Any]]]:
    """Every handler that changes data or opens the task form, for one project."""
    task_form = {"project_id": project.pk, "task_id": task_id}
    section = {"project_id": project.pk}
    return [
        (TaskBoard, "new_task", section, {}),
        (TaskBoard, "edit_task", section, {"task_id": task_id}),
        (TaskEditor, "save", task_form, {"title": "Sneaky"}),
        (TaskEditor, "delete", task_form, {}),
        (MemberSection, "add", section, {"user": "1", "role": "owner"}),
        (MemberSection, "remove", section, {"membership_id": membership_id}),
    ]


def _counts() -> tuple[int, int]:
    return Task.objects.count(), Membership.objects.count()


def test_viewer_cannot_write(viewer_client: Client, website: Project) -> None:
    task = _task(website, "Set up redirects")
    membership = website.memberships.get(user__username="bob")
    before = _counts()
    # Real ids and ids that exist nowhere get the same answer, so a viewer
    # cannot probe which ids exist.
    for task_id, membership_id in [(task.pk, membership.pk), (9999, 9999)]:
        for component, handler, state, args in _write_calls(
            website, task_id, membership_id
        ):
            status, result = call_event(
                viewer_client, component, handler, state=state, args=args
            )
            assert status == 403, (component.__name__, handler)
            assert result["error"]["code"] == "forbidden"
    assert _counts() == before


def test_non_member_gets_404(owner_client: Client) -> None:
    budget = Project.objects.get(name="Budget 2027")
    task = budget.tasks.first()
    membership = budget.memberships.first()
    assert task is not None
    assert membership is not None
    for component, handler, state, args in _write_calls(budget, task.pk, membership.pk):
        status, _ = call_event(owner_client, component, handler, state=state, args=args)
        assert status == 404, (component.__name__, handler)


def test_logged_out_call_is_refused(client: Client, website: Project) -> None:
    status, result = call_event(
        client, TaskBoard, "new_task", state={"project_id": website.pk}
    )
    assert status == 403
    assert "session has ended" in result["error"]["message"]


def test_call_without_csrf_token_is_refused(owner: User, website: Project) -> None:
    # The test client skips Django's CSRF check unless asked; the browser
    # sends the token from the csrftoken cookie.
    client = Client(enforce_csrf_checks=True)
    client.force_login(owner)
    before = _counts()
    status, _ = call_event(
        client,
        TaskEditor,
        "save",
        state={"project_id": website.pk},
        args={"title": "No token", "status": "todo", "priority": "2"},
    )
    assert status == 403
    assert _counts() == before


def test_viewer_can_refresh_the_list(viewer_client: Client, website: Project) -> None:
    # Reading is open to every member; only changes need an owner.
    status, result = call_event(
        viewer_client, TaskBoard, "refresh", state={"project_id": website.pk}
    )
    assert status == 200
    assert actions_of(result) == ["render"]


def test_new_task_opens_the_dialog(owner_client: Client, website: Project) -> None:
    _, result = call_event(
        owner_client, TaskBoard, "new_task", state={"project_id": website.pk}
    )
    assert actions_of(result) == ["render", "event"]
    assert result["actions"][1]["eventName"] == "TaskBoard:open-dialog"


def test_edit_task_from_another_project_is_404(
    owner_client: Client, website: Project
) -> None:
    other = Project.objects.get(name="Mobile app").tasks.first()
    assert other is not None
    status, _ = call_event(
        owner_client,
        TaskBoard,
        "edit_task",
        state={"project_id": website.pk},
        args={"task_id": other.pk},
    )
    assert status == 404


def test_invalid_task_returns_field_errors(
    owner_client: Client, website: Project
) -> None:
    before = _counts()
    status, result = call_event(
        owner_client,
        TaskEditor,
        "save",
        state={"project_id": website.pk},
        args={"title": "   ", "status": "todo", "priority": "2"},
    )
    assert status == 422
    assert "title" in result["error"]["fieldErrors"]
    assert _counts() == before


def test_assignee_must_be_a_member(owner_client: Client, website: Project) -> None:
    dan = User.objects.get(username="dan")
    status, result = call_event(
        owner_client,
        TaskEditor,
        "save",
        state={"project_id": website.pk},
        args={"title": "Hire Dan", "status": "todo", "priority": "2",
              "assignee": str(dan.pk)},
    )  # fmt: skip
    assert status == 422
    assert "assignee" in result["error"]["fieldErrors"]


def test_save_new_task(owner_client: Client, website: Project) -> None:
    _, result = call_event(
        owner_client,
        TaskEditor,
        "save",
        state={"project_id": website.pk},
        args={"title": "  New task  ", "status": "todo", "priority": "3"},
    )
    assert actions_of(result) == ["event"]
    assert result["actions"][0]["eventName"] == "TaskEditor:changed"
    assert website.tasks.filter(title="New task", priority=3).exists()


def test_edit_task(owner_client: Client, website: Project) -> None:
    task = _task(website, "Set up redirects")
    call_event(
        owner_client,
        TaskEditor,
        "save",
        state={"project_id": website.pk, "task_id": task.pk},
        args={"title": task.title, "status": "done", "priority": "1"},
    )
    task.refresh_from_db()
    assert task.status == Task.Status.DONE


def test_delete_task(owner_client: Client, website: Project) -> None:
    task = _task(website, "Set up redirects")
    _, result = call_event(
        owner_client,
        TaskEditor,
        "delete",
        state={"project_id": website.pk, "task_id": task.pk},
    )
    assert actions_of(result) == ["event"]
    assert not Task.objects.filter(pk=task.pk).exists()


def test_refresh_draws_the_list_again(owner_client: Client, website: Project) -> None:
    _task(website, "Set up redirects").delete()
    _, result = call_event(
        owner_client, TaskBoard, "refresh", state={"project_id": website.pk}
    )
    assert actions_of(result) == ["render"]
    html = result["actions"][0]["html"]
    assert "Draft homepage copy" in html
    assert "Set up redirects" not in html


def test_add_member(owner_client: Client, research: Project) -> None:
    dan = User.objects.get(username="dan")
    _, result = call_event(
        owner_client,
        MemberSection,
        "add",
        state={"project_id": research.pk},
        args={"user": str(dan.pk), "role": "viewer"},
    )
    assert actions_of(result) == ["render", "event"]
    assert research.memberships.filter(user=dan, role="viewer").exists()


def test_add_existing_member_is_refused(owner_client: Client, website: Project) -> None:
    bob = User.objects.get(username="bob")
    status, result = call_event(
        owner_client,
        MemberSection,
        "add",
        state={"project_id": website.pk},
        args={"user": str(bob.pk), "role": "owner"},
    )
    assert status == 422
    assert "user" in result["error"]["fieldErrors"]


def test_remove_last_owner_is_refused(owner_client: Client, research: Project) -> None:
    membership = research.memberships.get(user__username="owner")
    status, result = call_event(
        owner_client,
        MemberSection,
        "remove",
        state={"project_id": research.pk},
        args={"membership_id": membership.pk},
    )
    assert status == 422
    assert result["error"]["message"] == "A project must keep at least one owner."
    assert research.memberships.filter(pk=membership.pk).exists()


def test_owner_removing_themselves_goes_to_project_list(
    owner_client: Client, website: Project
) -> None:
    membership = website.memberships.get(user__username="owner")
    _, result = call_event(
        owner_client,
        MemberSection,
        "remove",
        state={"project_id": website.pk},
        args={"membership_id": membership.pk},
    )
    assert actions_of(result) == ["redirect"]
    assert result["actions"][0]["url"] == "/"
