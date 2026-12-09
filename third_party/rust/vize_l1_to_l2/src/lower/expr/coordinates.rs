//! Keep original decoding geometry beside the compatibility lane's one AST.

use super::{Cx, ExprRef, OpaqueReason, VueFilterExpr, expression_in, opaque_at};
use crate::expression_coordinates::expression_coordinates;
use vize_l0::{Allocator, Span};
use vize_l1::embed::{
    EmbedSource, SourceError, prepare_attribute_value, prepare_vue_interpolation_in,
};
use vize_l1::markup::entity::needs_decoding;
use vize_l2::expr::JsExpr;
use vize_l2::provenance::ProvenanceSink;

#[cfg(test)]
mod tests;

/// Decodes the character references of the authored text at a span, by
/// one HTML rule.
type Prepare = for<'a> fn(&'a Allocator, &'a str, Span) -> Result<EmbedSource<'a>, SourceError>;

pub(super) fn expression<'a>(
    cx: &Cx<'a, impl ProvenanceSink>,
    raw: &'a str,
    span: Span,
    filters: bool,
) -> ExprRef<'a> {
    decoded_expression(cx, raw, span, filters, prepare_attribute_value)
}

/// Citry: Vue decodes the references in `{{ }}` by the HTML text rule, so
/// `{{ 'a&copy=b' }}` reads `&copy` as the copyright sign. A directive value
/// keeps the attribute rule of [`expression`], where `&copy=` stays as
/// written. `raw` is already trimmed, so the interpolation preparer's own
/// whitespace trim keeps the same window.
pub(super) fn interpolation<'a>(
    cx: &Cx<'a, impl ProvenanceSink>,
    raw: &'a str,
    span: Span,
    filters: bool,
) -> ExprRef<'a> {
    decoded_expression(cx, raw, span, filters, prepare_vue_interpolation_in)
}

fn decoded_expression<'a>(
    cx: &Cx<'a, impl ProvenanceSink>,
    raw: &'a str,
    span: Span,
    filters: bool,
    prepare: Prepare,
) -> ExprRef<'a> {
    // Retain the current reference-free path and allocation count.
    if !needs_decoding(raw.as_bytes()) {
        return plain(cx, raw, span, filters);
    }
    if cx
        .source
        .get(span.start as usize..span.end as usize)
        .is_none_or(|original| !core::ptr::eq(original, raw))
    {
        return opaque_at(cx, OpaqueReason::SourceCoordinates, raw, span);
    }
    let Ok(source) = prepare(cx.allocator, cx.source, span) else {
        return opaque_at(cx, OpaqueReason::SourceCoordinates, raw, span);
    };
    let text = source.text();
    if cx.foreign_dialect.is_some() || source.decode_map().is_none() {
        return plain(cx, text, span, filters);
    }
    if let Some(filter) = filter(cx, text, span, filters) {
        return filter;
    }
    let Ok(coordinates) = expression_coordinates(cx.allocator, cx.source, source, 0) else {
        return opaque_at(cx, OpaqueReason::SourceCoordinates, text, span);
    };
    // Same complete-expression parser/guard as ExprRef::parse_js_in, exactly
    // once. Allocate one JsExpr after pairing its existing AST with the map.
    let ast = match JsExpr::parse_ast_in(cx.allocator, text) {
        Ok(ast) => cx.allocator.alloc(ast),
        Err(reason) => return opaque_at(cx, reason, text, span),
    };
    match JsExpr::from_retained_in(cx.allocator, ast, text, span, coordinates) {
        Ok(js) => ExprRef::Js(js),
        Err(_) => opaque_at(cx, OpaqueReason::SourceCoordinates, text, span),
    }
}

fn plain<'a>(
    cx: &Cx<'a, impl ProvenanceSink>,
    text: &'a str,
    span: Span,
    filters: bool,
) -> ExprRef<'a> {
    filter(cx, text, span, filters).unwrap_or_else(|| expression_in(cx, text, span))
}

fn filter<'a>(
    cx: &Cx<'a, impl ProvenanceSink>,
    text: &'a str,
    span: Span,
    filters: bool,
) -> Option<ExprRef<'a>> {
    if filters && let Some(filter) = VueFilterExpr::parse_in(cx.allocator, text, span) {
        return Some(ExprRef::Filter(filter));
    }
    None
}
