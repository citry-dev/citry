from django.urls import path

from tracker import views

app_name = "tracker"

urlpatterns = [
    path("", views.project_list, name="project_list"),
    path("projects/<int:project_id>/", views.project_detail, name="project_detail"),
    path("projects/<int:project_id>/tasks/new/", views.task_create, name="task_create"),
    path(
        "projects/<int:project_id>/tasks/<int:task_id>/edit/",
        views.task_edit,
        name="task_edit",
    ),
    path(
        "projects/<int:project_id>/tasks/<int:task_id>/delete/",
        views.task_delete,
        name="task_delete",
    ),
    path(
        "projects/<int:project_id>/members/",
        views.project_members,
        name="project_members",
    ),
    path("projects/<int:project_id>/members/add/", views.member_add, name="member_add"),
    path(
        "projects/<int:project_id>/members/<int:membership_id>/remove/",
        views.member_remove,
        name="member_remove",
    ),
]
