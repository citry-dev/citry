# Citry's patched copy of `vize_atelier_core`

[vize](https://github.com/ubugeeei-prod/vize) is a Rust port of Vue's
template compiler. `vize_atelier_core` writes the render function (the
JavaScript that builds a component's elements) from the tree that
`vize_armature` parsed. It is vize's older code path: `vize_atelier_dom`,
the entry point Citry calls, tries the newer path (`vize_l1_to_l2` and
`vize_l4`) first and compiles on this one when `vize_l4` refuses a
template (reports that it cannot write it). This crate also re-exports
the parser. Two pieces of Citry code parse templates through that
re-export: the element walk, which lists a template's elements, and the
hydration plan, which records where the server writes the comment markers
Vue looks for when it attaches to the page.

This directory is a locally patched copy of the upstream
`vize_atelier_core` 0.868.0 crate. It is not wholly Citry-authored and is
not a separate hosted fork. The source came from the crates.io archive
whose SHA-256 is
`159e451c5f78a945bfb6f6fca8c5b3136c12adccaf5be455636c48d3478b8745`. The
archive's `.cargo_vcs_info.json` names the upstream repository,
<https://github.com/ubugeeei-prod/vize>, at commit
`977ba67874aa9db7ad244812a3e2496da64247dc`, but records `"dirty": true`
(the archive was packaged from a tree with uncommitted changes), so the
archive, not the commit, is the source. Citry names the patched package
`0.868.0+citry.1`; the `+citry.1` part counts Citry's own revisions. The
five patched vize crates (`vize_armature`, `vize_atelier_core`,
`vize_atelier_dom`, `vize_l1_to_l2`, and `vize_l4`) always carry the same
version, so the counter rises for all five when any one changes.

The registry archive's `Cargo.toml.orig` is preserved byte-for-byte as
`Cargo.upstream.toml`, because Cargo reserves `Cargo.toml.orig` when building
a source package. The archive ships no `LICENSE`, so `LICENSE` here is the
upstream MIT license text from that commit.

HTML decodes character references by two rules, which the notes below
call the text rule and the attribute rule. In text, every reference is
decoded. In an attribute value, a legacy name (a named reference HTML
also accepts without `;`, such as `&copy`) that `=` or a letter or digit
follows stays as written.

Relative to that archive, the Citry delta is:

- `Cargo.toml`: records the local `0.868.0+citry.1` package version,
  registers the `event_handler_statements`, `event_key_modifiers`, and
  `v_for_unwrapped_runtime_directives` regression targets, depends
  directly on `vize_l1` 0.868.0 (the crate whose decoder `vize_armature`,
  the parser, already uses) for `src/entity.rs`, and drops the upstream
  `davinci` benchmark target and its source.
- `src/codegen/helpers.rs`, `src/codegen/helpers/escape_gate.rs`, and
  `src/codegen/helpers/creusot.rs`: `escape_js_string` escapes the text it
  is given without decoding it, because the parser has already decoded
  text and attribute values, so a written `&amp;#40;` shows `&#40;`, as in
  Vue and the browser. `decode_html_entities` (upstream's helper, used
  only by `escape_js_string`) is not in this copy. The fast-path check in
  `escape_gate.rs` (a cheap test that lets a plain string skip the
  escape) does not flag `&`, because the escape leaves a character
  reference as written. The check's comments, and the proof in
  `escape_gate.rs` and `creusot.rs` (Creusot is the tool upstream uses to
  prove the check correct), define a rewritten character as one the
  escape changes.
- `src/entity.rs` and `src/lib.rs`: add `authored_expression_text` and
  `authored_expression_str`, which return the text Vue reads from an
  expression written in the template: a directive value decoded by the
  attribute rule, and an interpolation's text decoded by the text rule.
  Each character reference is decoded once, by `vize_l1`'s decoder, the
  one the parser itself uses.
- `src/codegen/props/events.rs`, `src/codegen/props/v_model.rs`,
  `src/codegen/slots/params.rs`, `src/lane/context.rs`,
  `src/lane/element.rs`, `src/lane/patterned_template/syntax.rs`,
  `src/lane/structural.rs`, `src/lane/traverse.rs`,
  `src/steps/expression.rs`, `src/steps/expression/normalize.rs`,
  `src/steps/legacy.rs`, `src/steps/text.rs`, `src/steps/v_memo.rs`,
  `src/steps/v_model.rs`, and `src/steps/v_slot.rs`: some compile steps go
  back to the template source and read an expression's text again, by its
  position there. Each of these re-reads goes through
  `authored_expression_text` (or `authored_expression_str`), so the step
  sees the same decoded text that the parser hands over for a simple
  expression. Arguments and other names stay as written.
  `take_structural_directive` takes the allocator for the decoded copy.
  Two re-reads use the text as written, because they only ask whether the
  text is a simple identifier: one in
  `src/codegen/patch_flag/authored_const.rs` and one in
  `src/codegen/props/scan.rs`. An identifier written with a character
  reference there only loses an optimization; the output stays valid.
- `src/codegen/element/directives.rs`: writes every custom-directive
  modifier name as a quoted and escaped JavaScript object key. A modifier
  name is text the template author writes: the parser reports a `"` in an
  attribute name but keeps it in the name, and upstream escapes a quoted
  key only when it holds a backslash, so `v-foo.a"b` would end the string
  early. Vue writes an identifier key bare (`{ bar: true }`), so the
  output differs from Vue in spelling only. The `vize_l4` DOM emitter uses
  the same rule. Because of this rule, the upstream test
  `empty_directive_values::empty_custom_values_preserve_whole_argument_and_modifier_positions`,
  which expects `{ bar: true }`, fails on purpose. Run Citry's regression
  targets by name (with `--test`) rather than the crate's whole suite.
- `src/codegen/v_for/generate.rs` and `src/codegen/v_for/helpers.rs`: keep
  a keyed single child of `<template v-for>` inside the per-row Fragment
  (Vue's wrapper that holds nodes without an element of its own) rather
  than making it the row's root. The template key identifies the row;
  the child's own key can change on its own, which makes Vue create a new
  element for that row. `has_element_key` detects a static `key` and a
  `:key` binding.
- `src/codegen/v_if/branch.rs`: keeps a keyed single child inside the
  conditional branch Fragment rather than treating the child as the
  branch's identity.
- `src/steps/expression/scope.rs` (`is_template_global`): leaves
  `window`, `document`, `navigator`, `globalThis`, `Function`, `Promise`,
  `Proxy`, `Reflect`, `WeakMap`, `WeakSet`, `exports` and `module`
  unprefixed in a template expression, as vize 0.420.0 did. Vue's own list
  of globals leaves them out and reads them from the component
  (`_ctx.window`), which breaks Citry templates that write, for example,
  `new window.FormData($event.target)`. `vize_l4` makes the same change.
  `crates/citry_vue_compiler/tests/host_globals.rs` covers both code
  paths.
- `src/steps/expression.rs`, `src/steps/expression/rewrite.rs`,
  `src/steps/expression/reparse.rs`, `src/steps/expression/parse_checks.rs`,
  `src/steps/expression/inline_handler.rs`, and
  `src/steps/expression/collector/setup_write.rs`: read text as a list of
  statements only for an event handler that contains `;`, as
  `@vue/compiler-core` does, and report every other statement as an invalid
  expression, including when the text is read as TypeScript. Upstream
  accepts a statement in any position and then writes it where only an
  expression is valid, such as `$event => (if (ok) run())`.
  `rewrite_expression` and `rewrite_reparsed` take the rule as an
  `as_raw_statements` argument; `setup_write.rs` holds unit tests that
  call `rewrite_expression`. One difference from Vue remains: for
  `@click="() => run(); log()"`, Vue checks only the first statement,
  takes the text for a function, and writes it unwrapped, which does not
  parse; this copy writes the block form
  `$event => {() => _ctx.run(); _ctx.log()}`.
- `src/codegen/expression/generate.rs` and
  `src/steps/expression/inline_handler.rs`: write line comments in an event
  handler as block comments, so a trailing `// note` cannot hide the closing
  `}` of `$event => {...}` or the `,` before the next prop.
- `src/codegen/props/events.rs` and `src/codegen/patch_flag.rs`: keep a key
  modifier such as `.enter` only on a keyboard event or a dynamic event
  name, as `@vue/compiler-dom` does, and drop it on any other event instead
  of wrapping the handler in `withKeys`. An event counts as a keyboard event
  when its handler key, lowercased, is `onkeyup`, `onkeydown`, or
  `onkeypress`. On a dynamic event name, `.left` and `.right` are checked
  both as keys and as mouse buttons. A click whose key modifier was
  dropped gets the same patch flag as in Vue (the number that tells Vue
  what to recheck when it updates), without `NEED_HYDRATION` (the flag
  that makes Vue attach the element's listeners when it attaches to
  server-written HTML, which Vue calls hydration). Two differences from
  Vue remain: this copy drops `.native` as a modifier, where Vue reads it
  as a key name, and a click with `.native` still gets `NEED_HYDRATION`.
  Citry's template parser rejects `.native` on a listener whose event name
  is written statically and is not `keydown`, `keyup`, or `keypress`, so a
  click with `.native` does not reach this compiler from a Citry template.
- `tests/v_for_unwrapped_runtime_directives.rs`: adds regression coverage
  for custom, `v-show`, and `v-model` directives on the only element
  inside a `<template v-for>` (Vue writes that element as the row's root,
  with no Fragment around it), modifier-key escaping, keyed loop and
  conditional children, mixed directives, and ordinary versus multi-child
  loop shapes.
- `tests/event_key_modifiers.rs`: adds regression coverage for key, mouse
  button, and unknown modifiers on keyboard, non-keyboard, component, and
  dynamic events, compared with the output of `@vue/compiler-dom` 3.5.42.
- `tests/event_handler_statements.rs`: adds regression coverage for the
  statement rule in event handlers, bound attributes, interpolations,
  conditions, and loop sources (with and without TypeScript), for handlers
  that start with a function, for a TypeScript handler reference, and for
  trailing line comments with and without identifier prefixing.

The crate's unit tests and several upstream integration tests do not build
from the registry archive, which leaves out their dev-dependencies (`insta`,
`davinci_harness`, `vize_l1_to_l2`) and the fixture files they read from the
upstream repository. That is the same for the unpatched archive.

All other source and test files are the upstream crate as archived above.
