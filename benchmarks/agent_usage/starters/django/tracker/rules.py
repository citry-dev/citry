"""Who may see and change what, and the queries every page shares.

Views call these functions instead of filtering models themselves, so a rule
such as "only members see a project" holds on every page and every write.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import (
    Case,
    Count,
    F,
    IntegerField,
    Prefetch,
    Q,
    QuerySet,
    When,
)
from django.http import Http404

from tracker.models import Membership, Project, Role, Task

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser, AnonymousUser

    type AnyUser = AbstractBaseUser | AnonymousUser


def display_name(user: User) -> str:
    """The name shown for a person: their full name, or their username."""
    return user.get_full_name() or user.get_username()


def initials(user: User) -> str:
    """One or two letters for the person's avatar."""
    parts = display_name(user).split()
    letters = "".join(part[0] for part in parts[:2]) if parts else "?"
    return letters.upper()


def _members_owners_first() -> QuerySet[Membership]:
    # Owners come first, then everyone in username order, so member lists read
    # the same on every page.
    return (
        Membership.objects.select_related("user")
        .annotate(
            role_rank=Case(
                When(role=Role.OWNER, then=0), default=1, output_field=IntegerField()
            )
        )
        .order_by("role_rank", "user__username")
    )


def _open_task_count() -> Count:
    return Count("tasks", filter=~Q(tasks__status=Task.Status.DONE), distinct=True)


def projects_for(user: AnyUser) -> QuerySet[Project]:
    """The projects the user is a member of, with what the project list shows.

    Each project carries `open_task_count` and its memberships (owners first).
    """
    return (
        Project.objects.filter(memberships__user_id=user.pk)
        .annotate(open_task_count=_open_task_count())
        .prefetch_related(Prefetch("memberships", queryset=_members_owners_first()))
        .order_by("name")
    )


def get_project_for(user: AnyUser, project_id: int) -> Project:
    """The project, if the user is a member of it.

    Raises Http404 otherwise, so a non-member cannot tell whether the project
    exists. The project is a plain row: ask members_of() and open_task_count()
    for the values a page shows, so they are read after any change.
    """
    project = Project.objects.filter(
        pk=project_id, memberships__user_id=user.pk
    ).first()
    if project is None:
        raise Http404("No such project.")
    return project


def role_in(user: AnyUser, project: Project) -> Role | None:
    """The user's role in the project, or None when they are not a member."""
    role = (
        Membership.objects.filter(project=project, user_id=user.pk)
        .values_list("role", flat=True)
        .first()
    )
    return Role(role) if role is not None else None


def can_edit(user: AnyUser, project: Project) -> bool:
    """Only owners change a project's tasks and members."""
    return role_in(user, project) == Role.OWNER


def require_owner(user: AnyUser, project: Project) -> None:
    """Refuse a write from anyone who is not an owner of the project.

    Every view that changes data calls this before it reads the request body,
    so hiding a button is never the only protection.
    """
    if not can_edit(user, project):
        raise PermissionDenied("Only project owners can make changes.")


def tasks_for(project: Project) -> QuerySet[Task]:
    """The project's tasks in display order.

    Open tasks come before done ones; then higher priority first; then the
    earliest due date, with undated tasks last; then in the order they were created.
    """
    return (
        project.tasks.select_related("assignee")
        .annotate(
            done_rank=Case(
                When(status=Task.Status.DONE, then=1),
                default=0,
                output_field=IntegerField(),
            )
        )
        .order_by(
            "done_rank",
            "-priority",
            F("due_date").asc(nulls_last=True),
            "pk",
        )
    )


def open_task_count(project: Project) -> int:
    return project.tasks.exclude(status=Task.Status.DONE).count()


def members_of(project: Project) -> QuerySet[Membership]:
    """The project's memberships, owners first."""
    return _members_owners_first().filter(project=project)


def users_not_in(project: Project) -> QuerySet[User]:
    """Active users who could be added to the project."""
    return (
        User.objects.filter(is_active=True)
        .exclude(memberships__project=project)
        .order_by("username")
    )


@transaction.atomic
def remove_member(membership: Membership) -> None:
    """Remove someone from a project.

    A project always keeps at least one owner. The removed person's tasks in
    this project become unassigned, so no task points at a non-member.
    """
    if (
        membership.role == Role.OWNER
        and not Membership.objects.filter(
            project_id=membership.project_id, role=Role.OWNER
        )
        .exclude(pk=membership.pk)
        .exists()
    ):
        raise ValidationError("A project must keep at least one owner.")
    Task.objects.filter(
        project_id=membership.project_id, assignee_id=membership.user_id
    ).update(assignee=None)
    membership.delete()
