//! Citry-owned facade over the pinned native Vue template compiler.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};

use oxc_allocator::Allocator as OxcAllocator;
use oxc_ast::ast::{Argument, Expression, Statement};
use oxc_parser::Parser;
use oxc_span::SourceType;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use vize_atelier_core::{
    ElementNode, ExpressionNode, PropNode, RootNode, TemplateChildNode,
    errors::CompilerError,
    options::{CodegenOptions, CustomElementMatcher, ParserOptions, TemplateSyntaxMode},
    parser::parse_with_options_and_template_syntax,
};
use vize_atelier_dom::{
    Allocator, DomCompilerOptions,
    compile_template_with_custom_elements_and_template_syntax_and_codegen_options,
};
use vize_l1::markup::htmlish::surface::{SurfaceChild, SurfaceTree};

mod dom_members;
mod hydration;
pub mod server_render;
mod stack;

pub use hydration::{
    HydrationAnchor, HydrationAttribute, HydrationElement, HydrationPlan, HydrationPlanStatus,
};

const SCHEMA: &str = "citry-vue-compiler/1";
const TARGET: &str = "ordinary-vnodes/1";

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CompileRequest {
    pub template: String,
    #[serde(default)]
    pub local_calls: Vec<LocalCall>,
    #[serde(default)]
    pub local_call_runs: Vec<LocalCallRun>,
    #[serde(default)]
    pub element_bindings: Vec<ElementBinding>,
    #[serde(default)]
    pub dynamic_elements: Vec<DynamicElement>,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct DynamicElement {
    pub alias: String,
    pub tag: String,
    pub source_start: u32,
    pub source_end: u32,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct LocalCallRun {
    pub run_id: String,
    pub type_key: String,
    pub component_tag: String,
    pub source_start: u32,
    pub source_end: u32,
    pub loop_source_start: u32,
    pub loop_source_end: u32,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct LocalCall {
    pub local_id: String,
    pub type_key: String,
    pub component_tag: String,
    pub source_start: u32,
    pub source_end: u32,
    #[serde(default)]
    pub bindings: Vec<ComponentCallBinding>,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ComponentCallBinding {
    pub kind: String,
    pub name: String,
    pub value: String,
    pub source_start: u32,
    pub source_end: u32,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ElementBinding {
    pub source_start: u32,
    pub source_end: u32,
    pub attrs_binding_key: Option<String>,
    pub key_binding_key: Option<String>,
    #[serde(default)]
    pub runtime_events_binding_key: Option<String>,
    #[serde(default)]
    pub browser_binding_keys: Vec<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CompileArtifact {
    pub schema: &'static str,
    pub compiler: CompilerIdentity,
    pub target: &'static str,
    pub options: CompilerOptions,
    pub source_sha256: String,
    pub transformed_source_sha256: String,
    pub code_sha256: String,
    pub transformed_template: String,
    pub authored_text_plan: AuthoredTextPlan,
    pub hydration_plan: HydrationPlan,
    /// What the render function returns at its root (see
    /// `hydration::root_shape`); a caller's `v-show` needs one element.
    pub root_shape: &'static str,
    pub preamble: String,
    pub code: String,
    pub helpers: Vec<String>,
    pub diagnostics: Vec<Diagnostic>,
    pub local_call_runs: Vec<ValidatedLocalCallRun>,
    pub elements: Vec<ElementMetadata>,
    pub dynamic_elements: Vec<DynamicElement>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CompilerIdentity {
    pub name: &'static str,
    pub version: &'static str,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CompilerOptions {
    pub prefix_identifiers: bool,
    pub hoist_static: bool,
    pub cache_handlers: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AuthoredTextPlan {
    pub source: &'static str,
    pub source_sha256: String,
    pub original_source_sha256: String,
    pub status: AuthoredTextPlanStatus,
    pub actions: Vec<AuthoredTextAction>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason_code: Option<&'static str>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum AuthoredTextPlanStatus {
    Complete,
    Unsupported,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AuthoredTextAction {
    #[serde(rename = "type")]
    pub action_type: &'static str,
    pub source_start: u32,
    pub source_end: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub original_start: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub original_end: Option<u32>,
    pub rule: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub content: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Diagnostic {
    pub stage: &'static str,
    pub code: String,
    pub message: String,
    pub start: Option<u32>,
    pub end: Option<u32>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ElementMetadata {
    pub site_id: String,
    pub path: Vec<String>,
    pub tag: String,
    pub source_start: u32,
    pub source_end: u32,
    pub lifecycle_signature: String,
    pub replacement_key: Option<String>,
    pub runtime_events_binding_key: Option<String>,
    pub directives: Vec<DirectiveMetadata>,
    pub local_call: Option<ValidatedLocalCall>,
    pub local_descendants: Vec<String>,
    pub local_descendant_runs: Vec<String>,
    /// Sorted, unique names of the `<slot>` outlets written anywhere inside
    /// this element. When the element is replaced, whatever a caller passed
    /// into those outlets mounts again, and the browser looks that up here.
    pub slot_outlets: Vec<String>,
    /// For a local call element, the fills written directly inside it,
    /// sorted by slot name. The browser follows a replaced outlet of the
    /// called component to the matching fill to find the components in it.
    pub fills: Vec<SlotFillMetadata>,
    /// The static name of a `<slot>` element, used to build `slot_outlets`.
    #[serde(skip)]
    slot_name: Option<String>,
    /// The literal slot name of a `<template v-slot>` fill, used to build
    /// `fills` on the call element that contains it.
    #[serde(skip)]
    fill_name: Option<String>,
}

/// One fill written inside a local call: the slot it fills and what it holds.
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SlotFillMetadata {
    pub name: String,
    pub local_descendants: Vec<String>,
    pub local_descendant_runs: Vec<String>,
    pub slot_outlets: Vec<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DirectiveMetadata {
    pub ordinal: usize,
    pub name: String,
    pub argument: Option<String>,
    pub modifiers: Vec<String>,
    pub source_start: u32,
    pub source_end: u32,
    pub runtime_lifecycle: bool,
    pub runtime_implementation: Option<String>,
    pub static_input_type: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ValidatedLocalCall {
    pub local_id: String,
    pub type_key: String,
    pub id_expression: String,
    pub key_expression: String,
    pub bindings: Vec<ComponentCallBinding>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ValidatedLocalCallRun {
    pub run_id: String,
    pub type_key: String,
    pub component_tag: String,
    pub source_start: u32,
    pub source_end: u32,
    pub loop_source_start: u32,
    pub loop_source_end: u32,
    pub collection_expression: String,
    pub id_expression: String,
    pub key_expression: String,
}

#[derive(Debug)]
struct Edit {
    start: usize,
    end: usize,
    replacement: String,
}

thread_local! {
    /// The tags Citry wrote for the component calls of the template being
    /// parsed on this thread. The parser asks a plain `fn` pointer whether a
    /// tag is an HTML element, and a `fn` pointer cannot carry this request's
    /// tags, so `parse_generated_template` puts the tags here for one parse.
    static COMPONENT_CALL_TAGS: RefCell<HashSet<String>> = RefCell::new(HashSet::new());
}

/// Empties `COMPONENT_CALL_TAGS` when the parse ends, even if it panics, so
/// one request's tags never reach the next parse on the same thread.
struct ClearComponentCallTags;

impl Drop for ClearComponentCallTags {
    fn drop(&mut self) {
        COMPONENT_CALL_TAGS.with(|tags| tags.borrow_mut().clear());
    }
}

/// Parse a template Citry wrote, reading its component calls as Vue components.
///
/// Citry writes each component call as a tag such as `<citry-row-1a2b>` (or a
/// `<component>` loop for a run of calls). The parser applies the browser's
/// HTML rules to elements, so it would move such a tag out of a `<table>`
/// that may only hold rows and cells. The tag never reaches the browser:
/// Vue's own compiler reads it as a component, and Vue renders the child's
/// HTML in its place. Marking these tags as components keeps them where
/// the template put them, while every other tag except `<component>` keeps
/// the parser's usual reading, so a `<div>` the author put directly in a `<table>` is still
/// reported. The element walk and the hydration plan both parse through this
/// function, so their trees line up.
fn parse_generated_template<'a>(
    allocator: &'a Allocator,
    template: &'a str,
    component_call_tags: &HashSet<String>,
) -> (RootNode<'a>, Vec<CompilerError>) {
    COMPONENT_CALL_TAGS.with(|tags| tags.borrow_mut().clone_from(component_call_tags));
    let _clear = ClearComponentCallTags;
    parse_with_options_and_template_syntax(
        allocator,
        template,
        ParserOptions {
            is_native_tag: Some(is_element_tag),
            // Build the tree the browser builds from the same markup
            // (an implied `tbody` and `tr`, and elements the browser
            // moves out of a table), as the patched vize_atelier_dom
            // does, so the element walk and the hydration plan match
            // the render and the page.
            html_tree_construction: true,
            ..ParserOptions::default()
        },
        TemplateSyntaxMode::Standard,
    )
}

/// Says whether the parser should read `tag` as an element rather than a component.
fn is_element_tag(tag: &str) -> bool {
    // Without this function the parser reads a capitalized tag as a component
    // and every other tag as an element; keep that for everything Citry did
    // not write for a component call.
    if tag.chars().next().is_some_and(|c| c.is_uppercase()) {
        return false;
    }
    // Vue's own compiler reads every `<component>` as its built-in dynamic
    // component. Citry writes one for a run of calls; the element walk
    // rejects an authored `<component :is>`.
    tag != "component" && !COMPONENT_CALL_TAGS.with(|tags| tags.borrow().contains(tag))
}

/// The tags Citry wrote for this request's component calls.
fn component_call_tags(request: &CompileRequest) -> HashSet<String> {
    request
        .local_calls
        .iter()
        .map(|call| call.component_tag.clone())
        .collect()
}

pub fn compile(request: CompileRequest) -> CompileArtifact {
    // Vue's compiler calls itself once per nesting level inside code Citry
    // does not own, and the hydration plan walks its output the same way, so
    // the whole compile gets enough stack. A definition compiles once.
    stack::with_large_stack(|| compile_on_stack(request))
}

fn compile_on_stack(request: CompileRequest) -> CompileArtifact {
    let allocator = Allocator::new();
    let call_tags = component_call_tags(&request);
    let (root, parse_errors) = parse_generated_template(&allocator, &request.template, &call_tags);
    let mut diagnostics = parse_errors
        .into_iter()
        .map(|error| Diagnostic {
            stage: "parse",
            code: format!("{:?}", error.code),
            message: error.message.to_string(),
            start: error.loc.as_ref().map(|loc| loc.span.start),
            end: error.loc.as_ref().map(|loc| loc.span.end),
        })
        .collect::<Vec<_>>();
    let mut dynamic_spans = HashSet::new();
    let mut dynamic_by_start = HashMap::new();
    for item in &request.dynamic_elements {
        let exact = source_span(&request.template, item.source_start, item.source_end)
            .is_some_and(|source| source.starts_with(&format!("<{}", item.alias)));
        if !item.alias.starts_with("citry-dynamic-")
            || !safe_tag(&item.alias)
            || !safe_html_tag(&item.tag)
            || matches!(
                item.tag.to_ascii_lowercase().as_str(),
                "script" | "style" | "template"
            )
            || !dynamic_spans.insert((item.source_start, item.source_end))
            || !exact
        {
            diagnostics.push(diag(
                "metadata",
                "DYNAMIC_ELEMENT_MISMATCH",
                "dynamic element declaration does not match generated source",
                item.source_start,
                item.source_end,
            ));
        } else if dynamic_by_start.insert(item.source_start, item).is_some() {
            diagnostics.push(diag(
                "metadata",
                "DYNAMIC_ELEMENT_MISMATCH",
                "multiple dynamic element declarations claim one generated source site",
                item.source_start,
                item.source_end,
            ));
        }
    }
    let mut elements = Vec::new();
    let mut edits = Vec::new();
    let mut calls_by_span: HashMap<(u32, u32), Vec<&LocalCall>> = HashMap::new();
    for call in &request.local_calls {
        calls_by_span
            .entry((call.source_start, call.source_end))
            .or_default()
            .push(call);
    }
    let mut runs_by_loop_span: HashMap<(u32, u32), Vec<&LocalCallRun>> = HashMap::new();
    let mut runs_by_child_span: HashMap<(u32, u32), Vec<&LocalCallRun>> = HashMap::new();
    for run in &request.local_call_runs {
        runs_by_loop_span
            .entry((run.loop_source_start, run.loop_source_end))
            .or_default()
            .push(run);
        runs_by_child_span
            .entry((run.source_start, run.source_end))
            .or_default()
            .push(run);
    }
    let mut bindings_by_span: HashMap<(u32, u32), Vec<&ElementBinding>> = HashMap::new();
    for binding in &request.element_bindings {
        bindings_by_span
            .entry((binding.source_start, binding.source_end))
            .or_default()
            .push(binding);
    }
    let mut walk_state = WalkState {
        source: &request.template,
        calls_by_span: &calls_by_span,
        runs_by_loop_span: &runs_by_loop_span,
        runs_by_child_span: &runs_by_child_span,
        bindings_by_span: &bindings_by_span,
        dynamic_by_start: &dynamic_by_start,
        matched_dynamic_aliases: HashSet::new(),
        validated_runs: Vec::new(),
        run_paths: Vec::new(),
        output: &mut elements,
        edits: &mut edits,
        diagnostics: &mut diagnostics,
        citry_listeners: 0,
        v_pre_depth: 0,
    };
    walk(&root.children, &[], &Sha256::new(), false, &mut walk_state);
    for item in &request.dynamic_elements {
        if !walk_state.matched_dynamic_aliases.contains(&item.alias) {
            walk_state.diagnostics.push(diag(
                "metadata",
                "DYNAMIC_ELEMENT_MISMATCH",
                "dynamic element declaration does not match one parsed generated element",
                item.source_start,
                item.source_end,
            ));
        }
    }
    let validated_runs = std::mem::take(&mut walk_state.validated_runs);
    let run_paths = std::mem::take(&mut walk_state.run_paths);
    drop(walk_state);
    let local_paths = elements
        .iter()
        .filter_map(|element| {
            element
                .local_call
                .as_ref()
                .map(|call| (element.path.clone(), call.local_id.clone()))
        })
        .collect::<Vec<_>>();
    for element in &mut elements {
        element.local_descendants = local_paths
            .iter()
            .filter(|(path, _)| path.len() > element.path.len() && path.starts_with(&element.path))
            .map(|(_, id)| id.clone())
            .collect();
        element.local_descendant_runs = run_paths
            .iter()
            .filter(|(path, _)| path.len() > element.path.len() && path.starts_with(&element.path))
            .map(|(_, id)| id.clone())
            .collect();
    }
    // Slot outlets and fills use the same path rule as the calls above, so a
    // replaced element names every outlet inside it and a call names the
    // fills written directly inside it.
    let slot_paths = elements
        .iter()
        .filter_map(|element| {
            element
                .slot_name
                .clone()
                .map(|name| (element.path.clone(), name))
        })
        .collect::<Vec<_>>();
    for element in &mut elements {
        let mut outlets = slot_paths
            .iter()
            .filter(|(path, _)| path.len() > element.path.len() && path.starts_with(&element.path))
            .map(|(_, name)| name.clone())
            .collect::<Vec<_>>();
        outlets.sort();
        outlets.dedup();
        element.slot_outlets = outlets;
    }
    let fill_records = elements
        .iter()
        .filter_map(|element| {
            let name = element.fill_name.clone()?;
            let parent = element.path[..element.path.len() - 1].to_vec();
            Some((
                parent,
                SlotFillMetadata {
                    name,
                    local_descendants: element.local_descendants.clone(),
                    local_descendant_runs: element.local_descendant_runs.clone(),
                    slot_outlets: element.slot_outlets.clone(),
                },
            ))
        })
        .collect::<Vec<_>>();
    for element in &mut elements {
        if element.local_call.is_none() {
            continue;
        }
        let mut fills = fill_records
            .iter()
            .filter(|(parent, _)| *parent == element.path)
            .map(|(_, fill)| fill.clone())
            .collect::<Vec<_>>();
        fills.sort_by(|left, right| left.name.cmp(&right.name));
        element.fills = fills;
    }
    let validated_ids = elements
        .iter()
        .filter_map(|element| {
            element
                .local_call
                .as_ref()
                .map(|call| call.local_id.as_str())
        })
        .collect::<Vec<_>>();
    for call in &request.local_calls {
        if validated_ids
            .iter()
            .filter(|id| **id == call.local_id)
            .count()
            != 1
        {
            diagnostics.push(diag(
                "metadata",
                "UNMATCHED_LOCAL_CALL",
                "each declared local call must match exactly one component element",
                call.source_start,
                call.source_end,
            ));
        }
    }
    for run in &request.local_call_runs {
        if validated_runs
            .iter()
            .filter(|item| item.run_id == run.run_id)
            .count()
            != 1
        {
            diagnostics.push(diag(
                "metadata",
                "UNMATCHED_LOCAL_CALL_RUN",
                "each declared local call run must match exactly one loop wrapper and child",
                run.loop_source_start,
                run.loop_source_end,
            ));
        }
    }
    for binding in &request.element_bindings {
        let element_count = elements
            .iter()
            .filter(|element| {
                element.source_start == binding.source_start
                    && element.source_end == binding.source_end
            })
            .count();
        let declaration_count = request
            .element_bindings
            .iter()
            .filter(|candidate| {
                candidate.source_start == binding.source_start
                    && candidate.source_end == binding.source_end
            })
            .count();
        if element_count != 1 || declaration_count != 1 {
            diagnostics.push(diag(
                "metadata",
                "UNMATCHED_ELEMENT_BINDING",
                "each element binding must claim exactly one element and span",
                binding.source_start,
                binding.source_end,
            ));
        }
    }
    edits.sort_by_key(|edit| edit.start);
    for pair in edits.windows(2) {
        if pair[0].end > pair[1].start {
            diagnostics.push(diag(
                "metadata",
                "OVERLAPPING_SOURCE_EDITS",
                "generated source edits overlap",
                pair[1].start as u32,
                pair[0].end as u32,
            ));
        }
    }
    let applied_edits = diagnostics.is_empty();
    let transformed_template = if applied_edits {
        apply_edits(&request.template, &edits)
    } else {
        request.template.clone()
    };
    let compiler_allocator = Allocator::new();
    let matcher = CustomElementMatcher::from_patterns(
        request
            .dynamic_elements
            .iter()
            .map(|item| item.alias.clone().into())
            .collect(),
    );
    // The `v-pre` probe below needs the same custom elements as the compile.
    let probe_matcher = CustomElementMatcher::from_patterns(
        request
            .dynamic_elements
            .iter()
            .map(|item| item.alias.clone().into())
            .collect(),
    );
    let (compiler_root, compile_errors, result) =
        compile_template_with_custom_elements_and_template_syntax_and_codegen_options(
            &compiler_allocator,
            &transformed_template,
            DomCompilerOptions {
                prefix_identifiers: true,
                hoist_static: false,
                cache_handlers: false,
                ..DomCompilerOptions::default()
            },
            TemplateSyntaxMode::Standard,
            matcher,
            CodegenOptions::default(),
        );
    // A template the fallback already reports errors for fails with those;
    // only a template the fallback compiles without errors is checked here.
    if compile_errors.is_empty()
        && !newer_code_path_compiles_v_pre(&transformed_template, &probe_matcher)
    {
        // The code keeps the name vize's newer code path had when it was
        // added, so diagnostic codes stay stable.
        diagnostics.push(diag(
            "compile",
            "V_PRE_NEEDS_S2_LANE",
            "Citry cannot compile this template's v-pre content the way Vue does, because \
             another part of the template needs an older code path in Citry's Vue compiler, which reads tags inside \
             v-pre (such as <slot> or <component>) as live Vue. Simplify the rest of the \
             template, or move the v-pre content into its own component",
            0,
            transformed_template.len() as u32,
        ));
    }
    let authored_text_plan = authored_text_plan(
        &transformed_template,
        &compiler_root,
        &request.template,
        if applied_edits { &edits } else { &[] },
    );
    diagnostics.extend(compile_errors.into_iter().map(|error| Diagnostic {
        stage: "compile",
        code: format!("{:?}", error.code),
        message: error.message.to_string(),
        start: error.loc.as_ref().map(|loc| {
            map_transformed_offset(loc.span.start, if applied_edits { &edits } else { &[] })
        }),
        end: error.loc.as_ref().map(|loc| {
            map_transformed_offset(loc.span.end, if applied_edits { &edits } else { &[] })
        }),
    }));
    let mut preamble = result.preamble.to_string();
    let mut code = result.code.to_string();
    if !normalize_model_helpers(&mut preamble, &mut code, &elements) {
        diagnostics.push(Diagnostic {
            stage: "audit",
            code: "MODEL_HELPER_MISMATCH".to_owned(),
            message: "generated v-model helper calls do not match parsed runtime directives"
                .to_owned(),
            start: None,
            end: None,
        });
    }
    let hydration_plan = hydration::hydration_plan(
        &transformed_template,
        &request.template,
        if applied_edits { &edits } else { &[] },
        &code,
        &elements,
        &request.dynamic_elements,
    );
    let root_shape = hydration::root_shape(&code);
    let helpers = emitted_helpers(&preamble);
    let allowed = [
        "Fragment",
        "createBlock",
        "createCommentVNode",
        "createElementBlock",
        "createElementVNode",
        "createVNode",
        "createTextVNode",
        "guardReactiveProps",
        "mergeProps",
        "normalizeClass",
        "normalizeProps",
        "normalizeStyle",
        "openBlock",
        "renderList",
        "renderSlot",
        "resolveComponent",
        "resolveDynamicComponent",
        "resolveDirective",
        "toDisplayString",
        "toHandlers",
        "vModelCheckbox",
        "vModelDynamic",
        "vModelRadio",
        "vModelSelect",
        "vModelText",
        "vShow",
        "withCtx",
        "withDirectives",
        "withKeys",
        "withModifiers",
    ];
    for helper in &helpers {
        if !allowed.contains(&helper.as_str()) {
            diagnostics.push(Diagnostic {
                stage: "audit",
                code: "UNSUPPORTED_HELPER".to_owned(),
                message: format!("unsupported Vue helper {helper}"),
                start: None,
                end: None,
            });
        }
    }
    for forbidden in [
        "_cache[",
        "createStaticVNode",
        "setBlockTracking",
        "withMemo",
    ] {
        if preamble.contains(forbidden) || code.contains(forbidden) {
            diagnostics.push(Diagnostic {
                stage: "audit",
                code: "OPTIMIZED_STATEFUL_OUTPUT".to_owned(),
                message: format!("compiler emitted forbidden construct {forbidden}"),
                start: None,
                end: None,
            });
        }
    }
    CompileArtifact {
        schema: SCHEMA,
        compiler: CompilerIdentity {
            name: "vize_atelier_dom",
            version: "0.868.0+citry.1",
        },
        target: TARGET,
        options: CompilerOptions {
            prefix_identifiers: true,
            hoist_static: false,
            cache_handlers: false,
        },
        source_sha256: hash(&request.template),
        transformed_source_sha256: hash(&transformed_template),
        code_sha256: hash(&(preamble.clone() + &code)),
        transformed_template,
        authored_text_plan,
        hydration_plan,
        root_shape,
        preamble,
        code,
        helpers,
        diagnostics,
        local_call_runs: validated_runs,
        elements,
        dynamic_elements: request.dynamic_elements,
    }
}

/// Whether vize's newer code path (the `vize_l1_to_l2` lowering and the
/// `vize_l4` emitter), which follows Vue's `v-pre` rules, compiles a
/// template that uses `v-pre`.
///
/// Vize compiles on the newer code path when it can and falls back to its
/// older code generator, `vize_atelier_core`, when the emitter refuses.
/// That fallback types the tags inside `v-pre` as live Vue (`<slot>` as
/// an outlet, `<component>` as dynamic),
/// unlike Vue 3.5, so a `v-pre` template it would compile is refused here
/// instead. The probe uses the options and custom elements Citry compiles
/// with; a template whose text does not contain `v-pre` skips the probe,
/// so the common case costs nothing.
fn newer_code_path_compiles_v_pre(source: &str, custom_elements: &CustomElementMatcher) -> bool {
    if !source.contains("v-pre") {
        return true;
    }
    let allocator = Allocator::new();
    let options = vize_l4::targets::dom::artifact::DomEmitOptions {
        prefix_identifiers: true,
        hoist_static: false,
        cache_handlers: false,
        custom_element_patterns: custom_elements.patterns(),
        custom_element_predicate: custom_elements.static_predicate(),
        ..vize_l4::targets::dom::artifact::DomEmitOptions::DEFAULT
    };
    vize_l4::targets::dom::artifact::emit_dom_source_with_options(
        &allocator,
        source,
        vize_l1_to_l2::LegacyCaps::VUE3,
        &options,
    )
    .is_ok()
}

fn authored_text_plan(
    source: &str,
    compiler_root: &RootNode<'_>,
    original_source: &str,
    source_edits: &[Edit],
) -> AuthoredTextPlan {
    let allocator = Allocator::new();
    let (tree, parse_errors) = vize_l1::markup::htmlish::parse::parse(&allocator, source);
    let lowered = vize_l1_to_l2::lower(&allocator, &tree, &parse_errors);
    let mut reason_code = None;
    let mut actions = Vec::new();

    for record in &lowered.artifact.provenance {
        let (action_type, content) = match record.rule.as_str() {
            "condense.whitespace" => ("rewrite", Some(record.after.as_str())),
            "condense.drop-whitespace" | "drop.comment" | "drop.branch-gap" => ("drop", None),
            _ => continue,
        };
        let start = record.span.start;
        let end = record.span.end;
        let authored = source.get(start as usize..end as usize);
        if start >= end || authored != Some(record.before.as_str()) {
            reason_code = Some("invalid_source_spans");
        }
        if content.is_some_and(|value| value == record.before.as_str())
            || (content.is_none() && !record.after.is_empty())
        {
            reason_code = Some("invalid_source_spans");
        }
        actions.push(AuthoredTextAction {
            action_type,
            source_start: start,
            source_end: end,
            original_start: None,
            original_end: None,
            rule: record.rule.to_string(),
            content: content.map(str::to_owned),
        });
    }
    actions.sort_by_key(|action| (action.source_start, action.source_end));
    if actions
        .windows(2)
        .any(|pair| pair[0].source_end > pair[1].source_start)
    {
        reason_code = Some("invalid_source_spans");
    }
    if !parse_errors.is_empty() || !lowered.diagnostics.is_empty() {
        reason_code.get_or_insert("s1_parse_or_lower_diagnostic");
    }

    let mut source_text = Vec::new();
    let mut atelier_text = Vec::new();
    let source_shape_supported = collect_surface_text(&tree, source, &mut source_text);
    let atelier_shape_supported = collect_atelier_text(compiler_root, &mut atelier_text);
    let action_indexes = actions
        .iter()
        .enumerate()
        .map(|(index, action)| ((action.source_start, action.source_end), index))
        .collect::<HashMap<_, _>>();
    let mut matched_text_actions = HashSet::new();
    let mut expected_text = Vec::new();
    for (start, end, raw) in &source_text {
        let Some(index) = action_indexes.get(&(*start, *end)) else {
            expected_text.push((*start, *end, raw.clone()));
            continue;
        };
        matched_text_actions.insert((*start, *end));
        let action = &actions[*index];
        match action.action_type {
            "rewrite" => {
                expected_text.push((*start, *end, action.content.clone().unwrap_or_default()))
            }
            "drop" => {}
            _ => reason_code = Some("invalid_source_spans"),
        }
    }
    for action in &actions {
        if action.rule != "drop.comment"
            && !matched_text_actions.contains(&(action.source_start, action.source_end))
        {
            reason_code = Some("invalid_source_spans");
        }
    }
    if !source_shape_supported || !atelier_shape_supported {
        reason_code.get_or_insert("unsupported_ast_shape");
    } else if expected_text != atelier_text {
        reason_code.get_or_insert("atelier_text_mismatch");
    }
    if reason_code == Some("invalid_source_spans") {
        actions.clear();
    }

    let unchanged_spans = unchanged_source_spans(original_source, source_edits);
    let mut mapping_failed = unchanged_spans.is_none();
    if let Some(unchanged_spans) = unchanged_spans.as_ref() {
        for action in &mut actions {
            let Some((original_start, original_end)) = map_action_to_original(
                source,
                original_source,
                action.source_start,
                action.source_end,
                unchanged_spans,
            ) else {
                mapping_failed = true;
                break;
            };
            action.original_start = Some(original_start);
            action.original_end = Some(original_end);
        }
    }
    if mapping_failed {
        for action in &mut actions {
            action.original_start = None;
            action.original_end = None;
        }
        if reason_code != Some("invalid_source_spans") {
            reason_code = Some("source_edit_overlap");
        }
    }

    AuthoredTextPlan {
        source: "transformedTemplate",
        source_sha256: hash(source),
        original_source_sha256: hash(original_source),
        status: if reason_code.is_some() {
            AuthoredTextPlanStatus::Unsupported
        } else {
            AuthoredTextPlanStatus::Complete
        },
        actions,
        reason_code,
    }
}

#[derive(Debug, Clone, Copy)]
struct UnchangedSourceSpan {
    transformed_start: usize,
    transformed_end: usize,
    original_start: usize,
    original_end: usize,
}

fn unchanged_source_spans(
    original_source: &str,
    edits: &[Edit],
) -> Option<Vec<UnchangedSourceSpan>> {
    let mut spans = Vec::with_capacity(edits.len() + 1);
    let mut original_cursor = 0usize;
    let mut transformed_cursor = 0usize;
    let mut previous_edit_start = None;
    for edit in edits {
        if edit.start < original_cursor
            || edit.end < edit.start
            || original_source.get(edit.start..edit.end).is_none()
            || previous_edit_start == Some(edit.start)
        {
            return None;
        }
        let unchanged = original_source.get(original_cursor..edit.start)?;
        let transformed_end = transformed_cursor.checked_add(unchanged.len())?;
        spans.push(UnchangedSourceSpan {
            transformed_start: transformed_cursor,
            transformed_end,
            original_start: original_cursor,
            original_end: edit.start,
        });
        transformed_cursor = transformed_end.checked_add(edit.replacement.len())?;
        original_cursor = edit.end;
        previous_edit_start = Some(edit.start);
    }
    let unchanged = original_source.get(original_cursor..)?;
    let transformed_end = transformed_cursor.checked_add(unchanged.len())?;
    spans.push(UnchangedSourceSpan {
        transformed_start: transformed_cursor,
        transformed_end,
        original_start: original_cursor,
        original_end: original_source.len(),
    });
    Some(spans)
}

fn map_action_to_original(
    transformed_source: &str,
    original_source: &str,
    source_start: u32,
    source_end: u32,
    unchanged_spans: &[UnchangedSourceSpan],
) -> Option<(u32, u32)> {
    let start = source_start as usize;
    let end = source_end as usize;
    if start >= end {
        return None;
    }
    let index = unchanged_spans.partition_point(|span| span.transformed_end < end);
    let span = unchanged_spans.get(index)?;
    if start < span.transformed_start || end > span.transformed_end {
        return None;
    }
    let original_start = span
        .original_start
        .checked_add(start.checked_sub(span.transformed_start)?)?;
    let original_end = span
        .original_start
        .checked_add(end.checked_sub(span.transformed_start)?)?;
    if original_end > span.original_end
        || transformed_source.get(start..end)?
            != original_source.get(original_start..original_end)?
    {
        return None;
    }
    Some((
        u32::try_from(original_start).ok()?,
        u32::try_from(original_end).ok()?,
    ))
}

fn collect_surface_text(
    tree: &SurfaceTree<'_>,
    source: &str,
    output: &mut Vec<(u32, u32, String)>,
) -> bool {
    collect_surface_children(tree.children.iter(), source, output)
}

fn collect_surface_children<'tree, 'source>(
    children: impl IntoIterator<Item = &'tree SurfaceChild<'source>>,
    source: &'source str,
    output: &mut Vec<(u32, u32, String)>,
) -> bool
where
    'source: 'tree,
{
    let mut supported = true;
    for child in children {
        match child {
            SurfaceChild::Element(element) => {
                // Surface tokens own the whitespace before a sibling tag as
                // `leading`; it has no text node or changed-span decision yet.
                supported &= element.open.lt_name.leading.is_empty();
                supported &= collect_surface_children(element.children.iter(), source, output);
            }
            SurfaceChild::Text(token) => {
                supported &= token.leading.is_empty();
                if !token.text.is_empty() {
                    if let Some((start, end)) = source_slice_span(source, token.text) {
                        output.push((start, end, token.text.to_owned()));
                    } else {
                        supported = false;
                    }
                }
            }
            // Citry-generated `$citryPrepared` expressions are dynamic text, not
            // authored bytes. Keep them as opaque boundaries while checking
            // adjacent authored Text nodes against Atelier below.
            SurfaceChild::Interpolation(_) => {}
            SurfaceChild::Comment(_) => supported = false,
            _ => supported = false,
        }
    }
    supported
}

fn collect_atelier_text(root: &RootNode<'_>, output: &mut Vec<(u32, u32, String)>) -> bool {
    collect_atelier_children(root.children.iter(), output)
}

fn collect_atelier_children<'tree, 'source>(
    children: impl IntoIterator<Item = &'tree TemplateChildNode<'source>>,
    output: &mut Vec<(u32, u32, String)>,
) -> bool
where
    'source: 'tree,
{
    let mut supported = true;
    for child in children {
        match child {
            TemplateChildNode::Element(element) => {
                supported &= collect_atelier_children(element.children.iter(), output);
            }
            TemplateChildNode::Text(text) => output.push((
                text.loc.span.start,
                text.loc.span.end,
                text.content.to_owned(),
            )),
            TemplateChildNode::Interpolation(_) => {}
            _ => supported = false,
        }
    }
    supported
}

fn source_slice_span(source: &str, slice: &str) -> Option<(u32, u32)> {
    let start = (slice.as_ptr() as usize).checked_sub(source.as_ptr() as usize)?;
    let end = start.checked_add(slice.len())?;
    if source.get(start..end)? != slice {
        return None;
    }
    Some((u32::try_from(start).ok()?, u32::try_from(end).ok()?))
}

struct WalkState<'a> {
    source: &'a str,
    calls_by_span: &'a HashMap<(u32, u32), Vec<&'a LocalCall>>,
    runs_by_loop_span: &'a HashMap<(u32, u32), Vec<&'a LocalCallRun>>,
    runs_by_child_span: &'a HashMap<(u32, u32), Vec<&'a LocalCallRun>>,
    bindings_by_span: &'a HashMap<(u32, u32), Vec<&'a ElementBinding>>,
    dynamic_by_start: &'a HashMap<u32, &'a DynamicElement>,
    matched_dynamic_aliases: HashSet<String>,
    validated_runs: Vec<ValidatedLocalCallRun>,
    run_paths: Vec<(Vec<String>, String)>,
    output: &'a mut Vec<ElementMetadata>,
    edits: &'a mut Vec<Edit>,
    diagnostics: &'a mut Vec<Diagnostic>,
    /// How many listeners with a Citry modifier the walk has rewritten, which
    /// numbers the next one (see [`plan_citry_listener`]).
    citry_listeners: usize,
    /// How many open elements carry `v-pre`. Vue reads their contents as
    /// written, so a `<slot>` or `<template v-slot>` there is a plain
    /// element, not an outlet or a fill that Citry could place content in.
    v_pre_depth: usize,
}

/// The runtime directive object a parsed directive compiles to, and the
/// static input type that picked a `vModel*` implementation.
///
/// `component_call` is true for a declared Citry component call: the
/// metadata parse cannot tell a component tag from an unknown element, and
/// Vue compiles `v-model` on a component to props instead of a directive.
fn directive_runtime_identity(
    element: &ElementNode<'_>,
    directive: &str,
    component_call: bool,
) -> (Option<String>, Option<String>) {
    if directive == "show" {
        return (Some("vShow".to_owned()), None);
    }
    if directive == "c-tr" {
        return (Some("resolveDirective:c-tr".to_owned()), None);
    }
    if directive == "citry-control" {
        return (Some("resolveDirective:citry-control".to_owned()), None);
    }
    if directive == "citry-event-timing" {
        return (Some("resolveDirective:citry-event-timing".to_owned()), None);
    }
    if directive == "citry-runtime-events" {
        return (
            Some("resolveDirective:citry-runtime-events".to_owned()),
            None,
        );
    }
    // Vue's compiler turns these into props, children, or structure, so no
    // runtime directive object is involved.
    const COMPILED_AWAY: [&str; 14] = [
        "bind", "on", "if", "else-if", "else", "for", "slot", "html", "text", "once", "memo",
        "cloak", "pre", "is",
    ];
    if COMPILED_AWAY.contains(&directive) {
        return (None, None);
    }
    if directive != "model" {
        // A custom directive: the render resolves it by name from the
        // component's `directives` option or the app.
        return (Some(format!("resolveDirective:{directive}")), None);
    }
    // On a component, `v-model` compiles to a `modelValue` prop and an
    // `onUpdate:modelValue` listener; only a form element uses a runtime
    // `vModel*` directive.
    if component_call {
        return (None, None);
    }
    if element.tag == "select" {
        return (Some("vModelSelect".to_owned()), None);
    }
    if element.tag != "input" {
        return (Some("vModelText".to_owned()), None);
    }
    let dynamic_type = element.props.iter().any(|prop| {
        matches!(prop, PropNode::Directive(value)
            if value.name == "bind"
                && (value.arg.is_none()
                    || matches!(value.arg.as_ref(), Some(ExpressionNode::Simple(arg)) if arg.content == "type")))
    });
    if dynamic_type {
        return (Some("vModelDynamic".to_owned()), None);
    }
    let static_type = element.props.iter().find_map(|prop| match prop {
        PropNode::Attribute(value) if value.name == "type" => value
            .value
            .as_ref()
            .map(|item| item.content.to_ascii_lowercase()),
        _ => None,
    });
    let implementation = match static_type.as_deref() {
        Some("checkbox") => "vModelCheckbox",
        Some("radio") => "vModelRadio",
        _ => "vModelText",
    };
    (Some(implementation.to_owned()), static_type)
}

fn normalize_model_helpers(
    preamble: &mut String,
    code: &mut String,
    elements: &[ElementMetadata],
) -> bool {
    const MODEL_HELPERS: [&str; 5] = [
        "vModelText",
        "vModelCheckbox",
        "vModelRadio",
        "vModelSelect",
        "vModelDynamic",
    ];
    let expected = elements
        .iter()
        .flat_map(|element| &element.directives)
        .filter_map(|directive| directive.runtime_implementation.as_deref())
        .filter(|implementation| MODEL_HELPERS.contains(implementation))
        .collect::<Vec<_>>();
    let mut cursor = 0;
    for implementation in expected {
        let Some((start, current)) = MODEL_HELPERS
            .iter()
            .filter_map(|helper| {
                code[cursor..]
                    .find(&format!("_{helper},"))
                    .map(|offset| (cursor + offset + 1, *helper))
            })
            .min_by_key(|(start, _)| *start)
        else {
            return false;
        };
        if current != implementation {
            code.replace_range(start..start + current.len(), implementation);
        }
        cursor = start + implementation.len();
        let declaration = format!("{implementation}: _{implementation}");
        if !preamble.contains(&declaration) {
            let Some(open) = preamble.find("const { ") else {
                return false;
            };
            preamble.insert_str(open + "const { ".len(), &format!("{declaration}, "));
        }
    }
    true
}

/// Record the metadata of `children` and their descendants. `parent` is the
/// path of the element that holds them, and `parent_hash` is the SHA-256
/// state after reading that path joined with `/`.
fn walk(
    children: &[TemplateChildNode<'_>],
    parent: &[String],
    parent_hash: &Sha256,
    inside_v_for: bool,
    state: &mut WalkState<'_>,
) {
    let mut ordinal = 0;
    for child in children {
        let TemplateChildNode::Element(element) = child else {
            continue;
        };
        let static_key = element.props.iter().find_map(|prop| match prop {
            PropNode::Attribute(item) if item.name == "key" => {
                item.value.as_ref().map(|value| value.content.to_owned())
            }
            _ => None,
        });
        // The vize parser this walk reads removes `v-pre` from the element's
        // props, so the opening tag's source says whether this element starts
        // a `v-pre` subtree.
        let opens_v_pre = opening_tag_has_v_pre(state.source, element);
        let in_v_pre = opens_v_pre || state.v_pre_depth > 0;
        let segment = match &static_key {
            Some(key) => format!("k:{}:{}", hex(key.as_bytes()), hex(element.tag.as_bytes())),
            None => format!("i:{ordinal}:{}", hex(element.tag.as_bytes())),
        };
        // The site id is the SHA-256 of the path joined with `/`. Each element
        // copies its parent's hash state and adds only its own segment, so
        // each segment is hashed once and a deep template costs time in
        // proportion to its size.
        let mut path_hash = parent_hash.clone();
        // A top-level element has no parent segment, so no `/` goes before it.
        if !parent.is_empty() {
            path_hash.update(b"/");
        }
        path_hash.update(segment.as_bytes());
        let mut path = parent.to_vec();
        path.push(segment);
        ordinal += 1;
        if element.tag.starts_with("citry-dynamic-") {
            let declared = state.dynamic_by_start.get(&element.loc.span.start).copied();
            // `>` is valid inside a quoted Vue directive expression (for
            // example, the `>` in an arrow function).  The parser already
            // recorded the exact opening-tag span, so use that instead of
            // searching the source text for the first greater-than sign.
            let opening_end = element.loc.span.end;
            if let Some(item) =
                declared.filter(|item| item.alias == element.tag && opening_end == item.source_end)
            {
                if !state.matched_dynamic_aliases.insert(item.alias.clone()) {
                    state.diagnostics.push(diag(
                        "metadata",
                        "DYNAMIC_ELEMENT_MISMATCH",
                        "one dynamic element alias may identify only one parsed generated element",
                        item.source_start,
                        item.source_end,
                    ));
                }
            } else {
                state.diagnostics.push(diag(
                    "metadata",
                    "DYNAMIC_ELEMENT_MISMATCH",
                    "reserved dynamic element source has no exact declaration",
                    element.loc.span.start,
                    opening_end,
                ));
            }
        }
        let site_id = format!("citryDirective{}", hex(&path_hash.clone().finalize()));
        let local_call_site = state
            .calls_by_span
            .get(&(element.loc.span.start, element.loc.span.end))
            .is_some_and(|calls| !calls.is_empty());
        // A listener with one of Citry's modifiers is rewritten into a plain
        // listener and a `v-citry-on` directive. The metadata comes from this
        // parse of the source before the edit, so it records the directive
        // the edit adds, at the listener's own ordinal.
        let mut citry_listeners: HashMap<usize, (Option<String>, Vec<String>)> = HashMap::new();
        for (ordinal, directive) in element
            .props
            .iter()
            .filter_map(|prop| match prop {
                PropNode::Directive(d) => Some(d),
                _ => None,
            })
            .enumerate()
        {
            if directive.name == "on"
                && directive
                    .modifiers
                    .iter()
                    .any(|modifier| CITRY_LISTENER_MODIFIERS.contains(&modifier.content))
                && let Some(rewritten) = plan_citry_listener(element, directive, state)
            {
                citry_listeners.insert(ordinal, rewritten);
            }
        }
        let directives = element
            .props
            .iter()
            .filter_map(|prop| {
                if let PropNode::Directive(d) = prop {
                    Some(d)
                } else {
                    None
                }
            })
            .enumerate()
            .map(|(ordinal, d)| {
                if let Some((argument, modifiers)) = citry_listeners.remove(&ordinal) {
                    return DirectiveMetadata {
                        ordinal,
                        name: "citry-on".to_owned(),
                        argument,
                        modifiers,
                        source_start: d.loc.span.start,
                        source_end: d.loc.span.end,
                        runtime_lifecycle: !local_call_site,
                        runtime_implementation: Some("resolveDirective:citry-on".to_owned()),
                        static_input_type: None,
                    };
                }
                let (runtime_implementation, static_input_type) =
                    directive_runtime_identity(element, d.name, local_call_site);
                DirectiveMetadata {
                    ordinal,
                    name: d.name.to_owned(),
                    argument: expression_text(d.arg.as_ref()),
                    modifiers: d
                        .modifiers
                        .iter()
                        .map(|item| item.content.to_owned())
                        .collect(),
                    source_start: d.loc.span.start,
                    source_end: d.loc.span.end,
                    // A component call's `v-show` or custom directive is part
                    // of its authored call, whose Vue key changes whenever the
                    // call does, so Vue unmounts the old child and its root
                    // instead of the browser comparing directive signatures.
                    // The native-control ownership marker still needs Vue's
                    // `withDirectives` wrapper, but it is browser-only
                    // bookkeeping with no server replacement site, so it stays
                    // out of the lifecycle signature.
                    runtime_lifecycle: runtime_implementation.is_some()
                        && !local_call_site
                        && d.name != "citry-vue-owned",
                    runtime_implementation,
                    static_input_type,
                }
            })
            .collect::<Vec<_>>();
        let element_v_for = directives.iter().any(|directive| directive.name == "for");
        let dynamic_component = element.tag == "component"
            && element.props.iter().any(|prop| {
                matches!(prop, PropNode::Directive(d)
                    if d.name == "bind"
                    && matches!(d.arg.as_ref(), Some(ExpressionNode::Simple(arg)) if arg.content == "is"))
            });
        if dynamic_component
            && state
                .runs_by_child_span
                .get(&(element.loc.span.start, element.loc.span.end))
                .is_none_or(Vec::is_empty)
        {
            state.diagnostics.push(diag(
                "metadata",
                "DYNAMIC_COMPONENT_UNSUPPORTED",
                "dynamic Vue components are only supported for declared local call runs",
                element.loc.span.start,
                element.loc.span.end,
            ));
        }
        let matching_runs = state
            .runs_by_loop_span
            .get(&(element.loc.span.start, element.loc.span.end))
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        if matching_runs.len() > 1 {
            state.diagnostics.push(diag(
                "metadata",
                "DUPLICATE_LOCAL_CALL_RUN",
                "multiple local call runs claim one loop wrapper",
                element.loc.span.start,
                element.loc.span.end,
            ));
        }
        if let Some(run) = (matching_runs.len() == 1)
            .then(|| matching_runs[0])
            .and_then(|run| validate_local_call_run(element, run, inside_v_for, state))
        {
            state.run_paths.push((path.clone(), run.run_id.clone()));
            state.validated_runs.push(run);
        }
        let lifecycle = serde_json::to_string(
            &directives
                .iter()
                .filter(|d| d.runtime_lifecycle)
                .map(|d| {
                    (
                        &d.name,
                        &d.argument,
                        &d.modifiers,
                        &d.runtime_implementation,
                        &d.static_input_type,
                    )
                })
                .collect::<Vec<_>>(),
        )
        .expect("directive metadata serializes");
        let replacement_key = directives.iter().any(|d| d.runtime_lifecycle).then(|| {
            let identity = format!(
                "{site_id}\0{}\0{lifecycle}",
                static_key.as_deref().unwrap_or("")
            );
            format!(
                "citryReplacement{}",
                hex(&Sha256::digest(identity.as_bytes()))
            )
        });
        let matching_binding = state
            .bindings_by_span
            .get(&(element.loc.span.start, element.loc.span.end))
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        if matching_binding.len() > 1 {
            state.diagnostics.push(diag(
                "metadata",
                "DUPLICATE_ELEMENT_BINDING",
                "multiple element bindings claim one element",
                element.loc.span.start,
                element.loc.span.end,
            ));
        }
        if matching_binding.is_empty() && element.props.iter().any(|prop| matches!(prop, PropNode::Directive(d) if (d.name=="bind" && matches!(d.exp.as_ref(),Some(ExpressionNode::Simple(exp)) if exp.content.starts_with("$citryPrepared.citryAttrs") || exp.content.starts_with("$citryPrepared.citryKey"))) || d.name=="citry-runtime-events")) {
            state.diagnostics.push(diag("metadata", "UNDECLARED_ELEMENT_BINDING", "generated element binding has no matching metadata record", element.loc.span.start, element.loc.span.end));
        }
        let binding = matching_binding.first().copied();
        if let Some(binding) = binding {
            validate_element_binding(element, binding, state.diagnostics);
        }
        if let Some(key) = &replacement_key {
            plan_key_edit(
                element,
                state.source,
                key,
                binding.and_then(|item| item.key_binding_key.as_deref()),
                state.edits,
                state.diagnostics,
            );
        }
        if directives
            .iter()
            .any(|directive| directive.runtime_implementation.as_deref() == Some("vModelDynamic"))
        {
            plan_dynamic_model_marker(
                element,
                state.source,
                &site_id,
                state.edits,
                state.diagnostics,
            );
        }
        let matching = state
            .calls_by_span
            .get(&(element.loc.span.start, element.loc.span.end))
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        let local_call = if matching.len() == 1 {
            validate_local_call(element, matching[0], state.source, state.diagnostics)
        } else {
            if matching.len() > 1 {
                state.diagnostics.push(diag(
                    "metadata",
                    "DUPLICATE_LOCAL_CALL",
                    "multiple local calls claim one element",
                    element.loc.span.start,
                    element.loc.span.end,
                ));
            }
            None
        };
        if local_call.is_some() && (inside_v_for || element_v_for) {
            state.diagnostics.push(diag(
                "metadata",
                "CITRY_COMPONENT_IN_V_FOR",
                "v-for cannot create server-prepared Citry components; use c-for",
                element.loc.span.start,
                element.loc.span.end,
            ));
        }
        if matching.is_empty()
            && element.props.iter().any(|prop| {
                matches!(prop, PropNode::Directive(d)
                    if d.name == "bind"
                    && matches!(d.arg.as_ref(), Some(ExpressionNode::Simple(arg)) if arg.content == "citry-id")
                    && matches!(d.exp.as_ref(), Some(ExpressionNode::Simple(exp))
                        if exp.content.starts_with("$citryPrepared.calls.")
                            || exp.content.starts_with("$citryPrepared.calls[")
                            || matches!(exp.content, "citryOccurrenceId" | "citryLocalId")))
            })
            && state
                .runs_by_child_span
                .get(&(element.loc.span.start, element.loc.span.end))
                .is_none_or(Vec::is_empty)
        {
            state.diagnostics.push(diag(
                "metadata",
                "UNDECLARED_LOCAL_CALL",
                "generated local call binding has no matching metadata record",
                element.loc.span.start,
                element.loc.span.end,
            ));
        }
        state.output.push(ElementMetadata {
            site_id,
            path: path.clone(),
            tag: element.tag.to_owned(),
            source_start: element.loc.span.start,
            source_end: element.loc.span.end,
            lifecycle_signature: lifecycle,
            replacement_key,
            runtime_events_binding_key: binding
                .and_then(|item| item.runtime_events_binding_key.clone()),
            directives,
            local_call,
            local_descendants: Vec::new(),
            local_descendant_runs: Vec::new(),
            slot_outlets: Vec::new(),
            fills: Vec::new(),
            slot_name: (!in_v_pre).then(|| slot_outlet_name(element)).flatten(),
            fill_name: (!in_v_pre).then(|| slot_fill_name(element)).flatten(),
        });
        if opens_v_pre {
            state.v_pre_depth += 1;
        }
        walk(
            &element.children,
            &path,
            &path_hash,
            inside_v_for || element_v_for,
            state,
        );
        if opens_v_pre {
            state.v_pre_depth -= 1;
        }
    }
}

/// Whether an element's opening tag, as written, carries the `v-pre`
/// attribute. It reads the tag the way HTML does: an attribute value after
/// `=`, quoted or not, is skipped, so `title="v-pre"` and `title= v-pre` do
/// not count.
fn opening_tag_has_v_pre(source: &str, element: &ElementNode<'_>) -> bool {
    let start = element.loc.span.start as usize;
    let end = (element.loc.span.end as usize).min(source.len());
    let Some(text) = source.get(start..end) else {
        return false;
    };
    let bytes = text.as_bytes();
    // Skip `<` and the tag name.
    let mut index = 1;
    while index < bytes.len()
        && !bytes[index].is_ascii_whitespace()
        && !matches!(bytes[index], b'>' | b'/')
    {
        index += 1;
    }
    while index < bytes.len() {
        let byte = bytes[index];
        if byte.is_ascii_whitespace() || byte == b'/' {
            index += 1;
            continue;
        }
        if byte == b'>' {
            return false;
        }
        // An attribute name runs to whitespace, `=`, `/`, or `>`.
        let name_start = index;
        while index < bytes.len()
            && !bytes[index].is_ascii_whitespace()
            && !matches!(bytes[index], b'=' | b'>' | b'/')
        {
            index += 1;
        }
        if &text[name_start..index] == "v-pre" {
            return true;
        }
        // Whitespace may sit around `=`.
        let mut after = index;
        while after < bytes.len() && bytes[after].is_ascii_whitespace() {
            after += 1;
        }
        if after < bytes.len() && bytes[after] == b'=' {
            index = after + 1;
            while index < bytes.len() && bytes[index].is_ascii_whitespace() {
                index += 1;
            }
            match bytes.get(index) {
                Some(&quote @ (b'"' | b'\'')) => {
                    index += 1;
                    while index < bytes.len() && bytes[index] != quote {
                        index += 1;
                    }
                    index += 1;
                }
                _ => {
                    while index < bytes.len()
                        && !bytes[index].is_ascii_whitespace()
                        && bytes[index] != b'>'
                    {
                        index += 1;
                    }
                }
            }
        }
    }
    false
}

/// The static `name` of a `<slot>` outlet. The producer always writes one; an
/// outlet without it is left out, so a component placed through it still
/// fails the browser's remount check instead of being accepted silently.
fn slot_outlet_name(element: &ElementNode<'_>) -> Option<String> {
    if element.tag != "slot" {
        return None;
    }
    element.props.iter().find_map(|prop| match prop {
        PropNode::Attribute(item) if item.name == "name" => {
            item.value.as_ref().map(|value| value.content.to_owned())
        }
        _ => None,
    })
}

/// The slot a `<template v-slot>` fills, when its name is written literally:
/// `v-slot:name`, `#name`, or the producer's `v-slot:['name']`.
fn slot_fill_name(element: &ElementNode<'_>) -> Option<String> {
    if element.tag != "template" {
        return None;
    }
    element.props.iter().find_map(|prop| match prop {
        PropNode::Directive(d) if d.name == "slot" => match d.arg.as_ref() {
            Some(ExpressionNode::Simple(arg)) if arg.is_static => Some(arg.content.to_owned()),
            Some(ExpressionNode::Simple(arg)) => string_literal(arg.content.trim()),
            _ => None,
        },
        _ => None,
    })
}

/// The text of a string literal in render code, or `None` when it holds a
/// lone surrogate.
///
/// A lone surrogate is half of a UTF-16 pair with no partner, as a
/// `'\ud800'` escape writes. A Rust string cannot hold one, so oxc then
/// stores the value in its own encoding (`StringLiteral::lone_surrogates`).
/// The page's UTF-8 HTML cannot hold it either, so the server cannot write
/// the value Vue renders, and each caller leaves that part to the browser.
pub(crate) fn literal_text<'a>(literal: &'a oxc_ast::ast::StringLiteral<'_>) -> Option<&'a str> {
    (!literal.lone_surrogates).then(|| literal.value.as_str())
}

/// The fixed name of an object key, or `None` when the key has no fixed
/// name or is a string or template literal holding a lone surrogate (see
/// [`literal_text`]).
pub(crate) fn key_name<'a>(
    key: &'a oxc_ast::ast::PropertyKey<'_>,
) -> Option<std::borrow::Cow<'a, str>> {
    match key {
        oxc_ast::ast::PropertyKey::StringLiteral(literal) => {
            literal_text(literal).map(std::borrow::Cow::Borrowed)
        }
        oxc_ast::ast::PropertyKey::TemplateLiteral(literal)
            if literal.quasis.iter().any(|quasi| quasi.lone_surrogates) =>
        {
            None
        }
        _ => key.static_name(),
    }
}

/// The text of a quoted JavaScript string with no quotes or escapes inside.
fn string_literal(content: &str) -> Option<String> {
    let quote = content.chars().next()?;
    if !matches!(quote, '\'' | '"') || content.len() < 2 || !content.ends_with(quote) {
        return None;
    }
    let inner = &content[1..content.len() - 1];
    (!inner.contains(['\'', '"', '\\'])).then(|| inner.to_owned())
}

/// The modifiers Citry adds to Vue listeners (the parser checks where they
/// may appear and how they combine).
const CITRY_LISTENER_MODIFIERS: [&str; 5] =
    ["outside", "window", "document", "debounce", "throttle"];

/// What a bare `.debounce` or `.throttle` waits, as for `@c-*` bindings.
const DEFAULT_LISTENER_TIME_MS: u128 = 250;

/// The longest time a listener may wait: the largest whole number a
/// JavaScript number holds exactly.
const MAX_LISTENER_TIME_MS: u128 = (1 << 53) - 1;

/// Rewrite one listener that uses a Citry modifier, and return the
/// `v-citry-on` directive's argument and modifiers for the metadata.
///
/// Vue's modifiers are a fixed set inside its template compiler, so
/// `@keydown.escape.window.debounce.300ms="close"` becomes
/// `@citry-on-0="close"` plus
/// `v-citry-on:keydown.debounce-300ms.escape.window="'0'"`. Vue compiles the
/// first as any listener, so a method name, an inline statement and `$event`
/// all mean what they mean in Vue, and stores it in the vnode's props as
/// `onCitryOn0`; the directive in `client.js` finds it there and attaches the
/// real listener where and when the modifiers say.
fn plan_citry_listener(
    element: &ElementNode<'_>,
    directive: &vize_atelier_core::DirectiveNode<'_>,
    state: &mut WalkState<'_>,
) -> Option<(Option<String>, Vec<String>)> {
    let start = directive.loc.span.start as usize;
    let end = directive.loc.span.end as usize;
    let fail = |state: &mut WalkState<'_>, message: &str| {
        state.diagnostics.push(diag(
            "metadata",
            "CITRY_LISTENER_SHAPE",
            message,
            directive.loc.span.start,
            directive.loc.span.end,
        ));
        None
    };
    // The attribute name runs to `=` or the end of the attribute, past any
    // `[...]` dynamic event name, which may itself hold `=` or spaces.
    let Some(attribute) = state.source.get(start..end) else {
        return fail(state, "a listener with a Citry modifier has no source span");
    };
    let mut depth = 0usize;
    let name_len = attribute
        .char_indices()
        .find(|&(_, character)| match character {
            '[' => {
                depth += 1;
                false
            }
            ']' => {
                depth = depth.saturating_sub(1);
                false
            }
            '=' => depth == 0,
            character => depth == 0 && character.is_whitespace(),
        })
        .map_or(attribute.len(), |(index, _)| index);
    // The parser refuses these for tags written in the template; the
    // compiler refuses them too, for callers that compile without it, on a
    // tag its parse reads as a component: a capitalized tag, `<component>`,
    // or a component call. A
    // component's listener hears the component's own events, and a dynamic
    // event name would let a run-time value pick what the listener hears.
    if element.tag_type == vize_atelier_core::ElementType::Component {
        return fail(
            state,
            "a listener with a Citry modifier works only on an HTML element",
        );
    }
    let event = match directive.arg.as_ref() {
        Some(ExpressionNode::Simple(arg)) if arg.is_static => arg.content.to_owned(),
        _ => {
            return fail(
                state,
                "a listener with a Citry modifier needs its event name written out",
            );
        }
    };
    let authored = directive
        .modifiers
        .iter()
        .map(|modifier| modifier.content)
        .collect::<Vec<_>>();
    // Vue's `transformOn` renames these two, so the directive listens for the
    // event Vue would.
    let event = match event.as_str() {
        "click" if authored.contains(&"right") => "contextmenu".to_owned(),
        "click" if authored.contains(&"middle") => "mouseup".to_owned(),
        _ => event,
    };
    // Each timing modifier and its time become one token, because Vue writes
    // a directive's modifiers as an object and the directive signature keeps
    // them sorted and unique: `.debounce.100ms.throttle.100ms` would lose a
    // time otherwise, and swapped times would sign the same.
    let mut modifiers = Vec::new();
    let mut index = 0;
    while index < authored.len() {
        let modifier = authored[index];
        if matches!(modifier, "debounce" | "throttle") {
            let next = authored.get(index + 1).copied();
            let time = next.and_then(listener_time_ms);
            // The parser refuses a mistyped or too long time; without that
            // check in front, a silent 250 ms and a stray key would be wrong.
            if time.is_none()
                && next.is_some_and(|next| next.starts_with(|c: char| c.is_ascii_digit()))
            {
                return fail(
                    state,
                    "a listener's time is not whole milliseconds or seconds",
                );
            }
            if time.is_some_and(|time| time > MAX_LISTENER_TIME_MS) {
                return fail(
                    state,
                    "a listener's time is longer than JavaScript can hold exactly",
                );
            }
            let milliseconds = time.unwrap_or(DEFAULT_LISTENER_TIME_MS);
            modifiers.push(format!("{modifier}-{milliseconds}ms"));
            index += if time.is_some() { 2 } else { 1 };
            continue;
        }
        // The parser refuses a time that no timing modifier comes right
        // before; without that check, Vue would wait for a key named `300ms`.
        // The parser is also the only place that checks how the modifiers
        // combine.
        if listener_time_ms(modifier).is_some() {
            return fail(
                state,
                "a listener's time must come right after .debounce or .throttle",
            );
        }
        modifiers.push(modifier.to_owned());
        index += 1;
    }
    modifiers.sort();
    let number = state.citry_listeners;
    state.citry_listeners += 1;
    let suffix = modifiers
        .iter()
        .map(|modifier| format!(".{modifier}"))
        .collect::<String>();
    state.edits.push(Edit {
        start,
        end: start + name_len,
        replacement: format!("@citry-on-{number}"),
    });
    state.edits.push(Edit {
        start: end,
        end,
        replacement: format!(r#" v-citry-on:{event}{suffix}="'{number}'""#),
    });
    Some((Some(event), modifiers))
}

/// The milliseconds a time segment such as `300ms` or `2s` names.
fn listener_time_ms(segment: &str) -> Option<u128> {
    let (digits, factor) = if let Some(digits) = segment.strip_suffix("ms") {
        (digits, 1)
    } else {
        (segment.strip_suffix('s')?, 1000)
    };
    if digits.is_empty() || !digits.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    digits.parse::<u128>().ok()?.checked_mul(factor)
}

fn plan_dynamic_model_marker(
    element: &ElementNode<'_>,
    source: &str,
    site_id: &str,
    edits: &mut Vec<Edit>,
    diagnostics: &mut Vec<Diagnostic>,
) {
    const MARKER: &str = "__citryInputModelSite";
    let authored_marker = element.props.iter().find_map(|prop| match prop {
        PropNode::Attribute(attribute) if attribute.name == MARKER => Some(attribute.loc.span),
        PropNode::Directive(directive)
            if directive.name == "bind"
                && matches!(directive.arg.as_ref(), Some(ExpressionNode::Simple(arg)) if arg.content == MARKER) =>
        {
            Some(directive.loc.span)
        }
        _ => None,
    });
    if let Some(span) = authored_marker {
        diagnostics.push(diag(
            "metadata",
            "RESERVED_MODEL_SITE_MARKER",
            "the dynamic input model marker is compiler-owned",
            span.start,
            span.end,
        ));
        return;
    }

    // Appending after every authored prop makes generic spreads unable to
    // replace the authenticated site marker before the VNode wrapper sees it.
    let search_start = element.props.last().map_or(
        element.loc.span.start as usize + 1 + element.tag.len(),
        |prop| prop.loc().span.end as usize,
    );
    let Some(relative_end) = source[search_start..element.loc.span.end as usize].find('>') else {
        diagnostics.push(diag(
            "metadata",
            "TAG_SPAN_MISMATCH",
            "dynamic model element has no opening-tag terminator",
            element.loc.span.start,
            element.loc.span.end,
        ));
        return;
    };
    let mut insertion = search_start + relative_end;
    if source.as_bytes().get(insertion.wrapping_sub(1)) == Some(&b'/') {
        insertion -= 1;
    }
    edits.push(Edit {
        start: insertion,
        end: insertion,
        replacement: format!(r#" :{MARKER}="'{site_id}'""#),
    });
}

fn plan_key_edit(
    element: &vize_atelier_core::ElementNode<'_>,
    source: &str,
    key: &str,
    prepared_key: Option<&str>,
    edits: &mut Vec<Edit>,
    diagnostics: &mut Vec<Diagnostic>,
) {
    let mut authored_key = None;
    for prop in &element.props {
        if let PropNode::Directive(d) = prop
            && d.name == "bind"
            && match d.arg.as_ref() {
                Some(ExpressionNode::Simple(arg)) => !arg.is_static || arg.content == "key",
                Some(ExpressionNode::Compound(_)) => true,
                None => false,
            }
        {
            let expected = prepared_key.map(|name| format!("$citryPrepared.{name}"));
            let authorized = matches!(d.exp.as_ref(), Some(ExpressionNode::Simple(exp)) if expected.as_deref() == Some(exp.content));
            if authorized {
                continue;
            }
            // A `:key` the author wrote, typically on a `v-for` item, keeps
            // telling the list's items apart: the digest is composed with
            // its value below. A dynamic argument could name any attribute,
            // and a second key source would leave Vue two keys to choose
            // from, so both are still rejected.
            if prepared_key.is_none()
                && authored_key.is_none()
                && let Some(value) = authored_key_value(d, source)
            {
                authored_key = Some((d, value));
                continue;
            }
            diagnostics.push(diag(
                "metadata",
                "DYNAMIC_KEY_UNSUPPORTED",
                "this binding cannot be combined with the key Citry gives an element with a runtime directive; use one quoted :key with a fixed name",
                d.loc.span.start,
                d.loc.span.end,
            ));
            return;
        }
    }
    if let Some((directive, (quote, value))) = authored_key {
        let has_static_key = element
            .props
            .iter()
            .any(|prop| matches!(prop, PropNode::Attribute(a) if a.name == "key"));
        if has_static_key {
            diagnostics.push(diag(
                "metadata",
                "DYNAMIC_KEY_UNSUPPORTED",
                "an element cannot have both a static key and a :key",
                directive.loc.span.start,
                directive.loc.span.end,
            ));
            return;
        }
        // The same composition as a prepared key: the element is replaced
        // when its directives change, and the authored value still tells
        // siblings apart. `JSON.stringify` compares keys by their text, so
        // this holds for string and number keys, the kinds Vue documents;
        // `null`, `undefined` and `NaN` all print as `null`. The digest is ASCII hex, and the authored
        // expression is copied byte for byte inside its original quotes.
        let inner = if quote == '"' { '\'' } else { '"' };
        edits.push(Edit {
            start: directive.loc.span.start as usize,
            end: directive.loc.span.end as usize,
            replacement: format!(
                ":key={quote}JSON.stringify([{inner}{key}{inner}, ({value})]){quote}"
            ),
        });
        return;
    }
    let static_key = element.props.iter().find_map(|prop| {
        if let PropNode::Attribute(a) = prop
            && a.name == "key"
        {
            Some(a)
        } else {
            None
        }
    });
    let prepared_key_attr = prepared_key.and_then(|name| {
        let expected = format!("$citryPrepared.{name}");
        element.props.iter().find_map(|prop| match prop {
            PropNode::Directive(d)
                if d.name == "bind"
                    && matches!(d.arg.as_ref(), Some(ExpressionNode::Simple(arg)) if arg.content == "key")
                    && matches!(d.exp.as_ref(), Some(ExpressionNode::Simple(exp)) if exp.content == expected) => Some(d),
            _ => None,
        })
    });
    // The key is a compiler-owned ASCII digest; no user value enters JavaScript source.
    let attribute = prepared_key.map_or_else(
        || format!(r#"key="{key}""#),
        |name| format!(r#":key="JSON.stringify(['{key}', $citryPrepared.{name}])""#),
    );
    let replacement = if static_key.is_some() || prepared_key.is_some() {
        attribute
    } else {
        format!(" {attribute}")
    };
    if let Some((start, end)) = static_key
        .map(|attr| (attr.loc.span.start, attr.loc.span.end))
        .or_else(|| prepared_key_attr.map(|attr| (attr.loc.span.start, attr.loc.span.end)))
    {
        edits.push(Edit {
            start: start as usize,
            end: end as usize,
            replacement,
        });
        return;
    }
    let start = element.loc.span.start as usize + 1 + element.tag.len();
    if source
        .as_bytes()
        .get(element.loc.span.start as usize + 1..start)
        != Some(element.tag.as_bytes())
    {
        diagnostics.push(diag(
            "metadata",
            "TAG_SPAN_MISMATCH",
            "AST tag span does not match source bytes",
            element.loc.span.start,
            element.loc.span.end,
        ));
        return;
    }
    edits.push(Edit {
        start,
        end: start,
        replacement,
    });
}

/// The quote character and raw source text of an authored `:key` value,
/// or `None` when the binding is not a plain `:key="expression"` that can be
/// copied into a new quoted attribute unchanged.
fn authored_key_value<'s>(
    directive: &vize_atelier_core::DirectiveNode<'_>,
    source: &'s str,
) -> Option<(char, &'s str)> {
    let Some(ExpressionNode::Simple(arg)) = directive.arg.as_ref() else {
        return None;
    };
    if !arg.is_static || arg.content != "key" {
        return None;
    }
    let Some(ExpressionNode::Simple(exp)) = directive.exp.as_ref() else {
        return None;
    };
    let start = exp.loc.span.start as usize;
    let end = exp.loc.span.end as usize;
    let value = source.get(start..end)?;
    // The value must sit inside quotes that end right after it, so the
    // copy keeps the same meaning inside the same quotes.
    let quote = match (
        source.as_bytes().get(start.checked_sub(1)?),
        source.as_bytes().get(end),
    ) {
        (Some(b'"'), Some(b'"')) => '"',
        (Some(b'\''), Some(b'\'')) => '\'',
        _ => return None,
    };
    if value.trim().is_empty() || value.contains(quote) {
        return None;
    }
    Some((quote, value))
}

fn validate_element_binding(
    element: &vize_atelier_core::ElementNode<'_>,
    binding: &ElementBinding,
    diagnostics: &mut Vec<Diagnostic>,
) {
    let runtime_directives = element
        .props
        .iter()
        .filter(|prop| {
            matches!(
                prop,
                PropNode::Directive(d) if d.name == "citry-runtime-events"
            )
        })
        .count();
    if binding.runtime_events_binding_key.is_none() && runtime_directives != 0 {
        diagnostics.push(diag(
            "metadata",
            "UNDECLARED_RUNTIME_EVENTS_BINDING",
            "runtime events directive has no matching binding key",
            binding.source_start,
            binding.source_end,
        ));
    }
    for key in [
        binding.attrs_binding_key.as_deref(),
        binding.key_binding_key.as_deref(),
    ]
    .into_iter()
    .flatten()
    {
        if !safe(key) || !(key.starts_with("citryAttrs") || key.starts_with("citryKey")) {
            diagnostics.push(diag(
                "metadata",
                "UNSAFE_ELEMENT_BINDING",
                "element binding key is not generated-safe",
                binding.source_start,
                binding.source_end,
            ));
            return;
        }
    }
    for key in &binding.browser_binding_keys {
        if !safe(key) || !key.starts_with("citryBinding") {
            diagnostics.push(diag(
                "metadata",
                "UNSAFE_BROWSER_BINDING",
                "browser binding key is not generated-safe",
                binding.source_start,
                binding.source_end,
            ));
            return;
        }
        let matched = element.props.iter().any(|prop| matches!(prop, PropNode::Directive(d) if matches!(d.exp.as_ref(), Some(ExpressionNode::Simple(value)) if browser_binding_expression(value.content, key))));
        if !matched {
            diagnostics.push(diag(
                "metadata",
                "BROWSER_BINDING_MISMATCH",
                "browser binding does not match preparedData metadata",
                binding.source_start,
                binding.source_end,
            ));
        }
    }
    let has = |arg: Option<&str>, expected: &str| {
        element.props.iter().any(|prop| matches!(prop, PropNode::Directive(d) if d.name=="bind" && match (arg,d.arg.as_ref()) { (None,None)=>true,(Some(want),Some(ExpressionNode::Simple(value)))=>value.content==want,_=>false } && matches!(d.exp.as_ref(),Some(ExpressionNode::Simple(value)) if value.content==expected)))
    };
    if let Some(key) = &binding.attrs_binding_key
        && !has(None, &format!("$citryPrepared.{key}"))
    {
        diagnostics.push(diag(
            "metadata",
            "ELEMENT_ATTRS_BINDING_MISMATCH",
            "element attrs binding does not match preparedData metadata",
            binding.source_start,
            binding.source_end,
        ));
    }
    if let Some(key) = &binding.key_binding_key
        && !has(Some("key"), &format!("$citryPrepared.{key}"))
    {
        diagnostics.push(diag(
            "metadata",
            "ELEMENT_KEY_BINDING_MISMATCH",
            "element key binding does not match preparedData metadata",
            binding.source_start,
            binding.source_end,
        ));
    }
    if let Some(key) = &binding.runtime_events_binding_key {
        if !key
            .strip_prefix("citryRuntimeEvents")
            .is_some_and(|suffix| {
                !suffix.is_empty() && suffix.bytes().all(|byte| byte.is_ascii_alphanumeric())
            })
        {
            diagnostics.push(diag(
                "metadata",
                "UNSAFE_RUNTIME_EVENTS_BINDING",
                "runtime events binding key is not generated-safe",
                binding.source_start,
                binding.source_end,
            ));
            return;
        }
        let expected = format!("$citryEvents.runtimeEvents($citryPrepared.{key})");
        let matches = element.props.iter().filter(|prop| matches!(prop,
            PropNode::Directive(d)
                if d.name == "citry-runtime-events"
                && d.arg.is_none()
                && d.modifiers.is_empty()
                && matches!(d.exp.as_ref(), Some(ExpressionNode::Simple(value)) if value.content == expected)
        )).count();
        if matches != 1 || runtime_directives != 1 {
            diagnostics.push(diag(
                "metadata",
                "RUNTIME_EVENTS_BINDING_MISMATCH",
                "runtime events directive does not match preparedData metadata",
                binding.source_start,
                binding.source_end,
            ));
        }
    }
}

fn browser_binding_expression(content: &str, key: &str) -> bool {
    let allocator = OxcAllocator::default();
    let parsed = Parser::new(&allocator, content, SourceType::default()).parse();
    if !parsed.diagnostics.is_empty() || parsed.program.body.len() != 1 {
        return false;
    }
    let Statement::ExpressionStatement(statement) = &parsed.program.body[0] else {
        return false;
    };
    let Expression::CallExpression(call) = &statement.expression else {
        return false;
    };
    let Expression::Identifier(helper) = &call.callee else {
        return false;
    };
    if !helper.name.starts_with('$') || helper.name.len() < 2 || call.optional {
        return false;
    }
    let Some(Argument::StaticMemberExpression(first)) = call.arguments.first() else {
        return false;
    };
    if first.optional || first.property.name != key {
        return false;
    }
    let Expression::Identifier(object) = &first.object else {
        return false;
    };
    if object.name != "$citryPrepared" {
        return false;
    }
    match call.arguments.as_slice() {
        [_] => true,
        [_, Argument::ArrowFunctionExpression(thunk)] => {
            !thunk.r#async && thunk.params.items.is_empty() && thunk.params.rest.is_none()
        }
        _ => false,
    }
}

fn validate_local_call_run(
    element: &vize_atelier_core::ElementNode<'_>,
    run: &LocalCallRun,
    inside_v_for: bool,
    state: &mut WalkState<'_>,
) -> Option<ValidatedLocalCallRun> {
    if !safe(&run.run_id) || !safe(&run.type_key) || !safe_tag(&run.component_tag) {
        state.diagnostics.push(diag(
            "metadata",
            "UNSAFE_LOCAL_CALL_RUN",
            "runId and typeKey must be generated-safe identifiers and componentTag must be a safe tag",
            run.loop_source_start,
            run.loop_source_end,
        ));
        return None;
    }
    if inside_v_for {
        state.diagnostics.push(diag(
            "metadata",
            "CITRY_COMPONENT_IN_V_FOR",
            "a generated local call run cannot be nested in an authored v-for",
            run.loop_source_start,
            run.loop_source_end,
        ));
        return None;
    }
    let child_claims = state
        .runs_by_child_span
        .get(&(run.source_start, run.source_end))
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    if child_claims.len() != 1 || !std::ptr::eq(child_claims[0], run) {
        state.diagnostics.push(diag(
            "metadata",
            "DUPLICATE_LOCAL_CALL_RUN_CHILD",
            "a local call run child span must be claimed by exactly one declaration",
            run.source_start,
            run.source_end,
        ));
        return None;
    }
    let collection_expression = format!("$citryPrepared.callRuns.{}", run.run_id);
    let id_expression = "citryOccurrenceId".to_owned();
    let key_expression = "citryOccurrenceId".to_owned();
    let run_source = format!(
        "<component v-for=\"citryOccurrenceId in {collection_expression}\" :is=\"'{}'\" :citry-id=\"{id_expression}\" :key=\"{key_expression}\">",
        run.component_tag
    );
    if run.source_start != run.loop_source_start
        || run.source_end != run.loop_source_end
        || element.tag != "component"
        || element.loc.span.start != run.source_start
        || element.loc.span.end != run.source_end
        || source_span(state.source, run.source_start, run.source_end) != Some(run_source.as_str())
        || element.props.len() != 4
        || !element.children.is_empty()
    {
        state.diagnostics.push(diag(
            "metadata",
            "LOCAL_CALL_RUN_CHILD_MISMATCH",
            "local call run does not match its generated empty component loop and shared span",
            run.source_start,
            run.source_end,
        ));
        return None;
    }
    Some(ValidatedLocalCallRun {
        run_id: run.run_id.clone(),
        type_key: run.type_key.clone(),
        component_tag: run.component_tag.clone(),
        source_start: run.source_start,
        source_end: run.source_end,
        loop_source_start: run.loop_source_start,
        loop_source_end: run.loop_source_end,
        collection_expression,
        id_expression,
        key_expression,
    })
}

fn source_span(source: &str, start: u32, end: u32) -> Option<&str> {
    source.get(start as usize..end as usize)
}

fn validate_local_call(
    element: &vize_atelier_core::ElementNode<'_>,
    call: &LocalCall,
    source: &str,
    diagnostics: &mut Vec<Diagnostic>,
) -> Option<ValidatedLocalCall> {
    if !safe(&call.local_id)
        || !safe(&call.type_key)
        || !safe_tag(&call.component_tag)
        || element.tag != call.component_tag
    {
        diagnostics.push(diag(
            "metadata",
            "UNSAFE_LOCAL_CALL",
            "localId and typeKey must be generated-safe identifiers",
            call.source_start,
            call.source_end,
        ));
        return None;
    }
    let id = format!("$citryPrepared.calls.{}.id", call.local_id);
    let key = format!("$citryPrepared.calls.{}.key", call.local_id);
    let has = |name: &str, expected: &str| {
        element.props.iter().any(|p| matches!(p,PropNode::Directive(d) if d.name=="bind" && matches!(d.arg.as_ref(),Some(ExpressionNode::Simple(a)) if a.content==name) && matches!(d.exp.as_ref(),Some(ExpressionNode::Simple(e)) if e.content==expected)))
    };
    if !has("citry-id", &id) || !has("key", &key) {
        diagnostics.push(diag(
            "metadata",
            "LOCAL_CALL_BINDING_MISMATCH",
            "local call bindings do not match declared preparedData call",
            call.source_start,
            call.source_end,
        ));
        return None;
    }
    let valid_binding_kinds = [
        "prop",
        "props-object",
        "events-object",
        "event",
        "ref-static",
        "ref-expression",
        "show",
        "condition",
        "model",
        "directive",
    ];
    let mut claimed_spans = HashSet::new();
    for binding in &call.bindings {
        let within_call = binding.source_start >= call.source_start
            && binding.source_end <= call.source_end
            && binding.source_start < binding.source_end;
        // Python writes an authored binding exactly as the author wrote it,
        // and a generated Citry handler call escaped. Both encodings name the
        // declared value; which one the source holds decides how the parsed
        // expression must compare with it.
        let written = source_span(source, binding.source_start, binding.source_end);
        let encoded = format!("{}=\"{}\"", binding.name, html_escape_attr(&binding.value));
        let verbatim = verbatim_attr(&binding.name, &binding.value);
        let written_verbatim = written != Some(encoded.as_str())
            && written.is_some()
            && written == verbatim.as_deref();
        // `v-else` and a custom directive without a value are written as the
        // bare name and parse with no expression.
        let written_bare = binding.value.is_empty() && written == Some(binding.name.as_str());
        let parsed_match = element
            .props
            .iter()
            .filter(|prop| match prop {
                PropNode::Attribute(attr) => {
                    binding.kind == "ref-static"
                        && binding.name == "ref"
                        && attr.name == "ref"
                        && attr
                            .value
                            .as_ref()
                            .is_some_and(|value| value.content == binding.value)
                        && attr.loc.span.start == binding.source_start
                        && attr.loc.span.end == binding.source_end
                }
                PropNode::Directive(directive) => {
                    let argument = directive.arg.as_ref().and_then(|arg| match arg {
                        ExpressionNode::Simple(value) => Some(value.content),
                        ExpressionNode::Compound(_) => None,
                    });
                    let expression = directive.exp.as_ref().and_then(|exp| match exp {
                        ExpressionNode::Simple(value) => Some(value.content),
                        ExpressionNode::Compound(_) => None,
                    });
                    let semantic = match binding.kind.as_str() {
                        "props-object" => directive.name == "bind" && argument.is_none(),
                        "events-object" => directive.name == "on" && argument.is_none(),
                        "prop" => {
                            directive.name == "bind" && argument.is_some_and(|name| name != "ref")
                        }
                        "event" => directive.name == "on" && argument.is_some(),
                        "ref-expression" => directive.name == "bind" && argument == Some("ref"),
                        "show" => {
                            directive.name == "show"
                                && directive.arg.is_none()
                                && directive.modifiers.is_empty()
                        }
                        "condition" => {
                            matches!(directive.name, "if" | "else-if" | "else")
                                && binding.name == format!("v-{}", directive.name)
                                && directive.arg.is_none()
                                && directive.modifiers.is_empty()
                        }
                        "model" => directive.name == "model",
                        // The template parser and Python both accept only a
                        // custom name here; checking again keeps a Vue
                        // built-in from passing as one.
                        "directive" => matches!(
                            directive_runtime_identity(element, directive.name, true).0.as_deref(),
                            Some(implementation) if implementation == format!("resolveDirective:{}", directive.name)
                        ) && !directive.name.starts_with("c-")
                            && !directive.name.starts_with("citry-"),
                        _ => false,
                    };
                    if written_bare {
                        return semantic
                            && directive.exp.is_none()
                            && directive.loc.span.start == binding.source_start
                            && directive.loc.span.end == binding.source_end;
                    }
                    // The parser decodes character references in `content`,
                    // so an escaped value decodes back to the declared one.
                    // A verbatim value is the declared text itself, entities
                    // included, so compare the raw source instead.
                    let expression = if written_verbatim {
                        directive.exp.as_ref().and_then(|exp| match exp {
                            ExpressionNode::Simple(value) => {
                                source_span(source, value.loc.span.start, value.loc.span.end)
                            }
                            ExpressionNode::Compound(_) => None,
                        })
                    } else {
                        expression
                    };
                    semantic
                        && expression == Some(binding.value.as_str())
                        && directive.loc.span.start == binding.source_start
                        && directive.loc.span.end == binding.source_end
                }
            })
            .count()
            == 1;
        if !within_call
            || !valid_binding_kinds.contains(&binding.kind.as_str())
            || !claimed_spans.insert((binding.source_start, binding.source_end))
            || (written != Some(encoded.as_str()) && !written_verbatim && !written_bare)
            || !parsed_match
        {
            diagnostics.push(diag(
                "metadata",
                "LOCAL_CALL_CLIENT_BINDING_MISMATCH",
                "component call binding does not match its declared generated source",
                binding.source_start,
                binding.source_end,
            ));
            return None;
        }
    }
    let private_binding = |prop: &PropNode<'_>, name: &str, expected: &str| {
        matches!(prop, PropNode::Directive(d)
            if d.name == "bind"
            && matches!(d.arg.as_ref(), Some(ExpressionNode::Simple(arg)) if arg.content == name)
            && matches!(d.exp.as_ref(), Some(ExpressionNode::Simple(exp)) if exp.content == expected))
    };
    let exact_shape = element.props.len() == call.bindings.len() + 2
        && element.props.len() >= 2
        && element.props[..element.props.len() - 2].iter().all(|prop| {
            let span = match prop {
                PropNode::Attribute(value) => value.loc.span,
                PropNode::Directive(value) => value.loc.span,
            };
            claimed_spans.contains(&(span.start, span.end))
        })
        && private_binding(&element.props[element.props.len() - 2], "citry-id", &id)
        && private_binding(&element.props[element.props.len() - 1], "key", &key);
    if !exact_shape {
        diagnostics.push(diag(
            "metadata",
            "LOCAL_CALL_CLIENT_BINDING_MISMATCH",
            "component call source must contain exactly the declared authored bindings followed by Citry identity",
            call.source_start,
            call.source_end,
        ));
        return None;
    }
    Some(ValidatedLocalCall {
        local_id: call.local_id.clone(),
        type_key: call.type_key.clone(),
        id_expression: id,
        key_expression: key,
        bindings: call.bindings.clone(),
    })
}

/// The attribute text Python writes for an authored binding: the value as
/// the author wrote it, inside whichever quote it does not contain.
fn verbatim_attr(name: &str, value: &str) -> Option<String> {
    if !value.contains('"') {
        Some(format!("{name}=\"{value}\""))
    } else if !value.contains('\'') {
        Some(format!("{name}='{value}'"))
    } else {
        None
    }
}

/// Encode a generated attribute value exactly as Python's
/// `html.escape(value, quote=True)` does, because Python writes every
/// generated binding that way and this check compares the written bytes.
fn html_escape_attr(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

fn apply_edits(source: &str, edits: &[Edit]) -> String {
    let mut s = source.to_owned();
    for e in edits.iter().rev() {
        s.replace_range(e.start..e.end, &e.replacement)
    }
    s
}
fn map_transformed_offset(offset: u32, edits: &[Edit]) -> u32 {
    let offset = offset as i64;
    let mut delta = 0i64;
    for edit in edits {
        let transformed_start = edit.start as i64 + delta;
        let transformed_end = transformed_start + edit.replacement.len() as i64;
        if offset < transformed_start {
            break;
        }
        if offset <= transformed_end {
            return edit.start as u32;
        }
        delta += edit.replacement.len() as i64 - (edit.end - edit.start) as i64;
    }
    (offset - delta).max(0) as u32
}
fn safe(s: &str) -> bool {
    !s.is_empty()
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        && !s.as_bytes()[0].is_ascii_digit()
}
fn safe_tag(value: &str) -> bool {
    value.contains('-')
        && value
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
        && value.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
}
fn safe_html_tag(value: &str) -> bool {
    value
        .as_bytes()
        .first()
        .is_some_and(u8::is_ascii_alphabetic)
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'))
}
fn expression_text(value: Option<&ExpressionNode<'_>>) -> Option<String> {
    match value? {
        ExpressionNode::Simple(item) => Some(item.content.to_owned()),
        ExpressionNode::Compound(item) => Some(format!("{item:?}")),
    }
}
fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}
fn hash(s: &str) -> String {
    hex(&Sha256::digest(s.as_bytes()))
}
fn diag(stage: &'static str, code: &str, message: &str, start: u32, end: u32) -> Diagnostic {
    Diagnostic {
        stage,
        code: code.to_owned(),
        message: message.to_owned(),
        start: Some(start),
        end: Some(end),
    }
}

fn emitted_helpers(preamble: &str) -> Vec<String> {
    let mut helpers = Vec::new();
    for entry in preamble.split(['{', '}', ',', '\n']) {
        if let Some((name, alias)) = entry.split_once(':')
            && alias.trim_start().starts_with('_')
        {
            let name = name.trim();
            if !name.is_empty() {
                helpers.push(name.to_owned());
            }
        }
    }
    helpers.sort();
    helpers.dedup();
    helpers
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn authored_text_plan_is_source_bound_and_compares_atelier_text() {
        let cases = [
            ("<p>leaf</p>", 0),
            ("<main><p>child</p></main>", 0),
            ("<p>{{ $citryPrepared.label }}</p>", 0),
            ("<p> \n \t </p>", 1),
            ("<p>a \n   b</p>", 1),
            ("<!-- note --><p>x</p>", 1),
            ("<pre><span> \n A</span></pre>", 0),
            ("<div><p>first</p>\n  <p>second</p></div>", 1),
            ("<p>&nbsp; </p>", 0),
            ("<p>A &amp;  B</p>", 1),
            ("<p>&#10;</p>", 0),
            // Vue drops the newline right after `<pre>`, and the lowering
            // records that as a rewrite of the text to "\nA".
            ("<pre>\n\nA</pre>", 1),
            ("<p>é  A</p>", 1),
        ];
        for (source, expected_actions) in cases {
            let artifact = compile(CompileRequest {
                template: source.to_owned(),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            });
            let plan = artifact.authored_text_plan;
            assert_eq!(plan.source, "transformedTemplate");
            assert_eq!(plan.source_sha256, hash(source));
            assert_eq!(plan.actions.len(), expected_actions, "{source:?}");
            if matches!(
                source,
                "<p>leaf</p>" | "<main><p>child</p></main>" | "<p>{{ $citryPrepared.label }}</p>"
            ) {
                assert!(matches!(plan.status, AuthoredTextPlanStatus::Complete));
                assert_eq!(plan.reason_code, None);
            } else {
                assert_eq!(
                    matches!(plan.status, AuthoredTextPlanStatus::Unsupported),
                    plan.reason_code.is_some(),
                    "status and reason diverged for {source:?}"
                );
            }
            for action in &plan.actions {
                assert!(
                    source
                        .get(action.source_start as usize..action.source_end as usize)
                        .is_some()
                );
            }
        }
        for source in ["<!-- note --><p>x</p>", "<p>&nbsp; </p>", "<p>&#10;</p>"] {
            let artifact = compile(CompileRequest {
                template: source.to_owned(),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            });
            assert!(
                matches!(
                    artifact.authored_text_plan.status,
                    AuthoredTextPlanStatus::Unsupported
                ),
                "{source:?}: {:?}",
                artifact.authored_text_plan
            );
        }
        let adjacent_interpolation = compile(CompileRequest {
            template: "<p>a {{ $citryPrepared.label }} b</p>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(matches!(
            adjacent_interpolation.authored_text_plan.status,
            AuthoredTextPlanStatus::Complete
        ));
        let mixed_whitespace = compile(CompileRequest {
            template: "<p>a \n   b</p>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(matches!(
            mixed_whitespace.authored_text_plan.status,
            AuthoredTextPlanStatus::Complete
        ));
        assert_eq!(
            mixed_whitespace.authored_text_plan.actions[0]
                .content
                .as_deref(),
            Some("a b")
        );
        let indented_siblings = compile(CompileRequest {
            template: "<div><p>first</p>\n  <p>second</p></div>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            indented_siblings
                .authored_text_plan
                .actions
                .iter()
                .any(|action| action.action_type == "drop")
        );
        assert!(matches!(
            indented_siblings.authored_text_plan.status,
            AuthoredTextPlanStatus::Complete
        ));

        let pre_newlines = compile(CompileRequest {
            template: "<pre>\n\nA</pre>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        // The newline right after `<pre>` is the only text Vue drops here,
        // and the plan records it; the second newline stays.
        let [pre_rewrite] = pre_newlines.authored_text_plan.actions.as_slice() else {
            panic!("{:?}", pre_newlines.authored_text_plan.actions);
        };
        assert_eq!(pre_rewrite.action_type, "rewrite");
        assert_eq!(pre_rewrite.content.as_deref(), Some("\nA"));
        assert!(matches!(
            pre_newlines.authored_text_plan.status,
            AuthoredTextPlanStatus::Complete
        ));

        let unicode = compile(CompileRequest {
            template: "<p>é  A</p>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        })
        .authored_text_plan;
        assert_eq!(unicode.actions[0].source_start, 3);
        assert_eq!(
            &"<p>é  A</p>".as_bytes()
                [unicode.actions[0].source_start as usize..unicode.actions[0].source_end as usize],
            "é  A".as_bytes()
        );
        let json = serde_json::to_value(unicode).unwrap();
        assert_eq!(json["status"], "complete");
        assert!(json.get("reasonCode").is_none());
        assert_eq!(json["actions"][0]["type"], "rewrite");
    }

    #[test]
    fn authored_text_spans_map_only_through_unchanged_source_gaps() {
        let source = "<div v-show=\"visible\">é  A</div>";
        let artifact = compile(CompileRequest {
            template: source.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        let plan = artifact.authored_text_plan;
        assert_eq!(plan.original_source_sha256, hash(source));
        assert!(
            artifact
                .transformed_template
                .starts_with("<div key=\"citryReplacement")
        );
        assert_ne!(artifact.transformed_template, source);
        let action = plan
            .actions
            .first()
            .expect("mixed authored whitespace creates a text action");
        let original_start = source.find('é').unwrap();
        let original_end = source.find("</div>").unwrap();
        assert_eq!(action.original_start, Some(original_start as u32));
        assert_eq!(action.original_end, Some(original_end as u32));
        assert_eq!(
            &artifact.transformed_template.as_bytes()
                [action.source_start as usize..action.source_end as usize],
            &source.as_bytes()[original_start..original_end]
        );

        let original = "<p>é  A</p>";
        let insertion = original.find("  ").unwrap() + 1;
        let edit = Edit {
            start: insertion,
            end: insertion,
            replacement: "generated".to_owned(),
        };
        let transformed = apply_edits(original, std::slice::from_ref(&edit));
        let unchanged = unchanged_source_spans(original, &[edit]).unwrap();
        assert_eq!(
            map_action_to_original(&transformed, original, 3, 8, &unchanged),
            None,
            "an insertion inside an authored text action cannot be mapped"
        );
    }

    fn call_run_request(template: &str) -> CompileRequest {
        let source_start = template.find("<component").unwrap();
        let source_end = source_start + template[source_start..].find('>').unwrap() + 1;
        CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![LocalCallRun {
                run_id: "citryRun0".to_owned(),
                type_key: "Row".to_owned(),
                component_tag: "citry-row".to_owned(),
                source_start: source_start as u32,
                source_end: source_end as u32,
                loop_source_start: source_start as u32,
                loop_source_end: source_end as u32,
            }],
            element_bindings: vec![],
            dynamic_elements: vec![],
        }
    }

    const CALL_RUN: &str = "<component v-for=\"citryOccurrenceId in $citryPrepared.callRuns.citryRun0\" :is=\"'citry-row'\" :citry-id=\"citryOccurrenceId\" :key=\"citryOccurrenceId\"></component>";

    #[test]
    fn validates_exact_local_call_run_and_reports_it_to_stable_ancestor() {
        let template = format!("<div title=\"ž\" v-show=\"shown\">{CALL_RUN}</div>");
        let artifact = compile(call_run_request(&template));
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert_eq!(artifact.local_call_runs.len(), 1);
        let run = &artifact.local_call_runs[0];
        assert_eq!(
            run.collection_expression,
            "$citryPrepared.callRuns.citryRun0"
        );
        assert_eq!(run.id_expression, "citryOccurrenceId");
        assert_eq!(run.key_expression, "citryOccurrenceId");
        assert_eq!(artifact.elements[0].local_descendant_runs, ["citryRun0"]);
        assert!(
            artifact
                .helpers
                .contains(&"resolveDynamicComponent".to_owned())
        );
        assert!(!artifact.helpers.contains(&"resolveComponent".to_owned()));
        let render_list = artifact.code.find("_renderList").unwrap();
        let resolution = artifact.code.find("_resolveDynamicComponent").unwrap();
        assert!(resolution > render_list);
        assert!(artifact.code.contains("128 /* KEYED_FRAGMENT */"));
        assert!(!artifact.code.contains("64 /* STABLE_FRAGMENT */"));
    }

    #[test]
    fn hydration_plan_reads_local_call_runs_and_literal_slot_names() {
        let template = format!("<div title=\"ž\" v-show=\"shown\">{CALL_RUN}</div>");
        let artifact = compile(call_run_request(&template));
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let plan = &artifact.hydration_plan;
        assert_eq!(plan.status, HydrationPlanStatus::Complete);
        // The generated run is a component loop: one list Fragment keyed to
        // the loop's bytes in the compiler input.
        assert_eq!(plan.anchors.len(), 1);
        assert_eq!(plan.anchors[0].origin, "v-for");
        assert_eq!(
            plan.anchors[0].original_start,
            template.find("<component").map(|offset| offset as u32)
        );
        assert_eq!(
            plan.elements
                .iter()
                .map(|element| (element.vnode, element.tag.as_str()))
                .collect::<Vec<_>>(),
            [("element", "div"), ("component", "component")]
        );

        // Citry names forwarded slots with a quoted literal argument.
        let slotted = compile(CompileRequest {
            template: "<my-layout><template v-slot:['citrySlotA']><slot name=\"citrySlotB\"></slot></template></my-layout>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        let plan = &slotted.hydration_plan;
        assert_eq!(plan.status, HydrationPlanStatus::Complete);
        assert_eq!(
            plan.anchors
                .iter()
                .map(|anchor| anchor.origin)
                .collect::<Vec<_>>(),
            ["slot"]
        );
    }

    #[test]
    fn rejects_unclaimed_bracket_call_and_authored_loop_ancestry() {
        let unclaimed = compile(CompileRequest {
            template: CALL_RUN.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            unclaimed
                .diagnostics
                .iter()
                .any(|item| item.code == "UNDECLARED_LOCAL_CALL")
        );
        let named = compile(CompileRequest {
            template:
                "<citry-row :citry-id=\"citryOccurrenceId\" :key=\"citryOccurrenceId\"></citry-row>"
                    .to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            named
                .diagnostics
                .iter()
                .any(|item| item.code == "UNDECLARED_LOCAL_CALL")
        );

        let nested = format!("<div v-for=\"item in items\">{CALL_RUN}</div>");
        let artifact = compile(call_run_request(&nested));
        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "CITRY_COMPONENT_IN_V_FOR")
        );
        assert!(artifact.local_call_runs.is_empty());
    }

    #[test]
    fn rejects_noncanonical_local_call_run_shapes_and_duplicate_claims() {
        for malformed in [
            CALL_RUN.replace("citryOccurrenceId in", "(citryOccurrenceId, index) in"),
            CALL_RUN.replace("citryOccurrenceId", "citryLocalId"),
            CALL_RUN.replace(" v-for=", " data-extra=\"x\" v-for="),
            CALL_RUN.replace(":is=\"'citry-row'\"", ":is=\"rowTag\""),
            CALL_RUN.replace(" :key=\"citryOccurrenceId\"", ""),
            CALL_RUN.replace(
                ":key=\"citryOccurrenceId\"",
                ":key=\"$citryPrepared.calls[citryOccurrenceId].key\"",
            ),
            CALL_RUN.replace(":citry-id=\"citryOccurrenceId\"", ":citry-id=\"wrong\""),
            CALL_RUN.replace(" :key=", " data-extra=\"x\" :key="),
            CALL_RUN.replace("></component>", ">text</component>"),
            CALL_RUN.replace("</component>", "<i v-for=\"x in xs\"></i></component>"),
        ] {
            let artifact = compile(call_run_request(&malformed));
            assert!(!artifact.diagnostics.is_empty(), "accepted {malformed:?}");
            assert!(artifact.local_call_runs.is_empty());
        }

        let mut split_span = call_run_request(CALL_RUN);
        split_span.local_call_runs[0].loop_source_end -= 1;
        let artifact = compile(split_span);
        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "UNMATCHED_LOCAL_CALL_RUN")
        );
        assert!(artifact.local_call_runs.is_empty());

        let mut duplicate = call_run_request(CALL_RUN);
        let type_key = duplicate.local_call_runs[0].type_key.clone();
        let component_tag = duplicate.local_call_runs[0].component_tag.clone();
        let source_start = duplicate.local_call_runs[0].source_start;
        let source_end = duplicate.local_call_runs[0].source_end;
        let loop_source_start = duplicate.local_call_runs[0].loop_source_start;
        let loop_source_end = duplicate.local_call_runs[0].loop_source_end;
        duplicate.local_call_runs.push(LocalCallRun {
            run_id: "citryRun1".to_owned(),
            type_key,
            component_tag,
            source_start,
            source_end,
            loop_source_start,
            loop_source_end,
        });
        let artifact = compile(duplicate);
        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "DUPLICATE_LOCAL_CALL_RUN")
        );
        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "UNMATCHED_LOCAL_CALL_RUN")
        );
    }

    #[test]
    fn does_not_enable_authored_dynamic_components() {
        for template in [
            "<component :is=\"tag\"></component>",
            "<div v-for=\"item in items\"><component :is=\"item.tag\"></component></div>",
        ] {
            let artifact = compile(CompileRequest {
                template: template.to_owned(),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            });
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.code == "DYNAMIC_COMPONENT_UNSUPPORTED"),
                "accepted {template:?}"
            );
        }
    }

    #[test]
    fn injects_primitive_lifecycle_keys_and_compiles_canonical_directives() {
        let artifact = compile(CompileRequest {
            template: "<section><input v-model.lazy=\"name\"><p key=\"user's\" v-show=\"shown\" @click.prevent=\"toggle\">x</p><button v-citry-event-timing=\"timing\">save</button><textarea v-text=\"note\"></textarea></section>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
        dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}\n{}\n{}",
            artifact.diagnostics,
            artifact.preamble,
            artifact.code
        );
        assert_eq!(
            artifact
                .elements
                .iter()
                .filter(|item| item.replacement_key.is_some())
                .count(),
            3
        );
        assert_eq!(
            artifact
                .transformed_template
                .matches("key=\"citryReplacement")
                .count(),
            3
        );
        assert!(!artifact.transformed_template.contains("user's"));
        assert!(artifact.helpers.contains(&"vModelText".to_owned()));
        assert!(artifact.helpers.contains(&"vShow".to_owned()));
        assert!(artifact.helpers.contains(&"resolveDirective".to_owned()));
        assert!(artifact.elements.iter().any(|element| {
            element.directives.iter().any(|directive| {
                directive.name == "citry-event-timing"
                    && directive.runtime_lifecycle
                    && directive.runtime_implementation.as_deref()
                        == Some("resolveDirective:citry-event-timing")
            })
        }));
    }

    #[test]
    fn validates_runtime_event_directives_against_their_declared_binding_key() {
        let template = r#"<button v-citry-runtime-events="$citryEvents.runtimeEvents($citryPrepared.citryRuntimeEventsA)">save</button>"#;
        let source_end = template.find('>').unwrap() + 1;
        let compile_with_key = |runtime_events_binding_key: Option<&str>| {
            compile(CompileRequest {
                template: template.to_owned(),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![ElementBinding {
                    source_start: 0,
                    source_end: source_end as u32,
                    attrs_binding_key: None,
                    key_binding_key: None,
                    runtime_events_binding_key: runtime_events_binding_key.map(str::to_owned),
                    browser_binding_keys: vec![],
                }],
                dynamic_elements: vec![],
            })
        };

        let valid = compile_with_key(Some("citryRuntimeEventsA"));
        assert!(valid.diagnostics.is_empty(), "{:?}", valid.diagnostics);
        assert_eq!(
            valid.elements[0].runtime_events_binding_key.as_deref(),
            Some("citryRuntimeEventsA")
        );
        let directive = valid.elements[0]
            .directives
            .iter()
            .find(|item| item.name == "citry-runtime-events")
            .unwrap();
        assert!(directive.runtime_lifecycle);
        assert_eq!(
            directive.runtime_implementation.as_deref(),
            Some("resolveDirective:citry-runtime-events")
        );

        let missing_key = compile_with_key(None);
        assert!(
            missing_key
                .diagnostics
                .iter()
                .any(|item| { item.code == "UNDECLARED_RUNTIME_EVENTS_BINDING" })
        );
        let mismatched_key = compile_with_key(Some("citryRuntimeEventsB"));
        assert!(
            mismatched_key
                .diagnostics
                .iter()
                .any(|item| { item.code == "RUNTIME_EVENTS_BINDING_MISMATCH" })
        );
        let unsafe_key = compile_with_key(Some("citryRuntimeEvents"));
        assert!(
            unsafe_key
                .diagnostics
                .iter()
                .any(|item| { item.code == "UNSAFE_RUNTIME_EVENTS_BINDING" })
        );

        let missing_declaration = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            missing_declaration
                .diagnostics
                .iter()
                .any(|item| { item.code == "UNDECLARED_ELEMENT_BINDING" })
        );
    }

    #[test]
    fn keeps_supported_directives_on_single_children_of_template_v_for() {
        let template = concat!(
            "<template v-if=\"$citryPrepared.citryIf0 === 0\">",
            "<template v-for=\"$citryPrepared in $citryPrepared.citryLoop0\">",
            "<input v-show=\"$citryPrepared.visible\" ",
            "v-model=\"$citryPrepared.value\" ",
            "v-citry-event-timing.debounce.30ms=\"$citryEvents.dispatch\" ",
            "v-citry-runtime-events=\"$citryEvents.runtimeEvents($citryPrepared.citryRuntimeEvents0)\" ",
            "v-citry-control=\"$citryEvents.control\" ",
            "v-bind=\"$citryPrepared.citryAttrs0\">",
            "</template></template>"
        );
        let source_start = template.find("<input").unwrap();
        let source_end = source_start + template[source_start..].find('>').unwrap() + 1;
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![ElementBinding {
                source_start: source_start as u32,
                source_end: source_end as u32,
                attrs_binding_key: Some("citryAttrs0".to_owned()),
                key_binding_key: None,
                runtime_events_binding_key: Some("citryRuntimeEvents0".to_owned()),
                browser_binding_keys: vec![],
            }],
            dynamic_elements: vec![],
        });

        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}\n{}\n{}",
            artifact.diagnostics,
            artifact.preamble,
            artifact.code
        );
        for helper in ["withDirectives", "vShow", "vModelText", "resolveDirective"] {
            assert!(
                artifact.helpers.contains(&helper.to_owned()),
                "missing {helper}"
            );
        }
        assert!(artifact.code.contains("_withDirectives("));
        assert!(artifact.code.contains("($citryPrepared) => {"));
        let runtime_tuple = "runtimeEvents($citryPrepared.citryRuntimeEvents0)";
        let with_directives = artifact.code.find("_withDirectives(").unwrap();
        let runtime_expression = artifact.code.find(runtime_tuple).unwrap();
        assert!(
            runtime_expression > with_directives,
            "runtime directive expression must remain in the v-for child's directive tuple: {}",
            artifact.code
        );
        for expression in ["$citryPrepared.visible", "$citryPrepared.value"] {
            assert!(
                artifact.code.contains(expression),
                "missing loop-scoped directive expression {expression}: {}",
                artifact.code
            );
        }

        let javascript = format!("{}\n{}", artifact.preamble, artifact.code);
        let allocator = OxcAllocator::default();
        let parsed = Parser::new(&allocator, &javascript, SourceType::default()).parse();
        assert!(
            parsed.diagnostics.is_empty(),
            "generated JavaScript is not parseable: {:?}\n{}",
            parsed.diagnostics,
            javascript
        );
    }

    const LOCAL_CALL: &str = "<citry-child :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>";

    /// A request for `LOCAL_CALL` written between `before` and `after`.
    fn local_call_request(before: &str, after: &str) -> CompileRequest {
        let template = format!("{before}{LOCAL_CALL}{after}");
        let source_start = before.len();
        let source_end = source_start + LOCAL_CALL.find('>').unwrap() + 1;
        CompileRequest {
            template,
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: source_start as u32,
                source_end: source_end as u32,
                bindings: vec![],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        }
    }

    // A table section may hold only rows, and a row only cells, so the HTML
    // rules move any other element out of the table. The tag Citry writes for
    // a component call never reaches the browser, so it must stay put.
    const TABLE_CONTEXTS: [(&str, &str); 6] = [
        ("<table>", "</table>"),
        ("<table><tbody>", "</tbody></table>"),
        ("<table><thead>", "</thead></table>"),
        ("<table><tfoot>", "</tfoot></table>"),
        ("<table><tbody><tr>", "</tr></tbody></table>"),
        ("<table><colgroup>", "</colgroup></table>"),
    ];

    #[test]
    fn keeps_a_local_call_inside_every_table_context() {
        for (before, after) in TABLE_CONTEXTS {
            let artifact = compile(local_call_request(before, after));
            assert!(
                artifact.diagnostics.is_empty(),
                "{before}: {:?}",
                artifact.diagnostics
            );
            // The table is the first element, and the call is still inside it.
            assert_eq!(artifact.elements[0].tag, "table", "{before}");
            assert_eq!(
                artifact.elements[0].local_descendants,
                ["citryCallA"],
                "{before}"
            );
        }
    }

    #[test]
    fn keeps_a_local_call_run_inside_a_table_section() {
        let template = format!("<table><tbody>{CALL_RUN}</tbody></table>");
        let artifact = compile(call_run_request(&template));
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert_eq!(artifact.elements[0].tag, "table");
        assert_eq!(artifact.elements[0].local_descendant_runs, ["citryRun0"]);
    }

    #[test]
    fn still_reports_an_authored_element_the_browser_moves_out_of_a_table() {
        // Only the tags declared for this request's calls are read as
        // components: an undeclared custom element is a real element in the
        // browser, so it is reported like a `<div>`.
        for authored in ["<div>row</div>", "<citry-other></citry-other>"] {
            let artifact = compile(local_call_request(
                &format!("<table><tbody>{authored}"),
                "</tbody></table>",
            ));
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.message.starts_with("Foster parenting")),
                "{authored}: {:?}",
                artifact.diagnostics
            );
        }
    }

    #[test]
    fn validates_local_calls_without_absolute_occurrence_ids() {
        let template = "<citry-child :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>";
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: 0,
                source_end: (template.find('>').unwrap() + 1) as u32,
                bindings: vec![],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert_eq!(
            artifact.elements[0].local_call.as_ref().unwrap().local_id,
            "citryCallA"
        );
        assert!(
            !serde_json::to_string(&artifact)
                .unwrap()
                .contains("occurrence")
        );
    }

    #[test]
    fn a_slot_inside_v_pre_is_not_an_outlet() {
        // Vue reads `<slot>` inside `v-pre` as a plain element, so no fill
        // may target it. Outside `v-pre` the same slot is an outlet.
        for (template, expected) in [
            (r#"<div v-pre><slot name="a">x</slot></div>"#, vec![]),
            (r#"<div><slot v-pre name="a">x</slot></div>"#, vec![]),
            (r#"<div v-pre><p><slot name="a">x</slot></p></div>"#, vec![]),
            (
                r#"<div title="v-pre"><slot name="a">x</slot></div>"#,
                vec!["a"],
            ),
            (
                r#"<div v-pre></div><div><slot name="a">x</slot></div>"#,
                vec!["a"],
            ),
        ] {
            let artifact = compile_plain(template);
            let outlets: Vec<&str> = artifact
                .elements
                .iter()
                .flat_map(|element| element.slot_outlets.iter().map(String::as_str))
                .collect();
            let expected: Vec<&str> = expected;
            assert_eq!(outlets.contains(&"a"), !expected.is_empty(), "{template}");
        }
    }

    #[test]
    fn a_v_pre_template_the_newer_code_path_refuses_is_refused() {
        // The newer code path follows Vue's v-pre rules; a v-pre template only the
        // fallback code path could compile would read <slot> as a live outlet.
        let none = CustomElementMatcher::from_patterns(vec![]);
        assert!(newer_code_path_compiles_v_pre(
            r#"<div v-pre><slot name="a">x</slot></div>"#,
            &none
        ));
        // Without the directive no probe runs, whatever the template holds.
        assert!(newer_code_path_compiles_v_pre(
            r#"<p :x="a +">x</p>"#,
            &none
        ));
        assert!(!newer_code_path_compiles_v_pre(
            r#"<div v-pre></div><p :x="a +">x</p>"#,
            &none
        ));
        // The fallback already reports that template's error, so Citry adds
        // no second one.
        let artifact = compile_plain(r#"<div v-pre></div><p :x="a +">x</p>"#);
        assert!(
            artifact
                .diagnostics
                .iter()
                .all(|item| item.code != "V_PRE_NEEDS_S2_LANE"),
            "{:?}",
            artifact.diagnostics
        );
        // A duplicate `:class` makes the newer code path refuse while the fallback
        // compiles it without an error, so the v-pre content is refused.
        let refused =
            compile_plain(r#"<div><span v-pre>x</span><p :class="a" :class="b">a</p></div>"#);
        assert!(
            refused
                .diagnostics
                .iter()
                .any(|item| item.code == "V_PRE_NEEDS_S2_LANE"),
            "{:?}",
            refused.diagnostics
        );
    }

    #[test]
    fn reports_slot_outlets_inside_elements_and_fills_inside_local_calls() {
        let frame = r#"<citry-frame :citry-id="$citryPrepared.calls.citryCallA.id" :key="$citryPrepared.calls.citryCallA.key">"#;
        let leaf = r#"<citry-leaf :citry-id="$citryPrepared.calls.citryCallB.id" :key="$citryPrepared.calls.citryCallB.key">"#;
        let template = format!(
            r#"<main>{frame}<template v-slot:['citrySlotX']>{leaf}</citry-leaf><slot name="citrySlotF"></slot></template></citry-frame><div v-show="$citryPrepared.o"><slot v-if="$citryPrepared.selectedSlots['citrySlotY'] === 'supplied'" name="citrySlotY"></slot></div></main>"#
        );
        let span = |opening: &str| {
            let start = template.find(opening).unwrap();
            (start as u32, (start + opening.len()) as u32)
        };
        let call = |local_id: &str, type_key: &str, tag: &str, opening: &str| LocalCall {
            local_id: local_id.to_owned(),
            type_key: type_key.to_owned(),
            component_tag: tag.to_owned(),
            source_start: span(opening).0,
            source_end: span(opening).1,
            bindings: vec![],
        };
        let artifact = compile(CompileRequest {
            template: template.clone(),
            local_calls: vec![
                call("citryCallA", "Frame", "citry-frame", frame),
                call("citryCallB", "Leaf", "citry-leaf", leaf),
            ],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let by_tag = |tag: &str| {
            artifact
                .elements
                .iter()
                .find(|element| element.tag == tag)
                .unwrap()
        };
        // The fill names the call inside it and the slot it passes on.
        let fills = serde_json::to_value(&by_tag("citry-frame").fills).unwrap();
        assert_eq!(
            fills,
            serde_json::json!([{
                "name": "citrySlotX",
                "localDescendants": ["citryCallB"],
                "localDescendantRuns": [],
                "slotOutlets": ["citrySlotF"],
            }])
        );
        // The replaced element names the outlet written inside it.
        let wrapper = by_tag("div");
        assert!(wrapper.replacement_key.is_some());
        assert_eq!(wrapper.slot_outlets, ["citrySlotY"]);
        assert_eq!(by_tag("main").slot_outlets, ["citrySlotF", "citrySlotY"]);
        assert!(by_tag("citry-leaf").fills.is_empty());
    }

    #[test]
    fn validates_declared_native_component_call_bindings() {
        let template = "<citry-child :disabled=\"blocked\" :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>";
        let binding_start = template.find(":disabled").unwrap();
        let binding_end = binding_start + ":disabled=\"blocked\"".len();
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: 0,
                source_end: (template.find('>').unwrap() + 1) as u32,
                bindings: vec![ComponentCallBinding {
                    kind: "prop".to_owned(),
                    name: ":disabled".to_owned(),
                    value: "blocked".to_owned(),
                    source_start: binding_start as u32,
                    source_end: binding_end as u32,
                }],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let call = artifact
            .elements
            .iter()
            .find_map(|item| item.local_call.as_ref())
            .unwrap();
        assert_eq!(call.bindings[0].name, ":disabled");
    }

    fn compile_shown_call(directive: &str) -> CompileArtifact {
        let template = format!(
            "<main><citry-child {directive}=\"visible\" :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child></main>"
        );
        let call_start = template.find("<citry-child").unwrap();
        let binding_start = template.find(directive).unwrap();
        let binding_end = binding_start + format!("{directive}=\"visible\"").len();
        compile(CompileRequest {
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: call_start as u32,
                source_end: (call_start + template[call_start..].find('>').unwrap() + 1) as u32,
                bindings: vec![ComponentCallBinding {
                    kind: "show".to_owned(),
                    name: directive.to_owned(),
                    value: "visible".to_owned(),
                    source_start: binding_start as u32,
                    source_end: binding_end as u32,
                }],
            }],
            template,
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        })
    }

    #[test]
    fn declared_v_show_on_a_component_call_keeps_the_citry_key() {
        let artifact = compile_shown_call("v-show");
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let call = artifact
            .elements
            .iter()
            .find(|item| item.local_call.is_some())
            .unwrap();
        // The call keeps its own key: no replacement key and no entry for
        // the browser's directive-signature comparison.
        assert_eq!(call.directives.len(), 3);
        assert_eq!(call.directives[0].name, "show");
        assert_eq!(
            call.directives[0].runtime_implementation.as_deref(),
            Some("vShow")
        );
        assert!(!call.directives[0].runtime_lifecycle);
        assert_eq!(call.replacement_key, None);
        assert!(!artifact.transformed_template.contains("citryReplacement"));
        assert!(artifact.code.contains("[_vShow, _ctx.visible]"));
        assert_eq!(artifact.root_shape, "element");
    }

    #[test]
    fn component_calls_reject_v_show_modifiers_and_undeclared_directives() {
        let modified = compile_shown_call("v-show.lazy");
        assert!(
            modified
                .diagnostics
                .iter()
                .any(|item| item.code == "LOCAL_CALL_CLIENT_BINDING_MISMATCH"),
            "{:?}",
            modified.diagnostics
        );
        let template = "<citry-child v-model=\"query\" :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>";
        let undeclared = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: 0,
                source_end: (template.find('>').unwrap() + 1) as u32,
                bindings: vec![],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            undeclared
                .diagnostics
                .iter()
                .any(|item| item.code == "LOCAL_CALL_CLIENT_BINDING_MISMATCH"),
            "{:?}",
            undeclared.diagnostics
        );
    }

    /// Compile one declared call carrying `attributes`, each written as
    /// `(kind, source text, declared name, declared value)`.
    fn compile_call_with(attributes: &[(&str, &str, &str, &str)]) -> CompileArtifact {
        let written = attributes
            .iter()
            .map(|(_, text, _, _)| *text)
            .collect::<Vec<_>>()
            .join(" ");
        let template = format!(
            "<main><citry-child {written} :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child></main>"
        );
        let call_start = template.find("<citry-child").unwrap();
        let mut cursor = call_start;
        let bindings = attributes
            .iter()
            .map(|(kind, text, name, value)| {
                let start = cursor + template[cursor..].find(text).unwrap();
                cursor = start + text.len();
                ComponentCallBinding {
                    kind: (*kind).to_owned(),
                    name: (*name).to_owned(),
                    value: (*value).to_owned(),
                    source_start: start as u32,
                    source_end: (start + text.len()) as u32,
                }
            })
            .collect();
        compile(CompileRequest {
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: call_start as u32,
                source_end: (call_start + template[call_start..].find('>').unwrap() + 1) as u32,
                bindings,
            }],
            template,
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        })
    }

    #[test]
    fn declared_conditions_models_and_custom_directives_on_a_call() {
        let artifact = compile_call_with(&[
            ("condition", "v-if=\"open\"", "v-if", "open"),
            (
                "model",
                "v-model:title.trim=\"t\"",
                "v-model:title.trim",
                "t",
            ),
            ("directive", "v-focus", "v-focus", ""),
            (
                "directive",
                "v-tip:top.delay=\"tip\"",
                "v-tip:top.delay",
                "tip",
            ),
        ]);
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let call = artifact
            .elements
            .iter()
            .find(|item| item.local_call.is_some())
            .unwrap();
        let runtime = call
            .directives
            .iter()
            .map(|item| {
                (
                    item.name.as_str(),
                    item.runtime_implementation.as_deref(),
                    item.runtime_lifecycle,
                )
            })
            .collect::<Vec<_>>();
        assert_eq!(
            runtime[..4],
            [
                ("if", None, false),
                // `v-model` on a component is a prop and a listener.
                ("model", None, false),
                ("focus", Some("resolveDirective:focus"), false),
                ("tip", Some("resolveDirective:tip"), false),
            ]
        );
        assert_eq!(call.replacement_key, None);
        assert!(!artifact.code.contains("_vModel"));
        assert!(artifact.code.contains("titleModifiers: { trim: true }"));
        assert!(artifact.code.contains("[_directive_focus]"));
        assert!(
            artifact
                .code
                .contains("[_directive_tip, _ctx.tip, \"top\", { \"delay\": true }]")
        );

        let bare_else = compile_call_with(&[("condition", "v-else", "v-else", "")]);
        // Only the missing `v-if` is reported: the bare binding matched.
        assert!(
            bare_else
                .diagnostics
                .iter()
                .all(|item| item.code != "LOCAL_CALL_CLIENT_BINDING_MISMATCH"),
            "{:?}",
            bare_else.diagnostics
        );
    }

    #[test]
    fn call_bindings_must_match_their_declared_kind() {
        for attributes in [
            // A condition declared for another directive.
            [("condition", "v-model=\"q\"", "v-model", "q")],
            // A declared `v-else` name that the source spells `v-if`.
            [("condition", "v-if=\"a\"", "v-else", "a")],
            // A built-in or Citry-owned directive declared as custom.
            [("directive", "v-html=\"h\"", "v-html", "h")],
            [("directive", "v-citry-control=\"c\"", "v-citry-control", "c")],
            // A declared empty value written with a value.
            [("directive", "v-focus=\"x\"", "v-focus", "")],
        ] {
            let artifact = compile_call_with(&attributes);
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.code == "LOCAL_CALL_CLIENT_BINDING_MISMATCH"),
                "{attributes:?}: {:?}",
                artifact.diagnostics
            );
        }
    }

    #[test]
    fn custom_directive_on_an_element_is_a_runtime_directive() {
        let artifact = compile(CompileRequest {
            template: "<main><p v-focus:x.a=\"1\">text</p></main>".to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let element = artifact
            .elements
            .iter()
            .find(|item| item.tag == "p")
            .unwrap();
        assert_eq!(
            element.directives[0].runtime_implementation.as_deref(),
            Some("resolveDirective:focus")
        );
        assert!(element.directives[0].runtime_lifecycle);
        assert!(element.replacement_key.is_some());
    }

    #[test]
    fn reports_the_render_root_shape_a_caller_v_show_needs() {
        let shape = |template: &str| {
            compile(CompileRequest {
                template: template.to_owned(),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            })
            .root_shape
        };
        assert_eq!(shape("<section>a</section>"), "element");
        assert_eq!(shape("<!-- note --><section>a</section>"), "element");
        assert_eq!(
            shape("<p v-if=\"on\">a</p><span v-else>b</span>"),
            "element"
        );
        assert_eq!(shape("<p v-if=\"on\">a</p>"), "element");
        assert_eq!(shape("<p>a</p><p>b</p>"), "fragment");
        assert_eq!(shape("<p v-for=\"x in xs\" :key=\"x\">a</p>"), "fragment");
        assert_eq!(
            shape("<template v-if=\"on\"><p>a</p><p>b</p></template>"),
            "fragment"
        );
        assert_eq!(shape("text"), "text");
        assert_eq!(
            shape(
                "<citry-opaque-html :record=\"$citryPrepared.opaqueHtml.citryOpaque0\"></citry-opaque-html>"
            ),
            "opaque-html"
        );
        assert_eq!(shape(""), "empty");
    }

    fn compile_listener_call(attribute: &str, value: &str) -> CompileArtifact {
        let template = format!(
            "<citry-child {attribute} :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>"
        );
        compile(CompileRequest {
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: 0,
                source_end: (template.find('>').unwrap() + 1) as u32,
                bindings: vec![ComponentCallBinding {
                    kind: "event".to_owned(),
                    name: "@input".to_owned(),
                    value: value.to_owned(),
                    source_start: 13,
                    source_end: (13 + attribute.len()) as u32,
                }],
            }],
            template,
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        })
    }

    #[test]
    fn verbatim_statement_listener_on_a_call_compiles_its_comparison() {
        // A handler written as statements is compiled from the raw attribute
        // text, so `<` must reach the compiler unescaped.
        let value = "x = $event.target.value.length < 3; y = 'a'";
        let artifact = compile_listener_call(&format!("@input=\"{value}\""), value);
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert!(
            artifact.code.contains("$event.target.value.length < 3"),
            "{}",
            artifact.code
        );
        // A value holding a double quote is written inside single quotes.
        let quoted = "x = \"a\" < y";
        let artifact = compile_listener_call(&format!("@input='{quoted}'"), quoted);
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        // The escaped form of a generated call still names the same value.
        let call = "$citryEvents.dispatchComponent('id', $event, (a < b))";
        let escaped = html_escape_attr(call);
        let artifact = compile_listener_call(&format!("@input=\"{escaped}\""), call);
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        // Text that is neither encoding of the declared value is rejected.
        let artifact = compile_listener_call("@input=\"x = 2\"", "x = 1");
        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "LOCAL_CALL_CLIENT_BINDING_MISMATCH"),
            "{:?}",
            artifact.diagnostics
        );
    }

    #[test]
    fn validates_an_authored_object_event_binding_with_utf8_spans() {
        let template = "<p>ž</p><citry-child v-on=\"listeners\" :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>";
        let binding_start = template.find("v-on").unwrap();
        let binding_end = binding_start + "v-on=\"listeners\"".len();
        let call_start = template.find("<citry-child").unwrap();
        let call_end = template[call_start..].find('>').unwrap() + call_start + 1;
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: call_start as u32,
                source_end: call_end as u32,
                bindings: vec![ComponentCallBinding {
                    kind: "events-object".to_owned(),
                    name: "v-on".to_owned(),
                    value: "listeners".to_owned(),
                    source_start: binding_start as u32,
                    source_end: binding_end as u32,
                }],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let call = artifact
            .elements
            .iter()
            .find_map(|item| item.local_call.as_ref())
            .unwrap();
        assert_eq!(call.bindings[0].kind, "events-object");
        assert_eq!(&template[binding_start..binding_end], "v-on=\"listeners\"");
        assert!(artifact.helpers.contains(&"toHandlers".to_owned()));
        // On a component, Vue passes the object alone, so an event name with
        // a capital letter becomes the `onFooBar` prop the child emits to.
        assert!(artifact.code.contains("_toHandlers(_ctx.listeners)"));
    }

    #[test]
    fn preserves_comparison_operators_in_declared_component_bindings() {
        let template = "<citry-child @input=\"value = value < 3\" :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>";
        let binding_start = template.find("@input").unwrap();
        let binding_end = binding_start + "@input=\"value = value < 3\"".len();
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: 0,
                source_end: (template.find('>').unwrap() + 1) as u32,
                bindings: vec![ComponentCallBinding {
                    kind: "event".to_owned(),
                    name: "@input".to_owned(),
                    value: "value = value < 3".to_owned(),
                    source_start: binding_start as u32,
                    source_end: binding_end as u32,
                }],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "comparison binding must remain valid Vue source: {:?}",
            artifact.diagnostics
        );
    }

    #[test]
    fn rejects_extra_or_reordered_local_call_props() {
        let compile_case = |template: &str| {
            let binding_start = template.find(":disabled").unwrap();
            let binding_end = binding_start + ":disabled=\"blocked\"".len();
            compile(CompileRequest {
                template: template.to_owned(),
                local_calls: vec![LocalCall {
                    local_id: "citryCallA".to_owned(),
                    type_key: "Child".to_owned(),
                    component_tag: "citry-child".to_owned(),
                    source_start: 0,
                    source_end: (template.find('>').unwrap() + 1) as u32,
                    bindings: vec![ComponentCallBinding {
                        kind: "prop".to_owned(),
                        name: ":disabled".to_owned(),
                        value: "blocked".to_owned(),
                        source_start: binding_start as u32,
                        source_end: binding_end as u32,
                    }],
                }],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            })
        };
        let extra = compile_case(
            "<citry-child :disabled=\"blocked\" v-bind=\"evil\" :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>",
        );
        assert!(
            extra
                .diagnostics
                .iter()
                .any(|item| item.code == "LOCAL_CALL_CLIENT_BINDING_MISMATCH")
        );
        let reordered = compile_case(
            "<citry-child :citry-id=\"$citryPrepared.calls.citryCallA.id\" :disabled=\"blocked\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>",
        );
        assert!(
            reordered
                .diagnostics
                .iter()
                .any(|item| item.code == "LOCAL_CALL_CLIENT_BINDING_MISMATCH")
        );
    }

    #[test]
    fn validates_definition_scoped_dynamic_element_alias() {
        let template = "<citry-dynamic-0123456789abcdef v-on:click=\"$x(($el) => ({value: 7}))\">x</citry-dynamic-0123456789abcdef>";
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![DynamicElement {
                alias: "citry-dynamic-0123456789abcdef".to_owned(),
                tag: "section".to_owned(),
                source_start: 0,
                source_end: template.find("\">").unwrap() as u32 + 2,
            }],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert!(
            artifact
                .code
                .contains("_createElementBlock(\"citry-dynamic-0123456789abcdef\"")
        );
        assert!(!artifact.code.contains("resolveComponent"));
        assert_eq!(artifact.dynamic_elements[0].tag, "section");
    }

    #[test]
    fn rejects_unclaimed_or_misplaced_reserved_dynamic_elements() {
        let template =
            "<div></div><citry-dynamic-0123456789abcdef></citry-dynamic-0123456789abcdef>";
        let unclaimed = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            unclaimed
                .diagnostics
                .iter()
                .any(|item| item.code == "DYNAMIC_ELEMENT_MISMATCH")
        );

        let misplaced = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![DynamicElement {
                alias: "citry-dynamic-0123456789abcdef".to_owned(),
                tag: "section".to_owned(),
                source_start: 0,
                source_end: 5,
            }],
        });
        assert!(
            misplaced
                .diagnostics
                .iter()
                .any(|item| item.code == "DYNAMIC_ELEMENT_MISMATCH")
        );
    }

    #[test]
    fn site_ids_hash_the_whole_path_joined_with_slashes() {
        // Python and the generated code name an element by its site id, so
        // the walk's step-by-step hash must equal the hash of the joined path.
        let artifact =
            compile_template(r#"<main><ul><li key="a">x</li><li>y</li></ul></main><p>z</p>"#);
        assert_eq!(artifact.elements.len(), 5);
        // One fixed value, the hash of `i:0:6d61696e/i:0:756c/k:61:6c69`, so
        // a change to how the path itself is spelled fails here too.
        assert_eq!(
            artifact.elements[2].site_id,
            "citryDirective1a15b0bc71c5545d899c924dca274eb267c847654705db636ea83fbd6e78bd93"
        );
        for element in &artifact.elements {
            assert_eq!(
                element.site_id,
                format!("citryDirective{}", hash(&element.path.join("/")))
            );
        }
    }

    fn compile_template(template: &str) -> CompileArtifact {
        compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        })
    }

    /// The `citry-on` directives of an artifact's elements, as
    /// (ordinal, argument, modifiers), in source order.
    fn citry_on_directives(
        artifact: &CompileArtifact,
    ) -> Vec<(usize, Option<String>, Vec<String>)> {
        artifact
            .elements
            .iter()
            .flat_map(|element| &element.directives)
            .filter(|directive| directive.name == "citry-on")
            .map(|directive| {
                (
                    directive.ordinal,
                    directive.argument.clone(),
                    directive.modifiers.clone(),
                )
            })
            .collect()
    }

    fn strings(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| (*value).to_owned()).collect()
    }

    #[test]
    fn rewrites_a_static_listener_with_citry_modifiers_into_a_plain_listener_and_a_directive() {
        let artifact =
            compile_template(r#"<p @keydown.escape.window.debounce.300ms="close">x</p>"#);
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        // The listener keeps its value and loses every modifier; the
        // directive carries the event, the timing as one token, and the
        // other modifiers sorted.
        assert!(
            artifact.transformed_template.contains(
                r#" @citry-on-0="close" v-citry-on:keydown.debounce-300ms.escape.window="'0'">x</p>"#
            ),
            "{}",
            artifact.transformed_template
        );
        // Vue compiles the plain listener as any other, under the props key
        // the browser directive reads it from.
        assert!(
            artifact.code.contains("onCitryOn0: _ctx.close"),
            "{}",
            artifact.code
        );
        assert!(
            artifact
                .code
                .contains(r#"const _directive_citry_on = _resolveDirective("citry-on")"#),
            "{}",
            artifact.code
        );
        assert!(
            artifact.code.contains(
                r#"[_directive_citry_on, '0', "keydown", { "debounce-300ms": true, "escape": true, "window": true }]"#
            ),
            "{}",
            artifact.code
        );
        assert!(
            artifact
                .helpers
                .iter()
                .any(|helper| helper == "resolveDirective")
                && artifact
                    .helpers
                    .iter()
                    .any(|helper| helper == "withDirectives")
        );
        let element = &artifact.elements[0];
        assert_eq!(
            element.lifecycle_signature,
            r#"[["citry-on","keydown",["debounce-300ms","escape","window"],"resolveDirective:citry-on",null]]"#
        );
        assert!(element.replacement_key.is_some());
        let [directive] = element.directives.as_slice() else {
            panic!("{:?}", element.directives);
        };
        assert_eq!(directive.ordinal, 0);
        assert_eq!(directive.name, "citry-on");
        assert_eq!(directive.argument.as_deref(), Some("keydown"));
        assert_eq!(
            directive.modifiers,
            strings(&["debounce-300ms", "escape", "window"])
        );
        assert!(directive.runtime_lifecycle);
        assert_eq!(
            directive.runtime_implementation.as_deref(),
            Some("resolveDirective:citry-on")
        );
        // The directive's span is the authored attribute's.
        let template = r#"<p @keydown.escape.window.debounce.300ms="close">x</p>"#;
        assert_eq!(
            &template[directive.source_start as usize..directive.source_end as usize],
            r#"@keydown.escape.window.debounce.300ms="close""#
        );
    }

    #[test]
    fn refuses_a_dynamic_event_name_and_a_component_tag() {
        // The parser refuses both when it reads the template; the compiler
        // refuses them too, so a caller that compiles without the parser
        // cannot let a run-time value pick what the listener hears.
        for template in [
            r#"<div @[name].outside="open = false">x</div>"#,
            r#"<div v-on:[name].window="go">x</div>"#,
            r#"<MyThing @click.outside="close"></MyThing>"#,
        ] {
            let artifact = compile_template(template);
            assert_eq!(artifact.transformed_template, template, "{template}");
            assert!(citry_on_directives(&artifact).is_empty(), "{template}");
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.code == "CITRY_LISTENER_SHAPE"),
                "{template}: {:?}",
                artifact.diagnostics
            );
        }
        // An inline statement still compiles as it does for any listener.
        let inline = compile_template(r#"<div @click.outside="open = false; count++">x</div>"#);
        assert!(
            inline
                .code
                .contains("onCitryOn0: $event => {_ctx.open = false; _ctx.count++}"),
            "{}",
            inline.code
        );
    }

    #[test]
    fn renames_click_right_and_click_middle_for_a_static_event_only() {
        let right =
            compile_template(r#"<div v-on:click.right.document.throttle="h($event)">x</div>"#);
        assert!(right.diagnostics.is_empty(), "{:?}", right.diagnostics);
        assert!(
            right.transformed_template.contains(
                r#"@citry-on-0="h($event)" v-citry-on:contextmenu.document.right.throttle-250ms="'0'""#
            ),
            "{}",
            right.transformed_template
        );
        assert!(
            right
                .code
                .contains("onCitryOn0: $event => (_ctx.h($event))"),
            "{}",
            right.code
        );
        assert!(
            right.code.contains(
                r#"[_directive_citry_on, '0', "contextmenu", { "document": true, "right": true, "throttle-250ms": true }]"#
            ),
            "{}",
            right.code
        );
        assert_eq!(
            citry_on_directives(&right),
            [(
                0,
                Some("contextmenu".to_owned()),
                strings(&["document", "right", "throttle-250ms"])
            )]
        );
        let middle = compile_template(r#"<div @click.middle.outside="h">x</div>"#);
        assert_eq!(
            citry_on_directives(&middle),
            [(
                0,
                Some("mouseup".to_owned()),
                strings(&["middle", "outside"])
            )]
        );
        // Another event keeps its name.
        let other = compile_template(r#"<div @keydown.right.window="h">x</div>"#);
        assert_eq!(
            citry_on_directives(&other),
            [(0, Some("keydown".to_owned()), strings(&["right", "window"]))]
        );
    }

    #[test]
    fn writes_a_bare_timing_modifier_and_a_listener_without_a_value() {
        let artifact = compile_template("<input @input.debounce.1s>");
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert!(
            artifact
                .transformed_template
                .contains(r#"@citry-on-0 v-citry-on:input.debounce-1000ms="'0'">"#),
            "{}",
            artifact.transformed_template
        );
        // With no value, Vue compiles an empty function, so the directive
        // still finds a function under the props key.
        assert!(
            artifact.code.contains("onCitryOn0: () => {}"),
            "{}",
            artifact.code
        );
        assert_eq!(
            citry_on_directives(&artifact),
            [(0, Some("input".to_owned()), strings(&["debounce-1000ms"]))]
        );
        // A bare timing modifier waits 250 ms, as for `@c-*` bindings.
        let bare = compile_template(r#"<div @scroll.throttle.debounce="h">x</div>"#);
        assert_eq!(
            citry_on_directives(&bare),
            [(
                0,
                Some("scroll".to_owned()),
                strings(&["debounce-250ms", "throttle-250ms"])
            )]
        );
        // Each timing modifier keeps its own time, in the order the
        // directive signature sorts them.
        let both = compile_template(r#"<input @input.debounce.1s.throttle.2s="h">"#);
        assert_eq!(
            citry_on_directives(&both),
            [(
                0,
                Some("input".to_owned()),
                strings(&["debounce-1000ms", "throttle-2000ms"])
            )]
        );
        let swapped = compile_template(r#"<input @input.debounce.2s.throttle.1s="h">"#);
        assert_ne!(
            both.elements[0].lifecycle_signature,
            swapped.elements[0].lifecycle_signature
        );
        let milliseconds = compile_template(r#"<input @input.debounce.300ms="h">"#);
        assert_eq!(
            citry_on_directives(&milliseconds),
            [(0, Some("input".to_owned()), strings(&["debounce-300ms"]))]
        );
    }

    #[test]
    fn numbers_rewritten_listeners_in_source_order() {
        // Two on one element, then one in a nested element.
        let artifact = compile_template(
            r#"<div><p @click.outside="a" @keydown.window="b">x</p><span><i @scroll.throttle.2s="c">y</i></span></div>"#,
        );
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        for fragment in [
            r#"@citry-on-0="a" v-citry-on:click.outside="'0'""#,
            r#"@citry-on-1="b" v-citry-on:keydown.window="'1'""#,
            r#"@citry-on-2="c" v-citry-on:scroll.throttle-2000ms="'2'""#,
        ] {
            assert!(
                artifact.transformed_template.contains(fragment),
                "{fragment}: {}",
                artifact.transformed_template
            );
        }
        assert!(
            artifact.code.contains(r#"onCitryOn0: _ctx.a,"#)
                && artifact.code.contains("onCitryOn1: _ctx.b")
                && artifact.code.contains("onCitryOn2: _ctx.c"),
            "{}",
            artifact.code
        );
        // The element's `_withDirectives` list has one entry per listener,
        // each holding its own number.
        for entry in [
            r#"[_directive_citry_on, '0', "click", { "outside": true }],"#,
            r#"[_directive_citry_on, '1', "keydown", { "window": true }]"#,
            r#"[_directive_citry_on, '2', "scroll", { "throttle-2000ms": true }]"#,
        ] {
            assert!(artifact.code.contains(entry), "{entry}: {}", artifact.code);
        }
        // The ordinal in the metadata counts the element's directives, so
        // it restarts for the nested element.
        assert_eq!(
            citry_on_directives(&artifact),
            [
                (0, Some("click".to_owned()), strings(&["outside"])),
                (1, Some("keydown".to_owned()), strings(&["window"])),
                (0, Some("scroll".to_owned()), strings(&["throttle-2000ms"])),
            ]
        );
    }

    #[test]
    fn a_rewritten_listener_keeps_its_place_among_other_directives_and_listeners() {
        let artifact =
            compile_template(r#"<div @click.stop.outside="a" v-show="open" @click="g">x</div>"#);
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let directives = artifact.elements[0]
            .directives
            .iter()
            .map(|directive| (directive.ordinal, directive.name.as_str()))
            .collect::<Vec<_>>();
        assert_eq!(directives, [(0, "citry-on"), (1, "show"), (2, "on")]);
        // The plain `@click` is untouched and stays a Vue listener.
        assert!(
            artifact.code.contains("onClick: _ctx.g"),
            "{}",
            artifact.code
        );
        // Runtime directives keep source order, so the signature has the
        // new directive first, then `v-show`.
        assert_eq!(
            artifact.elements[0].lifecycle_signature,
            r#"[["citry-on","click",["outside","stop"],"resolveDirective:citry-on",null],["show",null,[],"vShow",null]]"#
        );
    }

    #[test]
    fn a_rewritten_listener_meets_the_dynamic_model_marker_edit() {
        // The listener is the last authored attribute, and the marker is
        // appended after it, so both edits meet at the end of the tag. Each
        // order and the self-closing form give the same directive list.
        for template in [
            r#"<input :type="kind" v-model="x" @input.debounce="h">"#,
            r#"<input :type="kind" v-model="x" @input.debounce="h" />"#,
            r#"<input :type="kind" @input.debounce="h" v-model="x">"#,
        ] {
            let artifact = compile_template(template);
            assert!(
                artifact.diagnostics.is_empty(),
                "{template}: {:?}",
                artifact.diagnostics
            );
            let rewritten = &artifact.transformed_template;
            let listener = rewritten
                .find(r#"@citry-on-0="h" v-citry-on:input.debounce-250ms="'0'""#)
                .unwrap_or_else(|| panic!("{template}: {rewritten}"));
            let marker = rewritten
                .find(":__citryInputModelSite=")
                .unwrap_or_else(|| panic!("{template}: {rewritten}"));
            assert!(listener < marker, "{rewritten}");
            assert_eq!(rewritten.matches(":__citryInputModelSite=").count(), 1);
            // `_withDirectives` holds the model helper and the new
            // directive, which is the list the metadata describes.
            assert_eq!(
                artifact.code.matches("_directive_citry_on, '0'").count(),
                1,
                "{}",
                artifact.code
            );
            assert!(
                artifact.code.contains("[_vModelDynamic, _ctx.x]"),
                "{}",
                artifact.code
            );
            let names = artifact.elements[0]
                .directives
                .iter()
                .map(|directive| directive.name.as_str())
                .collect::<Vec<_>>();
            assert!(
                names == ["bind", "model", "citry-on"] || names == ["bind", "citry-on", "model"],
                "{names:?}"
            );
            assert_eq!(
                citry_on_directives(&artifact)
                    .into_iter()
                    .map(|(_, argument, modifiers)| (argument, modifiers))
                    .collect::<Vec<_>>(),
                [(Some("input".to_owned()), strings(&["debounce-250ms"]))]
            );
        }
        // With the model first, the listener's ordinal follows the model's.
        let artifact = compile_template(r#"<input :type="kind" v-model="x" @input.debounce="h">"#);
        assert_eq!(
            artifact.elements[0].lifecycle_signature,
            r#"[["model",null,[],"vModelDynamic",null],["citry-on","input",["debounce-250ms"],"resolveDirective:citry-on",null]]"#
        );
        assert_eq!(citry_on_directives(&artifact)[0].0, 2);
    }

    #[test]
    fn a_listener_without_citry_modifiers_is_not_rewritten() {
        let artifact = compile_template(
            r#"<div @click.stop.prevent="a" @keydown.enter.exact="b" @click.self.once="c">x</div>"#,
        );
        assert!(!artifact.transformed_template.contains("citry-on"));
        assert!(!artifact.code.contains("_directive_citry_on"));
        assert!(citry_on_directives(&artifact).is_empty());
    }

    /// Compile a template that must give no diagnostics, and return the
    /// artifact.
    fn compile_without_diagnostics(template: &str) -> CompileArtifact {
        let artifact = compile_template(template);
        assert!(
            artifact.diagnostics.is_empty(),
            "{template:?}: {:?}",
            artifact.diagnostics
        );
        artifact
    }

    #[test]
    fn rewrites_a_listener_with_spaces_around_the_equals_sign() {
        // The name edit must stop at the space before `=`, or the `=` and
        // the authored spacing would be replaced with the new name.
        let template = r#"<div @click.outside = "close"></div>"#;
        let artifact = compile_without_diagnostics(template);
        assert_eq!(
            artifact.transformed_template,
            r#"<div key="citryReplacement5148a043b69f1497b3e8f226649a2e5b7f5691665e5b11ebf24efd52fc5a010b" @citry-on-0 = "close" v-citry-on:click.outside="'0'"></div>"#
        );
        assert_eq!(
            citry_on_directives(&artifact),
            [(0, Some("click".to_owned()), strings(&["outside"]))]
        );
        // The directive's span covers the whole authored attribute,
        // spaces included.
        let directive = &artifact.elements[0].directives[0];
        assert_eq!(
            &template[directive.source_start as usize..directive.source_end as usize],
            r#"@click.outside = "close""#
        );
    }

    #[test]
    fn rewrites_a_listener_on_its_own_line_in_a_crlf_tag() {
        // CRLF line endings stay as authored, and the directive goes at the
        // end of the listener's own line, not after the next attribute.
        let template =
            "<div\r\n  id=\"a\"\r\n  @click.outside=\"close\"\r\n  class=\"x\"\r\n></div>";
        let artifact = compile_without_diagnostics(template);
        assert_eq!(
            artifact.transformed_template,
            "<div key=\"citryReplacement5148a043b69f1497b3e8f226649a2e5b7f5691665e5b11ebf24efd52fc5a010b\"\r\n  id=\"a\"\r\n  @citry-on-0=\"close\" v-citry-on:click.outside=\"'0'\"\r\n  class=\"x\"\r\n></div>"
        );
        let directive = &artifact.elements[0].directives[0];
        assert_eq!(
            &template[directive.source_start as usize..directive.source_end as usize],
            "@click.outside=\"close\""
        );
        assert_eq!(
            citry_on_directives(&artifact),
            [(0, Some("click".to_owned()), strings(&["outside"]))]
        );
    }

    #[test]
    fn a_listener_with_no_space_before_the_next_attribute_is_left_alone() {
        // The parser accepts this form but reports it, and a template with
        // any diagnostic gets no edits, so the listener is not half
        // rewritten.
        let template = r#"<div @click.window="a"class="x"></div>"#;
        let artifact = compile_template(template);
        assert_eq!(artifact.transformed_template, template);
        assert_eq!(
            artifact
                .diagnostics
                .iter()
                .map(|item| item.code.as_str())
                .collect::<Vec<_>>(),
            [
                "MissingWhitespaceBetweenAttributes",
                "MissingWhitespaceBetweenAttributes"
            ]
        );
        // The tightest form that compiles cleanly has one space; the added
        // directive then sits before the next attribute and leaves it
        // untouched.
        let spaced = compile_without_diagnostics(r#"<div @click.window="a" class="x"></div>"#);
        assert_eq!(
            spaced.transformed_template,
            r#"<div key="citryReplacementdd79f895e065a48b05e76840e65ff317316ffdfefd6f7879ec12fedaf949def2" @citry-on-0="a" v-citry-on:click.window="'0'" class="x"></div>"#
        );
    }

    #[test]
    fn a_rewritten_listener_and_a_static_key_do_not_overlap() {
        // The compiler replaces the authored `key` and appends the
        // directive at the listener's end; an overlap would add an
        // `OVERLAPPING_SOURCE_EDITS` diagnostic and leave the template as
        // authored. Both orders are checked.
        let before = compile_without_diagnostics(r#"<div key="k" @click.outside="a"></div>"#);
        assert_eq!(
            before.transformed_template,
            r#"<div key="citryReplacement2d41fc0edb70b799a98d25601b7226dc21cccb3f191c26779e9b60a6b52c026c" @citry-on-0="a" v-citry-on:click.outside="'0'"></div>"#
        );
        let after = compile_without_diagnostics(r#"<div @click.outside="a" key="k"></div>"#);
        assert_eq!(
            after.transformed_template,
            r#"<div @citry-on-0="a" v-citry-on:click.outside="'0'" key="citryReplacement2d41fc0edb70b799a98d25601b7226dc21cccb3f191c26779e9b60a6b52c026c"></div>"#
        );
        for artifact in [&before, &after] {
            assert_eq!(
                citry_on_directives(artifact),
                [(0, Some("click".to_owned()), strings(&["outside"]))]
            );
        }
    }

    #[test]
    fn rewrites_a_listener_on_a_v_for_item_once_for_every_item() {
        // The rewrite happens on the source, so one `@citry-on-0` serves
        // every item; the item's own key must stay in the generated code.
        let artifact = compile_without_diagnostics(
            r#"<ul><li v-for="item in items" :key="item.id" @click.outside="close(item)">x</li></ul>"#,
        );
        assert_eq!(
            artifact.transformed_template,
            r#"<ul><li v-for="item in items" :key="JSON.stringify(['citryReplacement29baf2a2cdd77d8374203c6c36c049dc85b0302c9b206a4f735dd83b7fb4a9ef', (item.id)])" @citry-on-0="close(item)" v-citry-on:click.outside="'0'">x</li></ul>"#
        );
        // The handler sees the loop variable, and the directive entry is
        // inside the loop body, so every item gets its own.
        for fragment in [
            "_renderList(_ctx.items, (item) => {",
            "onCitryOn0: $event => (_ctx.close(item))",
            r#"[_directive_citry_on, '0', "click", { "outside": true }]"#,
        ] {
            assert!(
                artifact.code.contains(fragment),
                "{fragment}: {}",
                artifact.code
            );
        }
        assert_eq!(artifact.code.matches("onCitryOn0:").count(), 1);
        // The metadata is for the `li`; its ordinal counts the `v-for` and
        // the key binding before the listener.
        assert_eq!(
            citry_on_directives(&artifact),
            [(2, Some("click".to_owned()), strings(&["outside"]))]
        );
        let item = artifact
            .elements
            .iter()
            .find(|element| !element.directives.is_empty())
            .expect("the item element");
        assert_eq!(
            item.directives
                .iter()
                .map(|directive| directive.name.as_str())
                .collect::<Vec<_>>(),
            ["for", "bind", "citry-on"]
        );
        assert_eq!(
            item.lifecycle_signature,
            r#"[["citry-on","click",["outside"],"resolveDirective:citry-on",null]]"#
        );
    }

    #[test]
    fn a_malformed_listener_time_gives_a_diagnostic_and_no_rewrite() {
        // Without the parser in front, a time such as `.300MS` would be
        // read as a key name and silently run at 250 ms.
        for time in ["300MS", "1m", "5", "1.5s", "300 ms"] {
            for modifier in ["debounce", "throttle"] {
                let template = format!(r#"<div @input.{modifier}.{time}="h">x</div>"#);
                let artifact = compile_template(&template);
                assert_eq!(artifact.transformed_template, template, "{template}");
                assert!(!artifact.code.contains("citry_on"), "{template}");
                assert!(citry_on_directives(&artifact).is_empty(), "{template}");
                let codes = artifact
                    .diagnostics
                    .iter()
                    .map(|item| item.code.as_str())
                    .collect::<Vec<_>>();
                assert!(
                    codes.contains(&"CITRY_LISTENER_SHAPE"),
                    "{template}: {codes:?}"
                );
            }
        }
        // A time with no timing modifier right before it.
        for template in [
            r#"<div @keydown.window.300ms="h">x</div>"#,
            r#"<div @input.debounce.1s.1s="h">x</div>"#,
        ] {
            let artifact = compile_template(template);
            assert_eq!(artifact.transformed_template, template, "{template}");
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.code == "CITRY_LISTENER_SHAPE"),
                "{template}"
            );
        }
        // A key name after the modifier is not a time and still works.
        let key = compile_without_diagnostics(r#"<div @keydown.debounce.enter="h">x</div>"#);
        assert_eq!(
            citry_on_directives(&key),
            [(
                0,
                Some("keydown".to_owned()),
                strings(&["debounce-250ms", "enter"])
            )]
        );
    }

    #[test]
    fn a_listener_time_past_the_largest_exact_number_gives_a_diagnostic() {
        // JavaScript holds whole numbers exactly only up to 2^53 - 1, so a
        // longer wait would be a different number in the browser.
        let largest =
            compile_without_diagnostics(r#"<div @input.debounce.9007199254740991ms="h">x</div>"#);
        assert_eq!(
            citry_on_directives(&largest),
            [(
                0,
                Some("input".to_owned()),
                strings(&["debounce-9007199254740991ms"])
            )]
        );
        for time in [
            "9007199254740992ms",
            // 9007199254741 seconds is 9007199254741000 ms.
            "9007199254741s",
            "99999999999999999999999999999999999999999999ms",
        ] {
            let template = format!(r#"<div @input.throttle.{time}="h">x</div>"#);
            let artifact = compile_template(&template);
            assert_eq!(artifact.transformed_template, template, "{time}");
            assert!(citry_on_directives(&artifact).is_empty(), "{time}");
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.code == "CITRY_LISTENER_SHAPE"),
                "{time}: {:?}",
                artifact.diagnostics
            );
        }
    }

    fn rejects_key(template: &str) -> bool {
        compile_template(template)
            .diagnostics
            .iter()
            .any(|item| item.code == "DYNAMIC_KEY_UNSUPPORTED")
    }

    #[test]
    fn composes_an_authored_key_with_the_lifecycle_digest() {
        // A `v-for` item with a runtime directive keeps its own key, so Vue
        // still tells the items apart when the list changes.
        let artifact = compile_template(
            "<ul><li v-for=\"item in items\" :title=\"x\" :key=\"item.id\" v-show=\"item.open\">a</li></ul>",
        );
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let template = &artifact.transformed_template;
        let start = template
            .find(":key=\"JSON.stringify(['citryReplacement")
            .unwrap_or_else(|| panic!("{template}"));
        let digest = &template[start + ":key=\"JSON.stringify(['citryReplacement".len()..];
        assert!(digest[..64].bytes().all(|byte| byte.is_ascii_hexdigit()));
        assert!(digest[64..].starts_with("', (item.id)])\""), "{template}");
        // The authored expression is copied inside its own quotes.
        let single = compile_template(
            "<ul><li v-for=\"item in items\" :key='item[\"id\"]' v-show=\"item.open\">a</li></ul>",
        );
        assert!(single.diagnostics.is_empty(), "{:?}", single.diagnostics);
        assert!(
            single
                .transformed_template
                .contains(r#":key='JSON.stringify(["citryReplacement"#),
            "{}",
            single.transformed_template
        );
        assert!(single.transformed_template.contains(r#", (item["id"])])'"#));
        let long_form = compile_template("<input v-bind:key=\"id\" v-model=\"name\">");
        assert!(
            long_form.diagnostics.is_empty(),
            "{:?}",
            long_form.diagnostics
        );
        assert!(long_form.transformed_template.contains(", (id)])\""));
    }

    #[test]
    fn rejects_a_key_it_cannot_compose() {
        // A dynamic argument could name any attribute, including `key`.
        assert!(rejects_key("<input :[name]=\"x\" v-model=\"name\">"));
        // Two keys on one element leave Vue two values to choose from.
        assert!(rejects_key("<input key=\"a\" :key=\"b\" v-model=\"name\">"));
        assert!(rejects_key(
            "<input :key=\"a\" :key=\"b\" v-model=\"name\">"
        ));
        // An unquoted value cannot be copied into a quoted attribute as is.
        assert!(rejects_key("<input :key=b v-model=\"name\">"));
    }

    #[test]
    fn composes_a_declared_prepared_key_with_the_lifecycle_digest() {
        let template = "<input v-bind=\"$citryPrepared.citryAttrsA\" :key=\"$citryPrepared.citryKeyA\" v-model=\"name\">";
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![ElementBinding {
                source_start: 0,
                source_end: template.len() as u32,
                attrs_binding_key: Some("citryAttrsA".to_owned()),
                key_binding_key: Some("citryKeyA".to_owned()),
                runtime_events_binding_key: None,
                browser_binding_keys: vec![],
            }],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert!(
            artifact
                .transformed_template
                .contains("JSON.stringify(['citryReplacement")
        );
        assert!(
            artifact
                .transformed_template
                .contains("$citryPrepared.citryKeyA")
        );
    }

    #[test]
    fn template_v_if_fragment_keeps_a_prepared_child_lifecycle_key() {
        let template = concat!(
            "<template v-if=\"ready\">",
            "<input v-bind=\"$citryPrepared.citryAttrsA\" ",
            ":key=\"$citryPrepared.citryKeyA\" v-model=\"name\">",
            "</template>"
        );
        let source_start = template.find("<input").unwrap();
        let source_end = source_start + template[source_start..].find('>').unwrap() + 1;
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![ElementBinding {
                source_start: source_start as u32,
                source_end: source_end as u32,
                attrs_binding_key: Some("citryAttrsA".to_owned()),
                key_binding_key: Some("citryKeyA".to_owned()),
                runtime_events_binding_key: None,
                browser_binding_keys: vec![],
            }],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert!(artifact.code.contains("_Fragment"), "{}", artifact.code);
        assert!(artifact.code.contains("key: 0"), "{}", artifact.code);
        assert!(
            artifact.code.contains("$citryPrepared.citryKeyA"),
            "{}",
            artifact.code
        );
    }

    #[test]
    fn template_v_if_fragment_keeps_a_native_local_call_key() {
        let template = concat!(
            "<template v-if=\"ready\">",
            "<citry-child :citry-id=\"$citryPrepared.calls.citryCallA.id\" ",
            ":key=\"$citryPrepared.calls.citryCallA.key\"></citry-child>",
            "</template>"
        );
        let source_start = template.find("<citry-child").unwrap();
        let source_end = source_start + template[source_start..].find('>').unwrap() + 1;
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: source_start as u32,
                source_end: source_end as u32,
                bindings: vec![],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });

        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        assert!(artifact.code.contains("_Fragment"), "{}", artifact.code);
        assert!(artifact.code.contains("key: 0"), "{}", artifact.code);
        assert!(
            artifact
                .code
                .contains("$citryPrepared.calls.citryCallA.key"),
            "{}",
            artifact.code
        );
        let matching_calls = artifact
            .elements
            .iter()
            .filter(|element| element.tag == "citry-child")
            .collect::<Vec<_>>();
        assert_eq!(matching_calls.len(), 1, "{:?}", artifact.elements);
        assert_eq!(
            matching_calls[0]
                .local_call
                .as_ref()
                .map(|call| call.local_id.as_str()),
            Some("citryCallA")
        );
    }

    #[test]
    fn lifecycle_tuple_changes_the_primitive_key_and_removal_restores_authored_key() {
        let compile_one = |directive: &str| {
            compile(CompileRequest {
                template: format!(r#"<input key="row" {directive}="name">"#),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            })
        };
        let plain = compile(CompileRequest {
            template: r#"<input key="row">"#.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        let eager = compile_one("v-model");
        let lazy = compile_one("v-model.lazy");
        assert!(plain.transformed_template.contains(r#"key="row""#));
        assert_ne!(eager.transformed_template, lazy.transformed_template);
        assert!(
            eager
                .transformed_template
                .contains(r#"key="citryReplacement"#)
        );
    }

    #[test]
    fn template_v_for_fragments_scope_child_lifecycle_revisions_per_row() {
        let compile_one = |directive: &str| {
            compile(CompileRequest {
                template: format!(
                    r#"<template v-if="ready"><template v-for="row in rows"><input {directive}="row.value"></template></template>"#
                ),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            })
        };
        let eager = compile_one("v-model");
        let lazy = compile_one("v-model.lazy");
        for artifact in [&eager, &lazy] {
            assert!(
                artifact.diagnostics.is_empty(),
                "{:?}",
                artifact.diagnostics
            );
            let replacement_key = artifact
                .elements
                .iter()
                .find(|element| element.tag == "input")
                .and_then(|element| element.replacement_key.as_deref())
                .expect("input has a lifecycle replacement key");
            assert!(artifact.code.contains("_Fragment"), "{}", artifact.code);
            assert!(
                artifact
                    .code
                    .contains(&format!(r#"key: "{replacement_key}""#)),
                "{}",
                artifact.code
            );
        }
        assert_ne!(
            eager.elements.last().unwrap().replacement_key,
            lazy.elements.last().unwrap().replacement_key
        );
    }

    #[test]
    fn model_and_translation_runtime_identity_matches_element_behavior() {
        let artifact = compile(CompileRequest {
            template: concat!(
                "<input type=\"text\" v-model=\"text\">",
                "<input type=\"checkbox\" v-model=\"checked\">",
                "<input type=\"radio\" v-model=\"picked\">",
                "<input :type=\"kind\" v-model=\"dynamic\">",
                "<input v-bind=\"attrs\" v-model=\"spread\">",
                "<select v-model=\"selected\"></select>",
                "<p v-c-tr=\"message\"></p>"
            )
            .to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        let identities = artifact
            .elements
            .iter()
            .flat_map(|element| &element.directives)
            .filter_map(|directive| directive.runtime_implementation.as_deref())
            .collect::<Vec<_>>();
        assert_eq!(
            identities,
            [
                "vModelText",
                "vModelCheckbox",
                "vModelRadio",
                "vModelDynamic",
                "vModelDynamic",
                "vModelSelect",
                "resolveDirective:c-tr"
            ]
        );
        for helper in [
            "vModelText",
            "vModelCheckbox",
            "vModelRadio",
            "vModelDynamic",
            "vModelSelect",
            "resolveDirective",
        ] {
            assert!(
                artifact.helpers.iter().any(|value| value == helper),
                "missing {helper}: {:?}",
                artifact.helpers
            );
        }
        let dynamic_markers = artifact
            .transformed_template
            .match_indices(":__citryInputModelSite=")
            .map(|(start, _)| start)
            .collect::<Vec<_>>();
        assert_eq!(dynamic_markers.len(), 2);
        let spread_start = artifact
            .transformed_template
            .find("v-bind=\"attrs\"")
            .unwrap();
        assert!(dynamic_markers[1] > spread_start);
    }

    #[test]
    fn rejects_an_authored_dynamic_model_site_marker() {
        let artifact = compile(CompileRequest {
            template: "<input :type=\"kind\" v-model=\"value\" :__citryInputModelSite=\"fake\">"
                .to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });

        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "RESERVED_MODEL_SITE_MARKER")
        );
    }

    #[test]
    fn rejects_direct_and_nested_local_calls_created_by_v_for() {
        let template = "<div v-for=\"item in items\"><template #default><citry-child :citry-id=\"$citryPrepared.calls.citryCallA.id\" :key=\"$citryPrepared.calls.citryCallA.key\"></citry-child></template></div>";
        let start = template.find("<citry-child").unwrap();
        let end = start + template[start..].find('>').unwrap() + 1;
        let artifact = compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![LocalCall {
                local_id: "citryCallA".to_owned(),
                type_key: "Child".to_owned(),
                component_tag: "citry-child".to_owned(),
                source_start: start as u32,
                source_end: end as u32,
                bindings: vec![],
            }],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        });
        assert!(
            artifact
                .diagnostics
                .iter()
                .any(|item| item.code == "CITRY_COMPONENT_IN_V_FOR")
        );
    }

    #[test]
    fn supports_empty_fragment_and_component_only_roots() {
        for template in ["", "<p>A</p><p>B</p>", "<citry-child></citry-child>"] {
            let artifact = compile(CompileRequest {
                template: template.to_owned(),
                local_calls: vec![],
                local_call_runs: vec![],
                element_bindings: vec![],
                dynamic_elements: vec![],
            });
            assert!(
                artifact.diagnostics.is_empty(),
                "{template:?}: {:?}",
                artifact.diagnostics
            );
        }
    }

    #[test]
    fn allows_audited_ordinary_expression_helpers() {
        let artifact = compile(CompileRequest {
            template: r#"<div :class="{active: yes}" :style="{display: mode}"><i v-for="item in items" :key="item">{{ item }}</i><button @keyup.enter="go">go</button></div>"#.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
        dynamic_elements: vec![],
        });
        assert!(
            artifact.diagnostics.is_empty(),
            "{:?}",
            artifact.diagnostics
        );
        for helper in ["normalizeClass", "normalizeStyle", "renderList", "withKeys"] {
            assert!(
                artifact.helpers.contains(&helper.to_owned()),
                "missing {helper}"
            );
        }
    }

    fn compile_plain(template: &str) -> CompileArtifact {
        compile(CompileRequest {
            template: template.to_owned(),
            local_calls: vec![],
            local_call_runs: vec![],
            element_bindings: vec![],
            dynamic_elements: vec![],
        })
    }

    #[test]
    fn statement_text_is_reported_unless_a_handler_separates_it_with_semicolons() {
        // Vue reads a handler as statements only when it contains `;`. A
        // statement in a position that holds one expression cannot run in the
        // browser (`$event => (if ...)`, `title: if ...`), so each form must be
        // a compile diagnostic.
        for template in [
            "<button @click=\"if (a) b = 1\">x</button>",
            "<button @click=\"let z = 1\">x</button>",
            "<button @click=\"const z = 1\">x</button>",
            "<button @click=\"{ b = 1 }\">x</button>",
            "<button @click=\"throw e\">x</button>",
            "<button @click=\"while (a) a--\">x</button>",
            "<button @click=\"a = 1 // note\">x</button>",
            "<button :title=\"if (a) b\">x</button>",
            "<button :title=\"a; b\">x</button>",
            "<p v-for=\"x in if (a) b\">x</p>",
            "<p v-if=\"let z = 1\">x</p>",
        ] {
            let artifact = compile_plain(template);
            assert!(
                artifact
                    .diagnostics
                    .iter()
                    .any(|item| item.code == "InvalidExpression"),
                "{template}: {:?}\n{}",
                artifact.diagnostics,
                artifact.code
            );
        }
        // With a `;` the same statements compile to a block-bodied handler, and
        // expression handlers keep the concise form.
        for (template, expected) in [
            (
                "<button @click=\"if (a) b = 1;\">x</button>",
                "onClick: $event => {if (_ctx.a) _ctx.b = 1;}",
            ),
            (
                "<button @click=\"let z = a; b = z\">x</button>",
                "onClick: $event => {let z = _ctx.a; _ctx.b = z}",
            ),
            // A handler that starts with a name is still statements when a `;`
            // follows; only a handler that is exactly one reference or one
            // function is passed through unwrapped.
            (
                "<button @click=\"foo; bar()\">x</button>",
                "onClick: $event => {_ctx.foo; _ctx.bar()}",
            ),
            (
                "<button @click=\"a.b; c()\">x</button>",
                "onClick: $event => {_ctx.a.b; _ctx.c()}",
            ),
            (
                "<button @click=\"() => a; b()\">x</button>",
                "onClick: $event => {() => _ctx.a; _ctx.b()}",
            ),
            ("<button @click=\"a.b\">x</button>", "onClick: _ctx.a.b"),
            // A trailing line comment would hide the block's closing `}`, so it
            // is written as a block comment; `//` inside a string is kept.
            (
                "<button @click=\"n = 1; // note\">x</button>",
                "onClick: $event => {_ctx.n = 1; /*  note */}",
            ),
            (
                "<button @click=\"() => { a; } // note\" :title=\"t\">x</button>",
                "onClick: () => { _ctx.a; } /*  note */,",
            ),
            (
                "<button @click=\"n = '//'; m = 2\">x</button>",
                "onClick: $event => {_ctx.n = '//'; _ctx.m = 2}",
            ),
            (
                "<button @click=\"b = 1\">x</button>",
                "onClick: $event => (_ctx.b = 1)",
            ),
            (
                "<button @click=\"a ? b() : c()\">x</button>",
                "onClick: $event => (_ctx.a ? _ctx.b() : _ctx.c())",
            ),
            (
                "<button @click=\"() => { a; b }\">x</button>",
                "onClick: () => { _ctx.a; _ctx.b }",
            ),
        ] {
            let artifact = compile_plain(template);
            assert!(
                artifact.diagnostics.is_empty(),
                "{template}: {:?}",
                artifact.diagnostics
            );
            assert!(
                artifact.code.contains(expected),
                "{template}:\n{}",
                artifact.code
            );
        }
    }
}
