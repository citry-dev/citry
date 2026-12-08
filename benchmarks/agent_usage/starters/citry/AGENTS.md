# Task tracker (Django + Citry)

A team task tracker: log in, list projects, manage each project's tasks in a
dialog, and manage its members. Owners change things; viewers only look.
Django serves the pages and the login; the pages are Citry 1.3.0
components with typed inputs. Citry events run Python for server changes
without a full page load, and Vue (built into Citry) handles browser-only
state.

## Run, test, check

Run every command from this directory. The packages in `requirements.lock`
are already installed. Do not add packages or load scripts from a CDN.

- Run (the app is always started this way): `./start.sh` serves
  http://127.0.0.1:8000 with a fresh database loaded from `fixtures/base.json`
  (set `PORT` to change the port). Log in as `owner` / `owner-password` or
  `viewer` / `viewer-password`.
- Test: `python -m pytest`. The browser tests in `tests/test_browser.py`
  start the app with `start.sh` themselves (or use `BASE_URL` if set).
- Check, all of which must pass:
  - `ruff check .` and `ruff format --check .`
  - `pyright`
  - `DJANGO_SETTINGS_MODULE=config.settings citry --app config.urls:citry_app check`
  - `python manage.py check`
  - `python manage.py makemigrations --check --dry-run` after a model change

## Layout

- `config/`: settings and the root URLs (login, logout, Citry's routes
  under `/citry/`, and the tracker's pages).
- `tracker/models.py`: Project, Membership (role per project) and Task. Task
  validation lives on the model, so every `ModelForm` applies it.
- `tracker/rules.py`: who may see and change what, and the queries pages
  share. Views call `get_project_for()` before they read a project.
- `tracker/citry_app.py`: the one Citry instance. Every component sets
  `citry = citry_app`; `tracker/apps.py` starts it.
- `tracker/views.py` and `tracker/urls.py`: function views that check access
  and render one page component. `LoginView` is Django's, drawn by
  `LoginPage`.
- `tracker/access.py`: `project_access()` and `owners_only()`, the `_context`
  and `_guard` hooks every component with write events uses. A handler
  that only reads, such as `TaskBoard.refresh`, skips the owners-only guard
  with `@event(component_guard=False)`.
- `tracker/forms.py`: `ModelForm`s that event handlers use to check what a
  form sends, and `field_errors()` for `EventError(fields=...)`.
- `tracker/components/`: the components. Citry imports every module here at
  startup (`autodiscover=True` in `citry_app.py`). `ui.py`
  holds the shared pieces (`MemberChip`, `StatusBadge`, `PriorityBadge`,
  `RoleBadge`, `FormField`); `layout.py` the page layout and shared CSS; one
  file per page. On the project page, `TaskBoard` holds the list, the open
  count and the native `<dialog>`; `TaskEditor` is the form inside it.
- `static/`: files here are served at `/static/<path>`. Citry serves its own
  browser code, Vue included.
- `tests/`: pytest with pytest-django and Playwright. `tests/event_calls.py`
  calls an event over HTTP. Tests find elements by `data-testid`; keep
  existing ids and add ids for new elements.

## Citry tips

Each tip ends with its source.

- Anyone can call a public method of `class Events` by URL. Check access in
  `_context` and `_guard` (see `tracker/access.py`), not only by hiding a
  button. (https://citry.dev/v/1.3.0/security/#authorize-every-event)
- Refuse a call with `EventError(message, status=403)` or `status=404`.
  Raising Django's `Http404` or `PermissionDenied` in `_guard` or a handler
  fails the call with a 500.
  (https://citry.dev/v/1.3.0/security/#authorize-every-event)
- A returned component renders only from the inputs you pass. Keep ids in
  `State`, with `_model = ()` so the browser cannot change them, and load the
  records again. (https://citry.dev/v/1.3.0/events/state/#access-state-in-handlers)
- `EventError(..., fields={...})` shows errors through `$error('save')`
  without a re-render, so typed input stays. Only a later successful call
  of that handler clears them.
  (https://citry.dev/v/1.3.0/events/forms/#eventerror-field-errors)
- A re-render keeps `data()` and resets `js_data()`. A new `#c-key` creates
  the component afresh, which is how each dialog opening gets an empty form.
  (https://citry.dev/v/1.3.0/vue/component-options/#what-a-render-keeps)
- Vue expressions cannot see Python values or `<c-for>` loop names. Send
  values with `js_data()`. In a loop, move the row into its own component
  that gets its id from `js_data()` and emits it, as `TaskRow` does. (https://citry.dev/v/1.3.0/vue/#tell-python-from-vue)
- `actions.Dispatch("TaskEditor:changed", {})` fires a browser event from
  the component. An ancestor listens with `@TaskEditor:changed`, the
  component itself with `onEvent`. `actions.Dispatch` refuses DOM event
  names such as `close`.
  (https://citry.dev/v/1.3.0/events/actions/#notify-browser-code-that-something-happened)
- On a page that uses Vue, a component that `<c-for>` repeats needs a
  `#c-key`; without one the page fails to render.
  (https://citry.dev/v/1.3.0/syntax/attributes/#c-key)
- Template expressions have no builtins such as `len` or `str`; compute
  values in `template_data()`.
  (https://citry.dev/v/1.3.0/security/#why-builtins-are-not-available)
- The views call `get_token()`, which sets the `csrftoken` cookie that
  Citry's event calls send.
  A plain form needs a hidden `csrfmiddlewaretoken` input.
  (https://citry.dev/v/1.3.0/security/#use-djangos-token)
- `citry check` reports unknown component inputs and form fields the
  handler's data class does not declare.
  (https://citry.dev/v/1.3.0/advanced/cli/#check-component-templates,
  https://citry.dev/v/1.3.0/ide/template-linting/#check-form-fields)

## Documentation

- Citry 1.3.0: https://citry.dev/v/1.3.0/
  - Server events: https://citry.dev/v/1.3.0/events/
  - Event actions: https://citry.dev/v/1.3.0/events/actions/
  - Forms: https://citry.dev/v/1.3.0/events/forms/
  - Vue in Citry: https://citry.dev/v/1.3.0/vue/
  - Django: https://citry.dev/v/1.3.0/advanced/web-frameworks/#django
- Vue 3: https://vuejs.org/guide/introduction.html
- Django 6.1: https://docs.djangoproject.com/en/6.1/
  - ModelForm: https://docs.djangoproject.com/en/6.1/topics/forms/modelforms/
- pytest-django 4.14.0: https://pytest-django.readthedocs.io/en/stable/
- Playwright for Python 1.65.2: https://playwright.dev/python/docs/intro
