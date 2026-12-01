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


class TestIdFormMixin:
    """Gives each field a stable data-testid the browser tests can find.

    A field named "title" in a form with testid_prefix "task" gets
    data-testid="task-field-title"; its errors get "task-error-title"
    (see tracker/forms/field.html).
    """

    testid_prefix: ClassVar[str]
    fields: dict[str, forms.Field]

    def _add_testids(self) -> None:
        for name, field in self.fields.items():
            field.widget.attrs["data-testid"] = f"{self.testid_prefix}-field-{name}"


class TaskForm(TestIdFormMixin, forms.ModelForm):
    testid_prefix = "task"

    class Meta:
        model = Task
        fields = ["title", "description", "status", "priority", "assignee", "due_date"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            # The browser's date picker sends ISO dates, which Django parses.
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
        self._add_testids()


class MembershipForm(TestIdFormMixin, forms.ModelForm):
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
        self._add_testids()
