//! Citry regression coverage: the DOM compile builds a template's table
//! as the browser's HTML parser does.
//!
//! Citry's server writes HTML from the render function and Vue hydrates
//! the page the browser parsed from it, so a row written directly in a
//! `<table>` must render inside the `tbody` the browser adds.

#![expect(clippy::panic, reason = "tests assert by panicking")]
#![expect(
    clippy::disallowed_methods,
    clippy::disallowed_types,
    reason = "test assertions use std strings"
)]

use vize_atelier_dom::{Allocator, DomCompilerOptions, compile_template_with_options};

/// Compiles `source` with the options Citry uses and returns the render code.
fn render_code(source: &str) -> String {
    let allocator = Allocator::new();
    let (_, errors, result) = compile_template_with_options(
        &allocator,
        source,
        DomCompilerOptions {
            prefix_identifiers: true,
            hoist_static: false,
            cache_handlers: false,
            ..DomCompilerOptions::default()
        },
    );
    assert!(errors.is_empty(), "{source}: {errors:?}");
    result.code.to_string()
}

#[test]
fn a_row_written_in_a_table_renders_inside_an_implied_tbody() {
    let code = render_code("<table><tr><td>a</td></tr></table>");
    let tbody = code
        .find("\"tbody\"")
        .unwrap_or_else(|| panic!("no implied tbody in\n{code}"));
    let tr = code
        .find("\"tr\"")
        .unwrap_or_else(|| panic!("no row in\n{code}"));
    assert!(tbody < tr, "the row is not inside the tbody in\n{code}");
}

#[test]
fn a_cell_written_in_a_table_renders_inside_an_implied_tbody_and_tr() {
    let code = render_code("<table><td>a</td></table>");
    assert!(code.contains("\"tbody\""), "no implied tbody in\n{code}");
    assert!(code.contains("\"tr\""), "no implied tr in\n{code}");
}

#[test]
fn a_cell_written_in_an_authored_row_group_renders_inside_an_implied_tr() {
    for (source, section) in [
        ("<table><thead><th>h</th></thead></table>", "\"thead\""),
        ("<table><tbody><td>a</td></tbody></table>", "\"tbody\""),
        ("<table><tfoot><td>f</td></tfoot></table>", "\"tfoot\""),
    ] {
        let code = render_code(source);
        let section_at = code
            .find(section)
            .unwrap_or_else(|| panic!("no {section} in\n{code}"));
        let tr = code
            .find("\"tr\"")
            .unwrap_or_else(|| panic!("no implied tr in\n{code}"));
        assert!(
            section_at < tr,
            "{source}: the row is not inside the section in\n{code}"
        );
    }
}

#[test]
fn an_element_the_browser_moves_out_of_a_table_is_reported() {
    let allocator = Allocator::new();
    let (_, errors, _) = compile_template_with_options(
        &allocator,
        "<table><tbody><div>row</div></tbody></table>",
        DomCompilerOptions::default(),
    );
    assert!(
        !errors.is_empty(),
        "a foster-parented <div> was not reported"
    );
}
