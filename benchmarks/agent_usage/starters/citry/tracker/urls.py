from django.urls import path

from tracker import views

app_name = "tracker"

urlpatterns = [
    path("", views.project_list, name="project_list"),
    path("projects/<int:project_id>/", views.project_detail, name="project_detail"),
    path(
        "projects/<int:project_id>/members/",
        views.project_members,
        name="project_members",
    ),
]
