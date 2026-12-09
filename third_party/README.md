# Third-party dependencies

This directory contains upstream git submodules and local copies of dependencies that are not part of our core codebase.

## Structure

Third-party dependencies are organized by language:

- `rust/` - Rust crates and dependencies
- `py/` - Python packages
- `js/` - JavaScript/TypeScript packages
- `go/` - Go packages
- `php/` - PHP packages

## Current dependencies

### Rust

- **ruff** (`rust/ruff/`) - Python parser and AST library used by `python_safe_eval`

  - **URL**: https://github.com/astral-sh/ruff.git
  - **Used by**: `crates/python_safe_eval`
  - **License**: MIT
  - **Update policy**: Pin to specific tags/commits, update intentionally

  NOTE: While Rust's Cargo has a feature to define a dependency via git URL,
  this didn't work for unknown reason. And Ruff's Python parser is an internal package. Hence why this is defined as git submodule.

### Patched Vize compiler crates

Citry needs fixes that upstream vize does not have yet, so it keeps
patched copies of five vize 0.868.0 crates under `rust/`. Each is built
from its crates.io source archive.

vize is a Rust port of Vue's template compiler. It compiles a template
into a render function (the JavaScript that builds a component's
elements). The newer code path (`vize_l1_to_l2`, then `vize_l4`) handles
most templates. When `vize_l4` refuses a template (reports that it cannot
write it), `vize_atelier_core` compiles it on the older code path.

| Crate | What it does | Archive SHA-256 |
| --- | --- | --- |
| [`vize_armature`](rust/vize_armature/README.citry.md) | parses a template | `f9f9ecd86bae8a8285f8df1b5da15b6e9c907ab02423ce30c2e8499546da01db` |
| [`vize_atelier_core`](rust/vize_atelier_core/README.citry.md) | writes the render function on the older code path, used when `vize_l4` refuses a template | `159e451c5f78a945bfb6f6fca8c5b3136c12adccaf5be455636c48d3478b8745` |
| [`vize_atelier_dom`](rust/vize_atelier_dom/README.citry.md) | the entry point Citry calls to compile a template for the browser; it tries the newer code path and falls back to the older one | `f420deaf3f9be8ce852b00cb11c80ad36d755c74485478fccf9e070d9cf9cf1d` |
| [`vize_l1_to_l2`](rust/vize_l1_to_l2/README.citry.md) | turns the parsed template into the operations `vize_l4` writes from | `f212ee2aa6fb323d59b5c4005f7ee28f0da482c1fe3238c981bd96c1bcc75282` |
| [`vize_l4`](rust/vize_l4/README.citry.md) | writes the render function on the newer code path | `4d36773c05b22479042c37ef03a85d0090531dc07c5a87dd3b0c6cce8f010276` |

The archives were packaged from the upstream vize repository at commit
`977ba67874aa9db7ad244812a3e2496da64247dc`
([`ubugeeei-prod/vize`](https://github.com/ubugeeei-prod/vize/commit/977ba67874aa9db7ad244812a3e2496da64247dc))
with uncommitted changes in the tree, so each archive, not the commit, is
the source. Citry names the patched packages `0.868.0+citry.1`. They are
MIT-licensed. Each crate's `README.citry.md` (linked in the table) lists
every change Citry made and why.

Cargo builds these crates into `citry_core` as dependencies of
`citry_vue_compiler`; Citry does not publish them on their own. Update a
copy only on purpose, and remove it when a released vize contains the same
fix and Citry's regression tests pass against that release.

## Adding a new submodule

See the [Common Development Tasks](../docs/codebase.md#adding-a-git-submodule) documentation for instructions on adding new git submodules.

## License compliance

All third-party dependencies should have their licenses documented here. Ensure compliance with all upstream licenses when using these dependencies.

The citry-core wheel also compiles in crates from crates.io. For html5gum, `packages/py/citry_core/LICENSE-html5gum` holds the license of the release that `Cargo.lock` builds, and a test in `packages/py/citry_core/tests/test_distribution_artifacts.py` fails when the locked version changes without a checked license digest.
