"""Check that the starters share their data model byte for byte.

Every starter is a separate Django project built on the same database, data
and domain rules. shared-files.txt lists the files that hold them; this test
fails when a listed file is missing from a starter or differs between two.

Run from the repository root:

    python -m pytest benchmarks/agent_usage/starters/test_shared_files.py
"""

from __future__ import annotations

from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
STARTERS = [path for path in sorted(HERE.iterdir()) if (path / "start.sh").is_file()]


def _shared_files() -> list[str]:
    lines = (HERE / "shared-files.txt").read_text().splitlines()
    return [line for line in lines if line.strip() and not line.startswith("#")]


SHARED = _shared_files()


def test_list_is_sorted_and_unique() -> None:
    expected = sorted(set(SHARED))
    assert expected == SHARED


def test_there_is_a_starter() -> None:
    assert STARTERS, "no directory with a start.sh next to this test"


@pytest.mark.parametrize("name", SHARED)
def test_file_is_identical_in_every_starter(name: str) -> None:
    missing = [s.name for s in STARTERS if not (s / name).is_file()]
    assert not missing, f"{name} is missing from: {', '.join(missing)}"
    contents = {s.name: (s / name).read_bytes() for s in STARTERS}
    first, *others = STARTERS
    differ = [s.name for s in others if contents[s.name] != contents[first.name]]
    assert not differ, f"{name} differs between {first.name} and {', '.join(differ)}"
