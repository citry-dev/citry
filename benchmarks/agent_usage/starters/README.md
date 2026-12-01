# Starter apps for the agent benchmark

The agent benchmark ([`../README.md`](../README.md)) asks AI coding agents to
change the same small app built with two web stacks, and counts the bugs they
leave. This directory holds that app.

- [`spec.md`](spec.md): what the app does, its rules and fixture data, and
  the `data-testid` values tests rely on. It names no framework.
- [`django/`](django/): the app built with Django templates, htmx and Alpine.
- [`shared-files.txt`](shared-files.txt): files that every starter holds
  byte for byte (models, migrations, fixture data, domain rules and their
  tests). [`test_shared_files.py`](test_shared_files.py) checks them.
- [`acceptance/`](acceptance/): browser tests every starter must pass before
  the benchmark uses it.

A Citry starter will join the Django one.

Each starter directory is a complete Django project. An agent receives one of
them as its workspace, with its `CLAUDE.md`. The grading scripts start a
starter only through its `start.sh`.

## Check a starter

From a starter directory, with its `requirements.lock` installed and
Playwright's Chromium downloaded (`playwright install chromium`):

```sh
python -m pytest
PORT=8000 ./start.sh &
BASE_URL=http://127.0.0.1:8000 python -m pytest ../acceptance
```

Restart `start.sh` before each acceptance run: the suite adds and removes
tasks and members, and expects the fixture data it starts from.

From the repository root, check that the shared files match:

```sh
python -m pytest benchmarks/agent_usage/starters/test_shared_files.py
```
