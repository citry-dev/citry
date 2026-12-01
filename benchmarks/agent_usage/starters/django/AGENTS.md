# Task tracker (Django + htmx + Alpine)

A team task tracker: log in, list projects, manage each project's tasks in a
dialog, and manage its members. Owners change things; viewers only look.
Server-rendered Django templates, htmx 2 for server updates without a full
page load, Alpine 3 for small pieces of browser-only state.

## Run, test, check

Run every command from this directory. The packages in `requirements.lock`
are already installed: Django, django-htmx and django-filter for the app;
pytest, pytest-django and Playwright for the tests; ruff, pyright,
django-types and djLint for the checkers. Do not add packages or load
scripts from a CDN.

- Run (the app is always started this way): `./start.sh` serves
  http://127.0.0.1:8000 with a fresh database loaded from `fixtures/base.json`
  (set `PORT` to change the port). Log in as `owner` / `owner-password` or
  `viewer` / `viewer-password`.
- Test: `python -m pytest`. The browser tests in `tests/test_browser.py`
  start the app with `start.sh` themselves (or use `BASE_URL` if set).
- Check, all of which must pass:
  - `ruff check .` and `ruff format --check .`
  - `pyright`
  - `djlint templates tracker/templates --lint`, then the same command
    with `--check`
  - `python manage.py check`
  - `python manage.py makemigrations --check --dry-run` after a model change

## Layout

- `config/`: settings and the root URLs (login and logout use Django's
  `LoginView` and `LogoutView`).
- `tracker/models.py`: Project, Membership (role per project) and Task. Task
  validation lives on the model, so every `ModelForm` applies it.
- `tracker/rules.py`: who may see and change what, and the queries pages
  share. Views call `get_project_for()` before they read a project, and
  `require_owner()` before they change anything.
- `tracker/views.py` and `tracker/urls.py`: function views. Full pages render
  a template; htmx endpoints render a named part of one and send a plain
  (non-htmx) request back to the page.
- `tracker/forms.py`: `ModelForm`s built on `TrackerFormMixin`, whose
  `testid_prefix` gives each field its `data-testid` values and which
  focuses the first field with an error.
  `tracker/templates/tracker/forms/field.html` draws every field.
- `tracker/middleware.py`: sends the whole page to the login page when an
  htmx request arrives after the session has ended.
- `tracker/templatetags/tracker_ui.py`: inclusion tags for the shared pieces
  (`member_chip`, `status_badge`, `priority_badge`, `role_badge`), each with
  its template in `tracker/templates/tracker/ui/`.
- `templates/`: the page layout (`base.html`) and the login page.
- `tracker/templates/tracker/`: one template per page, plus `task_form.html`
  for the dialog body. Parts that htmx updates are `{% partialdef %}` blocks.
  The task dialog is a native `<dialog>`.
- `tracker/static/tracker/`: `app.css`, and `app.js`, which shows a message
  when an htmx request fails.
- `static/vendor/`: htmx 2.0.11, Alpine 3.17.5 and their add-ons, as local
  files (`sources.json` lists versions and hashes). Loaded in `base.html`:
  htmx, the `response-targets` extension and Alpine. Also available: htmx
  `head-support`, `preload`, `loading-states`, `idiomorph-ext`; Alpine
  `focus`, `collapse`, `persist`, `mask`, `intersect`, `anchor`, `sort`.
- `tests/`: pytest with pytest-django and Playwright. Tests find elements by
  `data-testid`; keep existing ids and add ids for new elements.

## Django, htmx and Alpine tips

Each tip ends with its source.

- htmx 2 does not swap 4xx or 5xx responses by default. A form that returns
  422 on invalid input needs `hx-target-422` (the `response-targets`
  extension, enabled on `<body>`), or the errors never appear.
  (https://htmx.org/docs/#response-handling,
  https://htmx.org/extensions/response-targets/)
- `request.htmx` tells an htmx request from a normal page load.
  (https://django-htmx.readthedocs.io/en/stable/middleware.html)
- Render one part of a template with
  `render(request, "tracker/project_detail.html#task-list", context)`, and
  give it the same context as the full page.
  (https://docs.djangoproject.com/en/6.1/ref/templates/language/#template-partials)
- To update several places from one response, add elements with
  `hx-swap-oob="true"` and matching `id`s, as the `tasks-changed` partial
  does. (https://htmx.org/attributes/hx-swap-oob/)
- `django_htmx.http.trigger_client_event()` sends an `HX-Trigger` header
  (`HX-Trigger-After-Settle` with `after="settle"`). htmx fires the event
  on the requesting element; Alpine listens with `@event-name.window`.
  (https://django-htmx.readthedocs.io/en/stable/http.html,
  https://htmx.org/headers/hx-trigger/,
  https://alpinejs.dev/directives/on#window)
- `base.html` sends the CSRF token with every htmx request through
  `hx-headers`; a plain `<form method="post">` still needs
  `{% csrf_token %}`.
  (https://django-htmx.readthedocs.io/en/stable/tips.html#make-htmx-pass-djangos-csrf-token,
  https://docs.djangoproject.com/en/6.1/howto/csrf/)
- htmx puts new elements in place of the old ones, so Alpine state inside
  them (such as an open description) starts over after each swap.
  (https://htmx.org/docs/#swapping)
- htmx fires each event under two names, such as `htmx:afterSwap` and
  `htmx:after-swap`. Alpine reads lowercase attribute names, so listen with
  `@htmx:after-swap`, and give your own events kebab-case names.
  (https://htmx.org/docs/#event_naming)
- Check permissions in the view with `rules.require_owner()`, not only by
  hiding a button: viewers can send requests by hand.
  (https://docs.djangoproject.com/en/6.1/topics/auth/default/#limiting-access-to-logged-in-users-that-pass-a-test)
- A template that uses a tag or filter from `tracker_ui` needs
  `{% load tracker_ui %}`; `tests/test_templates.py` loads every template,
  so `python -m pytest` catches a missing load.
  (https://docs.djangoproject.com/en/6.1/howto/custom-template-tags/#code-layout)
- pytest runs with `--fail-on-template-vars`: a template that prints a
  variable the view did not pass fails the test.
  (https://pytest-django.readthedocs.io/en/stable/usage.html#fail-on-template-vars-fail-for-invalid-variables-in-templates)

## Documentation

- Django 6.1: https://docs.djangoproject.com/en/6.1/
  - Template partials: https://docs.djangoproject.com/en/6.1/ref/templates/language/#template-partials
  - Inclusion tags: https://docs.djangoproject.com/en/6.1/howto/custom-template-tags/#inclusion-tags
  - ModelForm: https://docs.djangoproject.com/en/6.1/topics/forms/modelforms/
- htmx 2.0.11: https://htmx.org/docs/ and https://htmx.org/reference/
  - Out-of-band swaps: https://htmx.org/attributes/hx-swap-oob/
  - response-targets: https://htmx.org/extensions/response-targets/
- Alpine 3.17.5: https://alpinejs.dev/start-here
  - Plugins: each has its own page, such as https://alpinejs.dev/plugins/focus
- django-htmx 1.29.0: https://django-htmx.readthedocs.io/en/stable/
- django-filter 26.2: https://django-filter.readthedocs.io/en/stable/
- pytest-django 4.14.0: https://pytest-django.readthedocs.io/en/stable/
- Playwright for Python 1.65.2: https://playwright.dev/python/docs/intro
