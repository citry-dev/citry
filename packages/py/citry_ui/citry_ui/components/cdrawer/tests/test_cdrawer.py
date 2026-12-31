"""Server contract tests for CDrawer."""

from __future__ import annotations

import json
import re

import pytest

import citry_ui
from citry import Citry
from citry_ui.components._dialog_controller import DIALOG_CONTROLLER_RUNTIME_JS


def _app() -> Citry:
    app = Citry(autodiscover=False)
    app.set_mounted_prefix("/citry")
    app.register_library(citry_ui)
    return app


def _render(**kwargs) -> str:
    app = _app()
    slots = kwargs.pop("slots", {"title": "Field note", "default": "Body"})
    return citry_ui.CDrawer(**kwargs, slots=slots).render(citry=app).serialize(deps_strategy="fragment")


def _prepared_occurrence(html: str) -> dict[str, object]:
    script = re.search(
        r'<script\b(?=[^>]*type="application/json")(?=[^>]*data-citry-vue-fragment)[^>]*>(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert script is not None
    manifest = json.loads(script.group(1))["vue"]["prepared"]["manifest"]
    return next(item for item in manifest["occurrences"] if item["id"] == manifest["rootId"])


def test_drawer_renders_native_modal_anatomy_and_logical_configuration() -> None:
    html = _render(
        id="field-note",
        open=True,
        placement="block-end",
        size="lg",
        scroll="drawer",
        slots={
            "title": "Field note",
            "description": "Observation details",
            "default": "Body",
            "actions": "Done",
        },
    )

    occurrence = _prepared_occurrence(html)
    attrs = occurrence["preparedData"]["citryAttrs0"]
    assert attrs["id"] == "field-note"
    # A Python True reaches Vue unchanged; Vue sets the dialog's `open` property.
    assert attrs["open"] is True
    assert attrs["aria-labelledby"] == "field-note-title"
    assert attrs["aria-describedby"] == "field-note-description"
    assert attrs["data-placement"] == "block-end"
    assert attrs["data-size"] == "lg"
    assert attrs["data-scroll"] == "drawer"
    assert "data-citry-ui-part" not in attrs


def test_drawer_slot_data_supplies_owned_relationships() -> None:
    app = _app()
    drawer = citry_ui.CDrawer(
        id="notes",
        slots={
            "activator": lambda activator_attrs: str(activator_attrs),
            "title": "Notes",
            "default": "Body",
            "actions": lambda close_attrs: str(close_attrs),
        },
    )

    html = drawer.render(citry=app).serialize(deps_strategy="fragment")

    assert "data-citry-drawer-trigger" in html
    assert "aria-controls" in html
    assert "data-citry-drawer-close" in html


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("open", "yes"),
        ("dismissible", 1),
        ("placement", "right"),
        ("size", "xl"),
        ("scroll", "surface"),
        ("initial_focus", "first"),
        ("close_label", ""),
        ("id", "bad id"),
    ],
)
def test_drawer_rejects_invalid_server_inputs(name: str, value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        _render(**{name: value})


@pytest.mark.parametrize(
    "attr",
    [
        "id",
        "open",
        "role",
        "aria-hidden",
        "data-placement",
        "v-html",
        "v-if",
        "V-IF",
        "v-for",
        ":open",
        ".open",
        "v-bind:aria-labelledby",
        "V-BIND:role",
        "#default",
        "v-on:close",
    ],
)
def test_drawer_rejects_owned_static_and_dynamic_attrs(attr: str) -> None:
    with pytest.raises(ValueError, match="CDrawer attrs"):
        _render(attrs={attr: "consumer"})


def test_drawer_rejects_python_resolved_vue_directives() -> None:
    # The component names itself and points at the template, rather than
    # leaving a generic compiler error to surface later.
    with pytest.raises(ValueError, match=re.escape("CDrawer attrs cannot contain the Vue directive '@close'")):
        _render(attrs={"@close": "closed = true"})


def test_drawer_attrs_without_vue_syntax_stay_ordinary_attributes() -> None:
    html = _render(attrs={"x-data": "{}", "hx-get": "/notes"})
    assert "x-data" in html
    assert "hx-get" in html


def test_drawer_merges_class_style_and_unrelated_attrs() -> None:
    html = _render(
        class_=["field-drawer", {"is-current": True}],
        style={"--cui-drawer-extent": "31rem"},
        attrs={"data-workflow": "field-note"},
    )

    occurrence = _prepared_occurrence(html)
    attrs = occurrence["preparedData"]["citryAttrs0"]
    assert attrs["class"] == "cui-drawer field-drawer is-current"
    assert "--cui-drawer-extent: 31rem" in attrs["style"]
    assert attrs["data-workflow"] == "field-note"


def test_drawer_uses_the_shared_dialog_controller_enclosing_wait() -> None:
    app = _app()
    drawer = citry_ui.CDrawer(slots={"title": "Notes", "default": "Body"})
    html = drawer.render(citry=app).serialize(deps_strategy="simple")

    # The one enclosingDialogWait copy lives in the shared dialog controller
    # runtime, which this drawer now depends on; CDrawer carries no own copy.
    drawer_js = citry_ui.CDrawer.js
    assert (DIALOG_CONTROLLER_RUNTIME_JS + drawer_js).count("const enclosingDialogWait") == 1
    assert "controllerRuntime.enclosingDialogWait(drawer, attempts)" in drawer_js
    assert html.count("citry-ui:dialog-controller-runtime") >= 1
    assert html.count("CDrawer controller runtime dependency did not load") == 1


def test_drawer_public_types_are_runtime_introspectable() -> None:
    from typing import get_type_hints

    hints = get_type_hints(citry_ui.CDrawer.Kwargs)
    assert hints["placement"] == citry_ui.CDrawerPlacement
    assert hints["size"] == citry_ui.CDrawerSize
    assert hints["scroll"] == citry_ui.CDrawerScroll
