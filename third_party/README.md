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

Vize is the Rust port of Vue's template compiler that Citry uses. Citry keeps
local, patched copies of five Vize 0.868.0 crates under `rust/`. Each comes
from its crates.io source archive:

| Crate | What it does | Archive SHA-256 |
| --- | --- | --- |
| [`vize_armature`](rust/vize_armature/README.citry.md) | parses a template | `f9f9ecd86bae8a8285f8df1b5da15b6e9c907ab02423ce30c2e8499546da01db` |
| [`vize_atelier_core`](rust/vize_atelier_core/README.citry.md) | writes the render function on the older code path, used when `vize_l4` refuses a template | `159e451c5f78a945bfb6f6fca8c5b3136c12adccaf5be455636c48d3478b8745` |
| [`vize_atelier_dom`](rust/vize_atelier_dom/README.citry.md) | the entry point Citry calls to compile a template for the browser; it tries the newer code path and falls back to the older one | `f420deaf3f9be8ce852b00cb11c80ad36d755c74485478fccf9e070d9cf9cf1d` |
| [`vize_l1_to_l2`](rust/vize_l1_to_l2/README.citry.md) | turns the parsed template into the operations `vize_l4` writes from | `f212ee2aa6fb323d59b5c4005f7ee28f0da482c1fe3238c981bd96c1bcc75282` |
| [`vize_l4`](rust/vize_l4/README.citry.md) | writes the render function on the newer code path | `4d36773c05b22479042c37ef03a85d0090531dc07c5a87dd3b0c6cce8f010276` |

All five archives come from the upstream Vize repository at commit
`977ba67874aa9db7ad244812a3e2496da64247dc`
([`ubugeeei-prod/vize`](https://github.com/ubugeeei-prod/vize/commit/977ba67874aa9db7ad244812a3e2496da64247dc)).
Citry identifies the patched packages as version `0.868.0+citry.1`. They are
MIT-licensed; each crate's `README.citry.md` (linked in the table) records
every change Citry made and why.

When `citry_vue_compiler` consumes these source dependencies, Cargo compiles
them into `citry_core`. They have no separate publication or deployment. The
local copies are updated intentionally and should be removed when the fixes
ship in a compatible released Vize version and the Citry regression tests pass.

## Adding a new submodule

See the [Common Development Tasks](../docs/codebase.md#adding-a-git-submodule) documentation for instructions on adding new git submodules.

## License compliance

All third-party dependencies should have their licenses documented here. Ensure compliance with all upstream licenses when using these dependencies.

The citry-core wheel also compiles in crates from crates.io. For html5gum, `packages/py/citry_core/LICENSE-html5gum` holds the license of the release that `Cargo.lock` builds, and a test in `packages/py/citry_core/tests/test_distribution_artifacts.py` fails when the locked version changes without a checked license digest.
