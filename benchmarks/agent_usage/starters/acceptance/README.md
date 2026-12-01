# Acceptance suite

Browser tests that every starter must pass. They drive a running app at
`BASE_URL` and know only what [`../spec.md`](../spec.md) promises: URLs,
`data-testid` values, visible text and HTTP responses. Nothing here depends
on how a starter draws its pages or talks to its server.

Run it against a copy of the starter (see [`../README.md`](../README.md)).
Before starting the app, write a file into the copy's `static/` folder whose
text contains `acceptance static probe`, and name it in `STATIC_PROBE`. The
suite checks that the app serves it at `/static/<name>`, as it must serve
any file an agent adds; without `STATIC_PROBE` that test fails.

```sh
pip install -r requirements.txt
playwright install chromium
STATIC_PROBE=acceptance-probe.txt BASE_URL=http://127.0.0.1:8000 \
  python -m pytest
```

Start the app with its `start.sh` right before each run. The tests change
"Mobile app" and "Research notes", and they expect the fixture data as it is
in a fresh database. "Website relaunch" is only read.

Every page is opened the same way: load, then wait until the network is
idle, then assert with Playwright's retrying `expect`. Confirmation dialogs
are accepted, and any uncaught script error fails the test.

The suite logs in through the login page once per person and reuses that
session, except where a test checks logging in and out itself.
