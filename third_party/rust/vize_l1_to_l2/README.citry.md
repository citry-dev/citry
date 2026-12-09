# Citry's patched copy of `vize_l1_to_l2`

[vize](https://github.com/ubugeeei-prod/vize) is a Rust port of Vue's
template compiler. `vize_l1_to_l2` turns the parsed template into the
operations that `vize_l4` writes the render function from; this step is
the "lowering". The two crates are vize's newer code path.
`vize_atelier_dom`, the entry point Citry calls, tries the newer path
first and compiles on the older code path (`vize_atelier_core`) when
`vize_l4` refuses a template.

This directory is a locally patched copy of the upstream
`vize_l1_to_l2` 0.868.0 crate. It is not wholly Citry-authored and is not
a separate hosted fork. The source came from the crates.io archive whose
SHA-256 is
`f212ee2aa6fb323d59b5c4005f7ee28f0da482c1fe3238c981bd96c1bcc75282`. The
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
follows stays as written. The lowering decodes the character references
in a directive value by the attribute rule before it parses the value as
JavaScript, as Vue does.

Relative to that archive, the Citry delta is:

- `Cargo.toml`: records the local `0.868.0+citry.1` package version and
  drops the upstream `davinci_storage` benchmark target and its source
  (`benches/`).
- `src/lower/expr/coordinates.rs` and `src/lang/expression.rs`
  (`interpolation_expr_at`): decode an interpolation (`{{ }}`) by the text
  rule rather than the attribute rule, as Vue does, so `{{ 'a&copy=b' }}`
  reads `&copy` as the copyright sign. The attribute rule is right for a
  directive value and wrong for text.
- `src/lower/text/lane/scan.rs`: decodes each `{{ }}` part of a text run
  that mixes text and interpolations (`x {{ a &gt; b }} y`) by the same
  text rule, each reference once, before the emitter adds the `_ctx.`
  prefixes, so the part is JavaScript when it is read. The emitter writes
  the decoded part without decoding it again.
- `src/lang/expression.rs` (`name_expr_at`), `src/lower/binding.rs`, and
  `src/lower/bindop.rs`: lower a dynamic argument (`:[name]`, `@[name]`,
  `#[name]`, `v-model:[name]`, and a custom directive's `[name]`) without
  decoding its character references. The argument is part of the
  attribute name, and HTML never decodes a name, so Vue reads `#[x&amp;y]`
  as `x&amp;y`, which is not JavaScript. Decoding would turn it into the
  valid `x&y`. This crate hands the emitter the text `x&amp;y` as an
  expression that does not parse as JavaScript. The `vize_l4` README
  describes what the emitter does with a slot name like this.
- `src/lower/structural/wrapper.rs`: decodes the `:key` value of a
  `<template v-for>` or `<template v-if>` wrapper and the `:class` value
  of a `<template v-for>` wrapper, which the lowering removes, by the
  attribute rule, each reference once, as Vue does. These values leave the
  lowering as text rather than as a parsed expression, so the decoding on
  the expression path never reaches them; `:key="'&amp;amp;' + i"` keys on
  `'&amp;' + i`.
- `src/lower/element.rs`: drops a static `is` from a `<component>` that
  stays a plain element (inside `v-pre`, and on the element that opens
  it), as Vue's `buildProps` does, so it is not written as an attribute.
  Upstream already keeps `<slot>`, components, and the built-ins plain
  there on the DOM emitter's path.
- `src/lower/table.rs`: when the lowering policy asks for implied table
  sections (`LowerPolicy::with_implied_table_sections`, which the DOM
  path in `vize_l4` sets), the cells of an authored `thead`, `tbody`, or
  `tfoot` are wrapped in an implied `tr`, as the browser does. Upstream
  leaves those cells as direct children. The table rules are a `tbody`
  around rows written directly in a `<table>`, and a `tr` around cells
  written directly in a `<table>` or in a row group (authored or
  implied).

Differences from Vue that remain:

- Vue's `buildProps` also drops `is="vue:..."` from any plain element
  inside `v-pre`; this copy keeps it as an attribute.
- A directive value that is blank only after decoding, such as
  `v-if="&#32;"`, is reported as an invalid expression, where Vue reports
  a missing expression.
- In a Vue 2 template, a filter (`{{ value | f }}`) inside a mixed text
  run whose `{{ }}` holds a character reference is not read as a filter,
  because the Vue 2 filter step compares the decoded part with the
  authored text. Citry compiles only Vue 3 templates.

The crate's own tests are not run from this copy: its integration tests
need development dependencies that the published manifest does not list,
and its unit tests read documentation files from the upstream repository.
One of those upstream tests,
`emit_table::implied_table_sections_policy_keeps_the_html_owners`, expects
no `tr` around the cell of an authored `thead`, so it asserts the upstream
table rule. Citry's regression tests for these changes are in `vize_l4`
(`tests/citry_attribute_entities.rs` and `tests/citry_v_pre_tags.rs`), in
`vize_atelier_dom` (`tests/citry_table_rules.rs`), and in
`crates/citry_vue_compiler/tests/directive_value_entities.rs` and
`static_reference_entities.rs`.

All other source and test files are the upstream crate as archived above.
