"""Every page renders, for each kind of visitor.

Rendering a page renders every component on it, so this also catches a
component called with a missing or wrong input in pages no other test opens.
`citry --app config.urls:citry_app check` checks the templates without
rendering them.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from tracker.models import Project


@pytest.fixture
def owner_client(client: Client, owner: User) -> Client:
    client.force_login(owner)
    return client


@pytest.fixture
def viewer_client(client: Client, viewer: User) -> Client:
    client.force_login(viewer)
    return client


def _page_urls(project: Project) -> list[str]:
    return [
        reverse("tracker:project_list"),
        reverse("tracker:project_detail", args=[project.pk]),
        reverse("tracker:project_members", args=[project.pk]),
    ]


def test_pages_need_login(client: Client, website: Project) -> None:
    for url in _page_urls(website):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("login"))


def test_login_page_renders(client: Client, db: None) -> None:
    response = client.get(reverse("login"))
    assert response.status_code == 200
    assert b'data-testid="login-submit"' in response.content


def test_login_with_fixture_password(client: Client, db: None) -> None:
    response = client.post(
        reverse("login"), {"username": "owner", "password": "owner-password"}
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("tracker:project_list")


def test_wrong_password_shows_an_error(client: Client, db: None) -> None:
    response = client.post(reverse("login"), {"username": "owner", "password": "wrong"})
    assert response.status_code == 200
    assert b'data-testid="login-error"' in response.content


@pytest.mark.parametrize("who", ["owner", "viewer"])
@pytest.mark.parametrize("name", ["Website relaunch", "Research notes", "Hiring plan"])
def test_every_page_renders(client: Client, who: str, name: str, db: None) -> None:
    client.force_login(User.objects.get(username=who))
    project = Project.objects.get(name=name)
    for url in _page_urls(project):
        response = client.get(url)
        assert response.status_code == 200, url
        assert b'data-testid="current-user"' in response.content
        # Citry's event calls send Django's CSRF token from this cookie.
        assert "csrftoken" in response.cookies, url


def test_owner_sees_controls(owner_client: Client, website: Project) -> None:
    page = owner_client.get(reverse("tracker:project_detail", args=[website.pk]))
    assert page.content.count(b'data-testid="task-row"') == 6
    assert page.content.count(b'data-testid="task-edit"') == 6
    assert b'data-testid="task-new"' in page.content
    members = owner_client.get(reverse("tracker:project_members", args=[website.pk]))
    assert b'data-testid="member-form"' in members.content


def test_viewer_sees_no_controls(viewer_client: Client, website: Project) -> None:
    page = viewer_client.get(reverse("tracker:project_detail", args=[website.pk]))
    assert page.content.count(b'data-testid="task-row"') == 6
    assert b'data-testid="task-edit"' not in page.content
    assert b'data-testid="task-new"' not in page.content
    members = viewer_client.get(reverse("tracker:project_members", args=[website.pk]))
    assert b'data-testid="member-form"' not in members.content
    assert b'data-testid="member-remove"' not in members.content


def test_non_member_gets_404(owner_client: Client) -> None:
    budget = Project.objects.get(name="Budget 2027")
    for url in _page_urls(budget)[1:]:
        assert owner_client.get(url).status_code == 404, url


def test_page_escapes_project_data(owner_client: Client, website: Project) -> None:
    website.description = "<script>alert(1)</script>"
    website.save()
    page = owner_client.get(reverse("tracker:project_detail", args=[website.pk]))
    assert b"<script>alert(1)</script>" not in page.content


def test_citry_runtime_is_served(client: Client) -> None:
    response = client.get("/citry/ext/events/runtime.js")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/javascript")
