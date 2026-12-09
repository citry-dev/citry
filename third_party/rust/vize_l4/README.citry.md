# Citry's patched copy of `vize_l4`

[vize](https://github.com/ubugeeei-prod/vize) is a Rust port of Vue's
template compiler. `vize_l4` writes the render function (the JavaScript
that builds a component's elements) on vize's newer code path: its DOM
emitter takes the operations that `vize_l1_to_l2` lowers the template to
and writes the JavaScript from them. `vize_atelier_dom`, the entry point
Citry calls, tries the newer path first. When the emitter refuses a
template (reports that it cannot write it), `vize_atelier_dom` compiles
the template on the older code path, in `vize_atelier_core`, which
reports any error in it. "Refuses" below means exactly that.

This directory is a locally patched copy of the upstream `vize_l4` 0.868.0
crate. It is not wholly Citry-authored and is not a separate hosted fork.
The source came from the crates.io archive whose SHA-256 is
`4d36773c05b22479042c37ef03a85d0090531dc07c5a87dd3b0c6cce8f010276`. The
archive's `.cargo_vcs_info.json` names the upstream repository,
<https://github.com/ubugeeei-prod/vize>, at commit
`977ba67874aa9db7ad244812a3e2496da64247dc`, but records `"dirty": true`
(the archive was packaged from a tree with uncommitted changes), so the
archive, not the commit, is the source. Citry identifies the patched
package as `0.868.0+citry.1`. The five patched vize crates
(`vize_armature`, `vize_atelier_core`, `vize_atelier_dom`,
`vize_l1_to_l2`, and `vize_l4`) share one version, so it moves when any
of them changes.

The registry archive's `Cargo.toml.orig` is preserved byte-for-byte as
`Cargo.upstream.toml`, because Cargo reserves `Cargo.toml.orig` when building
a source package. `LICENSE` retains the upstream MIT license text from that
commit.

HTML decodes character references by two rules, which the notes below
call the text rule and the attribute rule. In text, every reference is
decoded. In an attribute value, a legacy name (a named reference HTML
also accepts without `;`, such as `&copy`) that `=` or a letter or digit
follows stays as written.

Relative to that archive, the Citry delta is:

- `Cargo.toml`: records the local `0.868.0+citry.1` package version and
  registers the `citry_attribute_entities`,
  `citry_event_handler_statements`, `citry_event_key_modifiers`,
  `citry_runtime_directives`, and `citry_v_pre_tags` regression targets.
- `src/framework/vue/dom/budget.rs` and
  `src/framework/vue/dom/budget/capture.rs`: parse with
  `html_tree_construction` on and lower with
  `LowerPolicy::with_implied_table_sections`, so the emitter builds a table
  as the browser's HTML parser builds the same markup. The table rules are
  a `tbody` around rows written directly in a `<table>`, and a `tr` around
  cells written directly in a `<table>` or in a row group (authored or
  implied); the browser does the same. Citry's server writes HTML from the
  render function, the browser parses that HTML, and Vue hydrates the
  result, so the render must create the elements the browser creates.
  Vue's own compiler, and upstream vize by default, build the template as
  written. The patched `vize_atelier_dom` parser makes the same change
  for the older code path. The `tr` around cells in an authored row group
  comes from the patched `vize_l1_to_l2`.
- `src/targets/dom/artifact/entity.rs`: every decoder reads each character
  reference once, so a written `&amp;#40;` in text or an attribute value
  reads as `&#40;`, as in Vue and the browser. Upstream's
  `decode_html_entities` turned `&amp;#40;` and `&amp;#41;` into `(` and
  `)`; the patched copy decodes text by the text rule alone, and
  `decode_ssr_static_text` follows the same rule.
- `src/targets/dom/artifact/js.rs`: adds `escape_js_attribute_string`,
  which decodes an attribute value by the attribute rule before escaping
  it, so `href="?q=x&region=eu"` keeps its `&region`. It also adds
  `escape_js_name`, which escapes a name without decoding it, because HTML
  never decodes a reference in a name. Text keeps the text rule
  (`escape_js_string`), as `@vue/compiler-dom` does.
  - Static attribute values, static `class` and `style`, a static `key` (on
    elements, `v-for` rows, `v-if` branches, and `<template>` wrappers),
    a slot outlet's `name`, slot props, and hoisted or linked attribute
    pairs go through `escape_js_attribute_string`
    (`builtin.rs`, `hoist/props.rs`, `links.rs`, `outlet.rs`,
    `outlet_props.rs`, `props_class.rs`, `props_object/bind_pair.rs`,
    `tpl.rs`, `tpl/fragment.rs`, `vfor/keys.rs`, and `vif/keys.rs`, all
    under `src/targets/dom/artifact/`). `builtin.rs` covers a static `is`
    on `<component>`.
  - Slot names written as `#name`, slot prop names, the attribute names
    that a `<template>` wrapper or a static prop writes, directive binding
    names, kept comments, and directive and `v-model` modifiers go through
    `escape_js_name` (`children.rs`, `create_slots/entry.rs`,
    `directive.rs`, `model_key.rs`, `outlet_props.rs`,
    `props_static/hoist_pair.rs`, `slots/params.rs`, and
    `tpl/fragment.rs`). So `#a&copy` names the slot `a&copy`, and a kept
    comment keeps its references as written, as Vue does.
  - One known difference from Vue remains: for a legacy name that a
    letter or digit continues, such as `a&notin`, Vue writes `a¬in`,
    while the browser and this copy keep it as written.
- `src/targets/dom/artifact/style.rs`: decodes a static `style` before
  splitting it at `;`, as Vue does, so a `&quot;` inside a declaration
  stays in it. It then escapes each part with `escape_js_name`, because
  the text is already decoded.
- `src/targets/dom/artifact/cx.rs`, `html.rs`, `props_value.rs`,
  `props_class.rs`, `style.rs`, `vif.rs`, `children.rs`, `prefix.rs`, and
  `transform_expr.rs`: read a directive value or an interpolation as it
  arrives from the lowering, without decoding it again. The lowering
  (`vize_l1_to_l2`) decodes a directive value by the attribute rule and an
  interpolation by the text rule, as Vue does, so a second decode would
  turn a written `&amp;amp;` into `&`, where Vue reads `&amp;`. When the
  lowering decoded a value, `prefix.rs` (`decoded_padding`) decodes the
  quoted value from the template by the attribute rule to recover the
  whitespace around it. It recovers no whitespace, and the emitter uses
  the text without its padding, when the span covers only part of a value
  (such as a `v-for` alias), when the value ends in a line comment, or
  when a reference decodes to whitespace at either end.
  `TransformContent::Decoded` reads the same text as
  `TransformContent::Padded`.
- `src/targets/dom/artifact/prefix.rs`, `prefix/rewrite.rs`,
  `prefix/rewrite/reparse.rs`, `prefix/handler.rs`, and `on/wrapped.rs`:
  apply the same statement rule as the patched `vize_atelier_core`: only an
  event handler whose text contains `;` may be read as a list of
  statements, as `@vue/compiler-core`'s `processExpression` reads it, and
  `handler_source_is_expression` admits a handler only when its whole text
  is one expression. Everywhere else a statement is refused. The wrapped
  parse of a value (and its TypeScript check) must also read the whole
  text as one parenthesized expression (`wraps_whole_text`), so text that
  closes the added `(` early, such as `a), b(), (c`, is refused rather
  than written as several expressions; Vue accepts that text, so this
  copy is stricter there. `prefix/handler.rs` and `on/wrapped.rs` also
  write trailing line comments in an event handler as block comments, so
  a `// note` cannot hide the closing `}` or the `,` before the next prop.
  `prefix/shorthand_scope.rs` updates its tests for the new
  `rewrite_expression` argument. One difference from Vue remains: for
  `@click="() => run(); log()"`, Vue checks only the first statement,
  takes the text for a function, and writes it unwrapped, which does not
  parse; this copy writes the block form
  `$event => {() => _ctx.run(); _ctx.log()}`.
- `src/targets/dom/artifact/on.rs`, `on/tests.rs`, and `props_object.rs`:
  apply the same key-modifier rule as the patched `vize_atelier_core`: a
  key modifier stays only on a keyboard event (Vue's test on the handler
  key, `onkeyup`, `onkeydown`, or `onkeypress`, lowercased) or on a
  dynamic event name, and `.left` and `.right` are checked both as mouse
  buttons and as keys on a dynamic name. So the emitter writes the
  listener and patch flag that `@vue/compiler-dom` writes. The element kind
  is passed down because it decides the handler key that the keyboard
  check reads.
- `src/targets/dom/artifact/tpl.rs`: a single element, component, or slot
  outlet with its own `key` stays inside the branch Fragment (Vue's
  wrapper that holds nodes without an element of its own) of a
  `<template v-if>`, and a single element with its own `key` keeps the
  row Fragment of a `<template v-for>`, so Vue sees both the branch or
  loop key and the child's own key.
- `src/targets/dom/artifact/directive.rs`: writes every custom-directive
  modifier key quoted and escaped (`{ "debounce": true }`), so a modifier
  name can never end the string or the object early. Vue writes an
  identifier modifier bare (`{ debounce: true }`); the two mean the same.
  The patched `vize_atelier_core` uses the same rule; its README names the
  upstream test that this makes fail on purpose.
- `src/targets/dom/artifact/create_slots/entry.rs`, `slots.rs`, and
  `slots/params.rs`: refuse a dynamic slot name that is not JavaScript,
  such as `#[x&amp;y]`, in the linked and the plain writer alike, so
  `vize_atelier_core` reports it as an invalid expression, as Vue does,
  rather than the emitter writing an empty name.
- `tests/citry_runtime_directives.rs`: adds Citry coverage for custom,
  `v-show`, and `v-model` wrappers in unwrapped loops, modifier-key
  escaping, and keyed loop and conditional children (elements,
  components, and slot outlets in `<template v-if>` branches). Each case
  runs with Citry's options (`prefix_identifiers` on, static hoisting and
  handler caching off) and with upstream's default options.
- `tests/citry_event_key_modifiers.rs`: adds Citry coverage for the
  key-modifier rule, compared with the output of `@vue/compiler-dom`
  3.5.42.
- `tests/citry_attribute_entities.rs`: adds Citry coverage for the
  attribute rule in static, bound, `v-html`, `v-for` key, slot, and
  component attributes, and for names that stay as written, compared with
  the output of `@vue/compiler-dom` 3.5.44. It also checks that bound
  values, `class`, `style`, `v-if`, `v-html`, interpolations, and a
  `<template v-for>` key are decoded once.
- `tests/citry_v_pre_tags.rs`: adds Citry coverage for `v-pre`: a slot, a
  component, and each built-in (`<component>`, `<teleport>`,
  `<keep-alive>`, `<transition>`) stay plain elements inside `v-pre` and
  on the element that opens it, and `is` is dropped on a plain
  `<component>`. The lowering in `vize_l1_to_l2` makes these decisions.
- `tests/citry_event_handler_statements.rs`: adds Citry coverage for the
  statement rule in event handlers, interpolations, and conditions (with
  and without TypeScript when the `typescript` feature is on), for text
  that closes the wrapping parenthesis early, for handlers that start
  with a function, for a TypeScript handler reference, and for trailing
  line comments with and without identifier prefixing.

The archive's own unit tests and the `native_dom_file` and
`native_dom_props` targets do not build from this copy, before or after the
delta, because they read fixtures and a `davinci_test_support` crate that
the archive does not ship. Run Citry's regression targets by name (with
`--test`).

All other source and test files are the upstream crate as archived above.
