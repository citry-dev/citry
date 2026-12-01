"""Every template in the project compiles.

Loading a template parses it, so this catches a broken tag, an unknown
filter, a missing {% load %}, or an inclusion tag called with the wrong
number of arguments, in templates that no other test renders.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.template.loader import get_template

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_ROOTS = [BASE_DIR / "templates", BASE_DIR / "tracker" / "templates"]

TEMPLATES = sorted(
    str(path.relative_to(root))
    for root in TEMPLATE_ROOTS
    for path in root.rglob("*.html")
)


def test_templates_found() -> None:
    assert "base.html" in TEMPLATES
    assert "tracker/project_detail.html" in TEMPLATES


@pytest.mark.parametrize("name", TEMPLATES)
def test_template_loads(name: str) -> None:
    get_template(name)
