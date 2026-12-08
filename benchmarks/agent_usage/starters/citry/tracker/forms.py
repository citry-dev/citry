"""Django forms that check what the task and member forms send.

A Citry event handler receives a form's fields as a data class (such as
TaskIn). It passes them to one of these ModelForms, which turns the text into
model values and runs the model's own validation (field validators and
Task.clean), so the rules live in one place. `field_errors()` gives the
errors in the shape `EventError(fields=...)` takes.
"""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib.auth.models import User

from tracker import rules
from tracker.models import Membership, Project, Task


class MemberChoiceField(forms.ModelChoiceField):
    """A user picker that shows people by name rather than by username."""

    def label_from_instance(self, obj: User) -> str:  # type: ignore[override]
        return rules.display_name(obj)


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ["title", "description", "status", "priority", "assignee", "due_date"]
        field_classes = {"assignee": MemberChoiceField}

    def __init__(self, *args: Any, project: Project, **kwargs: Any) -> None:
        # Task.clean() checks the assignee against the task's project, so a
        # new task must know its project before validation runs.
        if kwargs.get("instance") is None:
            kwargs["instance"] = Task(project=project)
        super().__init__(*args, **kwargs)
        assignee = self.fields["assignee"]
        assert isinstance(assignee, MemberChoiceField)
        assignee.queryset = User.objects.filter(memberships__project=project)


class MembershipForm(forms.ModelForm):
    class Meta:
        model = Membership
        fields = ["user", "role"]
        field_classes = {"user": MemberChoiceField}

    def __init__(self, *args: Any, project: Project, **kwargs: Any) -> None:
        kwargs.setdefault("instance", Membership(project=project))
        super().__init__(*args, **kwargs)
        user = self.fields["user"]
        assert isinstance(user, MemberChoiceField)
        # Only people who are not members yet can be added.
        user.queryset = rules.users_not_in(project)


def field_errors(form: forms.BaseForm) -> dict[str, str]:
    """One message per field, keyed by field name, for EventError(fields=...).

    Errors that are not about one field are under "__all__".
    """
    return {
        name: " ".join(str(message) for message in messages)
        for name, messages in form.errors.items()
    }
