from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.contrib.auth.models import User
from django.forms.renderers import DjangoTemplates

from tracker import rules
from tracker.models import Membership, Project, Task


class TrackerFormRenderer(DjangoTemplates):
    """Renders every field with tracker/forms/field.html (see FORM_RENDERER)."""

    field_template_name = "tracker/forms/field.html"


class MemberChoiceField(forms.ModelChoiceField):
    """A user picker that shows people by name rather than by username."""

    def label_from_instance(self, obj: User) -> str:  # type: ignore[override]
        return rules.display_name(obj)


class TrackerFormMixin(forms.BaseForm):
    """What every form in the tracker shares. Put it first in the bases.

    - Test ids: a field named "title" in a form with testid_prefix "task" gets
      data-testid="task-field-title"; its errors get "task-error-title"
      (see tracker/forms/field.html).
    - Focus: after a failed submit, htmx swaps in the form again and focuses
      the element marked autofocus, so the first field with an error gets it.
    """

    testid_prefix: ClassVar[str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs["data-testid"] = f"{self.testid_prefix}-field-{name}"

    def full_clean(self) -> None:
        super().full_clean()
        # Field order, not error order: model validators report their errors
        # after the form's own field checks.
        first_error = next((name for name in self.fields if name in self.errors), None)
        if first_error is not None:
            self.fields[first_error].widget.attrs["autofocus"] = True


class TaskForm(TrackerFormMixin, forms.ModelForm):
    testid_prefix = "task"

    class Meta:
        model = Task
        fields = ["title", "description", "status", "priority", "assignee", "due_date"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            # <input type="date"> shows its starting value only when it is
            # written as YYYY-MM-DD.
            "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }
        field_classes = {"assignee": MemberChoiceField}
        labels = {"due_date": "Due date"}

    def __init__(self, *args: Any, project: Project, **kwargs: Any) -> None:
        # Task.clean() checks the assignee against the task's project, so the
        # instance must know its project before validation runs.
        kwargs.setdefault("instance", Task(project=project))
        super().__init__(*args, **kwargs)
        assignee = self.fields["assignee"]
        assert isinstance(assignee, MemberChoiceField)
        assignee.queryset = User.objects.filter(memberships__project=project).order_by(
            "username"
        )
        assignee.empty_label = "Unassigned"


class MembershipForm(TrackerFormMixin, forms.ModelForm):
    testid_prefix = "member"

    class Meta:
        model = Membership
        fields = ["user", "role"]
        field_classes = {"user": MemberChoiceField}
        labels = {"user": "Person"}

    def __init__(self, *args: Any, project: Project, **kwargs: Any) -> None:
        kwargs.setdefault("instance", Membership(project=project))
        super().__init__(*args, **kwargs)
        user = self.fields["user"]
        assert isinstance(user, MemberChoiceField)
        # Only people who are not members yet can be added.
        user.queryset = rules.users_not_in(project)
