from citry.contrib.django import urlpatterns as citry_urlpatterns
from django.contrib.auth import views as auth_views
from django.urls import include, path

from tracker.citry_app import citry_app
from tracker.views import LoginView

# `citry --app config.urls:citry_app check` reads the Citry instance from
# here, next to the URL patterns it checks links against.
__all__ = ["citry_app", "urlpatterns"]

urlpatterns = [
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    # Citry's browser code and event calls.
    path("citry/", include(citry_urlpatterns(citry_app, prefix="/citry"))),
    path("", include("tracker.urls")),
]
