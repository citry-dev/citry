"""
Turn a rendered ``CitryRender`` tree into final HTML, tagging each component's
root element(s) with a ``data-cid-<id>`` marker.

This is the serialize half of the pipeline: rendering builds the
``CitryRender`` tree, and this turns it into a string. Each component's HTML
gets a marker attribute on its root element(s), so the browser can tell which
component rendered which part of the page. When one component's root element is
itself another component, that element carries both markers, e.g.
``<div data-cid-child="" data-cid-parent="">``. When a Vue page hydrates, the
HTML Vue adopts inside its mount host is written separately, from the compiled
render functions (``citry._vue.serialization``), not by these passes.

It works in two passes, and neither pass calls itself, so a deeply nested page
does not run into Python's recursion limit (the same reason the render side uses
a queue):

1. Top-down: for each component, build its own HTML with its child components
   left as ``<template c-render-id="...">`` placeholders, then call
   ``mark_html`` once. In a single scan it splices the markers onto that
   component's root element(s) and splits the HTML around the child
   placeholders, reporting which markers each placeholder received (a
   placeholder at the root inherits the parent's markers; that is how a
   parent's marker reaches a child that is its root element).
2. Bottom-up: join each component's segments back together with each child's
   finished HTML in its placeholder's slot.

See docs/design/component_rendering_defer.md section 6.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from secrets import token_hex
from typing import TYPE_CHECKING, get_args

from citry import _output_policy
from citry._csp_validation import _CspRenderValidator
from citry._javascript_policy import _JavascriptPolicy
from citry._page_ids import PageIdCheck
from citry._page_nonce import CSP_NONCE_SHAPE
from citry._serialization_security import _ScriptSecurityMaterializer
from citry.attrs import format_attrs
from citry.citry_render import (
    _AFTER_RENDER_HOOKS_RENDER_ID,
    _HYDRATING_DEPS_POSITIONS,
    _PRINT_IN_MANY_PLACES_ADVICE,
    CitryRender,
    DepsPosition,
    DepsStrategy,
    Placeholder,
    RenderDecoration,
    RenderFrame,
    SerializedAssetEntry,
    SerializedAssets,
    SerializedRender,
    SerializedSecurity,
    SimpleVueRecord,
)
from citry.ext.dependencies.emission import (
    SEPARATE_ASSET_GROUPS,
    SEPARATE_ASSETS_KEY,
    SERIALIZATION_NOTE_KEYS,
    SeparateAssets,
    separate_asset_pattern,
)
from citry.settings import (
    SecurityCspMode,
    SecurityJavascriptMode,
    SecurityScriptIntegrityMode,
    _validate_security_csp,
    _validate_security_javascript,
    _validate_security_script_integrity,
)
from citry.util.html import LongReferenceSafeParser, escape_to_str
from citry_core.html_transform import mark_html

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from citry._vue.leaf_program import PreparedStaticText
    from citry.citry_render import RenderPart

# The attribute name the placeholders carry, and that mark_html splits the
# HTML around.
_RENDER_ID_ATTR = "c-render-id"


# A root marker written as a full `name="value"` attribute. The marking scan
# (mark_html) only splices bare `name=""` attributes, so valued markers are
# recognized here and spliced by this module instead; see _apply_valued_markers.
_VALUED_MARKER_RE = re.compile(r'^[^\s"\'=<>/]+="[^"<>]*"$')

# The allowed strategy/position values, computed once (get_args walks the
# Literal type, so doing it per serialize would be needless work on a path that
# runs once per page).
_DEPS_STRATEGIES = get_args(DepsStrategy)
_DEPS_POSITIONS = get_args(DepsPosition)
# Matches HTML that starts like a whole document: optional whitespace and a
# byte order mark, optional leading comments, then a doctype or `<html>`.
# The leading comments are read as one span, from the first `<!--` to a
# `-->` that the doctype or `<html>` follows, so the regex engine tries each
# `-->` once and the time grows in step with the length of the HTML. Keep it
# one span: a pattern that matches the comments one at a time lets the
# engine try every way of splitting a run of comments, and the time doubles
# with each comment. Rendered HTML reaches this check when an extension asks
# for it (the Debug extension does), and a comment inside a `<c-for>`
# repeats once per data item.
_DOCUMENT_ROOT_RE = re.compile(
    r"\A\s*(?:\ufeff\s*)?(?:<!--.*-->\s*)?(?:<!doctype\s+html(?:\s[^>]*)?>|<html(?:\s|>))",
    flags=re.IGNORECASE | re.DOTALL,
)
_TEXTAREA_OPEN_RE = re.compile(r"<textarea(?:\s|>)", re.IGNORECASE)

_HTML_VOID_ELEMENTS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)


@dataclass(slots=True)
class _PreparedElementState:
    tag: str
    has_content: bool = False


class _PreparedMarkupTracker(LongReferenceSafeParser):
    """
    Track prepared HTML nesting while materializing a static fallback.

    Prepared Vue values are normally delivered to Vue as VNode data. Static
    fallbacks instead pass through the browser's HTML parser, which drops the
    first LF in a textarea. The tracker lets the serializer distinguish a
    value that is the first textarea content from authored text already
    present in that textarea without changing the prepared value itself.
    """

    # Only the nesting matters here, never an attribute value.
    _reads_attribute_values = False

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.elements: list[_PreparedElementState] = []

    @property
    def current(self) -> _PreparedElementState | None:
        return self.elements[-1] if self.elements else None

    def mark_content(self, text: str) -> None:
        if text and self.current is not None:
            self.current.has_content = True

    def consume(self, markup: str) -> None:
        # Prepared static chunks end at authenticated node boundaries. Flush
        # after each chunk so RCDATA text (which HTMLParser otherwise buffers
        # until ``</textarea>``) is visible before the next prepared value.
        super().feed(markup)
        super().close()

    def should_compensate_textarea_lf(self, value: object) -> bool:
        return (
            isinstance(value, str)
            and value.startswith("\n")
            and self.current is not None
            and self.current.tag == "textarea"
            and not self.current.has_content
        )

    def push_prepared(self, tag: str, *, is_void: bool) -> None:
        if not is_void:
            self.elements.append(_PreparedElementState(tag.casefold()))

    def pop_prepared(self, tag: str) -> None:
        normalized = tag.casefold()
        for index in range(len(self.elements) - 1, -1, -1):
            if self.elements[index].tag == normalized:
                del self.elements[index:]
                return

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ARG002
        self.push_prepared(tag, is_void=tag.casefold() in _HTML_VOID_ELEMENTS)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ARG002
        return

    def handle_endtag(self, tag: str) -> None:
        self.pop_prepared(tag)

    def handle_data(self, data: str) -> None:
        self.mark_content(data)

    def handle_entityref(self, name: str) -> None:  # noqa: ARG002
        self.mark_content("&")

    def handle_charref(self, name: str) -> None:  # noqa: ARG002
        self.mark_content("&")


def _marked_without_children(html: str, markers: list[str]) -> list[str]:
    """
    Mark a leaf's root tags, keeping any `<template c-render-id>` text in place.

    A leaf renders no child components, so a placeholder ``mark_html`` finds
    in it is text an author wrote, such as one inside a ``<textarea>``. Its
    text goes back between the segments, as ``join_frames`` does for an id it
    does not know.
    """
    segments, placeholders = mark_html(html, markers, _RENDER_ID_ATTR)
    parts = [segments[0]]
    for (_child_id, placeholder_html, _added), segment in zip(placeholders, segments[1:], strict=True):
        parts.append(placeholder_html)
        parts.append(segment)
    return parts


def _looks_like_document(html: str) -> bool:
    return _DOCUMENT_ROOT_RE.match(html) is not None


def _serialize_decoration_edge(parts: tuple[object, ...]) -> str:
    from citry._vue.capture import (  # noqa: PLC0415
        PreparedElementClose,
        PreparedElementOpen,
        PreparedTextValue,
        format_prepared_element_attrs,
    )

    output: list[str] = []
    for part in parts:
        if type(part) is PreparedTextValue:
            output.append(escape_to_str(part.value))
        elif type(part) is PreparedElementOpen:
            attrs = list(format_prepared_element_attrs(part))
            suffix = "" if not attrs else " " + " ".join(attrs)
            output.append(f"<{part.tag}{suffix}>")
        elif type(part) is PreparedElementClose:
            output.append(f"</{part.tag}>")
        else:
            raise TypeError(f"unsupported render decoration edge part: {type(part).__name__}")
    return "".join(output)


def _can_skip_vue_document_body(
    render: CitryRender,
    *,
    deps_strategy: DepsStrategy,
    deps_position: DepsPosition,
    security_csp: SecurityCspMode,
    security_javascript: SecurityJavascriptMode,
    security_script_integrity: SecurityScriptIntegrityMode,
    csp_nonce: str | None,
) -> bool:
    """Whether serialize may leave out the root's body content because the Vue host replaces it."""
    if (
        deps_strategy != "document"
        or deps_position not in _HYDRATING_DEPS_POSITIONS
        or security_csp != "off"
        or security_javascript != "allow"
        or security_script_integrity != "off"
        or csp_nonce is not None
    ):
        return False
    component = render.context.component
    if component is None:
        return False
    from citry.ext.dependencies.extension import DependenciesExtension  # noqa: PLC0415

    hooks = component.citry.extensions._extensions_with_hook("on_serialize")
    if any(
        type(hook) is not DependenciesExtension
        or getattr(hook.on_serialize, "__func__", None) is not DependenciesExtension.on_serialize
        or getattr(hook._on_serialize_internal, "__func__", None) is not DependenciesExtension._on_serialize_internal
        for hook in hooks
    ):
        return False

    from citry._vue.capture import (  # noqa: PLC0415
        PreparedElementClose,
        PreparedElementOpen,
        PreparedSourceText,
        PreparedStaticRun,
        PreparedTextValue,
        PreparedTrustedHtmlValue,
        PreparedVerbatimHtml,
    )
    from citry._vue.leaf_program import PreparedLeafProgram  # noqa: PLC0415

    inert_parts = (PreparedSourceText, PreparedStaticRun, PreparedTextValue, PreparedVerbatimHtml)
    document_shell = any(
        isinstance(part, PreparedElementOpen) and part.tag.lower() in {"html", "head", "body"} for part in render.parts
    )

    body_depth = 0
    body_count = 0
    shell_state = "before-html"
    # Ordinary children that simple='vue' records called; they are checked
    # like any other child render below.
    called_children: list[CitryRender] = []
    for part in render.parts:
        if isinstance(part, PreparedElementOpen):
            tag = part.tag.lower()
            if (
                document_shell
                and not body_depth
                and part.tag.lower() != "body"
                and any(attr.name.startswith(("@c-", ":c-", "v-", "@", ":", "#")) for attr in part.attrs)
            ):
                raise ValueError("Interactive Vue bindings are unsupported in the physical document head.")
            if tag == "html":
                if shell_state != "before-html":
                    return False
                shell_state = "in-html"
            elif tag == "head":
                if shell_state != "in-html":
                    return False
                shell_state = "in-head"
            elif tag == "body":
                if shell_state not in {"in-html", "after-head"}:
                    return False
                body_count += 1
                body_depth += 1
                shell_state = "in-body"
        elif isinstance(part, PreparedElementClose):
            tag = part.tag.lower()
            if tag == "head":
                if shell_state != "in-head":
                    return False
                shell_state = "after-head"
            elif tag == "body":
                if shell_state != "in-body":
                    return False
                body_depth -= 1
                if body_depth < 0:
                    return False
                shell_state = "after-body"
            elif tag == "html":
                if shell_state != "after-body":
                    return False
                shell_state = "after-html"
        elif isinstance(part, CitryRender):
            if body_depth != 1:
                return False
        elif isinstance(part, PreparedLeafProgram):
            if body_depth != 1 or not part.fragment.safe_body or part.vue_errors:
                return False
        elif type(part) is SimpleVueRecord:
            if body_depth != 1 or not _simple_vue_record_defers(part, called_children):
                return False
        elif isinstance(part, (Placeholder, PreparedTrustedHtmlValue)) or not isinstance(part, inert_parts):
            return False
    if body_count != 1 or body_depth or shell_state != "after-html":
        return False

    pending = [part for part in render.parts if isinstance(part, CitryRender)]
    pending.extend(called_children)
    while pending:
        child = pending.pop()
        markers = (*child.frame.root_markers, *child.context._get_root_markers())
        if any(not marker.startswith(('data-cid="', "data-citry")) for marker in markers):
            return False
        for part in child.parts:
            if isinstance(part, CitryRender):
                pending.append(part)
            elif isinstance(part, PreparedLeafProgram):
                if not part.fragment.safe_body or part.vue_errors:
                    return False
            elif type(part) is SimpleVueRecord:
                if not _simple_vue_record_defers(part, pending):
                    return False
            elif (
                isinstance(part, (Placeholder, PreparedTrustedHtmlValue))
                or (
                    isinstance(part, (PreparedElementOpen, PreparedElementClose))
                    and part.tag.lower() in {"html", "head", "body"}
                )
                or not isinstance(part, (PreparedElementOpen, PreparedElementClose, *inert_parts))
            ):
                return False
    return True


def _document_shell_parts(parts: list[RenderPart]) -> list[RenderPart]:
    """
    Return a document root's parts without the content of its ``<body>``.

    The caller has run ``_can_skip_vue_document_body``, which accepts only a
    root whose top-level parts open and close exactly one ``<body>``, with
    every component, row and leaf program between them. The body's own tags
    stay, because the Vue shell finds the body by them.
    """
    from citry._vue.capture import PreparedElementClose, PreparedElementOpen  # noqa: PLC0415

    body_open = next(
        index
        for index, part in enumerate(parts)
        if isinstance(part, PreparedElementOpen) and part.tag.lower() == "body"
    )
    body_close = next(
        index
        for index, part in enumerate(parts)
        if isinstance(part, PreparedElementClose) and part.tag.lower() == "body"
    )
    return [*parts[: body_open + 1], *parts[body_close:]]


def _simple_vue_record_defers(record: SimpleVueRecord, pending: list[CitryRender]) -> bool:
    """
    Whether a ``simple='vue'`` occurrence allows the client-mounted body to skip its HTML.

    The occurrence is an evaluated leaf program plus its render ID, so its
    template must pass the same check as a leaf program inside an ordinary
    child. The only marker a record carries is the CSS-variables marker,
    which an ordinary child would refuse, so any marker refuses deferral.
    The children it called must allow deferral too: a called record is
    checked here, and a called ordinary render is added to ``pending`` for
    the caller's own child checks.
    """
    # The record's own properties answer without building the leaf of a
    # row Rust read, so this check never evaluates one.
    if record.root_markers or not record.fragment.safe_body or record.vue_errors:
        return False
    call_children = record.call_children
    if call_children is not None:
        for child in call_children.parts:
            if type(child) is SimpleVueRecord:
                if not _simple_vue_record_defers(child, pending):
                    return False
            elif type(child) is CitryRender:
                pending.append(child)
            else:
                return False
    return True


def _simple_vue_record_frame(record: SimpleVueRecord) -> CitryRender:
    """
    Wrap a ``simple='vue'`` record that called children in a component frame for static output.

    The frame carries the record's render id, class and root markers, so
    pass 1 marks its root elements exactly as it marks an ordinary
    component's. Its only part is the record's leaf, whose static
    materialization yields each called child at its call, where the frame
    builder leaves a placeholder for it or writes it inline.
    """
    from citry.citry_context import CitryContext  # noqa: PLC0415

    return CitryRender(
        parts=[record.leaf],
        context=CitryContext(component=None),
        frame=RenderFrame(
            render_id=record.render_id,
            class_id=record.class_id,
            class_name=type.__getattribute__(record.component_class, "__name__"),
            is_component_root=True,
            root_markers=record.root_markers,
        ),
    )


# One scanned frame: the HTML split around child placeholders (always one more
# segment than placeholders), and per placeholder its id, its own text (with
# any spliced markers), and the markers it received.
_Frame = tuple[list[str], list[tuple[str, str, list[str]]]]

# One render waiting for its frame: (render, plain markers inherited from the
# parent, valued markers inherited from the parent, key, the frames around
# it). Valued markers are the `name="value"` form, threaded separately
# because mark_html cannot splice them (see _apply_valued_markers).
_FrameStackItem = tuple[CitryRender, list[str], list[str], str, "_EnclosingFrames | None"]


_REPEATED_RENDER_MESSAGE = (
    "One rendered output is printed in more than one place on the page, so the components in it would "
    f"appear more than once. {_PRINT_IN_MANY_PLACES_ADVICE}"
)
_SELF_CONTAINING_RENDER_MESSAGE = (
    "This rendered output contains itself, so writing the page would never finish. "
    "Remove the output from its own parts."
)


class _EnclosingFrames:
    """
    One frame and every frame around it, for naming its child frames.

    A component's output can sit inside that same component's output when a
    hook places it there: an ``on_render`` hook that returns
    ``Frame(body=result)``, or an ``on_component_rendered`` hook that wraps
    ``ctx.render`` the same way. The output the hook received and the output
    that replaced it then carry the same render id, so the inner one gets a
    placeholder key of its own, numbered by how many frames around it have
    that id. That output is the component's content passed to the other
    component, as a nested template written in its template would be, so it
    carries no root markers of its own; the replacement around it, which is
    the component's output root, does. Two frames with one render id at the
    same level are the same output placed twice, so their keys collide and
    serialization rejects them.
    """

    __slots__ = ("_built_ids", "_parent", "_render", "_render_id")

    def __init__(self, render: CitryRender, parent: _EnclosingFrames | None, built_ids: set[str]) -> None:
        self._render = render
        self._render_id = render.frame.render_id
        self._parent = parent
        # Render ids of every frame this build pass has reached so far. An id
        # that is not here cannot belong to an enclosing frame, so most
        # children skip the walk up the chain.
        self._built_ids = built_ids
        if self._render_id is not None:
            built_ids.add(self._render_id)

    def encloses(self, render_id: str) -> bool:
        """Whether this frame or one around it has ``render_id``."""
        if render_id not in self._built_ids:
            return False
        frames: _EnclosingFrames | None = self
        while frames is not None:
            if frames._render_id == render_id:
                return True
            frames = frames._parent
        return False

    def child(self, render: CitryRender) -> _EnclosingFrames:
        """Return the chain for the child frame ``render``, inside this one."""
        return _EnclosingFrames(render, self, self._built_ids)

    def child_key(self, render_id: str, part: CitryRender) -> str:
        """
        Return the placeholder key for ``part``, a child frame with ``render_id``.

        The key is the render id, followed by a level number when frames
        around ``part`` already have that id.

        Raises:
            RuntimeError: ``part`` is one of the frames around it, so its
                output contains itself and would never finish.

        """
        if render_id not in self._built_ids:
            return render_id
        level = 0
        frames: _EnclosingFrames | None = self
        while frames is not None:
            if frames._render is part:
                # Each trip round the loop would add a level, so the keys
                # would never collide and serialization would never stop.
                raise RuntimeError(_SELF_CONTAINING_RENDER_MESSAGE)
            if frames._render_id == render_id:
                level += 1
            frames = frames._parent
        return f"{render_id}:inside-itself:{level}" if level else render_id


@dataclass(slots=True)
class _SerializationSession:
    """Mutable, call-local state that freezes into public security metadata."""

    security_csp: SecurityCspMode
    security_javascript: SecurityJavascriptMode
    security_script_integrity: SecurityScriptIntegrityMode
    csp_nonce: str | None
    _script_security: _ScriptSecurityMaterializer | None = field(init=False, default=None)
    _javascript_policy: _JavascriptPolicy | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.security_javascript != "allow":
            self._javascript_policy = _JavascriptPolicy(self.security_javascript)
        if (
            self.security_script_integrity == "citry"
            or self.csp_nonce is not None
            or self.security_csp != "off"
            or self.security_javascript != "allow"
        ):
            materializer_csp = self.security_csp
            if (
                materializer_csp == "off"
                and self.security_javascript != "allow"
                and self.security_script_integrity == "off"
                and self.csp_nonce is None
            ):
                materializer_csp = "warn"
            self._script_security = _ScriptSecurityMaterializer(
                collect_integrity=self.security_script_integrity == "citry",
                csp_nonce=self.csp_nonce,
                csp_mode=materializer_csp,
            )

    @classmethod
    def for_render(
        cls,
        root: CitryRender,
        *,
        csp_nonce: str | None,
        security_csp: SecurityCspMode | None,
        security_javascript: SecurityJavascriptMode | None,
        security_script_integrity: SecurityScriptIntegrityMode | None,
    ) -> _SerializationSession:
        component = root.context.component
        owner_citry = (
            root.owner_citry if root.owner_citry is not None else (component.citry if component is not None else None)
        )
        settings = owner_citry.settings if owner_citry is not None else None
        effective_csp = settings.security_csp if settings is not None else "off"
        effective_javascript = settings.security_javascript if settings is not None else "allow"
        effective_integrity = settings.security_script_integrity if settings is not None else "off"

        if security_csp is not None:
            effective_csp = _validate_security_csp(security_csp)
        if security_javascript is not None:
            effective_javascript = _validate_security_javascript(security_javascript)
        if security_script_integrity is not None:
            effective_integrity = _validate_security_script_integrity(security_script_integrity)
        effective_nonce = _validate_csp_nonce(csp_nonce)

        return cls(
            security_csp=effective_csp,
            security_javascript=effective_javascript,
            security_script_integrity=effective_integrity,
            csp_nonce=effective_nonce,
        )

    def freeze(self) -> SerializedSecurity:
        """Return an immutable, document-order snapshot for the caller."""
        if self._script_security is None:
            return SerializedSecurity()
        return SerializedSecurity(
            scripts=self._script_security.scripts,
            csp_script_hashes=self._script_security.csp_script_hashes,
        )

    def require_implemented_modes(self) -> None:
        """Retained as the phase boundary hook; every public mode is implemented."""


def serialize_render(
    root: CitryRender,
    *,
    deps_strategy: DepsStrategy = "document",
    deps_position: DepsPosition = "smart",
    csp_nonce: str | None = None,
    security_csp: SecurityCspMode | None = None,
    security_javascript: SecurityJavascriptMode | None = None,
    security_script_integrity: SecurityScriptIntegrityMode | None = None,
    ssr: bool | None = None,
) -> str:
    """Compatibility wrapper returning only the serialized HTML string."""
    return serialize_render_result(
        root,
        deps_strategy=deps_strategy,
        deps_position=deps_position,
        csp_nonce=csp_nonce,
        security_csp=security_csp,
        security_javascript=security_javascript,
        security_script_integrity=security_script_integrity,
        ssr=ssr,
    ).html


def serialize_render_result(
    root: CitryRender,
    *,
    deps_strategy: DepsStrategy = "document",
    deps_position: DepsPosition = "smart",
    csp_nonce: str | None = None,
    security_csp: SecurityCspMode | None = None,
    security_javascript: SecurityJavascriptMode | None = None,
    security_script_integrity: SecurityScriptIntegrityMode | None = None,
    ssr: bool | None = None,
) -> SerializedRender:
    """Serialize a render tree and return its HTML and security metadata."""
    # The Vue serialization step leaves notes in the root context's extra for
    # the dependency emitter later in the same call. A CitryRender can be
    # serialized more than once, so each call starts without them: a note
    # left by an earlier interactive call would make a deps_strategy="simple"
    # call leave out every script and stylesheet. An extension's on_serialize
    # hook may also serialize the same render inside this call, so when this
    # call finishes, restore the notes that were there when it started: an
    # outer call is still reading them.
    extra = root.context.extra
    outer_notes = {key: extra.pop(key) for key in SERIALIZATION_NOTE_KEYS if key in extra}
    try:
        return _serialize_render_result(
            root,
            deps_strategy=deps_strategy,
            deps_position=deps_position,
            csp_nonce=csp_nonce,
            security_csp=security_csp,
            security_javascript=security_javascript,
            security_script_integrity=security_script_integrity,
            ssr=ssr,
        )
    finally:
        for key in SERIALIZATION_NOTE_KEYS:
            extra.pop(key, None)
        extra.update(outer_notes)


def _serialize_render_result(
    root: CitryRender,
    *,
    deps_strategy: DepsStrategy,
    deps_position: DepsPosition,
    csp_nonce: str | None,
    security_csp: SecurityCspMode | None,
    security_javascript: SecurityJavascriptMode | None,
    security_script_integrity: SecurityScriptIntegrityMode | None,
    ssr: bool | None,
) -> SerializedRender:
    """
    Serialize a render tree; ``serialize_render_result`` clears and restores
    the per-call notes in ``extra`` around this body.
    """
    if deps_strategy not in _DEPS_STRATEGIES:
        msg = f"Invalid deps_strategy {deps_strategy!r}; must be one of {_DEPS_STRATEGIES}"
        raise ValueError(msg)
    if deps_position not in _DEPS_POSITIONS:
        msg = f"Invalid deps_position {deps_position!r}; must be one of {_DEPS_POSITIONS}"
        raise ValueError(msg)
    if deps_position == "separate" and deps_strategy == "fragment":
        # A fragment already writes its own loader instead of the page's
        # tags and ignores the other positions, so returning its tags apart
        # from the HTML would mean nothing a page could place.
        msg = "deps_position='separate' works with deps_strategy 'document', 'simple' or 'ignore', not 'fragment'"
        raise ValueError(msg)
    if ssr is not None and type(ssr) is not bool:
        raise TypeError("ssr must be a bool or None")
    # With "separate", every tag the extensions write below is wrapped in
    # comments that carry this per-call random value, so the tags can be cut
    # out after the security checks have read the whole page. Data in the
    # page cannot guess the value, so it cannot forge a wrapper.
    separate_notes = SeparateAssets(token_hex(16)) if deps_position == "separate" else None
    if separate_notes is not None:
        root.context.extra[SEPARATE_ASSETS_KEY] = separate_notes
    owner = (
        root.owner_citry
        if root.owner_citry is not None
        else (root.context.component.citry if root.context.component is not None else None)
    )
    effective_ssr = ssr if ssr is not None else (owner.settings.ssr if owner is not None else True)
    session = _SerializationSession.for_render(
        root,
        csp_nonce=csp_nonce,
        security_csp=security_csp,
        security_javascript=security_javascript,
        security_script_integrity=security_script_integrity,
    )
    session.require_implemented_modes()
    csp_validator = None if session.security_csp == "off" else _CspRenderValidator(session.security_csp)
    javascript_policy = session._javascript_policy
    from citry._vue.serialization import (  # noqa: PLC0415
        _HYDRATION_ADMISSION_EXTRA_KEY,
        _record_hydration_page_decline,
        analyze_vue_serialization,
    )

    # A CitryRender can be serialized more than once, so drop the previous
    # call's hydration decision before this call records its own.
    root.context.extra.pop(_HYDRATION_ADMISSION_EXTRA_KEY, None)

    vue_analysis = analyze_vue_serialization(root)
    if javascript_policy is not None:
        javascript_policy.inspect_selected_requirements(vue_analysis.active_policy_requirements)

    vue_required = (
        session.security_javascript not in {"omit", "forbid"}
        and root.render_target == "prepared"
        and bool(vue_analysis.runtime_requirements)
    )
    early_selected_tree = None
    if vue_required and deps_strategy in {"document", "fragment"}:
        early_component = root.context.component
        early_citry = (
            root.owner_citry
            if root.owner_citry is not None
            else (early_component.citry if early_component is not None else None)
        )
        if early_citry is not None:
            from citry._vue.events import precompile_selected_tree_for_serialization  # noqa: PLC0415

            early_selected_tree = precompile_selected_tree_for_serialization(root, early_citry)
    # Hydration needs a document page whose definitions compiled, with the
    # default asset placement (the host check after the hooks relies on it)
    # and no CSP, script security or JavaScript policy. Custom hooks, and which
    # parts of the page Vue can adopt, are checked later from the prepared
    # manifest (prepare_vue_serialization).
    hydration_candidate = (
        effective_ssr
        and vue_required
        and deps_strategy == "document"
        and deps_position in _HYDRATING_DEPS_POSITIONS
        and session.security_csp == "off"
        and session.security_javascript == "allow"
        and session._script_security is None
        and javascript_policy is None
        and owner is not None
        and early_selected_tree is not None
        and early_selected_tree.error is None
    )
    if vue_required and not hydration_candidate:
        # Record which page-wide condition kept the ordinary browser mount,
        # so tests and diagnostics can tell it apart from a declined part.
        if not effective_ssr:
            page_reason = "ssr-disabled"
        elif deps_strategy != "document" or owner is None:
            page_reason = "not-a-document"
        elif deps_position not in _HYDRATING_DEPS_POSITIONS:
            page_reason = "deps-position"
        elif early_selected_tree is None or early_selected_tree.error is not None:
            page_reason = "compile-error"
        else:
            page_reason = "security-policy"
        _record_hydration_page_decline(root, page_reason)
    # Once the Vue runtime is on the page, Vue writes prepared values as node
    # data, so the browser's HTML parser never drops a textarea's first
    # newline and the static fallback compensation below must stay off.
    vue_runtime_installed = vue_required and deps_strategy in {"document", "fragment"}
    # Pass 1 (top-down): build each component's HTML with its children still as
    # placeholders, add its markers, and work out which markers each child
    # inherits. An explicit stack keeps depth off the Python call stack.
    #
    # `frame_by_key` holds each component's scanned frame (children still
    # placeholders), keyed by the component's render id, made unique for
    # output a hook placed inside its own component (see _EnclosingFrames).
    # `order` records the order components were reached, so pass 2 can walk
    # it in reverse (children before parents). The root has no parent and
    # may have no component, so it uses the key "".
    frame_by_key: dict[str, _Frame] = {}
    decorations: dict[str, RenderDecoration] = {}
    order: list[str] = []
    component_classes: dict[str, str] = {}
    root_key = ""

    # Placeholder parts found while building frames: unique placeholder id
    # (the Placeholder.key plus a counter and the private identity below) ->
    # the exact text standing in for it. The text rides the same
    # <template c-render-id> machinery as child components, but nothing fills
    # it during pass 2, so it survives into the joined HTML; the on_serialize
    # hook replaces it there.
    placeholder_map: dict[str, str] = {}
    # A per-serialization identity keeps generated placeholder ids distinct
    # from authored <template c-render-id> elements, even when an author writes
    # the same logical key and occurrence counter. It never reaches final HTML.
    placeholder_nonce = token_hex(16)
    omit_handler_marker = f"data-citry-omit-handler-{token_hex(16)}" if session.security_javascript == "omit" else None

    # With Citry(mode="development"), count the ids each component writes so
    # an id repeated across the page is reported. Production skips it.
    id_check = PageIdCheck() if owner is not None and owner.mode == "development" else None
    # Child render ids whose HTML the browser may never show (a component
    # inside a Vue `v-if` branch, say), so the id check skips them.
    uncounted_ids: set[str] = set()
    # Set when pass 1 left out the contents of the root's <body>; the
    # server_html fallback below then builds the whole page again.
    root_body_skipped = False

    def build_frames(stack: list[_FrameStackItem], *, skip_root_body: bool) -> None:
        nonlocal root_body_skipped
        built_ids: set[str] = set()
        while stack:
            render, inherited, inherited_valued, key, outer_frames = stack.pop()
            component = render.context.component
            render_frame = render.frame
            # Output a hook placed inside its own component's output is that
            # component's content passed to another component, as a nested
            # template is, so it carries no markers of its own (see
            # _EnclosingFrames). Checked before this frame joins the chain.
            inside_itself = (
                render_frame.render_id is not None
                and outer_frames is not None
                and outer_frames.encloses(render_frame.render_id)
            )
            frames = _EnclosingFrames(render, None, built_ids) if outer_frames is None else outer_frames.child(render)
            if render_frame.render_id is not None:
                component_classes[render_frame.render_id] = (
                    render_frame.class_name or render_frame.class_id or "component"
                )
            for part in render.parts:
                if type(part) is SimpleVueRecord:
                    component_classes[part.render_id] = type.__getattribute__(part.component_class, "__name__")

            # A client-mounted or hydrated document replaces everything inside
            # its <body> with the Vue host, so the root's own body content
            # (its markup, simple='vue' rows written directly in it, and its
            # child components) is left out here. Only the document shell
            # around the body is written. A page that declines hydration may
            # still send that content, so server_html builds it when asked.
            frame_parts = render.parts
            if (
                skip_root_body
                and vue_required
                and key == root_key
                and _can_skip_vue_document_body(
                    render,
                    deps_strategy=deps_strategy,
                    deps_position=deps_position,
                    security_csp=session.security_csp,
                    security_javascript=session.security_javascript,
                    security_script_integrity=session.security_script_integrity,
                    csp_nonce=session.csp_nonce,
                )
            ):
                frame_parts = _document_shell_parts(render.parts)
                root_body_skipped = True

            children: list[tuple[CitryRender, str]] = []
            frame = _build_frame(
                render,
                children,
                placeholder_map,
                placeholder_nonce,
                omit_handler_marker,
                frames,
                compensate_textarea_lf=not vue_runtime_installed,
                parts=frame_parts,
            )
            if id_check is not None:
                # The frame holds only this component's own HTML: each child
                # is still a <template> placeholder, so it counts its own ids.
                _add_frame_ids(id_check, render, frame, children, key, uncounted_ids)

            # A render only gets its component's marker when it is that component's
            # root render; a transparent component's output (is_component_root
            # False, e.g. <c-provide>) stays unmarked even when serialized directly.
            # Extensions add per-instance markers (e.g. the CSS-variables hash)
            # under the well-known extra key on the component's own context.
            # A component whose after-render hooks are serializing its own
            # result gets its markers later, on the HTML the hook returns.
            if (
                render_frame.render_id is not None
                and render_frame.is_component_root
                and not inside_itself
                and render_frame.render_id != _AFTER_RENDER_HOOKS_RENDER_ID.get()
            ):
                extension_markers = list(render_frame.root_markers)
                if component is not None:
                    extension_markers.extend(render.context._get_root_markers())
                if session.security_javascript in {"omit", "forbid"}:
                    extension_markers = [
                        marker
                        for marker in extension_markers
                        if not marker.startswith('data-cid="') and not marker.startswith("data-citry")
                    ]
                extension_markers = list(dict.fromkeys(extension_markers))
                own_markers = [f"data-cid-{render_frame.render_id}", *extension_markers]
            else:
                own_markers = []
            # A marker written as a full `name="value"` attribute cannot ride the
            # marking scan (which splices bare `name=""` attributes), so split the
            # valued ones out; they are spliced right after the scan below. Own
            # valued markers come before inherited ones, so the list reads
            # innermost component first.
            root_markers = list(dict.fromkeys([*[marker for marker in own_markers if "=" not in marker], *inherited]))
            valued_markers = [marker for marker in own_markers if "=" in marker] + inherited_valued
            if frame and (root_markers or children):
                segments, placeholders = mark_html(frame, root_markers, _RENDER_ID_ATTR)
            else:
                # Nothing to mark and no placeholders to find (a render with no
                # component and no children, e.g. a manually built CitryRender),
                # or an empty frame: the frame is a single segment as-is.
                segments, placeholders = [frame], []
            if valued_markers and root_markers:
                segments, placeholders = _apply_valued_markers(segments, placeholders, root_markers, valued_markers)

            if key in frame_by_key:
                raise RuntimeError(_REPEATED_RENDER_MESSAGE)
            frame_by_key[key] = (segments, placeholders)
            if isinstance(render, RenderDecoration):
                decorations[key] = render
            order.append(key)
            added_by_child = {child_id: added for child_id, _, added in placeholders}
            for child_render, child_id in children:
                added = added_by_child.get(child_id, [])
                # Valued markers reach a child exactly when the plain markers did:
                # the child's placeholder sat at this component's root.
                stack.append((child_render, added, valued_markers if added else [], child_id, frames))
            # mark_html may have spliced markers onto a Placeholder's template
            # tag (when it sits at a component root); record the exact final
            # text, since that is what the on_serialize hook must find in the
            # joined HTML. Markers spliced onto a placeholder are dropped with
            # it when the hook replaces the text.
            for child_id, placeholder_html, _ in placeholders:
                if child_id in placeholder_map:
                    placeholder_map[child_id] = placeholder_html

    def join_frames() -> str:
        # Pass 2 (bottom-up): join each frame's segments with its children's
        # finished HTML in the placeholder slots. Walking `order` in reverse means
        # a child is finished before its parent needs it. An unknown id (a literal
        # <template c-render-id> a user wrote) keeps its placeholder text as-is.
        finished: dict[str, str] = {}
        for key in reversed(order):
            segments, placeholders = frame_by_key[key]
            parts = [segments[0]]
            for (child_id, placeholder_html, _), segment in zip(placeholders, segments[1:], strict=True):
                parts.append(finished.get(child_id, placeholder_html))
                parts.append(segment)
            body = "".join(parts)
            decoration = decorations.get(key)
            if decoration is not None and not (decoration.omit_around_document and _looks_like_document(body)):
                body = (
                    _serialize_decoration_edge(decoration.opening)
                    + body
                    + _serialize_decoration_edge(decoration.closing)
                )
            finished[key] = body
        return finished[root_key]

    # The id check needs every id the body writes, so a development page
    # builds the whole body; only production skips it.
    build_frames([(root, [], [], root_key, None)], skip_root_body=id_check is None)
    html = join_frames()
    # server_html reads this copy, because `html` is replaced once the
    # on_serialize hooks have run.
    first_html = html

    full_html: list[str] = []

    def server_html() -> str:
        """Return the page with its whole body written, building a skipped body on first use."""
        # Only a page that cannot hydrate asks for this, so the skipped body
        # costs nothing on the pages that hydrate or opt out. The page is
        # built again from the root, exactly as it is when nothing is
        # skipped, so the served bytes match that output. Pass 1 added no
        # placeholders (a page with one never skips its body), so building
        # again cannot renumber them.
        if not full_html:
            if root_body_skipped:
                frame_by_key.clear()
                decorations.clear()
                order.clear()
                build_frames([(root, [], [], root_key, None)], skip_root_body=False)
                full_html.append(join_frames())
            else:
                full_html.append(first_html)
        return full_html[0]

    if id_check is not None:
        id_check.report()

    # Only warn modes remember the page before the hooks; when both
    # validators do, one read of the page serves them.
    pre_extension_check = (
        _output_policy.check_output_html(html, pre_extension=True)
        if (javascript_policy is not None and javascript_policy.mode == "warn")
        or (csp_validator is not None and session.security_csp == "warn")
        else None
    )
    if javascript_policy is not None:
        javascript_policy.validate_pre_extension_html(
            html, component_classes=component_classes, check=pre_extension_check
        )
    if csp_validator is not None:
        csp_validator.validate_pre_extension_html(html, component_classes=component_classes, check=pre_extension_check)

    root_component = root.context.component
    root_citry = (
        root.owner_citry
        if root.owner_citry is not None
        else (root_component.citry if root_component is not None else None)
    )
    # The serialize hook: extensions do whole-page work here, e.g. the
    # dependencies extension places the collected JS/CSS (filling the
    # placeholder texts and the default head/body locations). A render with
    # no component has no Citry instance to reach extensions through, and
    # nothing was collected for it either.
    vue_plan = None
    if root_citry is not None:
        from citry._vue.events import hold_page_assets  # noqa: PLC0415
        from citry._vue.serialization import prepare_vue_serialization  # noqa: PLC0415
        from citry.extension import OnSerializeContext  # noqa: PLC0415

        # Every file this page publishes (its compiled Vue code and styles,
        # its css_data() stylesheets) stays in memory until the page is
        # written, so a later step's publish cannot drop an earlier one the
        # page links or inlines.
        with hold_page_assets(root_citry, root, publish_css_data=deps_strategy != "ignore"):
            vue_plan = prepare_vue_serialization(
                OnSerializeContext(
                    citry=root_citry,
                    context=root.context,
                    selected_render=root,
                    html=html,
                    placeholders=placeholder_map,
                    deps_strategy=deps_strategy,
                    deps_position=deps_position,
                ),
                session._script_security,
                session.security_csp,
                javascript_policy,
                session.security_javascript,
                vue_analysis,
                early_selected_tree=early_selected_tree,
                hydration_candidate=hydration_candidate,
                server_html=server_html,
            )
            html = root_citry.extensions.on_serialize(
                context=root.context,
                selected_render=root,
                html=vue_plan.shell_html if vue_plan is not None else html,
                placeholders=placeholder_map,
                deps_strategy=deps_strategy,
                deps_position=deps_position,
                _script_security=session._script_security,
                _security_csp=session.security_csp,
                _javascript_policy=javascript_policy,
                _security_javascript=session.security_javascript,
            )
            if vue_plan is not None:
                html = vue_plan.finalize(html)

    # A Placeholder is an optional serialize-time insertion point. Extensions
    # replace the exact placeholder text they own; anything left after every
    # hook has run has no value to supply and therefore serializes empty. Keep
    # this in core so the contract also holds for component-less roots and for
    # renders embedded from a different Citry instance whose root does not
    # install the producing extension.
    for placeholder_html in placeholder_map.values():
        html = html.replace(placeholder_html, "")
    script_security = session._script_security
    marker_prefix = script_security.marker_prefix if script_security is not None else ""
    trusted_tag_starts: frozenset[int] = frozenset()
    # Both validators check the same final page, so one read of it serves
    # them. The CSP check reads the page again only when the JavaScript
    # policy removed omit markers from it.
    settled_check = None
    if javascript_policy is not None or csp_validator is not None:
        if script_security is not None:
            trusted_tag_starts = script_security.trusted_tag_starts(html)
        settled_check = _output_policy.check_output_html(
            html,
            csp=csp_validator is not None,
            javascript=javascript_policy.mode if javascript_policy is not None else None,
            marker_prefix=marker_prefix,
            trusted_tag_starts=trusted_tag_starts,
            omit_handler_marker=omit_handler_marker if javascript_policy is not None else None,
        )
    if javascript_policy is not None:
        html = javascript_policy.validate_settled_html(
            html,
            marker_prefix=marker_prefix,
            trusted_tag_starts=trusted_tag_starts,
            component_classes=component_classes,
            omit_handler_marker=omit_handler_marker,
            check=settled_check,
        )
        javascript_policy.report()
    if script_security is not None:
        script_security.require_strict_nonce(deps_strategy=deps_strategy)
    if csp_validator is not None:
        if script_security is not None:
            csp_validator.add_dependency_findings(script_security.csp_findings)
        if settled_check is None or settled_check.html is not html:
            # The omit markers are gone, which moves every tag after them.
            settled_check = None
            trusted_tag_starts = (
                script_security.trusted_tag_starts(html) if script_security is not None else frozenset()
            )
        csp_validator.validate_settled_html(
            html,
            marker_prefix=marker_prefix,
            trusted_tag_starts=trusted_tag_starts,
            component_classes=component_classes,
            check=settled_check,
        )
        csp_validator.report()
    if session._script_security is not None:
        html = session._script_security.finalize(html)

    if separate_notes is None:
        return SerializedRender(html=html, security=session.freeze())
    html, groups = _cut_separate_assets(html, separate_notes)
    return SerializedRender(
        html=html,
        security=session.freeze(),
        runtime_assets=groups["runtime"],
        app_assets=groups["app"],
        component_assets=groups["component"],
    )


def _cut_separate_assets(html: str, notes: SeparateAssets) -> tuple[str, dict[str, SerializedAssets]]:
    """
    Remove the wrapped asset tags from the finished page and group them.

    The tags stayed in the page until now, so the nonce, the integrity
    attributes and the CSP and JavaScript checks treated them exactly as
    the tags ``"smart"`` leaves in place. Cutting them out last keeps that.

    Each wrapper holds the tag's index into ``notes.owners``, which the
    dependency records filled, so each entry's owner comes from Citry's own
    records and never from the tag's text.
    """
    token = notes.token
    found: dict[tuple[str, str], list[SerializedAssetEntry]] = {}

    def take(match: re.Match[str]) -> str:
        class_ids, instance = notes.owners[int(match[3])]
        found.setdefault((match[1], match[2]), []).append(
            SerializedAssetEntry(tag=match[4], class_ids=class_ids, instance=instance)
        )
        return ""

    # The pattern holds this call's token, so Python compiles it anew every
    # time. Skip that cost when no tag was wrapped.
    if notes.owners:
        html = separate_asset_pattern(token).sub(take, html)
    # A wrapper left behind means an extension hook moved, split or edited
    # a tag, so the groups would not match what the checks approved.
    if token in html:
        raise RuntimeError(
            "An extension's on_serialize hook changed an asset tag that deps_position='separate' returns. "
            "Change dependency tags through on_dependencies instead."
        )
    groups: dict[str, SerializedAssets] = {}
    for group in SEPARATE_ASSET_GROUPS:
        css_entries = tuple(found.get((group, "css"), ()))
        js_entries = tuple(found.get((group, "js"), ()))
        groups[group] = SerializedAssets(
            css=tuple(entry.tag for entry in css_entries),
            js=tuple(entry.tag for entry in js_entries),
            css_entries=css_entries,
            js_entries=js_entries,
        )
    return html, groups


def _validate_csp_nonce(value: str | None) -> str | None:
    """Validate the CSP Level 3 base64-value syntax used by nonce sources."""
    if value is None:
        return None
    if type(value) is not str or CSP_NONCE_SHAPE.fullmatch(value) is None:
        raise ValueError(
            "Invalid csp_nonce: expected a non-empty CSP base64 value using letters, digits, '+', '/', '-', '_', "
            "and at most two trailing '=' characters."
        )
    return value


def _apply_valued_markers(
    segments: list[str],
    placeholders: list[tuple[str, str, list[str]]],
    plain_markers: list[str],
    valued_markers: list[str],
) -> tuple[list[str], list[tuple[str, str, list[str]]]]:
    """
    Splice ``name="value"`` root markers next to the plain ones.

    ``mark_html`` splices the plain markers onto every root-level tag as one
    contiguous run of ``name=""`` attributes, and cannot emit an attribute
    with a value. So the valued markers are added here instead: the exact
    text of that run is known (it contains the component's per-render
    ``data-cid-<id>`` marker, so it appears nowhere else), and the valued
    attributes are inserted right after each occurrence. The caller relies on
    that plain run existing: a frame planned for hydration writes no
    ``data-cid-<id>`` marker, so it must not carry valued markers either (the
    hydration walk declines every component with root markers).

    Markers with the same name merge into one attribute whose values are
    space-separated. ``valued_markers`` arrives innermost component first
    (own markers before inherited ones), and the merged value is written
    outermost first, so the innermost component's value is last. The client
    does not use ``data-citry-key`` to resolve instance roots.
    """
    by_name: dict[str, list[str]] = {}
    for marker in valued_markers:
        if not _VALUED_MARKER_RE.match(marker):
            msg = (
                f"Invalid valued root marker {marker!r}: expected the form"
                f' name="value", with no quotes or angle brackets in the value.'
            )
            raise ValueError(msg)
        name, _, quoted = marker.partition("=")
        by_name.setdefault(name, []).append(quoted[1:-1])
    addition = "".join(f' {name}="{" ".join(reversed(values))}"' for name, values in by_name.items())
    splice = "".join(f' {marker}=""' for marker in plain_markers)
    new_segments = [segment.replace(splice, splice + addition) for segment in segments]
    new_placeholders = [
        (child_id, placeholder_html.replace(splice, splice + addition), added)
        for child_id, placeholder_html, added in placeholders
    ]
    return new_segments, new_placeholders


def _append_frame_parts(
    parts: list[RenderPart],
    *,
    render: CitryRender,
    children: list[tuple[CitryRender, str]],
    placeholder_map: dict[str, str],
    placeholder_nonce: str,
    omit_handler_marker: str | None,
    frames: _EnclosingFrames,
    compensate_textarea_lf: bool,
    out: list[str],
) -> None:
    """Append nested content iteratively while preserving child order."""
    if compensate_textarea_lf:
        # The textarea tracking costs a parser pass over the markup, so only
        # a static fallback (no Vue runtime on the page) takes that path.
        _append_frame_parts_with_fallback_tracking(
            parts,
            render=render,
            children=children,
            placeholder_map=placeholder_map,
            placeholder_nonce=placeholder_nonce,
            omit_handler_marker=omit_handler_marker,
            frames=frames,
            out=out,
        )
        return
    stack: list[Iterator[RenderPart]] = [iter(parts)]
    while stack:
        try:
            part = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(part, str):
            out.append(part)
        elif isinstance(part, RenderDecoration):
            part_frame = part.frame
            decoration_id = (
                frames.child_key(part_frame.render_id, part)
                if part_frame.is_component_root
                and part_frame.render_id is not None
                and part_frame.render_id != render.frame.render_id
                else f"decoration:{id(part)}:{len(children)}"
            )
            out.append(f'<template c-render-id="{decoration_id}"></template>')
            children.append((part, decoration_id))
        elif isinstance(part, CitryRender):
            part_frame = part.frame
            if (
                part_frame.is_component_root
                and part_frame.render_id is not None
                and part_frame.render_id != render.frame.render_id
            ):
                # Another component's whole output: leave a placeholder for pass 2.
                child_key = frames.child_key(part_frame.render_id, part)
                out.append(f'<template c-render-id="{child_key}"></template>')
                children.append((part, child_key))
            else:
                # Interior content joins this frame and may be nested beyond
                # Python's recursion limit.
                stack.append(iter(part.parts))
        elif isinstance(part, SimpleVueRecord):
            if part.call_children is not None:
                # A record that called child components writes them through
                # their own frames, like an ordinary component does, so it
                # gets a frame of its own (see _simple_vue_record_frame).
                out.append(f'<template c-render-id="{part.render_id}"></template>')
                children.append((_simple_vue_record_frame(part), part.render_id))
                continue
            row_segments = part.leaf.row_html_segments
            if row_segments is not None:
                # Reading row_html_segments writes this row's HTML from its
                # recorded values, cut where mark_html would put root
                # attributes, so joining the pieces with the markers gives the
                # same bytes without rebuilding the row's HTML and scanning it
                # for marker positions, as the path below does. Every output
                # that builds the row's frame gets here, including fragments
                # and client-mounted pages that are not a full HTML document,
                # which drop the HTML later.
                root_attributes = f' data-cid-{part.render_id}=""' + "".join(
                    f' {marker}=""' for marker in part.root_markers
                )
                out.append(root_attributes.join(row_segments))
                continue
            from citry._vue.leaf_program import static_leaf_parts  # noqa: PLC0415

            rendered_parts = static_leaf_parts(part.leaf)
            markers = [f"data-cid-{part.render_id}", *part.root_markers]
            out.extend(_marked_without_children("".join(rendered_parts), markers))
        elif isinstance(part, Placeholder):
            # Each occurrence needs its own identity for serialization hooks.
            placeholder_id = f"{part.key}:{len(placeholder_map) + 1}:{placeholder_nonce}"
            text = f'<template c-render-id="{placeholder_id}"></template>'
            placeholder_map[placeholder_id] = text
            out.append(text)
        else:
            from citry._vue.capture import (  # noqa: PLC0415
                PreparedDynamicElementClose,
                PreparedDynamicElementOpen,
                PreparedElementClose,
                PreparedElementOpen,
                PreparedSourceText,
                PreparedStaticRun,
                PreparedTextValue,
                PreparedTrustedHtmlValue,
                PreparedVerbatimHtml,
            )
            from citry._vue.leaf_program import (  # noqa: PLC0415
                PreparedLeafProgram,
                static_leaf_parts_with_children,
                typed_leaf_parts,
            )

            if isinstance(part, PreparedLeafProgram):
                leaf_parts = (
                    typed_leaf_parts(part)
                    if omit_handler_marker is not None
                    else static_leaf_parts_with_children(part)
                )
                stack.append(iter(leaf_parts))
                continue

            if isinstance(part, PreparedDynamicElementOpen):
                formatted = str(format_attrs(part.attrs))
                suffix = f" {formatted}" if formatted else ""
                # A selected void tag stays compact (``<br/>``), as the static
                # ``<c-element is="br" />`` spelling compiles to.
                out.append(f"<{part.tag}{suffix}{'/>' if part.is_void else '>'}")
                continue
            if isinstance(part, PreparedDynamicElementClose):
                out.append(f"</{part.tag}>")
                continue

            if isinstance(part, PreparedSourceText):
                out.append(part.text)
                continue
            if isinstance(part, PreparedStaticRun):
                out.append(part.html)
                continue
            if isinstance(part, PreparedTextValue):
                out.append(escape_to_str(part.value))
                continue
            if isinstance(part, PreparedTrustedHtmlValue):
                out.append(part.html)
                continue
            if isinstance(part, PreparedVerbatimHtml):
                out.append(part.html)
                continue
            if isinstance(part, PreparedElementOpen):
                from citry._vue.capture import format_prepared_element_attrs  # noqa: PLC0415

                rendered_attrs = list(format_prepared_element_attrs(part))
                if omit_handler_marker is not None and (
                    part.event_bindings
                    or part.poll_bindings
                    or part.runtime_event_bindings
                    or part.runtime_poll_bindings
                ):
                    rendered_attrs.append(omit_handler_marker)
                suffix = "" if not rendered_attrs else " " + " ".join(rendered_attrs)
                # The prepared compiler emits an explicit close part for
                # non-void self-closing syntax (including SVG). Only authored
                # void ``<img/>``-style tags keep the slash here.
                ending = "/>" if part.is_void and part.is_self_closing else ">"
                out.append(f"<{part.tag}{suffix}{ending}")
                continue
            if isinstance(part, PreparedElementClose):
                out.append(f"</{part.tag}>")
                continue
            # A DeferredComponent or a call run's row (_DeferredRunRow) here
            # means render() never resolved it; both raise the same error.
            msg = "unresolved DeferredComponent at serialize(); render() must process the queue first"
            raise RuntimeError(msg)


def _append_frame_parts_with_fallback_tracking(
    parts: list[RenderPart],
    *,
    render: CitryRender,
    children: list[tuple[CitryRender, str]],
    placeholder_map: dict[str, str],
    placeholder_nonce: str,
    omit_handler_marker: str | None,
    frames: _EnclosingFrames,
    out: list[str],
) -> None:
    """
    Append nested content like ``_append_frame_parts`` for a static fallback.

    The browser's HTML parser drops the first newline inside a textarea. A
    prepared value that starts the textarea's content therefore gets one extra
    newline in front, so the page shows the value exactly. The tracker follows
    the element nesting to tell that value apart from authored text already
    written into the same textarea.
    """
    stack: list[Iterator[RenderPart | PreparedStaticText]] = [iter(parts)]
    tracker: _PreparedMarkupTracker | None = None

    def activate_tracker(markup: str) -> _PreparedMarkupTracker | None:
        # Start tracking at the first textarea, so a frame without one never
        # pays for the parser.
        nonlocal tracker
        if tracker is None and _TEXTAREA_OPEN_RE.search(markup):
            tracker = _PreparedMarkupTracker()
        return tracker

    def activate_for_element(tag: str) -> _PreparedMarkupTracker | None:
        nonlocal tracker
        if tracker is None and tag.casefold() == "textarea":
            tracker = _PreparedMarkupTracker()
        return tracker

    def consume_markup(markup: str) -> None:
        active = activate_tracker(markup)
        if active is not None:
            active.consume(markup)

    while stack:
        try:
            part = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(part, str):
            out.append(part)
            consume_markup(part)
        elif isinstance(part, RenderDecoration):
            part_frame = part.frame
            decoration_id = (
                frames.child_key(part_frame.render_id, part)
                if part_frame.is_component_root
                and part_frame.render_id is not None
                and part_frame.render_id != render.frame.render_id
                else f"decoration:{id(part)}:{len(children)}"
            )
            out.append(f'<template c-render-id="{decoration_id}"></template>')
            children.append((part, decoration_id))
        elif isinstance(part, CitryRender):
            part_frame = part.frame
            if (
                part_frame.is_component_root
                and part_frame.render_id is not None
                and part_frame.render_id != render.frame.render_id
            ):
                # Another component's whole output: leave a placeholder for pass 2.
                child_key = frames.child_key(part_frame.render_id, part)
                out.append(f'<template c-render-id="{child_key}"></template>')
                children.append((part, child_key))
            else:
                # Interior content joins this frame and may be nested beyond
                # Python's recursion limit.
                stack.append(iter(part.parts))
        elif isinstance(part, SimpleVueRecord):
            if part.call_children is not None:
                # A record that called child components writes them through
                # their own frames, like an ordinary component does, so it
                # gets a frame of its own (see _simple_vue_record_frame).
                out.append(f'<template c-render-id="{part.render_id}"></template>')
                children.append((_simple_vue_record_frame(part), part.render_id))
                continue
            row_segments = part.leaf.row_html_segments
            if row_segments is not None:
                # Reading row_html_segments writes this row's HTML from its
                # recorded values, cut where mark_html would put root
                # attributes, so joining the pieces with the markers gives the
                # same bytes without rebuilding the row's HTML and scanning it
                # for marker positions, as the path below does. Every output
                # that builds the row's frame gets here, including fragments
                # and client-mounted pages that are not a full HTML document,
                # which drop the HTML later.
                root_attributes = f' data-cid-{part.render_id}=""' + "".join(
                    f' {marker}=""' for marker in part.root_markers
                )
                row_html = root_attributes.join(row_segments)
                out.append(row_html)
                consume_markup(row_html)
                continue
            from citry._vue.leaf_program import static_leaf_parts  # noqa: PLC0415

            rendered_parts = static_leaf_parts(part.leaf)
            markers = [f"data-cid-{part.render_id}", *part.root_markers]
            marked_parts = _marked_without_children("".join(rendered_parts), markers)
            out.extend(marked_parts)
            for marked in marked_parts:
                consume_markup(marked)
        elif isinstance(part, Placeholder):
            # Each occurrence needs its own identity for serialization hooks.
            placeholder_id = f"{part.key}:{len(placeholder_map) + 1}:{placeholder_nonce}"
            text = f'<template c-render-id="{placeholder_id}"></template>'
            placeholder_map[placeholder_id] = text
            out.append(text)
        else:
            from citry._vue.capture import (  # noqa: PLC0415
                PreparedDynamicElementClose,
                PreparedDynamicElementOpen,
                PreparedElementClose,
                PreparedElementOpen,
                PreparedSourceText,
                PreparedStaticRun,
                PreparedTextValue,
                PreparedTrustedHtmlValue,
                PreparedVerbatimHtml,
            )
            from citry._vue.leaf_program import (  # noqa: PLC0415
                PreparedLeafProgram,
                PreparedStaticText,
                static_leaf_parts_with_children,
                typed_leaf_parts,
            )

            if isinstance(part, PreparedLeafProgram):
                if tracker is None:
                    activate_tracker(part.fragment.template)
                leaf_parts: Sequence[RenderPart | PreparedStaticText]
                if omit_handler_marker is not None:
                    leaf_parts = typed_leaf_parts(part)
                else:
                    # With a textarea in view, keep each dynamic text value
                    # marked so the branch below can compensate its newline.
                    leaf_parts = static_leaf_parts_with_children(part, preserve_dynamic_text=tracker is not None)
                stack.append(iter(leaf_parts))
                continue

            if isinstance(part, PreparedDynamicElementOpen):
                formatted = str(format_attrs(part.attrs))
                suffix = f" {formatted}" if formatted else ""
                # A selected void tag stays compact (``<br/>``), as the static
                # ``<c-element is="br" />`` spelling compiles to.
                out.append(f"<{part.tag}{suffix}{'/>' if part.is_void else '>'}")
                activate_for_element(part.tag)
                if tracker is not None:
                    tracker.push_prepared(part.tag, is_void=part.is_void)
                continue
            if isinstance(part, PreparedDynamicElementClose):
                out.append(f"</{part.tag}>")
                if tracker is not None:
                    tracker.pop_prepared(part.tag)
                continue

            if isinstance(part, PreparedSourceText):
                out.append(part.text)
                consume_markup(part.text)
                continue
            if isinstance(part, PreparedStaticRun):
                out.append(part.html)
                consume_markup(part.html)
                continue
            if isinstance(part, PreparedTextValue):
                escaped = escape_to_str(part.value)
                if tracker is not None and tracker.should_compensate_textarea_lf(part.value):
                    out.append("\n")
                out.append(escaped)
                if tracker is not None:
                    tracker.mark_content(escaped)
                continue
            if isinstance(part, PreparedStaticText):
                # The leaf serializer marks dynamic text only for this static
                # fallback pass. Keep that private marker out of the public
                # prepared render data.
                text = part.text
                if tracker is not None and tracker.should_compensate_textarea_lf(text):
                    out.append("\n")
                out.append(text)
                if tracker is not None:
                    tracker.mark_content(text)
                continue
            if isinstance(part, PreparedTrustedHtmlValue):
                out.append(part.html)
                consume_markup(part.html)
                continue
            if isinstance(part, PreparedVerbatimHtml):
                out.append(part.html)
                consume_markup(part.html)
                continue
            if isinstance(part, PreparedElementOpen):
                from citry._vue.capture import format_prepared_element_attrs  # noqa: PLC0415

                rendered_attrs = list(format_prepared_element_attrs(part))
                if omit_handler_marker is not None and (
                    part.event_bindings
                    or part.poll_bindings
                    or part.runtime_event_bindings
                    or part.runtime_poll_bindings
                ):
                    rendered_attrs.append(omit_handler_marker)
                suffix = "" if not rendered_attrs else " " + " ".join(rendered_attrs)
                # The prepared compiler emits an explicit close part for
                # non-void self-closing syntax (including SVG). Only authored
                # void ``<img/>``-style tags keep the slash here.
                ending = "/>" if part.is_void and part.is_self_closing else ">"
                out.append(f"<{part.tag}{suffix}{ending}")
                activate_for_element(part.tag)
                if tracker is not None:
                    tracker.push_prepared(part.tag, is_void=part.is_void)
                continue
            if isinstance(part, PreparedElementClose):
                out.append(f"</{part.tag}>")
                if tracker is not None:
                    tracker.pop_prepared(part.tag)
                continue
            # A DeferredComponent or a call run's row (_DeferredRunRow) here
            # means render() never resolved it; both raise the same error.
            msg = "unresolved DeferredComponent at serialize(); render() must process the queue first"
            raise RuntimeError(msg)


def _add_frame_ids(
    id_check: PageIdCheck,
    render: CitryRender,
    frame: str,
    children: list[tuple[CitryRender, str]],
    key: str,
    uncounted_ids: set[str],
) -> None:
    """
    Count the ids in one component's own HTML, naming the component and its template.

    A frame the browser may never show passes that on to all its children
    instead of counting; otherwise the frame's own uncounted children are
    added to ``uncounted_ids``.
    """
    if key in uncounted_ids:
        uncounted_ids.update(child_id for _, child_id in children)
        return
    render_frame = render.frame
    name = render_frame.class_name or render_frame.class_id or "the page"
    template_record = render.context.template_record
    uncounted_ids.update(id_check.add(frame, name, template_record.origin if template_record is not None else None))


def _build_frame(
    render: CitryRender,
    children: list[tuple[CitryRender, str]],
    placeholder_map: dict[str, str],
    placeholder_nonce: str,
    omit_handler_marker: str | None,
    frames: _EnclosingFrames,
    *,
    compensate_textarea_lf: bool,
    parts: list[RenderPart] | None = None,
) -> str:
    """
    Join one component's parts into an HTML string.

    Plain text passes through. A nested render that is another component's
    completed root render (``is_component_root``) is a child component: it
    becomes a ``<template c-render-id="...">`` placeholder, recorded in
    ``children`` for pass 2 to fill in. A ``Placeholder`` part (a spot an
    extension fills at serialize time, e.g. ``<c-js>``) becomes the same kind
    of template tag under a unique id recorded in ``placeholder_map``; pass 2
    keeps its text, and the ``on_serialize`` hook replaces it in the joined
    HTML. Every other nested render joins in directly:
    ``<c-if>``/``<c-for>`` blocks and nested templates (same component), and
    slot-fill content (which carries the context of the component that
    *wrote* the fill, but renders as part of this frame). The explicit
    stack also handles deeply nested interior content.

    ``parts`` replaces ``render.parts`` when the caller writes only some of
    them, such as a document's shell without its body content.
    """
    out: list[str] = []
    _append_frame_parts(
        render.parts if parts is None else parts,
        render=render,
        children=children,
        placeholder_map=placeholder_map,
        placeholder_nonce=placeholder_nonce,
        omit_handler_marker=omit_handler_marker,
        frames=frames,
        compensate_textarea_lf=compensate_textarea_lf,
        out=out,
    )
    return "".join(out)
