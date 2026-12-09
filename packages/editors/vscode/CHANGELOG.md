# Changelog

## Unreleased

- The extension bundles vscode-languageclient 12.0.0, which fixes how it
  reacts when citry-lsp closes its connection while the extension is
  starting or restarting it.

## 1.0.1 - 2026-11-20

- Searches on the VS Code Marketplace and Open VSX for Django, FastAPI,
  Flask, Vue, language server, and Jinja now find the extension.
- The built-in JavaScript and CSS formatter now uses Prettier 3.10.1,
  which formats some comments and parenthesized `yield` and `throw`
  expressions differently.

## 1.0.0 - 2026-11-16

- The extension is now stable: its settings and commands keep working in
  every 1.x release.
- It now accepts citry-lsp 1.x, the language server for Citry 1.x
  projects, as well as 0.4.x, 0.3.x, 0.2.x, and 0.1.x. citry-lsp 1.0.0
  is the release it is tested with.
- When it cannot find citry-lsp, it now suggests
  `python -m pip install "citry-lsp>=0.1,<2"`. That installs citry-lsp
  1.x, which needs Citry 1.0.0 or later, so it upgrades Citry too. To
  stay on Citry 0.9.x, the message says to run
  `python -m pip install "citry-lsp>=0.4,<0.5"` instead.

## 0.4.0 - 2026-11-14

- The extension now works with citry-lsp 0.4.x, the language server for
  Citry 0.9.0 projects, as well as citry-lsp 0.3.x, 0.2.x, and 0.1.x.

## 0.3.0 - 2026-11-02

- The extension now works with citry-lsp 0.3.x, the language server for
  Citry 0.7.0 projects, as well as citry-lsp 0.2.x and 0.1.x.
- In Restricted Mode, VS Code now keeps the extension off, including
  highlighting, until you trust the workspace, because the extension runs
  the project's Python interpreter and imports its app.
- A file in your project with the same name as a module in Python's
  standard library, such as `json.py`, no longer breaks the language
  server. The server now starts in Python's isolated mode (`-I`), so it
  ignores the project folder, `PYTHONPATH`, and the user site-packages
  folder. Your app is still imported with your `PYTHONPATH`.

## 0.2.0 - 2026-10-19

- The extension now works with citry-lsp 0.2.x, the language server for
  Citry 0.6.0 projects, as well as citry-lsp 0.1.x for Citry 0.5.x
  projects.
- TypeScript errors in component JavaScript and Vue template expressions
  now appear in the editor, checked by VS Code's own TypeScript, so no
  Node.js install is needed. Turn them off with the `citry.typeCheck`
  setting.

## 0.1.6 - 2026-09-11

- Use Citry LSP 0.1.7 to complete and validate public State bindings and report
  unsupported controls
  ([#99](https://github.com/citry-dev/citry/issues/99)).
- Show and correctly insert JavaScript suggestions inside indented component
  strings.
- Keep JavaScript member completion available when Citry supplies hover or
  navigation for the same name, including `$component` callback data
  ([#113](https://github.com/citry-dev/citry/issues/113)).

## 0.1.3 - 2026-09-09

- Use Citry LSP 0.1.4 with Citry 0.5 projects.


## 0.1.2 - 2026-08-30

- Show native HTML hover information for Alpine `:attribute` bindings while
  preserving Citry's `:c-*` State-binding channel.
- Retrigger handler completion while typing `@c-*` and `:c-*` values, and show
  channel-specific Citry modifier suggestions and hover help.

## 0.1.1 - 2026-08-29

- Configure `citry.envFile` per workspace so app discovery can load dotenv
  values locally or over Remote SSH, refresh when that file changes, and show
  when the selected language server needs an upgrade.

## 0.1.0 - 2026-08-19

- Edit Citry components in place with highlighting for templates, Python
  expressions, HTML, CSS, JavaScript, Alpine, Events, and Fluent.
- Get diagnostics, completion, hover, signatures, symbols, references, and
  navigation from `citry-lsp`, with registry-backed help for components,
  inputs, slots, template/browser/CSS data, events, and i18n.
- Reuse VS Code's HTML, CSS, and JavaScript providers inside parser-proven
  embedded regions while keeping authored source locations intact.
- Format standalone templates or definite `template`, `js`, and `css` regions
  with document, cursor, standard formatter, and Python save-action entry
  points, with readable triple-quoted framing and deterministic embedded
  Prettier fallback.
- Configure each workspace folder independently through `citry.app` and
  `citry.python`, with syntax-only fallback and visible server status.
- Require desktop VS Code 1.101 or newer and a separately installed
  `citry-lsp` 0.1.x, with a clear setup action before an unavailable server is
  started.

## 0.0.1

- Add standalone and inline Citry template highlighting for the initial
  development build.
