# Release notes

## Unreleased

### Changed

- Vue templates now compile with vize 0.868.0, the Rust port of Vue's
  compiler, up from 0.420.0. Citry's own fixes to vize carry over, so
  the code it writes for a template stays the same except where vize
  now follows Vue more closely:
  - `v-on="listeners"` on a component call passes an event name with a
    capital letter, such as `fooBar`, to the child as `onFooBar`, so
    the child's `emit("fooBar")` reaches it, as in Vue.
  - A table cell written directly inside a `<tbody>`, with no `<tr>`
    around it, makes the server write that `<tbody>` empty, and Vue
    fills it in the browser. Write the `<tr>` to keep the server's
    HTML. A row or cell written directly in a `<table>` renders on the
    server as before.
- The Rust dependencies now include `serde_json` 1.0.157, which clears
  RUSTSEC-2026-0649, RUSTSEC-2026-0650 and RUSTSEC-2026-0659 in
  dependency scanners. Citry was not affected by them: it does not turn
  on `serde_json`'s `raw_value` feature and reads no map with `bool`
  keys.

## v2.1.2

### Fixed

- Security: template text can no longer read private attributes
  through a string's `format` or `format_map` method, or run a method
  marked `@unsafe` or `alters_data` by passing it to another function.
  Reading or calling either format method on any string, `str` and
  Django lazy strings included, now raises `SecurityError`, and so does
  a call when one of its arguments is a function the sandbox would not
  call itself, such as an `@unsafe` method, an `alters_data` method, or
  `eval`. A `validate_callable` hook passed to `safe_eval()` now also
  receives every function and class passed as an argument, so a hook
  that allows only named functions must also allow, for example, the
  lambda in `sorted(xs, key=lambda x: x.name)`. Use an f-string instead
  of `format`. See
  [GHSA-c42m-36vw-xvm3](https://github.com/citry-dev/citry/security/advisories/GHSA-c42m-36vw-xvm3).

## v2.1.1

### Fixed

- Security: the output checks (the checks behind Citry's
  `security_javascript` and `security_csp` settings) now find a script
  hidden behind a `</form>` that a browser reads differently: WebKit
  when a script sets the HTML of a `<template>`, Chromium in the same
  case when the `</form>` sits in a `<noscript>`, and Chromium inside a
  `<template>` written in the page. When the checks read a page as the
  contents of a `<template>`, they also let `</template>` close an SVG
  or MathML `template` element, as every browser does.
- Security: the JavaScript output check counts a `data:` document as
  running code unless every browser shows its type as text or an image,
  because WebKit renders a type it cannot display as HTML. It trims only
  spaces around the type, as browsers do, so a type written with a
  control character, such as a form feed, counts as one WebKit cannot
  display. It also reads `href` on a MathML element as a link, and reads
  an HTML `data:` document twice, with its tabs and line breaks as
  Chromium keeps them and without them as Firefox and WebKit drop them.
  A download link (`<a download>`) still allows text, images, audio,
  video, fonts, PDF and `application/octet-stream`.

## v2.1.0

### Changed

- The PyPI page now lists citry-core as Production/Stable, because it ships
  with Citry 1.0.0. Its own API is still not covered by Citry's 1.x
  compatibility promise and can change in any release, so depend on `citry`:
  each `citry` release installs the one citry-core version it needs.

## v2.0.0

### Changed

- **Breaking:** `template_parser.parse_template()` raises `SyntaxError`
  when a `v-for` alias, or a `v-slot` or `#name` pattern on a Vue
  component or `<template>`, uses a name that starts with `$`, `_`, or
  `citry`, as in `v-for="(_, index) in items"`.
  Citry keeps those prefixes for the values it gives the template, such
  as `$i18n`, and such a name could hide one. The message suggests a name
  without those prefixes. Such a template used to parse.

## v1.9.1

### Fixed

- The JavaScript output check now counts a `<script>` as running when,
  after ASCII whitespace is trimmed, its `type` still holds a character
  other than printable ASCII or ASCII whitespace, such as U+000B or
  U+3000. Chromium skips some of these characters and runs the script.
  The check also finds a `data:` URL in a `<meta http-equiv="refresh">`
  that has such a character around its delay or before its URL.
- The JavaScript output check now counts an HTML `data:` document as
  running code when it holds anything outside plain ASCII, because a
  browser can read such text in another encoding.
- The JavaScript output check now reports text that changes a page's tags
  when a browser reads the page in another encoding, under the new rule
  `js-page-encoding`. That covers the escape bytes `ESC $` and `ESC (`,
  non-ASCII text in a `<![CDATA[` section, and a `<` followed by a NUL
  byte, which spells a tag when a response names UTF-16.
- The output checks now find more scripts and event handlers that a
  browser's parser sees and html5ever does not. Where browsers can read a
  page in more than one way, the checks now read it each way and report
  what any reading finds. They now read a page each of these ways:
    - `<select>` both as current browsers do, keeping tags such as
      `<style>` and `<svg>` inside it, and as older browsers do;
    - misplaced end tags around SVG and MathML the way Firefox and Chromium
      each do;
    - an `iframe srcdoc` document in both quirks and standards mode, as
      Chromium and Firefox differ there;
    - a page with a `<frameset>` or a `<table>` inside an open `<p>` as
      markup inside another page's body, where an app's own `innerHTML` on
      an ordinary element such as a `<div>` can put it, in both modes;
    - a page with tags inside a `<noscript>` as the contents of a
      `<template>`, with those tags read as markup. Vue builds HTML that it
      inserts as one block, such as `Markup`, this way, and Chromium then
      builds the tags.

    An SVG or MathML element that holds HTML now also stops an end tag from
    closing what is around it, as in every browser. A page that passed the
    check before can now be reported because of one of these readings. The
    checks do not read HTML that a script inserts with `innerHTML` into an
    element with special parsing rules, such as `<svg>`, `<math>`,
    `<table>` and its parts, `<select>` or `<form>`.

- The JavaScript output check now reports, under the new rule
  `js-parser-difference`, a tag where browsers build a different tree from
  the one the HTML parser Citry uses (html5ever) builds, such as an `<svg>`
  or `<math>` right after a formatting element that an outer end tag
  closed, as in `<p><b>Bold</p><svg>`. A `srcdoc` or `data:` document with
  such a tag counts as running code. A page that passed the check before
  can now be reported.
- The output checks now refuse a page that would take too long to read
  every way: one that keeps hundreds of elements open across much of it
  while it also holds markup that browsers read in several ways.
- The output checks now keep a numeric reference to a character the browser
  keeps, such as `&#27;`, in an attribute value, as the browser does.
- The Vue server renderer now writes the ESC character in text and
  attribute values as `&#27;`. On a page read as ISO-2022-JP, a raw ESC
  could change how the browser read the HTML after it.

## v1.9.0

### Changed

- **Breaking:** citry-core now requires Python 3.11 or newer. On Python
  3.10, pip keeps installing citry-core 1.8.0.
- **Breaking:** `template_parser.parse_template()` raises `SyntaxError`
  for a template that nests tags more than 512 levels deep, or more than
  256 Citry logic levels deep (`c-` tags other than `<c-raw>`, and the
  `c-if=`, `c-elif=`, `c-else`, `c-for=` and `c-empty` attributes). The
  error carries the diagnostic code `citry.parse.too-deep` and the
  position of the tag that goes too deep. `compile_template()` raises
  `SyntaxError` for a `Template` you build yourself that nests past the
  same limits.
- **Breaking:** `safe_eval()`, `parse_template()` and `format_template()`
  now reject an expression nested deeper than about 97 chained operators
  or 65 nested brackets, and a template with more than 100,000 `{`.
  `safe_eval()` and `parse_template()` raise `SyntaxError`, and
  `format_template()` raises `TemplateFormatError`. Much deeper input used
  to crash the process; input just past these limits used to be accepted,
  so split it into smaller expressions or templates.
- **Breaking:** `parse_template()`, `safe_eval()` and `compile_expr()` now
  reject an expression with an unmatched `)`, such as `{{ a) or (b }}` or
  `lambda x: x + 2)(5`, with Python's message, "unmatched ')'". Such text
  used to run as `(a) or (b)` or `(lambda x: x + 2)(5)`. An expression
  with nothing in it but spaces or a comment, such as `{{ }}`, is now an
  error too; it used to render as `()`. `compile_expr(sandboxed=False)`
  now accepts exactly the text the sandbox accepts, including its nesting
  limit.
- **Breaking:** `template_parser.analyze_browser_source()` and
  `template_parser.analyze_component_source()` return objects with named
  fields, `BrowserAnalysis` and `BrowserComponentAnalysis`, instead of
  tuples. Read the fields where you unpacked the tuple:

  ```python
  # before
  valid, references = analyze_browser_source(text, "expression")
  # after
  analysis = analyze_browser_source(text, "expression")
  analysis.valid, analysis.references
  ```

  Each reference is a `BrowserReference` with `name`, `start`, and `end`.
- **Breaking:** `compile_template()` now compiles a written empty value,
  such as `alt=""`, to `""` instead of `True` on a component tag and on
  `<c-slot>` data. A bare attribute such as `compact` still compiles to
  `True`. HTML elements, `<c-element>`, `<c-if cond="">`, and the
  attributes that configure `<c-slot>` and `<c-fill>` (such as `name`,
  `required`, and `fallback`) are unchanged.
- `analyze_browser_source()` now reports text such as `a); (b` as invalid.
  It used to accept text that closes the function Citry wraps around it,
  which Vue rejects.
- The variant classes of `template_parser.Node` and
  `template_parser.TemplateElement` are named after their variant:
  `type(node).__name__` is `"WithBody"`, where it was `"Node_WithBody"`,
  and `__qualname__` is `"Node.WithBody"`. They carry their docstrings, and
  the type stub declares them as `Node.WithBody`, `TemplateElement.Text`
  and so on.
- A wrong argument type passed to a `citry_core` function raises a
  `TypeError` with new wording, such as `'int' object is not an instance of
  'str'`, and names the argument in a note (`while processing 'input'`).
- Building from source now requires Rust 1.97 or newer, because the
  bundled Ruff parser and formatter (now Ruff 0.17.3) need it.
- The formatter now writes a string inside a nested f-string format
  field with the other quote character, so `f"{v:{d["n"]}}"` becomes
  `f"{v:{d['n']}}"`, which also runs on Python 3.10 and 3.11.
- Syntax errors in template expressions now say "found identifier" where
  they said "found name", as in ``Expected `)`, found identifier``.

### Added

- citry-core now supports Python 3.15. The prebuilt wheels install on it,
  and Linux also gets a free-threaded CPython 3.15 wheel.
- `parse_template()` accepts a Vue slot prop such as `:row="row"` on
  `<c-slot>`, and a `v-slot="{ row }"` pattern on `<c-fill>`. Other forms,
  such as `:[key]` or `v-slot="a, b"`, still fail, with a message that
  names the form to write.
- `parse_template()` accepts `.outside`, `.window`, `.document`,
  `.debounce`, and `.throttle` on Vue listeners such as `@click` on HTML
  elements.
- For text that does not parse, `analyze_browser_source()` returns the
  JavaScript parser's first error in `error`, with its message and
  position, and each reference's `written` says whether the code assigns
  to or updates the name.
- `analyze_component_source()` also reports the custom directives that a
  `$component()` call registers in its `directives` option, whether it sets
  `inheritAttrs`, and, on each member reference, whether the code writes
  the member, as in `this.open = false`.

### Fixed

- Parsing, compiling, and formatting a template, and the `html_transform`
  functions, no longer crash the process on a thread with little stack
  left, such as a thread on musl Linux or one started after a small
  `threading.stack_size()`. This covers templates nested hundreds of tags
  deep and invalid expressions. `format_template()` also handles
  templates nested 1,000 elements deep on such threads.
- `parse_template()` no longer rejects Vue-only syntax inside `v-pre`, such
  as `v-once`, `<transition>`, or `@click.bogus`, because Vue reads it as
  plain HTML there. `<c-*>` tags inside `v-pre` keep their checks.
- `parse_template()` now rejects `v-pre` written with an argument or
  modifiers, such as `v-pre.x`, which Vue also reads as `v-pre`.
- `parse_template()` now rejects Alpine's `.minus`, `.underscore`, and
  `.spacebar` key modifiers on a Vue listener, with a hint, because Vue
  matches none of these names and the listener would never run.
- `parse_template()` now accepts an `if` filter in a shorthand loop, such as
  `<li c-for="x in items if x">`, as it does on `<c-for each>`.
- The `SyntaxError` for a misplaced `<c-elif>`, `<c-else>` or `<c-empty>`
  now always lists the tags it may follow in the same order, for example
  `<c-if>, <c-elif>` for `<c-else>`. The order used to change from one run
  to the next.
- `template_parser.compile_template()` now returns code Python can run for
  a template that nests 50 or more `<c-if>` or `<c-for>` tags. It used to
  return one statement that Python rejected with `SyntaxError: too many
  nested parentheses`.
- A template that contains a NUL character now compiles to Python code that
  runs. `template_parser.compile_template()` used to write the raw NUL, which
  Python refuses in source code.
- `html_transform.mark_html()` now follows the browser's rules for where
  elements end, so it marks every root-level tag, and only those, when
  the HTML holds a self-closed tag such as `<i/>` or `<div/>`, the
  content of `<xmp>`, `<iframe>`, `<noembed>`, `<noframes>` or
  `<plaintext>`, or tags the browser closes on its own. It now also
  reports a `<template>` placeholder inside `<textarea>`, `<xmp>`, or
  another element whose content is text.
- `html_transform.validate_html_fragment_boundary()` now rejects a
  fragment that self-closes an element whose contents the browser reads
  as text, such as `<iframe/>`, `<textarea/>`, `<style/>`, or
  `<plaintext/>`, because the browser ignores the `/` and reads everything
  after the tag as that element's text. The same tags self-closed inside
  SVG or MathML are still accepted.
- `html_transform.validate_html_fragment_boundary()` and
  `html_transform.browser_fragment_matches_nodes()` now accept HTML that
  holds a control character such as DEL (U+007F) or a Unicode noncharacter
  such as U+FDD0. The browser keeps these characters as written, but both
  functions used to reject the HTML.
- `html_transform.validate_html_fragment_boundary()` now accepts a
  character reference the browser reads as text, such as `&copy` without
  `;` or `&#127;`. When it refuses a parse error, its message now names
  that error ("opaque HTML has the HTML parse error
  missing-whitespace-between-attributes").
- `safe_eval()` now reads a lone surrogate escape, such as `'\ud800'`, as
  Python does. It used to read U+FFFD, the replacement character. An
  f-string's doubled braces (`f'{{a}}'`) now give one brace instead of
  raising `KeyError`, a plain literal joined to an f-string (`'x' f'{y}'`)
  is no longer dropped, and `f'{x=}'` shows `x=` before the value.
- On Python 3.14, `safe_eval()` of a t-string now gives each
  `Interpolation` its source text as `expression`, as Python does
  (`t'{x + 1}'` gives `'x + 1'`). It used to be `''`.
- `template_formatter.format_template()` no longer adds a line break where
  two tags touch, such as between `<td>` cells or `<option>`s. That line
  break was new text in the rendered HTML. Whitespace in the template is
  still re-indented.
- `format_template()` now wraps a start tag's attributes when the text after
  the tag on the same line, such as `{{ label }}</span>`, would make that
  line longer than 100 columns. It used to measure only the tag.
- `format_template()` no longer fails on a Python expression with a comment
  after parentheses, such as `(a + b)  # sum`, or with a string that spans
  lines. When Ruff would move a comment, or a string spans lines, the
  formatter leaves that expression as you wrote it.
- `format_template()` no longer fails with "formatter did not converge" on a
  very deeply nested expression split across lines.
- `format_template()` now formats a Python expression that is valid only
  inside parentheses, such as a `{{ ... }}` split across lines with its
  `else` parts on their own lines, or `{{ x for x in items }}`. It used to
  fail with "Citry accepted a Python expression that the formatter provider
  rejected".
- A lambda parameter or loop variable in a sandboxed expression can no
  longer replace one of the sandbox's own checks. The sandbox's
  helpers now have names that start with `_sx_`, and a lambda parameter or
  loop variable with that prefix raises `SyntaxError`. Every other name
  works as before, including `source`, `context`, and `call`.
- The expression sandbox now refuses `format` and `format_map` on string
  subclasses such as `markupsafe.Markup`, on `collections.UserString`, and
  on any other string type, as it already did for `str`. It also refuses
  the methods of a `string.Formatter`, building an `operator.attrgetter`
  or `operator.methodcaller` inside an expression, and a
  `functools.partial` of any call it refuses. Use an f-string instead of
  `format`.
- A sandboxed comprehension now reads a name in an iterable from the
  template's variables, as Python does, unless an earlier `for` clause
  binds it. For example, `[x for x in x]` loops over the template's `x`.
- A comprehension variable that is an attribute, an item, a list, or a
  starred name, such as `[x for a.b in items]`, now raises `SyntaxError`
  instead of stopping the process with a Rust panic.
- `html_transform.scan_output_html()`,
  `validate_html_fragment_boundary()`,
  `browser_fragment_matches_nodes()`, and
  `browser_fragment_matches_elements()` no longer end the Python process
  for HTML with a tag that has thousands of attributes. These functions,
  `static_html_node_count()`, and the output checks now refuse HTML with
  more than 1,024 attributes on one tag or more than 16 start tags of any
  one of `<html>`, `<head>` and `<body>`, which could take seconds to read:
  `scan_output_html()`, `validate_html_fragment_boundary()` and
  `static_html_node_count()` raise `ValueError`, and the two
  `browser_fragment_matches_*()` functions return `False`.
- The same functions and the output checks now also refuse HTML that keeps
  more than 512 elements open at once, or that leaves formatting tags such
  as `<b>` and `<i>` open or misnested so often that the parser would copy
  more than 250,000 elements and attributes. Reading such HTML could take
  minutes or gigabytes of memory. They refuse it the same way as the limits
  above, and `validate_html_fragment_boundary()` starts its message with
  `opaque HTML keeps more than` or `opaque HTML leaves formatting tags`.
- `parse_template()` now rejects an Events binding on one of Vue's element
  lifecycle hooks, such as `@c-vnode-mounted` or `@c-vue:mounted`. Vue ran
  such a binding when the element mounted or updated, not on a browser
  event.

### Performance

- `template_parser.parse_template()` is much faster on large templates: a
  92 KB template that took more than a second now parses in about 10 ms.
- `template_parser.parse_template()` now reports an error that covers many
  lines in well under a second. An invalid 20,000-line expression took more
  than a minute.
- Reading a field of a parsed template, such as `Template.elements` or a
  node's `body`, now copies only that node instead of everything below it,
  so walking a deeply nested template from Python is much faster.
- `template_formatter.format_template()` is much faster on deeply nested tags
  that break across lines: 400 nested `<div c-for>` tags took about 42 seconds
  and now take well under a second. A few templates get a slightly different
  layout the first time you format them with this version.
- `html_transform.transform_html()` stays fast on a tag with thousands of
  attributes when it tracks added attributes. Such a tag used to take time
  that grew with the square of the attribute count.

## v1.8.0

### Removed

- **Breaking:** `citry_core.template_parser.analyze_component_members()` and
  `citry_core.html_transform.scan_alpine_html()` are removed, with no
  replacement. Citry 0.6.0 no longer calls them, so this affects only code
  that imported them directly.

### Added

- `BUILD_PROFILE` reports whether the native extension is a debug or a
  release build.
- Citry 0.6.0 uses new helpers that you can also call:
  `template_parser.analyze_browser_binding_pattern()` and, in
  `html_transform`, `browser_fragment_matches_elements()`,
  `browser_fragment_matches_nodes()`, `scan_output_html()`,
  `static_html_node_count()`, and `validate_html_fragment_boundary()`.

### Changed

- `CompiledCatalog.browser_artifact_json()` now includes
  `bundle_directions`, the writing direction of each locale whose messages
  it contains, and raises `I18nCompileError` for a locale whose direction
  cannot be determined.

## v1.7.1

_11 Sep 2026_

### Added

- Analyze static callback member accesses with exact JavaScript binding
  identities and source ranges through `analyze_component_members()`
  ([#113](https://github.com/citry-dev/citry/issues/113)).

## v1.7.0

_9 Sep 2026_

### Changed

- Repeated Citry renders use native ownership storage for larger component trees
  and reuse prepared expression metadata.
- Building from source requires Rust 1.96 or newer.


## v1.6.1

_30 Aug 2026_

### Fixed

- Installed Citry packages can resolve plain-text Fluent messages together
  with their selected locale and fallback status through the compiled catalog.

## v1.6.0

_22 Aug 2026_

### Added

- Template hosts can declare validated, provider-owned UTF-8 byte spans through
  `ParseOptions`; the parser preserves those claims as ordered foreign body,
  attribute-value, and start-tag source parts.
- The low-level template formatter accepts the same parser options, preserves
  claimed bytes as unknown syntax, and safely rebases their positions while it
  formats Citry-owned source around them.

## v1.5.1

_21 Aug 2026_

### Added

- Detect Alpine attributes across multiple HTML fragments with
  `scan_alpine_html()`.

### Performance

- Large Citry pages canonicalize client graphs and scan Alpine-bearing HTML in
  Rust, while sandboxed built-in attribute access skips redundant checks.

### Fixed

- Source-free Fluent link units retain the punctuation needed to validate and
  run formatter calls.

## v1.5.0

_18 Aug 2026_

### Changed

- Compiled nodes now use `ElementKeyNode` for plain-element `#c-key` and tagged
  `ComponentNode` metadata for component `#c-key`/`#c-ignore`; source-executing
  host runtimes must support both contracts.

### Added

- Compile and analyze Fluent catalogs, with typed messages, locale fallback,
  rich text, exact diagnostics, locale-aware formatting, and strict number,
  percent, date, time, and datetime input.
- Analyze browser expressions and `$component` initializers for exact bindings,
  free references, and synchronous scope writes.
- Format template structure and Python expressions in-process, with a validated
  two-pass hand-off for JavaScript and CSS.
- Read stable parse diagnostics, attribute kinds, and parser-owned directive and
  structural-attribute inventories from Python.

### Fixed

- Embedded formatting now recognizes common `<script>` type forms and rejects
  contradictory provider results.
- Python comments no longer confuse `{{ ... }}` boundaries, and unsupported
  expressions such as `await` return validation errors instead of panicking.
- Parser/compiler fixes: preserve tag-shaped raw text, match HTML tag identity
  case-insensitively, allow template comments between branches and trailing
  `c-for` comments, and keep extension-owned bindings structured.

## v1.4.0

_27 Jul 2026_

### Breaking changes

Some templates that parsed under v1.3.0 now raise a parse error. In each case
the old template had two readings, and the parser now asks you to pick one.

- **A loop or fill variable may no longer reuse a name already in scope.**
  Reusing an outer name used to be accepted, and the inner value quietly
  replaced the outer one for the rest of the block. Rename the inner variable.

  ```html
  <!-- error: 'x' is already in scope -->
  {{ x }}
  <c-for each="x in items">{{ x }}</c-for>
  ```

  This covers a loop shadowing a template variable, a loop nested inside
  another loop of the same name, a `<c-fill data="x">` inside a `<c-for
  each="x in items">`, and a loop that binds one name twice
  (`each="x, x in pairs"`).

- **Giving one attribute both a static and a dynamic value is now rejected.**
  `<form id="form" c-id="my_var">` used to parse, with the last one silently
  winning. Write only the dynamic form, or supply the value through `c-bind`.
  Two exceptions still accumulate as before: `class` and `style` on plain HTML
  elements, and event handlers on a component tag.

  ```html
  <!-- error: 'id' and 'c-id' set the same attribute -->
  <form id="form" c-id="my_var">
  <!-- write this instead -->
  <form c-id="my_var">
  ```

- **The `#c-*` prefix is reserved for Citry.** `#c-key` and `#c-ignore` are the
  only names it accepts; any other `#c-*` attribute is an error rather than a
  plain static attribute. A `#` name that does not start with `#c-` (such as
  `#foo`) is untouched.

- **`$c-props` and `c-$c-props` are reserved names** and belong on a component
  tag. On a plain HTML element, on `<c-element>`, or on any structural `<c-*>`
  tag they are now an error instead of an ordinary attribute. Only those exact
  names are reserved, so `$c-props-extra` still parses as before.

- **`c-bind` belongs on a component or element tag.** Spreading attributes onto
  a structural tag (`<c-if>`, `<c-elif>`, `<c-else>`, `<c-for>`, `<c-empty>`,
  `<c-raw>`) is now an error; those tags take their own attributes directly.

- **`c-bind` takes an expression, not a template.** A value written as a
  template fragment, `c-bind="<>attrs</>"`, is now rejected; the expression has
  to resolve to a mapping.

- **`<c-component>` and `<c-element>` require a non-empty `is`, and any tag
  with a static `name` requires a non-empty value.** `<c-component is="" />`,
  `<c-slot name="" />`, `<c-slot name />`, and `<c-fill name>` used to be
  accepted, whitespace-only values included. Use `c-is` or `c-name` when the
  value is computed. Writing both `is` and `c-is` is also reported when the
  template is parsed rather than when it is compiled, so a caller that only
  wrapped `compile_template` now sees the error earlier.

- **`<c-fill data="...">` accepts an identifier or a destructuring pattern**,
  not an arbitrary expression. Values such as `data="{x: y}"`, `data="{x.y}"`,
  and `data="{*rest}"` are now rejected. See the new destructuring syntax below.

- **`<c-component>` and `<c-element>` with both `is` and `c-bind` resolve the
  target at render time.** `<c-component is="Alpha" c-bind="props" />` used to
  settle on `Alpha` while parsing and ignore an `is` supplied by the spread; the
  spread now decides. If you want the fixed target, drop the `c-bind`.

- **A template-valued attribute no longer passes its `<>` markers to the
  child.** `<c-card c-body="<><p>A</p></>" />` used to hand the child the
  literal `<>` and `</>` text, and an empty `c-body="<></>"` arrived as `True`
  rather than an empty string.

### Added

- **Fill data destructuring.** `<c-fill data="...">` accepts a pattern, so a
  fill can name the individual pieces of the data a slot exposes instead of
  reaching through one object. Renaming uses `as`, and a final `**rest`
  collects the remainder. Trailing commas and multi-line patterns are fine.

  ```html
  <c-fill
      name="row"
      data="{ item, index as i, **rest }"
  >
      {{ item }} at {{ i }}
  </c-fill>
  ```

  The parsed pattern is available as `HtmlAttr.fill_data_pattern`, with the new
  `FillDataPattern` and `FillDataField` AST types.

- **Slot data field validation.** `TagRules` accepts `slot_data_fields`, a
  mapping from slot name to the fields that slot exposes. Destructuring a field
  the slot does not offer now reports the mistake at parse time and lists the
  fields that are available. A fill whose name is computed is checked at render
  time instead.

- **`#c-key` and `#c-ignore` attributes** for telling the browser how to treat
  an element across updates. `#c-key="item.id"` gives an element a stable
  identity and takes an expression, so a bare `#c-key` is an error. It is valid
  on plain HTML elements and on component tags. `#c-ignore` leaves a subtree
  alone and is valid on plain HTML elements only, since a component tag has no
  element of its own to opt out. Neither has to appear in a component's
  `allowed_attrs`.

  ```html
  <li #c-key="item.id">{{ item.name }}</li>
  ```

- **`$c-props` and `c-$c-props` attributes** for passing props to a component's
  browser-side code. `$c-props` holds a browser expression evaluated in the
  page; `c-$c-props` holds a Python expression whose result is sent instead.
  Like event handlers, `$c-props` passes through a component's `allowed_attrs`
  without being listed, and it does not satisfy a required attribute.

- **`HtmlAttrKind.Meta`**, the kind reported for `#c-key` and `#c-ignore`. Code
  that branches over every `HtmlAttrKind` member needs an arm for it.

- **`RESERVED_TAG_NAMES`**, the set of structural `<c-*>` tags the parser
  handles itself, is now exported from `citry_core.template_parser`.

### Changed

- **Two `<c-fill>` tags with the same computed name now parse.** Whether they
  actually collide depends on values only known at render time, so the check
  belongs there.

- **Event handlers written on a component tag pass through that component's
  `allowed_attrs`** without being listed, in both their static and `c-` forms
  (`@click`, `c-@change`, `x-on:focus`, `c-x-on:blur`, `@c-save`).

### Fixed

- A template containing non-ASCII text reported parse errors at the wrong
  column, so the caret pointed into the middle of a character rather than at
  the mistake.
- A `{# ... #}` comment spanning several lines, or containing non-ASCII text,
  could crash the parser or report a position far from the comment.
- A loop over a variable of its own name, `<c-for each="x in x">`, did not
  record that it reads the outer `x`, so the loop could render stale values
  after that variable changed. Reusing a name this way is now rejected outright
  (see Breaking changes above).
- With `c-if` or `c-for` written directly on an element, the variables each
  node reported reading were attributed to the wrong node, and with both on one
  element the loop variable landed on whichever wrapper was built first.
- Two identifiers that look identical but use different Unicode spellings were
  treated as separate variables in the generated code.
- An unclosed or mismatched tag now says which tag it expected and which it
  found, instead of reporting a generic parse failure, and an error inside a
  template-valued attribute is reported at its real line and column in the
  original template.

## v1.3.0

_30 Jun 2026_

Initial release. citry-core provides the Rust-backed bindings for citry: the V3 template parser and compiler, the sandboxed `safe_eval`, and the HTML transform.

It was forked from [django-components/djc-core](https://github.com/django-components/djc-core) at commit [49e20dc](https://github.com/django-components/djc-core/commit/49e20dc); the version continues the djc-core lineage it was forked from.
