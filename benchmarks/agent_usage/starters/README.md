# Starter apps for the agent benchmark

The agent benchmark ([`../README.md`](../README.md)) asks AI coding agents to
change the same small app built with two web stacks, and counts the bugs they
leave. This directory holds that app.

- [`spec.md`](spec.md): what the app does, its rules and fixture data, and
  the `data-testid` values tests rely on. It names no framework.
- [`django/`](django/): the app built with Django templates, htmx and Alpine.
- [`citry/`](citry/): the app built with Citry components, Citry events and
  Vue.
- [`shared-files.txt`](shared-files.txt): files that every starter holds
  byte for byte (models, migrations, fixture data, domain rules and their
  tests). [`test_shared_files.py`](test_shared_files.py) checks them.
- [`acceptance/`](acceptance/): browser tests every starter must pass before
  the benchmark uses it.

Each starter directory is a complete Django project. An agent receives one of
them as its workspace, with its `AGENTS.md` (its `CLAUDE.md` holds only
`@AGENTS.md`, which points Claude Code there). The grading scripts start a
starter only through its `start.sh`.

## Check a starter

From a starter directory, with its `requirements.lock` installed and
Playwright's Chromium downloaded (`playwright install chromium`), run its
own tests:

```sh
python -m pytest
```

Then run the acceptance suite against a fresh copy of the starter, with a
static file added before the app starts (see
[`acceptance/README.md`](acceptance/README.md)):

```sh
acceptance="$(cd ../acceptance && pwd)"
rm -rf /tmp/starter-copy
cp -R . /tmp/starter-copy && cd /tmp/starter-copy
echo "acceptance static probe" > static/acceptance-probe.txt
PORT=8000 ./start.sh &
until curl -sf http://127.0.0.1:8000/login/ >/dev/null; do
  sleep 1
done
STATIC_PROBE=acceptance-probe.txt BASE_URL=http://127.0.0.1:8000 \
  python -m pytest "$acceptance"
kill %1
```

Start the app again before each acceptance run: the suite adds and removes
tasks and members, and expects the fixture data it starts from.

From the repository root, check that the shared files match:

```sh
python -m pytest benchmarks/agent_usage/starters/test_shared_files.py
```
