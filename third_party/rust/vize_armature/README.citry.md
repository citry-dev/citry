# Citry's patched copy of `vize_armature`

[vize](https://github.com/ubugeeei-prod/vize) is a Rust port of Vue's
template compiler. `vize_armature` is its template parser: it turns
template text into the tree that `vize_atelier_core` and
`vize_atelier_dom` compile, and Citry's own element walk and hydration
plan parse templates through it (by way of the `vize_atelier_core`
re-export).

This directory is a locally patched copy of the upstream
`vize_armature` 0.868.0 crate. It is not wholly Citry-authored and is not
a separate hosted fork. The source came from the crates.io archive whose
SHA-256 is
`f9f9ecd86bae8a8285f8df1b5da15b6e9c907ab02423ce30c2e8499546da01db`. The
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

Relative to that archive, the Citry delta is:

- `Cargo.toml`: records the local `0.868.0+citry.1` package version and
  drops the upstream `davinci` benchmark target and its source
  (`benches/`).
- `src/parser/element/table.rs` (`handle_in_table_start_tag`): with
  `html_tree_construction` on, a cell (`td` or `th`) written directly in
  an authored `thead`, `tbody`, or `tfoot` also gets an implied `tr`, as
  the browser adds one. Upstream adds that `tr` only for a cell inside a
  `tbody` that the parser implied itself (a whole-document parse also
  adds it in an authored row group). With the option on, the table
  rules are a `tbody` around rows written directly in a `<table>`, and a
  `tr` around cells written directly in a `<table>` or in a row group
  (authored or implied); the browser does the same. The option is
  off by default. `vize_atelier_dom` and Citry's own element walk turn it
  on, because Citry's server writes HTML from the render function, the
  browser parses that HTML, and Vue hydrates the result, so the render
  must create the elements the browser creates. Vue's own compiler, and
  upstream vize by default, build the template as written. The patched
  `vize_l1_to_l2` applies the same rule when it lowers a template for
  `vize_l4`.

The Citry regression test for this change is `tests/citry_table_rules.rs`
in `vize_atelier_dom`, which compiles through this parser. The upstream
unit test `html_tree_construction_restore_the_html_owners`
(`src/parser/tests/table_rows.rs`) asserts the upstream rule for
`<table><thead><th>`. The crate's unit tests do not build from the
archive, because they use `insta`, which the published manifest does not
list, so that test does not run.

All other source and test files are the upstream crate as archived above.
