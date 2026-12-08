"""Small pieces of UI that many components share.

Each piece is a component with typed inputs, so `citry check` reports a call
with a missing, extra or misspelled input before the page runs:

    <c-MemberChip c-user="task.assignee" />
    <c-StatusBadge c-task="task" />
    <c-RoleBadge c-role="membership.role" />
"""

from __future__ import annotations

from typing import Any

from citry import Component, SlotInput
from django.contrib.auth.models import User

from tracker import rules
from tracker.citry_app import citry_app
from tracker.models import Role, Task


class MemberChip(Component):
    """A person's initials in a circle, followed by their full name."""

    citry = citry_app

    class Kwargs:
        user: User

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "name": rules.display_name(kwargs.user),
            "initials": rules.initials(kwargs.user),
            "username": kwargs.user.get_username(),
        }

    template = """
      <span
        class="chip"
        data-testid="member-chip"
        c-title="username"
      >
        <span class="chip-avatar" aria-hidden="true">{{ initials }}</span>
        <span class="chip-name">{{ name }}</span>
      </span>
    """

    css = """
      .chip {
        display: inline-flex;
        align-items: center;
        gap: 0.35rem;
        padding: 0.15rem 0.6rem 0.15rem 0.15rem;
        font-size: 0.85rem;
        background: #eef1f6;
        border-radius: 999px;
        white-space: nowrap;
      }

      .chip-avatar {
        display: inline-grid;
        place-items: center;
        width: 1.5rem;
        height: 1.5rem;
        font-size: 0.7rem;
        font-weight: 700;
        color: var(--accent-text);
        background: var(--accent);
        border-radius: 50%;
      }
    """


class RoleBadge(Component):
    """A badge that shows the role: "Owner" or "Viewer"."""

    citry = citry_app

    class Kwargs:
        role: str

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "badge_class": f"badge badge-role-{kwargs.role}",
            "label": Role(kwargs.role).label,
        }

    template = """
      <span
        c-class="badge_class"
        data-testid="role-badge"
      >{{ label }}</span>
    """

    css = """
      .badge-role-owner {
        background: #e3e8ff;
      }
    """


class StatusBadge(Component):
    citry = citry_app

    class Kwargs:
        task: Task

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        status = kwargs.task.status
        return {
            "badge_class": f"badge badge-status-{status}",
            "label": Task.Status(status).label,
        }

    template = """
      <span
        c-class="badge_class"
        data-testid="task-status"
      >{{ label }}</span>
    """

    css = """
      .badge-status-todo {
        background: #e7ecf7;
      }

      .badge-status-in_progress {
        background: #fff1c2;
      }

      .badge-status-done {
        background: #d8f3dc;
      }
    """


class PriorityBadge(Component):
    citry = citry_app

    class Kwargs:
        task: Task

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        priority = kwargs.task.priority
        return {
            "badge_class": f"badge badge-priority-{priority}",
            "label": Task.Priority(priority).label,
        }

    template = """
      <span
        c-class="badge_class"
        data-testid="task-priority"
      >{{ label }}</span>
    """

    css = """
      .badge-priority-3 {
        background: #fde2e1;
        color: var(--danger);
      }

      .badge-priority-1 {
        color: var(--muted);
      }
    """


class FormField(Component):
    """A form field: its label, its control (the default slot) and its error.

    The error is a Vue prop, not a Python input, because the server sends it
    after the page has rendered. Bind it to the handler's error, as in
    `:error="$error('add')?.fieldErrors?.user || ''"`. `error_testid` sets
    the error's `data-testid`, such as "task-error-title".
    """

    citry = citry_app

    class Kwargs:
        label: str
        control_id: str
        error_testid: str

    class Slots:
        default: SlotInput

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "label": kwargs.label,
            "control_id": kwargs.control_id,
            "error_testid": kwargs.error_testid,
        }

    template = """
      <div class="field" :class="{ 'field-invalid': error }">
        <label class="field-label" c-bind="{'for': control_id}">{{ label }}</label>
        <c-slot />
        <p
          class="field-error"
          c-data-testid="error_testid"
          v-show="error"
          v-text="error"
        ></p>
      </div>
    """

    js = """
      $component({
        props: {
          error: { type: String, default: '' },
        },
      });
    """
