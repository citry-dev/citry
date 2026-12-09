# Citry's patched copy of `vize_atelier_dom`

[vize](https://github.com/ubugeeei-prod/vize) is a Rust port of Vue's
template compiler. `vize_atelier_dom` is the entry point Citry calls to
compile a template for the browser. It parses the template with
`vize_armature`, then tries vize's newer code path: `vize_l1_to_l2` lowers
the template into operations (typed nodes for elements, text, `v-if`, and
so on), and `vize_l4` writes the render function from them. The render
function is the JavaScript that builds a component's elements. When the
newer path refuses a template (reports that it cannot write it),
`vize_atelier_dom` compiles the template on the older code path, in
`vize_atelier_core`.

This directory is a locally patched copy of the upstream
`vize_atelier_dom` 0.868.0 crate. It is not wholly Citry-authored and is not
a separate hosted fork. The source came from the crates.io archive whose
SHA-256 is
`f420deaf3f9be8ce852b00cb11c80ad36d755c74485478fccf9e070d9cf9cf1d`. The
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

Relative to that archive, the Citry delta is:

- `Cargo.toml`: records the local `0.868.0+citry.1` package version,
  registers the `citry_table_rules` regression target, and drops the
  upstream `davinci` benchmark target and its source.
- `src/compile/stage_options.rs` (`parser_options`): turns on the parser
  option `html_tree_construction` (build the tree as a browser's HTML
  parser does), so `vize_armature` builds a component template as the
  browser builds the same markup. The option is off by default. With it
  on, a `tbody` goes around rows written directly in a `<table>`, a `tr`
  around cells written directly in a `<table>`, and a `tr` around a cell
  (`td` or `th`) written directly in a `thead`, `tbody`, or `tfoot`, as
  the browser does. That last `tr` comes from the patched
  `vize_armature` on the older code path and from the patched
  `vize_l1_to_l2` on the newer one. The parser also moves (and reports)
  an element the browser would move out of a table, and closes elements
  the browser closes implicitly. Citry's server writes HTML from the
  render function, the browser parses that HTML, and Vue then attaches to
  the result, so the render must create the elements the browser creates.
  Vue's own compiler, and upstream vize by default, build the template as
  written. `vize_l4` sets the same option for the newer code path.
- `tests/citry_table_rules.rs`: adds Citry coverage for the table rules.
  A row written in a `<table>` renders inside an implied `tbody`, a cell
  written in a `<table>` renders inside an implied `tbody` and `tr`, a
  cell written in a `thead`, `tbody`, or `tfoot` renders inside an
  implied `tr`, and an element the browser moves out of a table is
  reported. The test compiles through the entry point, so it runs the
  newer code path.
  `crates/citry_vue_compiler/tests/table_rules.rs` runs each table case
  on both code paths.

Upstream's `table_control_flow::authored_table_section_cells_are_not_wrapped_in_an_implicit_row`
asserts the upstream table rule. It lives in the `integration` target,
which does not build from the archive (its tests use `insta`, which the
published manifest does not list), so it does not run. Run Citry's
regression target by name with `--test citry_table_rules`.

All other source and test files are the upstream crate as archived above.
