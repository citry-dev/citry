//! HTML character-reference decoding for the text Vue reads from a template.
//!
//! Vue decodes the references in an expression before it reads it as
//! JavaScript: a directive value by the HTML attribute rule, and the text of
//! an interpolation (`{{ … }}`) by the text rule. The parser hands this crate
//! a simple expression already decoded, but several steps read an expression
//! back from the template source by its span. They call
//! [`authored_expression_text`] so they read what Vue reads.
//! Each reference is decoded by `vize_l1`'s decoder, the one `vize_armature`'s
//! tokenizer uses for the values the parser hands over, so both read a
//! reference the same way.

use vize_l0::{Allocator, Span, String};
use vize_l1::markup::entity::{EntityContext, decode_one};

/// The text Vue reads from the expression written at `span` of `source`.
///
/// A directive value decodes by the attribute rule: a legacy name (a named
/// reference HTML also accepts without `;`) that `=` or a letter or digit
/// follows stays as written. An interpolation's text decodes by the text
/// rule, where such a name decodes too.
#[must_use]
pub fn authored_expression_text(source: &str, span: Span) -> String {
    let authored = span.slice(source);
    if !authored.contains('&') {
        return String::from(authored);
    }
    if is_interpolation_content(source, span.start as usize) {
        decode_html_text_entities(authored)
    } else {
        decode_html_attribute_entities(authored)
    }
}

/// [`authored_expression_text`] as a string that lives as long as
/// `source`: the source slice itself when nothing decodes, else a copy in
/// `allocator`.
#[must_use]
pub fn authored_expression_str<'a>(
    allocator: &'a Allocator,
    source: &'a str,
    span: Span,
) -> &'a str {
    let authored = span.slice(source);
    if !authored.contains('&') {
        return authored;
    }
    let text = authored_expression_text(source, span);
    if text.as_str() == authored {
        return authored;
    }
    allocator.alloc_str(text.as_str())
}

/// Whether the expression that starts at `start` sits inside `{{ }}`: the
/// text after the nearest quote, `=` or `>` before it holds a `{{` only when
/// the expression is in an interpolation. Searching only that stretch keeps
/// each call short.
///
/// This assumes the default `{{ }}` delimiters, which Citry uses. A `{{`
/// written inside an attribute value before the expression, such as in a
/// `v-for` alias, would make it read as an interpolation; the two rules
/// differ only for a legacy name that `=` or a letter or digit follows.
fn is_interpolation_content(source: &str, start: usize) -> bool {
    let before = source.get(..start).unwrap_or_default();
    let from = before.rfind(['"', '\'', '=', '>']).unwrap_or(0);
    before.get(from..).unwrap_or_default().contains("{{")
}

/// Decode references in an attribute value, where a legacy name without `;`
/// followed by `=` or a letter or digit stays as written.
#[must_use]
pub fn decode_html_attribute_entities(source: &str) -> String {
    decode_html_entities_in(source, EntityContext::Attribute)
}

/// Decode references in text, where a legacy name without `;` decodes even
/// before `=` or a letter or digit (`&copyX` reads as `©X`).
#[must_use]
pub fn decode_html_text_entities(source: &str) -> String {
    decode_html_entities_in(source, EntityContext::Text)
}

fn decode_html_entities_in(source: &str, context: EntityContext) -> String {
    if !source.contains('&') {
        return String::from(source);
    }
    let mut out = String::with_capacity(source.len());
    let mut index = 0usize;
    // Each reference is read once and the scan moves past it, so the `&` a
    // reference decodes to never starts another: `&amp;#40;` reads as `&#40;`.
    while let Some(rest) = source.get(index..)
        && let Some(ch) = rest.chars().next()
    {
        if ch == '&'
            && let Some((decoded, consumed)) = decode_one(rest.as_bytes(), context)
        {
            // A named reference may stand for more than one character.
            decoded.for_each(|decoded_ch| out.push(decoded_ch));
            index += consumed;
            continue;
        }
        out.push(ch);
        index += ch.len_utf8();
    }
    out
}
