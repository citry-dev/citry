//! Browser globals in template expressions, on both of vize's code paths.
//!
//! Vue's compiler leaves only a short list of JavaScript globals, such as
//! `Math` and `JSON`, unprefixed, and reads every other name from the
//! component (`_ctx.window`). Citry's patched copies also leave the names
//! vize 0.420.0 left alone, such as `window` and `document`, so a template
//! that writes `new window.FormData($event.target)` keeps working. Vize
//! compiles on its newer code path (the `vize_l1_to_l2` lowering and the
//! `vize_l4` emitter) when it can and falls back to the `vize_atelier_core`
//! code generator; each case runs on each path alone.

#![allow(clippy::disallowed_macros)]

use vize_atelier_dom::{Allocator, DomCompilerOptions, compile_template_legacy_with_options};
use vize_l1_to_l2::LegacyCaps;
use vize_l4::targets::dom::artifact::{DomEmitOptions, emit_dom_source_with_options};

/// (template, a part of the render code for it)
const CASES: &[(&str, &str)] = &[
    (
        r#"<form @submit.prevent="r = new window.FormData($event.target)"></form>"#,
        "_ctx.r = new window.FormData($event.target)",
    ),
    (
        r#"<p :title="document.title + navigator.language">t</p>"#,
        "document.title + navigator.language",
    ),
    (
        r#"<p>{{ globalThis.x ?? Promise.name }}</p>"#,
        "globalThis.x ?? Promise.name",
    ),
    // A name outside both lists still reads from the component.
    (r#"<p>{{ location }}</p>"#, "_ctx.location"),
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

#[test]
fn browser_globals_stay_unprefixed_on_both_code_paths() {
    for (source, expected) in CASES {
        for (path, code) in [("newer", emit_newer(source)), ("older", emit_older(source))] {
            assert!(
                code.contains(expected),
                "{path} path, {source}\nexpected {expected}\nin\n{code}"
            );
        }
    }
}
