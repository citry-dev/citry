"""The domain rules from spec.md ("Rules"), checked on the models directly.

These tests use only tracker.models and tracker.rules, so they apply to every
starter, however it renders its pages.
"""

from __future__ import annotations

import datetime

import pytest
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404

from tracker import rules
from tracker.models import Membership, Project, Role, Task


def test_projects_for_lists_only_memberships_with_open_counts(owner: User) -> None:
    projects = {p.name: p.open_task_count for p in rules.projects_for(owner)}  # type: ignore[attr-defined]
    assert projects == {
        "Hiring plan": 2,
        "Mobile app": 3,
        "Research notes": 0,
        "Website relaunch": 4,
    }


def test_non_member_gets_404(owner: User) -> None:
    budget = Project.objects.get(name="Budget 2027")
    with pytest.raises(Http404):
        rules.get_project_for(owner, budget.pk)


def test_role_belongs_to_the_membership(owner: User, website: Project) -> None:
    hiring = Project.objects.get(name="Hiring plan")
    assert rules.role_in(owner, website) == Role.OWNER
    assert rules.role_in(owner, hiring) == Role.VIEWER
    assert rules.can_edit(owner, website)
    assert not rules.can_edit(owner, hiring)


def test_require_owner_refuses_viewers(viewer: User, website: Project) -> None:
    with pytest.raises(PermissionDenied):
        rules.require_owner(viewer, website)


def test_members_are_ordered_owners_first(website: Project) -> None:
    usernames = [m.user.username for m in rules.members_of(website)]
    assert usernames == ["brown", "owner", "bob", "viewer"]


def test_task_order(website: Project) -> None:
    titles = [t.title for t in rules.tasks_for(website)]
    assert titles == [
        "Draft homepage copy",
        "Write the launch announcement",
        "Choose a font pairing",
        "Set up redirects",
        "Audit image sizes",
        "Collect stakeholder feedback",
    ]


def test_overdue_only_for_open_tasks(website: Project) -> None:
    tasks = {t.title: t for t in website.tasks.all()}
    assert tasks["Choose a font pairing"].is_overdue()
    assert not tasks["Audit image sizes"].is_overdue()
    assert not tasks["Draft homepage copy"].is_overdue()


@pytest.mark.parametrize("title", ["", "ab", "x" * 121])
def test_title_length(website: Project, title: str) -> None:
    task = Task(project=website, title=title)
    with pytest.raises(ValidationError) as excinfo:
        task.full_clean()
    assert "title" in excinfo.value.message_dict


def test_assignee_must_be_a_member(website: Project) -> None:
    carmen = User.objects.get(username="carmen")
    task = Task(project=website, title="Valid title", assignee=carmen)
    with pytest.raises(ValidationError) as excinfo:
        task.full_clean()
    assert excinfo.value.message_dict == {
        "assignee": ["The assignee must be a member of this project."]
    }


def test_new_due_date_cannot_be_in_the_past(website: Project) -> None:
    task = Task(
        project=website, title="Valid title", due_date=datetime.date(2001, 1, 1)
    )
    with pytest.raises(ValidationError) as excinfo:
        task.full_clean()
    assert excinfo.value.message_dict == {
        "due_date": ["The due date cannot be in the past."]
    }


def test_unchanged_past_due_date_is_allowed(website: Project) -> None:
    task = website.tasks.get(title="Choose a font pairing")
    task.priority = Task.Priority.HIGH
    task.full_clean()

    task.due_date = datetime.date(2020, 5, 2)
    with pytest.raises(ValidationError):
        task.full_clean()


def test_last_owner_cannot_be_removed(research: Project) -> None:
    only_owner = research.memberships.get(role=Role.OWNER)
    with pytest.raises(ValidationError, match="at least one owner"):
        rules.remove_member(only_owner)
    assert research.memberships.filter(pk=only_owner.pk).exists()


def test_removing_a_member_unassigns_their_tasks_in_that_project(
    website: Project,
) -> None:
    # Paula is a second owner of Website relaunch, so she may be removed. She
    # also has a task in Budget 2027, which must keep its assignee.
    paula = Membership.objects.get(project=website, user__username="brown")
    rules.remove_member(paula)
    assert not website.tasks.filter(assignee__username="brown").exists()
    assert website.tasks.filter(title="Draft homepage copy", assignee=None).exists()
    assert Task.objects.filter(
        project__name="Budget 2027", assignee__username="brown"
    ).exists()


def test_users_not_in_project(research: Project) -> None:
    usernames = [u.username for u in rules.users_not_in(research)]
    assert usernames == ["bob", "brown", "carmen", "dan"]
