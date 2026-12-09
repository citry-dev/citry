//! Compiler globals for authored template expressions.
//!
//! Semantic host scopes are broader than Vue's template allow-list. `require`
//! and `arguments` are the additional identifier-walk exceptions Vue preserves;
//! generated render locals and helpers must survive the later codegen walk.

/// Whether the compiler leaves a reference unprefixed without a local binding.
pub fn is_template_global(name: &str) -> bool {
    vize_l0::template_globals::is_vue_template_global(name)
        || matches!(
            name,
            // Citry: the browser globals and constructors vize 0.420.0
            // also left unprefixed. Vue's own list leaves them out, but
            // Citry templates have used them (`new window.FormData(...)`),
            // and prefixing them as `_ctx.window` breaks those templates.
            "Function"
                | "Promise"
                | "Proxy"
                | "Reflect"
                | "WeakMap"
                | "WeakSet"
                | "window"
                | "document"
                | "navigator"
                | "globalThis"
                | "exports"
                | "module"
                | "require"
                | "arguments"
                | "import"
                | "_ctx"
                | "_cache"
                | "_push"
                | "_parent"
                | "_toNumber"
        )
}
