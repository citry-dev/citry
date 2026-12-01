"""The task tracker's data: projects, their members, and their tasks.

The validation rules a task must pass live on the model (field validators and
Task.clean), so every ModelForm applies them, and so does any code that calls
full_clean() before saving.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinLengthValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

if TYPE_CHECKING:
    from django.core.exceptions import ValidationErrorMessageArg
    from django.db.models.manager import RelatedManager


class Role(models.TextChoices):
    """What a member may do in one project.

    A role belongs to a membership, not to a user: the same person can own one
    project and only view another.
    """

    OWNER = "owner", "Owner"
    VIEWER = "viewer", "Viewer"


class Project(models.Model):
    name = models.CharField(max_length=80, unique=True)
    description = models.TextField(blank=True)
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL, through="Membership", related_name="projects"
    )
    created_at = models.DateTimeField(default=timezone.now)

    # Reverse relations, declared for the type checker (django-types does not
    # add them on its own).
    memberships: RelatedManager[Membership]
    tasks: RelatedManager[Task]

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("tracker:project_detail", args=[self.pk])


class Membership(models.Model):
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=10, choices=Role, default=Role.VIEWER)

    project_id: int
    user_id: int

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "user"], name="unique_project_member"
            )
        ]

    def __str__(self) -> str:
        return f"{self.user} ({self.role}) in {self.project}"


class Task(models.Model):
    class Status(models.TextChoices):
        TODO = "todo", "To do"
        IN_PROGRESS = "in_progress", "In progress"
        DONE = "done", "Done"

    class Priority(models.IntegerChoices):
        # Stored as numbers so "highest priority first" is a plain sort.
        LOW = 1, "Low"
        MEDIUM = 2, "Medium"
        HIGH = 3, "High"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=120, validators=[MinLengthValidator(3)])
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status, default=Status.TODO)
    priority = models.IntegerField(choices=Priority, default=Priority.MEDIUM)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tasks",
    )
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    project_id: int
    assignee_id: int | None

    def __str__(self) -> str:
        return self.title

    @property
    def is_open(self) -> bool:
        return self.status != self.Status.DONE

    def is_overdue(self, today: date | None = None) -> bool:
        """A task is overdue when it is still open and its due date has passed."""
        if self.due_date is None or not self.is_open:
            return False
        return self.due_date < (today or timezone.localdate())

    def clean(self) -> None:
        errors: dict[str, ValidationErrorMessageArg] = {}

        # Only members can work on a project's tasks. The form's choices
        # already hide other users, but a hand-made request can still send one.
        if (
            self.assignee_id is not None
            and not Membership.objects.filter(
                project_id=self.project_id, user_id=self.assignee_id
            ).exists()
        ):
            errors["assignee"] = ValidationError(
                "The assignee must be a member of this project.", code="not_member"
            )

        # A new due date cannot be in the past. An existing past date may stay
        # as it is, so an overdue task can still be edited without moving it.
        if self.due_date is not None and self.due_date < timezone.localdate():
            stored = (
                Task.objects.filter(pk=self.pk)
                .values_list("due_date", flat=True)
                .first()
                if self.pk
                else None
            )
            if stored != self.due_date:
                errors["due_date"] = ValidationError(
                    "The due date cannot be in the past.", code="past_due_date"
                )

        if errors:
            raise ValidationError(errors)
