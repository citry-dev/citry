"""Fixtures for the starter's own tests.

Every database test starts from fixtures/base.json, the same data start.sh
loads, so tests can refer to the people and projects in spec.md.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from pytest_django import DjangoDbBlocker

from tracker.models import Project

BASE_DIR = Path(__file__).resolve().parent.parent

# Playwright's sync API keeps an event loop running in the test thread, which
# makes Django refuse database calls from later tests as "async". The browser
# tests never touch the database, so the check only gets in the way here.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup: None, django_db_blocker: DjangoDbBlocker) -> None:
    with django_db_blocker.unblock():
        call_command("loaddata", BASE_DIR / "fixtures" / "base.json", verbosity=0)


@pytest.fixture
def owner(db: None) -> User:
    return User.objects.get(username="owner")


@pytest.fixture
def viewer(db: None) -> User:
    return User.objects.get(username="viewer")


@pytest.fixture
def website(db: None) -> Project:
    """Olivia (username `owner`) and Paula own it; Bob and Victor view it."""
    return Project.objects.get(name="Website relaunch")


@pytest.fixture
def research(db: None) -> Project:
    """Olivia is its only owner; Victor views it. It has no tasks."""
    return Project.objects.get(name="Research notes")


# Browser tests -------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def base_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """The app's address for the browser tests.

    Uses BASE_URL when it is set. Otherwise starts the app with start.sh on a
    free port and a throwaway database, as the graders do, and stops it after
    the tests.
    """
    if url := os.environ.get("BASE_URL"):
        yield url.rstrip("/")
        return

    port = _free_port()
    env = {
        **os.environ,
        "PORT": str(port),
        "DJANGO_DB_PATH": str(tmp_path_factory.mktemp("db") / "browser.sqlite3"),
        # start.sh runs "python"; make it this environment's Python.
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
    }
    server = subprocess.Popen(
        ["sh", str(BASE_DIR / "start.sh")],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                urllib.request.urlopen(f"{url}/login/", timeout=1)
                break
            except OSError:
                if server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("start.sh did not serve /login/") from None
                time.sleep(0.25)
        yield url
    finally:
        server.terminate()
        server.wait(timeout=10)
