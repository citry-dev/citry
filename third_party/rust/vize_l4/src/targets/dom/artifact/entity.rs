//! HTML entity decoding for JS string emission.
//!
//! This mirrors `vize_armature`'s tokenizer entity rules so L2 text and static
//! prop emission see the same decoded content the shipped DOM lane lowers.

use core::cmp::min;
use core::num::IntErrorKind;

use htmlize::{Context, ENTITIES, ENTITY_MAX_LENGTH, ENTITY_MIN_LENGTH};
use vize_l0::String;

/// Decode the character references in template text by the HTML text
/// rule. A legacy name (a named reference HTML also accepts
/// without `;`, such as `&copy`) decodes here even before `=` or a letter
/// or digit, so `&copyX` reads as `©X`.
///
/// Each reference is read once, so a written `&amp;#40;` reads as `&#40;`,
/// as in Vue and the browser.
pub fn decode_html_entities(source: &str) -> String {
    decode_html_entities_in(source, Context::General)
}

/// Static SSR text, decoded by the same text rule as
/// [`decode_html_entities`]: each reference once, so `&amp;#40;` stays the
/// text `&#40;`, which escapes back to `&amp;#40;`.
pub fn decode_ssr_static_text(source: &str) -> String {
    decode_html_entities_in(source, Context::General)
}

/// Decode HTML entities in an authored attribute value with the tokenizer's
/// attribute-context rules (a legacy named reference followed by `=` or an
/// alphanumeric stays literal), the same decoding the template parser
/// applies to every attribute value. So a URL such as `?q=x&region=eu`
/// keeps its `&region`. The browser reads attribute values this way, and
/// so does Vue when no letter, digit or `=` follows the name; for `a&notin`, Vue
/// writes `a¬in` where the browser and this decoder keep it.
pub fn decode_html_attribute_entities(source: &str) -> String {
    decode_html_entities_in(source, Context::Attribute)
}

/// Decode `source` by `context`'s rule, each reference once.
fn decode_html_entities_in(source: &str, context: Context) -> String {
    if !source.contains('&') {
        return String::from(source);
    }

    let mut out = String::with_capacity(source.len());
    let mut rest = source;
    while !rest.is_empty() {
        let decoded = try_decode_entity(rest.as_bytes(), context);
        rest = push_decoded(&mut out, rest, decoded);
    }
    out
}

/// Push one decoded reference, or else the next authored char, and return
/// the rest of `rest`. A reference spans ASCII bytes only, so it ends on a
/// char boundary.
fn push_decoded<'s>(out: &mut String, rest: &'s str, decoded: Option<(char, usize)>) -> &'s str {
    if let Some((ch, consumed)) = decoded
        && let Some(after) = rest.get(consumed..)
    {
        out.push(ch);
        return after;
    }
    let mut chars = rest.chars();
    if let Some(ch) = chars.next() {
        out.push(ch);
    }
    chars.as_str()
}

fn try_decode_entity(input: &[u8], context: Context) -> Option<(char, usize)> {
    if input.first() != Some(&b'&') {
        return None;
    }
    if input.get(1) == Some(&b'#') {
        decode_numeric_entity(input)
    } else {
        decode_named_entity(input, context)
    }
}

fn first_scalar(expansion: &[u8]) -> Option<char> {
    core::str::from_utf8(expansion).ok()?.chars().next()
}

fn decode_named_entity(input: &[u8], context: Context) -> Option<(char, usize)> {
    let index = 1 + input
        .iter()
        .skip(1)
        .take(ENTITY_MAX_LENGTH - 1)
        .take_while(|byte| byte.is_ascii_alphanumeric())
        .count();

    let mut consumed_end = index;
    match input.get(index).copied() {
        Some(b';') => consumed_end = index + 1,
        Some(b'=') if context == Context::Attribute => return None,
        _ => {}
    }

    if context == Context::Attribute {
        let candidate = input.get(..consumed_end)?;
        if candidate.len() < ENTITY_MIN_LENGTH {
            return None;
        }
        let expansion = ENTITIES.get(candidate)?;
        let ch = first_scalar(expansion)?;
        return Some((ch, consumed_end));
    }

    let max_len = min(consumed_end, ENTITY_MAX_LENGTH);
    for check_len in (ENTITY_MIN_LENGTH..=max_len).rev() {
        if let Some(expansion) = input.get(..check_len).and_then(|name| ENTITIES.get(name)) {
            let ch = first_scalar(expansion)?;
            return Some((ch, check_len));
        }
    }
    None
}

fn decode_numeric_entity(input: &[u8]) -> Option<(char, usize)> {
    let [b'&', b'#', rest @ ..] = input else {
        return None;
    };

    let mut position = 2usize;
    let number = match rest {
        [b'x' | b'X', digits @ ..] => {
            let hex = leading_run(digits, u8::is_ascii_hexdigit);
            if hex.is_empty() {
                return None;
            }
            position += 1 + hex.len();
            u32::from_str_radix(core::str::from_utf8(hex).ok()?, 16)
        }
        [c, ..] if c.is_ascii_digit() => {
            let dec = leading_run(rest, u8::is_ascii_digit);
            position += dec.len();
            core::str::from_utf8(dec).ok()?.parse::<u32>()
        }
        _ => return None,
    };

    let mut end = position;
    if input.get(position) == Some(&b';') {
        end = position + 1;
    }

    let ch = match number {
        Ok(n) => correct_numeric_entity(n),
        Err(error) if *error.kind() == IntErrorKind::PosOverflow => '\u{FFFD}',
        Err(_) => return None,
    };
    Some((ch, end))
}

/// The longest prefix of `bytes` whose bytes all satisfy `keep`.
fn leading_run(bytes: &[u8], keep: fn(&u8) -> bool) -> &[u8] {
    let len = bytes.iter().take_while(|byte| keep(byte)).count();
    bytes.split_at_checked(len).map_or(bytes, |(run, _)| run)
}

fn correct_numeric_entity(number: u32) -> char {
    match number {
        0x00 => '\u{FFFD}',
        0x11_0000.. => '\u{FFFD}',
        0xD800..=0xDFFF => '\u{FFFD}',
        0x80 => '\u{20AC}',
        0x82 => '\u{201A}',
        0x83 => '\u{0192}',
        0x84 => '\u{201E}',
        0x85 => '\u{2026}',
        0x86 => '\u{2020}',
        0x87 => '\u{2021}',
        0x88 => '\u{02C6}',
        0x89 => '\u{2030}',
        0x8A => '\u{0160}',
        0x8B => '\u{2039}',
        0x8C => '\u{0152}',
        0x8E => '\u{017D}',
        0x91 => '\u{2018}',
        0x92 => '\u{2019}',
        0x93 => '\u{201C}',
        0x94 => '\u{201D}',
        0x95 => '\u{2022}',
        0x96 => '\u{2013}',
        0x97 => '\u{2014}',
        0x98 => '\u{02DC}',
        0x99 => '\u{2122}',
        0x9A => '\u{0161}',
        0x9B => '\u{203A}',
        0x9C => '\u{0153}',
        0x9E => '\u{017E}',
        0x9F => '\u{0178}',
        scalar => char::from_u32(scalar).unwrap_or('\u{FFFD}'),
    }
}

#[cfg(test)]
mod tests {
    use super::{decode_html_attribute_entities, decode_html_entities};

    #[test]
    fn decodes_named_entities_like_text_tokenization() {
        assert_eq!(decode_html_entities("&times;"), "\u{00d7}");
        assert_eq!(decode_html_entities("&timesX"), "\u{00d7}X");
        assert_eq!(decode_html_entities("&&amp;"), "&&");
    }

    #[test]
    fn reads_each_reference_once() {
        // `&amp;#40;` is the reference `&amp;` followed by the text `#40;`,
        // so it reads as `&#40;` in text and in an attribute value alike.
        assert_eq!(decode_html_entities("&amp;#40;"), "&#40;");
        assert_eq!(decode_html_attribute_entities("&amp;#41;"), "&#41;");
    }

    #[test]
    fn decodes_attribute_values_by_the_attribute_rule() {
        // A legacy name without `;` before `=` or a letter or digit stays as
        // written in an attribute value, as Vue's tokenizer and the browser
        // read it; elsewhere it decodes as in text.
        assert_eq!(
            decode_html_attribute_entities("/search?q=x&region=eu"),
            "/search?q=x&region=eu"
        );
        assert_eq!(decode_html_attribute_entities("a&copy=b"), "a&copy=b");
        assert_eq!(decode_html_attribute_entities("&timesX"), "&timesX");
        assert_eq!(decode_html_attribute_entities("x&copy"), "x\u{a9}");
        assert_eq!(
            decode_html_attribute_entities("&copy; &times;"),
            "\u{a9} \u{d7}"
        );
        assert_eq!(decode_html_attribute_entities("&#128;"), "\u{20ac}");
        assert_eq!(decode_html_entities("x&region=eu"), "x\u{ae}ion=eu");
    }

    #[test]
    fn applies_html_numeric_correction_table() {
        assert_eq!(decode_html_entities("&#128;"), "\u{20ac}");
        assert_eq!(decode_html_entities("&#55296;"), "\u{fffd}");
    }
}
