//! Citry regressions for runtime directives on unwrapped template loop items,
//! and for the keys that component and slot children keep inside a
//! `<template v-if>` branch.

#![allow(
    clippy::disallowed_macros,
    clippy::disallowed_types,
    clippy::disallowed_methods
)]

use vize_l0::Allocator;
use vize_l1_to_l2::lower::LegacyCaps;
use vize_l4::targets::dom::artifact::{DomEmitOptions, emit_dom_source_with_options};

/// Parse, lower and emit `source` with the options Citry compiles with:
/// identifier prefixing on, static hoisting and handler caching off.
fn assembled(source: &str) -> String {
    let mut options = DomEmitOptions::DEFAULT;
    options.prefix_identifiers = true;
    options.hoist_static = false;
    options.cache_handlers = false;
    emit(source, &options)
}

/// The same with upstream's default options (no prefixing, static hoisting
/// on), the options these assertions were first observed with. Each case runs
/// both ways, so a fix that holds for only one option set shows up here.
fn assembled_default(source: &str) -> String {
    emit(source, &DomEmitOptions::DEFAULT)
}

fn emit(source: &str, options: &DomEmitOptions) -> String {
    let allocator = Allocator::new();
    emit_dom_source_with_options(&allocator, source, LegacyCaps::VUE3, options)
        .map(|emitted| emitted.assembled().to_string())
        .unwrap_or_else(|error| panic!("emit refused {source:?}: {error:?}"))
}

/// Both outputs for `source`, with the prefix each one writes before a name
/// read from the component (`_ctx.` with prefixing, nothing without).
fn both(source: &str) -> [(String, &'static str); 2] {
    [
        (assembled(source), "_ctx."),
        (assembled_default(source), ""),
    ]
}

fn loop_body(output: &str) -> &str {
    let (_, after_render_list) = output
        .split_once("_renderList(")
        .expect("template loop emits renderList");
    let (_, body) = after_render_list
        .split_once("=> {")
        .expect("renderList emits a loop callback");
    body
}

fn input_element(output: &str) -> usize {
    [
        "_createElementBlock(\"input\"",
        "_createElementVNode(\"input\"",
        "_createVNode(\"input\"",
    ]
    .into_iter()
    .find_map(|call| output.find(call))
    .unwrap_or_else(|| panic!("render output has no input element call: {output}"))
}

#[test]
fn template_v_for_unwrapped_root_keeps_runtime_directive_wrappers() {
    // `item` is the loop alias, so neither option set prefixes it.
    for (source, expected) in [
        (
            r#"<template v-for="item in blocks"><div v-masonry-tile :class="item.class"></div></template>"#,
            "_directive_masonry_tile",
        ),
        (
            r#"<template v-for="item in blocks"><div v-show="item.visible"></div></template>"#,
            "[_vShow, item.visible]",
        ),
        (
            r#"<template v-for="item in blocks"><input v-model="item.name"></template>"#,
            "[_vModelText, item.name]",
        ),
    ] {
        for (output, _) in both(source) {
            assert!(output.contains("_withDirectives("), "{source}: {output}");
            assert!(output.contains(expected), "{source}: {output}");
        }
    }
}

#[test]
fn runtime_directive_modifier_names_are_valid_javascript_properties() {
    let source = r#"<template v-for="item in blocks"><input v-timing.debounce.30ms="item.handler"></template>"#;
    for (output, _) in both(source) {
        assert!(
            output.contains(r#"{ "debounce": true, "30ms": true }"#),
            "{output}"
        );
    }
}

#[test]
fn keyed_loop_child_stays_scoped_inside_the_row_fragment() {
    let keyed = r#"<template v-for="item in blocks" :key="item.id"><input key="citryReplacementRevision" v-model="item.name"></template>"#;
    for (keyed_row, _) in both(keyed) {
        let keyed_body = loop_body(&keyed_row);
        let keyed_row_fragment = keyed_body
            .find("_createElementBlock(_Fragment, { key: item.id }")
            .expect("the keyed loop item is a Fragment keyed by item.id");
        let keyed_child = input_element(keyed_body);
        assert!(keyed_row_fragment < keyed_child, "{keyed_row}");
        assert!(
            keyed_body[keyed_child..].contains(r#"key: "citryReplacementRevision""#),
            "{keyed_row}"
        );
    }

    let positional = r#"<template v-for="item in blocks"><input key="citryReplacementRevision" v-model="item.name"></template>"#;
    for (positional_row, _) in both(positional) {
        let positional_body = loop_body(&positional_row);
        let positional_fragment = positional_body
            .find("_createElementBlock(_Fragment, null")
            .expect("the unkeyed loop item stays a positional Fragment");
        let positional_child = input_element(positional_body);
        assert!(positional_fragment < positional_child, "{positional_row}");
        assert!(
            positional_body[positional_child..].contains(r#"key: "citryReplacementRevision""#),
            "{positional_row}"
        );
    }
}

#[test]
fn bound_conditional_child_key_stays_inside_the_branch_fragment() {
    let source = r#"<template v-if="ready"><input :key="JSON.stringify(['citryReplacementRevision', item.id])" v-model="item.name"></template>"#;
    for (output, ctx) in both(source) {
        let branch_fragment = output
            .find("_createElementBlock(_Fragment, { key: 0 }")
            .expect("the conditional branch remains a Fragment");
        let child = input_element(&output);
        assert!(branch_fragment < child, "{output}");
        let key = format!("key: JSON.stringify(['citryReplacementRevision', {ctx}item.id])");
        assert!(
            output[child..].contains(key.as_str()),
            "the composite lifecycle key stays on the input: {output}"
        );
    }
}

// The next two cases keep the key of a component or a slot outlet that is the
// only child of a `<template v-if>` branch. The branch Fragment takes the
// branch key (`key: 0`), and the child keeps its own authored key.

#[test]
fn a_keyed_component_template_v_if_child_keeps_branch_and_component_keys() {
    let source = r#"<template v-if="ok"><citry-child :key="preparedData.calls.callA.key"></citry-child></template>"#;
    for (code, ctx) in both(source) {
        assert!(
            code.contains("_createElementBlock(_Fragment, { key: 0 }"),
            "{code}"
        );
        let key = format!("key: {ctx}preparedData.calls.callA.key");
        assert!(code.contains(key.as_str()), "{code}");
    }
}

#[test]
fn a_keyed_slot_template_v_if_child_keeps_branch_and_outlet_keys() {
    let source = r#"<template v-if="ok"><slot :key="outletKey"></slot></template>"#;
    for (code, ctx) in both(source) {
        assert!(
            code.contains("_createElementBlock(_Fragment, { key: 0 }"),
            "{code}"
        );
        let outlet = format!("_renderSlot(_ctx.$slots, \"default\", {{ key: {ctx}outletKey }})");
        assert!(code.contains(outlet.as_str()), "{code}");
    }
}
