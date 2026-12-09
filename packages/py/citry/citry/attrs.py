"""
HTML attribute values: class/style normalization, merging, and formatting.

This module is the value layer of the attribute-rendering design
(docs/design/template_html_attrs.md). It knows nothing about templates or nodes; it
only answers "given these attribute values, what HTML attribute string do
they make?". The template-side ``ElementAttrsNode`` and user code in
``template_data()`` both call into it.

The ``class`` and ``style`` attributes accept structured values, following
Vue's ``mergeProps`` semantics (and django-components' port of them):

- ``class``: a plain string, a dict of ``{class_name: enabled_bool}``, or a
  list mixing strings, dicts, and nested lists.
- ``style``: a plain string of inline CSS, a dict of
  ``{css_property: css_value}``, or a list mixing those. Property names are
  written as CSS spells them (kebab-case); values may be strings or numbers.

Semantics carried over from django-components (same author, deliberate
choices, and parity keeps its test suite portable):

- In a ``class`` list, a later falsy dict entry removes a class added
  earlier. (Vue keeps it; this is a documented divergence.)
- In a ``style`` merge, a ``None`` value means "skip, let an earlier value
  stand", while a literal ``False`` removes the property entirely.

All escaping goes through ``citry.util.html`` (markupsafe). Every value is
escaped, ``Markup`` included: ``Markup`` says a string is safe to insert
between tags, while an attribute value is plain text.

HTML attribute identity is ASCII-case-insensitive. Merging therefore treats
``ID`` and ``id`` as one key while preserving the spelling and position of
the first occurrence in emitted markup. This is deliberately an HTML-only
rule; component keyword arguments remain case-sensitive elsewhere.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from typing import Any, Literal, TypeAlias, cast

import wrapt

from citry._i18n_directives import looks_like_i18n_binding
from citry._input_types import _is_django_lazy_text
from citry.util import html as _html
from citry.util.html import Markup, decode_attribute_entities, escape_attribute_value, escape_to_str, exact_str

ClassValue: TypeAlias = "str | Mapping[str, bool] | Sequence[ClassValue]"
"""A ``class`` attribute value: string, ``{class_name: bool}`` dict, or a list of those."""

StyleDict: TypeAlias = Mapping[str, "str | int | float | bool | None"]
"""Inline CSS as a dict. ``None`` skips the entry; ``False`` removes the property."""

StyleValue: TypeAlias = "str | StyleDict | Sequence[StyleValue]"
"""A ``style`` attribute value: inline CSS string, ``StyleDict``, or a list of those."""

_ASCII_LOWER_TRANSLATION = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
# The HTML spec forbids control characters (C0, DEL, C1), whitespace, quotes,
# `>`, `/`, `=` and noncharacters in an attribute name. Citry also refuses `<`,
# the byte-order mark and lone surrogates. The browser splits a name at
# whitespace (a form feed included), `/`, `=` and `>`, so a name with one of
# those would arrive as a different name, or as several.
_INVALID_HTML_ATTR_NAME_CHAR = re.compile(
    r"[\x00-\x20\x7f-\x9f\"'/<=>\ufeff\ud800-\udfff\ufdd0-\ufdef"
    + "".join(rf"\U{plane:04x}fffe\U{plane:04x}ffff" for plane in range(17))
    + "]"
)


# Vue reads a name starting with one of these as a directive or binding:
# `v-if`, `v-bind:x`, `:x`, `.x` (sets a DOM property), `^x` (forces an
# attribute), `@x` (listener) and `#x` (slot).
_VUE_DIRECTIVE_PREFIXES = ("v-", ":", ".", "^", "@", "#")


def is_vue_directive_name(name: str) -> bool:
    """Return whether Vue would treat an attribute name as a directive or binding."""
    # Python-resolved names are data. Vue must never read one as code, and
    # HTML names are case-insensitive, so `V-ON:click` must not slip past.
    # The unbound `str` methods keep a str subclass that overrides
    # `casefold` or `startswith` from hiding its real text from the check.
    return str.startswith(str.casefold(name), _VUE_DIRECTIVE_PREFIXES)


class VueCodeError(TypeError):
    """
    Raised when Python data sets an attribute name that Vue would read as code.

    Vue reads an attribute whose name starts with `v-`, `:`, `.`, `^`, `@`,
    or `#` (in any letter case) as a directive, a binding, a listener, or a
    slot, and evaluates its value as JavaScript. A `$c-tr` translation
    binding is code in the same way: Citry writes its values expression
    into the Vue template. Citry lets only the template author write such
    names. When one of them comes from Python data instead, the render
    fails with this error. Python data sets attribute names in three
    places:

    - a `c-bind` mapping, such as `c-bind="attrs"` where `attrs` holds
      `{"@click": "save()"}` or `{"$c-tr:greeting": "..."}`;
    - a `c-*` attribute whose name, without the `c-`, starts with one of
      those prefixes or is a `$c-tr` binding, such as `c-v-if="is_open"`
      or `c-$c-tr:greeting="values"`;
    - an extension's `on_attrs_resolved` hook that adds such a name, or
      changes the value of one written in the template.

    The check runs while the template renders, on every page. It covers
    HTML elements and component tags. On `<c-slot>` it covers a `c-bind`
    key and a `c-*` attribute named like a `$c-tr` binding, such as
    `c-$c-tr:x`, and on `<c-fill>` it covers a `c-bind` key such as
    `"v-slot"`. It runs even on a page that does not start Vue, so the same
    template never works on one page and fails on another.
    Citry's own `@c-*` event bindings and `:c-*` State bindings are not
    Vue code, so `c-bind` may still carry them on an HTML element.
    `<c-slot>` and `<c-fill>` refuse them with `RuntimeError`.

    `VueCodeError` subclasses `TypeError`, so code that catches
    `TypeError` around a render keeps working.

    Example:
        Write Vue syntax in the template and pass only its data from
        Python:

        ```citry-html
        <!-- Fails: the mapping sets "@click" -->
        <button c-bind="{'@click': 'save()'}">Save</button>

        <!-- Works: the listener is written in the template -->
        <button @click="save()">Save</button>
        ```

    """


# Citry's own binding namespaces start with a Vue prefix but are not Vue
# code: the Events extension turns `@c-*` and `:c-*` into its own markup, and
# `#c-*` framework attributes have their own, more specific error.
_CITRY_OWNED_ATTR_PREFIXES = ("@c-", ":c-", "#c-")


def is_vue_code_attr_name(name: object) -> bool:
    """Return whether Python data must not set this attribute name, because Vue would read it as code."""
    # Non-strings are left to `validate_html_attr_name`, which names the bad type.
    if not isinstance(name, str):
        return False
    # A `$c-tr` binding's value is a browser expression that Citry writes into
    # the Vue template, so only the template author may write one.
    if looks_like_i18n_binding(name):
        return True
    # `str.startswith` reads the real text even from a str subclass.
    return is_vue_directive_name(name) and not str.startswith(name, _CITRY_OWNED_ATTR_PREFIXES)


def vue_code_error(
    name: str,
    *,
    tag_name: str,
    origin: Literal["c-bind", "c-attr", "hook", "data"],
    hint: str | None = None,
) -> VueCodeError:
    """
    Build the one error every Vue-code check raises, so each path reads the same.

    ``origin`` says where the name came from, so the message can point at it:
    a ``c-bind`` mapping, a ``c-*`` attribute, an ``on_attrs_resolved``
    hook, or (``"data"``) a late check that can no longer tell which.
    ``hint`` replaces the general fix when the caller knows a better one,
    such as `<c-fill>` for a `#slot` name on a component tag, where writing
    the directive in the template would fail too.
    """
    tag = f"<{tag_name}>"
    if origin == "c-bind":
        subject = f"c-bind on {tag} sets {name!r}"
    elif origin == "c-attr":
        subject = f"'c-{name}' on {tag} sets {name!r}"
    elif origin == "hook":
        subject = f"An on_attrs_resolved extension hook sets {name!r} on {tag}"
    else:
        subject = f"Python data sets {name!r} on {tag}"
    rule = (
        "Python data from c-bind, c-* attributes, and extension hooks may not set a name that starts with "
        "v-, :, ., ^, @, or #, or name a $c-tr binding, even on a page that does not use Vue."
    )
    if hint is not None:
        fix = hint
    elif looks_like_i18n_binding(name):
        # A `$c-tr` value is a browser expression, so the fix is to write the
        # binding in the template and send only its values as data.
        fix = (
            "Write the $c-tr binding directly in the template, with any values expression written there too, "
            'such as $c-tr:greeting="{ name: userName }", and return the data it reads from js_data(). '
            "A values expression that evaluates to null keeps the server-rendered text."
        )
    elif str.startswith(str.casefold(name), ("v-c-", "v-citry-")):
        # Writing these in the template fails too, so the general advice
        # would send the reader into a second error.
        fix = "Citry reserves 'v-c-*' and 'v-citry-*' for its own browser runtime; remove the name."
    elif origin == "hook":
        fix = (
            "Return only plain attribute names from the hook, and write Vue directives, bindings, and "
            "listeners directly in the template."
        )
    else:
        fix = "Write Vue directives, bindings, and listeners directly in the template."
    return VueCodeError(f"{subject}{_VUE_CODE_MESSAGE_MARK} {rule} {fix}")


# Every `vue_code_error` message carries this text. A Vue leaf keeps its
# errors as text so render caches can store them, and the code that raises
# them later uses the text to raise `VueCodeError` again.
_VUE_CODE_MESSAGE_MARK = ", which Vue would read as code."


def is_vue_code_message(message: str) -> bool:
    """Return whether an error text stored as a string came from `vue_code_error`."""
    return _VUE_CODE_MESSAGE_MARK in message


def reject_vue_code_attr_name(
    name: object,
    *,
    tag_name: str,
    origin: Literal["c-bind", "c-attr", "hook", "data"],
    hint: str | None = None,
) -> None:
    """
    Raise `VueCodeError` when Python data sets an attribute name Vue would read as code.

    The rule is `is_vue_code_attr_name` and the message is `vue_code_error`;
    every check calls them, most through this function. Names written
    literally in the template never reach it.
    """
    if is_vue_code_attr_name(name):
        raise vue_code_error(cast("str", name), tag_name=tag_name, origin=origin, hint=hint)


# Names whose value the browser reads as HTML or code when Vue or the HTML
# parser sets them: an inline event handler (any `on*` name), and the DOM
# properties that insert markup. Vue sets an unknown attribute as a DOM
# property when the element has one by that name, so `srcdoc` on an
# `<iframe>` loads its value as a page.
_MARKUP_PROPERTY_ATTR_NAMES = frozenset({"innerhtml", "outerhtml", "srcdoc"})

# Props that Vue reads itself rather than setting them on the element. Given
# `ref`, `ref_for` or `ref_key`, Vue stores the element in the component's
# `setup()` value of that name, so data could replace a value that the
# component shows with `v-html` or uses to decide whether to. Vue compares
# them in exact case; refusing every case costs nothing.
_VUE_REF_ATTR_NAMES = frozenset({"ref", "ref_for", "ref_key"})


def is_script_capable_attr_name(name: object) -> bool:
    """Return whether a browser reads this attribute's value as code or markup, or Vue stores the element by it."""
    if not isinstance(name, str):
        return False
    # Read the stored text directly, so a str subclass that overrides these
    # methods gets the same answer.
    folded = str.lower(name)
    return folded.startswith("on") or folded in _MARKUP_PROPERTY_ATTR_NAMES or folded in _VUE_REF_ATTR_NAMES


SCRIPT_CAPABLE_ATTR_FIX = (
    "Remove the key from the mapping. To attach a handler, write it in your template instead, "
    "such as @click (Vue) or @c-click (Events)."
)
"""The fix the error names when a mapping sets the attribute: drop the key and write the handler in a template."""

C_ELEMENT_HANDLER_FIX = (
    "<c-element> cannot tell a name written in the template from one passed in as data, so it refuses both. "
    "Use @click (Citry then adds Vue to the page), or write a plain tag in a c-if branch."
)
"""The fix for a `<c-element>` with `c-is` or `c-bind`, which refuses a template-written handler too."""

CITRY_MARKER_ATTR_FIX = "Remove the key from the mapping, or rename it to a data-* name of your own."
"""The fix the error names when a mapping sets one of Citry's marker names: drop or rename the key."""

C_ELEMENT_MARKER_FIX = (
    "<c-element> cannot tell a name written in the template from one passed in as data, so it refuses both. "
    "Rename the attribute to a data-* name of your own."
)
"""The fix for a `<c-element>` with `c-is` or `c-bind`, which refuses a template-written marker name too."""


def reject_script_capable_attr_name(
    name: object, *, tag_name: str, where: str, fix: str = SCRIPT_CAPABLE_ATTR_FIX
) -> None:
    """
    Raise `ValueError` when render-time data sets an attribute the browser reads as code.

    That is an inline event handler such as `onclick`, or `innerHTML`,
    `outerHTML`, or `srcdoc`, and also `ref`, `ref_for`, or `ref_key`, which
    Vue reads to store the element in one of the component's own values.
    Citry compares all of these names in any letter case. Such a name from
    data, such as a `c-bind`
    mapping key or one an `on_attrs_resolved` hook adds, is refused. On a
    plain element, a name the author wrote in the template, including a
    `c-on*` or `c-srcdoc` attribute, never reaches this check. A
    `<c-element>` with `c-is` or `c-bind` cannot tell a name written in the
    template from one passed in as data, so it checks them all.

    Args:
        name: The attribute name to check.
        tag_name: The tag the attribute would be set on, for the message.
        where: What set the attribute (a `c-bind` mapping, a hook), for the message.
        fix: The sentence that tells the author what to do instead.

    """
    if is_script_capable_attr_name(name):
        msg = (
            f"{where} sets {name!r} on <{tag_name}>. An attribute name from data may not start with 'on' or be "
            "innerHTML, outerHTML, srcdoc, ref, ref_for, or ref_key, because the browser reads that value as code "
            f"or markup, or Vue reads it to replace one of the component's own values. {fix}"
        )
        raise ValueError(msg)


# Attribute names that Citry writes into the page and reads again later.
# After rendering, the server replaces each empty `<template c-render-id>`
# with a child component's HTML; `data-cid-*` marks component roots, and
# `data-cid` stays reserved beside it; `data-ccss-*` scopes CSS variables; the
# `data-cev-*` and `data-citry-*` names below are read by the Events, i18n,
# Vue, and stylesheet code in the browser and by the render cache. Citry UI
# writes names of its own under `data-citry-` through `c-bind`, so only the
# names core Citry reads are listed, not the whole `data-citry-` prefix.
_CITRY_MARKER_ATTR_NAMES = frozenset(
    {
        "c-render-id",
        "data-cid",
        "data-citry",
        "data-citry-i18n",
        "data-citry-i18n-binding",
        "data-citry-key",
        "data-citry-morph",
    }
)
_CITRY_MARKER_ATTR_PREFIXES = (
    "data-cid-",
    "data-ccss-",
    "data-cev-",
    "data-citry-css-",
    "data-citry-omit-handler-",
    "data-citry-opaque-",
    "data-citry-runtime-",
    "data-citry-security-",
    "data-citry-vue-",
)


def is_citry_marker_attr_name(name: object) -> bool:
    """Return whether Citry reserves this attribute name for its own elements and placeholders."""
    if not isinstance(name, str):
        return False
    # Browsers and Citry's own code lowercase only ASCII letters when they
    # compare names, so `C-Render-Id` is the same name and a lookalike with
    # non-ASCII letters is a different one.
    folded = str.translate(name, _ASCII_LOWER_TRANSLATION)
    return folded in _CITRY_MARKER_ATTR_NAMES or folded.startswith(_CITRY_MARKER_ATTR_PREFIXES)


def reject_citry_marker_attr_name(
    name: object, *, tag_name: str, where: str, fix: str = CITRY_MARKER_ATTR_FIX
) -> None:
    """
    Raise `ValueError` when render-time data sets an attribute name Citry reserves for its own elements.

    These are `c-render-id`, `data-cid` and `data-cid-*`, `data-ccss-*`,
    `data-cev-*`, and the `data-citry-*` names Citry's browser code and
    render cache read. A name from data, such as a `c-bind` mapping key,
    could otherwise make the server copy another component's HTML into the
    page or make Citry's browser code treat the element as one it manages. A name
    the author writes on a plain element in the template never reaches this
    check; a `<c-element>` with `c-is` or `c-bind` checks every name.

    Args:
        name: The attribute name to check.
        tag_name: The tag the attribute would be set on, for the message.
        where: What set the attribute (a `c-bind` mapping, `<c-element>`), for the message.
        fix: The sentence that tells the author what to do instead.

    Raises:
        ValueError: When `name` is one of the reserved names, in any ASCII letter case.

    """
    if is_citry_marker_attr_name(name):
        msg = (
            f"{where} sets {name!r} on <{tag_name}>. An attribute name from data may not be one Citry reserves "
            "for its own elements (c-render-id, data-cid, data-cid-*, data-ccss-*, or a data-citry-* name Citry "
            "reads; see 'Names Citry reserves' on the HTML attributes page of the docs), because Citry would act "
            f"on it as if Citry had written it. {fix}"
        )
        raise ValueError(msg)


def _html_attr_identity(name: str) -> str:
    """Return HTML identity without erasing case-sensitive Citry payloads."""
    if type(name) is str and len(name) <= 256:
        return _exact_html_attr_identity(name)
    return _uncached_html_attr_identity(name)


@lru_cache(maxsize=512)
def _exact_html_attr_identity(name: str) -> str:
    """Share normalization of bounded ordinary attribute names."""
    return _uncached_html_attr_identity(name)


def _uncached_html_attr_identity(name: str) -> str:
    folded = name.translate(_ASCII_LOWER_TRANSLATION)
    if name.startswith(("@c-", ":c-", "#c-", "$c-", "c-$c-")):
        # These names carry a case-sensitive event/State/meta payload or must
        # survive intact for the directive validator to reject bad casing.
        return name
    return folded


class _TemplateEmptyValue(str):
    """
    The value of a ``class`` or ``style`` that the template writes empty.

    The template compiler turns ``<p class>`` and ``<p class="">`` on an HTML
    element into the value ``True``, the same value it gives any boolean
    attribute. The class and style merge rejects ``True``, because from
    Python data (``c-class="flag"``) it is a mistake worth reporting. The renderer therefore swaps a written
    empty ``class`` or ``style`` for this marker before merging (see
    ``template_attr_value``). As an empty string it adds no class names and
    no style properties, and its own type lets the merge tell it apart from an
    empty value that came from Python.
    """

    __slots__ = ()


# The one marker the renderer uses. Code checks for the marker with
# isinstance(), not `is`, so a copy made by deepcopy or pickle still counts.
TEMPLATE_EMPTY_VALUE = _TemplateEmptyValue()


def hide_template_empty_values(values: dict[str, Any]) -> tuple[str, ...]:
    """
    Put back the compiler's ``True`` for each written empty ``class``/``style`` before an extension hook.

    Extension hooks receive the attribute values the template compiled to, so
    a hook never sees the private marker. Returns the names that held the
    marker, for ``restore_template_empty_values`` to use after the hooks run.
    The dict is changed in place with ``dict.__setitem__``, so a mapping that
    tracks values beside its entries keeps that record.
    """
    # By type, not `isinstance()`: that falls back on `value.__class__`, which a
    # lazy object (Django's CSRF token or user) evaluates when asked, and this
    # looks at every input of every component when an extension implements
    # `on_component_input`.
    names = tuple(name for name, value in values.items() if issubclass(type(value), _TemplateEmptyValue))
    for name in names:
        dict.__setitem__(values, name, True)  # noqa: FBT003 - the value the compiler gives it
    return names


def restore_template_empty_values(values: dict[str, Any], names: tuple[str, ...]) -> None:
    """
    Turn a ``True`` the hooks left in place back into the marker.

    Only a name that still holds exactly ``True`` gets the marker back. A hook
    that replaced or removed the value gets what it asked for, and a ``True``
    a hook moved to another name stays an ordinary boolean attribute there.
    """
    for name in names:
        if name in values and values[name] is True:
            dict.__setitem__(values, name, TEMPLATE_EMPTY_VALUE)


def template_attr_value(name: str, value: Any) -> Any:
    """
    Return what an attribute written in the template contributes to the merge.

    A written empty ``class`` or ``style`` becomes ``TEMPLATE_EMPTY_VALUE``, so
    ``<p style="" c-style="s">`` renders the same as ``<p c-style="s">``.
    Every other written value is returned unchanged. Callers pass only values
    that come from the template source, never from Python data, so a ``True``
    computed in Python still reaches the merge and raises there.
    """
    if value is True and _html_attr_identity(name) in {"class", "style"}:
        return TEMPLATE_EMPTY_VALUE
    return value


def is_unchanged_template_value(value: object, written: object) -> bool:
    """
    Whether a merged attribute value still equals what the template wrote.

    The Vue render copies an unchanged attribute's source text, so this check
    decides whether the written text survives. A written empty ``class`` or
    ``style`` merges to ``TEMPLATE_EMPTY_VALUE`` when nothing else set it, and
    that still counts as unchanged.
    """
    if written is True and isinstance(value, _TemplateEmptyValue):
        return True
    return type(value) is type(written) and value == written


@lru_cache(maxsize=512)
def _is_valid_exact_html_attr_name(name: str) -> bool:
    """Cache validation for ordinary strings without retaining arbitrary objects."""
    return bool(name) and _INVALID_HTML_ATTR_NAME_CHAR.search(name) is None and "{#" not in name


def validate_html_attr_name(name: Any, *, where: str = "HTML attributes") -> str:
    """
    Validate a runtime-produced HTML attribute name.

    Static names already pass through the template grammar. ``c-bind`` and
    extension hooks can introduce names only at render time, so they must use
    the same delimiters as ``html_attribute_name`` in ``grammar.pest`` before
    a name is interpolated into markup.
    """
    if not isinstance(name, str):
        msg = f"{where} must use string attribute names, got {type(name).__name__} key {name!r}."
        raise TypeError(msg)
    # Every later check and the written HTML must see the same text.
    name = exact_str(name)
    is_valid = _is_valid_exact_html_attr_name(name)
    if not is_valid:
        msg = (
            f"{where} contains invalid HTML attribute name {name!r}. Attribute names must be non-empty and "
            "cannot contain whitespace, control characters, quotes, '=', '/', '>', '<', a byte-order mark, "
            "a lone surrogate, a Unicode noncharacter, or the template-comment opener '{#'. Rename the "
            "attribute, or remove it from the mapping that sets it."
        )
        raise ValueError(msg)
    return name


def _underlying(value: Any) -> Any:
    """
    Recover the real object behind a transparent proxy.

    A transparent proxy (a ``wrapt.ObjectProxy``, which citry's ``Const``
    marker is built on) reports the wrapped type from ``isinstance``, so a
    marked string reaches the string branches below, but the C-level string
    functions (``re.split``, ``re.sub``) reject anything that is not exactly
    ``str``. Unwrapping recovers the real object so those calls run. It must
    unwrap, not ``str()``: callers apply this before dispatching on the
    value's type, and the wrapped value may be a list or dict, which ``str()``
    would flatten into a repr string.
    """
    return value.__wrapped__ if isinstance(value, wrapt.ObjectProxy) else value


# Splits a class string on runs of whitespace.
_whitespace_re = re.compile(r"\s+")
# Matches a quoted string, a backslash escape, or a `/* ... */` comment,
# tried in that order. `parse_string_style` keeps the first two and removes
# comments, as Vue's `parseStringStyle` does, so comment-like text inside a
# quoted value stays. A comment with no `*/` runs to the end of the text and
# is kept: otherwise the regex would search to the end again from every later
# `/*`, which takes time growing with the square of the length. Only a match
# that captured its closing `*/` (group 1) is a comment to remove. The string
# repeats are possessive (`*+`): a run of plain characters, or an escape, is
# taken whole and never given back, so each character is read once.
_style_comment_re = re.compile(
    r"\"[^\"\\]*+(?:\\.[^\"\\]*+)*+\"|'[^'\\]*+(?:\\.[^'\\]*+)*+'|\\.|/\*.*?(?:(\*/)|\Z)", re.DOTALL
)
# Splits one CSS declaration into name and value on the first `:`.
_style_property_re = re.compile(r":(.+)", re.DOTALL)


def _attribute_text(value: Any) -> Any:
    """
    Return the attribute text of a ``Markup`` piece of a class or style value.

    Splitting or formatting a ``Markup`` turns it into a plain ``str`` that
    would then be escaped a second time, so decode its HTML to the text a
    browser reads first, the same as ``escape_attribute_value`` does for a
    whole value. Any other value is returned as it is.
    """
    if type(value) is not str and hasattr(value, "__html__"):
        return decode_attribute_entities(str(value.__html__()))
    return value


def _class_piece(value: Any) -> Any:
    """
    Turn one piece of a class value into the text it stands for, when it is text.

    A dict key or list item may be ``Markup`` (decoded once, so the writer
    escapes it once), a ``Const`` marker, or a Django lazy translation, which
    is not a ``str`` until it is resolved. Any other value is returned as it
    is, so the caller's type checks still see it.
    """
    value = _attribute_text(_underlying(value))
    if type(value) is not str and _is_django_lazy_text(value):
        # The translation may resolve to a Django ``SafeString``, which has
        # ``__html__`` like ``Markup``, so decode it the same way.
        value = _attribute_text(str(value))
    return value


def normalize_class(value: ClassValue) -> str:
    """
    Turn a structured ``class`` value into a plain class string.

    - A string is used as-is (stripped).
    - A dict keeps only the keys whose value is truthy.
    - A list may mix strings, dicts, and nested lists. Each item converts to
      a ``{class_name: bool}`` dict (strings split on whitespace, all
      ``True``) and the dicts merge left to right, so a later falsy entry
      removes a class added earlier.

    Example::

        normalize_class(["btn btn-lg", {"active": True, "hidden": False}])
        # -> "btn btn-lg active"
    """
    # A lazy translation is not a str, so resolve it before the str check below.
    if _is_django_lazy_text(value):
        value = _class_piece(value)
    if isinstance(value, str):
        return value.strip()

    flattened: dict[str, bool]
    if isinstance(value, (list, tuple)):
        flattened = {}
        _collect_class(value, flattened)
    elif isinstance(value, Mapping):
        flattened = {}
        _merge_class_mapping(value, flattened)
    else:
        msg = f"Invalid class value: {value!r}"
        raise TypeError(msg)

    return " ".join(name for name, enabled in flattened.items() if enabled)


@lru_cache(maxsize=512)
def _class_tokens(value: str) -> tuple[str, ...]:
    """Reuse whitespace splitting for bounded ordinary class strings."""
    return tuple(part for part in _whitespace_re.split(value) if part)


def _collect_class(value: ClassValue, res: dict[str, bool]) -> None:
    """Apply nested class contributions to one ordered accumulator."""
    # Turn a Const proxy, a Markup piece or a lazy translation into plain
    # text, so the whitespace split below sees a real str and the writer
    # escapes it once. Recursion re-enters here for each list element, so a
    # piece nested in a list is handled too.
    value = _class_piece(value)
    if isinstance(value, str):
        parts = _class_tokens(value) if type(value) is str and len(value) <= 2048 else _whitespace_re.split(value)
        for part in parts:
            if part:
                res[part] = True
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_class(item, res)
    elif isinstance(value, Mapping):
        _merge_class_mapping(value, res)
    else:
        msg = f"Invalid class value: {value!r}"
        raise TypeError(msg)


def _merge_class_mapping(value: Mapping[Any, Any], res: dict[str, bool]) -> None:
    """Merge a ``{class_name: enabled}`` mapping, reading each key as class text."""
    for name, enabled in value.items():
        res[_class_piece(name)] = enabled


@lru_cache(maxsize=512)
def _merge_class_strings(values: tuple[str, ...]) -> str:
    """Reuse the final merge when all contributions are bounded plain text."""
    return " ".join(dict.fromkeys(token for value in values for token in _class_tokens(value)))


def _normalize_class_contributions(values: list[Any]) -> str:
    # Snapshot only exact strings. Mutable mappings, nested lists and proxies
    # still run the normal merge, including later false values removing names.
    if len(values) <= 8 and all(type(value) is str and len(value) <= 256 for value in values):
        return _merge_class_strings(tuple(values))
    return normalize_class(values)


def normalize_style(value: StyleValue) -> str:
    """
    Turn a structured ``style`` value into an inline CSS string.

    - A string is used as-is (stripped).
    - A dict renders each entry as ``property: value;``. Property names are
      used as written (kebab-case); numbers render bare (``width: 100``).
    - A list may mix strings, dicts, and nested lists. Strings are parsed
      into property dicts (see ``parse_string_style``) and the dicts merge
      left to right, so the last value of a property wins.

    Two special values steer a merge: ``None`` skips the entry (an earlier
    value for the property stands), and a literal ``False`` removes the
    property entirely, even if set earlier.

    Example::

        normalize_style([
            "color: red; width: 100px",
            {"color": "green", "width": False},
        ])
        # -> "color: green;"
    """
    merged: dict[str, Any]
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple, Mapping)):
        merged = {}
        _collect_style(value, merged)
    else:
        msg = f"Invalid style value: {value!r}"
        raise TypeError(msg)

    return " ".join(
        f"{prop}: {_attribute_text(val)};" for prop, val in merged.items() if val is not None and val is not False
    )


def _collect_style(value: StyleValue, res: dict[str, Any]) -> None:
    """Apply nested style contributions without intermediate dictionaries."""
    if isinstance(value, str):
        res.update(parse_string_style(_attribute_text(value)))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_style(item, res)
    elif isinstance(value, Mapping):
        for prop, val in value.items():
            if val is not None:
                # A Markup property name is decoded once, as a Markup value
                # is below, so the writer does not escape it a second time.
                res[_attribute_text(_underlying(prop))] = val
    else:
        msg = f"Invalid style value: {value!r}"
        raise TypeError(msg)


def _split_style_declarations(css_text: str) -> list[str]:
    r"""
    Split CSS text on each `;` that is not followed by a `)` before the next `(`.

    This is the rule of Vue's ``parseStringStyle`` regex ``;(?![^(]*\))``, so
    ``url(data:image/png;base64,...)`` stays in one piece and the server and
    the browser split a style the same way. The regex looks ahead to the
    end of the text from every `;`, which takes time growing with the square
    of the length; this walks the text once from the end instead, remembering
    the nearest parenthesis after the current position.
    """
    cut_after: list[int] = []
    next_paren = ""
    for index in range(len(css_text) - 1, -1, -1):
        char = css_text[index]
        if char in "()":
            next_paren = char
        elif char == ";" and next_paren != ")":
            cut_after.append(index)
    pieces: list[str] = []
    start = 0
    # The cut positions were found from the end, so they come out in reverse.
    for index in reversed(cut_after):
        pieces.append(css_text[start:index])
        start = index + 1
    pieces.append(css_text[start:])
    return pieces


def _strip_style_comments(css_text: str) -> str:
    """
    Return ``css_text`` without its closed ``/* ... */`` comments.

    Quoted strings and backslash escapes are matched too, so a ``/*`` inside
    them stays text, but only the text between comments is copied: a value
    made of many short strings or escapes then costs one copy of the text,
    not one small string per match.
    """
    pieces: list[str] = []
    start = 0
    for match in _style_comment_re.finditer(css_text):
        # Only a comment with its closing `*/` is removed; an unclosed one stays.
        if match.group(1):
            # Back-to-back comments leave nothing between them to keep.
            if match.start() > start:
                pieces.append(css_text[start : match.start()])
            start = match.end()
    if start == 0:
        return css_text
    pieces.append(css_text[start:])
    return "".join(pieces)


def parse_string_style(css_text: str) -> dict[str, Any]:
    """
    Parse an inline CSS string into a property dict.

    Strips ``/* ... */`` comments. A ``/*`` inside a quoted value, or right
    after a backslash, is kept as text. Declarations split on ``;`` except inside
    parentheses, so ``url(data:image/png;base64,...)`` survives. A
    declaration without a ``:`` is dropped.

    Example::

        parse_string_style("color: red; width: 100px; /* note */")
        # -> {"color": "red", "width": "100px"}
    """
    # Defuse a transparent proxy (e.g. a Const-marked style string) so the
    # regex passes below get a real str; the slices they produce are then
    # plain str too.
    css_text = _underlying(css_text)
    css_text = _strip_style_comments(css_text)

    res: dict[str, Any] = {}
    for declaration in _split_style_declarations(css_text):
        if not declaration:
            continue
        parts = _style_property_re.split(declaration)
        if len(parts) > 1:
            res[parts[0].strip()] = parts[1].strip()
    return res


def merge_attrs(*attrs_dicts: Mapping[str, Any]) -> dict[str, Any]:
    """
    Merge attribute dicts left to right into one dict.

    Every key resolves last-one-wins, except ``class`` and ``style``: their
    values from all dicts are collected and combined per ``normalize_class``
    / ``normalize_style``, so several sources can contribute classes and
    style properties without overwriting each other.

    Key order in the result is the order each key was first seen, so a later
    override does not move an attribute.

    Example::

        merge_attrs(
            {"class": "btn", "id": "first"},
            {"class": {"active": True}, "id": "second"},
        )
        # -> {"class": "btn active", "id": "second"}
    """
    return _coalesce_html_attrs(attrs_dicts, normalize_accumulators=True)


def _merge_resolved_attrs(items: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    """Merge compiler-validated attribute items without singleton mappings."""
    result: dict[str, Any] = {}
    identity_to_key: dict[str, str] = {}
    accumulated: dict[str, list[Any]] = {"class": [], "style": []}
    accumulator = _TemplateEmptyAccumulator()
    for key, value in items:
        identity = _html_attr_identity(key)
        output_key = identity_to_key.setdefault(identity, key)
        if identity in accumulated:
            if accumulator.add(identity, value) and value is not None:
                accumulated[identity].append(value)
            result[output_key] = None
        else:
            result[output_key] = value
    for identity, values in accumulated.items():
        if values:
            output_key = identity_to_key[identity]
            normalizer = _normalize_class_contributions if identity == "class" else normalize_style
            result[output_key] = normalizer(values)
        elif accumulator.keeps_written_empty(identity):
            result[identity_to_key[identity]] = TEMPLATE_EMPTY_VALUE
    return result


class _TemplateEmptyAccumulator:
    """
    Track, per ``class``/``style``, whether the template wrote it empty and whether anything else set it.

    A written empty ``class`` adds nothing when Python also sets the class
    (``c-class``, or a ``class`` key in ``c-bind``), even to ``None``: the
    element renders as if only the Python value were there. When nothing else
    sets it, the merge keeps the marker so the element still renders the empty
    attribute the template wrote, the same as a page with no Python values.
    """

    __slots__ = ("provided", "written_empty")

    def __init__(self) -> None:
        self.written_empty: set[str] = set()
        self.provided: set[str] = set()

    def add(self, identity: str, value: Any) -> bool:
        """Record one contribution; return whether it joins the ordinary merge."""
        if isinstance(value, _TemplateEmptyValue):
            self.written_empty.add(identity)
            return False
        self.provided.add(identity)
        return True

    def keeps_written_empty(self, identity: str) -> bool:
        return identity in self.written_empty and identity not in self.provided


def _coalesce_html_attrs(
    attrs_dicts: Sequence[Mapping[str, Any]],
    *,
    normalize_accumulators: bool,
) -> dict[str, Any]:
    """Fold HTML attribute identities while retaining first spelling/order."""
    result: dict[str, Any] = {}
    identity_to_key: dict[str, str] = {}
    accumulated: dict[str, list[Any]] = {"class": [], "style": []}
    accumulator = _TemplateEmptyAccumulator()

    for attrs in attrs_dicts:
        for authored_key, value in attrs.items():
            key = validate_html_attr_name(authored_key)
            identity = _html_attr_identity(key)
            output_key = identity_to_key.setdefault(identity, key)

            if identity in accumulated:
                # A None class/style contributes nothing (a spread dict often
                # carries an optional value), but reserves first-seen position
                # and spelling just like any other HTML attribute.
                if accumulator.add(identity, value) and value is not None:
                    accumulated[identity].append(value)
                result[output_key] = None
            else:
                # Assignment updates the first key's value without changing
                # its insertion position or authored spelling.
                result[output_key] = value

    for identity, values in accumulated.items():
        if not values:
            # Merging an already merged dict again (the Vue render does) must
            # keep a written empty attribute that nothing else replaced.
            if accumulator.keeps_written_empty(identity):
                result[identity_to_key[identity]] = TEMPLATE_EMPTY_VALUE
            continue
        output_key = identity_to_key[identity]
        if normalize_accumulators or len(values) > 1:
            normalizer = _normalize_class_contributions if identity == "class" else normalize_style
            result[output_key] = normalizer(values)
        else:
            # format_attrs still normalizes a single structured value below;
            # retain a lone string verbatim for its existing formatting rules.
            result[output_key] = values[0]

    return result


def format_attrs(attrs: Mapping[str, Any]) -> Markup:
    """
    Format an attribute dict into an HTML attribute string.

    - ``True`` renders the bare attribute (``disabled``); ``False`` and
      ``None`` omit the attribute entirely.
    - ``class`` and ``style`` values may use the structured forms; they are
      normalized here, so ``merge_attrs`` output and hand-built dicts render
      the same. An empty class or style is omitted.
    - Everything else renders ``key="value"``, escaped. A value with
      ``__html__`` (such as ``Markup``) is escaped too, after decoding its
      HTML to the text a browser would read, so a ``"`` in it cannot end
      the attribute.

    Each name is checked to be well formed. Names that ``c-bind`` refuses
    are still accepted here: ``onclick`` and other handlers, ``srcdoc`` and
    other names whose value the browser reads as markup, and the names
    Citry uses to find its own elements (``c-render-id``, ``data-cid-*``,
    ``data-ccss-*``). Choose the names in your own code; never use keys
    from request data.

    Example::

        format_attrs({
            "class": ["btn", {"active": True}],
            "disabled": True,
            "data-id": 3,
        })
        # -> 'class="btn active" disabled data-id="3"'
    """
    coalesced = _coalesce_html_attrs((attrs,), normalize_accumulators=False)
    return _format_resolved_attrs(coalesced)


def _format_resolved_attrs(coalesced: Mapping[str, Any]) -> Markup:
    """Format an already validated, identity-coalesced attribute mapping."""
    return Markup(_format_resolved_attrs_to_str(coalesced))  # noqa: S704


def _format_resolved_attrs_to_str(coalesced: Mapping[str, Any]) -> str:
    """Format validated attributes for insertion into an existing render tree."""
    parts: list[str] = []
    for key, value in coalesced.items():
        # The boolean tests below compare identity, and a transparent proxy is
        # never identical to `True`, `False`, or `None` however faithfully it
        # reports their type. Every kwarg reaching a template is `Const`-wrapped,
        # so without this a `disabled=False` input rendered `disabled="False"`,
        # which a browser reads as disabled because the attribute is present.
        value = _underlying(value)  # noqa: PLW2901
        identity = _html_attr_identity(key)
        if identity in {"class", "style"} and isinstance(value, _TemplateEmptyValue):
            # The template wrote this class or style empty and nothing else
            # set it, so it renders as a bare attribute, as the tag would on
            # a page with no Python values. Every other empty class or style
            # is left out. The renderer only places the marker on these two
            # names; on any other name it falls through as an empty string.
            parts.append(escape_to_str(key))
            continue
        if identity == "class" and value is not None:
            if not isinstance(value, str):
                value = normalize_class(value)  # noqa: PLW2901
            if not value:
                continue
        elif identity == "style" and value is not None:
            if not isinstance(value, str):
                value = normalize_style(value)  # noqa: PLW2901
            if not value:
                continue

        if value is None or value is False:
            continue
        if value is True:
            parts.append(escape_to_str(key))
        else:
            # Escape pieces to plain strings for insertion into trusted render
            # parts. The public formatting helper wraps the complete result.
            # The value is attribute text even when it is Markup, so a quote
            # in it cannot end the attribute and add markup.
            parts.append(f'{escape_to_str(key)}="{escape_attribute_value(value)}"')

    return " ".join(parts)


# Captured where the helpers are defined, before a caller can replace them.
# Checking the live aliases preserves overrides made before any cache use.
_DEFAULT_FORMATTING_HELPERS = (
    _format_resolved_attrs_to_str,
    _underlying,
    _html_attr_identity,
    _exact_html_attr_identity,
    _uncached_html_attr_identity,
    normalize_class,
    normalize_style,
)


def _has_default_attr_formatting(formatter: object) -> bool:
    """Whether already-validated primitive maps can share formatted output."""
    return (
        formatter is _DEFAULT_FORMATTING_HELPERS[0]
        and _format_resolved_attrs_to_str is _DEFAULT_FORMATTING_HELPERS[0]
        and _underlying is _DEFAULT_FORMATTING_HELPERS[1]
        and _html_attr_identity is _DEFAULT_FORMATTING_HELPERS[2]
        and _exact_html_attr_identity is _DEFAULT_FORMATTING_HELPERS[3]
        and _uncached_html_attr_identity is _DEFAULT_FORMATTING_HELPERS[4]
        and normalize_class is _DEFAULT_FORMATTING_HELPERS[5]
        and normalize_style is _DEFAULT_FORMATTING_HELPERS[6]
        and escape_to_str is _html._DEFAULT_ESCAPE_TO_STR
        and _html.escape_to_str is _html._DEFAULT_ESCAPE_TO_STR
        and escape_attribute_value is _html._DEFAULT_ESCAPE_ATTRIBUTE_VALUE
        and _html._CACHEABLE_ESCAPE_BACKEND
        and _html._escape_to_str_impl is _html._DEFAULT_ESCAPE_TO_STR_IMPL
    )
