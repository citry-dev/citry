# Citry's patched copy of `vize_atelier_dom`

This directory is a locally patched copy of the upstream
`vize_atelier_dom` 0.868.0 crate. It is not wholly Citry-authored and is not
a separate hosted fork. The source came from the crates.io archive whose
SHA-256 is
`f420deaf3f9be8ce852b00cb11c80ad36d755c74485478fccf9e070d9cf9cf1d`; the
upstream repository is <https://github.com/ubugeeei-prod/vize> at commit
`977ba67874aa9db7ad244812a3e2496da64247dc`. Citry identifies the patched
package as `0.868.0+citry.1`. The four patched vize crates
(`vize_atelier_core`, `vize_atelier_dom`, `vize_l1_to_l2`, and `vize_l4`)
share one version, so it moves when any of them changes.

The registry archive's `Cargo.toml.orig` is preserved byte-for-byte as
`Cargo.upstream.toml`, because Cargo reserves `Cargo.toml.orig` when building
a source package. `LICENSE` retains the upstream MIT license text from that
commit.

Relative to that archive, the Citry delta is:

- `Cargo.toml`: records the local `0.868.0+citry.1` package version and
  drops the upstream `davinci` benchmark target and its source.
- `src/compile/stage_options.rs` (`parser_options`): turns on
  `html_tree_construction`, so the parser builds a component template as
  the browser's HTML parser builds the same markup: it adds a `tbody`
  around rows written directly in a `<table>` and a `tr` around cells
  written directly in a row group, moves (and reports) an element the
  browser would move out of a table, and closes elements the browser
  closes implicitly. Citry's server writes HTML from the render function,
  the browser parses that HTML, and Vue hydrates the result, so the render
  must create the elements the browser creates. Vue's own compiler, and
  upstream vize by default, build the template as written. The DOM
  emitter in `vize_l4` makes the same change.

All other source and test files are the upstream crate as archived above.
