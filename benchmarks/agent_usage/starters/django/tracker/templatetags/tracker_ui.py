"""Small pieces of UI that many templates share.

Each piece is an inclusion tag: a Python function that prepares the values
and a template that draws them. A tag checks how many arguments it gets when
the template loads, so a call with a missing or extra argument fails loudly
instead of drawing an empty chip.

    {% load tracker_ui %}
    {% member_chip user %}
    {% status_badge task %}
    {% role_badge membership.role %}
    {{ user|display_name }}
"""

from __future__ import annotations

from typing import Any

from django import template
from django.contrib.auth.models import User

from tracker import rules
from tracker.models import Role, Task

register = template.Library()


@register.filter
def display_name(user: User) -> str:
    """{{ user|display_name }}: the person's full name, or their username."""
    return rules.display_name(user)


@register.inclusion_tag("tracker/ui/member_chip.html")
def member_chip(user: User) -> dict[str, Any]:
    """A person's avatar initials and name."""
    return {
        "name": rules.display_name(user),
        "initials": rules.initials(user),
        "username": user.get_username(),
    }


@register.inclusion_tag("tracker/ui/status_badge.html")
def status_badge(task: Task) -> dict[str, Any]:
    return {"status": task.status, "label": Task.Status(task.status).label}


@register.inclusion_tag("tracker/ui/priority_badge.html")
def priority_badge(task: Task) -> dict[str, Any]:
    return {"priority": task.priority, "label": Task.Priority(task.priority).label}


@register.inclusion_tag("tracker/ui/role_badge.html")
def role_badge(role: str) -> dict[str, Any]:
    return {"role": role, "label": Role(role).label}
