"""
``deps_position="separate"``: the serialized HTML without its asset tags, and the tags in three groups.

A host that puts several Citry renders on one page (citry-django renders each
interactive region as its own Vue app) asks for the tags apart from the HTML,
so it can write each shared tag once. These tests lock three promises: the
returned tags are exactly the tags ``"smart"`` would have inserted, with the
same nonce, integrity and security results; each tag lands in the right group;
and Vue hydrates the HTML as it does with ``"smart"``. They also lock the
``CitryRender.needs_browser_runtime()`` check, the rule that a child
component's render may be serialized as its own Vue app before its parent,
how ``combine_assets()`` writes the tags of several renders once, and the
entries that name the components behind each tag.
"""

import re
import warnings

import pytest

from citry import (
    Citry,
    CitryRender,
    Component,
    Extension,
    Markup,
    OutsideSlotContentError,
    SerializedAssetEntry,
    SerializedAssets,
    SerializedRender,
    combine_assets,
)
from citry._vue.serialization import hydration_admission
from citry.ext.dependencies.types import Script, Style

_NONCE = "cmVxdWVzdE5vbmNl"
_GROUPS = ("runtime_assets", "app_assets", "component_assets")


def _engine(**settings: object) -> Citry:
    engine = Citry(autodiscover=False, **settings)  # type: ignore[arg-type]
    # Mounted routes give the runtime and the component files real URLs,
    # which is how a web app serves them.
    engine.set_mounted_prefix("/citry")
    return engine


def _widgets(engine: Citry) -> tuple[type[Component], type[Component]]:
    """Return an interactive component and a static one it uses."""

    class Badge(Component):
        citry = engine
        template = """
<span class="badge">b</span>
"""
        css = """
.badge { color: red; }
"""

    class Widget(Component):
        citry = engine
        template = """
<div class="w"><c-Badge /><button @click="n++">{{ label }}</button></div>
"""
        js = """
$component({data() { return {n: 0}; }});
"""
        css = """
.w { color: blue; }
"""

        def template_data(self, kwargs: object, slots: object) -> dict[str, object]:
            return {"label": "hi"}

    return Widget, Badge


def _all_tags(result: SerializedRender) -> list[str]:
    return [tag for group in _GROUPS for tag in (*getattr(result, group).css, *getattr(result, group).js)]


def _is_preload(tag: str) -> bool:
    return tag.startswith('<link rel="preload"')


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"csp_nonce": _NONCE},
        {"csp_nonce": _NONCE, "security_script_integrity": "citry"},
        {"csp_nonce": _NONCE, "security_csp": "strict"},
    ],
    ids=["default", "nonce", "integrity", "strict-csp"],
)
def test_returned_tags_are_the_tags_smart_inserts(options: dict[str, str]) -> None:
    widget, _ = _widgets(_engine())
    rendered = widget().render()
    # Later calls on the same render keep its Vue app id, so the two outputs
    # can be compared byte for byte.
    smart = rendered.serialize_result(**options)  # type: ignore[arg-type]
    separate = rendered.serialize_result(deps_position="separate", **options)  # type: ignore[arg-type]

    remaining = smart.html
    for tag in _all_tags(separate):
        if _is_preload(tag):
            # The island has no <head>, so "smart" writes no preload hints;
            # "separate" hands them over for the host's own <head>.
            continue
        assert remaining.count(tag) == 1, tag[:200]
        remaining = remaining.replace(tag, "", 1)
    assert remaining == separate.html
    assert separate.security == smart.security
    assert "<script" not in separate.html
    assert "<link" not in separate.html
    if "csp_nonce" in options:
        for tag in _all_tags(separate):
            assert f'nonce="{_NONCE}"' in tag, tag[:200]
    if "security_script_integrity" in options:
        assert separate.security.csp_script_hashes
        assert separate.security.scripts


def test_each_tag_lands_in_its_group() -> None:
    widget, _ = _widgets(_engine())
    result = widget().render().serialize_result(deps_position="separate")
    app_id = re.search(r'<div id="citry-vue-([0-9a-f]+)"', result.html)
    assert app_id is not None

    runtime = result.runtime_assets
    assert len(runtime.js) == 1
    assert re.match(r'<script src="/citry/citry\.[0-9a-f]+\.js" integrity="sha384-', runtime.js[0])
    assert runtime.css
    assert all(_is_preload(tag) for tag in runtime.css)

    app = result.app_assets
    # One stylesheet per component, each naming this app, so the runtime
    # adopts the link instead of loading the file again.
    assert len(app.css) == 2
    assert all(f'data-citry-vue-style-app="{app_id[1]}"' in tag for tag in app.css)
    assert all(' integrity="sha256-' in tag for tag in app.css)
    assert [tag.split(">", 1)[0] + ">" for tag in app.js] == [
        f'<script type="application/json" data-citry-vue-document="{app_id[1]}">',
        '<script type="module">',
    ]
    assert result.component_assets == SerializedAssets()


@pytest.mark.parametrize("mounted", [True, False])
def test_each_stylesheet_tag_names_its_one_app(mounted: bool) -> None:
    # The runtime lets a host list several app ids in one tag's
    # data-citry-vue-style-app, but Citry itself writes one render's tags, so
    # each names exactly the one app, as every 1.x release has written it.
    engine = _engine() if mounted else Citry(autodiscover=False)
    widget, _ = _widgets(engine)
    outputs = [widget().render().serialize()]
    if mounted:
        separate = widget().render().serialize_result(deps_position="separate")
        outputs.append(separate.html + "".join(separate.app_assets.css))
    for html in outputs:
        app_id = re.search(r'<div id="citry-vue-([0-9a-f]{32})"', html)
        assert app_id is not None
        tags = re.findall(r"<(?:link|style)\b[^>]*data-citry-vue-style-app=[^>]*>", html)
        assert len(tags) == 2
        for tag in tags:
            names = re.findall(r' data-citry-vue-style-app="([^"]*)"', tag)
            assert names == [app_id[1]], tag
            if mounted:
                assert re.fullmatch(
                    r'<link data-citry-css-url="(/citry/[^"]+\.css)" data-citry-vue-style-app="[0-9a-f]{32}"'
                    r' rel="stylesheet" integrity="sha256-[^"]+" crossorigin="anonymous" href="\1"/>',
                    tag,
                ), tag
            else:
                assert tag.startswith('<style rel="stylesheet" data-citry-css-url="/assets/'), tag


def test_a_separate_island_hydrates_like_smart() -> None:
    widget, _ = _widgets(_engine())
    rendered = widget().render()
    result = rendered.serialize_result(deps_position="separate")
    admission = hydration_admission(rendered)
    assert admission is not None
    assert (admission.hydrated, admission.reason) == (True, None)
    assert '"hydrate":true' in result.app_assets.js[0]
    # The host holds the HTML Vue adopts, written without Citry's markers.
    assert '<div class="w"><span class="badge">b</span><button>hi</button></div>' in result.html


def test_a_document_keeps_its_placement_tags_empty_and_hydrates() -> None:
    engine = _engine()
    _widgets(engine)

    class Page(Component):
        citry = engine
        template = """
<!doctype html>
<html>
  <head><title>T</title><c-css /></head>
  <body><main><c-Widget /></main><c-js /></body>
</html>
"""

    rendered = Page().render()
    smart = rendered.serialize_result()
    separate = rendered.serialize_result(deps_position="separate")

    assert "<script" not in separate.html
    assert "<link" not in separate.html
    assert "<head><title>T</title></head>" in separate.html
    admission = hydration_admission(rendered)
    assert admission is not None
    assert admission.hydrated
    # In a document "smart" writes the hints into <head> too, so every
    # returned tag was in the "smart" page.
    remaining = smart.html
    for tag in _all_tags(separate):
        assert remaining.count(tag) == 1, tag[:200]
        remaining = remaining.replace(tag, "", 1)
    assert remaining == separate.html


@pytest.mark.parametrize("strategy", ["document", "simple"])
def test_a_page_without_vue_returns_component_tags(strategy: str) -> None:
    engine = _engine()
    _widgets(engine)

    class Static(Component):
        citry = engine
        template = """
<p><c-Badge /></p>
"""

        class Dependencies:
            js = [Script(url="https://cdn.example.com/lib.js")]
            css = {"all": [Style(url="https://cdn.example.com/lib.css")]}

    rendered = Static().render()
    smart = rendered.serialize(deps_strategy=strategy)  # type: ignore[arg-type]
    result = rendered.serialize_result(deps_strategy=strategy, deps_position="separate")  # type: ignore[arg-type]

    assert result.runtime_assets == SerializedAssets()
    assert result.app_assets == SerializedAssets()
    css, js = result.component_assets.css, result.component_assets.js
    assert [tag.split(" ", 1)[0] for tag in css] == ["<link", "<style"]
    assert "lib.css" in css[0]
    assert ".badge { color: red; }" in css[1]
    assert js == ('<script src="https://cdn.example.com/lib.js"></script>',)
    remaining = smart
    for tag in (*css, *js):
        remaining = remaining.replace(tag, "", 1)
    assert remaining == result.html


def test_serialize_returns_the_html_without_tags() -> None:
    widget, _ = _widgets(_engine())
    html = widget().render().serialize(deps_position="separate")
    assert html.startswith('<div id="citry-vue-')
    assert "<script" not in html


def test_ignore_returns_no_tags() -> None:
    _, badge = _widgets(_engine())
    result = badge().render().serialize_result(deps_strategy="ignore", deps_position="separate")
    assert all(getattr(result, group) == SerializedAssets() for group in _GROUPS)
    assert "<style" not in result.html


def test_fragment_refuses_separate() -> None:
    widget, _ = _widgets(_engine())
    with pytest.raises(ValueError, match="deps_position='separate'"):
        widget().render().serialize_result(deps_strategy="fragment", deps_position="separate")


def test_other_positions_leave_the_asset_fields_empty() -> None:
    widget, _ = _widgets(_engine())
    result = widget().render().serialize_result()
    assert all(getattr(result, group) == SerializedAssets() for group in _GROUPS)


def test_two_islands_share_identical_runtime_tags() -> None:
    widget, _ = _widgets(_engine())
    first = widget().render().serialize_result(deps_position="separate")
    second = widget().render().serialize_result(deps_position="separate")
    # A page that keeps the first of identical tags ends up with one runtime.
    assert first.runtime_assets == second.runtime_assets
    # Every app keeps its own stylesheet links and start script.
    assert set(first.app_assets.css).isdisjoint(second.app_assets.css)
    assert set(first.app_assets.js).isdisjoint(second.app_assets.js)


def test_strict_csp_rejects_the_same_output_with_separate() -> None:
    engine = _engine(security_csp="strict")

    class Inline(Component):
        citry = engine
        template = """
<p>x</p>
"""
        css = """
p { color: red; }
"""

    # Without a nonce the inline <style> breaks a strict CSP in either position.
    with pytest.raises(ValueError, match="csp_nonce"):
        Inline().render().serialize_result()
    with pytest.raises(ValueError, match="csp_nonce"):
        Inline().render().serialize_result(deps_position="separate")


def test_javascript_warn_reports_the_same_findings() -> None:
    engine = _engine(security_javascript="warn")
    widget, _ = _widgets(engine)

    def findings(position: str) -> list[str]:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            widget().render().serialize_result(deps_position=position)  # type: ignore[arg-type]
        return [str(item.message) for item in caught]

    smart = findings("smart")
    assert smart
    assert findings("separate") == smart


def test_javascript_omit_returns_no_scripts() -> None:
    widget, _ = _widgets(_engine())
    result = widget().render().serialize_result(deps_position="separate", security_javascript="omit")
    assert not result.runtime_assets.js
    assert not result.app_assets.js
    assert not result.component_assets.js
    assert result.component_assets.css
    assert "<script" not in result.html


def test_a_wrapper_comment_in_trusted_html_stays_in_the_html() -> None:
    engine = _engine()
    # A guessed wrapper cannot carry the per-call random value, so the
    # serializer leaves it in the HTML as ordinary content.
    forged = "<!--citry-asset:0123:runtime:js--><b>kept</b><!--/citry-asset:0123-->"

    class Page(Component):
        citry = engine
        template = """
<div>{{ value }}</div>
"""

        def template_data(self, kwargs: object, slots: object) -> dict[str, object]:
            return {"value": Markup(forged)}  # noqa: S704 - the test supplies its own fixed markup

    result = Page().render().serialize_result(deps_position="separate")
    assert forged in result.html
    assert result.runtime_assets == SerializedAssets()


def test_a_render_without_assets_builds_no_wrapper_pattern(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()

    class Plain(Component):
        citry = engine
        template = """
<span>plain</span>
"""

    def fail(token: str) -> None:
        raise AssertionError("nothing was wrapped, so there is nothing to cut")

    monkeypatch.setattr("citry.serialize.separate_asset_pattern", fail)
    result = Plain().render().serialize_result(deps_position="separate")

    assert "plain</span>" in result.html
    for group in _GROUPS:
        assert getattr(result, group) == SerializedAssets()


def test_a_hook_that_edits_a_returned_tag_is_refused() -> None:
    class Rewrite(Extension):
        name = "rewrite"

        def on_serialize(self, ctx):  # type: ignore[no-untyped-def]
            return ctx.html.replace("<!--/citry-asset:", "<!--/edited:", 1)

    engine = _engine(extensions=[Rewrite])
    _, badge = _widgets(engine)
    with pytest.raises(RuntimeError, match="on_dependencies"):
        badge().render().serialize_result(deps_position="separate")


def test_needs_browser_runtime() -> None:
    engine = _engine()
    widget, badge = _widgets(engine)

    class ScriptOnly(Component):
        citry = engine
        template = """
<p>x</p>
"""
        js = """
$component({});
"""

    class Page(Component):
        citry = engine
        template = """
<main><c-Widget /></main>
"""

    assert widget().render().needs_browser_runtime()
    assert ScriptOnly().render().needs_browser_runtime()
    assert Page().render().needs_browser_runtime()
    assert not badge().render().needs_browser_runtime()


def test_a_child_can_become_its_own_app_before_its_parent_is_serialized() -> None:
    engine = _engine()
    _widgets(engine)

    class List(Component):
        citry = engine
        template = """
<ul><li><c-Widget /></li><li><c-Widget /></li><li><c-Badge /></li></ul>
"""

    rendered = List().render()
    parts_before = list(rendered.parts)
    children = [part for part in rendered.parts if isinstance(part, CitryRender) and part.is_component_root]
    interactive = [child for child in children if child.needs_browser_runtime()]
    assert len(children) == 3
    assert len(interactive) == 2

    islands = [child.serialize_result(deps_position="separate") for child in interactive]
    app_ids = [re.findall(r'<div id="citry-vue-([0-9a-f]+)"', island.html) for island in islands]
    # Each child is its own app, with its own host and its own stylesheets.
    assert all(len(ids) == 1 for ids in app_ids)
    assert app_ids[0] != app_ids[1]
    for island, ids in zip(islands, app_ids, strict=True):
        assert len(island.app_assets.css) == 2
        assert all(f'data-citry-vue-style-app="{ids[0]}"' in tag for tag in island.app_assets.css)

    # The parent's render tree is unchanged, so it still serializes whole.
    assert rendered.parts == parts_before
    parent = rendered.serialize()
    assert parent.count('<div id="citry-vue-') == 1
    assert not any(ids[0] in parent for ids in app_ids)
    assert parent.count('class="badge"') == 3


def test_hook_scripts_on_a_page_without_vue_are_component_tags() -> None:
    class Analytics(Extension):
        name = "analytics"

        def on_dependencies(self, ctx):  # type: ignore[no-untyped-def]
            ctx.early_scripts.append(Script(url="/static/early.js", kind="extra"))
            ctx.scripts.append(Script(url="/static/analytics.js", kind="extra"))

    engine = _engine(extensions=[Analytics])
    _, badge = _widgets(engine)
    result = badge().render().serialize_result(deps_position="separate")
    assert result.component_assets.js == (
        '<script src="/static/early.js"></script>',
        '<script src="/static/analytics.js"></script>',
    )
    assert result.runtime_assets == SerializedAssets()
    assert "<script" not in result.html


def test_without_mounted_routes_citry_code_is_runtime_and_styles_are_app_tags() -> None:
    engine = Citry(autodiscover=False)

    class Widget(Component):
        citry = engine
        template = """
<div class="w"><button @click="n++">hi</button></div>
"""
        js = """
$component({data() { return {n: 0}; }});
"""
        css = """
.w { color: blue; }
"""

    result = Widget().render().serialize_result(deps_position="separate")
    # The inline runtime comes first, then the compiled component code that
    # every app using this component shares.
    assert len(result.runtime_assets.js) >= 2
    assert "Citry interactive runtime" in result.runtime_assets.js[0]
    assert not result.runtime_assets.css
    assert [tag.split(" ", 1)[0] for tag in result.app_assets.css] == ["<style"]
    assert ".w { color: blue; }" in result.app_assets.css[0]
    assert len(result.app_assets.js) == 2
    assert result.component_assets == SerializedAssets()
    assert "<script" not in result.html


def test_javascript_forbid_refuses_the_same_output_with_separate() -> None:
    widget, _ = _widgets(_engine())
    with pytest.raises(ValueError, match="forbid"):
        widget().render().serialize_result(security_javascript="forbid")
    with pytest.raises(ValueError, match="forbid"):
        widget().render().serialize_result(deps_position="separate", security_javascript="forbid")


def test_a_child_with_slot_content_from_outside_cannot_be_its_own_app() -> None:
    engine = _engine()

    class Button(Component):
        citry = engine
        template = """
<button @click="n++">hi<c-slot /></button>
"""
        js = """
$component({data() { return {n: 0}; }});
"""

    class Page(Component):
        citry = engine
        template = """
<main><c-Button>text from the page</c-Button></main>
"""

    rendered = Page().render()
    (child,) = [part for part in rendered.parts if isinstance(part, CitryRender)]
    assert child.needs_browser_runtime()
    # The page wrote the slot content, so a Vue app made from the child
    # alone has no owner for it.
    with pytest.raises(OutsideSlotContentError, match="slot content that a component outside it wrote") as caught:
        child.serialize_result(deps_position="separate")
    # It is a TypeError, so `except TypeError` catches it too.
    assert isinstance(caught.value, TypeError)
    # The parent still serializes whole.
    assert "text from the page" in rendered.serialize()


_STYLE_APP = re.compile(r' data-citry-vue-style-app="([0-9a-f ]+)"')


def test_combine_assets_writes_shared_tags_once_and_one_link_for_every_app() -> None:
    widget, _ = _widgets(_engine())
    results = [widget().render().serialize_result(deps_position="separate", csp_nonce=_NONCE) for _ in range(3)]
    app_ids = [re.search(r'<div id="citry-vue-([0-9a-f]{32})"', result.html)[1] for result in results]  # type: ignore[index]

    # The runtime group is the same for every render, so one copy remains.
    assert combine_assets(result.runtime_assets for result in results) == results[0].runtime_assets
    assert combine_assets(result.component_assets for result in results) == SerializedAssets()

    apps = combine_assets(result.app_assets for result in results)
    # One link per stylesheet file, naming the apps in the order passed, and
    # otherwise the same bytes as each render's own link.
    assert len(apps.css) == len(results[0].app_assets.css) == 2
    for index, tag in enumerate(apps.css):
        assert _STYLE_APP.findall(tag) == [" ".join(app_ids)]
        for result in results:
            assert _STYLE_APP.sub("", tag) == _STYLE_APP.sub("", result.app_assets.css[index])
    # Each app keeps its own data block and start script, in order.
    assert apps.js == tuple(tag for result in results for tag in result.app_assets.js)
    for tag in (*apps.css, *apps.js):
        assert f'nonce="{_NONCE}"' in tag, tag[:200]
    assert all(' integrity="sha256-' in tag for tag in apps.css)

    # Combining again, or in steps, gives the same tags.
    assert combine_assets([apps]) == apps
    assert combine_assets([combine_assets(r.app_assets for r in results[:2]), results[2].app_assets]) == apps


def _link(apps: str, url: str = "/s.css", extra: str = "") -> str:
    return (
        f'<link data-citry-css-url="{url}" data-citry-vue-style-app="{apps}" rel="stylesheet"'
        f' integrity="sha256-x" nonce="n"{extra} href="{url}"/>'
    )


def test_combine_assets_merges_only_tags_that_differ_in_their_apps_alone() -> None:
    a, b, c = "a" * 32, "b" * 32, "c" * 32
    groups = [
        SerializedAssets(css=(_link(a), _link(a, "/t.css"), "<style>x</style>")),
        SerializedAssets(
            css=(
                _link(b, "/t.css"),
                # Another integrity, nonce or attribute is another tag.
                _link(c, extra=' media="print"'),
                _link(c).replace('nonce="n"', 'nonce="m"'),
                "<style>x</style>",
                _link(f"{b} {a}"),
            )
        ),
    ]
    assert combine_assets(groups).css == (
        _link(f"{a} {b}"),
        _link(f"{a} {b}", "/t.css"),
        "<style>x</style>",
        _link(c, extra=' media="print"'),
        _link(c).replace('nonce="n"', 'nonce="m"'),
    )
    assert combine_assets(groups).js == ()
    assert combine_assets([]) == SerializedAssets()


_LOOKS_LIKE_ATTR = "p::after{content:' data-citry-vue-style-app=\"%s\"'}"


@pytest.mark.parametrize(
    ("tag", "other"),
    [
        # Text in a <style> body that looks like the attribute is not read.
        (
            f"<style>{_LOOKS_LIKE_ATTR % ('a' * 32)}</style>",
            f"<style>{_LOOKS_LIKE_ATTR % ('c' * 32)}</style>",
        ),
        # Not an app list the browser runtime accepts.
        (_link("A" * 32), _link("B" * 32)),
        (_link("a" * 31), _link("b" * 31)),
        (_link("a" * 32 + "  " + "b" * 32), _link("c" * 32 + "  " + "b" * 32)),
        (_link("a" * 32 + " " + "a" * 32), _link("c" * 32)),
        (_link("__proto__"), _link("__defineGetter__")),
    ],
)
def test_combine_assets_keeps_tags_it_cannot_read_as_written(tag: str, other: str) -> None:
    combined = combine_assets([SerializedAssets(css=(tag,)), SerializedAssets(css=(other, tag))])
    assert combined.css == (tag, other)


def test_combine_assets_reads_the_app_list_only_from_the_opening_tag() -> None:
    body = _LOOKS_LIKE_ATTR % ("b" * 32)

    def style(apps: str) -> str:
        return f'<style data-citry-vue-style-app="{apps}">{body}</style>'

    combined = combine_assets([SerializedAssets(css=(style("a" * 32),)), SerializedAssets(css=(style("c" * 32),))])
    # The attribute names both apps, and the body is unchanged.
    assert combined.css == (style("a" * 32 + " " + "c" * 32),)


def _entry_tags(assets: SerializedAssets) -> tuple[tuple[str, ...], tuple[str, ...]]:
    return tuple(e.tag for e in assets.css_entries), tuple(e.tag for e in assets.js_entries)


def _shared_widgets(engine: Citry) -> tuple[type[Component], type[Component], type[Component]]:
    """Return two static components that share a file and CSS, and a page holding both."""

    class Card(Component):
        citry = engine
        template = """
<div class="card"></div>
"""
        css = """
.shared { color: red; }
"""

        class Dependencies:
            css = {"all": [Style(url="https://cdn.example.com/lib.css")]}

    class Tile(Component):
        citry = engine
        template = """
<div class="tile" c-style="{'--size': size}"></div>
"""
        css = """
.shared { color: red; }
"""

        class Dependencies:
            css = {"all": [Style(url="https://cdn.example.com/lib.css")]}

        def template_data(self, kwargs: object, slots: object) -> dict[str, object]:
            return {"size": "2px"}

        def css_data(self, kwargs: object, slots: object) -> dict[str, object]:
            return {"accent": "blue"}

    class Board(Component):
        citry = engine
        template = """
<main><c-Card /><c-Tile /></main>
"""

    return Card, Tile, Board


@pytest.mark.parametrize("strategy", ["document", "simple"])
def test_component_entries_name_the_components_from_their_records(strategy: str) -> None:
    engine = _engine()
    card, tile, board = _shared_widgets(engine)
    result = board().render().serialize_result(deps_strategy=strategy, deps_position="separate")  # type: ignore[arg-type]
    group = result.component_assets
    # The entries describe the same tags as the strings, in the same order.
    assert _entry_tags(group) == (group.css, group.js)

    by_tag = {entry.tag: entry for entry in group.css_entries}
    lib = next(tag for tag in by_tag if "lib.css" in tag)
    shared = next(tag for tag in by_tag if ".shared { color: red; }" in tag)
    variables = [tag for tag in by_tag if tag not in (lib, shared)]
    # Both components list the file and the byte-identical CSS, so both
    # entries name both, in the order the page met them.
    assert by_tag[lib] == SerializedAssetEntry(lib, (card.class_id, tile.class_id), instance=False)
    assert by_tag[shared] == SerializedAssetEntry(shared, (card.class_id, tile.class_id), instance=False)
    # The css_data() stylesheet holds one instance's values.
    assert len(variables) == 1
    assert by_tag[variables[0]] == SerializedAssetEntry(variables[0], (tile.class_id,), instance=True)


def test_vue_entries_mark_app_tags_as_one_render_and_name_no_component() -> None:
    widget, _ = _widgets(_engine())
    result = widget().render().serialize_result(deps_position="separate")
    for group in (result.runtime_assets, result.app_assets, result.component_assets):
        assert _entry_tags(group) == (group.css, group.js)
    # Citry's own runtime and preload hints are shared and have no component.
    runtime = result.runtime_assets
    assert all(e.class_ids == () and not e.instance for e in (*runtime.css_entries, *runtime.js_entries))
    # Every tag of the app belongs to this render alone.
    app = result.app_assets
    assert app.css_entries
    assert app.js_entries
    assert all(e.class_ids == () and e.instance for e in (*app.css_entries, *app.js_entries))


def test_entries_without_javascript_name_their_components() -> None:
    engine = _engine()
    card, tile, board = _shared_widgets(engine)
    result = board().render().serialize_result(deps_position="separate", security_javascript="omit")
    group = result.component_assets
    assert _entry_tags(group) == (group.css, group.js)
    assert group.css_entries
    assert all(card.class_id in e.class_ids or tile.class_id in e.class_ids for e in group.css_entries)
    assert sum(e.instance for e in group.css_entries) == 1


def test_a_hook_tag_names_the_component_it_sets_and_counts_as_one_render() -> None:
    class Analytics(Extension):
        name = "analytics"

        def on_dependencies(self, ctx):  # type: ignore[no-untyped-def]
            ctx.scripts.append(Script(url="/static/analytics.js"))
            ctx.scripts.append(Script(url="/static/owned.js", origin_class_id="Named_1"))

    engine = _engine(extensions=[Analytics])
    _, badge = _widgets(engine)
    result = badge().render().serialize_result(deps_position="separate")
    # No record shows a hook's tag is the same on every render, so it is
    # never offered as shareable.
    assert result.component_assets.js_entries == (
        SerializedAssetEntry('<script src="/static/analytics.js"></script>', instance=True),
        SerializedAssetEntry('<script src="/static/owned.js"></script>', ("Named_1",), instance=True),
    )


@pytest.mark.parametrize("strategy", ["document", "simple"])
def test_a_stylesheet_a_hook_rebuilds_is_never_shareable(strategy: str) -> None:
    class Minify(Extension):
        name = "minify"

        def on_dependencies(self, ctx):  # type: ignore[no-untyped-def]
            # A copy with new content and no kind, as a minifier builds it.
            ctx.styles[:] = [
                Style(content=f"/*min*/{style.content}", attrs=dict(style.attrs)) if style.content else style
                for style in ctx.styles
            ]

    engine = _engine(extensions=[Minify])
    *_, board = _shared_widgets(engine)
    result = board().render().serialize_result(deps_strategy=strategy, deps_position="separate")  # type: ignore[arg-type]
    inline = [e for e in result.component_assets.css_entries if e.tag.startswith("<style")]
    assert len(inline) == 2
    # The css_data() sheet lost its kind in the copy; it must still not be
    # reported as shareable.
    assert all(e.instance and e.class_ids == () for e in inline)
    lib = [e for e in result.component_assets.css_entries if "lib.css" in e.tag]
    assert [e.instance for e in lib] == [False]


def test_serializing_again_with_another_position_leaves_no_wrappers() -> None:
    engine = _engine()
    *_, board = _shared_widgets(engine)
    rendered = board().render()
    separate = rendered.serialize_result(deps_position="separate")
    smart = rendered.serialize()
    assert "citry-asset:" not in separate.html
    assert "citry-asset:" not in smart
    assert all(tag in smart for tag in separate.component_assets.css)


def test_owners_come_from_records_not_from_the_tag_text() -> None:
    engine = _engine()

    class Real(Component):
        citry = engine
        template = """
<p>r</p>
"""

        class Dependencies:
            # Attributes and content that look like Citry's own markers and
            # wrapper comments, as a value from data could.
            css = {
                "all": [
                    Style(
                        url="https://cdn.example.com/a.css",
                        attrs={"data-citry-css-class": "Fake_1"},
                    ),
                    Style(content="/* <!--citry-asset:00:component:css:0--> */"),
                ]
            }

    result = Real().render().serialize_result(deps_strategy="simple", deps_position="separate")
    entries = result.component_assets.css_entries
    assert len(entries) == 2
    assert 'data-citry-css-class="Fake_1"' in entries[0].tag
    assert all(entry.class_ids == (Real.class_id,) for entry in entries)
    assert not any(entry.instance for entry in entries)


def test_combine_assets_combines_entries() -> None:
    widget, _ = _widgets(_engine())
    results = [widget().render().serialize_result(deps_position="separate") for _ in range(2)]

    apps = combine_assets(result.app_assets for result in results)
    assert _entry_tags(apps) == (apps.css, apps.js)
    assert all(e.instance for e in (*apps.css_entries, *apps.js_entries))
    runtime = combine_assets(result.runtime_assets for result in results)
    assert runtime == results[0].runtime_assets

    # A merged tag names every component behind the tags it stands for.
    a = SerializedAssetEntry("<link href='/a.css'>", ("A_1",))
    b = SerializedAssetEntry("<link href='/a.css'>", ("B_1", "A_1"), instance=True)
    combined = combine_assets(
        [SerializedAssets(css=(a.tag,), css_entries=(a,)), SerializedAssets(css=(b.tag,), css_entries=(b,))]
    )
    assert combined.css_entries == (SerializedAssetEntry(a.tag, ("A_1", "B_1"), instance=True),)

    # A group without entries leaves the combined group without them, since
    # its tags would have no owner to report.
    bare = combine_assets(
        [SerializedAssets(css=(a.tag,), css_entries=(a,)), SerializedAssets(css=("<style>x</style>",))]
    )
    assert bare.css == (a.tag, "<style>x</style>")
    assert bare.css_entries == ()
    # An empty group has nothing to describe, so it does not drop them.
    kept = combine_assets([SerializedAssets(css=(a.tag,), css_entries=(a,)), SerializedAssets()])
    assert kept.css_entries == (a,)


@pytest.mark.parametrize(
    "fields",
    [
        {"css": ("<a>",), "css_entries": (SerializedAssetEntry("<b>"),)},
        {"js": ("<a>", "<b>"), "js_entries": (SerializedAssetEntry("<a>"),)},
        {"css_entries": (SerializedAssetEntry("<a>"),)},
    ],
    ids=["other-tag", "fewer", "no-tags"],
)
def test_serialized_assets_refuses_entries_for_other_tags(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="_entries must be empty or hold the same tags"):
        SerializedAssets(**fields)  # type: ignore[arg-type]
