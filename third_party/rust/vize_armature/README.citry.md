# Citry's patched copy of `vize_armature`

[vize](https://github.com/ubugeeei-prod/vize) is a Rust port of Vue's
template compiler. `vize_armature` is the parser behind
`vize_atelier_core`: it turns template text into the tree that
`vize_atelier_core` compiles. `vize_atelier_dom` also parses every
template with it, to report parse errors. vize's newer code path
(`vize_l1_to_l2` and `vize_l4`) reads the template again with its own
parser, in `vize_l1`.

Two pieces of Citry code parse templates through this crate, by way of the
`vize_atelier_core` re-export: the element walk, which lists a template's
elements, and the hydration plan, which records where the server writes
the comment markers Vue looks for when it attaches to the page.

This directory is a locally patched copy of the upstream
`vize_armature` 0.868.0 crate. It is not wholly Citry-authored and is not
a separate hosted fork. The source came from the crates.io archive whose
SHA-256 is
`f9f9ecd86bae8a8285f8df1b5da15b6e9c907ab02423ce30c2e8499546da01db`. The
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

- `Cargo.toml`: records the local `0.868.0+citry.1` package version and
  drops the upstream `davinci` benchmark target and its source
  (`benches/`).
- `src/parser/element/table.rs` (`handle_in_table_start_tag`): a cell
  (`td` or `th`) written directly in a `thead`, `tbody`, or `tfoot` gets
  an implied `tr`, as it does in the browser. Upstream adds that `tr`
  only when the parser added the `tbody` itself, or when it parses a
  whole HTML page instead of a component template.
  - This runs only when the parser option `html_tree_construction`
    (build the tree as a browser's HTML parser does) is on, and it is off
    by default. With it on, the parser also adds a `tbody` around rows
    written directly in a `<table>`, and a `tr` around cells written
    directly in a `<table>`. `vize_atelier_dom`, and Citry's element walk
    and hydration plan, turn the option on. Citry's server writes HTML
    from the render function (the JavaScript that builds a component's
    elements), the browser parses that HTML, and Vue then attaches to the
    result, so the render must create the elements the browser creates.
    Vue's own compiler, and upstream vize by default, build the template
    as written.
  - The patched `vize_l1_to_l2` applies the same rule when it lowers a
    template for `vize_l4`.

Two Citry tests cover this change. `tests/citry_table_rules.rs` in
`vize_atelier_dom` compiles through that crate's entry point. Its output
comes from the newer code path, where `vize_l1_to_l2` adds the `tr`, so it
does not exercise this parser's rule.
`crates/citry_vue_compiler/tests/table_rules.rs` compiles each case on the
newer code path alone and on the older one alone (through
`vize_atelier_dom`'s `compile_template_legacy_with_options`), and the older
path is the one that uses this rule.

The upstream unit test `html_tree_construction_restore_the_html_owners`
(`src/parser/tests/table_rows.rs`) asserts the upstream rule for
`<table><thead><th>`. The crate's unit tests do not build from the
archive, because they use `insta`, which the published manifest does not
list, so none of them run, including that test.

All other source and test files are the upstream crate as archived above.
