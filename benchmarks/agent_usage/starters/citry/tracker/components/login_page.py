from __future__ import annotations

from typing import Any

from citry import Component
from django.urls import reverse

from tracker.citry_app import citry_app


class LoginPage(Component):
    """The login form. It posts to Django's LoginView (see tracker/views.py)."""

    citry = citry_app

    class Kwargs:
        csrf_token: str
        # Where to go after logging in; Django's LoginView ignores a URL on
        # another site.
        next_url: str = ""
        username: str = ""
        failed: bool = False

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "csrf_token": kwargs.csrf_token,
            "next_url": kwargs.next_url,
            "username": kwargs.username,
            "failed": kwargs.failed,
            "login_url": reverse("login"),
        }

    template = """
      <c-PageLayout c-title="'Log in'" c-csrf_token="csrf_token">
        <section class="card narrow">
          <h1>Log in</h1>
          <c-if cond="failed">
            <p
              class="form-error"
              role="alert"
              data-testid="login-error"
            >
              Your username and password did not match. Please try again.
            </p>
          </c-if>
          <form method="post" c-action="login_url">
            <input
              type="hidden"
              name="csrfmiddlewaretoken"
              c-value="csrf_token"
            />
            <input
              type="hidden"
              name="next"
              c-value="next_url"
            />
            <label class="field">
              <span class="field-label">Username</span>
              <input
                type="text"
                name="username"
                c-value="username"
                autocomplete="username"
                autofocus
                required
                data-testid="login-username"
              />
            </label>
            <label class="field">
              <span class="field-label">Password</span>
              <input
                type="password"
                name="password"
                autocomplete="current-password"
                required
                data-testid="login-password"
              />
            </label>
            <button
              type="submit"
              class="button button-primary"
              data-testid="login-submit"
            >Log in</button>
          </form>
        </section>
      </c-PageLayout>
    """

    css = """
      .narrow {
        max-width: 24rem;
        margin: 3rem auto;
      }
    """
