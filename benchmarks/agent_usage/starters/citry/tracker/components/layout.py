"""The page layout every page uses: the document, the top bar and the styles
the whole app shares."""

from __future__ import annotations

from typing import Any

from citry import Component, SlotInput
from django.contrib.auth.models import User
from django.urls import reverse

from tracker.citry_app import citry_app


class PageLayout(Component):
    citry = citry_app

    class Kwargs:
        title: str
        # Django's CSRF token, for the plain forms that post to Django views
        # (log in, log out). Citry's event calls read it from the csrftoken
        # cookie instead.
        csrf_token: str
        # The logged-in person; None on the login page, which has no top bar.
        user: User | None = None

    class Slots:
        default: SlotInput

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "title": f"{kwargs.title} · Task tracker",
            "csrf_token": kwargs.csrf_token,
            "user": kwargs.user,
            "home_url": reverse("tracker:project_list"),
            "logout_url": reverse("logout"),
        }

    template = """
      <!DOCTYPE html>
      <html lang="en">
        <head>
          <meta charset="utf-8" />
          <meta name="viewport" content="width=device-width, initial-scale=1" />
          <title>{{ title }}</title>
          <c-css />
        </head>
        <body>
          <c-if cond="user">
            <header class="topbar">
              <a
                c-href="home_url"
                class="brand"
                data-testid="nav-projects"
              >Projects</a>
              <div class="topbar-user" data-testid="current-user">
                <c-MemberChip c-user="user" />
              </div>
              <form method="post" c-action="logout_url">
                <input
                  type="hidden"
                  name="csrfmiddlewaretoken"
                  c-value="csrf_token"
                />
                <button
                  type="submit"
                  class="button button-quiet"
                  data-testid="logout"
                >Log out</button>
              </form>
            </header>
          </c-if>
          <main class="page">
            <c-slot />
          </main>
          <c-js />
        </body>
      </html>
    """

    css = """
      :root {
        --bg: #f6f7f9;
        --surface: #ffffff;
        --text: #1d2330;
        --muted: #5d6677;
        --border: #dde1e8;
        --accent: #2f5bd3;
        --accent-text: #ffffff;
        --danger: #b42318;
        --radius: 8px;
        --gap: 0.75rem;
        font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
        color: var(--text);
        background: var(--bg);
      }

      * {
        box-sizing: border-box;
      }

      body {
        margin: 0;
      }

      /* Hide elements marked v-cloak until Vue starts, so a closed task
         description does not show while the page loads. */
      [v-cloak] {
        display: none !important;
      }

      a {
        color: var(--accent);
      }

      h1 {
        margin: 0.25rem 0;
        font-size: 1.6rem;
      }

      h2 {
        margin: 0 0 var(--gap);
        font-size: 1.15rem;
      }

      .muted {
        color: var(--muted);
      }

      .empty {
        padding: 2rem;
        text-align: center;
        color: var(--muted);
      }

      .form-error {
        margin: 0 0 var(--gap);
        color: var(--danger);
        font-size: 0.9rem;
      }

      /* Layout */

      .topbar {
        display: flex;
        align-items: center;
        gap: var(--gap);
        padding: 0.6rem 1.5rem;
        background: var(--surface);
        border-bottom: 1px solid var(--border);
      }

      .brand {
        font-weight: 600;
        text-decoration: none;
      }

      .topbar-user {
        margin-left: auto;
      }

      .page {
        max-width: 64rem;
        margin: 0 auto;
        padding: 1.5rem;
      }

      .page-head {
        display: flex;
        align-items: flex-end;
        justify-content: space-between;
        gap: var(--gap);
        margin-bottom: 1rem;
      }

      .card {
        padding: 1rem;
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: var(--radius);
      }

      .chip-row {
        display: flex;
        flex-wrap: wrap;
        gap: 0.4rem;
      }

      .badge {
        display: inline-block;
        padding: 0.1rem 0.5rem;
        font-size: 0.75rem;
        font-weight: 600;
        border-radius: 4px;
        background: #eef1f6;
      }

      .open-count {
        font-weight: 600;
      }

      /* Forms */

      .field {
        display: flex;
        flex-direction: column;
        gap: 0.25rem;
        margin-bottom: var(--gap);
      }

      .field-label {
        font-weight: 600;
        font-size: 0.9rem;
      }

      .field input,
      .field select,
      .field textarea {
        padding: 0.45rem;
        font: inherit;
        border: 1px solid var(--border);
        border-radius: 6px;
      }

      .field-invalid input,
      .field-invalid select,
      .field-invalid textarea {
        border-color: var(--danger);
      }

      .field-error {
        margin: 0;
        color: var(--danger);
        font-size: 0.9rem;
      }

      /* Buttons */

      .button {
        padding: 0.45rem 0.9rem;
        font: inherit;
        border: 1px solid var(--border);
        border-radius: var(--radius);
        background: var(--surface);
        cursor: pointer;
      }

      .button-primary {
        color: var(--accent-text);
        background: var(--accent);
        border-color: var(--accent);
      }

      .button-quiet {
        border-color: transparent;
        background: transparent;
        color: var(--accent);
      }

      .button-danger {
        margin-right: auto;
        color: var(--danger);
        border-color: var(--danger);
      }

      .button:disabled {
        opacity: 0.6;
        cursor: progress;
      }
    """
