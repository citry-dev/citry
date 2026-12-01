"""The views: who may call them, and what htmx gets back."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from tracker.models import Membership, Project, Task

# The header that marks a request as coming from htmx (request.htmx reads it).
HTMX = {"HX-Request": "true"}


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


def _first_ids(project: Project) -> tuple[int, int]:
    """The ids of the project's first task and first membership."""
    task = project.tasks.first()
    membership = project.memberships.first()
    assert task is not None
    assert membership is not None
    return task.pk, membership.pk


def _write_urls(project: Project, task_id: int, membership_id: int) -> list[str]:
    """Every URL that changes data, for one project, naming these ids."""
    return [
        reverse("tracker:task_create", args=[project.pk]),
        reverse("tracker:task_edit", args=[project.pk, task_id]),
        reverse("tracker:task_delete", args=[project.pk, task_id]),
        reverse("tracker:member_add", args=[project.pk]),
        reverse("tracker:member_remove", args=[project.pk, membership_id]),
    ]


def test_pages_need_login(client: Client, website: Project) -> None:
    for url in [
        reverse("tracker:project_list"),
        reverse("tracker:project_detail", args=[website.pk]),
        reverse("tracker:project_members", args=[website.pk]),
    ]:
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("login"))


def test_login_with_fixture_password(client: Client, db: None) -> None:
    response = client.post(
        reverse("login"), {"username": "owner", "password": "owner-password"}
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("tracker:project_list")


def test_viewer_cannot_write(viewer_client: Client, website: Project) -> None:
    counts = (Task.objects.count(), Membership.objects.count())
    # Real ids and ids that exist nowhere get the same answer, so a viewer
    # cannot probe which ids exist.
    for task_id, membership_id in [_first_ids(website), (9999, 9999)]:
        for url in _write_urls(website, task_id, membership_id):
            response = viewer_client.post(
                url, {"title": "Sneaky", "role": "owner"}, headers=HTMX
            )
            assert response.status_code == 403, url
        # Opening the task form is refused too, not only saving it.
        for name, args in [
            ("task_create", [website.pk]),
            ("task_edit", [website.pk, task_id]),
        ]:
            response = viewer_client.get(
                reverse(f"tracker:{name}", args=args), headers=HTMX
            )
            assert response.status_code == 403, name
    assert (Task.objects.count(), Membership.objects.count()) == counts


def test_non_member_gets_404_everywhere(owner_client: Client) -> None:
    budget = Project.objects.get(name="Budget 2027")
    pages = [
        reverse("tracker:project_detail", args=[budget.pk]),
        reverse("tracker:project_members", args=[budget.pk]),
    ]
    for url in pages:
        assert owner_client.get(url).status_code == 404, url
    for url in _write_urls(budget, *_first_ids(budget)):
        assert owner_client.post(url, headers=HTMX).status_code == 404, url


def test_project_page_renders(owner_client: Client, website: Project) -> None:
    response = owner_client.get(reverse("tracker:project_detail", args=[website.pk]))
    assert response.status_code == 200
    assert b'data-testid="task-new"' in response.content
    assert response.content.count(b'data-testid="task-row"') == 6


def test_task_form_opens_the_dialog(owner_client: Client, website: Project) -> None:
    response = owner_client.get(
        reverse("tracker:task_create", args=[website.pk]), headers=HTMX
    )
    assert response.status_code == 200
    assert json.loads(response["HX-Trigger-After-Settle"]) == {"task-dialog-open": {}}
    assert b'data-testid="task-form"' in response.content


def test_task_form_without_htmx_goes_to_the_project(
    owner_client: Client, website: Project
) -> None:
    response = owner_client.get(reverse("tracker:task_create", args=[website.pk]))
    assert response.status_code == 302
    assert response["Location"] == website.get_absolute_url()


def test_invalid_task_returns_422_with_errors(
    owner_client: Client, website: Project
) -> None:
    response = owner_client.post(
        reverse("tracker:task_create", args=[website.pk]),
        {"title": "   ", "status": "todo", "priority": "2"},
        headers=HTMX,
    )
    assert response.status_code == 422
    assert b'data-testid="task-error-title"' in response.content
    assert not website.tasks.filter(title="").exists()


def test_saved_task_updates_list_and_count(
    owner_client: Client, website: Project
) -> None:
    response = owner_client.post(
        reverse("tracker:task_create", args=[website.pk]),
        {"title": "  New task  ", "status": "todo", "priority": "3"},
        headers=HTMX,
    )
    assert response.status_code == 200
    assert json.loads(response["HX-Trigger"]) == {"task-dialog-close": {}}
    content = response.content.decode()
    assert 'id="task-list"' in content
    assert 'id="open-task-count"' in content
    assert content.count('hx-swap-oob="true"') == 2
    assert "5 open" in content
    assert website.tasks.filter(title="New task").exists()


def test_edit_task(owner_client: Client, website: Project) -> None:
    task = _task(website, "Set up redirects")
    response = owner_client.post(
        reverse("tracker:task_edit", args=[website.pk, task.pk]),
        {"title": task.title, "status": "done", "priority": "1"},
        headers=HTMX,
    )
    assert response.status_code == 200
    task.refresh_from_db()
    assert task.status == Task.Status.DONE


def test_delete_task(owner_client: Client, website: Project) -> None:
    task = _task(website, "Set up redirects")
    response = owner_client.post(
        reverse("tracker:task_delete", args=[website.pk, task.pk]), headers=HTMX
    )
    assert response.status_code == 200
    assert "3 open" in response.content.decode()
    assert not Task.objects.filter(pk=task.pk).exists()


def test_task_from_another_project_is_404(
    owner_client: Client, website: Project
) -> None:
    other = Project.objects.get(name="Mobile app").tasks.first()
    assert other is not None
    url = reverse("tracker:task_edit", args=[website.pk, other.pk])
    assert owner_client.get(url, headers=HTMX).status_code == 404


def test_add_member(owner_client: Client, research: Project) -> None:
    dan = User.objects.get(username="dan")
    response = owner_client.post(
        reverse("tracker:member_add", args=[research.pk]),
        {"user": dan.pk, "role": "viewer"},
        headers=HTMX,
    )
    assert response.status_code == 200
    assert b"Dan Evans" in response.content
    assert research.memberships.filter(user=dan, role="viewer").exists()


def test_add_existing_member_is_422(owner_client: Client, website: Project) -> None:
    bob = User.objects.get(username="bob")
    response = owner_client.post(
        reverse("tracker:member_add", args=[website.pk]),
        {"user": bob.pk, "role": "owner"},
        headers=HTMX,
    )
    assert response.status_code == 422
    assert b'data-testid="member-error-user"' in response.content


def test_remove_last_owner_is_422(owner_client: Client, research: Project) -> None:
    membership = research.memberships.get(user__username="owner")
    response = owner_client.post(
        reverse("tracker:member_remove", args=[research.pk, membership.pk]),
        headers=HTMX,
    )
    assert response.status_code == 422
    assert b"A project must keep at least one owner." in response.content


def test_owner_removing_themselves_goes_to_project_list(
    owner_client: Client, website: Project
) -> None:
    membership = website.memberships.get(user__username="owner")
    response = owner_client.post(
        reverse("tracker:member_remove", args=[website.pk, membership.pk]), headers=HTMX
    )
    assert response["HX-Redirect"] == reverse("tracker:project_list")


def test_csrf_token_is_sent_with_htmx_requests(
    owner_client: Client, website: Project
) -> None:
    # base.html puts the token in hx-headers; without it every htmx POST
    # would fail with 403 in a real browser (the test client skips CSRF checks).
    response = owner_client.get(reverse("tracker:project_detail", args=[website.pk]))
    body = response.content.decode()
    start = body.index("hx-headers='") + len("hx-headers='")
    headers = json.loads(body[start : body.index("'", start)])
    assert headers["X-CSRFToken"]


def test_expired_session_sends_htmx_to_login(client: Client, website: Project) -> None:
    # Without the middleware htmx would follow the redirect and put the login
    # page inside the dialog. After login the person returns to the page they
    # were on, not to the POST-only endpoint.
    page = reverse("tracker:project_members", args=[website.pk])
    url = reverse("tracker:member_add", args=[website.pk])
    headers = {**HTMX, "HX-Current-URL": f"http://testserver{page}"}
    response = client.post(url, headers=headers)
    assert response.status_code == 200
    assert response["HX-Redirect"] == f"{reverse('login')}?next={quote(page)}"


@pytest.mark.parametrize("name", ["task_delete", "member_add", "member_remove"])
def test_plain_posts_change_nothing(
    owner_client: Client, website: Project, name: str
) -> None:
    task = _task(website, "Set up redirects")
    membership = website.memberships.get(user__username="bob")
    args = {
        "task_delete": [website.pk, task.pk],
        "member_add": [website.pk],
        "member_remove": [website.pk, membership.pk],
    }[name]
    counts = (Task.objects.count(), Membership.objects.count())
    response = owner_client.post(reverse(f"tracker:{name}", args=args))
    assert response.status_code == 302
    assert (Task.objects.count(), Membership.objects.count()) == counts


def test_htmx_endpoints_vary_on_hx_request(
    owner_client: Client, website: Project
) -> None:
    response = owner_client.get(
        reverse("tracker:task_create", args=[website.pk]), headers=HTMX
    )
    assert "HX-Request" in response["Vary"]
