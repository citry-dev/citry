//! Tables built by the browser's rules, on both of vize's code paths.
//!
//! Citry's server writes HTML from the render function, the browser parses
//! that HTML, and Vue attaches to the result, so the render must create the
//! `tbody` and `tr` elements the browser adds around rows and cells written
//! directly in a table or in a `thead`, `tbody` or `tfoot`. Vize compiles on
//! its newer code path (the `vize_l1_to_l2` lowering and the `vize_l4`
//! emitter) when it can and falls back to the `vize_atelier_core` code
//! generator; each case runs on each path alone, with the options Citry uses.

#![allow(clippy::disallowed_macros)]

use vize_atelier_dom::{Allocator, DomCompilerOptions, compile_template_legacy_with_options};
use vize_l1_to_l2::LegacyCaps;
use vize_l4::targets::dom::artifact::{DomEmitOptions, emit_dom_source_with_options};

/// (template, the tags the render creates, in order)
const CASES: &[(&str, &[&str])] = &[
    (
        "<table><tr><td>a</td></tr></table>",
        &["table", "tbody", "tr", "td"],
    ),
    ("<table><td>a</td></table>", &["table", "tbody", "tr", "td"]),
    (
        "<table><thead><th>h</th></thead></table>",
        &["table", "thead", "tr", "th"],
    ),
    (
        "<table><tbody><td>a</td></tbody></table>",
        &["table", "tbody", "tr", "td"],
    ),
    (
        "<table><tfoot><td>f</td></tfoot></table>",
        &["table", "tfoot", "tr", "td"],
    ),
];

/// The newer code path alone, as Citry compiles.
fn emit_newer(source: &str) -> String {
    let allocator = Allocator::new();
    let options = DomEmitOptions {
        prefix_identifiers: true,
        hoist_static: false,
        ..DomEmitOptions::DEFAULT
    };
    emit_dom_source_with_options(&allocator, source, LegacyCaps::VUE3, &options)
        .map(|emitted| emitted.assembled().to_string())
        .unwrap_or_else(|error| panic!("vize_l4 refused {source:?}: {error:?}"))
}

/// The `vize_atelier_core` code path alone, as Citry compiles.
fn emit_older(source: &str) -> String {
    let allocator = Allocator::new();
    let options = DomCompilerOptions {
        prefix_identifiers: true,
        hoist_static: false,
        cache_handlers: false,
        ..DomCompilerOptions::default()
    };
    let (_, errors, result) = compile_template_legacy_with_options(&allocator, source, options);
    assert!(errors.is_empty(), "{source}: {errors:?}");
    result.code.to_string()
}

/// The quoted tag names in the render code, in the order they appear.
fn created_tags(code: &str, tags: &[&str]) -> Vec<String> {
    let mut found: Vec<(usize, String)> = Vec::new();
    for tag in ["table", "thead", "tbody", "tfoot", "tr", "td", "th"] {
        let quoted = format!("\"{tag}\"");
        found.extend(
            code.match_indices(&quoted)
                .map(|(at, _)| (at, (*tag).to_owned())),
        );
    }
    found.sort();
    let found: Vec<String> = found.into_iter().map(|(_, tag)| tag).collect();
    assert_eq!(found.len(), tags.len(), "{code}");
    found
}

#[test]
fn rows_and_cells_get_the_owners_the_browser_adds_on_both_code_paths() {
    for (source, tags) in CASES {
        for (path, code) in [("newer", emit_newer(source)), ("older", emit_older(source))] {
            assert_eq!(
                created_tags(&code, tags),
                *tags,
                "{path} path, {source}\n{code}"
            );
        }
    }
}
